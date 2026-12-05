"""Navigate the offline report and exercise its shared controls."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from report_dashboard import write_dashboard
from test_report_codec import example_run


REPORT_SECTIONS = {
    "대시보드": ("요약", "dashboard"),
    "URL 목록": ("자산", "urls"),
    "호스트": ("자산", "assets"),
    "대상별 통계": ("자산", "scope"),
    "규칙 일치": ("검토함", "risk"),
    "담당자 검토": ("검토함", "ai"),
    "검사 제외": ("검토함", "exclusions"),
    "민감정보": ("검토함", "secrets"),
    "화면 요소 관찰": ("수집 자료", "featureDiscovery"),
    "실제 요청·응답": ("수집 자료", "features"),
    "스크린샷": ("수집 자료", "gallery"),
    "실행 정보": ("실행 기록", "runs"),
    "이전 실행 비교": ("실행 기록", "changes"),
}


def choose_report_page(page, label):
    page.locator("#openMenu").click()
    navigation = page.locator("#navigation")
    direct_page = navigation.get_by_role("button", name=label, exact=True)
    if direct_page.count():
        direct_page.click()
        return
    parent, route = REPORT_SECTIONS[label]
    navigation.get_by_role("button", name=parent, exact=True).click()
    if page.locator("html").get_attribute("data-screen") != route:
        page.locator(f'#sectionNavigation [data-view="{route}"]').click()
    expect(page.locator("html")).to_have_attribute("data-screen", route)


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
                expect(navigation.get_by_role("button", name="자산", exact=True)).to_be_visible()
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

    def test_status_and_javascript_use_one_url_list_with_saved_filters(self):
        run = example_run()
        blocked, script = "https://docs.example/closed", "https://docs.example/static/site.js"
        sample = run["urls"][0]
        run["urls"].extend([[blocked, sample[1], "403", *sample[3:]],
                            [script, sample[1], "200", *sample[3:]]])
        run["scripts"] = [script]
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [run])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, offline=True)
                page.goto(report.as_uri())
                expect(page.locator("#quickNavigation button")).to_have_count(4)
                expect(page.locator("#navigation button")).to_have_count(5)
                page.locator("button[data-url-status='403']").click()
                expect(page.locator("html")).to_have_attribute("data-screen", "urls")
                expect(page.locator("#filter")).to_have_value("403")
                rows = page.locator("#rows tr[data-row]")
                expect(rows).to_have_count(1)
                expect(rows).to_contain_text(blocked)

                page.locator("#filter").select_option("")
                page.locator("#assetType").select_option("javascript")
                expect(rows).to_have_count(1)
                expect(rows).to_contain_text(script)
                choose_report_page(page, "대시보드")
                expect(page.locator("#runSelect")).to_have_count(0)
                page.locator("#reportDate").click()
                expect(page.locator("html")).to_have_attribute("data-screen", "runs")
                expect(page.locator("#sectionNavigation")).to_contain_text("이전 실행 비교")
                page.locator('#sectionNavigation [data-view="changes"]').click()
                expect(page.locator("#content")).to_contain_text("비교 불가")
                expect(page.locator("#rows")).to_have_count(0)
                choose_report_page(page, "URL 목록")
                expect(page.locator("#assetType")).to_have_value("javascript")
                expect(rows).to_have_count(1)
                expect(rows).to_contain_text(script)
            finally:
                browser.close()
