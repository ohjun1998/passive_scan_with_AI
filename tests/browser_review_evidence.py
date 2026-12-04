"""Open an upgraded historical report and review its retained evidence offline."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from browser_report_navigation import choose_report_page
from report_dashboard import write_dashboard
from test_review_evidence import historical_run


class GroupedReviewViewerTests(unittest.TestCase):
    def test_open_paged_evidence_and_handoff_complete_selected_review_group(self):
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            output = Path(directory) / "report.html"
            run = historical_run()
            write_dashboard(output, [run])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 850}, offline=True)
                page.goto(output.as_uri())
                choose_report_page(page, "검토 후보")
                risk_rows = page.locator('#rows tr[data-row]')
                expect(risk_rows).to_have_count(3)
                risk_rows.filter(has_text="admin.example.test").click()
                dialog = page.get_by_role("dialog")
                expect(dialog).to_contain_text("호스트명 키워드")
                expect(dialog.locator("#groupMembers")).to_contain_text("https://admin.example.test/entry/00")
                dialog.get_by_role("button", name="다음 원본 기록").click()
                expect(dialog.locator("#groupMembers")).to_contain_text("https://admin.example.test/absent")
                page.keyboard.press("Escape")

                choose_report_page(page, "검토 목록")
                expect(page.locator("#content")).to_contain_text("미검토")
                selected = page.locator('#rows tr[data-row]').filter(has_text="admin.example.test").filter(has_text="200")
                expect(selected).to_have_count(1)
                selected.locator("[data-select]").check()
                draft = page.locator("#draft").input_value()
                for item in run["items"][:35]:
                    self.assertIn(item["url"], draft)
                self.assertIn(run["items"][0]["note"], draft)
                self.assertNotIn(run["items"][35]["url"], draft)
            finally:
                browser.close()
