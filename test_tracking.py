import unittest
from tracking import detect, summary_line


class TrackingTests(unittest.TestCase):
    def test_ga4_and_meta_lead(self):
        t = detect("<script src='https://www.googletagmanager.com/gtag/js?id=G-AB12CD34EF'></script>"
                   "<script>fbq('init','123456789012');fbq('track','Lead')</script>")
        self.assertIn("ga4", t["tools"]); self.assertIn("meta_pixel", t["tools"])
        self.assertEqual(t["conversions"], ["Meta event"])

    def test_yandex_goal(self):
        t = detect("<script src='https://mc.yandex.ru/metrika/tag.js'></script><script>ym(1234567,'init',{});ym(1234567,'reachGoal','lead')</script>")
        self.assertIn("yandex", t["tools"]); self.assertIn("Yandex goal", t["conversions"])

    def test_bundled_app_is_uncertain_not_missing(self):
        t = detect("<script src='/_next/static/chunks/main.js'></script>")
        self.assertTrue(t["uncertain"])
        self.assertIn("may load", summary_line(t))

    def test_plain_page_without_tags(self):
        t = detect("<html><body><h1>Hi</h1></body></html>")
        self.assertFalse(t["uncertain"]); self.assertFalse(t["has_analytics"])


if __name__ == "__main__":
    unittest.main(verbosity=1)
