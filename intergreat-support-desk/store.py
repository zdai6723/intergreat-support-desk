"""Private SQLite storage for the support desk."""

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import stat
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


SESSION_TTL_SECONDS = 8 * 60 * 60
PASSWORD_ITERATIONS = 600_000
ROLES = frozenset({"admin", "operator"})
FINAL_SEND_STATUSES = frozenset({"sent", "simulated", "rejected", "unknown"})
CATALOG_SOURCES = frozenset({"tiktok_shop", "lingxing"})
IMPORT_SOURCES = CATALOG_SOURCES | {"history", "catalog_review"}
TASK_STATUSES = frozenset({"open", "done"})
TASK_CATEGORIES = frozenset({"order", "return", "cancel", "review", "other"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'operator')),
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users (id),
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    sku TEXT NOT NULL,
    kind TEXT NOT NULL,
    body TEXT NOT NULL,
    url TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_products (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    image_url TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS catalog_skus (
    product_id TEXT NOT NULL REFERENCES catalog_products (id),
    sku_key TEXT NOT NULL,
    sku TEXT NOT NULL,
    variant TEXT NOT NULL,
    PRIMARY KEY (product_id, sku_key)
);
CREATE INDEX IF NOT EXISTS catalog_skus_key ON catalog_skus (sku_key);
CREATE TABLE IF NOT EXISTS product_bindings (
    conversation_id TEXT PRIMARY KEY,
    sku TEXT NOT NULL,
    title TEXT NOT NULL,
    variant TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS support_tasks (
    conversation_id TEXT PRIMARY KEY,
    buyer TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'done')),
    category TEXT NOT NULL CHECK (category IN ('order', 'return', 'cancel', 'review', 'other')),
    note TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    actor TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS send_audit (
    request_id TEXT PRIMARY KEY,
    at TEXT NOT NULL,
    actor_id INTEGER NOT NULL REFERENCES users (id),
    actor TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('demo', 'live')),
    conversation_id TEXT NOT NULL,
    buyer TEXT NOT NULL,
    text TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','sent','simulated','rejected','unknown')),
    message_id TEXT,
    expected_message_id TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS session_user ON sessions (user_id);
CREATE INDEX IF NOT EXISTS session_expiry ON sessions (expires_at);
CREATE INDEX IF NOT EXISTS send_conversation ON send_audit (mode, conversation_id, expected_message_id);
"""


class StoreError(ValueError):
    """A validation or state error safe for the caller to display."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _row(row):
    if row is None:
        return None
    values = dict(row)
    if "active" in values:
        values["active"] = bool(values["active"])
    if "needs_review" in values:
        values["needs_review"] = bool(values["needs_review"])
    values.pop("password_hash", None)
    values.pop("source_key", None)
    return values


def _text(value, field, limit, required=True):
    if not isinstance(value, str):
        raise StoreError(f"{field}必须是文本。")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise StoreError(f"请检查{field}，长度最多为 {limit} 个字符。")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise StoreError(f"{field}含有无法识别的字符。") from None
    return value


def _username(value):
    value = _text(value, "用户名", 64).lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._@-]{1,63}", value):
        raise StoreError("用户名使用 2 至 64 位英文字母、数字或 ._@-。")
    return value


def _new_password_hash(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128 or not password.strip():
        raise StoreError("密码长度须为 12 至 128 个字符。")
    try:
        encoded = password.encode("utf-8")
    except UnicodeError:
        raise StoreError("密码含有无法识别的字符。") from None
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", encoded, salt, PASSWORD_ITERATIONS)
    return f"{salt.hex()}:{digest.hex()}"


def _valid_password(password, stored):
    if not isinstance(password, str) or not 1 <= len(password) <= 128:
        return False
    try:
        encoded = password.encode("utf-8")
    except UnicodeError:
        return False
    salt, expected = stored.split(":") if stored else ("00" * 16, "00" * 32)
    actual = hashlib.pbkdf2_hmac("sha256", encoded, bytes.fromhex(salt), PASSWORD_ITERATIONS)
    return hmac.compare_digest(actual, bytes.fromhex(expected)) and stored is not None


def _token_hash(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def _knowledge_fields(values):
    if not isinstance(values, dict):
        raise StoreError("请提交知识库条目。")
    title = _text(values.get("title"), "标题", 160)
    sku = _text(values.get("sku", ""), "SKU", 80, required=False)
    kind = _text(values.get("kind"), "资料类型", 40)
    body = _text(values.get("body", ""), "资料正文", 20_000, required=False)
    url = _https_url(values.get("url", ""), "资料链接")
    active = values.get("active", True)
    if not isinstance(active, bool):
        raise StoreError("请指定知识库条目是否启用。")
    if not body and not url:
        raise StoreError("请填写资料正文或链接。")
    return title, sku, kind, body, url, int(active), _now()


def _https_url(value, field):
    url = _text(value, field, 2048, required=False)
    if url:
        try:
            parsed = urlsplit(url)
            valid = (
                parsed.scheme == "https"
                and parsed.hostname
                and parsed.username is None
                and not any(char.isspace() or ord(char) < 32 for char in url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise StoreError(f"{field}须为有效的 HTTPS 地址。")
    return url


def _catalog_product_fields(product):
    if not isinstance(product, dict):
        raise StoreError("商品记录格式无效。")
    identifier = _text(product.get("id"), "商品编号", 128)
    title = _text(product.get("title"), "商品名称", 500)
    status = _text(product.get("status", ""), "商品状态", 60, required=False)
    source = _text(product.get("source"), "商品来源", 30)
    if source not in CATALOG_SOURCES:
        raise StoreError("商品来源须为 TikTok Shop 或领星。")
    url = _https_url(product.get("url", ""), "商品链接")
    image_url = _https_url(product.get("image_url", ""), "商品图片链接")
    skus = product.get("skus", [])
    if not isinstance(skus, list) or len(skus) > 1000:
        raise StoreError("商品 SKU 列表格式无效。")
    variants = {}
    for row in skus:
        if not isinstance(row, dict):
            raise StoreError("商品 SKU 格式无效。")
        sku = _text(row.get("sku"), "SKU", 80)
        variant = _text(row.get("variant", ""), "商品规格", 160, required=False)
        key = sku.casefold()
        if key in variants and variants[key] != (identifier, key, sku, variant):
            raise StoreError("同一商品的 SKU 对应了不同规格。")
        variants[key] = (identifier, key, sku, variant)
    return (identifier, title, status, source, url, image_url), list(variants.values())


def _update_schema(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(knowledge)")}
    for name, definition in (
        ("product_id", "TEXT NOT NULL DEFAULT ''"),
        ("source", "TEXT NOT NULL DEFAULT 'manual'"),
        ("source_key", "TEXT"),
        ("source_count", "INTEGER NOT NULL DEFAULT 0"),
        ("needs_review", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in columns:
            db.execute(f"ALTER TABLE knowledge ADD COLUMN {name} {definition}")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS knowledge_source_key ON knowledge (source, source_key)")
    columns = {row["name"] for row in db.execute("PRAGMA table_info(product_bindings)")}
    if "product_id" not in columns:
        db.execute("ALTER TABLE product_bindings ADD COLUMN product_id TEXT NOT NULL DEFAULT ''")


class Store:
    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise StoreError("工作台数据文件须由当前用户拥有，并设置为 0600 权限。")
        finally:
            os.close(fd)
        with self._db() as db:
            db.executescript(SCHEMA)
        with self._db(write=True) as db:
            _update_schema(db)

    @contextmanager
    def _db(self, write=False):
        db = sqlite3.connect(self.path, timeout=8)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def setup_required(self):
        with self._db() as db:
            return db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is None

    def create_initial_admin(self, username, display_name, password):
        fields = self._user_fields(username, display_name, password, "admin")
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None:
                raise StoreError("管理员已初始化，请登录。")
            return self._insert_user(db, fields)

    def authenticate(self, username, password):
        return _row(self._verified_user(username, password))

    def _verified_user(self, username, password):
        if not isinstance(username, str):
            return None
        username = username.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._@-]{1,63}", username):
            return None
        with self._db() as db:
            user = db.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        stored = user["password_hash"] if user is not None else None
        if _valid_password(password, stored) and user["active"]:
            return user
        return None

    def login(self, username, password):
        user = self._verified_user(username, password)
        if user is None:
            return None
        token = self._issue_session(user["id"], expected_password_hash=user["password_hash"])
        return (_row(user), token) if token is not None else None

    def create_session(self, user_id):
        return self._issue_session(user_id)

    def _issue_session(self, user_id, expected_password_hash=None):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with self._db(write=True) as db:
            current = db.execute(
                "SELECT password_hash FROM users WHERE id = ? AND active = 1", (user_id,)
            ).fetchone()
            if expected_password_hash is not None and (
                current is None or current["password_hash"] != expected_password_hash
            ):
                return None
            if current is None:
                raise StoreError("该员工账号已停用。")
            db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
            db.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                (_token_hash(token), user_id, now + SESSION_TTL_SECONDS),
            )
        return token

    def session_user(self, token):
        digest = _token_hash(token)
        if digest is None:
            return None
        with self._db() as db:
            return _row(db.execute(
                """SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
                   WHERE s.token_hash = ? AND s.expires_at > ? AND u.active = 1""",
                (digest, int(time.time())),
            ).fetchone())

    def end_session(self, token):
        digest = _token_hash(token)
        if digest is not None:
            with self._db(write=True) as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))

    def list_users(self):
        with self._db() as db:
            return [_row(row) for row in db.execute("SELECT * FROM users ORDER BY id")]

    def _user_fields(self, username, display_name, password, role):
        if not isinstance(role, str) or role not in ROLES:
            raise StoreError("请选择管理员或运营角色。")
        return _username(username), _text(display_name, "姓名", 80), role, _new_password_hash(password)

    def _insert_user(self, db, fields):
        try:
            row = db.execute(
                """INSERT INTO users (username, display_name, role, password_hash) VALUES (?, ?, ?, ?)
                   RETURNING *""",
                fields,
            ).fetchone()
        except sqlite3.IntegrityError:
            raise StoreError("此用户名已存在。") from None
        return _row(row)

    def create_user(self, username, display_name, password, role):
        fields = self._user_fields(username, display_name, password, role)
        with self._db(write=True) as db:
            return self._insert_user(db, fields)

    def update_user(self, user_id, actor_id, active=None, password=None):
        if active is not None and not isinstance(active, bool):
            raise StoreError("请指定员工账号是否启用。")
        if active is False and user_id == actor_id:
            raise StoreError("当前登录的管理员账号需保持启用。")
        password_hash = _new_password_hash(password) if password is not None else None
        with self._db(write=True) as db:
            actor = db.execute(
                "SELECT 1 FROM users WHERE id = ? AND role = 'admin' AND active = 1",
                (actor_id,),
            ).fetchone()
            if actor is None:
                raise StoreError("只有已启用的管理员可以修改员工账号。")
            target = db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if target is None:
                raise StoreError("未找到员工账号。")
            if active is False and target["role"] == "admin" and target["active"]:
                admins = db.execute(
                    "SELECT count(*) FROM users WHERE role = 'admin' AND active = 1"
                ).fetchone()[0]
                if admins <= 1:
                    raise StoreError("工作台至少需要一个已启用的管理员。")
            result = db.execute(
                """UPDATE users SET active = coalesce(?, active), password_hash = coalesce(?, password_hash)
                   WHERE id = ? RETURNING *""",
                (active, password_hash, user_id),
            ).fetchone()
            if active is False or password_hash is not None:
                db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            return _row(result)

    def list_knowledge(self, active_only=False):
        with self._db() as db:
            return [_row(row) for row in db.execute(
                """SELECT * FROM knowledge WHERE (? = 0 OR (
                       active = 1 AND needs_review = 0 AND kind NOT IN ('template', 'rule')
                   ))
                   ORDER BY updated_at DESC, id DESC""",
                (active_only,),
            )]

    def draft_knowledge(self, product):
        if not product or not product.get("sku"):
            return []
        sku = product["sku"]
        catalog_match = self.get_product_sku(sku, product.get("product_id", ""))
        product_id = catalog_match["product_id"] if catalog_match else ""
        return [dict(item, sku=sku) for item in self.list_knowledge(active_only=True)
                if item["source"] != "lingxing" and item["kind"] not in {"领星SKU映射", "catalog_audit"} and (
                    (item["sku"].casefold() == sku.casefold() and item["product_id"] in {"", product_id})
                    or (not item["sku"] and product_id and item["product_id"] == product_id)
                )]

    def create_knowledge(self, item_dict):
        fields = _knowledge_fields(item_dict)
        with self._db(write=True) as db:
            product_id = _text(item_dict.get("product_id", ""), "商品编号", 128, required=False)
            if product_id and not self._catalog_entry_exists(db, product_id, fields[1]):
                raise StoreError("知识条目所选商品或 SKU 无效。")
            return _row(db.execute(
                """INSERT INTO knowledge (title, sku, kind, body, url, active, updated_at, product_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *""",
                (*fields, product_id),
            ).fetchone())

    def update_knowledge(self, item_id, item_dict):
        if not isinstance(item_dict, dict):
            raise StoreError("请提交知识库条目。")
        with self._db(write=True) as db:
            current = _row(db.execute("SELECT * FROM knowledge WHERE id = ?", (item_id,)).fetchone())
            if current is None:
                raise StoreError("未找到该知识库条目。")
            fields = _knowledge_fields(current | item_dict)
            product_id = _text(item_dict.get("product_id", current["product_id"]), "商品编号", 128,
                               required=False)
            if current["source"] != "manual" and (product_id != current["product_id"] or fields[1] != current["sku"]):
                raise StoreError("已导入知识的商品和 SKU 必须与原始来源一致。")
            if current["kind"] == "catalog_audit" and fields[2] != "catalog_audit":
                raise StoreError("来源与待确认项仅供内部查看，请保留原资料类型。")
            if product_id and not self._catalog_entry_exists(db, product_id, fields[1]):
                raise StoreError("知识条目所选商品或 SKU 无效。")
            needs_review = current["needs_review"]
            if needs_review and fields[5]:
                if item_dict.get("reviewed") is not True or not fields[3]:
                    raise StoreError("请核对资料内容并勾选审核确认后再启用。")
                if current["source"] == "history" and fields[3] == current["body"]:
                    raise StoreError("请核实并填写可直接回复的正式答案，再启用这条会话知识。")
                needs_review = False
            return _row(db.execute(
                """UPDATE knowledge SET title = ?, sku = ?, kind = ?, body = ?, url = ?, active = ?,
                   updated_at = ?, product_id = ?, needs_review = ? WHERE id = ? RETURNING *""",
                (*fields, product_id, int(needs_review), item_id),
            ).fetchone())

    def list_products(self):
        with self._db() as db:
            products = {row["id"]: dict(row, skus=[]) for row in db.execute(
                "SELECT * FROM catalog_products ORDER BY title COLLATE NOCASE, id"
            )}
            for row in db.execute("SELECT product_id, sku, variant FROM catalog_skus ORDER BY sku_key"):
                products[row["product_id"]]["skus"].append({"sku": row["sku"], "variant": row["variant"]})
            return list(products.values())

    def get_product_sku(self, sku, product_id=""):
        with self._db() as db:
            rows = db.execute(
                """SELECT v.product_id, v.sku, v.variant, p.title FROM catalog_skus v
                   JOIN catalog_products p ON p.id = v.product_id
                   WHERE v.sku_key = ? AND p.status <> 'DRAFT' AND (? = '' OR v.product_id = ?) LIMIT 2""",
                (sku.casefold(), product_id, product_id),
            ).fetchall()
            return dict(rows[0]) if len(rows) == 1 else None

    @staticmethod
    def _catalog_entry_exists(db, product_id, sku):
        if sku:
            return db.execute("SELECT 1 FROM catalog_skus WHERE product_id = ? AND sku_key = ?",
                              (product_id, sku.casefold())).fetchone() is not None
        return db.execute("SELECT 1 FROM catalog_products WHERE id = ?", (product_id,)).fetchone() is not None

    def import_knowledge(self, snapshot):
        if not isinstance(snapshot, dict):
            raise StoreError("导入文件格式无效。")
        products = snapshot.get("products", [])
        entries = snapshot.get("entries", [])
        if not isinstance(products, list) or not isinstance(entries, list):
            raise StoreError("导入文件须包含商品和知识条目列表。")
        imported = {"products": 0, "entries": 0, "pending_review": 0, "unmatched_entries": 0}
        with self._db(write=True) as db:
            for source in products:
                product, skus = _catalog_product_fields(source)
                current = db.execute("SELECT source FROM catalog_products WHERE id = ?", (product[0],)).fetchone()
                prefer_existing = current is not None and current["source"] == "tiktok_shop" and product[3] == "lingxing"
                if not prefer_existing:
                    db.execute(
                        """INSERT INTO catalog_products VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT(id) DO UPDATE SET title = excluded.title, status = excluded.status,
                           source = excluded.source, url = excluded.url, image_url = excluded.image_url""", product,
                    )
                db.executemany(
                    """INSERT INTO catalog_skus VALUES (?, ?, ?, ?)
                       ON CONFLICT(product_id, sku_key) DO UPDATE SET sku = excluded.sku, variant = excluded.variant
                       WHERE ? = 0""", [(*sku, int(prefer_existing)) for sku in skus],
                )
                imported["products"] += 1
            for entry in entries:
                self._import_knowledge_entry(db, entry, imported)
        return imported

    def _import_knowledge_entry(self, db, entry, imported):
        if not isinstance(entry, dict):
            raise StoreError("导入的知识条目格式无效。")
        source = _text(entry.get("source"), "知识来源", 30)
        if source not in IMPORT_SOURCES:
            raise StoreError("导入文件含有无法核对的知识来源。")
        key = _text(entry.get("source_key"), "来源编号", 300)
        count = entry.get("source_count", 1)
        if type(count) is not int or not 1 <= count <= 10_000:
            raise StoreError("知识来源数量无效。")
        pending = source in {"history", "catalog_review"}
        fields = _knowledge_fields(dict(entry, active=not pending))
        product_id = _text(entry.get("product_id", ""), "商品编号", 128, required=False)
        sku = fields[1]
        if not product_id and sku:
            matches = db.execute("SELECT product_id FROM catalog_skus WHERE sku_key = ? LIMIT 2",
                                 (sku.casefold(),)).fetchall()
            if len(matches) == 1:
                product_id = matches[0]["product_id"]
        if not product_id or not self._catalog_entry_exists(db, product_id, sku):
            imported["unmatched_entries"] += 1
            return
        catalog = db.execute("SELECT status FROM catalog_products WHERE id = ?", (product_id,)).fetchone()
        if not pending and catalog["status"] == "DRAFT":
            imported["unmatched_entries"] += 1
            return
        row = db.execute(
            """INSERT INTO knowledge (title, sku, kind, body, url, active, updated_at, product_id,
                                       source, source_key, source_count, needs_review)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(source, source_key) DO NOTHING RETURNING id""",
            (*fields, product_id, source, key, count, int(pending)),
        ).fetchone()
        if row is not None:
            imported["entries"] += 1
            imported["pending_review"] += int(pending)

    def get_product_binding(self, conversation_id):
        with self._db() as db:
            return _row(db.execute(
                "SELECT sku, title, variant, product_id FROM product_bindings WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone())

    def list_product_bindings(self):
        with self._db() as db:
            return {
                row["conversation_id"]: {field: row[field] for field in ("sku", "title", "variant", "product_id")}
                for row in db.execute("SELECT * FROM product_bindings")
            }

    def set_product_binding(self, conversation_id, product_or_none):
        conversation_id = _text(conversation_id, "会话编号", 128)
        if product_or_none is None:
            with self._db(write=True) as db:
                db.execute("DELETE FROM product_bindings WHERE conversation_id = ?", (conversation_id,))
            return None
        if not isinstance(product_or_none, dict):
            raise StoreError("请指定会话关联的商品。")
        sku = _text(product_or_none.get("sku"), "SKU", 80)
        title = _text(product_or_none.get("title"), "商品名称", 160)
        variant = _text(product_or_none.get("variant", ""), "商品规格", 160, required=False)
        product_id = _text(product_or_none.get("product_id", ""), "商品编号", 128, required=False)
        with self._db(write=True) as db:
            return _row(db.execute(
                """INSERT INTO product_bindings (conversation_id, sku, title, variant, product_id) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(conversation_id) DO UPDATE SET sku = excluded.sku, title = excluded.title,
                   variant = excluded.variant, product_id = excluded.product_id RETURNING sku, title, variant, product_id""",
                (conversation_id, sku, title, variant, product_id),
            ).fetchone())

    def list_audit(self):
        with self._db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM send_audit ORDER BY at DESC, rowid DESC")]

    def list_support_tasks(self):
        with self._db() as db:
            return [dict(row) for row in db.execute(
                """SELECT * FROM support_tasks
                   ORDER BY status = 'open' DESC, updated_at DESC, conversation_id"""
            )]

    def get_support_task(self, conversation_id):
        with self._db() as db:
            return _row(db.execute("SELECT * FROM support_tasks WHERE conversation_id = ?", (conversation_id,)).fetchone())

    def put_support_task(self, conversation_id, buyer, actor, values):
        status = _text(values.get("status"), "工单状态", 12)
        category = _text(values.get("category"), "工单类型", 12)
        note = _text(values.get("note", ""), "工单备注", 500, required=False)
        if status not in TASK_STATUSES or category not in TASK_CATEGORIES:
            raise StoreError("请选择有效的工单状态和类型。")
        buyer = _text(buyer, "买家名称", 200)
        actor = _text(actor, "操作人", 120)
        now = _now()
        with self._db(write=True) as db:
            return _row(db.execute(
                """INSERT INTO support_tasks (conversation_id, buyer, status, category, note, created_at, updated_at, actor)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(conversation_id) DO UPDATE SET status = excluded.status, category = excluded.category,
                   note = excluded.note, updated_at = excluded.updated_at, actor = excluded.actor
                   RETURNING *""",
                (conversation_id, buyer, status, category, note, now, now, actor),
            ).fetchone())

    def get_send(self, request_id):
        with self._db() as db:
            return _row(db.execute("SELECT * FROM send_audit WHERE request_id = ?", (request_id,)).fetchone())

    def begin_send(self, request_id, actor_user_dict, conversation_id, buyer, text, mode, expected_message_id):
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", request_id):
            raise StoreError("发送请求编号无效。")
        if mode not in ("demo", "live"):
            raise StoreError("发送模式无效。")
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise StoreError("回复须为 1 至 2000 个字符。")
        _text(text, "回复", 2000)
        conversation_id = _text(conversation_id, "会话编号", 128)
        buyer = _text(buyer, "买家名称", 160)
        expected_message_id = _text(expected_message_id or "", "上一条消息编号", 128, required=False)
        actor_id = actor_user_dict["id"]
        with self._db(write=True) as db:
            existing = db.execute("SELECT * FROM send_audit WHERE request_id = ?", (request_id,)).fetchone()
            if existing is not None:
                requested = (actor_id, mode, conversation_id, text, expected_message_id)
                previous = tuple(existing[k] for k in (
                    "actor_id", "mode", "conversation_id", "text", "expected_message_id"
                ))
                if previous != requested:
                    raise StoreError("发送请求编号已被用于其他操作。")
                return dict(existing), False
            actor = db.execute("SELECT display_name FROM users WHERE id = ? AND active = 1", (actor_id,)).fetchone()
            if actor is None:
                raise StoreError("该员工账号已停用。")
            busy = db.execute(
                """SELECT 1 FROM send_audit WHERE mode = ? AND conversation_id = ?
                   AND (status = 'pending' OR (status != 'rejected' AND expected_message_id = ?))""",
                (mode, conversation_id, expected_message_id),
            ).fetchone()
            if busy is not None:
                raise StoreError("此会话已有发送记录。请刷新会话，核对最新消息后再操作。")
            entry = db.execute(
                """INSERT INTO send_audit
                   (request_id, at, actor_id, actor, mode, conversation_id, buyer, text, status, expected_message_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?) RETURNING *""",
                (request_id, _now(), actor_id, actor["display_name"], mode, conversation_id, buyer, text, expected_message_id),
            ).fetchone()
            return dict(entry), True

    def finish_send(self, request_id, status, message_id=None):
        if not isinstance(status, str) or status not in FINAL_SEND_STATUSES:
            raise StoreError("发送状态无效。")
        if (status in ("sent", "simulated")) != bool(message_id):
            raise StoreError("发送成功须有消息编号。")
        with self._db(write=True) as db:
            entry = db.execute("SELECT * FROM send_audit WHERE request_id = ?", (request_id,)).fetchone()
            if entry is None:
                raise StoreError("未找到发送记录。")
            if entry["status"] != "pending":
                if entry["status"] == status and entry["message_id"] == message_id:
                    return dict(entry)
                raise StoreError("该发送记录已有结果。")
            return dict(db.execute(
                "UPDATE send_audit SET status = ?, message_id = ? WHERE request_id = ? RETURNING *",
                (status, message_id, request_id),
            ).fetchone())
