"""Summarize verified product-linked support questions without retaining conversations."""

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from adapters import (
    TikTokApiError,
    TikTokShopClient,
    _CONVERSATIONS,
    _message_role,
    _message_text,
)
from orders import _card_orders, _conversation_buyer, _next_page, _records, _valid_id

_SHOP_ID = "7494300855555622484"
_PRODUCT_CARDS = {"PRODUCT_CARD", "BUYER_ENTER_FROM_PRODUCT"}
_ORDER_CARDS = {"ORDER_CARD", "BUYER_ENTER_FROM_ORDER", "LOGISTICS_CARD", "RETURN_REFUND_CARD"}
_CARD_ROLES = {"BUYER", "CUSTOMER_SERVICE", "SHOP", "ROBOT", "SYSTEM"}
_TOPICS = {
    "assembly": (
        "有安装说明或安装视频吗？", "Are there assembly instructions or a video?",
        r"\b(?:assembl\w*|setup guide|instruction(?:s| manual)?|installation video|how to install)\b|安装说明|组装|instrucciones|montaje|armar",
    ),
    "dimensions": (
        "这款商品的尺寸是多少？", "What are the dimensions of this product?",
        r"\b(?:dimensions?|measurements?|size guide|how (?:big|tall|wide|deep|long))\b|尺寸|大小|dimensiones|medidas",
    ),
    "materials": (
        "这款商品用什么材质，能放在户外吗？", "What is it made of, and is it suitable for outdoor use?",
        r"\b(?:waterproof|water resistant|weatherproof|outdoor use|made (?:of|from)|material)\b|防水|材质|耐候|impermeable",
    ),
    "parts": (
        "收到后发现零件缺失，怎么处理？", "What should I do if parts are missing?",
        r"\b(?:missing|without|no|short of)\s+(?:(?:one|two|three|some|the|a|any)\s+)?(?:parts?|pieces?|hardware|screws?|bolts?|panels?)\b|\b(?:parts?|pieces?|hardware|screws?|bolts?|panels?)\b.{0,28}\bmissing\b|缺件|少了零件|faltan? (?:piezas|tornillos)",
    ),
    "damage": (
        "商品收到时损坏了，怎么处理？", "What should I do if the item arrived damaged?",
        r"\b(?:arrived (?:broken|damaged|cracked)|broken|damaged|cracked|defective|doesn.t work|not working)\b|破损|损坏|坏了|roto|dañado",
    ),
    "tracking": (
        "在哪里看这款商品订单的物流？", "Where can I check the shipment status?",
        r"\b(?:tracking|when will .* (?:ship|arrive|deliver)|when (?:is|will) .* arriving|shipping update|where is (?:my |the )?order|how long (?:will|does) .* (?:take|ship))\b|物流|什么时候发货|cuándo llega|rastreo|seguimiento",
    ),
    "missing-delivery": (
        "物流显示送达但没收到，怎么处理？", "What should I do if it says delivered but I did not receive it?",
        r"\b(?:did(?:n.t| not) (?:receive|recieve|get)|haven.t received|never (?:received|got)|marked delivered|says delivered|wrong address|missing package|delivered (?:somewhere|to the wrong))\b|显示送达|没收到|未收到|no (?:he )?recib[ií]",
    ),
    "returns": (
        "想退货或申请退款，在哪里操作？", "How do I start a return or request a refund?",
        r"\b(?:refund|return(?:ing)?|money back)\b|退款|退货|reembolso|devoluci[oó]n",
    ),
    "replacement": (
        "需要换货或补发，怎么申请？", "How do I request a replacement?",
        r"\b(?:replacement|replace (?:it|this|the item)|exchange (?:it|this|the item)|send another|resend)\b|换货|补发|reemplazo",
    ),
    "variants": (
        "这款商品有哪些颜色或规格？", "Which colors or variants are available?",
        r"\b(?:what colo[u]?rs?|which colo[u]?rs?|other colo[u]?rs?|available in|different sizes|variants?)\b|颜色|规格|colores",
    ),
}
_RULES = {name: re.compile(record[2], re.IGNORECASE) for name, record in _TOPICS.items()}


def catalog_index(path):
    """Limit product cards and exact seller SKU signals to owned catalog products."""
    catalog = json.loads(path.read_text(encoding="utf-8"))
    products = set()
    sku_products = {}
    for product in catalog["products"]:
        product_id = product.get("id")
        if not _valid_id(product_id):
            continue
        products.add(product_id)
        for record in product.get("skus", []):
            sku = record.get("sku", "")
            if isinstance(sku, str) and re.fullmatch(r"[A-Za-z0-9_.-]{4,100}", sku) and not sku.isdigit():
                sku_products.setdefault(sku.casefold(), set()).add(product_id)
    return products, {sku: next(iter(ids)) for sku, ids in sku_products.items() if len(ids) == 1}


def pages(client, cipher, path, field, params, limit):
    seen = set()
    for _ in range(limit):
        data = client._request("GET", path, shop_cipher=cipher, query_params=params)
        yield from _records(data, field)
        cursor = _next_page(data, seen)
        if not cursor:
            return
        params = dict(params, page_token=cursor)


def content_object(message):
    content = message.get("content")
    if not isinstance(content, str) or len(content) > 8192:
        return {}
    try:
        value = json.loads(content)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def read_question_signals(client, cipher, row, products, sku_products, message_pages):
    """Keep only a set of topics and safely associated product IDs per conversation."""
    signals = set()
    explicit_products = set()
    order_ids = set()
    buyer_texts = 0
    message_count = 0
    candidates = pages(
        client, cipher, f"{_CONVERSATIONS}/{row['id']}/messages", "messages",
        {"page_size": "10", "sort_field": "index", "sort_order": "DESC",
         "locale": "zh-CN", "need_plaintext": "true", "time_zone": "Asia/Shanghai"},
        message_pages,
    )
    for message in candidates:
        if message.get("is_visible") is False:
            continue
        message_count += 1
        kind = message.get("type")
        role = _message_role(message)
        if role in _CARD_ROLES and kind in _PRODUCT_CARDS:
            product_id = content_object(message).get("product_id")
            if isinstance(product_id, str) and product_id in products:
                explicit_products.add(product_id)
        if role in _CARD_ROLES and kind in _ORDER_CARDS:
            order_id = content_object(message).get("order_id")
            if _valid_id(order_id):
                order_ids.add(order_id)
        if role != "BUYER" or kind != "TEXT":
            continue
        text = _message_text(message)[:2000]
        if not text:
            continue
        buyer_texts += 1
        signals.update(topic for topic, pattern in _RULES.items() if pattern.search(text))
        for token in re.findall(r"[A-Za-z0-9_.-]+", text.casefold()):
            if token in sku_products:
                explicit_products.add(sku_products[token])
    return message_count, buyer_texts, signals, explicit_products, order_ids


def collect_conversation(client, cipher, row, products, sku_products, message_pages):
    message_count, buyer_texts, topics, explicit, order_ids = read_question_signals(
        client, cipher, row, products, sku_products, message_pages,
    )
    stats = Counter(conversations_read=1, visible_messages=message_count, buyer_text_messages=buyer_texts)
    if not topics:
        return stats, {}
    stats["with_question_topics"] += 1
    buyer = _conversation_buyer(row)
    order_products = set()
    linked_skus = {}
    if buyer and order_ids:
        try:
            orders = _card_orders(client, cipher, buyer, sorted(order_ids)[:10])
        except TikTokApiError:
            stats["order_view_failed"] += 1
            return stats, {}
        for order in orders:
            for item in _records(order, "line_items"):
                product_id = item.get("product_id")
                if not isinstance(product_id, str) or not _valid_id(product_id):
                    continue
                order_products.add(product_id)
                sku = item.get("seller_sku")
                if isinstance(sku, str) and sku_products.get(sku.casefold()) == product_id:
                    linked_skus.setdefault(product_id, set()).add(sku)
    if len(all_products := explicit | order_products) != 1:
        stats["ambiguous_product" if all_products else "no_product_link"] += 1
        return stats, {}
    product_id = next(iter(all_products))
    if product_id not in products:
        stats["not_in_catalog"] += 1
        return stats, {}

    stats["product_linked_conversations"] += 1
    link = "已核对归属的订单卡片" if product_id in order_products else "同店商品卡片或明确 SKU"
    skus = linked_skus.get(product_id, set())
    sku = next(iter(skus)) if len(skus) == 1 else ""
    return stats, {(product_id, topic): (link, sku) for topic in topics}


def report(client, catalog, conversation_limit, message_pages):
    products, sku_products = catalog_index(catalog)
    if not products:
        raise ValueError("No valid INTERGREAT product IDs in the catalog.")
    shop = client._authorized_shop()
    if shop.get("id") != _SHOP_ID or shop.get("region") != "US":
        raise ValueError("The conversation source is not INTERGREAT US.")
    cipher = shop["cipher"]
    rows = {}
    for row in pages(
        client, cipher, _CONVERSATIONS, "conversations", {"page_size": "20", "locale": "zh-CN"},
        (conversation_limit + 19) // 20,
    ):
        if _valid_id(row.get("id")):
            rows.setdefault(row["id"], row)
        if len(rows) == conversation_limit:
            break
    totals = Counter(conversations_sampled=len(rows))
    observations = {}

    def summarize(row):
        try:
            return collect_conversation(client, cipher, row, products, sku_products, message_pages)
        except TikTokApiError:
            return Counter(conversation_view_failed=1), {}

    with ThreadPoolExecutor(max_workers=3) as workers:
        for stats, record in workers.map(summarize, rows.values()):
            totals.update(stats)
            for key, item in record.items():
                observations.setdefault(key, []).append(item)

    entries = []
    for (product_id, topic), items in sorted(observations.items()):
        title, english, _ = _TOPICS[topic]
        methods = "、".join(sorted({method for method, _ in items}))
        skus = {sku for _, sku in items}
        sku = next(iter(skus)) if len(skus) == 1 else ""
        entries.append({
            "title": title,
            "sku": sku,
            "kind": "常见问题",
            "body": f"{english}\n\n历史买家会话中观察到此类问题，关联商品依据为{methods}。暂无已核实的答案，待人工补充。",
            "url": "",
            "product_id": product_id,
            "source": "history",
            "source_key": f"{product_id}:{topic}",
            "source_count": len(items),
        })
    totals["faq_candidates"] = len(entries)
    totals["products_with_candidates"] = len({entry["product_id"] for entry in entries})
    return {
        "products": [], "entries": entries, "stats": dict(totals),
        "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def main():
    parser = argparse.ArgumentParser(description="Seed FAQ candidates from read-only INTERGREAT US conversations.")
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--conversations", type=int, default=200, choices=range(1, 501), metavar="1–500")
    parser.add_argument("--message-pages", type=int, default=2, choices=range(1, 6), metavar="1–5")
    args = parser.parse_args()
    try:
        data = report(TikTokShopClient.from_file(), args.catalog, args.conversations, args.message_pages)
    except (ValueError, KeyError, OSError, TikTokApiError) as error:
        parser.exit(1, f"History FAQ scan could not be completed ({type(error).__name__}).\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(json.dumps(data["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()
