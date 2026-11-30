"""Exercise the real launcher in a browser against a disposable loopback server."""
import base64
from io import BytesIO
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from local_web import ReportServer
from test_dashboard import sample_workbook


class BrowserRunTests(unittest.TestCase):
    def test_run_and_read(self):
        with TemporaryDirectory() as tmp, ReportServer(0, Path(tmp)) as server, sync_playwright() as pw:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                browser = pw.chromium.launch(executable_path=shutil.which("google-chrome"))
                page = browser.new_page(viewport={"width": 1280, "height": 850})
                page.goto(server.origin)
                expect(page.get_by_role("button", name="실행", exact=True)).to_be_disabled()
                expect(page.locator("#runner")).to_have_value("actions")
                with patch("actions_run.credential", return_value="test-only"), patch(
                    "actions_run.api", side_effect=[{"workflow_run_id": 314}, {"status":"completed","conclusion":"success"}]
                ) as api:
                    page.locator("#domain").fill("docs.example")
                    page.locator("#run").click()
                    ready = page.get_by_role("link", name="GitHub에서 보고서 받기")
                    expect(ready).to_have_attribute("href", "https://github.com/ohjun1998/passive_scan_with_AI/actions/runs/314#artifacts")
                    self.assertEqual(api.call_args_list[0].args[2]["inputs"]["target_domain"], "docs.example")
                page.locator("#runner").select_option("local")
                with patch("public_scan.request_json", side_effect=[
                    [{"id":231,"common_name":"docs.example","issuer_name":"Example Certificate Authority"}],
                    {"archived_snapshots":{}}
                ]) as providers:
                    page.locator("#domain").fill("docs.example")
                    page.get_by_role("button", name="실행", exact=True).click()
                    expect(page.locator("#phase")).to_have_text("완료", timeout=20000)
                    self.assertEqual(providers.call_count, 2)
                with page.expect_popup() as opened:
                    page.locator("#openReport").click()
                passive = opened.value
                expect(passive.get_by_role("heading", name="공개 기록 스캔 결과")).to_be_visible()
                expect(passive.get_by_text("Example Certificate Authority",exact=True)).to_be_visible()
                passive.close()
                page.locator("#fileTab").click()
                page.get_by_role("button", name="예제 HAR 사용").click()
                page.get_by_role("button", name="실행", exact=True).click()
                expect(page.locator("#history a")).to_have_count(2, timeout=20000)
                with page.expect_popup() as popup:
                    page.get_by_role("link", name="대시보드 열기").click()
                report = popup.value
                expect(report.locator(".metric").nth(1)).to_contain_text("4")
                report.get_by_role("button", name="URL 목록", exact=True).click()
                expect(report.get_by_text("https://docs.example/guide", exact=True)).to_be_visible()
                report.close()
                page.reload()
                expect(page.locator("#history a")).to_have_count(2)

                page.set_viewport_size({"width": 390, "height": 844})
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                # Browser upload through the native file input, including the report's sibling image.
                wb = sample_workbook()
                workbook = BytesIO()
                wb.save(workbook)
                wb.close()
                archive = BytesIO()
                with ZipFile(archive, "w") as bundle:
                    bundle.writestr("passive_recon_report_20261130_2100.xlsx", workbook.getvalue())
                    bundle.writestr("screenshot_report/images/sample.png", base64.b64decode(
                        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGMoX6UEAALfAUT+fLylAAAAAElFTkSuQmCC"))
                page.locator("#fileTab").click()
                page.locator("#file").set_input_files({"name":"결과.zip","mimeType":"application/zip",
                                                       "buffer":archive.getvalue()})
                page.locator("#run").click()
                expect(page.locator("#history a")).to_have_count(3, timeout=20000)
                with page.expect_popup() as popup:
                    page.locator("#openReport").click()
                report = popup.value
                report.set_viewport_size({"width":390,"height":844})
                report.locator("#openMenu").click()
                report.locator('#navigation [data-view="gallery"]').click()
                expect(report.locator(".gallery-card img")).to_be_visible()
                expect(report.locator(".gallery-card img")).to_have_js_property("naturalWidth", 1)
                browser.close()
            finally:
                server.shutdown()
                thread.join(5)


if __name__ == "__main__":
    unittest.main()
