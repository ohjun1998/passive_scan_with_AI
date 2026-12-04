"""Open self-contained reports offline and track when their URL tables are materialized."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from browser_report_navigation import choose_report_page
from report_codec import DATA_TAG, script_data
from report_dashboard import TEMPLATE, write_dashboard
from test_report_codec import example_run


class ReportCodecViewerTests(unittest.TestCase):
    def test_url_sections_load_once_and_only_for_the_open_run(self):
        current, previous = example_run(), example_run()
        previous["urls"] = previous["urls"][:1]
        current["urls"][0][3] = "@0"
        literal_html = '</script><b id="codec-fixture-tag">source</b>'
        current["urls"][1][3] = literal_html
        with TemporaryDirectory() as tmp, sync_playwright() as playwright:
            output = Path(tmp) / "compact.html"
            write_dashboard(output, [current, previous])
            legacy = Path(tmp) / "legacy.html"
            inline = DATA_TAG + script_data({"schema": 1, "runs": [current]}) + "</script>"
            legacy.write_text(TEMPLATE.read_text(encoding="utf-8").replace("<!--REPORT_DATA-->", inline),
                              encoding="utf-8")
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(offline=True)
                page.add_init_script(r"""{
                    window.urlSectionReads = [];
                    const original = document.getElementById.bind(document);
                    document.getElementById = id => {
                        if (/^report-part-\d+-urls$/.test(id)) window.urlSectionReads.push(id);
                        return original(id);
                    };
                }""")
                page.goto(output.as_uri())
                overview = page.locator("html[data-screen=dashboard] #runSelect")
                expect(overview).to_be_visible()
                self.assertEqual(page.evaluate("window.urlSectionReads"), [])
                choose_report_page(page, "URL 목록")
                rows = page.locator("#rows tbody tr")
                expect(rows).to_have_count(2)
                expect(page.get_by_role("cell", name="@0", exact=True)).to_be_visible()
                expect(page.get_by_role("cell", name=literal_html, exact=True)).to_be_visible()
                self.assertEqual(page.locator("#codec-fixture-tag").count(), 0)
                self.assertEqual(page.evaluate("window.urlSectionReads"), ["report-part-0-urls"])
                page.locator("#quickNavigation").get_by_role("button", name="대시보드", exact=True).click()
                choose_report_page(page, "URL 목록")
                expect(rows).to_have_count(2)
                self.assertEqual(page.evaluate("window.urlSectionReads"), ["report-part-0-urls"])
                page.locator("#quickNavigation").get_by_role("button", name="대시보드", exact=True).click()
                page.locator("#runSelect").select_option("1")
                expect(overview).to_be_visible()
                self.assertEqual(page.evaluate("window.urlSectionReads"), ["report-part-0-urls"])
                choose_report_page(page, "URL 목록")
                expect(rows).to_have_count(1)
                self.assertEqual(page.evaluate("window.urlSectionReads"), ["report-part-0-urls", "report-part-1-urls"])

                page.goto(legacy.as_uri())
                expect(overview).to_be_visible()
                choose_report_page(page, "URL 목록")
                expect(rows).to_have_count(2)
                expect(page.get_by_role("cell", name=literal_html, exact=True)).to_be_visible()
            finally:
                browser.close()
