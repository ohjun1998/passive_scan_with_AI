from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from browser_report_navigation import choose_report_page
from report_dashboard import generate_dashboard, read_dashboard
from test_dashboard import sample_workbook


class CollectedFeaturesViewerTests(unittest.TestCase):
    def test_passive_evidence_and_history_on_desktop_and_mobile(self):
        scope = ["docs.example", "*.example", "*.portal.example"]
        # HTML-looking names must render as text. A response can be an HTTP error.
        listing = {"url": "https://docs.example/help", "menu": "도움말", "method": "GET", "status": 200, "features": [
            {"menu": "<em>문서 메뉴</em>", "label": "<em>자료실</em>", "kind": "link", "state": "observed", "target": "https://docs.example/files",
             "observed": {"method": "GET", "status": 403}},
            {"label": "승인", "kind": "button", "state": "state_change", "target": ""},
            {"label": "", "kind": "control", "state": "unknown", "target": ""},
        ]}
        legacy = {"url": "https://docs.example/contact", "method": "GET", "status": 200, "features": [
            {"label": "문의하기", "kind": "button", "state": "candidate", "target": ""},
        ]}
        portal = {"url": "https://team.portal.example/catalog", "menu": "업무 메뉴", "method": "GET", "status": 200,
                  "features": [{"label": f"업무 {index:02d}", "kind": "button", "state": "candidate", "target": ""}
                               for index in range(1, 33)]}
        collected = {"url": "https://team.portal.example/manual", "scopeTarget": "*.example",
                     "menu": "자료실", "method": "GET", "status": 200, "features": [
            {"label": "설명서 열기", "kind": "link", "state": "candidate", "target": ""},
        ]}
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            root = Path(directory)
            previous = root / "previous"
            previous.mkdir()
            wb = sample_workbook()
            self.addCleanup(wb.close)
            generate_dashboard(wb, previous / "passive_recon_report_old.html", scope, [], root / "empty")
            report = root / "dashboard.html"
            generate_dashboard(wb, report, scope, [], previous, response_counts={"200": 1},
                               feature_discovery={"pages": [listing, legacy, portal, collected],
                                                  "limitations": {"pagesTruncated": True},
                                                  "partialInputs": 1, "missingInputs": 2})
            self.assertEqual(read_dashboard(report)[0]["responseStatusCounts"], {"200": 1})
            empty = root / "empty.html"
            generate_dashboard(wb, empty, scope, [], root / "empty", feature_discovery={"pages": [], "limitations": {}})
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                for width in (1280, 390):
                    with self.subTest(width=width):
                        page = browser.new_page(viewport={"width": width, "height": 800}, offline=True,
                                                service_workers="block")
                        requests = []
                        page.on("request", lambda request: requests.append(request.url))
                        for path in (empty, report):
                            page.goto(path.as_uri())
                            choose_report_page(page, "화면 요소 관찰")
                            expect(page.get_by_role("heading", name="크롤링에서 발견한 기능")).to_be_visible()
                            if path == empty:
                                expect(page.get_by_text("분석할 HTML 응답이 없습니다.", exact=False)).to_be_visible()
                        targets = page.locator("[data-discovery-target]")
                        summaries = targets.locator(":scope > summary > strong")
                        expect(summaries).to_have_count(3)
                        self.assertCountEqual(summaries.all_text_contents(), ["*.example", "*.portal.example", "docs.example"])
                        docs = targets.filter(has=page.get_by_text("docs.example", exact=True))
                        docs.locator(":scope > summary").click()
                        controls = docs.locator(".discovered-controls")
                        read_label = "<em>문서 메뉴</em> - <em>자료실</em>"
                        read = controls.get_by_text(read_label, exact=True)
                        expect(read).to_be_visible()
                        read.click()
                        detail = controls.locator(".activity-action").filter(has=page.get_by_text(read_label, exact=True))
                        expect(detail).to_contain_text("출처")
                        expect(detail).to_contain_text("https://docs.example/help")
                        expect(detail).to_contain_text("HTTP 200")
                        expect(detail).to_contain_text("연결 주소")
                        expect(detail).to_contain_text("GET https://docs.example/files → HTTP 403")
                        approval = controls.get_by_text("도움말 - 승인", exact=True)
                        expect(approval).to_be_visible()
                        approval.click()
                        expect(controls.locator("em")).to_have_count(0)
                        expect(controls).to_contain_text("상태 변경 가능 · 실행 제외")
                        expect(controls).to_contain_text("용도 미확인")
                        expect(page.locator(".missing-proof")).to_contain_text("페이지 수")
                        expect(page.locator(".missing-proof")).to_contain_text("일부만 수집된 자료 1건")
                        expect(page.locator(".missing-proof")).to_contain_text("읽지 못했거나 누락된 수집 자료 2건")
                        search = page.locator("#discoverySearch")
                        for term in ("문서 메뉴", "https://docs.example/files"):
                            search.fill(term)
                            expect(targets).to_have_count(1)
                            expect(read).to_be_visible()
                            expect(approval).to_have_count(0)
                        for term in ("메뉴명 미확인 - 문의하기", "https://docs.example/contact"):
                            search.fill(term)
                            expect(targets).to_have_count(1)
                            expect(controls.get_by_text("메뉴명 미확인 - 문의하기", exact=True)).to_be_visible()
                            expect(read).to_have_count(0)
                        search.fill("설명서 열기")
                        expect(summaries).to_have_text("*.example")
                        expect(targets.get_by_text("자료실 - 설명서 열기", exact=True)).to_be_visible()
                        search.fill("*.portal.example")
                        expect(targets).to_have_count(1)
                        expect(targets.locator(":scope > summary > strong")).to_have_text("*.portal.example")
                        rows = targets.locator(".discovered-controls .activity-action")
                        expect(rows).to_have_count(30)
                        targets.locator('[data-discovery-delta="1"]').click()
                        expect(rows).to_have_count(2)
                        expect(rows.get_by_text("업무 메뉴 - 업무 32", exact=True)).to_be_visible()
                        self.assertFalse(page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"))
                        choose_report_page(page, "실제 요청·응답")
                        expect(targets).to_have_count(0)
                        expect(page.locator(".exchange")).to_have_count(0)
                        choose_report_page(page, "실행 정보")
                        page.locator("#runSelect").select_option("1")
                        choose_report_page(page, "화면 요소 관찰")
                        expect(targets).to_have_count(0)
                        self.assertFalse(any(url.startswith(("https:", "http:")) for url in requests))
                        page.close()
            finally:
                browser.close()
