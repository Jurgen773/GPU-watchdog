from __future__ import annotations

import re
import unicodedata

# Strict accessory / non-GPU denylist (prevents holders, risers, cables, waterblocks, PCs, laptops)
_NON_GPU_RE = re.compile(
    r"\b(?:"
    r"dr[zž][aá]k|podp[eě]r\w*|holder|bracket|riser|kabel|cable|adapt[eé]r|redukce|"
    r"vodn[ií]\s*blok|water\s*block|waterblock|ek[\s-]?quantum|backplate|chladi[cč]|ventil[aá]tor|"
    r"notebook|laptop|sestava|po[cč][ií]ta[cč]|stoln[ií]\s*pc|hern[ií]\s*pc|all[\s-]?in[\s-]?one|"
    r"monitor|zdroj|sk[rř][ií][nň]|kl[aá]vesnic|my[sš]|sluch[aá]tk|podlo[zž]k|bra[sš]n|batoh|"
    r"karta\s+pam[eě][tť]|sd\s+karta|zvukov[aá]\s+karta|s[ií][tť]ov[aá]\s+karta"
    r")\b",
    re.IGNORECASE,
)

# Strictly separated GPU chip patterns (order matters: 5070 Ti checked BEFORE 5070; 9070 XT BEFORE non-XT)
_CHIP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("RTX 5070 Ti", re.compile(r"\brtx\s*5070\s*ti\b", re.IGNORECASE)),
    ("RTX 5070", re.compile(r"\brtx\s*5070\b(?!\s*(?:ti|super)\b)", re.IGNORECASE)),
    ("RX 9070 XT", re.compile(r"\brx\s*9070\s*xt\b", re.IGNORECASE)),
]

# Condition detectors (checked in priority order across badges, URLs, and title)
_POUZITE_RE = re.compile(r"\b(?:pou[zž]it[eéaáyýo]?|bazarov[eéaáyý]?|repasovan[eéaáyý]?|second[\s-]?hand)\b", re.IGNORECASE)
_ZANOVNI_RE = re.compile(r"\b(?:z[aá]novn[ií]|vystaven[eéaáyýo]?|p[rř]edv[aá]d[eě]c[ií]|otev[rř]en[eé]\s*vystaven)\b", re.IGNORECASE)
_ROZBALENO_RE = re.compile(r"\b(?:rozbalen[eéaáyýo]?|open[\s-]?box|po[sš]kozen[yý]\s*obal)\b", re.IGNORECASE)

_WARRANTY_RE = re.compile(r"(\d{1,2})\s*m[eě]s[ií]c[uůy]?\s*z[aá]ruk|z[aá]ruk\w*\s*(\d{1,2})\s*m", re.IGNORECASE)

# Words stripped when building a normalized model key (to pair an open-box SKU with its identical new SKU)
_MODEL_NOISE_RE = re.compile(
    r"\b(?:"
    r"grafick[aá]\s+karta|vga|nvidia|geforce|amd|radeon|"
    r"rozbalen[eéaáyýo]?|z[aá]novn[ií]|pou[zž]it[eéaáyýo]?|vystaven[eéaáyýo]?|bazar|"
    r"z[aá]ruka|\d+\s*m[eě]s[ií]c[uůy]?|gddr[67]x?|pcie|pci[\s-]?express|"
    r"\d+x?\s*(?:hdmi|dp|displayport)|[cč]ern[aá]|b[ií]l[aá]|black|white"
    r")\b",
    re.IGNORECASE,
)


def _strip_accents(text: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch))


def detect_gpu_chip(title: str, description: str = "") -> str | None:
    """
    Strictly classify a product title into one of the 3 target GPU chips:
    'RTX 5070 Ti', 'RTX 5070', or 'RX 9070 XT'.
    Returns None for accessories, whole PCs, laptops, or non-target chips (e.g. RX 9070 non-XT / GRE).
    """
    t = (title or "").strip()
    if not t:
        return None
    if _NON_GPU_RE.search(t):
        return None
    # Check title first (primary truth)
    for chip, pattern in _CHIP_PATTERNS:
        if pattern.search(t):
            return chip
    # Fallback to short description ONLY if title doesn't contradict with another GPU model
    if description and not re.search(r"\b(?:rtx|gtx|rx)\s*\d{3,4}\b", t, re.IGNORECASE):
        for chip, pattern in _CHIP_PATTERNS:
            if pattern.search(description[:300]):
                return chip
    return None


def detect_condition(
    title: str,
    badges: list[str] | None = None,
    url: str = "",
) -> str:
    """
    Detect item condition: 'rozbaleno' | 'zanovni' | 'pouzite' | 'new'.
    Checks explicit shop condition badges first, then title and URL slug.
    """
    badge_blob = " ".join(badges or [])
    for blob in (badge_blob, title or "", url or ""):
        if not blob:
            continue
        if _ROZBALENO_RE.search(blob):
            return "rozbaleno"
        if _ZANOVNI_RE.search(blob):
            return "zanovni"
        if _POUZITE_RE.search(blob):
            return "pouzite"
    return "new"


def detect_warranty_months(text: str, condition: str) -> int | None:
    """Extract warranty length in months from title/text, or sensible default for CZ e-shops."""
    m = _WARRANTY_RE.search(text or "")
    if m:
        raw = m.group(1) or m.group(2)
        if raw and raw.isdigit():
            val = int(raw)
            if 1 <= val <= 60:
                return val
    if condition == "rozbaleno":
        return 24
    if condition == "zanovni":
        return 21
    if condition == "pouzite":
        return 12
    return None


def build_model_key(chip: str, title: str) -> str:
    """
    Build a normalized model fingerprint (e.g. 'rtx 5070 ti|asus prime oc 16g')
    so an open-box SKU can be accurately matched against the identical NEW SKU on the same shop.
    """
    cleaned = _MODEL_NOISE_RE.sub(" ", title or "")
    # Remove parenthetical manufacturer codes only after keeping main tokens
    cleaned = re.sub(r"\([^)]*\)", " ", cleaned)
    cleaned = _strip_accents(cleaned).lower()
    cleaned = re.sub(r"[^a-z0-9]+", " ", cleaned).strip()
    # Keep first 6 meaningful tokens for stable matching across slight title variations
    tokens = [tok for tok in cleaned.split() if len(tok) >= 2][:6]
    return f"{chip.lower()}|{' '.join(tokens)}"


def matches_keywords(title: str, keywords: list[str] | None) -> bool:
    if not keywords:
        return False
    low = _strip_accents(title or "").lower()
    for kw in keywords:
        k = _strip_accents(str(kw or "").strip()).lower()
        if k and k in low:
            return True
    return False
