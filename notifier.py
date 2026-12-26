from __future__ import annotations

import html
import logging
import os
import smtplib
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any
from zoneinfo import ZoneInfo

import requests

from engine import CONDITION_LABELS_CZ, EvaluatedDeal

logger = logging.getLogger(__name__)
PRAGUE_TZ = ZoneInfo("Europe/Prague")


def _fmt_czk(val: int | None) -> str:
    if val is None:
        return "—"
    return f"{int(val):,} Kč".replace(",", " ")


def _reason_badge(reason: str) -> tuple[str, str, str]:
    if reason == "price_drop":
        return "📉 ZLEVĚNO", "#fef3c7", "#92400e"
    if reason == "restock":
        return "🔄 ZPĚT SKLADEM", "#dbeafe", "#1e40af"
    return "🆕 NOVÁ NABÍDKA", "#dcfce7", "#166534"


def _condition_colors(condition: str) -> tuple[str, str]:
    if condition == "rozbaleno":
        return "#059669", "#ffffff"
    if condition == "zanovni":
        return "#d97706", "#ffffff"
    if condition == "pouzite":
        return "#6b7280", "#ffffff"
    return "#2563eb", "#ffffff"


def build_plain_text(deals: list[EvaluatedDeal]) -> str:
    now_cz = datetime.now(PRAGUE_TZ).strftime("%d.%m.%Y %H:%M")
    lines = [f"GPU-WATCHDOG — {len(deals)} nových výhodných karet ({now_cz})", ""]
    for idx, d in enumerate(deals, start=1):
        o = d.offer
        star = "⭐ " if o.is_preferred else ""
        cond_lbl = CONDITION_LABELS_CZ.get(o.condition, o.condition)
        warr = f" ({o.warranty_months}m záruka)" if o.warranty_months else ""
        reason_txt = {"price_drop": "ZLEVĚNO", "restock": "ZPĚT SKLADEM"}.get(d.reason, "NOVÉ")
        lines.append(f"{idx}. [{reason_txt}] {star}{o.chip} — {cond_lbl}{warr} | {o.provider}")
        lines.append(f"   {o.title}")
        price_line = f"   Cena: {_fmt_czk(o.price_czk)}"
        if d.previous_price_czk:
            price_line += f" (dříve {_fmt_czk(d.previous_price_czk)})"
        if d.effective_discount_pct is not None:
            price_line += f" | sleva -{d.effective_discount_pct:.1f} %"
        if d.savings_vs_ref_czk:
            price_line += f" (-{_fmt_czk(d.savings_vs_ref_czk)})"
        lines.append(price_line)
        if d.cheapest_new_chip_price_czk is not None:
            vs_new = d.discount_vs_cheapest_new_pct
            vs_txt = f" ({vs_new:+.1f} % levnější)" if vs_new is not None else ""
            lines.append(f"   Nejlevnější NOVÁ {o.chip} v e-shopech: {_fmt_czk(d.cheapest_new_chip_price_czk)}{vs_txt}")
        lines.append(f"   Dostupnost: {o.availability_text}")
        lines.append(f"   Odkaz: {o.url}")
        lines.append("")
    return "\n".join(lines)


def build_html_email(deals: list[EvaluatedDeal]) -> str:
    now_cz = datetime.now(PRAGUE_TZ).strftime("%d.%m.%Y %H:%M")
    cards_html: list[str] = []
    for d in deals:
        o = d.offer
        cond_bg, cond_fg = _condition_colors(o.condition)
        cond_lbl = CONDITION_LABELS_CZ.get(o.condition, o.condition)
        if o.warranty_months:
            cond_lbl += f" ({o.warranty_months}m)"
        r_lbl, r_bg, r_fg = _reason_badge(d.reason)
        star_html = '<span style="color:#d97706;font-weight:700;margin-right:4px;">⭐</span>' if o.is_preferred else ""

        disc_badge = ""
        if d.effective_discount_pct is not None:
            sav = f" (&minus;{_fmt_czk(d.savings_vs_ref_czk)})" if d.savings_vs_ref_czk else ""
            disc_badge = (
                f'<span style="display:inline-block;background:#ecfdf5;color:#047857;font-size:13px;'
                f'font-weight:700;padding:3px 9px;border-radius:6px;margin-left:8px;">'
                f'&minus;{d.effective_discount_pct:.1f}&nbsp;%{sav}</span>'
            )

        prev_html = ""
        if d.previous_price_czk:
            prev_html = f'<span style="text-decoration:line-through;color:#9ca3af;font-size:13px;margin-left:8px;">{_fmt_czk(d.previous_price_czk)}</span>'

        compare_parts: list[str] = []
        if d.reference_model_price_czk:
            compare_parts.append(f"Stejný model nový: <strong>{_fmt_czk(d.reference_model_price_czk)}</strong>")
        if d.cheapest_new_chip_price_czk:
            vs_pct = d.discount_vs_cheapest_new_pct
            vs_color = "#059669" if (vs_pct or 0) >= 0 else "#dc2626"
            vs_label = f' (<span style="color:{vs_color};font-weight:700;">{vs_pct:+.1f}&nbsp;% pod nejlevnější novou</span>)' if vs_pct is not None else ""
            compare_parts.append(f"Nejlevnější nová {html.escape(o.chip)}: <strong>{_fmt_czk(d.cheapest_new_chip_price_czk)}</strong>{vs_label}")

        compare_html = (
            f'<div style="font-size:12px;color:#4b5563;margin-top:8px;line-height:1.5;">{" &bull; ".join(compare_parts)}</div>'
            if compare_parts
            else ""
        )

        cards_html.append(
            f"""
            <div style="border:1px solid #e5e7eb;border-radius:10px;padding:15px 18px;margin-bottom:14px;background:#ffffff;">
              <div style="margin-bottom:8px;">
                <span style="display:inline-block;background:#111827;color:#ffffff;font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;margin-right:6px;">{html.escape(o.provider)}</span>
                <span style="display:inline-block;background:#eef2ff;color:#3730a3;font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;margin-right:6px;">{html.escape(o.chip)}</span>
                <span style="display:inline-block;background:{cond_bg};color:{cond_fg};font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;margin-right:6px;">{html.escape(cond_lbl)}</span>
                <span style="display:inline-block;background:{r_bg};color:{r_fg};font-size:11px;font-weight:700;padding:2px 8px;border-radius:999px;">{r_lbl}</span>
              </div>
              <h3 style="margin:0 0 8px 0;font-size:16px;line-height:1.35;color:#111827;">
                {star_html}<a href="{html.escape(o.url, quote=True)}" style="color:#111827;text-decoration:none;">{html.escape(o.title)}</a>
              </h3>
              <div style="margin-bottom:6px;">
                <span style="font-size:20px;font-weight:800;color:#111827;">{_fmt_czk(o.price_czk)}</span>{prev_html}{disc_badge}
              </div>
              <div style="font-size:12px;color:#059669;font-weight:600;">📦 {html.escape(o.availability_text)}</div>
              {compare_html}
              <div style="margin-top:12px;">
                <a href="{html.escape(o.url, quote=True)}" style="display:inline-block;background:#111827;color:#ffffff;font-size:13px;font-weight:600;padding:8px 14px;border-radius:6px;text-decoration:none;">Otevřít v e-shopu &rarr;</a>
              </div>
            </div>
            """
        )

    return f"""<!DOCTYPE html>
<html lang="cs">
<body style="margin:0;padding:20px;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;color:#111827;">
  <div style="max-width:680px;margin:0 auto;">
    <div style="background:#111827;color:#ffffff;padding:18px 22px;border-radius:10px;margin-bottom:16px;">
      <div style="font-size:12px;text-transform:uppercase;letter-spacing:0.8px;color:#93c5fd;font-weight:700;">GPU Watchdog &bull; 0 AI</div>
      <h1 style="margin:6px 0 4px 0;font-size:20px;">Nalezeno {len(deals)} výhodných GPU nabídek</h1>
      <div style="font-size:12px;color:#d1d5db;">Čas kontroly: {now_cz}</div>
    </div>
    {"".join(cards_html)}
  </div>
</body>
</html>"""


def _send_gmail(subject: str, plain_body: str, html_body: str | None = None) -> bool:
    gmail_user = (os.environ.get("GMAIL_USER") or "").strip()
    gmail_pass = (os.environ.get("GMAIL_APP_PASSWORD") or "").strip()
    recipient = (os.environ.get("ALERT_EMAIL_TO") or gmail_user).strip()
    if not gmail_user or not gmail_pass:
        logger.warning("Chybí GMAIL_USER nebo GMAIL_APP_PASSWORD — e-mail nelze odeslat.")
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"GPU Watchdog <{gmail_user}>"
    msg["To"] = recipient
    msg.attach(MIMEText(plain_body, "plain", "utf-8"))
    if html_body:
        msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as smtp:
            smtp.login(gmail_user, gmail_pass)
            smtp.sendmail(gmail_user, [recipient], msg.as_string())
        logger.info("E-mail úspěšně odeslán na %s (%s).", recipient, subject)
        return True
    except Exception as exc:
        logger.error("Odeslání e-mailu přes Gmail SMTP selhalo: %s", exc)
        return False


def _send_ntfy(deals: list[EvaluatedDeal], server: str, topic: str) -> bool:
    resolved_topic = (os.environ.get("NTFY_TOPIC") or topic or "").strip()
    if not resolved_topic:
        return False
    base = (server or "https://ntfy.sh").rstrip("/")
    top = deals[0]
    title = f"GPU Watchdog: {top.offer.chip} za {_fmt_czk(top.offer.price_czk)} ({top.offer.provider})"
    if len(deals) > 1:
        title += f" (+{len(deals) - 1} další)"
    lines = [
        f"{d.offer.chip} [{CONDITION_LABELS_CZ.get(d.offer.condition, d.offer.condition)}] "
        f"{_fmt_czk(d.offer.price_czk)} ({d.offer.provider}): {d.offer.title}"
        for d in deals[:5]
    ]
    try:
        resp = requests.post(
            f"{base}/{resolved_topic}",
            data="\n".join(lines).encode("utf-8"),
            headers={
                "Title": title.encode("utf-8"),
                "Priority": "high",
                "Tags": "rotating_light,computer",
                "Click": top.offer.url,
            },
            timeout=12,
        )
        resp.raise_for_status()
        logger.info("Instantní push odeslán přes ntfy (%s).", resolved_topic)
        return True
    except Exception as exc:
        logger.warning("Odeslání přes ntfy selhalo: %s", exc)
        return False


def _send_telegram(deals: list[EvaluatedDeal]) -> bool:
    token = (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat_id:
        return False
    text = build_plain_text(deals)[:4000]
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "disable_web_page_preview": False},
            timeout=12,
        )
        resp.raise_for_status()
        logger.info("Instantní push odeslán přes Telegram.")
        return True
    except Exception as exc:
        logger.warning("Odeslání přes Telegram selhalo: %s", exc)
        return False


def notify_deals(deals: list[EvaluatedDeal], notif_cfg: dict[str, Any]) -> bool:
    """Dispatch alerts across all enabled notification channels."""
    if not deals:
        return False
    sent_any = False
    if notif_cfg.get("email_enabled", True):
        top = deals[0]
        cond_lbl = CONDITION_LABELS_CZ.get(top.offer.condition, top.offer.condition)
        subject = f"🔥 GPU Watchdog: {top.offer.chip} ({cond_lbl}) za {_fmt_czk(top.offer.price_czk)} — {top.offer.provider}"
        if len(deals) > 1:
            subject += f" (+{len(deals) - 1})"
        sent_any = _send_gmail(subject, build_plain_text(deals), build_html_email(deals)) or sent_any

    if notif_cfg.get("ntfy_enabled", False):
        sent_any = (
            _send_ntfy(
                deals,
                server=str(notif_cfg.get("ntfy_server") or "https://ntfy.sh"),
                topic=str(notif_cfg.get("ntfy_topic") or ""),
            )
            or sent_any
        )

    if notif_cfg.get("telegram_enabled", False):
        sent_any = _send_telegram(deals) or sent_any

    return sent_any


def send_test_email() -> bool:
    now_cz = datetime.now(PRAGUE_TZ).strftime("%d.%m.%Y %H:%M")
    return _send_gmail(
        subject=f"✅ GPU Watchdog — testovací e-mail ({now_cz})",
        plain_body=f"Testovací zpráva z GPU-watchdog ({now_cz}). E-mailové notifikace fungují správně.",
    )


def maybe_send_error_alert(
    errors: list[str],
    state: dict[str, Any],
    cooldown_hours: float = 6.0,
    now_utc: datetime | None = None,
) -> bool:
    """Send error alert at most once per `cooldown_hours` to avoid spam when running 4x/hour."""
    if not errors:
        return False
    now = now_utc or datetime.now(timezone.utc)
    last_raw = str(state.get("last_error_alert_at") or "")
    if last_raw:
        try:
            last_dt = datetime.fromisoformat(last_raw.replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            if (now - last_dt).total_seconds() < cooldown_hours * 3600.0:
                logger.info("Chybový e-mail přeskočen (běží %sh cooldown).", cooldown_hours)
                return False
        except ValueError:
            pass

    now_cz = now.astimezone(PRAGUE_TZ).strftime("%d.%m.%Y %H:%M")
    body = f"GPU-watchdog zaznamenal chyby při kontrole ({now_cz}):\n\n" + "\n".join(f"- {e}" for e in errors)
    sent = _send_gmail(f"⚠️ GPU Watchdog — chyba kontroly ({now_cz})", body)
    if sent:
        state["last_error_alert_at"] = now.isoformat()
    return sent
