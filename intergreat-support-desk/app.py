"""INTERGREAT support desk WSGI application and local preview command."""

import argparse
import getpass
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import uuid
from collections import defaultdict, deque
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from ipaddress import ip_address
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import adapters
import orders
from fixtures import DEMO_KNOWLEDGE, demo_buyer_orders, demo_inbox, demo_order_tracking
from store import SESSION_TTL_SECONDS, Store, StoreError


_WEB = Path(__file__).resolve().with_name("web")
_STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
           "/app.js": ("app.js", "text/javascript; charset=utf-8"),
           "/operations.js": ("operations.js", "text/javascript; charset=utf-8"),
           "/support-tasks.js": ("support-tasks.js", "text/javascript; charset=utf-8"),
           "/styles.css": ("styles.css", "text/css; charset=utf-8")}
_DATA = Path.home() / ".local/share/intergreat-support-desk"
_OPERATIONS_SNAPSHOT = Path(__file__).resolve().with_name("knowledge") / "operations_seed.json"
_CONVERSATION = re.compile(r"/api/conversations/([a-zA-Z0-9-]{1,40})(?:/(draft|send|product|orders))?")
_ORDER_TRACKING = re.compile(r"/api/conversations/([a-zA-Z0-9-]{1,40})/orders/([a-zA-Z0-9-]{1,40})/tracking")
_SUPPORT_TASK = re.compile(r"/api/support-tasks/([a-zA-Z0-9-]{1,40})")
_KNOWLEDGE_ITEM = re.compile(r"/api/knowledge/([0-9]{1,18})")
_USER_ITEM = re.compile(r"/api/users/([0-9]{1,18})")
_CATALOG_PRODUCT_ID = re.compile(r"[1-9][0-9]{0,31}")
_ORDER_PRODUCT_CACHE_TTL = 45
_ORDER_PRODUCT_CACHE_LIMIT = 128
_MAX_BODY = 96_000
_COOKIE = "intergreat_desk"
_SHOP_IMAGE_SOURCES = " ".join(f"https://{host}" for host in
                               ("*." + adapters.SHOP_PRODUCT_IMAGE_DOMAIN, *adapters.SHOP_AVATAR_HOSTS))
_SECURITY_HEADERS = (
    ("Cache-Control", "no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; "
     f"img-src 'self' data: {_SHOP_IMAGE_SOURCES}; connect-src 'self'; font-src 'self'; form-action 'self'; "
     "base-uri 'none'; frame-ancestors 'none'"),
)
_LOG = logging.getLogger("intergreat-desk")


class HttpError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class SupportDesk:
    def __init__(self, mode, origin, data_dir, send_live=False, preview=False, local_setup=False):
        self.origin = urlsplit(origin)
        if (self.origin.scheme not in {"http", "https"} or not self.origin.hostname
                or self.origin.username or self.origin.password or self.origin.query
                or self.origin.fragment or self.origin.path not in {"", "/"}):
            raise ValueError("Use an HTTP(S) SUPPORT_DESK_ORIGIN without a path, e.g. https://support.example.com.")
        if mode not in {"demo", "live"}:
            raise ValueError("SUPPORT_DESK_MODE must be demo or live.")
        self.mode = mode
        self.loopback = self.origin.hostname in {"localhost", "127.0.0.1", "::1"}
        self.secure_cookie = self.origin.scheme == "https"
        if mode == "live" and not self.loopback and not self.secure_cookie:
            raise ValueError("Use an HTTPS origin for a live workbench on the office network.")
        self.can_send = mode == "demo" or send_live
        self.preview = preview and mode == "demo" and self.loopback
        self.local_setup = self.loopback and (mode == "demo" or local_setup)
        self.cookie_name = _COOKIE if mode == "demo" else f"{_COOKIE}_live"
        self.store = Store(data_dir / f"{mode}.sqlite3")
        if mode == "demo" and self.store.setup_required():
            if not self.store.list_knowledge():
                for item in DEMO_KNOWLEDGE:
                    self.store.create_knowledge(item)
            if not self.store.list_product_bindings():
                for case in demo_inbox():
                    conversation = case["conversation"]
                    if conversation["product"]:
                        self.store.set_product_binding(conversation["id"], conversation["product"])
        self._attempts = defaultdict(deque)
        self._rate_lock = threading.Lock()
        self._order_products = {}
        self._order_product_lock = threading.Lock()

    def _same_origin(self, request):
        origin = f"{self.origin.scheme}://{self.origin.netloc}"
        if request.get("HTTP_ORIGIN") != origin or request.get("HTTP_SEC_FETCH_SITE") == "cross-site":
            raise HttpError(403, "请从工作台当前地址提交。")

    def _json_body(self, request):
        self._same_origin(request)
        if request.get("CONTENT_TYPE", "").split(";", 1)[0].strip() != "application/json":
            raise HttpError(415, "需要 JSON 请求。")
        try:
            length = int(request.get("CONTENT_LENGTH", ""))
            if not 1 <= length <= _MAX_BODY:
                raise ValueError
            body = json.loads(request["wsgi.input"].read(length))
        except (ValueError, RecursionError):
            raise HttpError(400, "提交内容无效。") from None
        if not isinstance(body, dict):
            raise HttpError(400, "提交内容无效。")
        return body

    def _token(self, request):
        cookie = SimpleCookie()
        try:
            cookie.load(request.get("HTTP_COOKIE", ""))
        except CookieError:
            return ""
        return cookie[self.cookie_name].value if self.cookie_name in cookie else ""

    def _session_cookie(self, token, duration=SESSION_TTL_SECONDS):
        cookie = f"{self.cookie_name}={token}; Path=/; Max-Age={duration}; HttpOnly; SameSite=Strict"
        return ("Set-Cookie", cookie + ("; Secure" if self.secure_cookie else ""))

    def _setup_allowed(self, request):
        if not self.local_setup:
            return False
        try:
            return ip_address(request.get("REMOTE_ADDR", "")).is_loopback
        except ValueError:
            return False

    def _session(self, user, request):
        return {"user": user, "setup_required": self._setup_allowed(request) and self.store.setup_required(),
                "mode": self.mode, "ai_mode": adapters.ai_mode(self.mode), "can_send": self.can_send,
                "preview": self.preview}

    def _preview_admin(self):
        if not self.preview:
            raise HttpError(404, "找不到此页面。")
        if self.store.setup_required():
            try:
                return self.store.create_initial_admin("demo-admin", "演示管理员", secrets.token_urlsafe(24))
            except StoreError:
                if self.store.setup_required():
                    raise
        admin = next((user for user in self.store.list_users()
                      if user["username"] == "demo-admin" and user["role"] == "admin" and user["active"]), None)
        if not admin:
            raise HttpError(409, "此演示已使用自定义账号，请使用该账号登录。")
        return admin

    def _login_attempt(self, request, username):
        address = request.get("REMOTE_ADDR", "")
        if isinstance(username, str):
            username = username.casefold()[:80]
        else:
            username = ""
        keys = (("ip", address), ("user", username))
        now = time.monotonic()
        with self._rate_lock:
            if len(self._attempts) > 300:
                expired = [k for k, v in self._attempts.items() if not v or v[-1] < now - 300]
                for key in expired:
                    del self._attempts[key]
            for key, limit in zip(keys, (36, 8)):
                attempts = self._attempts[key]
                while attempts and attempts[0] < now - 300:
                    attempts.popleft()
                if len(attempts) >= limit:
                    raise HttpError(429, "登录尝试过多，请稍后再试。")
                attempts.append(now)

    def _demo_detail(self, case, audit=None):
        if audit is None:
            audit = self.store.list_audit()
        messages = case["messages"]
        conversation = case["conversation"]
        updates = [
            {"id": e["message_id"], "role": "CUSTOMER_SERVICE",
             "text": e["text"], "type": "TEXT", "time": e["at"]}
            for e in reversed(audit)
            if e["conversation_id"] == conversation["id"] and e["status"] == "simulated"
        ]
        if updates:
            latest = updates[-1]
            conversation = dict(conversation, status="replied", unread_count=0,
                                preview=latest["text"], updated_at=latest["time"])
        return {"conversation": conversation, "messages": messages + updates}

    def _inbox(self):
        if self.mode == "demo":
            audit = self.store.list_audit()
            conversations = [self._demo_detail(case, audit)["conversation"] for case in demo_inbox()]
            conversations.sort(key=lambda item: item["updated_at"], reverse=True)
        else:
            conversations = adapters.live_conversations()
        bindings = self.store.list_product_bindings()
        return [dict(item, product=bindings.get(item["id"])) for item in conversations]

    def _detail(self, conversation_id):
        if self.mode == "demo":
            case = next((case for case in demo_inbox() if case["conversation"]["id"] == conversation_id), None)
            if case is None:
                raise HttpError(404, "找不到这条会话。")
            result = self._demo_detail(case)
        else:
            result = adapters.live_conversation(conversation_id)
        conversation = dict(result["conversation"], product=self.store.get_product_binding(conversation_id))
        return {"conversation": conversation, "messages": result["messages"]}

    def _infer_order_product(self, data):
        """Resolve catalog identity only from complete, buyer-verified order evidence."""
        if data.get("state") != "ready" or (self.mode == "live" and data.get("note")):
            return None
        buyer_orders = data.get("orders", [])
        references = set(data.get("order_references", []))
        candidates = [order for order in buyer_orders if order["id"] in references]
        if references:
            if {order["id"] for order in candidates} != references:
                return None
        else:
            if data.get("more"):
                return None
            candidates = buyer_orders

        match = None
        for order in candidates:
            items = order.get("items", [])
            if not items or order.get("items_complete") is not True:
                return None
            for item in items:
                product_id = item.get("product_id")
                sku = item.get("sku")
                if (not isinstance(product_id, str) or not _CATALOG_PRODUCT_ID.fullmatch(product_id)
                        or not isinstance(sku, str) or not 1 <= len(sku.strip()) <= 80):
                    return None
                identity = (product_id, sku.strip().casefold())
                if match is not None and match != identity:
                    return None
                match = identity
        if match is None:
            return None
        product_id, sku = match
        product = self.store.get_product_sku(sku, product_id)
        return dict(product, source="order") if product else None

    def _buyer_orders(self, conversation_id):
        started = time.monotonic()
        data = demo_buyer_orders(conversation_id) if self.mode == "demo" else orders.live_buyer_orders(conversation_id)
        product = None if self.store.get_product_binding(conversation_id) else self._infer_order_product(data)
        with self._order_product_lock:
            previous = self._order_products.get(conversation_id)
            if previous is None or previous[0] <= started:
                self._order_products[conversation_id] = (started, product)
                if len(self._order_products) > _ORDER_PRODUCT_CACHE_LIMIT:
                    oldest = min(self._order_products, key=lambda key: self._order_products[key][0])
                    del self._order_products[oldest]
        return dict(data, auto_product=product)

    def _draft_order_product(self, conversation_id):
        with self._order_product_lock:
            cached = self._order_products.get(conversation_id)
            if cached and time.monotonic() - cached[0] < _ORDER_PRODUCT_CACHE_TTL:
                return cached[1]
        try:
            return self._buyer_orders(conversation_id)["auto_product"]
        except adapters.TikTokApiError:
            return None

    def _associate_product(self, conversation_id, body):
        sku = body.get("sku", "")
        title = body.get("title", "")
        variant = body.get("variant", "")
        product_id = body.get("product_id", "")
        if any(not isinstance(value, str) or len(value) > limit for value, limit in
               ((sku, 80), (title, 500), (variant, 160), (product_id, 128))):
            raise HttpError(400, "商品资料无效。")
        sku = sku.strip()
        product_id = product_id.strip()
        product = self.store.get_product_sku(sku, product_id) if sku else None
        if product:
            product["title"] = product["title"][:160]
        elif product_id:
            raise HttpError(400, "所选 SKU 不属于这个商品。")
        elif sku:
            selected = next((item for item in self.store.list_knowledge(active_only=True)
                             if not item["product_id"] and item["sku"].casefold() == sku.casefold()), None)
            if not selected:
                raise HttpError(400, "请选择商品中的 SKU 或已启用的 SKU 知识。")
            product = {"sku": selected["sku"], "title": title.strip()[:160] or selected["sku"],
                       "variant": variant.strip()}
        self._detail(conversation_id)
        stored = self.store.set_product_binding(conversation_id, product)
        with self._order_product_lock:
            self._order_products.pop(conversation_id, None)
        return {"product": stored}

    def _send_result(self, record):
        status = record["status"]
        if status in {"sent", "simulated"}:
            return {"status": status, "message_id": record["message_id"]}
        if status == "rejected":
            raise HttpError(409, "该次发送已被拒绝，请检查会话后重新提交。")
        raise HttpError(409, "正在发送或结果待确认。请刷新会话核对后再处理。")

    def _send(self, conversation_id, body, user):
        if not self.can_send:
            raise HttpError(403, "此环境的正式发送尚未启用。")
        text = body.get("text")
        request_id = body.get("request_id")
        expected = body.get("expected_message_id")
        if body.get("confirmed") is not True:
            raise HttpError(400, "请先确认收件人和最终文案。")
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise HttpError(400, "回复须为 1 至 2000 字。")
        try:
            text.encode("utf-8")
            request_id = str(uuid.UUID(request_id))
        except (UnicodeError, ValueError, AttributeError, TypeError):
            raise HttpError(400, "发送请求格式无效。") from None
        if not isinstance(expected, str) or len(expected) > 80:
            raise HttpError(400, "缺少当前会话版本，请刷新后重新确认。")
        prior = self.store.get_send(request_id)
        if prior is not None:
            if (str(prior["actor_id"]), prior["conversation_id"], prior["text"], prior["mode"],
                    prior["expected_message_id"]) != (str(user["id"]), conversation_id, text, self.mode, expected):
                raise HttpError(409, "发送请求已被使用。")
            return self._send_result(prior)
        detail = self._detail(conversation_id)
        conversation = detail["conversation"]
        latest = detail["messages"][-1]["id"] if detail["messages"] else ""
        if latest != expected:
            raise HttpError(409, "会话已有新消息，请刷新并重新确认回复。")
        if conversation["can_send"] is False:
            raise HttpError(403, "TikTok 当前不允许向此会话发送。")
        try:
            entry, created = self.store.begin_send(
                request_id, user, conversation_id, conversation["buyer"], text, self.mode, expected,
            )
        except StoreError as error:
            raise HttpError(409, str(error)) from None
        if not created:
            return self._send_result(entry)
        if self.mode == "demo":
            entry = self.store.finish_send(request_id, "simulated", f"sim-{request_id}")
            return self._send_result(entry)
        try:
            receipt = adapters.live_send(conversation_id, text)
        except adapters.TikTokApiError as error:
            status = "unknown" if error.status == "outcome_unknown" else "rejected"
            self.store.finish_send(request_id, status)
            if status == "unknown":
                raise HttpError(502, "TikTok 发送结果待确认，请刷新会话核对。") from None
            raise HttpError(422, f"TikTok 拒绝了发送。{error}") from None
        except Exception:
            self.store.finish_send(request_id, "unknown")
            raise HttpError(502, "发送结果待确认，请刷新会话核对。") from None
        entry = self.store.finish_send(request_id, "sent", receipt["message_id"])
        return self._send_result(entry)

    def _route(self, request, method, path, headers):
        body = self._json_body(request) if method in {"POST", "PUT", "PATCH"} else {}
        token = self._token(request)
        user = self.store.session_user(token)
        if method == "GET" and path == "/api/session":
            return self._session(user, request)
        if method == "POST" and path == "/api/preview-login":
            admin = self._preview_admin()
            self.store.end_session(token)
            headers.append(self._session_cookie(self.store.create_session(admin["id"])))
            return self._session(admin, request)
        if method == "POST" and path == "/api/setup":
            if not self._setup_allowed(request):
                raise HttpError(403, "请由管理员在服务器上创建首个账户。")
            admin = self.store.create_initial_admin(body.get("username"), body.get("display_name"), body.get("password"))
            headers.append(self._session_cookie(self.store.create_session(admin["id"])))
            return self._session(admin, request)
        if method == "POST" and path == "/api/login":
            self._login_attempt(request, body.get("username"))
            login = self.store.login(body.get("username"), body.get("password"))
            if login is None:
                raise HttpError(401, "用户名或密码有误，或账户已停用。")
            self.store.end_session(token)
            user, new_token = login
            headers.append(self._session_cookie(new_token))
            return self._session(user, request)
        if method == "POST" and path == "/api/logout":
            self.store.end_session(token)
            headers.append(self._session_cookie("", 0))
            return {"ok": True}
        if user is None:
            raise HttpError(401, "请先登录工作台。")
        if method == "POST" and path == "/api/translate":
            try:
                return adapters.translate_reply(body.get("text"))
            except (ValueError, OSError) as error:
                raise HttpError(422, str(error)) from None
        if method == "GET" and path == "/api/conversations":
            return {"conversations": self._inbox()}
        if method == "GET" and path == "/api/support-tasks":
            return {"tasks": self.store.list_support_tasks()}
        if method == "PUT" and (match := _SUPPORT_TASK.fullmatch(path)):
            conversation_id = match[1]
            existing = self.store.get_support_task(conversation_id)
            buyer = existing["buyer"] if existing else self._detail(conversation_id)["conversation"]["buyer"]
            return {"task": self.store.put_support_task(conversation_id, buyer, user["display_name"], body)}
        if method == "GET" and (match := _ORDER_TRACKING.fullmatch(path)):
            conversation_id, order_id = match.groups()
            if self.mode == "demo":
                self._detail(conversation_id)
                return demo_order_tracking(conversation_id, order_id)
            return orders.live_order_tracking(conversation_id, order_id)
        if match := _CONVERSATION.fullmatch(path):
            conversation_id, action = match.groups()
            if method == "GET" and action is None:
                return self._detail(conversation_id)
            if method == "GET" and action == "orders":
                if self.mode == "demo":
                    self._detail(conversation_id)
                return self._buyer_orders(conversation_id)
            if method == "PUT" and action == "product":
                return self._associate_product(conversation_id, body)
            if method == "POST" and action == "draft":
                detail = self._detail(conversation_id)
                conversation = detail["conversation"]
                if not conversation["product"]:
                    conversation["product"] = self._draft_order_product(conversation_id)
                try:
                    return adapters.generate_draft(conversation, detail["messages"],
                                                   self.store.draft_knowledge(conversation["product"]),
                                                   self.mode)
                except (ValueError, OSError) as error:
                    raise HttpError(422, str(error)) from None
            if method == "POST" and action == "send":
                return self._send(conversation_id, body, user)
        admin = user["role"] == "admin"
        if method == "GET" and path == "/api/operations-snapshot":
            if not admin:
                raise HttpError(403, "需要管理员权限。")
            if self.mode != "live":
                raise HttpError(404, "此环境暂无 TikTok Shop 运营快照。")
            try:
                snapshot = json.loads(_OPERATIONS_SNAPSHOT.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raise HttpError(503, "暂时无法读取店铺快照。") from None
            if not isinstance(snapshot, dict) or snapshot.get("shop_id") != "7494300855555622484":
                raise HttpError(503, "店铺快照无法核对。")
            return snapshot
        if method == "GET" and path == "/api/products":
            return {"products": self.store.list_products()}
        if method == "GET" and path == "/api/knowledge":
            return {"items": self.store.list_knowledge(active_only=not admin)}
        if path == "/api/users" or path == "/api/audit" or _USER_ITEM.fullmatch(path) or path.startswith("/api/knowledge"):
            if not admin:
                raise HttpError(403, "需要管理员权限。")
            if method == "GET" and path == "/api/users":
                return {"users": self.store.list_users()}
            if method == "GET" and path == "/api/audit":
                return {"entries": self.store.list_audit()}
            if method == "POST" and path == "/api/users":
                return {"user": self.store.create_user(body.get("username"), body.get("display_name"),
                                                       body.get("password"), body.get("role"))}
            if method == "PATCH" and (match := _USER_ITEM.fullmatch(path)):
                return {"user": self.store.update_user(int(match[1]), user["id"],
                                                       active=body.get("active"), password=body.get("password"))}
            if method == "POST" and path == "/api/knowledge":
                return {"item": self.store.create_knowledge(body)}
            if method == "PUT" and (match := _KNOWLEDGE_ITEM.fullmatch(path)):
                return {"item": self.store.update_knowledge(int(match[1]), body)}
        raise HttpError(404, "找不到此页面。")

    def __call__(self, request, respond):
        headers = list(_SECURITY_HEADERS)
        method, path = request["REQUEST_METHOD"], request["PATH_INFO"]
        content_type = "application/json; charset=utf-8"
        status = HTTPStatus.OK
        try:
            if request.get("HTTP_HOST", "").lower() != self.origin.netloc.lower():
                raise HttpError(421, "请使用工作台配置的地址。")
            if method == "GET" and path in _STATIC:
                filename, content_type = _STATIC[path]
                content = (_WEB / filename).read_bytes()
            else:
                content = self._encode(self._route(request, method, path, headers))
        except HttpError as error:
            status, content = HTTPStatus(error.status), self._encode({"error": str(error)})
        except StoreError as error:
            status, content = HTTPStatus.BAD_REQUEST, self._encode({"error": str(error)})
        except adapters.TikTokApiError as error:
            status, content = HTTPStatus.BAD_GATEWAY, self._encode({"error": f"TikTok 读取失败。{error}"})
        except Exception as error:
            _LOG.error("Support desk request failed (%s)", type(error).__name__)
            status = HTTPStatus.INTERNAL_SERVER_ERROR
            content = self._encode({"error": "工作台暂时无法处理请求。"})
        if status >= 400:
            content_type = "application/json; charset=utf-8"
        headers.extend((("Content-Type", content_type), ("Content-Length", str(len(content)))))
        respond(f"{status.value} {status.phrase}", headers)
        return [content]

    @staticmethod
    def _encode(payload):
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")


def create_app():
    return SupportDesk(
        mode=os.environ.get("SUPPORT_DESK_MODE", "demo"),
        origin=os.environ.get("SUPPORT_DESK_ORIGIN", "http://127.0.0.1:8765"),
        data_dir=Path(os.environ.get("SUPPORT_DESK_DATA_DIR") or _DATA).expanduser(),
        send_live=os.environ.get("SUPPORT_DESK_ENABLE_SEND") == "1",
        preview=os.environ.get("SUPPORT_DESK_PREVIEW") == "1",
        local_setup=os.environ.get("SUPPORT_DESK_LOCAL_SETUP") == "1",
    )


class QuietRequestHandler(WSGIRequestHandler):
    def log_message(self, message, *args):
        pass


class PreviewServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description="INTERGREAT 网页客服工作台")
    parser.add_argument("command", nargs="?", choices=("serve", "create-admin"), default="serve")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    options = parser.parse_args()
    os.umask(0o077)
    os.environ.setdefault("SUPPORT_DESK_ORIGIN", f"http://127.0.0.1:{options.port}")
    app = create_app()
    if options.command == "create-admin":
        if not sys.stdin.isatty():
            parser.error("在服务器终端中运行 create-admin。")
        username = input("用户名: ")
        display_name = input("显示名: ")
        password = getpass.getpass("密码 (至少 12 字符): ")
        if password != getpass.getpass("再次输入密码: "):
            parser.error("两次输入的密码不同。")
        try:
            app.store.create_initial_admin(username, display_name, password)
        except StoreError as error:
            parser.error(str(error))
        print("管理员已创建。", flush=True)
        return
    if app.mode == "live" and not app.loopback:
        parser.error("正式网络部署请用 WSGI 服务器和 HTTPS 反向代理。")
    if options.host != "127.0.0.1" and app.loopback:
        parser.error("指定办公网地址时，请设置与浏览器 URL 一致的 SUPPORT_DESK_ORIGIN。")
    with make_server(options.host, options.port, app, server_class=PreviewServer, handler_class=QuietRequestHandler) as server:
        print(f"INTERGREAT 工作台 ({app.mode}) {app.origin.geturl()}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
