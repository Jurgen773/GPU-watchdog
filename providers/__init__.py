from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_HEADERS: dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.8",
}

_PRICE_NUM_RE = re.compile(r"(\d[\d\s\u00a0.,]{2,})")


def parse_price_czk(raw: str | int | float | None) -> int | None:
    """Parse Czech currency strings like '21 990 Kč', '21\u00a0990,-', or numeric values into int CZK."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = int(round(raw))
        return val if val >= 1000 else None
    text = str(raw).replace("\u00a0", " ").strip()
    if not text:
        return None
    # Strip decimal haléře like ',00' or '.72' before collapsing separators
    text = re.sub(r"[,.]\d{1,2}(?!\d)", "", text)
    m = _PRICE_NUM_RE.search(text)
    if not m:
        return None
    digits = re.sub(r"[^\d]", "", m.group(1))
    if not digits:
        return None
    val = int(digits)
    return val if 1000 <= val <= 250000 else None


@dataclass
class GpuOffer:
    """Normalized GPU product offer returned by any shop provider."""

    id: str  # Unique stable key: e.g. 'datart:GGBGVN5070GAMOC12G:rozbaleno' or 'mironet:839754'
    provider: str  # 'Datart' | 'Mironet' | 'Suntech' | 'Alza (Apify)'
    chip: str  # 'RTX 5070' | 'RTX 5070 Ti' | 'RX 9070 XT'
    title: str
    url: str
    price_czk: int
    condition: str  # 'new' | 'rozbaleno' | 'zanovni' | 'pouzite'
    in_stock: bool
    availability_text: str = ""
    original_price_czk: int | None = None
    warranty_months: int | None = None
    model_key: str = ""  # Normalized model identifier for matching same-model new prices
    is_preferred: bool = False
