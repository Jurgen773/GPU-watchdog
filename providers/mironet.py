from __future__ import annotations

import logging
import re
import time
from urllib.parse import quote_plus, urljoin

import requests
from bs4 import BeautifulSoup

from classifier import build_model_key, detect_condition, detect_gpu_chip, detect_warranty_months
from providers import DEFAULT_HEADERS, GpuOffer, parse_price_czk

logger = logging.getLogger(__name__)

MIRONET_BASE_URL = "https://www.mironet.cz"
MIRONET_SEARCH_URL = f"{MIRONET_BASE_URL}/ProductList/showSearch?EXPS={{query}}"

_OUT_OF_STOCK_RE = re.compile(r"(?:nen[ií]\s+skladem|vyprod[aá]no|nelze\s+objednat|hl[ií]dac[ií]\s+pes|ukon[cč]en)", re.IGNORECASE)
_IN_STOCK_BTN_RE = re.compile(r"(?:do\s+ko[sš][ií]ku|koupit)", re.IGNORECASE)
_DP_ID_RE = re.compile(r"\+dp(\d+)/?")
_ROBOT_CHECK_RE = re.compile(r"(?:ov[eě][rř]te,\s*[zž]e\s+nejste\s+robot|captcha)", re.IGNORECASE)


def parse_mironet_html(html: str, enabled_chips: set[str]) -> list[GpuOffer]:
    """Parse product cards (`div.item_b`) from Mironet.cz search or výprodej HTML pages."""
    soup = BeautifulSoup(html, "lxml")
    offers: list[GpuOffer] = []

    for card in soup.select("div.item_b"):
        name_link = card.select_one("a.item_b_name[href]")
        if not name_link:
            continue
        h2 = name_link.select_one("h2")
        title = (h2.get_text(" ", strip=True) if h2 else name_link.get_text(" ", strip=True)).strip()
        href = (name_link.get("href") or "").strip()
        if not title or not href:
            continue

        desc_el = card.select_one("a.item_b_popis")
        desc = desc_el.get_text(" ", strip=True) if desc_el else ""
        chip = detect_gpu_chip(title, desc)
        if not chip or chip not in enabled_chips:
            continue

        price_el = card.select_one("div.item_b_cena")
        price_czk = parse_price_czk(price_el.get_text(" ", strip=True) if price_el else None)
        if price_czk is None:
            continue

        orig_el = card.select_one("div.item_s_cena")
        orig_price = parse_price_czk(orig_el.get_text(" ", strip=True) if orig_el else None)
        if orig_price is not None and orig_price <= price_czk:
            orig_price = None

        badges: list[str] = []
        for badge_el in card.select(".iabStatus, .ikonyAkceBox"):
            dt = str(badge_el.get("data-type") or "").strip()
            txt = badge_el.get_text(" ", strip=True)
            if dt:
                badges.append(dt)
            if txt:
                badges.append(txt)

        url = urljoin(MIRONET_BASE_URL, href)
        condition = detect_condition(title, badges=badges, url=url)
        warranty = detect_warranty_months(f"{title} {desc}", condition)

        # Availability: check BuyForm button text ('Do košíku' / 'Koupit' vs out-of-stock / Hlídací pes)
        btn_row = card.select_one("div.plistBtnRow")
        btn_txt = btn_row.get_text(" ", strip=True) if btn_row else ""
        buy_span = card.select_one('span[data-buy-text]')
        buy_text = str(buy_span.get("data-buy-text") or "") if buy_span else btn_txt

        if _OUT_OF_STOCK_RE.search(btn_txt):
            in_stock = False
            avail_txt = "Není skladem"
        elif _IN_STOCK_BTN_RE.search(buy_text) or _IN_STOCK_BTN_RE.search(btn_txt):
            in_stock = True
            avail_txt = "K objednání (Do košíku)"
        else:
            in_stock = False
            avail_txt = btn_txt[:40] or "Nedostupné"

        # Stable ID from data-product-id / div id / +dpXXXXX
        raw_id = ""
        div_id = str(card.get("id") or "")
        if div_id.startswith("item_b_"):
            raw_id = div_id[len("item_b_") :]
        if not raw_id:
            m_dp = _DP_ID_RE.search(href)
            raw_id = m_dp.group(1) if m_dp else str(card.get("data-code") or href)

        offers.append(
            GpuOffer(
                id=f"mironet:{raw_id}",
                provider="Mironet",
                chip=chip,
                title=title,
                url=url,
                price_czk=price_czk,
                condition=condition,
                in_stock=in_stock,
                availability_text=avail_txt,
                original_price_czk=orig_price,
                warranty_months=warranty,
                model_key=build_model_key(chip, title),
            )
        )

    return offers


def fetch_mironet_offers(
    enabled_chips: set[str],
    delay_seconds: float = 0.35,
    errors_out: list[str] | None = None,
) -> list[GpuOffer]:
    """Fetch new + rozbaleno/zánovní GPU offers from Mironet.cz."""
    queries: list[str] = []
    for chip in sorted(enabled_chips):
        queries.append(chip)
        queries.append(f"rozbaleno {chip}")
    queries.extend(["rozbaleno graficka karta", "zanovni graficka karta"])

    dedup: dict[str, GpuOffer] = {}
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    failed = 0
    consecutive_failures = 0

    try:
        for idx, q in enumerate(queries):
            url = MIRONET_SEARCH_URL.format(query=quote_plus(q))
            try:
                resp = session.get(url, timeout=(6, 12))
                resp.raise_for_status()
                resp.encoding = "utf-8"
                consecutive_failures = 0
            except requests.RequestException as exc:
                failed += 1
                consecutive_failures += 1
                logger.warning("Mironet fetch failed (%s): %s", q, exc)
                if consecutive_failures >= 2 and not dedup:
                    logger.warning("Mironet: 2 po sobě jdoucí chyby — ukončuji zbývající dotazy (fail-fast).")
                    break
                continue

            if _ROBOT_CHECK_RE.search(resp.text[:3000]):
                msg = "Mironet.cz: vrátil CAPTCHA kontrolu ('Ověřte, že nejste robot' — typické z US GitHub Actions IP)."
                logger.warning(msg)
                if errors_out is not None:
                    errors_out.append(msg)
                break

            for offer in parse_mironet_html(resp.text, enabled_chips):
                existing = dedup.get(offer.id)
                if existing is None or (offer.condition != "new" and existing.condition == "new"):
                    dedup[offer.id] = offer

            if delay_seconds > 0 and idx + 1 < len(queries):
                time.sleep(delay_seconds)
    finally:
        session.close()

    if (failed == len(queries) or (consecutive_failures >= 2 and not dedup)) and queries and errors_out is not None:
        errors_out.append("Mironet.cz: požadavky selhaly nebo vypršely (možný výpadek nebo geo-blokace).")

    logger.info("Mironet: nalezeno %d nabídek (%d rozbaleno/zánovní/použité).", len(dedup), sum(1 for o in dedup.values() if o.condition != "new"))
    return list(dedup.values())
