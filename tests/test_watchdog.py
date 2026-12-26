from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from classifier import build_model_key, detect_condition, detect_gpu_chip, detect_warranty_months
from engine import evaluate_offers
from notifier import build_html_email, build_plain_text, maybe_send_error_alert
from providers import GpuOffer, parse_price_czk
from providers.datart import parse_datart_html
from providers.mironet import parse_mironet_html
from providers.suntech import parse_suntech_html
from watchdog import load_config


class TestGpuWatchdog(unittest.TestCase):
    def test_config_yaml_valid_and_documented(self) -> None:
        cfg_path = Path(__file__).resolve().parent.parent / "config.yaml"
        cfg = load_config(cfg_path)
        for key in ("general", "conditions", "chips", "providers", "notifications"):
            self.assertIn(key, cfg)
        for chip in ("RTX 5070", "RTX 5070 Ti", "RX 9070 XT"):
            self.assertIn(chip, cfg["chips"])
        # Ensure Czech inline comments explain parameters
        raw_text = cfg_path.read_text(encoding="utf-8")
        self.assertGreaterEqual(raw_text.count("#"), 25)

    def test_chip_and_condition_classification(self) -> None:
        # Strict chip separation
        self.assertEqual(detect_gpu_chip("ASUS TUF GeForce RTX 5070 Ti 16G OC"), "RTX 5070 Ti")
        self.assertEqual(detect_gpu_chip("MSI GeForce RTX 5070 12G GAMING TRIO"), "RTX 5070")
        self.assertEqual(detect_gpu_chip("Sapphire NITRO+ Radeon RX 9070 XT 16GB"), "RX 9070 XT")
        # Non-target chips & accessories MUST return None
        self.assertIsNone(detect_gpu_chip("ASUS PRIME Radeon RX 9070 OC 16G"))
        self.assertIsNone(detect_gpu_chip("Gigabyte Radeon RX 9070 GRE 12GB"))
        self.assertIsNone(detect_gpu_chip("ASUS držák pro grafickou kartu RTX 5070 Ti"))
        self.assertIsNone(detect_gpu_chip("EKWB vodní blok pro RTX 5070 Ti"))
        self.assertIsNone(detect_gpu_chip("Herní PC s RTX 5070 Ti 32GB DDR5"))

        # Conditions & warranty extraction
        self.assertEqual(detect_condition("ASUS RTX 5070 Ti - rozbaleno - 24 měsíců záruka"), "rozbaleno")
        self.assertEqual(detect_condition("MSI RTX 5070", badges=["Zánovní"]), "zanovni")
        self.assertEqual(detect_condition("Sapphire RX 9070 XT", badges=["Použité"]), "pouzite")
        self.assertEqual(detect_condition("Sapphire RX 9070 XT GAMING OC"), "new")
        self.assertEqual(detect_warranty_months("RTX 5070 - rozbaleno - 24 měsíců záruka", "rozbaleno"), 24)
        self.assertEqual(detect_warranty_months("RTX 5070 zánovní", "zanovni"), 21)

        # Price parsing
        self.assertEqual(parse_price_czk("21\u00a0990\u00a0Kč"), 21990)
        self.assertEqual(parse_price_czk("30 844,72 Kč"), 30844)
        self.assertIsNone(parse_price_czk("Na dotaz"))

    def test_parsers_extract_new_and_rozbaleno(self) -> None:
        chips = {"RTX 5070", "RTX 5070 Ti", "RX 9070 XT"}

        datart_html = """
        <div class="product-box">
          <div class="product-box-top-side">
            <div class="item-title">
              <a href="/graficka-karta-asus-rtx-5070-ti/1.html"
                 data-lb-name="Grafická karta Asus PRIME GeForce RTX 5070 Ti OC 16G - rozbaleno - 24 měsíců záruka">X</a>
            </div>
            <div class="product-flags"><span class="flag">Rozbaleno</span></div>
          </div>
          <div class="product-box-part-offer">
            <div class="product-availability-eshop product-availability-eshop--inStock">
              <span data-qa="product-availability-state">Ihned k odeslání</span>
            </div>
            <div class="item-price" data-product-price="20490">
              <span class="cut-price">23 990 Kč</span>
              <div data-qa="actual-price">20 490 Kč</div>
            </div>
          </div>
        </div>
        """
        d_offers = parse_datart_html(datart_html, chips)
        self.assertEqual(len(d_offers), 1)
        self.assertEqual(d_offers[0].chip, "RTX 5070 Ti")
        self.assertEqual(d_offers[0].condition, "rozbaleno")
        self.assertEqual(d_offers[0].price_czk, 20490)
        self.assertEqual(d_offers[0].original_price_czk, 23990)
        self.assertTrue(d_offers[0].in_stock)

        mironet_html = """
        <div class="item_b" id="item_b_999111" data-code="12345">
          <a href="/vyprodej/?v=rozbaleno" class="iabStatus ikonyAkceBox" data-type="rozbaleno">Rozbaleno</a>
          <a href="/rozbaleno-sapphire-pulse-rx-9070-xt+dp999111/" class="item_b_name">
            <h2>Rozbaleno - Sapphire PULSE Radeon RX 9070 XT 16GB</h2>
          </a>
          <div class="item_s_cena">19 990 Kč</div>
          <div class="item_b_cena">17 290 Kč</div>
          <div class="plistBtnRow"><button><span data-buy-text="Do košíku">Do košíku</span></button></div>
        </div>
        """
        m_offers = parse_mironet_html(mironet_html, chips)
        self.assertEqual(len(m_offers), 1)
        self.assertEqual(m_offers[0].chip, "RX 9070 XT")
        self.assertEqual(m_offers[0].condition, "rozbaleno")
        self.assertEqual(m_offers[0].price_czk, 17290)
        self.assertTrue(m_offers[0].in_stock)

        suntech_html = """
        <div class="prodbox" data-stiid="777123">
          <h2><a class="stiplname" href="gigabyte-rtx-5070-gaming-oc_d777123.html">Gigabyte GeForce RTX 5070 GAMING OC 12G</a></h2>
          <div class="stock yes"><p>Skladem 3 ks</p></div>
          <div class="price"><div class="wvat"><span>14 290 Kč</span></div></div>
        </div>
        """
        s_offers = parse_suntech_html(suntech_html, chips)
        self.assertEqual(len(s_offers), 1)
        self.assertEqual(s_offers[0].chip, "RTX 5070")
        self.assertEqual(s_offers[0].condition, "new")
        self.assertEqual(s_offers[0].price_czk, 14290)
        self.assertTrue(s_offers[0].in_stock)

    def test_engine_anti_fake_discount_dedup_restock_and_drop(self) -> None:
        cfg = load_config()
        state: dict = {"seen": {}, "price_history": {}, "last_error_alert_at": None}
        t0 = datetime(2026, 12, 26, 12, 0, tzinfo=timezone.utc)

        mk_tuf = build_model_key("RTX 5070 Ti", "ASUS TUF RTX 5070 Ti 16G")
        mk_strix = build_model_key("RTX 5070 Ti", "ASUS ROG STRIX RTX 5070 Ti 16G")

        offers = [
            # Cheapest new 5070 Ti = 22 000 Kč
            GpuOffer(id="d:new1", provider="Datart", chip="RTX 5070 Ti", title="ASUS TUF RTX 5070 Ti 16G", url="https://datart.cz/1", price_czk=22000, condition="new", in_stock=True, model_key=mk_tuf),
            # FAKE DISCOUNT: ROG Strix rozbaleno -11% from 27k -> 24 000 Kč, STILL > cheapest new 22 000 Kč & > max_price 23 500 -> REJECTED!
            GpuOffer(id="d:fake", provider="Datart", chip="RTX 5070 Ti", title="ASUS ROG STRIX RTX 5070 Ti 16G - rozbaleno", url="https://datart.cz/2", price_czk=24000, original_price_czk=27000, condition="rozbaleno", in_stock=True, model_key=mk_strix),
            # REAL DEAL: TUF rozbaleno -12% from 22 000 -> 19 360 Kč -> ALERT!
            GpuOffer(id="d:real", provider="Datart", chip="RTX 5070 Ti", title="ASUS TUF RTX 5070 Ti 16G - rozbaleno", url="https://datart.cz/3", price_czk=19360, condition="rozbaleno", in_stock=True, warranty_months=24, model_key=mk_tuf),
            # NEW card below watch_new_below_czk (14 500 Kč for RTX 5070) -> ALERT!
            GpuOffer(id="s:new5070", provider="Suntech", chip="RTX 5070", title="Gigabyte RTX 5070 GAMING OC 12G", url="https://suntech.cz/4", price_czk=14200, condition="new", in_stock=True),
        ]

        rep1 = evaluate_offers(offers, cfg, state, now_utc=t0)
        self.assertEqual([d.offer.id for d in rep1.alerts_to_send], ["d:real", "s:new5070"])
        self.assertTrue(rep1.alerts_to_send[0].offer.is_preferred)
        self.assertGreaterEqual(rep1.alerts_to_send[0].effective_discount_pct or 0, 11.9)

        # Render HTML & plain text notifications cleanly
        html_mail = build_html_email(rep1.alerts_to_send)
        txt_mail = build_plain_text(rep1.alerts_to_send)
        self.assertIn("RTX 5070 Ti", html_mail)
        self.assertIn("19 360 Kč", txt_mail)

        # Second identical run 15 min later -> 0 alerts, state_changed=False (0 empty commits!)
        rep2 = evaluate_offers(offers, cfg, state, now_utc=t0 + timedelta(minutes=15))
        self.assertEqual(rep2.alerts_to_send, [])
        self.assertFalse(rep2.state_changed)

        # Price drops by 500 Kč on d:real -> triggers price_drop alert!
        offers_drop = [
            o if o.id != "d:real" else GpuOffer(**{**o.__dict__, "price_czk": 18860})
            for o in offers
        ]
        rep3 = evaluate_offers(offers_drop, cfg, state, now_utc=t0 + timedelta(minutes=30))
        self.assertEqual(len(rep3.alerts_to_send), 1)
        self.assertEqual(rep3.alerts_to_send[0].reason, "price_drop")
        self.assertEqual(rep3.alerts_to_send[0].previous_price_czk, 19360)

        # Card sells out -> disappears, then comes back in stock -> triggers restock alert!
        evaluate_offers([o for o in offers_drop if o.id != "d:real"], cfg, state, now_utc=t0 + timedelta(minutes=45))
        self.assertFalse(state["seen"]["d:real"]["in_stock"])
        rep4 = evaluate_offers(offers_drop, cfg, state, now_utc=t0 + timedelta(minutes=60))
        self.assertEqual(len(rep4.alerts_to_send), 1)
        self.assertEqual(rep4.alerts_to_send[0].reason, "restock")

        # Error alert cooldown respects 6h window
        with patch("notifier._send_gmail", return_value=True) as mock_mail:
            self.assertTrue(maybe_send_error_alert(["Test err"], state, cooldown_hours=6.0, now_utc=t0))
            self.assertFalse(maybe_send_error_alert(["Test err"], state, cooldown_hours=6.0, now_utc=t0 + timedelta(hours=2)))
            self.assertTrue(maybe_send_error_alert(["Test err"], state, cooldown_hours=6.0, now_utc=t0 + timedelta(hours=7)))
            self.assertEqual(mock_mail.call_count, 2)

        # Mironet fail-fast stops immediately when presented with a robot check page
        from providers.mironet import fetch_mironet_offers

        call_count = {"n": 0}

        class _FakeRobotSess:
            headers: dict = {}

            def get(self, *args, **kwargs):
                call_count["n"] += 1
                return type(
                    "_R",
                    (),
                    {
                        "status_code": 200,
                        "encoding": "utf-8",
                        "text": "<html><head><title>Ověřte, že nejste robot</title></head></html>",
                        "raise_for_status": lambda self: None,
                    },
                )()

            def close(self):
                pass

        errs: list[str] = []
        with patch("providers.mironet.requests.Session", return_value=_FakeRobotSess()):
            m_res = fetch_mironet_offers({"RTX 5070", "RTX 5070 Ti"}, delay_seconds=0.0, errors_out=errs)
        self.assertEqual(m_res, [])
        self.assertEqual(call_count["n"], 1)  # Stopped after 1st query instead of hammering 8 times!
        self.assertEqual(len(errs), 1)


if __name__ == "__main__":
    unittest.main()
