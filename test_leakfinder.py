import unittest
from unittest.mock import patch

import leakfinder
from page_fetcher import extract_url

WEAK = {"url": "https://acme.example", "title": "Acme", "h1": "Welcome to Acme", "meta_description": "",
        "above_fold_text": "We are a family business.", "ctas_above_fold": [], "ctas_total": ["Contact us"],
        "has_form": True, "form_fields": 9, "social_proof": False, "has_price": False, "has_phone": False,
        "mobile_viewport": True, "server_ms": 2400, "page_kb": 80}


class LeakFinderTests(unittest.TestCase):
    def setUp(self):
        import guard
        guard._CACHE.clear()

    def test_extract_url(self):
        self.assertEqual(extract_url("Audit https://a.com/x, please"), "https://a.com/x")
        self.assertEqual(extract_url("check example.com"), "https://example.com")
        self.assertIsNone(extract_url("hi there"))

    def test_rules_rank_costliest_first(self):
        r = leakfinder.rule_checks(WEAK)
        self.assertEqual(r["leaks"][0]["problem"], "No clear call-to-action on the first screen")
        self.assertLess(r["score"], 50)

    def test_need_url(self):
        self.assertEqual(leakfinder.run_audit("hello")["status"], "need_url")

    def test_rules_fallback_without_key(self):
        with patch.object(leakfinder, "fetch_snapshot", return_value=WEAK), \
             patch.object(leakfinder, "resolve_llm_config", return_value={"api_key": "", "model_id": ""}):
            out = leakfinder.run_audit("Audit https://acme.example")
        self.assertEqual(out["model"], "rules-only")
        self.assertIn("Score:", out["summary"])

    def test_llm_json_used(self):
        fake = {"text": '{"score": 22, "verdict": "Ads land on a page with no next step.", "leaks": ['
                        '{"problem": "No CTA", "fix": "Add Get a quote"}, {"problem": "B", "fix": "b"}, '
                        '{"problem": "C", "fix": "c"}]}', "model": "test-model", "latency_ms": 900}
        with patch.object(leakfinder, "fetch_snapshot", return_value=WEAK), \
             patch.object(leakfinder, "resolve_llm_config", return_value={"api_key": "k", "model_id": "m"}), \
             patch.object(leakfinder, "complete_sync", return_value=fake):
            out = leakfinder.run_audit("Audit https://acme.example")
        self.assertEqual(out["model"], "test-model")
        self.assertIn("22/100", out["summary"])

    def test_always_three_findings(self):
        good = dict(WEAK, h1="Close deals 2x faster", ctas_above_fold=["Start free trial"], social_proof=True,
                    form_fields=2, server_ms=300, meta_description="x", has_price=True, page_type="saas", has_video=True)
        self.assertEqual(len(leakfinder.rule_checks(good)["leaks"]), 3)

    def test_free_tool_gets_no_price_tip(self):
        page = dict(WEAK, page_type="free_tool")
        problems = [l["problem"] for l in leakfinder.rule_checks(page)["leaks"]]
        self.assertNotIn("No price or starting price", problems)

    def test_type_override_from_text(self):
        self.assertEqual(leakfinder._type_override("audit this, it's a free tool"), "free_tool")

    def test_compare_two_urls(self):
        strong = dict(WEAK, url="https://b.example", h1="Close deals 2x faster", ctas_above_fold=["Start free trial"],
                      social_proof=True, form_fields=2, server_ms=300, meta_description="x", has_price=True)
        pages = {"https://acme.example": dict(WEAK), "https://b.example": strong}
        with patch.object(leakfinder, "fetch_snapshot", side_effect=lambda u, t=6.0: dict(pages[u])), \
             patch.object(leakfinder, "resolve_llm_config", return_value={"api_key": "", "model_id": ""}):
            out = leakfinder.run_audit("Compare https://acme.example vs https://b.example")
        self.assertIn("Winner: Page B", out["summary"])
        self.assertEqual(len(out["audits"]), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class GuardTests(unittest.TestCase):
    def test_blocks_private_addresses(self):
        from guard import is_public_url
        for u in ["http://localhost", "http://127.0.0.1", "http://169.254.169.254/", "http://10.1.2.3", "ftp://a.com"]:
            self.assertFalse(is_public_url(u), u)

    def test_blocked_url_reply(self):
        self.assertEqual(leakfinder.run_audit("audit http://127.0.0.1/")["status"], "blocked")


class V5Tests(unittest.TestCase):
    def _page(self, **kw):
        p = {"ctas_above_fold": ["Get a quote"], "h1": "Same-day plumber in Austin", "title": "Plumber Austin",
             "above_fold_text": "Same-day plumber in Austin. Get a quote.", "social_proof": True, "form_fields": 0,
             "server_ms": 300, "mobile_viewport": True, "has_price": True, "meta_description": "x" * 100,
             "page_type": "general", "tracking": {"tools": {"ga4": {"label": "Google Analytics 4", "ids": []}},
             "conversions": [], "has_analytics": True, "has_ad_tag": False, "gtm": False, "uncertain": False}}
        p.update(kw)
        return p

    def test_ad_mismatch_flagged(self):
        out = leakfinder.rule_checks(self._page(ad="Emergency electrician Dallas"))
        self.assertIn("Headline doesn't match your ad", [l["problem"] for l in out["leaks"]])

    def test_ad_match_ok(self):
        out = leakfinder.rule_checks(self._page(ad="plumber Austin same-day"))
        self.assertNotIn("Headline doesn't match your ad", [l["problem"] for l in out["leaks"]])

    def test_redirect_dropping_gclid(self):
        out = leakfinder.rule_checks(self._page(redirected_to="https://site.com/home", click_ids_kept=False))
        self.assertEqual(out["leaks"][0]["problem"], "Redirect drops the gclid and UTM tags")

    def test_contact_clicks_untracked(self):
        out = leakfinder.rule_checks(self._page(contact_links={"phone": 1, "whatsapp": 2}))
        self.assertIn("Calls and messenger clicks aren't counted", [l["problem"] for l in out["leaks"]])

    def test_crm_and_pixels_detected(self):
        from tracking import detect
        t = detect('<script src="//js.hs-scripts.com/1.js"></script><script src="https://bat.bing.com/bat.js"></script>'
                   '<script>gtag("consent","default",{ad_user_data:"denied"})</script><div class="b24-form"></div>')
        self.assertIn("HubSpot", t["crm"])
        self.assertIn("Bitrix24", t["crm"])
        self.assertIn("microsoft_ads", t["tools"])
        self.assertEqual(t["consent_mode"], "v2")

    def test_ad_parsed_from_text(self):
        with patch.object(leakfinder, "_run_uncached", return_value={"status": "x"}) as run:
            leakfinder.run_audit('Audit https://a.com ad: "Cheap plumber Austin"')
            self.assertEqual(run.call_args[0][3], "Cheap plumber Austin")
