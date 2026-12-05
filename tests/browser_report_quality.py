"""Read Actions and legacy saved review results with networking disabled."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from browser_report_navigation import choose_report_page
from report_dashboard import write_dashboard
from test_report_codec import example_run
from test_review_evidence import historical_run


def open_quality_review(page):
    page.locator("#openMenu").click()
    page.locator("#navigation").get_by_role("button", name="검토함", exact=True).click()
    page.locator('#sectionNavigation [data-view="aiReview"]').click()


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
                        open_quality_review(page)
                        panel = page.get_by_role("region", name="Actions 자동 검토 결과")
                        expect(page.get_by_role("button", name="AI 검토 실행")).to_have_count(0)
                        expect(page.get_by_role("textbox", name="서비스 주소")).to_have_count(0)
                        if not state:
                            expect(panel).to_have_count(0)
                            expect(page.get_by_text("저장된 자동 검토 결과가 없습니다.", exact=False)).to_be_visible()
                            continue
                        expect(panel.get_by_text("상태 미기록", exact=True)).to_be_visible()
                        expect(panel.locator("dd").first).to_have_text("8")
                        result = ("HTTP 오류 응답 분포" if state == "completed" else
                                  "자동 검토 결과를 가져오지 못했습니다.")
                        expect(panel.get_by_text(result)).to_be_visible()
            finally:
                browser.close()

    def test_scope_and_partial_batch_results_are_readable_offline(self):
        run = example_run()
        metrics = {"totalUrls": 1861, "observedUrls": 1860, "missingStatus": 1,
                   "duplicateUrls": 0, "clientErrors": 31, "serverErrors": 0}
        batch_metrics = {"totalUrls": 60, "observedUrls": 60, "missingStatus": 0,
                         "duplicateUrls": 0, "clientErrors": 1, "serverErrors": 0}
        run["reportQualityReview"] = {
            "state": "partial", "metrics": metrics, "checks": [],
            "scope": {"mode": "keyword", "totalUrls": 1900, "excludedUrls": 1, "selectedUrls": 1861,
                      "batchCount": 32, "completedBatches": 31, "completedUrls": 1860},
            "batches": [{"number": i, "metrics": batch_metrics, "checks": ["http_errors"]}
                        for i in range(1, 32)],
        }
        empty = example_run()
        empty["reportQualityReview"] = {
            "state": "empty", "metrics": {}, "checks": [], "batches": [],
            "scope": {"mode": "all", "totalUrls": 2, "excludedUrls": 2, "selectedUrls": 0,
                      "batchCount": 0, "completedBatches": 0, "completedUrls": 0},
        }
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [run, empty])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, offline=True)
                remote_requests = []
                page.on("request", lambda request: remote_requests.append(request.url)
                        if request.url.startswith(("http://", "https://")) else None)
                page.goto(report.as_uri())
                open_quality_review(page)
                panel = page.get_by_role("region", name="Actions 자동 검토 결과")
                expect(panel).to_contain_text("일부 배치의 검토를 완료했습니다.")
                expect(panel).to_contain_text("주요 키워드와 일치한 기록")
                expect(panel.locator("dt", has_text="계획 배치").locator("+ dd")).to_have_text("32")
                expect(panel.locator("dt", has_text="완료 배치").locator("+ dd")).to_have_text("31")
                expect(panel.locator(".report-quality-batch")).to_have_count(30)
                panel.get_by_role("button", name="다음", exact=True).click()
                expect(panel.locator(".report-quality-batch")).to_have_count(1)
                panel.get_by_text("배치 31 · URL 60건").click()
                expect(panel.get_by_text("HTTP 오류 응답 분포", exact=True)).to_be_visible()
                self.assertEqual(remote_requests, [])

                choose_report_page(page, "실행 정보")
                page.locator("#runSelect").select_option("1")
                open_quality_review(page)
                expect(panel).to_contain_text("검토 대상 URL이 없습니다.")
                expect(panel).to_contain_text("1,000개 미만")
                expect(panel.locator(".report-quality-batch")).to_have_count(0)
            finally:
                browser.close()

    def test_saved_candidate_notes_still_appear_with_rule_evidence(self):
        run = historical_run()
        run["candidateAiReview"] = {"model": "gpt-6.2-sol", "effort": "high", "notes": {"0": ["compare_responses"]}}
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [run])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(offline=True)
                page.goto(report.as_uri())
                choose_report_page(page, "규칙 일치")
                expect(page.locator(".candidate-ai-panel")).to_be_visible()
                page.locator("#rows tr[data-row]").filter(has_text="admin.example.test").click()
                expect(page.get_by_role("dialog")).to_contain_text("비교할 수 있는 기존 응답이 있다면")
            finally:
                browser.close()
