"""Exercise scrolling and focus in an offline report's record detail window."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from browser_report_navigation import choose_report_page
from report_dashboard import write_dashboard
from test_report_codec import example_run


class RecordDetailWindowTests(unittest.TestCase):
    def test_scroll_long_record_and_return_to_list(self):
        run = example_run()
        template = run["urls"][0]
        run["urls"] = [[f"https://docs.example/page/{i:02d}", *template[1:]] for i in range(30)]
        run["urls"][12][7] = "기록된 기술 정보 " * 300
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            output = Path(directory) / "report.html"
            write_dashboard(output, [run])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                for width, height in ((360, 700), (1280, 800)):
                    with self.subTest(width=width):
                        page = browser.new_page(viewport={"width": width, "height": height}, offline=True)
                        page.goto(output.as_uri())
                        if width > 1000:
                            page.locator("#themeToggle").click()
                        choose_report_page(page, "URL 목록")
                        records = page.locator("#rows tr[data-row]")
                        record = records.filter(has_text="docs.example/page/12")
                        record.evaluate("row => row.scrollIntoView({block: 'center'})")
                        original_y = page.evaluate("scrollY")
                        self.assertGreater(original_y, 0)
                        record.press("Enter")

                        dialog = page.get_by_role("dialog")
                        expect(dialog).to_be_visible()
                        bounds = dialog.bounding_box()
                        self.assertGreater(bounds["x"], 0)
                        self.assertGreater(bounds["y"], 0)
                        self.assertLess(bounds["x"] + bounds["width"], width)
                        self.assertLess(bounds["y"] + bounds["height"], height)
                        body = dialog.locator("#detailBody")
                        close = dialog.locator("#closeDetail")
                        header_y = close.bounding_box()["y"]
                        body.hover()
                        page.mouse.wheel(0, 500)
                        expect(body).not_to_have_js_property("scrollTop", 0)
                        self.assertAlmostEqual(close.bounding_box()["y"], header_y, delta=1)
                        # Wheel at the edge of the window must not move the underlying list.
                        background_y = page.evaluate("scrollY")
                        page.mouse.move(1, 1)
                        page.evaluate("""() => document.addEventListener('wheel', () => {
                          requestAnimationFrame(() => requestAnimationFrame(() => { document.documentElement.dataset.wheelSettled = 'true'; }));
                        }, {once:true, capture:true})""")
                        page.mouse.wheel(0, 350)
                        expect(page.locator("html")).to_have_attribute("data-wheel-settled", "true")
                        self.assertEqual(page.evaluate("scrollY"), background_y)
                        page.keyboard.press("Escape")
                        expect(dialog).to_be_hidden()
                        expect(record).to_be_focused()
                        self.assertEqual(page.evaluate("scrollY"), original_y)

                        next_record = records.filter(has_text="docs.example/page/13")
                        next_record.locator("td").nth(2).click()
                        expect(dialog).to_contain_text("docs.example/page/13")
                        self.assertEqual(body.evaluate("node => node.scrollTop"), 0)
                        close.click()
                        expect(next_record).to_be_focused()
                        page.close()
            finally:
                browser.close()
