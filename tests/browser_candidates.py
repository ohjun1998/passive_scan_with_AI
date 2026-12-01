import shutil
import unittest

from playwright.sync_api import sync_playwright

from feature_inventory import UI_WORDS, VISIBLE_CONTROLS


class CandidateBrowserTests(unittest.TestCase):
    def test_same_label_keeps_panel_context_while_private_labels_stay_local(self):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            page = browser.new_page()
            page.set_content("""
                <section aria-label="주문"><button>조회</button></section>
                <section aria-label="결제"><button>조회</button></section>
                <section aria-label="조회 영역"><button>조회</button></section>
                <section aria-label="조회 영역"><button>조회</button></section>
                <section aria-label="Secret Customer Reference">
                    <button>Refresh</button>
                    <input aria-label="검색" value="secret-field-value">
                </section>
                <fieldset><legend>Language</legend>
                    <label><input type="radio" name="language">English</label>
                    <label><input type="radio" name="language">한국어</label>
                </fieldset>
                <fieldset><legend>Receipt</legend>
                    <label><input type="radio" name="receipt">Email</label>
                </fieldset>
            """)
            public = page.evaluate(VISIBLE_CONTROLS, {"privateView": False, "approved": [], "words": []})
            contexts = [c.get("context") for c in public["items"] if c["name"] == "조회" and c["role"] == "button"]
            self.assertEqual(len(contexts), 4)
            self.assertTrue(all(contexts))
            self.assertEqual(len(set(contexts)), 4)
            options = {item["name"]: item.get("choice_group") for item in public["items"] if item["role"] == "radio"}
            self.assertTrue(options["English"])
            self.assertEqual(options["English"], options["한국어"])
            self.assertNotEqual(options["English"], options["Email"])
            self.assertNotIn("secret-field-value", str(public))

            private = page.evaluate(VISIBLE_CONTROLS, {"privateView": True, "approved": ["검색"], "words": UI_WORDS})
            names = {item["name"] for item in private["items"]}
            self.assertIn("Refresh", names)
            self.assertNotIn("Secret Customer Reference", str(private))
            self.assertNotIn("secret-field-value", str(private))
            browser.close()
