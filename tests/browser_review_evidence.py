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
            exclusion = "https://docs.example/not-checked"
            run["extra"][0]["rows"].append(["39", "[Warning]", "Skipped(위험)", exclusion, "docs.example",
                                           "-", "-", "-", "-", "GAU", "-"])
            write_dashboard(output, [run])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 850}, offline=True)
                page.goto(output.as_uri())
                choose_report_page(page, "규칙 일치")
                risk_rows = page.locator('#rows tr[data-row]')
                expect(risk_rows).to_have_count(3)
                risk_rows.filter(has_text="admin.example.test").click()
                dialog = page.get_by_role("dialog")
                expect(dialog).to_contain_text("호스트명 키워드")
                expect(dialog.locator("#groupMembers")).to_contain_text("https://admin.example.test/entry/00")
                dialog.locator("[data-url-detail]").first.click()
                expect(dialog).to_contain_text("규칙 근거")
                expect(dialog).to_contain_text("메모")
                expect(dialog.locator("#closeDetail")).to_be_focused()
                dialog.locator("#detailBack").click()
                expect(dialog.locator("#groupMembers")).to_contain_text("https://admin.example.test/entry/00")
                dialog.get_by_role("button", name="다음 원본 기록").click()
                expect(dialog.locator("#groupMembers")).to_contain_text("https://admin.example.test/absent")
                page.keyboard.press("Escape")
                expect(page.locator("#rows")).not_to_contain_text("검사 제외 규칙 일치")

                choose_report_page(page, "검사 제외")
                expect(risk_rows).to_have_count(1)
                expect(risk_rows).to_contain_text(exclusion)
                with page.expect_download() as export:
                    page.locator("#downloadCandidates").click()
                downloaded = export.value.path().read_text(encoding="utf-8-sig")
                self.assertIn(exclusion, downloaded)
                self.assertIn("규칙 일치 근거", downloaded)
                self.assertNotIn("https://admin.example.test/entry/00", downloaded)

                choose_report_page(page, "담당자 검토")
                page.locator("#reviewScope").select_option("all")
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
