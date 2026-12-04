"""Navigate the offline report and exercise its shared controls."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from report_dashboard import write_dashboard
from test_report_codec import example_run


def choose_report_page(page, label):
    page.locator("#openMenu").click()
    page.locator("#navigation").get_by_role("button", name=label, exact=True).click()


class ReportNavigationTests(unittest.TestCase):
    def test_keyboard_contents_and_saved_theme(self):
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [example_run()])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, offline=True)
                page.goto(report.as_uri())
                root = page.locator("html")
                expect(root).to_have_attribute("data-theme", "dark")

                contents = page.locator("#openMenu")
                navigation = page.locator("#navigation")
                expect(navigation).to_be_hidden()
                contents.press("Enter")
                expect(contents).to_have_attribute("aria-expanded", "true")
                expect(navigation.get_by_role("button", name="URL 목록", exact=True)).to_be_visible()
                page.keyboard.press("Escape")
                expect(navigation).to_be_hidden()
                expect(contents).to_have_attribute("aria-expanded", "false")
                expect(contents).to_be_focused()

                choose_report_page(page, "URL 목록")
                expect(page.locator("#pageTitle")).to_have_text("URL 목록")
                expect(navigation).to_be_hidden()
                page.locator("#themeToggle").click()
                expect(root).to_have_attribute("data-theme", "light")
                page.reload()
                expect(root).to_have_attribute("data-theme", "light")
            finally:
                browser.close()
