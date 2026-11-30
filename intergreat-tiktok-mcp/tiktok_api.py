import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


_HOST = "https://open-api.tiktokglobalshop.com"
_SHOP_ID = "7494300855555622484"
_REGION = "US"
_SHOP_LIST_PATH = "/authorization/202309/shops"
_REFRESH_URL = "https://auth.tiktok-shops.com/api/v2/token/refresh"
_CREDENTIALS_ENV = "INTERGREAT_TIKTOK_CREDENTIALS_FILE"
_DEFAULT_CREDENTIALS = Path.home() / ".config/intergreat-tiktok-mcp/credentials.json"
_CREDENTIAL_FIELDS = ("app_key", "app_secret", "access_token")
_BINDING_FIELDS = ("verified_shop_cipher", "verified_conversation_id")
_REFRESH_FIELDS = ("refresh_token", "access_token_expire_in", "refresh_token_expire_in")
_MAX_CREDENTIAL_BYTES = 32_768
_MAX_RESPONSE_BYTES = 2_097_152
_TIMEOUT_SECONDS = 15


class TikTokApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPEN_HTTPS = build_opener(_NoRedirect()).open
_OPEN_REFRESH = build_opener(ProxyHandler({}), _NoRedirect()).open


def credential_file_path():
    return Path(os.environ.get(_CREDENTIALS_ENV) or _DEFAULT_CREDENTIALS).expanduser()


def _credentials(path, *, extra_fields=()):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            info = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise TikTokApiError(
                    "invalid_credentials",
                    "Use a regular TikTok credentials file owned by your user with mode 0600.",
                )
            payload = file.read(_MAX_CREDENTIAL_BYTES + 1)
    except FileNotFoundError:
        raise TikTokApiError(
            "missing_credentials",
            "No TikTok Open API credentials file was found for this MCP server.",
        ) from None
    except OSError:
        raise TikTokApiError(
            "invalid_credentials", "The TikTok Open API credentials file could not be read."
        ) from None

    try:
        if len(payload) > _MAX_CREDENTIAL_BYTES:
            raise ValueError
        data = json.loads(payload)
    except (ValueError, UnicodeError, RecursionError):
        raise TikTokApiError(
            "invalid_credentials", "The TikTok Open API credentials file must contain valid JSON."
        ) from None

    if not isinstance(data, dict) or any(
        not isinstance(data.get(field), str) or not re.fullmatch(r"[!-~]+", data[field])
        for field in _CREDENTIAL_FIELDS
    ):
        raise TikTokApiError(
            "invalid_credentials",
            "The TikTok credentials file requires app_key, app_secret, and access_token.",
        )
    if any(field in data for field in _REFRESH_FIELDS) and not _valid_refresh_metadata(data):
        raise TikTokApiError("invalid_credentials", "The saved TikTok refresh credentials are incomplete or invalid.")
    fields = (*_CREDENTIAL_FIELDS, *_BINDING_FIELDS, *_REFRESH_FIELDS, *extra_fields)
    return {field: data[field] for field in fields if field in data}


def _valid_refresh_metadata(data):
    token = data.get("refresh_token")
    return (
        isinstance(token, str)
        and re.fullmatch(r"[!-~]{1,4096}", token) is not None
        and all(type(data.get(field)) is int and data[field] > 0 for field in _REFRESH_FIELDS[1:])
    )


def _needs_refresh(credentials):
    return "refresh_token" in credentials and credentials["access_token_expire_in"] <= int(time.time())


@contextmanager
def _refresh_lock(path):
    lock_path = path.with_name(f".{path.name}.refresh.lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise TikTokApiError("invalid_credentials", "The TikTok refresh lock file is unsafe.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _replace_credentials(path, credentials):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            os.fchmod(file.fileno(), 0o600)
            json.dump(credentials, file)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink()


def _refresh_credentials(credentials):
    now = int(time.time())
    if credentials["refresh_token_expire_in"] <= now:
        raise TikTokApiError("refresh_expired", "The TikTok seller authorization has expired. Authorize it again.")
    query = urlencode({
        "app_key": credentials["app_key"],
        "app_secret": credentials["app_secret"],
        "refresh_token": credentials["refresh_token"],
        "grant_type": "refresh_token",
    })
    request = Request(f"{_REFRESH_URL}?{query}", headers={"Accept": "application/json"})
    try:
        with _OPEN_REFRESH(request, timeout=_TIMEOUT_SECONDS) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise ValueError
        result = json.loads(raw)
    except HTTPError as error:
        with error:
            raise _rejected("token_refresh", http_status=error.code, api_code=_http_error_api_code(error)) from None
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        raise TikTokApiError("refresh_failed", "Could not verify the TikTok token refresh response.") from None

    if not isinstance(result, dict) or type(result.get("code")) is not int:
        raise TikTokApiError("refresh_failed", "TikTok returned an invalid token refresh response.")
    if result["code"] != 0:
        raise _rejected("token_refresh", api_code=result["code"])
    data = result.get("data")
    if not isinstance(data, dict) or type(data.get("user_type")) is not int or data["user_type"] != 0:
        raise TikTokApiError("refresh_failed", "TikTok did not return a seller token.")
    if "granted_scopes" in data and (
        not isinstance(data["granted_scopes"], list) or "seller.customer_service" not in data["granted_scopes"]
    ):
        raise TikTokApiError("not_authorized", "The refreshed seller token lacks Customer Service permission.")
    token = data.get("access_token")
    if (
        not isinstance(token, str)
        or not re.fullmatch(r"[!-~]{1,4096}", token)
        or not _valid_refresh_metadata(data)
        or any(data[field] <= now for field in _REFRESH_FIELDS[1:])
    ):
        raise TikTokApiError("refresh_failed", "TikTok returned incomplete or expired refresh credentials.")
    return dict(credentials, access_token=token, **{field: data[field] for field in _REFRESH_FIELDS})


def _json(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _signature(secret, path, query, body):
    # TikTok signs the raw query values and the same JSON bytes sent over HTTPS.
    parameters = "".join(key + value for key, value in sorted(query.items()))
    key = secret.encode("utf-8")
    content = key + (path + parameters).encode("utf-8") + body + key
    return hmac.new(key, content, hashlib.sha256).hexdigest()


def _conversation_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", value):
        raise TikTokApiError(
            "invalid_input", "Use the numeric TikTok buyer conversation ID as a string."
        )
    return value


def _unverified_response(write):
    if write:
        return TikTokApiError(
            "outcome_unknown",
            "The send outcome is unknown. Check the buyer conversation before any retry.",
        )
    return TikTokApiError("api_unavailable", "Could not verify a response from the TikTok Open API.")


def _http_error_api_code(error):
    try:
        result = json.loads(error.read(8192))
        if isinstance(result, dict) and type(result.get("code")) is int:
            return result["code"]
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        pass
    return None


def _rejected(path, http_status=None, api_code=None):
    if path == _SHOP_LIST_PATH and (http_status in (401, 403) or api_code == 105005):
        status = "shop_lookup_denied"
    elif http_status in (401, 403) or api_code in (105001, 105002, 105005, 45102007):
        status = "not_authorized"
    else:
        status = "api_rejected"
    details = []
    if http_status is not None:
        details.append(f"HTTP {http_status}")
    if api_code is not None:
        details.append(f"API code {api_code}")
    return TikTokApiError(status, f"TikTok rejected the request ({', '.join(details)}).")


class TikTokShopClient:
    def __init__(self, app_key, app_secret, access_token, *, verified_shop_cipher=None, verified_conversation_id=None):
        self._app_key = app_key
        self._app_secret = app_secret
        self._access_token = access_token
        if verified_shop_cipher is not None or verified_conversation_id is not None:
            if (
                not isinstance(verified_shop_cipher, str)
                or not re.fullmatch(r"[!-~]{1,4096}", verified_shop_cipher)
                or not isinstance(verified_conversation_id, str)
                or not re.fullmatch(r"[1-9][0-9]{0,31}", verified_conversation_id)
            ):
                raise TikTokApiError("invalid_credentials", "The verified shop binding is invalid or incomplete.")
        self._verified_shop_cipher = verified_shop_cipher
        self._verified_conversation_id = verified_conversation_id

    @classmethod
    def from_file(cls):
        path = credential_file_path()
        credentials = _credentials(path)
        if _needs_refresh(credentials):
            try:
                with _refresh_lock(path):
                    credentials = _credentials(path)
                    if _needs_refresh(credentials):
                        refreshed = _refresh_credentials(credentials)
                        current = _credentials(path)
                        if current == credentials:
                            _replace_credentials(path, refreshed)
                            credentials = refreshed
                        else:
                            credentials = current
                            if _needs_refresh(credentials):
                                raise TikTokApiError("refresh_failed", "TikTok credentials changed during refresh. Verify them before retrying.")
            except OSError:
                raise TikTokApiError("refresh_failed", "Could not safely store refreshed TikTok credentials.") from None
        fields = (*_CREDENTIAL_FIELDS, *_BINDING_FIELDS)
        return cls(**{field: credentials[field] for field in fields if field in credentials})

    def _request(self, method, path, shop_cipher=None, payload=None, *, query_params=None):
        query = {"app_key": self._app_key, "timestamp": str(int(time.time()))}
        if shop_cipher is not None:
            query["shop_cipher"] = shop_cipher
        if query_params is not None:
            reserved = {"app_key", "timestamp", "sign", "shop_cipher", "access_token"}
            if not isinstance(query_params, dict) or any(
                not isinstance(key, str)
                or not re.fullmatch(r"[a-z][a-z0-9_]*", key)
                or key in reserved
                or not isinstance(value, str)
                for key, value in query_params.items()
            ):
                raise TikTokApiError("invalid_input", "Invalid TikTok API query parameters.")
            query.update(query_params)
        body = b"" if payload is None else _json(payload).encode("utf-8")
        query["sign"] = _signature(self._app_secret, path, query, body)
        request = Request(
            f"{_HOST}{path}?{urlencode(query)}",
            data=body if payload is not None else None,
            headers={"content-type": "application/json", "x-tts-access-token": self._access_token},
            method=method,
        )

        write = method == "POST"
        try:
            with _OPEN_HTTPS(request, timeout=_TIMEOUT_SECONDS) as response:
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
        except HTTPError as error:
            with error:
                if 400 <= error.code < 500 and error.code != 408:
                    raise _rejected(path, http_status=error.code, api_code=_http_error_api_code(error)) from None
                raise _unverified_response(write) from None
        except (URLError, OSError, http.client.HTTPException):
            raise _unverified_response(write) from None

        try:
            if len(raw) > _MAX_RESPONSE_BYTES:
                raise ValueError
            result = json.loads(raw)
        except (ValueError, UnicodeError, RecursionError):
            raise _unverified_response(write) from None

        if not isinstance(result, dict) or type(result.get("code")) is not int:
            raise _unverified_response(write)
        code = result["code"]
        if code:
            if write and code in (36009003, 45101001):
                raise _unverified_response(write)
            raise _rejected(path, api_code=code)
        if not isinstance(result.get("data"), dict):
            raise _unverified_response(write)
        return result["data"]

    def _authorized_shop(self):
        try:
            shops = self._request("GET", _SHOP_LIST_PATH).get("shops")
        except TikTokApiError as error:
            if error.status != "shop_lookup_denied" or self._verified_shop_cipher is None:
                raise
            return {
                "id": _SHOP_ID,
                "region": _REGION,
                "cipher": self._verified_shop_cipher,
                "conversation_probe": self._verified_conversation_id,
            }
        if not isinstance(shops, list):
            raise _unverified_response(False)
        matches = [
            shop for shop in shops
            if isinstance(shop, dict) and shop.get("id") == _SHOP_ID and shop.get("region") == _REGION
        ]
        if len(matches) != 1:
            raise TikTokApiError(
                "not_authorized", "The seller token did not resolve to the INTERGREAT US shop."
            )
        shop = matches[0]
        if not isinstance(shop.get("cipher"), str) or not shop["cipher"]:
            raise _unverified_response(False)
        return shop

    def _conversation(self, shop, conversation_id):
        path = f"/customer_service/202601/conversations/{conversation_id}"
        result = self._request("GET", path, shop_cipher=shop["cipher"])
        conversation = result.get("conversation")
        if not isinstance(conversation, dict) or conversation.get("id") != conversation_id:
            raise TikTokApiError("not_authorized", "Could not verify the conversation in INTERGREAT US.")
        return conversation

    def check_authorization(self, conversation_id=None):
        if conversation_id is not None:
            conversation_id = _conversation_id(conversation_id)
        shop = self._authorized_shop()
        result = {
            "status": "shop_authorized",
            "shop_id": shop["id"],
            "shop_name": "INTERGREAT",
            "region": shop["region"],
        }
        if "conversation_probe" in shop:
            result["verification_method"] = "pinned_shop_conversation"
            if conversation_id is None:
                conversation_id = shop["conversation_probe"]
        if conversation_id is not None:
            conversation = self._conversation(shop, conversation_id)
            can_send = conversation.get("can_send_message")
            result.update(
                status="conversation_verified",
                conversation_id=conversation_id,
                can_send_message=can_send if isinstance(can_send, bool) else None,
            )
        return result

    def send_text(self, conversation_id, text):
        conversation_id = _conversation_id(conversation_id)
        if not isinstance(text, str) or not text.strip() or len(text) > 2000:
            raise TikTokApiError("invalid_input", "Use between 1 and 2,000 characters of message text.")
        try:
            text.encode("utf-8")
        except UnicodeError:
            raise TikTokApiError("invalid_input", "The message contains invalid Unicode.") from None
        shop = self._authorized_shop()
        conversation = self._conversation(shop, conversation_id)
        if conversation.get("can_send_message") is False:
            raise TikTokApiError("send_not_allowed", "TikTok reports that this conversation cannot be replied to.")

        result = self._request(
            "POST",
            f"/customer_service/202606/conversations/{conversation_id}/messages",
            shop_cipher=shop["cipher"],
            payload={"type": "TEXT", "content": _json({"content": text}), "sender_role": "CUSTOMER_SERVICE"},
        )
        message_id = result.get("message_id")
        if not isinstance(message_id, str) or not re.fullmatch(r"[1-9][0-9]{0,31}", message_id):
            raise _unverified_response(True)
        return {"message_id": message_id}
