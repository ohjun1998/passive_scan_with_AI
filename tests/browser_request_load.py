"""Check request load, KST buckets, measurement gaps and historical runs in an offline browser."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from report_dashboard import generate_dashboard
from test_dashboard import sample_workbook


class RequestLoadViewerTests(unittest.TestCase):
    def test_hourly_peak_statuses_and_historical_unknown_on_mobile_and_desktop(self):
        start = 1_704_067_200_000  # 2024-01-01 09:00:00 KST
        stages = [{"tool": "httpx", "count": 2}, {"tool": "js-download", "count": 1}]
        load = {
            "mode": "full", "state": "measured", "bucketSeconds": 1, "peak": 3, "peakAtMs": start,
            "atPeak": stages, "requests": 5, "http429": 1, "http5xx": 1, "errors": 2, "timeouts": 1,
            "partial": True, "measuredTools": ["httpx", "js-download"], "unmeasuredTools": ["gowitness"],
            "missingShards": 2,
            "hosts": [{"host": "app.example", "requests": 5, "peak": 3, "peakAtMs": start, "http429": 1,
                       "http5xx": 1, "errors": 1}],
            "bins": [
                {"startMs": start, "peak": 3, "atPeak": stages, "starts": 3, "http429": 1, "http5xx": 0, "errors": 1},
                {"startMs": start+1000, "peak": 2, "atPeak": [{"tool": "httpx", "count": 2}], "starts": 2,
                 "http429": 0, "http5xx": 1, "errors": 0},
            ],
        }
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            root = Path(directory)
            prior = root / "previous"
            prior.mkdir()
            workbook = sample_workbook()
            self.addCleanup(workbook.close)
            generate_dashboard(workbook, prior / "passive_recon_report_old.html", ["app.example"], [], root/"none")
            output = root / "report.html"
            options = {"mode": "full", "screenshots": True,
                       "featurePacketClassification": False, "externalVerification": False}
            generate_dashboard(workbook, output, ["app.example"], [], prior, request_load=load,
                               execution_options=options)
            archive = root / "archive.html"
            generate_dashboard(workbook, archive, ["app.example"], [], root/"none",
                               request_load={"state": "archive-only", "mode": "collect", "requests": 0})
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                for width in (390, 1280):
                    with self.subTest(width=width):
                        page = browser.new_page(viewport={"width": width, "height": 850}, offline=True)
                        page.goto(output.as_uri())
                        summary = page.locator("#execution-viz")
                        for label, value in [("스크린샷", "선택"), ("기능별 패킷 분류", "미선택"),
                                             ("외부 검증", "미선택"), ("계측 요청", "5건"),
                                             ("전송·수신 오류", "2건"), ("오류 중 시간 초과", "1건")]:
                            term = summary.get_by_text(label, exact=True)
                            if term.evaluate("node => node.tagName === 'TH'"):
                                cell = term.locator("..").get_by_role("cell")
                                expect(cell).to_contain_text(value)
                            else:
                                expect(term.locator("xpath=following-sibling::b")).to_have_text(value)
                        panel = page.locator(".request-load")
                        expect(panel.get_by_role("heading", name="시간대별 동시 요청")).to_be_visible()
                        expect(panel).to_contain_text("2024-01-01 09:00:00 KST")
                        expect(panel).to_contain_text("스크린샷")
                        expect(panel).to_contain_text("누락된 작업 2개")
                        panel.get_by_label("집계 간격").select_option("3600")
                        panel.locator("[data-load-timeline] summary").click()
                        row = panel.locator("[data-load-timeline] tbody tr")
                        expect(row).to_have_count(1)
                        self.assertEqual(row.locator("td").all_text_contents()[:6],
                                         ["2024-01-01 09:00:00", "3", "5", "1", "1", "1"])
                        expect(row).to_contain_text("JavaScript 다운로드 1건")
                        panel.get_by_text("호스트별 요청 집중도", exact=True).click()
                        expect(panel.get_by_text("app.example", exact=True)).to_be_visible()
                        self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"))
                        page.locator("#runSelect").select_option("1")
                        expect(summary.get_by_role("cell").filter(has_text="선택 여부 미기록")).to_have_count(3)
                        expect(summary.get_by_text("미계측", exact=True)).to_have_count(4)
                        expect(panel).to_contain_text("시작·종료 시각 기록이 없어")
                        expect(panel.get_by_label("집계 간격")).to_have_count(0)
                        page.goto(archive.as_uri())
                        expect(panel).to_contain_text("대상 서비스에 직접 보낸 요청 0건")
                        page.close()
            finally:
                browser.close()
