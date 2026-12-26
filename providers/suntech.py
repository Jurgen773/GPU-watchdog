from __future__ import annotations

import logging
import re
import time
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from classifier import build_model_key, detect_condition, detect_gpu_chip, detect_warranty_months
from providers import DEFAULT_HEADERS, GpuOffer, parse_price_czk

logger = logging.getLogger(__name__)

SUNTECH_BASE_URL = "https://www.suntech.cz"
SUNTECH_URLS: list[str] = [
    f"{SUNTECH_BASE_URL}/komponenty-graficke-karty_c26.html?page=1&pagesize=350",
    f"{SUNTECH_BASE_URL}/vyprodej_c1289.html?page=1&pagesize=350",
]

_IN_STOCK_RE = re.compile(r"(?:skladem|ihned|\d+\s*ks)", re.IGNORECASE)
_OUT_OF_STOCK_RE = re.compile(r"(?:na\s+dotaz|nen[ií]\s+skladem|vyprod[aá]no|nedostupn|objedn[aá]vk)", re.IGNORECASE)


def parse_suntech_html(html: str, enabled_chips: set[str]) -> list[GpuOffer]:
    """Parse product boxes (`div.prodbox`) from Suntech.cz category / výprodej pages."""
    soup = BeautifulSoup(html, "lxml")
    offers: list[GpuOffer] = []

    for box in soup.select("div.prodbox"):
        link = box.select_one("a.stiplname[href]")
        if not link:
            continue
        title = link.get_text(" ", strip=True)
        href = (link.get("href") or "").strip()
        if not title or not href:
            continue

        note_el = box.select_one("div.note")
        desc = note_el.get_text(" ", strip=True) if note_el else ""
        chip = detect_gpu_chip(title, desc)
        if not chip or chip not in enabled_chips:
            continue

        price_el = box.select_one("div.price div.wvat span") or box.select_one("div.price div.wvat")
        price_czk = parse_price_czk(price_el.get_text(" ", strip=True) if price_el else None)
        if price_czk is None:
            continue

        orig_el = box.select_one("div.price .old, div.price del, div.price s")
        orig_price = parse_price_czk(orig_el.get_text(" ", strip=True) if orig_el else None)
        if orig_price is not None and orig_price <= price_czk:
            orig_price = None

        badges = [el.get_text(" ", strip=True) for el in box.select(".status span, .status div, .badge, .label")]
        url = urljoin(SUNTECH_BASE_URL + "/", href)
        condition = detect_condition(title, badges=badges, url=url)
        warranty = detect_warranty_months(f"{title} {desc}", condition)

        stock_el = box.select_one("div.stock")
        stock_txt = stock_el.get_text(" ", strip=True) if stock_el else ""
        stock_classes = set(stock_el.get("class") or []) if stock_el else set()
        if "no" in stock_classes or _OUT_OF_STOCK_RE.search(stock_txt):
            in_stock = False
        elif "yes" in stock_classes or _IN_STOCK_RE.search(stock_txt):
            in_stock = True
        else:
            in_stock = False

        stiid = str(box.get("data-stiid") or href).strip()
        offers.append(
            GpuOffer(
                id=f"suntech:{stiid}",
                provider="Suntech",
                chip=chip,
                title=title,
                url=url,
                price_czk=price_czk,
                condition=condition,
                in_stock=in_stock,
                availability_text=stock_txt or ("Skladem" if in_stock else "Na dotaz"),
                original_price_czk=orig_price,
                warranty_months=warranty,
                model_key=build_model_key(chip, title),
            )
        )

    return offers


def fetch_suntech_offers(
    enabled_chips: set[str],
    delay_seconds: float = 0.4,
    errors_out: list[str] | None = None,
) -> list[GpuOffer]:
    """Fetch new + výprodej/rozbaleno GPU offers from Suntech.cz."""
    dedup: dict[str, GpuOffer] = {}
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    failed = 0

    try:
        for idx, url in enumerate(SUNTECH_URLS):
            try:
                resp = session.get(url, timeout=(6, 14))
                resp.raise_for_status()
                resp.encoding = "utf-8"
            except requests.RequestException as exc:
                failed += 1
                logger.warning("Suntech fetch failed (%s): %s", url, exc)
                continue

            for offer in parse_suntech_html(resp.text, enabled_chips):
                existing = dedup.get(offer.id)
                if existing is None or (offer.condition != "new" and existing.condition == "new"):
                    dedup[offer.id] = offer

            if delay_seconds > 0 and idx + 1 < len(SUNTECH_URLS):
                time.sleep(delay_seconds)
    finally:
        session.close()

    if failed == len(SUNTECH_URLS) and errors_out is not None:
        errors_out.append("Suntech.cz: všechny požadavky selhaly (možný výpadek nebo blokace).")

    logger.info("Suntech: nalezeno %d nabídek (%d rozbaleno/zánovní/použité).", len(dedup), sum(1 for o in dedup.values() if o.condition != "new"))
    return list(dedup.values())
