from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from classifier import matches_keywords
from providers import GpuOffer

CONDITION_LABELS_CZ: dict[str, str] = {
    "rozbaleno": "Rozbaleno",
    "zanovni": "Zánovní",
    "pouzite": "Použité",
    "new": "Nová (pod limitem)",
}


@dataclass
class EvaluatedDeal:
    """An offer that passed all configured thresholds (Anti-Fake-Discount, price cap, stock, keywords)."""

    offer: GpuOffer
    reason: str  # 'new_offer' | 'price_drop' | 'restock'
    previous_price_czk: int | None = None
    reference_model_price_czk: int | None = None
    cheapest_new_chip_price_czk: int | None = None
    discount_vs_model_pct: float | None = None
    discount_vs_cheapest_new_pct: float | None = None  # positive = cheaper than cheapest NEW card of this chip!
    effective_discount_pct: float | None = None
    savings_vs_ref_czk: int | None = None


@dataclass
class EvaluationReport:
    """Complete deterministic run result."""

    matching_deals: list[EvaluatedDeal] = field(default_factory=list)  # All currently qualifying deals (for dashboard)
    alerts_to_send: list[EvaluatedDeal] = field(default_factory=list)  # Only NEW / price-dropped / restocked deals
    cheapest_new_by_chip: dict[str, dict[str, Any]] = field(default_factory=dict)
    total_offers_scanned: int = 0
    open_box_offers_scanned: int = 0
    state_changed: bool = False


def compute_reference_prices(offers: list[GpuOffer]) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, str], int]]:
    """
    Compute two objective market baselines from live scraped offers:
      1. `cheapest_new_by_chip`: cheapest IN-STOCK NEW card per chip across all shops
         (falls back to any NEW card of that chip if none are in stock).
      2. `same_model_new_prices`: cheapest NEW price per `(provider, model_key)` and
         `("*", model_key)` so open-box discounts are verified against the real new price,
         not inflated strikethrough prices!
    """
    cheapest_new_in_stock: dict[str, GpuOffer] = {}
    cheapest_new_any: dict[str, GpuOffer] = {}
    same_model_new: dict[tuple[str, str], int] = {}

    for offer in offers:
        if offer.condition != "new":
            continue
        prev_any = cheapest_new_any.get(offer.chip)
        if prev_any is None or offer.price_czk < prev_any.price_czk:
            cheapest_new_any[offer.chip] = offer
        if offer.in_stock:
            prev_in = cheapest_new_in_stock.get(offer.chip)
            if prev_in is None or offer.price_czk < prev_in.price_czk:
                cheapest_new_in_stock[offer.chip] = offer

        if offer.model_key:
            for mk_key in ((offer.provider, offer.model_key), ("*", offer.model_key)):
                cur = same_model_new.get(mk_key)
                if cur is None or offer.price_czk < cur:
                    same_model_new[mk_key] = offer.price_czk

    cheapest_new_by_chip: dict[str, dict[str, Any]] = {}
    for chip in sorted(set(cheapest_new_any.keys()) | set(cheapest_new_in_stock.keys())):
        best = cheapest_new_in_stock.get(chip) or cheapest_new_any[chip]
        cheapest_new_by_chip[chip] = {
            "price_czk": best.price_czk,
            "provider": best.provider,
            "title": best.title,
            "url": best.url,
            "in_stock": best.in_stock,
        }
    return cheapest_new_by_chip, same_model_new


def evaluate_offers(
    offers: list[GpuOffer],
    config: dict[str, Any],
    state: dict[str, Any],
    now_utc: datetime | None = None,
) -> EvaluationReport:
    """
    Deterministically evaluate all scraped GPU offers against `config.yaml`:
      - Filters by chip enablement, stock availability, blocked keywords, condition rules,
        absolute price cap, minimum discount %, and Anti-Fake-Discount ceiling vs cheapest NEW.
      - Deduplicates alerts against `state["seen"]` (triggers only on new offer, restock, or
        meaningful price drop >= repeat_alert_min_drop_czk / repeat_alert_min_drop_pct).
      - Updates 30-day rolling lowest-price history in `state["price_history"]`.
    """
    now = now_utc or datetime.now(timezone.utc)
    now_iso = now.isoformat()
    today_str = now.strftime("%Y-%m-%d")

    general = config.get("general") or {}
    conditions_cfg = config.get("conditions") or {}
    chips_cfg = config.get("chips") or {}

    only_in_stock = bool(general.get("only_in_stock", True))
    min_drop_czk = int(general.get("repeat_alert_min_drop_czk") or 300)
    min_drop_pct = float(general.get("repeat_alert_min_drop_pct") or 2.0)
    restock_alert = bool(general.get("restock_alert", True))
    history_days = int(general.get("price_history_days") or 30)

    cheapest_new_by_chip, same_model_new = compute_reference_prices(offers)

    report = EvaluationReport(
        cheapest_new_by_chip=cheapest_new_by_chip,
        total_offers_scanned=len(offers),
        open_box_offers_scanned=sum(1 for o in offers if o.condition != "new"),
    )

    seen: dict[str, dict[str, Any]] = state.setdefault("seen", {})
    history: dict[str, list[dict[str, Any]]] = state.setdefault("price_history", {})

    # Track lowest observed prices today for 30-day chart/history
    today_min_new: dict[str, int] = {chip: info["price_czk"] for chip, info in cheapest_new_by_chip.items()}
    today_min_open: dict[str, int] = {}

    active_qualifying_ids: set[str] = set()

    for offer in offers:
        chip_rule = chips_cfg.get(offer.chip)
        if not isinstance(chip_rule, dict) or not chip_rule.get("enabled", True):
            continue

        if offer.condition != "new" and (offer.in_stock or not only_in_stock):
            cur_open = today_min_open.get(offer.chip)
            if cur_open is None or offer.price_czk < cur_open:
                today_min_open[offer.chip] = offer.price_czk

        if only_in_stock and not offer.in_stock:
            continue

        if matches_keywords(offer.title, chip_rule.get("blocked_keywords")):
            continue

        offer.is_preferred = matches_keywords(offer.title, chip_rule.get("preferred_keywords"))

        cheapest_new_info = cheapest_new_by_chip.get(offer.chip)
        cheapest_new_price = int(cheapest_new_info["price_czk"]) if cheapest_new_info else None

        # Resolve same-model new reference price (shop-exact -> cross-shop exact -> crossed-out price)
        model_ref_price: int | None = None
        if offer.model_key:
            model_ref_price = same_model_new.get((offer.provider, offer.model_key)) or same_model_new.get(
                ("*", offer.model_key)
            )
        if offer.original_price_czk and (model_ref_price is None or offer.original_price_czk < model_ref_price):
            # Prefer real live new price when cheaper than inflated strikethrough price
            if model_ref_price is None:
                model_ref_price = offer.original_price_czk

        disc_vs_model: float | None = None
        if model_ref_price and model_ref_price > 0:
            disc_vs_model = round(((model_ref_price - offer.price_czk) / model_ref_price) * 100.0, 1)

        disc_vs_cheapest_new: float | None = None
        if cheapest_new_price and cheapest_new_price > 0:
            disc_vs_cheapest_new = round(((cheapest_new_price - offer.price_czk) / cheapest_new_price) * 100.0, 1)

        qualifies = False
        effective_disc: float | None = None
        savings_czk: int | None = None

        if offer.condition == "new":
            watch_new_cap = chip_rule.get("watch_new_below_czk")
            if watch_new_cap is not None and offer.price_czk <= int(watch_new_cap):
                qualifies = True
                effective_disc = disc_vs_model
                if model_ref_price and model_ref_price > offer.price_czk:
                    savings_czk = model_ref_price - offer.price_czk
        else:
            cond_rule = conditions_cfg.get(offer.condition)
            if not isinstance(cond_rule, dict) or not cond_rule.get("enabled", False):
                continue

            max_price = chip_rule.get("max_price_czk")
            if max_price is not None and offer.price_czk > int(max_price):
                continue

            min_disc = chip_rule.get("min_discount_pct_override")
            if min_disc is None:
                min_disc = cond_rule.get("min_discount_pct", 10.0)
            min_disc_f = float(min_disc)

            # Anti-Fake-Discount ceiling vs cheapest NEW card of this chip
            max_above_new = cond_rule.get("max_above_cheapest_new_pct")
            if max_above_new is not None and cheapest_new_price is not None and cheapest_new_price > 0:
                allowed_ceiling = cheapest_new_price * (1.0 + float(max_above_new) / 100.0)
                if offer.price_czk > allowed_ceiling:
                    continue

            # Effective discount: prefer discount vs same model's real new price, fall back to cheapest new chip
            effective_disc = disc_vs_model if disc_vs_model is not None else disc_vs_cheapest_new
            if effective_disc is None or effective_disc < min_disc_f:
                continue

            ref_for_savings = model_ref_price or cheapest_new_price
            if ref_for_savings and ref_for_savings > offer.price_czk:
                savings_czk = ref_for_savings - offer.price_czk
            qualifies = True

        if not qualifies:
            continue

        active_qualifying_ids.add(offer.id)

        # Deduplication & re-alert decision against `state["seen"]`
        prev = seen.get(offer.id)
        alert_reason: str | None = None
        prev_price: int | None = None

        if prev is None:
            alert_reason = "new_offer"
        else:
            prev_price = prev.get("last_alerted_price_czk")
            was_in_stock = bool(prev.get("in_stock", True))
            if not was_in_stock and offer.in_stock and restock_alert:
                alert_reason = "restock"
            elif isinstance(prev_price, (int, float)) and prev_price > 0 and offer.price_czk < prev_price:
                drop_czk = int(prev_price - offer.price_czk)
                drop_pct = (drop_czk / float(prev_price)) * 100.0
                if drop_czk >= min_drop_czk or drop_pct >= min_drop_pct:
                    alert_reason = "price_drop"

        deal = EvaluatedDeal(
            offer=offer,
            reason=alert_reason or "active",
            previous_price_czk=prev_price if alert_reason == "price_drop" else None,
            reference_model_price_czk=model_ref_price,
            cheapest_new_chip_price_czk=cheapest_new_price,
            discount_vs_model_pct=disc_vs_model,
            discount_vs_cheapest_new_pct=disc_vs_cheapest_new,
            effective_discount_pct=effective_disc,
            savings_vs_ref_czk=savings_czk,
        )
        report.matching_deals.append(deal)

        if alert_reason is not None:
            report.alerts_to_send.append(deal)
            seen[offer.id] = {
                "provider": offer.provider,
                "chip": offer.chip,
                "title": offer.title[:140],
                "condition": offer.condition,
                "url": offer.url,
                "last_alerted_price_czk": offer.price_czk,
                "in_stock": offer.in_stock,
                "first_seen": (prev or {}).get("first_seen") or now_iso,
                "last_alerted_at": now_iso,
            }
            report.state_changed = True
        elif prev is not None and not bool(prev.get("in_stock", True)) and offer.in_stock:
            prev["in_stock"] = True
            report.state_changed = True

    # Mark previously seen offers that disappeared or went out of stock so restocks trigger later
    offers_by_id = {o.id: o for o in offers}
    for offer_id, entry in list(seen.items()):
        if not isinstance(entry, dict):
            continue
        cur_offer = offers_by_id.get(offer_id)
        now_available = (offer_id in active_qualifying_ids) or (cur_offer is not None and cur_offer.in_stock)
        if bool(entry.get("in_stock", True)) and not now_available:
            entry["in_stock"] = False
            entry["out_of_stock_since"] = now_iso
            report.state_changed = True

    # Prune very old out-of-stock records (>60d) to keep state.json compact
    cutoff_seen = now - timedelta(days=60)
    for offer_id, entry in list(seen.items()):
        if not entry.get("in_stock", True):
            oos_raw = str(entry.get("out_of_stock_since") or entry.get("last_alerted_at") or "")
            try:
                oos_dt = datetime.fromisoformat(oos_raw.replace("Z", "+00:00"))
                if oos_dt.tzinfo is None:
                    oos_dt = oos_dt.replace(tzinfo=timezone.utc)
                if oos_dt < cutoff_seen:
                    del seen[offer_id]
                    report.state_changed = True
            except ValueError:
                pass

    # Update daily lowest-price history (only mutates state_changed if today's min improved or new day)
    cutoff_day = (now - timedelta(days=history_days)).strftime("%Y-%m-%d")
    for chip in sorted(set(today_min_new.keys()) | set(today_min_open.keys())):
        series = history.setdefault(chip, [])
        trimmed = [pt for pt in series if str(pt.get("date") or "") >= cutoff_day]
        if len(trimmed) != len(series):
            history[chip] = trimmed
            series = trimmed
            report.state_changed = True

        new_min = today_min_new.get(chip)
        open_min = today_min_open.get(chip)
        existing_today = next((pt for pt in series if pt.get("date") == today_str), None)
        if existing_today is None:
            series.append({"date": today_str, "min_new_czk": new_min, "min_open_box_czk": open_min})
            report.state_changed = True
        else:
            if new_min is not None and (
                existing_today.get("min_new_czk") is None or new_min < int(existing_today["min_new_czk"])
            ):
                existing_today["min_new_czk"] = new_min
                report.state_changed = True
            if open_min is not None and (
                existing_today.get("min_open_box_czk") is None or open_min < int(existing_today["min_open_box_czk"])
            ):
                existing_today["min_open_box_czk"] = open_min
                report.state_changed = True

    # Sort matching deals & alerts: preferred/open-box with highest effective discount first, then lowest price
    def _sort_key(d: EvaluatedDeal) -> tuple[int, float, int]:
        return (
            0 if d.offer.condition != "new" else 1,
            -(d.effective_discount_pct or 0.0),
            d.offer.price_czk,
        )

    report.matching_deals.sort(key=_sort_key)
    report.alerts_to_send.sort(key=_sort_key)
    return report
