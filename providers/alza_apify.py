from __future__ import annotations

import logging
import os

import requests

from classifier import build_model_key, detect_condition, detect_gpu_chip, detect_warranty_months
from providers import GpuOffer, parse_price_czk

logger = logging.getLogger(__name__)

APIFY_LAST_RUN_ITEMS_URL = "https://api.apify.com/v2/acts/{actor_id}/runs/last/dataset/items"


def fetch_alza_apify_offers(
    enabled_chips: set[str],
    actor_id: str = "",
    api_token: str | None = None,
    errors_out: list[str] | None = None,
) -> list[GpuOffer]:
    """
    Optional provider reading structured JSON items from the user's own official Apify
    dataset via the documented Apify REST API (disabled by default in `config.yaml`).
    """
    token = (api_token or os.environ.get("APIFY_API_TOKEN") or "").strip()
    actor = (actor_id or os.environ.get("APIFY_ACTOR_ID") or "").strip()
    if not token or not actor:
        logger.warning("Alza (Apify) provider je zapnutý, ale chybí APIFY_API_TOKEN nebo actor_id — přeskakuji.")
        return []

    url = APIFY_LAST_RUN_ITEMS_URL.format(actor_id=actor)
    try:
        resp = requests.get(url, params={"token": token, "clean": "true"}, timeout=25)
        resp.raise_for_status()
        items = resp.json()
    except (requests.RequestException, ValueError) as exc:
        msg = f"Alza (Apify API): chyba načtení datasetu ({exc})."
        logger.warning(msg)
        if errors_out is not None:
            errors_out.append(msg)
        return []

    if not isinstance(items, list):
        return []

    offers: list[GpuOffer] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("name") or raw.get("title") or "").strip()
        item_url = str(raw.get("url") or "").strip()
        if not title or not item_url:
            continue
        chip = detect_gpu_chip(title, str(raw.get("spec") or raw.get("description") or ""))
        if not chip or chip not in enabled_chips:
            continue

        price_czk = parse_price_czk(raw.get("price") or raw.get("priceCzk") or raw.get("price_czk"))
        if price_czk is None:
            continue
        orig_price = parse_price_czk(raw.get("originalPrice") or raw.get("cprice"))
        if orig_price is not None and orig_price <= price_czk:
            orig_price = None

        raw_badges = [str(raw.get("condition") or ""), str(raw.get("commodityStatus") or "")]
        condition = detect_condition(title, badges=raw_badges, url=item_url)
        warranty = detect_warranty_months(title, condition)

        avail_txt = str(raw.get("availability") or raw.get("avail") or "").strip()
        in_stock_val = raw.get("inStock")
        if isinstance(in_stock_val, bool):
            in_stock = in_stock_val
        else:
            in_stock = "skladem" in avail_txt.lower() or "ihned" in avail_txt.lower()

        raw_id = str(raw.get("id") or raw.get("code") or item_url)
        offers.append(
            GpuOffer(
                id=f"alza:{raw_id}",
                provider="Alza (Apify)",
                chip=chip,
                title=title,
                url=item_url,
                price_czk=price_czk,
                condition=condition,
                in_stock=in_stock,
                availability_text=avail_txt or ("Skladem" if in_stock else "Nedostupné"),
                original_price_czk=orig_price,
                warranty_months=warranty,
                model_key=build_model_key(chip, title),
            )
        )

    logger.info("Alza (Apify): načteno %d nabídek.", len(offers))
    return offers
