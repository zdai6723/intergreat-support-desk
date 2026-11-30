"""Read-only order and parcel views for the buyer in a TikTok conversation."""
import json
import re
import threading
import time
from copy import deepcopy

from adapters import (
    TikTokApiError,
    TikTokShopClient,
    _CONVERSATIONS,
    _conversation_id,
    _iso_time,
    _message_role,
    _shop_image_url,
)


_ORDER_SEARCH = "/order/202309/orders/search"
_ORDER_DETAIL = "/order/202309/orders"
_ORDER_WINDOW_DAYS = 90
_ORDER_PAGE_SIZE = "20"
_ORDER_PAGE_LIMIT = 3
_REFERENCE_PAGE_LIMIT = 3
_REFERENCE_LIMIT = 10
_ID = re.compile(r"[1-9][0-9]{0,31}")
_BUYER_ID = re.compile(r"[!-~]{1,128}")
_TRACKING_NUMBER = re.compile(r"[A-Za-z0-9_.\-/]{1,64}")
_STATUS = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
_PAYMENT_AMOUNT = re.compile(r"[0-9]{1,18}(?:\.[0-9]{1,8})?")
_PAYMENT_CURRENCY = re.compile(r"[A-Z]{3}")
_TRACKING_TTL = 8 * 60 * 60
_TRACKING_INTERVAL = 0.2
_TRACKING_CACHE_LIMIT = 512
_TRACKING_CACHE = {}
_TRACKING_LOCK = threading.Lock()
_tracking_last_query = None
_TRACK_ACTIONS = {
    "pkg_created": ("PROCESSING", "包裹已创建"),
    "pkg_shipped": ("AWAITING_COLLECTION", "卖家备货，等待承运商揽收"),
    "pickup_start": ("AWAITING_COLLECTION", "承运商正在安排揽收"),
    "pickup_success": ("IN_TRANSIT", "包裹已揽收"),
    "pickup_station_in": ("IN_TRANSIT", "包裹已到达揽收站"),
    "sc_inbound": ("IN_TRANSIT", "包裹已到达承运商处理中心"),
    "sc_outbound": ("IN_TRANSIT", "包裹已离开承运商处理中心"),
    "transport_intransit": ("IN_TRANSIT", "包裹运输中"),
    "delivery_start": ("OUT_FOR_DELIVERY", "包裹派送中"),
    "delivery_exception": ("DELIVERY_EXCEPTION", "派送出现异常"),
    "sign_failure": ("DELIVERY_EXCEPTION", "包裹未能送达"),
    "signed_personally": ("DELIVERED", "包裹已签收"),
    "pkg_damaged": ("DELIVERY_EXCEPTION", "承运商报告包裹破损"),
    "pkg_lost": ("DELIVERY_EXCEPTION", "承运商报告包裹丢失"),
    "unreachable_returning": ("RETURNING", "包裹正在退回"),
    "unreachable_returned": ("RETURNED", "包裹已退回"),
    "pkg_cancelled": ("CANCELLED", "包裹配送已取消"),
}
_ORDER_PERMISSION = "订单查询需要 TikTok Shop 的订单信息权限（seller.order.info）。"
_TRACKING_PERMISSION = "物流轨迹需要 TikTok Shop 的物流权限（seller.logistics）。"


def _text(value, limit=160):
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _valid_id(value):
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _valid_buyer_id(value):
    return isinstance(value, str) and _BUYER_ID.fullmatch(value) is not None


def _status(value):
    return value if isinstance(value, str) and _STATUS.fullmatch(value) else ""


def _tracking_number(value):
    return value if isinstance(value, str) and _TRACKING_NUMBER.fullmatch(value) else ""


def _permission_error(error):
    summary = str(error)
    if re.search(r"\bAPI code 105005\b", summary):
        return True
    if re.search(r"\bAPI code 10500[12]\b", summary):
        return False
    return error.status in {"not_authorized", "shop_lookup_denied"} and (
        "HTTP 401" in summary or "HTTP 403" in summary
    )


def _records(data, field):
    values = data.get(field, [])
    if not isinstance(values, list):
        raise TikTokApiError("api_unavailable", "TikTok 返回了无法核对的列表数据。")
    return [item for item in values if isinstance(item, dict)]


def _next_page(data, seen):
    cursor = data.get("next_page_token", "")
    if not isinstance(cursor, str) or len(cursor) > 4096:
        raise TikTokApiError("api_unavailable", "TikTok 返回了无效的分页信息。")
    if not cursor or cursor in seen:
        return ""
    seen.add(cursor)
    return cursor


def _conversation_buyer(conversation):
    participants = conversation.get("participants")
    if not isinstance(participants, list):
        return ""
    buyers = [
        person.get("user_id") for person in participants
        if isinstance(person, dict) and person.get("role") == "BUYER"
    ]
    if len(buyers) != 1 or not _valid_buyer_id(buyers[0]):
        return ""
    return buyers[0]


def _buyer_context(conversation_id):
    identifier = _conversation_id(conversation_id)
    client = TikTokShopClient.from_file()
    shop = client._authorized_shop()
    conversation = client._conversation(shop, identifier)
    return client, shop["cipher"], identifier, _conversation_buyer(conversation)


def _owned_by(order, buyer_id):
    # TikTok v202309 documents user_id. Accommodate the buyer_uid alias only
    # when every supplied identity agrees with the verified participant.
    values = [order[field] for field in ("user_id", "buyer_uid") if field in order]
    return bool(values) and all(_valid_buyer_id(value) and value == buyer_id for value in values)


def _reference_ids(client, cipher, conversation_id):
    references = {}
    cursor = ""
    seen = set()
    for _ in range(_REFERENCE_PAGE_LIMIT):
        params = {"page_size": "10", "sort_order": "DESC", "sort_field": "index"}
        if cursor:
            params["page_token"] = cursor
        data = client._request(
            "GET", f"{_CONVERSATIONS}/{conversation_id}/messages",
            shop_cipher=cipher, query_params=params,
        )
        for message in _records(data, "messages"):
            kind, role = message.get("type"), _message_role(message)
            if message.get("is_visible") is False or not isinstance(kind, str):
                continue
            buyer_card = role == "BUYER" and kind in {"ORDER_CARD", "LOGISTICS_CARD", "RETURN_REFUND_CARD"}
            entered_via_order = kind == "BUYER_ENTER_FROM_ORDER" and role in {"BUYER", "SYSTEM"}
            if not (buyer_card or entered_via_order):
                continue
            content = message.get("content")
            try:
                content = json.loads(content) if isinstance(content, str) and len(content) <= 8192 else None
            except (ValueError, RecursionError):
                continue
            order_id = content.get("order_id") if isinstance(content, dict) else None
            if _valid_id(order_id):
                references[order_id] = None
            if len(references) >= _REFERENCE_LIMIT:
                return list(references)
        cursor = _next_page(data, seen)
        if not cursor:
            break
    return list(references)


def _sorted_buyer_orders(client, cipher, buyer_id, target_id=None):
    now = int(time.time())
    start = now - _ORDER_WINDOW_DAYS * 86400
    payload = {"buyer_user_id": buyer_id, "create_time_ge": start, "create_time_lt": now + 1}
    cursor = ""
    seen = set()
    orders = {}
    for _ in range(_ORDER_PAGE_LIMIT):
        params = {"page_size": _ORDER_PAGE_SIZE, "sort_field": "create_time", "sort_order": "DESC"}
        if cursor:
            params["page_token"] = cursor
        data = client._request(
            "POST", _ORDER_SEARCH, shop_cipher=cipher, payload=payload, query_params=params,
        )
        for order in _records(data, "orders"):
            identifier = order.get("id")
            if not _valid_id(identifier) or not _owned_by(order, buyer_id):
                continue
            created = order.get("create_time")
            if type(created) is int and not start <= created <= now:
                continue
            if target_id == identifier:
                return [order], False
            if target_id is None:
                orders.setdefault(identifier, order)
        cursor = _next_page(data, seen)
        if not cursor:
            break
    return sorted(orders.values(), key=lambda order: _iso_time(order.get("create_time")), reverse=True), bool(cursor)


def _card_orders(client, cipher, buyer_id, identifiers):
    if not identifiers:
        return []
    data = client._request(
        "GET", _ORDER_DETAIL, shop_cipher=cipher, query_params={"ids": ",".join(identifiers)},
    )
    matches = {}
    for order in _records(data, "orders"):
        order_id = order.get("id")
        if order_id in identifiers and _owned_by(order, buyer_id):
            matches.setdefault(order_id, order)
    return [matches[order_id] for order_id in identifiers if order_id in matches]


def _line_items(order):
    return _records(order, "line_items")


def _items(order):
    result = {}
    seen_ids = {}
    lines = _line_items(order)
    identities_complete = bool(lines) and len(lines) == len(order["line_items"])
    for line in lines:
        name = _text(line.get("product_name"), 300)
        raw_sku = line.get("seller_sku")
        sku = _text(raw_sku, 100)
        variant = _text(line.get("sku_name"))
        product_id = line.get("product_id")
        product_id = product_id if _valid_id(product_id) else ""
        if not product_id or not sku or sku != raw_sku.strip():
            identities_complete = False
        line_id = line.get("id")
        if _valid_id(line_id):
            identity = (product_id, sku)
            if line_id in seen_ids:
                if seen_ids[line_id] != identity:
                    identities_complete = False
                continue
            seen_ids[line_id] = identity
        if not any((name, sku, variant)):
            continue
        key = (product_id, name, sku, variant)
        item = result.setdefault(key, {"name": name, "sku": sku, "variant": variant,
                                       "product_id": product_id, "quantity": 0})
        image_url = _shop_image_url(line.get("sku_image"))
        if image_url:
            item.setdefault("image_url", image_url)
        # The Order API v202309 returns one line-item ID for each physical unit.
        item["quantity"] += 1
    return list(result.values()), identities_complete


def _package(identifier="", carrier="", tracking_number="", status=""):
    return {
        "id": identifier,
        "carrier": carrier,
        "tracking_number": tracking_number,
        "status": status,
        "latest_event": "",
        "latest_event_at": "",
    }


def _packages(order):
    result = {}
    for raw in _records(order, "packages"):
        identifier = raw.get("id")
        if _valid_id(identifier):
            result[identifier] = _package(
                identifier, _text(raw.get("shipping_provider_name") or raw.get("shipping_provider")),
                _tracking_number(raw.get("tracking_number")), _status(raw.get("status")),
            )
    for line in _line_items(order):
        identifier = line.get("package_id")
        number = _tracking_number(line.get("tracking_number"))
        if not _valid_id(identifier) and not number:
            continue
        identifier = identifier if _valid_id(identifier) else ""
        key = identifier or number
        package = result.setdefault(key, _package(identifier))
        package["carrier"] = package["carrier"] or _text(line.get("shipping_provider_name"))
        package["tracking_number"] = package["tracking_number"] or number
        package["status"] = package["status"] or _status(line.get("package_status"))
    carrier = _text(order.get("shipping_provider"))
    tracking = _tracking_number(order.get("tracking_number"))
    status = _status(order.get("status"))
    if len(result) == 1:
        package = next(iter(result.values()))
        package["carrier"] = package["carrier"] or carrier
        package["tracking_number"] = package["tracking_number"] or tracking
    if not result and tracking:
        return [_package(carrier=carrier, tracking_number=tracking, status=status)]
    return list(result.values())


def _order_payment(order):
    paid_at = _iso_time(order.get("paid_time"))
    if not paid_at or order.get("status") == "UNPAID":
        return None
    result = {"paid_at": paid_at}
    payment = order.get("payment")
    if isinstance(payment, dict):
        amount, currency = payment.get("total_amount"), payment.get("currency")
        if (isinstance(amount, str) and _PAYMENT_AMOUNT.fullmatch(amount)
                and isinstance(currency, str) and _PAYMENT_CURRENCY.fullmatch(currency)):
            result.update(amount=amount, currency=currency)
    method = _text(order.get("payment_method_name"), 65)
    # A payment-method label may contain a brand, never a masked card identifier.
    if (method and len(method) <= 64 and method[0].isalpha()
            and all(character.isalpha() or character in " &'.()-/" for character in method)):
        result["method"] = method
    return result


def _public_order(order):
    items, identities_complete = _items(order)
    result = {
        "id": order["id"], "status": _status(order.get("status")),
        "created_at": _iso_time(order.get("create_time")), "updated_at": _iso_time(order.get("update_time")),
        "items": items, "items_complete": identities_complete, "packages": _packages(order),
    }
    payment = _order_payment(order)
    if payment is not None:
        result["payment"] = payment
    return result


def live_buyer_orders(conversation_id):
    """Look up the last 90 days of orders owned by the verified buyer."""
    client, cipher, identifier, buyer = _buyer_context(conversation_id)
    result = {"state": "ready", "orders": [], "order_references": [], "window_days": _ORDER_WINDOW_DAYS}
    try:
        result["order_references"] = _reference_ids(client, cipher, identifier)
    except TikTokApiError:
        result["note"] = "部分会话订单卡片暂时无法读取。"
    if not buyer:
        result.update(state="no_buyer", note="TikTok 暂未提供可核验的买家 ID。")
        return result
    try:
        rows, more = _sorted_buyer_orders(client, cipher, buyer)
        result.update(orders=[_public_order(order) for order in rows], more=more)
    except TikTokApiError as error:
        if _permission_error(error):
            result.update(state="permission_required", note=_ORDER_PERMISSION)
        else:
            result.update(state="unavailable", note="暂时无法读取 TikTok 订单。")
        return result
    listed_ids = {row["id"] for row in rows}
    additional_ids = [order_id for order_id in result["order_references"] if order_id not in listed_ids]
    try:
        verified_cards = _card_orders(client, cipher, buyer, additional_ids)
        result["orders"].extend(dict(_public_order(order), reference=True) for order in verified_cards)
        verified_ids = listed_ids | {order["id"] for order in verified_cards}
        result["order_references"] = [order_id for order_id in result["order_references"] if order_id in verified_ids]
    except TikTokApiError:
        result["note"] = "部分会话订单卡片暂时无法核验，已保留可读取的订单。"
    return result


def _parcel_events(parcel):
    events = {}
    for event in _records(parcel, "track_list"):
        timestamp = event.get("update_time_millis")
        if type(timestamp) is not int or timestamp <= 0:
            continue
        at = _iso_time(timestamp // 1000)
        if not at:
            continue
        action = event.get("action_code_name")
        status, description = _TRACK_ACTIONS.get(action if isinstance(action, str) else "",
                                                   ("LOGISTICS_UPDATED", "物流状态已更新"))
        events.setdefault((timestamp, status, description), {"description": description, "at": at})
    keys = sorted(events, reverse=True)[:20]
    return ([events[key] for key in keys], keys[0][1]) if keys else ([], "")


def _tracked_packages(data, known):
    details = _records(data, "logistics_details")
    parcels = []
    for parcel in details:
        number = _tracking_number(parcel.get("newest_tracking_no"))
        previous_numbers = {
            _tracking_number(event.get("tracking_no")) for event in _records(parcel, "track_list")
        }
        numbers = {number, *previous_numbers} - {""}
        matches = [package for package in known if package["tracking_number"] in numbers]
        base = matches[0] if len(matches) == 1 else _package()
        if len(matches) == 0 and len(details) == 1 and len(known) == 1 and not known[0]["tracking_number"]:
            base = known[0]
        events, current = _parcel_events(parcel)
        item = _package(base["id"], _text(parcel.get("carrier_name")) or base["carrier"],
                        number or base["tracking_number"], current or base["status"])
        if events:
            item.update(latest_event=events[0]["description"], latest_event_at=events[0]["at"], events=events)
        parcels.append(item)
    return parcels if parcels else known


def _owned_tracking(client, cipher, order):
    # TikTok's enhanced CBT endpoint allows one tracking lookup per order
    # every eight hours and an average of five calls per second.
    global _tracking_last_query
    order_id = order["id"]
    fallback = _packages(order)
    busy = {"state": "unavailable", "packages": fallback, "note": "物流正在读取，请稍后查看。"}
    now = time.monotonic()
    with _TRACKING_LOCK:
        for key, (expiry, _) in list(_TRACKING_CACHE.items()):
            if expiry <= now:
                del _TRACKING_CACHE[key]
        cached = _TRACKING_CACHE.get(order_id)
        if cached is not None:
            return deepcopy(cached[1]) if cached[1] is not None else busy
        rate_limited = _tracking_last_query is not None and now - _tracking_last_query < _TRACKING_INTERVAL
        if len(_TRACKING_CACHE) >= _TRACKING_CACHE_LIMIT or rate_limited:
            return busy
        _TRACKING_CACHE[order_id] = (now + _TRACKING_TTL, None)
        _tracking_last_query = now
    result = {"state": "unavailable", "packages": fallback, "note": "暂时无法读取 TikTok 的物流轨迹。"}
    try:
        data = client._request("GET", f"/logistics/202604/orders/{order_id}/tracking", shop_cipher=cipher)
        if data.get("order_id") == order_id:
            packages = _tracked_packages(data, fallback)
            result = {"state": "ready", "packages": packages}
            if not any(package.get("events") for package in packages):
                result["note"] = "TikTok 暂未提供物流轨迹。"
    except TikTokApiError as error:
        if _permission_error(error):
            result = {"state": "permission_required", "packages": fallback, "note": _TRACKING_PERMISSION}
        elif re.search(r"\bAPI code 11007009\b", str(error)):
            result["note"] = "这笔订单暂不支持跨境物流轨迹，仍可查看订单中的运单信息。"
    finally:
        with _TRACKING_LOCK:
            expiry = now + (60 if result["state"] == "permission_required" else _TRACKING_TTL)
            _TRACKING_CACHE[order_id] = (expiry, deepcopy(result))
    return result


def live_order_tracking(conversation_id, order_id):
    """Return parcel events only after establishing the order belongs to this buyer."""
    not_found = {"state": "not_found", "packages": [], "note": "未找到这位买家的对应订单。"}
    if not _valid_id(order_id):
        return not_found
    client, cipher, identifier, buyer = _buyer_context(conversation_id)
    if not buyer:
        return not_found
    try:
        rows, _ = _sorted_buyer_orders(client, cipher, buyer, target_id=order_id)
        if not rows and order_id in _reference_ids(client, cipher, identifier):
            rows = _card_orders(client, cipher, buyer, [order_id])
    except TikTokApiError as error:
        if _permission_error(error):
            return {"state": "permission_required", "packages": [], "note": _ORDER_PERMISSION}
        return {"state": "unavailable", "packages": [], "note": "暂时无法核对这笔 TikTok 订单。"}
    if not rows:
        return not_found
    return _owned_tracking(client, cipher, rows[0])
