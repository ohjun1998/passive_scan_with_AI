"""Read the Actions report quality result with networking disabled."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from report_dashboard import write_dashboard
from test_report_codec import example_run


class ReportQualityViewerTests(unittest.TestCase):
    def test_saved_quality_review_is_available_offline(self):
        metrics = {"totalUrls": 8, "observedUrls": 6, "missingStatus": 2,
                   "duplicateUrls": 1, "clientErrors": 2, "serverErrors": 1}
        with TemporaryDirectory() as tmp, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, offline=True)
                for state in ("completed", "unavailable", None):
                    with self.subTest(state=state):
                        run = example_run()
                        if state:
                            run["reportQualityReview"] = {
                                "state": state,
                                "metrics": metrics,
                                "checks": ["http_errors", "missing_status"] if state == "completed" else [],
                            }
                        report = Path(tmp) / f"{state}.html"
                        write_dashboard(report, [run])
                        page.goto(report.as_uri())
                        page.locator("#openMenu").click()
                        page.locator("#navigation").get_by_role("button", name="검토함", exact=True).click()
                        page.locator('#sectionNavigation [data-view="aiReview"]').click()
                        panel = page.get_by_role("region", name="Actions 자동 검토 결과")
                        if not state:
                            expect(panel).to_have_count(0)
                            continue
                        expect(panel.get_by_text("상태 미기록", exact=True)).to_be_visible()
                        expect(panel.locator("dd").first).to_have_text("8")
                        result = ("HTTP 오류 응답 분포" if state == "completed" else
                                  "자동 검토 결과를 가져오지 못했습니다.")
                        expect(panel.get_by_text(result)).to_be_visible()
                        expect(page.locator("#inlineAiV3Service")).to_be_visible()
            finally:
                browser.close()
