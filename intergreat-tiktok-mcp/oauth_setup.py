"""Provision a seller token through TikTok's OAuth callback on the local machine."""
import argparse
import html
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from tiktok_api import TikTokApiError, TikTokShopClient, _credentials, credential_file_path


SERVICE_ID = "7712052777175140148"
AUTHORIZE = "https://services.tiktokshop.com/open/authorize"
TOKEN_URL = "https://auth.tiktok-shops.com/api/v2/token/get"
REQUIRED_SCOPE = "seller.customer_service"
MAX_BODY = 8192


class SetupError(Exception):
    """Contains a fixed message safe for the browser and terminal."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# The endpoint accepts the App Secret in HTTPS query parameters. Never forward it
# through HTTP redirects, inherited proxies, or error details.
OPEN_TOKEN = build_opener(ProxyHandler({}), NoRedirect()).open


def valid_secret(value):
    return isinstance(value, str) and re.fullmatch(r"[!-~]{1,4096}", value) is not None


def exchange_token(app_key, app_secret, code, *, required_scopes=(REQUIRED_SCOPE,), exact_scopes=False):
    query = urlencode({
        "app_key": app_key,
        "app_secret": app_secret,
        "auth_code": code,
        "grant_type": "authorized_code",
    })
    request = Request(f"{TOKEN_URL}?{query}", headers={"Accept": "application/json"})
    try:
        with OPEN_TOKEN(request, timeout=15) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError
        body = json.loads(raw)
    except HTTPError as error:
        error.close()
        raise SetupError(f"TikTok token exchange failed (HTTP {error.code}).") from None
    except (URLError, OSError, ValueError, RecursionError):
        raise SetupError("Could not verify the TikTok token exchange response.") from None

    if not isinstance(body, dict) or type(body.get("code")) is not int:
        raise SetupError("TikTok returned an invalid token response.")
    if body["code"] != 0:
        raise SetupError(f"TikTok rejected the token exchange (API code {body['code']}).")
    data = body.get("data")
    if not isinstance(data, dict) or type(data.get("user_type")) is not int or data["user_type"] != 0:
        raise SetupError("TikTok did not return a seller token.")
    if not valid_secret(data.get("access_token")):
        raise SetupError("TikTok did not return a usable access token.")

    if "granted_scopes" in data:
        scopes = data["granted_scopes"]
        if isinstance(scopes, str):
            scopes = re.split(r"[,\s]+", scopes)
        if not isinstance(scopes, list) or any(scope not in scopes for scope in required_scopes):
            raise SetupError("The seller token is missing one or more required permissions.")
        if exact_scopes and any(scope not in required_scopes for scope in scopes if scope != ""):
            raise SetupError("The seller token contains a permission outside the approved grant.")

    credentials = {"app_key": app_key, "app_secret": app_secret, "access_token": data["access_token"]}
    expiry_fields = ("access_token_expire_in", "refresh_token_expire_in")
    if valid_secret(data.get("refresh_token")) and all(
        type(data.get(key)) is int and data[key] > 0 for key in expiry_fields
    ):
        credentials["refresh_token"] = data["refresh_token"]
        credentials.update({key: data[key] for key in expiry_fields})
    return credentials


def save_new_credentials(path, credentials):
    """Publish a private file once, including when another setup runs concurrently."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            os.fchmod(file.fileno(), 0o600)
            json.dump(credentials, file)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.link(temporary, path, follow_symlinks=False)
    except FileExistsError:
        raise SetupError("An existing credential file was preserved. No replacement was made.") from None
    finally:
        if temporary is not None:
            temporary.unlink()


class Setup:
    def __init__(self, lifetime):
        self.capability = secrets.token_urlsafe(32)
        self.state = secrets.token_urlsafe(32)
        self.condition = threading.Condition()
        self.deadline = time.monotonic() + lifetime
        self.credentials = None
        self.code = None
        self.result = None
        self.succeeded = False

    @property
    def form_path(self):
        return f"/setup/{self.capability}"

    @property
    def status_path(self):
        return f"/status/{self.capability}"

    @property
    def authorization_url(self):
        return f"{AUTHORIZE}?{urlencode({'service_id': SERVICE_ID, 'state': self.state})}"

    def submit_credentials(self, app_key, app_secret):
        with self.condition:
            if self.credentials is not None or self.result is not None or time.monotonic() >= self.deadline:
                return False
            self.credentials = (app_key, app_secret)
            self.condition.notify_all()
            return True

    def callback(self, state, code, denied):
        with self.condition:
            if not compare_digest(state.encode("utf-8"), self.state.encode("ascii")):
                return False
            if self.code is not None or self.result is not None or time.monotonic() >= self.deadline:
                return False
            if denied:
                self.result = "卖家授权已取消。请重新运行接入。"
            elif valid_secret(code):
                self.code = code
            else:
                return False
            self.condition.notify_all()
            return True

    def inputs(self):
        with self.condition:
            self.condition.wait_for(
                lambda: self.result is not None or (self.credentials is not None and self.code is not None),
                timeout=max(0, self.deadline - time.monotonic()),
            )
            if self.result is not None or time.monotonic() >= self.deadline:
                return None
            return (*self.credentials, self.code)

    def status(self):
        with self.condition:
            if self.result is not None:
                return self.result
            if self.credentials is None:
                return "请先提交 App Key 和 App Secret。"
            if self.code is None:
                return "凭据已在本机接收。请打开 TikTok Shop 授权链接并确认店铺。"
            return "正在验证授权与店铺。"


class LocalServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Browsers may cancel or retry a local request. Callback URLs must not be logged.
        pass


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, format, *args):
        pass

    @property
    def workflow(self):
        return self.server.workflow

    def valid_host(self):
        port = self.server.server_port
        hosts = self.headers.get_all("Host", [])
        return len(hosts) == 1 and hosts[0] in (f"localhost:{port}", f"127.0.0.1:{port}")

    def send_html(self, status, text, extra=""):
        data = f"""<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>INTERGREAT 客服授权</title><main><h1>INTERGREAT 客服授权</h1>
<p>{html.escape(text)}</p>{extra}</main></html>""".encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def redirect(self, location):
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def actions(self):
        form = self.workflow.form_path
        return f"""<p><a target="_blank" rel="noopener noreferrer" href="{html.escape(self.workflow.authorization_url, quote=True)}">
在 TikTok Shop 授权 INTERGREAT</a></p>
<p><a href="{form}">打开凭据表单</a> · <a href="{self.workflow.status_path}">刷新授权状态</a></p>"""

    def do_GET(self):
        if not self.valid_host():
            return self.send_html(421, "请求地址无效。")
        url = urlsplit(self.path)
        if url.path == self.workflow.form_path and not url.query:
            form = f"""<form method="post" action="{self.workflow.form_path}" autocomplete="off">
<p><label>App Key <input name="app_key" type="password" autocomplete="off" required maxlength="4096"></label></p>
<p><label>App Secret <input name="app_secret" type="password" autocomplete="off" required maxlength="4096"></label></p>
<button type="submit">在本机提交凭据</button></form>"""
            return self.send_html(200, self.workflow.status(), form + self.actions())
        if url.path == self.workflow.status_path and not url.query:
            return self.send_html(200, self.workflow.status(), "" if self.workflow.result else self.actions())
        if url.path == "/" and url.query:
            try:
                data = parse_qs(url.query, keep_blank_values=True, max_num_fields=12)
                state, = data.get("state", [])
                code, = data.get("code", [""])
                denied = "error" in data
            except ValueError:
                return self.send_html(400, "授权回调格式无效。")
            if self.workflow.callback(state, code, denied):
                return self.redirect(self.workflow.status_path)
            return self.send_html(400, "授权回调无效、已使用或已过期。")
        return self.send_html(404, "页面不存在。")

    def do_POST(self):
        url = urlsplit(self.path)
        if not self.valid_host() or url.path != self.workflow.form_path or url.query:
            return self.send_html(404, "页面不存在。")
        origin = self.headers.get("Origin")
        if (
            origin not in (None, "null", f"http://{self.headers['Host']}")
            or self.headers.get("Sec-Fetch-Site") == "cross-site"
            or self.headers.get_content_type() != "application/x-www-form-urlencoded"
            or self.headers.get("Transfer-Encoding") is not None
        ):
            return self.send_html(403, "请使用本机授权表单。")
        try:
            length, = self.headers.get_all("Content-Length", [])
            length = int(length)
            if not 0 < length <= MAX_BODY:
                raise ValueError
            data = parse_qs(self.rfile.read(length).decode("ascii"), max_num_fields=2)
            app_key, = data.get("app_key", [])
            app_secret, = data.get("app_secret", [])
        except (ValueError, OSError):
            return self.send_html(400, "凭据表单无效。")
        if not valid_secret(app_key) or not valid_secret(app_secret):
            return self.send_html(400, "请检查凭据格式并重新提交。", self.actions())
        if not self.workflow.submit_credentials(app_key, app_secret):
            return self.send_html(409, "凭据已提交，或者会话已结束。", self.actions())
        return self.redirect(self.workflow.status_path)


def pending_credentials_path(path):
    return path.with_name(f"{path.name}.pending")


def verify_pending_credentials(path, conversation_id):
    pending = pending_credentials_path(path)
    credentials = _credentials(pending)
    conversation_id = credentials.get("verified_conversation_id", conversation_id)
    client = TikTokShopClient(
        credentials["app_key"], credentials["app_secret"], credentials["access_token"],
        verified_shop_cipher=credentials.get("verified_shop_cipher"),
        verified_conversation_id=credentials.get("verified_conversation_id"),
    )
    verified = client.check_authorization(conversation_id)
    expected_status = "conversation_verified" if conversation_id is not None else "shop_authorized"
    if verified.get("status") != expected_status:
        raise SetupError("Read-only verification did not confirm INTERGREAT authorization.")
    try:
        os.link(pending, path, follow_symlinks=False)
    except FileExistsError:
        raise SetupError("An existing credential file was preserved. No replacement was made.") from None
    pending.unlink()


def provision(path, inputs, conversation_id, shop_cipher=None):
    credentials = exchange_token(*inputs)
    if shop_cipher is not None:
        credentials.update(verified_shop_cipher=shop_cipher, verified_conversation_id=conversation_id)
    save_new_credentials(pending_credentials_path(path), credentials)
    verify_pending_credentials(path, conversation_id)


def main():
    parser = argparse.ArgumentParser(description="Provision INTERGREAT US Open API credentials.")
    parser.add_argument("--port", type=int, default=17840)
    parser.add_argument("--conversation-id")
    parser.add_argument("--shop-cipher-stdin", action="store_true", help="Read the known shop cipher from stdin.")
    parser.add_argument("--retry-pending", action="store_true", help="Retry only read-only verification.")
    parser.add_argument("--lifetime", type=int, default=600, help="Setup timeout in seconds.")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or not 60 <= args.lifetime <= 3600:
        parser.error("Use a valid loopback port and lifetime of 60 to 3600 seconds.")
    if args.conversation_id is not None and not re.fullmatch(r"[1-9][0-9]{0,31}", args.conversation_id):
        parser.error("Use a numeric buyer conversation ID.")
    path = credential_file_path()
    if os.path.lexists(path):
        parser.error("Existing credentials were preserved. Verify them with check_authorization.")
    if args.retry_pending:
        if args.shop_cipher_stdin:
            parser.error("A retry uses the previously recorded shop cipher.")
        try:
            verify_pending_credentials(path, args.conversation_id)
        except (SetupError, TikTokApiError) as error:
            print(f"只读验证未通过。{error}", flush=True)
            return 1
        except OSError:
            print("无法安全保存凭据。请检查本机文件权限。", flush=True)
            return 1
        print("INTERGREAT 授权验证通过。凭据已保存在本机。", flush=True)
        return 0
    if os.path.lexists(pending_credentials_path(path)):
        parser.error("Pending credentials were preserved. Retry with --retry-pending.")
    shop_cipher = None
    if args.shop_cipher_stdin:
        if args.conversation_id is None:
            parser.error("Provide a known conversation ID with the shop cipher.")
        shop_cipher = sys.stdin.readline(4098).removesuffix("\n")
        if not valid_secret(shop_cipher):
            parser.error("Use the shop cipher for the verified INTERGREAT US shop.")
    workflow = Setup(args.lifetime)
    try:
        httpd = LocalServer(("127.0.0.1", args.port), Handler)
    except OSError:
        parser.error("Could not bind to the requested loopback port.")

    with httpd:
        httpd.workflow = workflow
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        print(f"Setup URL: http://localhost:{args.port}{workflow.form_path}", flush=True)
        try:
            inputs = workflow.inputs()
            if inputs is None:
                message = workflow.result or "授权接入已超时。"
            else:
                print("Seller callback received. Running read-only verification.", flush=True)
                try:
                    provision(path, inputs, args.conversation_id, shop_cipher)
                except (SetupError, TikTokApiError) as error:
                    message = f"授权接入验证未通过。{error}"
                    if os.path.lexists(pending_credentials_path(path)):
                        message += " 待验证凭据已安全保存在本机。"
                except OSError:
                    message = "无法安全保存凭据。请检查本机文件权限。"
                else:
                    workflow.succeeded = True
                    message = "INTERGREAT 授权验证通过。凭据已保存在本机。"
            with workflow.condition:
                workflow.result = message
                workflow.credentials = None
            print(message, flush=True)
            # Leave the status page available briefly so an OAuth redirect can display it.
            time.sleep(5)
        except KeyboardInterrupt:
            print("授权接入已停止。", flush=True)
        finally:
            httpd.shutdown()
            worker.join()
    return 0 if workflow.succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
