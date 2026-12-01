"""Exercise the single-host archive report through its offline dashboard."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from report_dashboard import workbook_snapshot, write_dashboard
from test_dashboard import sample_workbook


class ArchiveReconBrowserTests(unittest.TestCase):
    def test_source_failures_scope_business_and_history_remain_distinct(self):
        host = "shop.example"
        url = "https://shop.example/search"
        evidence = {"kind": "openapi", "basis": "documented", "id": "doc-2", "source": "shop.json",
                    "locator": "<img src=x onerror=window.untrusted=true>"}
        with TemporaryDirectory() as stage:
            wb = sample_workbook()
            try:
                old = workbook_snapshot(wb, generated="2026-11-29T03:00:00+00:00", scope=[host])
            finally:
                wb.close()
            scope = {"rules": [host], "assets": [{"host": host, "state": "in_scope", "observed": True,
                     "requested": True, "sources": ["gau"], "rule": host, "reason": "호스트 규칙 일치"}]}
            source = {"source": "gau", "provider": None, "firstArchive": None, "lastArchive": None, "count": 2}
            archive = {"host": host, "scope": scope, "paths": [{"url": url, "variants": [
                {"keys": ["q"], "keysRedacted": False, "count": 2, "evidence": [source]},
                {"keys": ["page", "q"], "keysRedacted": False, "count": 1,
                 "evidence": [{**source, "count": 1, "provider": "Wayback", "firstArchive": "2025-01-10"}]}]}],
                "sources": [{"name": "gau", "state": "ok", "inputCount": 3, "acceptedCount": 3, "rejectedCount": 0},
                            {"name": "waybackurls", "state": "failed", "detail": "시간 초과", "acceptedCount": None}],
                "comparison": {"state": "compared", "complete": False, "commonSources": ["gau"],
                               "newPaths": [url], "newSignatures": [{"url": url, "keys": ["q"]}],
                               "uncertainPaths": ["https://shop.example/history"]},
                "business": {"sources": [{"source": "shop.json", "kind": "openapi", "state": "완료", "count": 1}],
                             "groups": [{"name": "상품 검색", "operations": [{"host": host, "method": "GET",
                                         "path": "/search", "evidence": [evidence]}]}], "unassigned": []}}
            current = {**old, "archiveRecon": archive}
            output = Path(stage) / "dashboard.html"
            write_dashboard(output, [current, old])
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
                for width in [1280, 390]:
                    page = browser.new_page(viewport={"width": width, "height": 800})
                    page.goto(output.as_uri())
                    def navigate(label):
                        if width == 390:
                            page.get_by_role("button", name="메뉴 열기").click()
                        page.locator("#navigation").get_by_role("button", name=label, exact=True).click()

                    expect(page.get_by_role("heading", name="수집 결과 요약")).to_be_visible()
                    expect(page.get_by_role("button", name="경로별 입력 조합", exact=False)).to_contain_text("2개")
                    expect(page.locator("#content")).to_contain_text("조회 실패")
                    navigate("경로와 입력 조합")
                    page.locator("#search").fill("page + q")
                    expect(page.locator("tr[data-row]")).to_have_count(1)
                    page.locator("tr[data-row]").press("Enter")
                    expect(page.get_by_role("dialog")).to_contain_text("2025-01-10")
                    page.keyboard.press("Escape")
                    navigate("프로그램 범위와 자산")
                    expect(page.locator("#rows")).to_contain_text("범위 내")
                    navigate("수집 출처")
                    expect(page.locator("#rows")).to_contain_text("시간 초과")
                    navigate("업무와 API 근거")
                    page.locator("tr[data-row]").first.click()
                    expect(page.get_by_role("dialog")).to_contain_text("doc-2")
                    expect(page.get_by_role("dialog")).to_contain_text("<img src=x")
                    expect(page.locator("#detailBody img")).to_have_count(0)
                    page.keyboard.press("Escape")
                    navigate("이전 실행과 비교")
                    expect(page.locator("#content")).to_contain_text("일부 출처")
                    expect(page.locator("#rows")).to_contain_text("변화 판단 보류")
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                    page.locator("#runSelect").select_option("1")
                    expect(page.get_by_role("heading", name="수집 결과 요약")).to_be_visible()
                    expect(page.locator("#navigation")).not_to_contain_text("프로그램 범위와 자산")
                    page.close()
                browser.close()
