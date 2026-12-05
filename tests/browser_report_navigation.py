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
    def test_url_file_groups_and_extensions_compose_with_other_filters(self):
        run = example_run()
        sample = run["urls"][0]
        auth, file_handling = "🔑 인증(Auth)", "📁 파일 처리(File)"
        stylesheet = "https://docs.example/theme.CSS?fallback=sample.pdf#logo.png"
        png = "https://docs.example/image.PNG?size=small"
        jpg = "https://docs.example/cover.jpg"
        manual = "https://docs.example/manual.PDF?download=1"
        protected = "https://docs.example/private.pdf"
        bundle = "https://docs.example/backup.tar.gz"
        compressed = "https://docs.example/notes.gz"
        dynamic = "https://docs.example/download?file=photo.PNG#theme.css"
        dotted_host = "https://content.example/"
        script = "https://docs.example/script-bundle"
        cases = [
            (stylesheet, "200", ""), (png, "200", ""), (jpg, "200", ""),
            (manual, "200", file_handling), (protected, "403", auth),
            (bundle, "200", file_handling), (compressed, "200", ""),
            (dynamic, "200", file_handling), (dotted_host, "200", ""),
            (script, "200", ""),
        ]
        extensions = ["json", "html", "xml", "txt", "zip", "csv"] + [f"rare{i:02}" for i in range(24)]
        cases.extend((f"https://docs.example/fixtures/sample.{extension}", "200", "") for extension in extensions)
        run["urls"] = [[url, sample[1], status, function, *sample[4:]] for url, status, function in cases]
        run["scripts"] = [script]

        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [run])
            browser = playwright.chromium.launch(
                executable_path=shutil.which("google-chrome") or shutil.which("chromium")
            )
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, offline=True)
                page.goto(report.as_uri())
                choose_report_page(page, "URL 목록")
                types = page.locator("#assetType")
                rows = page.locator("#rows tr[data-row]")
                shortcuts = types.locator('option[value^="ext:"]')
                self.assertEqual(shortcuts.evaluate_all("options => options.map(option => option.value)"),
                                 ["ext:pdf", "ext:json", "ext:html", "ext:xml", "ext:txt", "ext:png"])
                expect(page.locator("#assetExtensionForm")).to_have_count(0)
                for value, expected in [
                    ("css", (stylesheet,)), ("image", (png, jpg)), ("ext:png", (png,)),
                    ("document", (manual, protected, "https://docs.example/fixtures/sample.txt")),
                    ("ext:pdf", (manual, protected)),
                    ("archive", (bundle, compressed, "https://docs.example/fixtures/sample.zip")),
                    ("javascript", (script,)),
                ]:
                    with self.subTest(value=value):
                        types.select_option(value)
                        expect(rows).to_have_count(len(expected))
                        for url in expected:
                            expect(rows.get_by_role("link", name=url, exact=True)).to_be_visible()

                types.select_option("extensionless")
                for url in (dynamic, dotted_host):
                    expect(rows.get_by_role("link", name=url, exact=True)).to_be_visible()
                types.select_option("files")
                expect(rows.get_by_role("link", name=bundle, exact=True)).to_be_visible()
                expect(rows.get_by_role("link", name=dynamic, exact=True)).to_have_count(0)

                types.select_option("ext:pdf")
                page.locator("#filter").select_option("403")
                expect(rows.get_by_role("link", name=protected, exact=True)).to_be_visible()
                page.locator("#urlFunction").select_option(file_handling)
                expect(rows).to_have_count(0)
                page.locator("#filter").select_option("")
                expect(rows).to_have_count(1)
                expect(rows.get_by_role("link", name=manual, exact=True)).to_be_visible()

                types.select_option("custom-extension")
                extension = page.locator("#assetExtensionForm #assetExtension")
                expect(extension).to_be_visible()
                extension.fill("  .TAR.GZ  ")
                extension.press("Enter")
                expect(extension).to_have_value(".tar.gz")
                expect(rows).to_have_count(1)
                expect(rows.get_by_role("link", name=bundle, exact=True)).to_be_visible()
                expect(rows.get_by_role("link", name=compressed, exact=True)).to_have_count(0)

                choose_report_page(page, "대시보드")
                choose_report_page(page, "URL 목록")
                expect(types).to_have_value("custom-extension")
                expect(extension).to_have_value(".tar.gz")
                expect(rows.get_by_role("link", name=bundle, exact=True)).to_be_visible()

                extension.fill(".noresults")
                extension.press("Enter")
                expect(rows).to_have_count(0)
                extension.fill("")
                extension.press("Enter")
                expect(rows).to_have_count(3)
                expect(rows.get_by_role("link", name=dynamic, exact=True)).to_be_visible()
            finally:
                browser.close()

    def test_mobile_url_function_badges_and_combined_filter(self):
        run, earlier_run = example_run(), example_run()
        earlier_run["generated"] = "2024-12-31T00:00:00Z"
        auth = "🔑 인증(Auth)"
        money = "💸 자금/결제(Money)"
        file_handling = "📁 파일 처리(File)"
        sample = run["urls"][0]
        run["urls"] = [
            ["https://docs.example/auth.js", sample[1], "200", auth, *sample[4:]],
            ["https://docs.example/account", sample[1], "403", auth, *sample[4:]],
            ["https://docs.example/billing.js", sample[1], "403", money, *sample[4:]],
            ["https://docs.example/file", sample[1], "200", file_handling, *sample[4:]],
            ["https://docs.example/uncategorized", sample[1], "200", "", *sample[4:]],
        ]
        run["scripts"] = ["https://docs.example/auth.js", "https://docs.example/billing.js"]
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [run, earlier_run])
            browser = playwright.chromium.launch(
                executable_path=shutil.which("google-chrome") or shutil.which("chromium")
            )
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, offline=True)
                page.goto(report.as_uri())
                choose_report_page(page, "URL 목록")
                rows = page.locator("#rows tr[data-row]")
                categories = page.locator("#urlFunction")
                expect(page.get_by_label("기능", exact=True)).to_be_visible()
                expect(rows).to_have_count(5)
                for address, compact in (
                    ("auth.js", "인증"),
                    ("billing.js", "자금/결제"),
                    ("/file", "파일 처리"),
                ):
                    label = rows.filter(has_text=address).locator("td").first.locator(".url-function-badge")
                    expect(label).to_be_visible()
                    expect(label).to_have_text(compact)
                expect(rows.filter(has_text="/uncategorized").locator(".url-function-badge")).to_have_count(0)

                page.set_viewport_size({"width": 1280, "height": 800})
                expect(page.get_by_role("columnheader", name="기능", exact=True)).to_be_visible()
                expect(rows.filter(has_text="auth.js").get_by_role("cell", name=auth, exact=True)).to_be_visible()
                expect(rows.filter(has_text="auth.js").locator(".url-function-badge")).to_be_hidden()
                page.set_viewport_size({"width": 390, "height": 800})

                categories.select_option(auth)
                expect(rows).to_have_count(2)
                page.locator("#filter").select_option("403")
                expect(rows).to_have_count(1)
                expect(rows).to_contain_text("/account")
                page.locator("#assetType").select_option("javascript")
                expect(rows).to_have_count(0)
                expect(page.locator("#rows")).to_contain_text("표시할 항목이 없습니다.")

                categories.select_option("")
                expect(rows).to_have_count(1)
                expect(rows).to_contain_text("billing.js")
                categories.select_option(money)
                choose_report_page(page, "대시보드")
                choose_report_page(page, "URL 목록")
                expect(categories).to_have_value(money)
                expect(page.locator("#filter")).to_have_value("403")
                expect(page.locator("#assetType")).to_have_value("javascript")
                expect(rows).to_have_count(1)
                expect(rows).to_contain_text("billing.js")

                choose_report_page(page, "실행 정보")
                page.locator("#runSelect").select_option("1")
                choose_report_page(page, "URL 목록")
                expect(categories).to_have_value("")
                expect(rows).to_have_count(len(earlier_run["urls"]))
            finally:
                browser.close()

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
