"""Sample data for the isolated workbench. All customers and SKUs are fictional."""

from datetime import datetime, timedelta, timezone


DEMO_KNOWLEDGE = (
    {"title": "折叠椅安装说明", "sku": "DEMO-CHAIR-PINK", "kind": "assembly",
     "body": "For the sample folding chair, open the legs completely on a flat surface. Press the seat down until both side locks click. Check that both locks are engaged before sitting.", "url": "", "active": True},
    {"title": "折叠椅颜色与规格", "sku": "DEMO-CHAIR-PINK", "kind": "spec",
     "body": "This sample SKU refers to the rose pink folding chair. Match the SKU in the order before confirming which color was shipped.", "url": "", "active": True},
    {"title": "庭院收纳箱组装步骤", "sku": "DEMO-BOX-35", "kind": "assembly",
     "body": "For the sample 35-gallon deck box, lay the base flat, fit the side panels into the numbered slots, and attach the lid last.", "url": "", "active": True},
    {"title": "双门储物柜规格说明", "sku": "DEMO-CABINET-WH", "kind": "spec",
     "body": "The sample two-door cabinet has two adjustable shelves. The shelves can be moved between the pre-drilled positions.", "url": "", "active": True},
    {"title": "可调节层架组装说明", "sku": "DEMO-SHELF-4", "kind": "assembly",
     "body": "For the sample four-tier shelf, position the clips at the same height on all four posts before lowering each shelf into place.", "url": "", "active": True},
    {"title": "收到破损或缺件后的处理", "sku": "", "kind": "policy",
     "body": "For damaged or missing parts, ask which part is affected and request a clear photo through the TikTok Shop conversation. A team member will review the order before confirming any replacement or refund.", "url": "", "active": True},
    {"title": "订单与运输状态回复口径", "sku": "", "kind": "faq",
     "body": "Verify shipping, delivery or the shipped color against the order record before confirming it. When the record is unavailable, tell the customer that the team can check it and avoid promising a delivery date.", "url": "", "active": True},
)

_CHAIR = {"title": "折叠休闲椅", "sku": "DEMO-CHAIR-PINK", "variant": "Rose Pink"}
_BOX = {"title": "35 加仑庭院收纳箱", "sku": "DEMO-BOX-35", "variant": "Graphite"}
_CABINET = {"title": "双门储物柜", "sku": "DEMO-CABINET-WH", "variant": "White"}
_SHELF = {"title": "四层可调节置物架", "sku": "DEMO-SHELF-4", "variant": "Black"}

_CASES = (
    ("maple.mia", _CHAIR, 3, [
        ("BUYER", "Hi! I ordered the folding chair in pink."),
        ("CUSTOMER_SERVICE", "Hi Mia, thanks for shopping with us! How can we help?"),
        ("BUYER", "Could you explain how to assemble the folding chair and make sure both sides are locked?"),
    ]),
    ("avery.home", _BOX, 1, [("BUYER", "Hello! What order should I attach the panels in?")]),
    ("jordan.lake", _CABINET, 1, [("BUYER", "Hi, one shelf arrived damaged. Can you help?")]),
    ("oliveandpine", _SHELF, 1, [("BUYER", "Can I adjust the height of the shelves after assembly?")]),
    ("casey.west", _BOX, 0, [
        ("BUYER", "Where can I check my delivery status?"),
        ("CUSTOMER_SERVICE", "You can open the order in TikTok Shop and view the latest tracking update there."),
    ]),
    ("river.nola", _CHAIR, 0, [("BUYER", "Can you confirm which shade of pink this model is?")]),
    ("blair.house", None, 0, [
        ("BUYER", "I appreciate your help earlier."),
        ("CUSTOMER_SERVICE", "You’re welcome! We’re happy to help."),
    ]),
    ("remy.studio", _SHELF, 0, [
        ("BUYER", "Thanks, the instructions worked."),
        ("CUSTOMER_SERVICE", "Glad to hear it! Let us know if you have any other questions."),
    ]),
)


def demo_inbox():
    sample_time = datetime(2026, 11, 26, 8, 44, tzinfo=timezone.utc)
    for index, (buyer, product, unread, history) in enumerate(_CASES, start=1):
        last_at = sample_time - timedelta(minutes=index * 19)
        key = f"demo-{index}"
        messages = [
            {"id": f"{key}-{number}", "role": role, "text": body, "type": "TEXT",
             "time": (last_at - timedelta(minutes=8 * (len(history) - number))).isoformat()}
            for number, (role, body) in enumerate(history, start=1)
        ]
        last = messages[-1]
        yield {
            "conversation": {"id": key, "buyer": buyer, "preview": last["text"],
                             "updated_at": last["time"], "unread_count": unread,
                             "status": "pending" if last["role"] == "BUYER" else "replied",
                             "can_send": True, "product": product},
            "messages": messages,
        }


_DEMO_ORDERS = {
    "demo-1": [
        {
            "id": "DEMO-101", "status": "DELIVERED",
            "created_at": "2026-11-21T10:00:00+00:00", "updated_at": "2026-11-25T20:20:00+00:00",
            "payment": {"amount": "39.95", "currency": "USD", "method": "PayPal",
                        "paid_at": "2026-11-21T10:03:00+00:00"},
            "items": [{"name": _CHAIR["title"], "sku": _CHAIR["sku"], "variant": _CHAIR["variant"], "quantity": 1}],
            "packages": [{
                "id": "DEMO-P-101", "carrier": "USPS", "tracking_number": "DEMO-USPS-101", "status": "DELIVERED",
                "latest_event": "", "latest_event_at": "",
            }],
        },
        {
            "id": "DEMO-098", "status": "AWAITING_SHIPMENT",
            "created_at": "2026-11-17T15:00:00+00:00", "updated_at": "2026-11-17T15:10:00+00:00",
            "items": [{"name": _SHELF["title"], "sku": _SHELF["sku"], "variant": _SHELF["variant"], "quantity": 1}],
            "packages": [],
        },
    ],
    "demo-2": [
        {
            "id": "DEMO-102", "status": "IN_TRANSIT",
            "created_at": "2026-11-22T12:00:00+00:00", "updated_at": "2026-11-26T02:30:00+00:00",
            "items": [{"name": _BOX["title"], "sku": _BOX["sku"], "variant": _BOX["variant"], "quantity": 2}],
            "packages": [
                {
                    "id": "DEMO-P-102A", "carrier": "UPS", "tracking_number": "DEMO-UPS-102A", "status": "IN_TRANSIT",
                    "latest_event": "", "latest_event_at": "",
                },
                {
                    "id": "DEMO-P-102B", "carrier": "UPS", "tracking_number": "DEMO-UPS-102B", "status": "AWAITING_COLLECTION",
                    "latest_event": "", "latest_event_at": "",
                },
            ],
        },
    ],
}

_DEMO_TRACKING = {
    "DEMO-P-101": [
        {"description": "包裹已送达", "at": "2026-11-25T20:20:00+00:00"},
        {"description": "派送中", "at": "2026-11-25T15:18:00+00:00"},
        {"description": "承运商已揽收", "at": "2026-11-22T13:35:00+00:00"},
    ],
    "DEMO-P-102A": [
        {"description": "正在运输", "at": "2026-11-26T02:30:00+00:00"},
        {"description": "承运商已揽收", "at": "2026-11-24T18:16:00+00:00"},
    ],
    "DEMO-P-102B": [
        {"description": "物流面单已创建", "at": "2026-11-26T02:15:00+00:00"},
    ],
}


def demo_buyer_orders(conversation_id):
    return {"state": "ready", "orders": _DEMO_ORDERS.get(conversation_id, []),
            "order_references": [], "window_days": 90, "more": False, "note": "演示订单"}


def demo_order_tracking(conversation_id, order_id):
    order = next((entry for entry in _DEMO_ORDERS.get(conversation_id, [])
                  if entry["id"] == order_id), None)
    if order is None:
        return {"state": "not_found", "packages": [], "note": "当前会话下找不到这笔订单。"}
    packages = []
    for package in order["packages"]:
        events = _DEMO_TRACKING.get(package["id"], [])
        latest = events[0] if events else {}
        packages.append(dict(package, events=events, latest_event=latest.get("description", ""),
                             latest_event_at=latest.get("at", "")))
    return {"state": "ready", "packages": packages, "note": "演示物流轨迹"}
