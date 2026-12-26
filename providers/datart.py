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

DATART_BASE_URL = "https://www.datart.cz"

# Dedicated chip category pages + open-box/zánovní search queries (verified HTTP 200)
DATART_CHIP_URLS: dict[str, str] = {
    "RTX 5070": f"{DATART_BASE_URL}/graficke-karty-nvidia-geforce-rtx-5070",
    "RTX 5070 Ti": f"{DATART_BASE_URL}/graficke-karty-nvidia-geforce-rtx-5070-ti",
    "RX 9070 XT": f"{DATART_BASE_URL}/graficke-karty-amd-radeon-rx-9070-xt",
}
DATART_ROZBALENO_URLS: list[str] = [
    f"{DATART_BASE_URL}/vyhledavani?q=rozbaleno+graficka+karta",
    f"{DATART_BASE_URL}/vyhledavani?q=zanovni+graficka+karta",
    f"{DATART_BASE_URL}/vyhledavani?q=rozbaleno+RTX+5070",
    f"{DATART_BASE_URL}/vyhledavani?q=rozbaleno+RX+9070+XT",
]

_IN_STOCK_RE = re.compile(r"(?:skladem|ihned\s+k\s+odesl|k\s+vyzvednut|u\s+v[aá]s\s+ji[zž])", re.IGNORECASE)
_OUT_OF_STOCK_RE = re.compile(r"(?:nen[ií]\s+skladem|vyprod[aá]no|nelze\s+objednat|nedostupn|ukon[cč]en)", re.IGNORECASE)


def parse_datart_html(html: str, enabled_chips: set[str]) -> list[GpuOffer]:
    """Parse product boxes from a Datart.cz category or search HTML page."""
    soup = BeautifulSoup(html, "lxml")
    offers: list[GpuOffer] = []

    # Each product card wraps `.product-box-top-side` and `.product-box-part-offer` inside `.product-box`
    boxes = soup.select("div.product-box")
    if not boxes:
        boxes = [el.parent for el in soup.select("div.product-box-top-side") if el.parent is not None]

    for box in boxes:
        title_link = box.select_one("div.item-title a[href]")
        if not title_link:
            continue
        title = (title_link.get("data-lb-name") or title_link.get("title") or title_link.get_text(" ", strip=True)).strip()
        href = (title_link.get("href") or "").strip()
        if not title or not href:
            continue

        desc_el = box.select_one("div.item-description")
        desc = desc_el.get_text(" ", strip=True) if desc_el else ""
        chip = detect_gpu_chip(title, desc)
        if not chip or chip not in enabled_chips:
            continue

        # Price: prefer explicit numeric attribute `data-product-price`, fall back to `[data-qa="actual-price"]`
        price_czk: int | None = None
        item_price_el = box.select_one("div.item-price[data-product-price]")
        if item_price_el and item_price_el.get("data-product-price"):
            price_czk = parse_price_czk(item_price_el.get("data-product-price"))
        if price_czk is None:
            actual_el = box.select_one('[data-qa="actual-price"], div.actual')
            if actual_el:
                price_czk = parse_price_czk(actual_el.get_text(" ", strip=True))
        if price_czk is None:
            continue

        cut_el = box.select_one("span.cut-price, .cut-price")
        orig_price = parse_price_czk(cut_el.get_text(" ", strip=True)) if cut_el else None
        if orig_price is not None and orig_price <= price_czk:
            orig_price = None

        badges = [fl.get_text(" ", strip=True) for fl in box.select(".product-flags .flag, .flag")]
        url = urljoin(DATART_BASE_URL, href)
        condition = detect_condition(title, badges=badges, url=url)
        warranty = detect_warranty_months(title, condition)

        avail_el = box.select_one('[data-qa="product-availability-state"], .product-availability-state')
        avail_txt = avail_el.get_text(" ", strip=True) if avail_el else ""
        in_stock_div = box.select_one(".product-availability-eshop--inStock")
        add_btn = box.select_one("button.ufo-button--add-to-cart")

        if _OUT_OF_STOCK_RE.search(avail_txt):
            in_stock = False
        elif in_stock_div is not None or _IN_STOCK_RE.search(avail_txt):
            in_stock = True
        else:
            in_stock = add_btn is not None and not add_btn.has_attr("disabled")

        # Extract stable slug ID from Datart URL
        slug = re.sub(r"^/+|\.html.*$", "", href).replace("/", ":")
        offer_id = f"datart:{slug}"

        offers.append(
            GpuOffer(
                id=offer_id,
                provider="Datart",
                chip=chip,
                title=title,
                url=url,
                price_czk=price_czk,
                condition=condition,
                in_stock=in_stock,
                availability_text=avail_txt or ("Skladem" if in_stock else "Nedostupné"),
                original_price_czk=orig_price,
                warranty_months=warranty,
                model_key=build_model_key(chip, title),
            )
        )

    return offers


def fetch_datart_offers(
    enabled_chips: set[str],
    delay_seconds: float = 0.4,
    errors_out: list[str] | None = None,
) -> list[GpuOffer]:
    """Fetch new + rozbaleno/zánovní GPU offers from Datart.cz."""
    urls: list[str] = [url for chip, url in DATART_CHIP_URLS.items() if chip in enabled_chips]
    urls.extend(DATART_ROZBALENO_URLS)

    dedup: dict[str, GpuOffer] = {}
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    failed = 0
    consecutive_failures = 0

    try:
        for idx, url in enumerate(urls):
            try:
                resp = session.get(url, timeout=(6, 12))
                resp.raise_for_status()
                resp.encoding = "utf-8"
                consecutive_failures = 0
            except requests.RequestException as exc:
                failed += 1
                consecutive_failures += 1
                logger.warning("Datart fetch failed (%s): %s", url, exc)
                if consecutive_failures >= 2 and not dedup:
                    logger.warning("Datart: 2 po sobě jdoucí chyby — ukončuji zbývající dotazy (fail-fast).")
                    break
                continue

            for offer in parse_datart_html(resp.text, enabled_chips):
                existing = dedup.get(offer.id)
                if existing is None or (offer.condition != "new" and existing.condition == "new"):
                    dedup[offer.id] = offer

            if delay_seconds > 0 and idx + 1 < len(urls):
                time.sleep(delay_seconds)
    finally:
        session.close()

    if (failed == len(urls) or (consecutive_failures >= 2 and not dedup)) and urls and errors_out is not None:
        errors_out.append("Datart.cz: požadavky selhaly nebo vypršely (možný výpadek nebo geo-blokace).")

    logger.info("Datart: nalezeno %d nabídek (%d rozbaleno/zánovní/použité).", len(dedup), sum(1 for o in dedup.values() if o.condition != "new"))
    return list(dedup.values())
