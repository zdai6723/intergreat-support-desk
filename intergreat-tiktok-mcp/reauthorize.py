"""Stage and promote an INTERGREAT authorization with added order and logistics scopes."""
import argparse
import hashlib
import html
import json
import os
import re
import threading
import time
from hmac import compare_digest

from oauth_setup import Handler, LocalServer, Setup, SetupError, exchange_token, save_new_credentials
from tiktok_api import TikTokApiError, TikTokShopClient, _SHOP_ID, _credentials, _refresh_lock, _replace_credentials
from tiktok_api import credential_file_path


REQUIRED_SCOPES = ("seller.customer_service", "seller.order.info", "seller.logistics")
BINDING = ("verified_shop_cipher", "verified_conversation_id")
SNAPSHOT = "previous_credential_sha256"


def staged_path(path):
    return path.with_name(f".{path.name}.scope-upgrade.pending")


def snapshot(credentials):
    encoded = json.dumps(credentials, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def require_same_grant(active, candidate):
    expiry = active.get("refresh_token_expire_in")
    if type(expiry) is not int or candidate.get("refresh_token_expire_in") != expiry:
        raise SetupError("TikTok's returned grant does not preserve the existing expiry.")
    if candidate.get("access_token_expire_in", 0) <= int(time.time()):
        raise SetupError("The staged TikTok access token has expired.")
    for field in ("app_key", "app_secret", *BINDING):
        if not active.get(field) or active[field] != candidate.get(field):
            raise SetupError("The application or the INTERGREAT shop binding changed.")


def verify_customer_service(credentials):
    client = TikTokShopClient(
        credentials["app_key"], credentials["app_secret"], credentials["access_token"],
        verified_shop_cipher=credentials[BINDING[0]],
        verified_conversation_id=credentials[BINDING[1]],
    )
    result = client.check_authorization(credentials[BINDING[1]])
    if (
        result.get("status") != "conversation_verified"
        or result.get("shop_id") != _SHOP_ID
        or result.get("region") != "US"
    ):
        raise SetupError("Read-only verification did not confirm INTERGREAT US customer service.")


def stage(path, active, code):
    candidate = exchange_token(
        active["app_key"], active["app_secret"], code,
        required_scopes=REQUIRED_SCOPES, exact_scopes=True,
    )
    candidate.update({field: active[field] for field in BINDING})
    require_same_grant(active, candidate)
    verify_customer_service(candidate)
    with _refresh_lock(path):
        if not compare_digest(snapshot(active), snapshot(_credentials(path))):
            raise SetupError("Active credentials changed during authorization. The update was not staged.")
        save_new_credentials(staged_path(path), dict(candidate, **{SNAPSHOT: snapshot(active)}))


def promote(path):
    pending = staged_path(path)
    staged = _credentials(pending, extra_fields=(SNAPSHOT,))
    candidate = dict(staged)
    baseline = candidate.pop(SNAPSHOT, None)
    if not isinstance(baseline, str) or re.fullmatch(r"[a-f0-9]{64}", baseline) is None:
        raise SetupError("The staged credentials have no verified baseline.")
    active = _credentials(path)
    if not compare_digest(baseline, snapshot(active)):
        raise SetupError("Active credentials changed after staging. The update was not promoted.")
    require_same_grant(active, candidate)
    verify_customer_service(candidate)
    with _refresh_lock(path):
        active = _credentials(path)
        if not compare_digest(baseline, snapshot(active)) or _credentials(pending, extra_fields=(SNAPSHOT,)) != staged:
            raise SetupError("Active or staged credentials changed during verification. The update was not promoted.")
        require_same_grant(active, candidate)
        _replace_credentials(path, candidate)
        pending.unlink()


class UpgradeHandler(Handler):
    def actions(self):
        link = html.escape(self.workflow.authorization_url, quote=True)
        return (
            f'<p><a target="_blank" rel="noopener noreferrer" href="{link}">打开 TikTok 卖家重新授权</a></p>'
            f'<p><a href="{self.workflow.status_path}">刷新授权状态</a></p>'
        )

    def do_GET(self):
        if self.valid_host() and self.path == self.workflow.form_path:
            return self.send_html(
                200,
                "请选择 INTERGREAT 美区店并保留现有授权到期日。将验证客服权限并暂存新授权。",
                self.actions(),
            )
        return super().do_GET()

    def do_POST(self):
        self.send_html(405, "本页面不接收密钥或其他表单。")


def collect_code(path, active, port, lifetime):
    workflow = Setup(lifetime)
    workflow.submit_credentials(active["app_key"], active["app_secret"])
    with LocalServer(("127.0.0.1", port), UpgradeHandler) as server:
        server.workflow = workflow
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        print(f"Setup URL: http://localhost:{port}{workflow.form_path}", flush=True)
        try:
            inputs = workflow.inputs()
            if inputs is None:
                raise SetupError(workflow.result or "Authorization timed out.")
            try:
                stage(path, active, inputs[2])
            except (SetupError, TikTokApiError) as error:
                with workflow.condition:
                    workflow.result = str(error)
                raise
            else:
                with workflow.condition:
                    workflow.result = "客服权限已确认，新授权已在本机暂存。"
                print(f"Staged credentials: {staged_path(path)}", flush=True)
            finally:
                with workflow.condition:
                    workflow.credentials = None
                    workflow.code = None
                time.sleep(4)
        finally:
            server.shutdown()
            worker.join()


def main():
    parser = argparse.ArgumentParser(description="Stage or promote refreshed INTERGREAT OAuth scope grants.")
    parser.add_argument("--promote", action="store_true", help="Promote the already verified candidate after adapter checks.")
    parser.add_argument("--port", type=int, default=17840)
    parser.add_argument("--lifetime", type=int, default=600, help="Setup timeout in seconds.")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535 or not 60 <= args.lifetime <= 3600:
        parser.error("Use a valid loopback port and lifetime of 60 to 3600 seconds.")
    path = credential_file_path()
    try:
        if args.promote:
            promote(path)
            print("The staged INTERGREAT credentials were activated.", flush=True)
        else:
            active = _credentials(path)
            if os.path.lexists(staged_path(path)):
                raise SetupError("A scoped candidate is already staged.")
            if not all(active.get(field) for field in BINDING) or not active.get("refresh_token_expire_in"):
                raise SetupError("Existing credentials lack the verified shop binding or grant expiry.")
            collect_code(path, active, args.port, args.lifetime)
    except (SetupError, TikTokApiError) as error:
        print(str(error), flush=True)
        return 1
    except (OSError, KeyboardInterrupt):
        print("Could not complete secure local authorization.", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
