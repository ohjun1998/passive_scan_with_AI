from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from report_dashboard import generate_dashboard
from test_bookshop_report import HOST, walk_fixture
from test_dashboard import sample_workbook


class BookshopViewerTests(unittest.TestCase):
    def test_mixed_report_opens_action_exchange_and_preserves_old_navigation(self):
        with TemporaryDirectory() as directory:
            work = Path(directory)
            previous = work / "previous"
            previous.mkdir()
            wb = sample_workbook()
            self.addCleanup(wb.close)
            generate_dashboard(wb, previous / "passive_recon_report_old.html", [HOST], [], work / "empty")
            report = work / "dashboard.html"
            generate_dashboard(wb, report, [HOST], [], previous, response_counts={"302": 1}, feature_walk=walk_fixture())
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
                for width in (1280, 390):
                    with self.subTest(width=width):
                        page = browser.new_page(viewport={"width": width, "height": 800})
                        page.goto(report.as_uri())
                        expect(page.get_by_role("columnheader", name="URL 검사 수신 응답")).to_be_visible()
                        if width == 390:
                            page.get_by_role("button", name="메뉴 열기").click()
                        nav = page.locator("#navigation").get_by_role("button", name="기능별 요청·응답", exact=True)
                        nav.click()
                        page.locator(".activity-group > summary").filter(has_text="도서 검색").click()
                        page.locator(".activity-action > summary").filter(has_text="검색 버튼 클릭").click()
                        expect(page.locator(".verified-exchanges summary")).to_contain_text("GET /search")
                        page.locator(".verified-exchanges summary").click()
                        exchange = page.locator(".verified-exchanges .exchange")
                        expect(exchange.get_by_role("heading", name="요청", exact=True)).to_be_visible()
                        expect(exchange.get_by_role("heading", name="응답", exact=True)).to_be_visible()
                        page.locator("#runSelect").select_option("1")
                        expect(page.get_by_role("heading", name="수집 결과 요약")).to_be_visible()
                        expect(nav).to_have_count(0)
                        page.close()
                browser.close()
