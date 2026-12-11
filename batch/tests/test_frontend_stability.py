import os
from pathlib import Path
import unittest

from playwright.sync_api import sync_playwright


PAGE_PATH = Path(os.environ.get("UI_STABILITY_PAGE", Path(__file__).resolve().parents[1] / "templates/index.html"))


class SubscriptionChecklistTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(channel="chrome", headless=True)
        cls.html = PAGE_PATH.read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 1280, "height": 900})
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.page.set_default_timeout(5000)
        self.page_errors = []
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.page.route("http://console.test/**", lambda route: route.fulfill(
            content_type="text/html; charset=utf-8", body=self.html
        ))
        self.page.goto("http://console.test/")

    def test_checklist_tracks_progress_and_reset(self):
        self.assertEqual(self.page.locator("#checklist input[type=checkbox]").count(), 5)
        self.assertEqual(self.page.locator("#progress-count").inner_text(), "0 / 5 已完成")
        self.assertEqual(self.page.locator("#progress-track").get_attribute("aria-valuenow"), "0")
        self.assertTrue(self.page.get_by_role("button", name="重置进度").is_disabled())

        self.page.locator("#step-1").check()
        self.page.locator("#step-3").check()
        self.assertEqual(self.page.locator("#progress-count").inner_text(), "2 / 5 已完成")
        self.assertEqual(self.page.locator("#progress-track").get_attribute("aria-valuenow"), "2")
        self.assertEqual(self.page.locator(".progress-value").evaluate("el => el.style.width"), "40%")
        self.assertEqual(self.page.locator(".check-item.is-complete").count(), 2)

        self.page.get_by_role("button", name="重置进度").click()
        self.assertEqual(self.page.locator("#progress-count").inner_text(), "0 / 5 已完成")
        self.assertEqual(self.page.locator(".check-item.is-complete").count(), 0)
        self.assertTrue(self.page.get_by_role("button", name="重置进度").is_disabled())
        self.assertEqual(self.page_errors, [])

    def test_progress_is_cleared_when_page_is_reloaded(self):
        self.page.locator("#step-2").check()
        self.assertEqual(self.page.locator("#progress-count").inner_text(), "1 / 5 已完成")
        self.page.reload()
        self.assertEqual(self.page.locator("#progress-count").inner_text(), "0 / 5 已完成")
        self.assertEqual(self.page.locator("#checklist input:checked").count(), 0)

    def test_page_links_to_google_play_and_has_no_legacy_controls(self):
        link = self.page.get_by_role("link", name="打开 Google Play 订阅管理")
        self.assertEqual(link.get_attribute("href"), "https://play.google.com/store/account/subscriptions")
        self.assertEqual(link.get_attribute("target"), "_blank")
        self.assertEqual(self.page.locator("input:not([type=checkbox]), textarea, select, form").count(), 0)
        self.assertNotIn("/api/", self.html)

    def test_mobile_layout_has_no_horizontal_overflow(self):
        self.page.set_viewport_size({"width": 375, "height": 812})
        self.assertLessEqual(
            self.page.locator("body").evaluate("el => el.scrollWidth"),
            self.page.locator("body").evaluate("el => el.clientWidth"),
        )


if __name__ == "__main__":
    unittest.main()
