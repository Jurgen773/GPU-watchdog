from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml
from dotenv import load_dotenv

from engine import CONDITION_LABELS_CZ, EvaluationReport, evaluate_offers
from notifier import maybe_send_error_alert, notify_deals, send_test_email
from providers import GpuOffer
from providers.alza_apify import fetch_alza_apify_offers
from providers.datart import fetch_datart_offers
from providers.mironet import fetch_mironet_offers
from providers.suntech import fetch_suntech_offers

ROOT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = ROOT_DIR / "config.yaml"
STATE_FILE = ROOT_DIR / "state.json"
DOCS_DATA_FILE = ROOT_DIR / "docs" / "data.json"
PRAGUE_TZ = ZoneInfo("Europe/Prague")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("watchdog")


def load_config(path: Path = CONFIG_FILE) -> dict[str, Any]:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Neplatná konfigurace v {path}")
    return raw


def load_state(path: Path = STATE_FILE) -> dict[str, Any]:
    if not path.exists():
        return {"seen": {}, "price_history": {}, "last_error_alert_at": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("seen", {})
            data.setdefault("price_history", {})
            return data
    except (OSError, ValueError) as exc:
        logger.warning("Nepodařilo se načíst %s (%s); začínám s čistým stavem.", path, exc)
    return {"seen": {}, "price_history": {}, "last_error_alert_at": None}


def save_state(state: dict[str, Any], path: Path = STATE_FILE) -> None:
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_dashboard_payload(
    report: EvaluationReport,
    config: dict[str, Any],
    state: dict[str, Any],
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    now = now_utc or datetime.now(timezone.utc)
    now_cz = now.astimezone(PRAGUE_TZ).strftime("%d.%m.%Y %H:%M")

    deals_out = []
    for d in report.matching_deals:
        o = d.offer
        deals_out.append(
            {
                "id": o.id,
                "provider": o.provider,
                "chip": o.chip,
                "title": o.title,
                "url": o.url,
                "price_czk": o.price_czk,
                "condition": o.condition,
                "condition_label": CONDITION_LABELS_CZ.get(o.condition, o.condition),
                "warranty_months": o.warranty_months,
                "in_stock": o.in_stock,
                "availability_text": o.availability_text,
                "is_preferred": o.is_preferred,
                "reference_model_price_czk": d.reference_model_price_czk,
                "cheapest_new_chip_price_czk": d.cheapest_new_chip_price_czk,
                "discount_vs_model_pct": d.discount_vs_model_pct,
                "discount_vs_cheapest_new_pct": d.discount_vs_cheapest_new_pct,
                "effective_discount_pct": d.effective_discount_pct,
                "savings_vs_ref_czk": d.savings_vs_ref_czk,
            }
        )

    return {
        "updated_at_cz": now_cz,
        "total_offers_scanned": report.total_offers_scanned,
        "open_box_offers_scanned": report.open_box_offers_scanned,
        "cheapest_new_by_chip": report.cheapest_new_by_chip,
        "active_deals": deals_out,
        "price_history": state.get("price_history") or {},
        "config_summary": {
            "conditions": config.get("conditions") or {},
            "chips": config.get("chips") or {},
            "providers": {
                name: bool((cfg or {}).get("enabled", False))
                for name, cfg in (config.get("providers") or {}).items()
            },
        },
    }


def _dashboard_changed(new_payload: dict[str, Any], path: Path = DOCS_DATA_FILE) -> bool:
    """Compare dashboard payload ignoring `updated_at_cz` so idle 15-min runs create 0 git commits."""
    if not path.exists():
        return True
    try:
        old_payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(old_payload, dict):
        return True
    old_cmp = {k: v for k, v in old_payload.items() if k != "updated_at_cz"}
    new_cmp = {k: v for k, v in new_payload.items() if k != "updated_at_cz"}
    return old_cmp != new_cmp


def collect_all_offers(config: dict[str, Any], errors_out: list[str]) -> list[GpuOffer]:
    chips_cfg = config.get("chips") or {}
    enabled_chips = {
        chip for chip, cfg in chips_cfg.items() if isinstance(cfg, dict) and cfg.get("enabled", True)
    }
    if not enabled_chips:
        logger.warning("V config.yaml není zapnutý žádný GPU čip.")
        return []

    providers_cfg = config.get("providers") or {}
    tasks: list[tuple[str, Any]] = []

    if (providers_cfg.get("datart") or {}).get("enabled", True):
        tasks.append(("Datart", lambda errs: fetch_datart_offers(enabled_chips, errors_out=errs)))
    if (providers_cfg.get("mironet") or {}).get("enabled", True):
        tasks.append(("Mironet", lambda errs: fetch_mironet_offers(enabled_chips, errors_out=errs)))
    if (providers_cfg.get("suntech") or {}).get("enabled", True):
        tasks.append(("Suntech", lambda errs: fetch_suntech_offers(enabled_chips, errors_out=errs)))
    apify_cfg = providers_cfg.get("alza_apify") or {}
    if apify_cfg.get("enabled", False):
        actor_id = str(apify_cfg.get("actor_id") or "")
        tasks.append(("Alza (Apify)", lambda errs: fetch_alza_apify_offers(enabled_chips, actor_id=actor_id, errors_out=errs)))

    all_offers: list[GpuOffer] = []
    if not tasks:
        return all_offers

    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = []
        for name, fn in tasks:
            local_errs: list[str] = []
            futures.append((name, local_errs, pool.submit(fn, local_errs)))
        for name, local_errs, fut in futures:
            try:
                all_offers.extend(fut.result())
            except Exception as exc:
                msg = f"{name}: neočekávaná chyba ({exc})"
                logger.error(msg)
                errors_out.append(msg)
            errors_out.extend(local_errs)

    return all_offers


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Deterministic CZ GPU open-box & price watchdog (0 AI).")
    parser.add_argument("--dry-run", action="store_true", help="Naposílej e-maily ani neukládej soubory.")
    parser.add_argument("--reset-state", action="store_true", help="Vymaž state.json (znovu upozorní na aktuální kusy).")
    parser.add_argument("--test-email", action="store_true", help="Pošli testovací e-mail pro ověření Gmail SMTP.")
    return parser.parse_args()


def main() -> int:
    load_dotenv()
    args = parse_args()

    reset_env = (os.environ.get("RESET_STATE") or "").strip().lower() in ("1", "true", "yes")
    test_email_env = (os.environ.get("TEST_EMAIL") or "").strip().lower() in ("1", "true", "yes")
    dry_run_env = (os.environ.get("DRY_RUN") or "").strip().lower() in ("1", "true", "yes")

    dry_run = args.dry_run or dry_run_env
    reset_requested = args.reset_state or reset_env
    test_email_requested = args.test_email or test_email_env

    if test_email_requested:
        ok = send_test_email()
        return 0 if ok else 1

    config = load_config()
    state = {"seen": {}, "price_history": {}, "last_error_alert_at": None} if reset_requested else load_state()

    run_errors: list[str] = []
    offers = collect_all_offers(config, run_errors)
    report = evaluate_offers(offers, config, state)

    logger.info(
        "Shrnutí běhu: celkem %d nabídek (%d rozbaleno/zánovní), %d splňuje limity, %d nových alertů.",
        report.total_offers_scanned,
        report.open_box_offers_scanned,
        len(report.matching_deals),
        len(report.alerts_to_send),
    )
    for chip, info in sorted(report.cheapest_new_by_chip.items()):
        logger.info("  Nejlevnější NOVÁ %-11s: %6d Kč (%s — %s)", chip, info["price_czk"], info["provider"], info["title"][:60])

    for d in report.alerts_to_send:
        logger.info(
            "ALERT [%s | %s | %s] %s | %d Kč (sleva %s%%) -> %s",
            d.reason,
            d.offer.provider,
            d.offer.condition,
            d.offer.title,
            d.offer.price_czk,
            f"{d.effective_discount_pct:.1f}" if d.effective_discount_pct is not None else "?",
            d.offer.url,
        )

    if dry_run:
        logger.info("Dry-run režim: přeskakuji e-maily i zápis souborů.")
        return 0

    if report.alerts_to_send:
        notify_deals(report.alerts_to_send, config.get("notifications") or {})

    error_alert_sent = False
    if run_errors:
        cooldown_h = float((config.get("general") or {}).get("error_alert_cooldown_hours") or 6.0)
        error_alert_sent = maybe_send_error_alert(list(dict.fromkeys(run_errors)), state, cooldown_hours=cooldown_h)

    dash_payload = build_dashboard_payload(report, config, state)
    dash_changed = _dashboard_changed(dash_payload)

    if report.state_changed or reset_requested or error_alert_sent:
        save_state(state)
    if dash_changed or reset_requested:
        DOCS_DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
        DOCS_DATA_FILE.write_text(json.dumps(dash_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        logger.info("Aktualizován dashboard %s.", DOCS_DATA_FILE.name)
    else:
        logger.info("Žádná změna oproti minulému běhu — 0 zápisů souborů a 0 prázdných git commitů.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
