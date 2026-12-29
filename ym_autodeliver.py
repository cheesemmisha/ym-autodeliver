#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Автоматическая выдача цифровых товаров на Яндекс Маркете (модель DBS) — бесплатно.

Как работает:
  1. Скрипт спрашивает у Маркета заказы в статусе PROCESSING.
  2. Для каждого цифрового заказа находит товар по артикулу (offerId):
     ссылки берутся из секрета PRODUCTS_LINKS, тексты инструкций — из products.json.
  3. Отправляет покупателю ссылку на файл + инструкцию методом deliverDigitalGoods.
  4. Маркет сам отправляет покупателю письмо/код и переводит заказ в DELIVERED.

Важно: ссылки на файлы хранятся ТОЛЬКО в секрете GitHub, а не в products.json —
чтобы репозиторий можно было сделать публичным без утечки ссылок.

Документация:
  - Список заказов:        https://yandex.ru/dev/market/partner-api/doc/ru/reference/orders/getOrders
  - Передача ключей:       https://yandex.ru/dev/market/partner-api/doc/ru/reference/orders/provideOrderDigitalCodes
  - Обработка цифровых:    https://yandex.ru/dev/market/partner-api/doc/ru/step-by-step/digital

Проверено по документации 28.12.2026.
Тело метода передачи ключей:
  POST https://api.partner.market.yandex.ru/v2/campaigns/{campaignId}/orders/{orderId}/deliverDigitalGoods
  {"items": [{"id": 123, "codes": ["ссылка"], "slip": "инструкция", "activate_till": "2077-01-01"}]}
"""

import json
import logging
import os
import sys
from datetime import date, timedelta

import requests

API_BASE = "https://api.partner.market.yandex.ru"

# --- Настройки из переменных окружения (секретов GitHub) ---
API_KEY = os.environ.get("YM_API_KEY")
CAMPAIGN_ID = os.environ.get("YM_CAMPAIGN_ID")
BUSINESS_ID = os.environ.get("YM_BUSINESS_ID")  # нужен только для резервного метода
PRODUCTS_LINKS = os.environ.get("PRODUCTS_LINKS")  # секрет со ссылками на файлы

# Дата «бессрочного» ключа — далёкое будущее, как требует документация
ACTIVATE_TILL = (date.today() + timedelta(days=3650)).isoformat()

HEADERS = {
    "Api-Key": API_KEY,
    "Content-Type": "application/json",
}

STATE_FILE = "processed_orders.json"
PRODUCTS_FILE = "products.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("autodeliver")


def load_products():
    """products.json + секрет PRODUCTS_LINKS -> {артикул: {"codes": [...], "slip": "..."}}"""
    with open(PRODUCTS_FILE, encoding="utf-8") as f:
        data = json.load(f)

    env_links = {}
    if PRODUCTS_LINKS and PRODUCTS_LINKS.strip():
        try:
            env_links = json.loads(PRODUCTS_LINKS)
        except json.JSONDecodeError:
            log.error(
                "Секрет PRODUCTS_LINKS не читается как JSON — проверь формат:"
                ' {"артикул": "ссылка", ...}'
            )

    catalog = {}
    for offer_id, item in data.get("products", {}).items():
        entry = dict(item)
        if offer_id in env_links:
            entry["link"] = env_links[offer_id]
        if not entry.get("link"):
            log.warning(
                "У товара %s нет ссылки (ни в products.json, ни в секрете PRODUCTS_LINKS) — пропускаю",
                offer_id,
            )
            continue
        catalog[offer_id.strip().lower()] = {
            "codes": [entry["link"]],
            "slip": entry.get("instruction", "Ссылка на файл товара."),
        }
    log.info("В каталоге %d товаров с готовыми ссылками", len(catalog))
    return catalog


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return set(json.load(f).get("delivered", []))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"delivered": sorted(state)}, f, ensure_ascii=False, indent=1)


def ensure_business_id():
    """Business ID берём из переменной окружения или определяем сами через GET v2/campaigns."""
    global BUSINESS_ID
    if BUSINESS_ID:
        return int(BUSINESS_ID)
    resp = requests.get(f"{API_BASE}/v2/campaigns", headers=HEADERS, timeout=60)
    resp.raise_for_status()
    for c in resp.json().get("campaigns", []):
        if str(c.get("id")) == str(CAMPAIGN_ID) and c.get("businessId"):
            BUSINESS_ID = str(c.get("businessId"))
            log.info("Определил BUSINESS_ID автоматически: %s", BUSINESS_ID)
            return int(BUSINESS_ID)
    raise RuntimeError(
        "Не смог определить BUSINESS_ID автоматически."
        " Задай секрет YM_BUSINESS_ID (идентификатор бизнеса из кабинета Маркета)."
    )


def list_processing_orders():
    """Заказы в статусе PROCESSING.

    Основной метод: POST v1/businesses/{businessId}/orders — рекомендован Яндексом,
    GET v2/campaigns/{campaignId}/orders устарел (отключается 12.04.2027).
    """
    bid = ensure_business_id()
    resp = requests.post(
        f"{API_BASE}/v1/businesses/{bid}/orders",
        headers=HEADERS,
        json={"statuses": ["PROCESSING"]},
        timeout=60,
    )
    if resp.status_code == 200:
        return resp.json().get("orders", [])
    log.error("POST v1/businesses/%s/orders: %s: %s", bid, resp.status_code, resp.text[:300])
    resp.raise_for_status()
    return resp.json().get("orders", [])


def deliver_item(order_id, item, product):
    """POST v2/campaigns/{campaignId}/orders/{orderId}/deliverDigitalGoods"""
    url = f"{API_BASE}/v2/campaigns/{CAMPAIGN_ID}/orders/{order_id}/deliverDigitalGoods"
    body = {
        "items": [
            {
                "id": item["id"],
                "codes": product["codes"],
                "slip": product["slip"],
                "activate_till": ACTIVATE_TILL,
            }
        ]
    }
    resp = requests.post(url, headers=HEADERS, json=body, timeout=60)
    if resp.status_code == 200:
        return True
    log.error("Заказ %s, товар %s: ошибка %s: %s", order_id, item.get("offerId"), resp.status_code, resp.text[:300])
    return False


def process_order(order, catalog, state) -> bool:
    """Возвращает True, если заказ полностью выдан."""
    order_id = order.get("orderId") or order.get("id")
    if order_id is None:
        return False

    delivery = order.get("delivery") or {}
    if delivery.get("type") != "DIGITAL":
        log.info("Заказ %s — не цифровой, пропускаю", order_id)
        return False

    digital = delivery.get("digitalGoods") or {}
    delivery_type = digital.get("type") or "EMAIL"
    if delivery_type not in ("EMAIL", "ACTIVATION_CODE"):
        # CHAT и STEAM_GIFT выдают вручную; сюда такие заказы прийти не должны,
        # если в карточках выбран способ «код активации».
        log.warning("Заказ %s: тип выдачи %s — обрабатываю вручную в кабинете!", order_id, delivery_type)
        return False

    ok = True
    for item in order.get("items", []):
        offer_id = (item.get("offerId") or "").strip().lower()
        sku = str(item.get("sku") or "")
        product = catalog.get(offer_id) or catalog.get(sku.lower())
        if not product:
            log.error("Заказ %s: нет ссылки для артикула %s (sku %s) — добавь в секрет PRODUCTS_LINKS!", order_id, offer_id, sku)
            ok = False
            continue
        if deliver_item(order_id, item, product):
            log.info("Заказ %s: ссылка выдана покупателю (%s)", order_id, offer_id)
        else:
            ok = False
    return ok


def main():
    if not API_KEY or not CAMPAIGN_ID:
        log.error("Не заданы YM_API_KEY и/или YM_CAMPAIGN_ID")
        sys.exit(1)

    catalog = load_products()
    state = load_state()
    orders = list_processing_orders()
    log.info("Заказов в обработке: %d", len(orders))

    if not orders:
        log.info("Новых цифровых заказов нет. Всё чисто.")
        return

    changed = False
    for order in orders:
        order_id = order.get("orderId") or order.get("id")
        if order_id in state:
            continue
        if process_order(order, catalog, state):
            state.add(order_id)
            changed = True

    save_state(state)
    if changed:
        log.info("Обработано новых заказов: %d", len(state))
    else:
        log.info("Ничего нового не выдано (возможно, нужны действия руками — смотри логи выше)")


if __name__ == "__main__":
    main()
