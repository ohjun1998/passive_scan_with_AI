"""Check offline reports and the on-demand report chat against a local test backend."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest

from playwright.sync_api import expect, sync_playwright

from report_dashboard import write_dashboard
from test_report_codec import example_run


ORIGIN = "http://127.0.0.1:18077"
TOKEN = "test_" + "a" * 32


class ReportChatViewerTests(unittest.TestCase):
    def test_downloaded_report_keeps_question_panel_offline_and_above_mobile_navigation(self):
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [example_run()])
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800}, offline=True)
                requests = []
                page.on("request", lambda request: requests.append(request.url)
                        if request.url.startswith(("http://", "https://")) else None)
                page.goto(report.as_uri())
                launch = page.get_by_role("button", name="보고서에 질문")
                button, nav = launch.bounding_box(), page.locator("#quickNavigation").bounding_box()
                self.assertLess(button["y"] + button["height"], nav["y"])
                launch.click()
                panel = page.get_by_role("dialog", name="보고서에 질문")
                expect(panel).to_contain_text("python report_chat.py <보고서.html>")
                expect(panel.get_by_role("textbox", name="질문")).to_be_disabled()
                expect(panel.get_by_role("button", name="ChatGPT로 로그인")).to_be_hidden()
                page.keyboard.press("Escape")
                expect(panel).to_be_hidden()
                expect(launch).to_be_focused()
                self.assertEqual(requests, [])
            finally:
                browser.close()

    def test_local_app_asks_about_selected_report_and_renders_evidence_as_text(self):
        with TemporaryDirectory() as directory, sync_playwright() as playwright:
            report = Path(directory) / "report.html"
            write_dashboard(report, [example_run(), example_run()])
            document = report.read_text(encoding="utf-8").replace(
                "base-uri 'none'; form-action 'none'", "base-uri 'none'; form-action 'none'; connect-src 'self'", 1,
            ).replace(
                "<!--REPORT_CHAT_CONFIG-->",
                f'<script type="application/json" id="report-chat-config">{{"token":"{TOKEN}"}}</script>', 1,
            )
            browser = playwright.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            try:
                page = browser.new_page(viewport={"width": 390, "height": 800})
                page.add_init_script("window.open = () => null")
                connected = False
                calls = []

                def respond(route):
                    nonlocal connected
                    request = route.request
                    if request.url == ORIGIN + "/report":
                        route.fulfill(body=document, content_type="text/html; charset=utf-8")
                        return
                    action = request.url.removeprefix(ORIGIN + "/api/report-chat/")
                    calls.append((action, request.method, request.headers.get("x-report-chat"), request.post_data_json))
                    if action == "status":
                        payload = {"connected": connected}
                    elif action == "sign-in":
                        connected = True
                        payload = {"authorizationUrl": "https://auth.openai.com/api/accounts/authorize?state=fixture"}
                    elif action == "sign-out":
                        connected = False
                        payload = {}
                    else:
                        payload = {
                            "answer": "비교 결과 <b>3건 늘었습니다</b>.",
                            "sources": [{"label": "HTTP 5xx", "value": "이전 1건, 현재 4건"}],
                        }
                    route.fulfill(json=payload)

                page.route(ORIGIN + "/**", respond)
                page.goto(ORIGIN + "/report")
                self.assertEqual(calls, [])
                page.locator("#openMenu").click()
                page.locator("#navigation").get_by_role("button", name="실행 기록", exact=True).click()
                page.locator("#runSelect").select_option("1")
                page.get_by_role("button", name="보고서에 질문").click()
                panel = page.get_by_role("dialog", name="보고서에 질문")
                panel.get_by_role("button", name="ChatGPT로 로그인").click()
                expect(panel.get_by_role("link", name="로그인 페이지 열기")).to_have_attribute(
                    "href", "https://auth.openai.com/api/accounts/authorize?state=fixture"
                )
                question = "이전 실행보다 5xx가 늘었어?"
                panel.get_by_role("textbox", name="질문").fill(question)
                panel.get_by_role("button", name="보내기").click()
                expect(panel.get_by_text("비교 결과 <b>3건 늘었습니다</b>.")).to_be_visible()
                expect(panel.locator(".report-chat-message b")).to_have_count(0)
                expect(panel.get_by_text("이전 1건, 현재 4건")).to_be_visible()
                self.assertIn(("ask", "POST", TOKEN, {"question": question, "runIndex": 1}), calls)
                panel.get_by_role("button", name="연결 해제").click()
                expect(panel.get_by_role("textbox", name="질문")).to_be_disabled()
                expect(panel.get_by_role("log")).to_be_empty()
                self.assertTrue(all(method == "POST" and token == TOKEN for _, method, token, _ in calls))
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
