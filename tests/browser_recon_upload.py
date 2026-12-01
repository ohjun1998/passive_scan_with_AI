"""Open a locally enriched archived report from the real launcher."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from test_web_recon import inputs, launcher


class ReconUploadBrowserTests(unittest.TestCase):
    def test_offline_reference_form_opens_generated_dashboard(self):
        with TemporaryDirectory() as directory:
            folder = Path(directory)
            report, api = inputs(folder)
            with launcher(folder / "out") as server, sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.goto(server.origin)
                page.locator("#runner").select_option("archive")
                expect(page.locator("#domain")).to_be_hidden()
                expect(page.locator("#run")).to_be_disabled()
                page.locator("#reconFile").set_input_files(str(report))
                page.locator("#referenceFiles").set_input_files({"name": "api.json",
                    "mimeType": "application/json", "buffer": api})
                expect(page.locator("#run")).to_be_enabled()
                page.locator("#run").click()
                expect(page.locator("#phase")).to_have_text("완료", timeout=12000)
                expect(page.locator("#history a")).to_have_count(1)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"))
                with page.expect_popup() as opened:
                    page.locator("#openReport").click()
                expect(opened.value.locator("#navigation")).to_be_attached()
                self.assertIn("Catalog", opened.value.locator("#report-data").text_content())
                browser.close()
