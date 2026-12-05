"""Open report URLs in new tabs while preserving row and record-window controls."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from browser_report_navigation import choose_report_page
from report_dashboard import write_dashboard
from test_report_codec import example_run


class ReportURLLinkTests(unittest.TestCase):
    def test_portable_gallery_keeps_image_and_recorded_destination(self):
        source_url = "https://docs.example/captured?view=public"
        run = example_run()
        run["images"] = ["capture.png", "https_docs.example_guessed.png"]
        run["imageAssets"] = {"capture.png": {
            "src": "data:image/png;base64,"
                   "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==",
            "url": source_url,
        }}
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            root = Path(directory)
            output = root / "report.html"
            write_dashboard(output, [run])
            isolated = root / "html-only"
            isolated.mkdir()
            copied = isolated / output.name
            shutil.copyfile(output, copied)
            browser = playwright.chromium.launch(
                executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                for width in (390, 1280):
                    with self.subTest(width=width):
                        context = browser.new_context(viewport={"width": width, "height": 850})
                        image_requests = []

                        def local_document(route):
                            if route.request.url.startswith(("http://", "https://")):
                                if route.request.resource_type == "image":
                                    image_requests.append(route.request.url)
                                route.fulfill(status=200, content_type="text/html",
                                              body="<!doctype html><title>Local captured-page fixture</title>")
                            else:
                                route.continue_()

                        context.route("**/*", local_document)
                        page = context.new_page()
                        page.goto(copied.as_uri())
                        choose_report_page(page, "스크린샷")
                        cards = page.locator(".gallery-card")
                        expect(cards).to_have_count(2)
                        expect(cards.first.locator("img")).to_have_js_property("naturalWidth", 1)
                        link = cards.first.get_by_role("link", name=source_url, exact=True)
                        with context.expect_page() as opened:
                            link.click()
                        popup = opened.value
                        popup.wait_for_load_state()
                        self.assertEqual(popup.url, source_url)
                        self.assertTrue(popup.evaluate("window.opener === null"))
                        popup.close()
                        missing = cards.nth(1)
                        missing.scroll_into_view_if_needed()
                        expect(missing.get_by_text("이미지 파일을 찾을 수 없습니다.")).to_be_visible()
                        expect(missing.locator("img")).to_be_hidden()
                        expect(missing.get_by_text("원본 URL 미기록")).to_be_visible()
                        expect(missing.get_by_role("link")).to_have_count(0)
                        self.assertEqual(image_requests, [])
                        context.close()
            finally:
                browser.close()

    def test_native_links_and_escaped_values_on_mobile_and_desktop(self):
        valid = [
            "https://docs.example/guide?q=%22%3E&lang=ko",
            "http://docs.example/plain",
        ]
        invalid = [
            "javascript:alert('unexpected')",
            "data:text/html,<script>alert(1)</script>",
            "https://[",
            '//docs.example/protocol-relative',
            '<img id="url-link-injection" src="unexpected">',
        ]
        secret = "private-link-fixture-token"
        run = example_run()
        template = run["urls"][0]
        run["urls"] = [[value, *template[1:]] for value in
                       [*valid, *invalid, "https://docs.example/private?token=" + secret]]
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            output = Path(directory) / "report.html"
            write_dashboard(output, [run])
            browser = playwright.chromium.launch(
                executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                for width in (390, 1280):
                    with self.subTest(width=width):
                        context = browser.new_context(viewport={"width": width, "height": 850})

                        def local_document(route):
                            if route.request.url.startswith(("http://", "https://")):
                                route.fulfill(status=200, content_type="text/html",
                                              body="<!doctype html><title>Local link fixture</title>")
                            else:
                                route.continue_()

                        context.route("**/*", local_document)
                        page = context.new_page()
                        page.goto(output.as_uri())
                        choose_report_page(page, "URL 목록")
                        records = page.locator("#rows tr[data-row]")
                        dialog = page.get_by_role("dialog")

                        def open_link(link, keyboard=False):
                            address = link.get_attribute("href")
                            expect(link).to_have_attribute("target", "_blank")
                            self.assertIn("noopener", link.get_attribute("rel").split())
                            self.assertIn("noreferrer", link.get_attribute("rel").split())
                            with context.expect_page() as opened:
                                if keyboard:
                                    link.press("Enter")
                                else:
                                    link.click()
                            popup = opened.value
                            popup.wait_for_load_state()
                            self.assertEqual(popup.url, address)
                            self.assertTrue(popup.evaluate("window.opener === null"))
                            self.assertEqual(page.url, output.as_uri())
                            popup.close()

                        for index, address in enumerate(valid):
                            row = records.filter(has_text=address)
                            link = row.get_by_role("link", name=address, exact=True)
                            open_link(link, keyboard=bool(index))
                            expect(dialog).to_be_hidden()

                        record = records.filter(has_text=valid[0])
                        record.get_by_role("button", name="URL 상세").click()
                        expect(dialog).to_be_visible()
                        detail_link = dialog.get_by_role("link", name=valid[0], exact=True)
                        for keyboard in (False, True):
                            open_link(detail_link, keyboard=keyboard)
                            expect(dialog).to_be_visible()
                        dialog.get_by_role("button", name="상세 정보 닫기").click()
                        expect(dialog).to_be_hidden()

                        for value in invalid:
                            row = records.filter(has_text=value)
                            expect(row).to_have_count(1)
                            expect(row.get_by_role("link")).to_have_count(0)
                        expect(page.locator("#url-link-injection")).to_have_count(0)
                        self.assertNotIn(secret, page.content())
                        masked = records.filter(has_text="/private?token=REDACTED-")
                        expect(masked).to_have_count(1)
                        for link in masked.get_by_role("link").all():
                            self.assertEqual(link.get_attribute("href"), link.inner_text())
                        context.close()
            finally:
                browser.close()
