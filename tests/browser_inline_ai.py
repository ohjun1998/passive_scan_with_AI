"""Exercise report-only AI review using an isolated popup, never a live model."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from report_dashboard import write_dashboard
from test_report_codec import example_run
from inline_review_service import make_server


ORIGIN = "https://review.fixture.test"
POPUP = """<!doctype html><html><body>Private review fixture<script>
const channel = new URLSearchParams(location.hash.slice(1)).get('channel');
window.addEventListener('message', event => {
  if(event.source !== window.opener || event.data?.type !== 'passive-ai-request') return;
  window.received = event.data;
});
window.opener.postMessage({type:'passive-ai-ready',channel}, '*');
</script></body></html>"""


def review_run(*, generated="2026-12-05T12:00:00Z", groups=22):
    run = example_run()
    run["generated"] = generated
    run["scope"] = ["fixture-secret-host.test"]
    rows = [[1, "[Warning]", "NotProbed", "https://excluded.fixture.test/never"]]
    rows.extend([number + 2, "[Path]", "403" if number % 2 else "200",
                 f"https://host-{number}.fixture-secret-host.test/private-route?token=private-query-{number}"]
                for number in range(groups))
    run["extra"] = [{"title": "검토 후보", "headers": ["No", "근거", "상태", "대상 URL"],
                     "rows": rows}]
    return run


class InlineAiBrowserTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.report = Path(temporary.name) / "report.html"

    @staticmethod
    def launch(playwright):
        managed = Path(playwright.chromium.executable_path)
        executable = str(managed) if managed.is_file() else (
            shutil.which("google-chrome") or shutil.which("chromium"))
        return playwright.chromium.launch(
            executable_path=executable)

    def new_context(self, browser, *, width=1280, blocked_storage=False):
        context = browser.new_context(viewport={"width": width, "height": 850})
        # Every possible HTTP request is either served by this fixture or blocked.
        # No ChatGPT, target host, or private service can be contacted by these tests.
        def route(request):
            if request.request.url.startswith(ORIGIN + "/connect"):
                request.fulfill(status=200, content_type="text/html", body=POPUP)
            elif request.request.url.startswith(("http://", "https://")):
                request.abort()
            else:
                request.continue_()
        context.route("**/*", route)
        context.add_init_script("""(() => {
          const open = window.open.bind(window);
          window.__fixtureOpenCalls = [];
          window.open = (...args) => {
            window.__fixtureOpenCalls.push(args[0]);
            return window.__fixturePopup = open(...args);
          };
        })();""")
        if blocked_storage:
            context.add_init_script("""Object.defineProperty(window, 'localStorage', {
              get() { throw new DOMException('fixture storage disabled', 'SecurityError'); }
            });""")
        return context

    def open_menu(self, page):
        page.locator("#openMenu").click()
        navigation = page.locator("#navigation")
        direct = navigation.get_by_role("button", name="AI 검토", exact=True)
        if direct.count():
            direct.click()
        else:
            navigation.get_by_role("button", name="검토함", exact=True).click()
            page.locator('#sectionNavigation [data-view="aiReview"]').click()
        expect(page.locator("html")).to_have_attribute("data-screen", "aiReview")
        expect(page.locator("#inlineAiStatus")).to_be_visible()

    def start(self, page):
        page.locator("#inlineAiService").fill(ORIGIN)
        with page.expect_popup() as opened:
            page.locator("#inlineAiRun").click()
        popup = opened.value
        popup.wait_for_function("window.received?.type === 'passive-ai-request'")
        return popup, popup.evaluate("window.received")

    @staticmethod
    def response(request):
        indices = [str(int(group["id"][1:]) - 1) for group in request["payload"]["groups"]]
        return {"type": "passive-ai-result", "channel": request["channel"],
                "reportId": request["payload"]["reportId"], "result": {
                    "version": 1, "model": "gpt-6.2-sol", "effort": "high",
                    "notes": {index: ["verify_rule"] for index in indices},
                    "priorities": {index: "review_first" for index in indices},
                    "totalGroups": len(indices)}}

    @staticmethod
    def reply(popup, message):
        popup.evaluate("message => window.opener.postMessage(message, '*')", message)

    def test_inline_result_checks_boundary_and_never_sends_report_addresses(self):
        write_dashboard(self.report, [review_run()])
        with sync_playwright() as playwright:
            browser = self.launch(playwright)
            try:
                for width in (1280, 390):
                    with self.subTest(width=width):
                        context = self.new_context(browser, width=width)
                        page = context.new_page()
                        page.goto(self.report.as_uri())
                        self.open_menu(page)
                        expect(page.locator("[data-inline-ai-group]")).to_have_count(22)
                        self.assertEqual(page.locator("[data-inline-ai-group]:checked").count(), 20)
                        extra = page.locator("[data-inline-ai-group]").nth(20)
                        if extra.is_enabled():
                            extra.click()
                        self.assertLessEqual(page.locator("[data-inline-ai-group]:checked").count(), 20)
                        self.assertEqual(page.evaluate("window.__fixtureOpenCalls"), [])
                        self.assertFalse(page.evaluate(
                            "document.documentElement.scrollWidth > window.innerWidth"))
                        popup, request = self.start(page)
                        payload = request["payload"]
                        self.assertEqual(request["operation"], "review")
                        self.assertRegex(payload["reportId"], r"^[0-9a-f]{64}$")
                        self.assertEqual(len(payload["groups"]), 20)
                        self.assertEqual(payload["groups"][0]["id"], "G2")
                        for group in payload["groups"]:
                            self.assertEqual(set(group), {"id", "rule", "records", "statuses"})
                            self.assertEqual(group["rule"], "path_pattern")
                        serialized = json.dumps(payload)
                        for private in ("fixture-secret-host", "private-route", "private-query", "https://"):
                            self.assertNotIn(private, serialized)
                        expect(page.locator("#inlineAiRun")).to_be_disabled()
                        valid = self.response(request)
                        # An unrelated window cannot impersonate the trusted popup.
                        page.evaluate("""message => window.dispatchEvent(new MessageEvent('message', {
                          origin:'https://review.fixture.test', source:window, data:message
                        }))""", valid)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("검토 권장")
                        # Even the correct popup cannot forge another origin.
                        page.evaluate("""message => window.dispatchEvent(new MessageEvent('message', {
                          origin:'https://untrusted.fixture.test', source:window.__fixturePopup, data:message
                        }))""", valid)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("검토 권장")
                        # Correct origin and channel, wrong report: no result may enter the page.
                        wrong = deepcopy(valid)
                        wrong["reportId"] = "f" * 64
                        self.reply(popup, wrong)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("검토 권장")
                        # Arbitrary model text is not an allowed check code.
                        wrong = deepcopy(valid)
                        wrong["result"]["notes"][next(iter(wrong["result"]["notes"]))] = [
                            '<img id="untrusted-model-output" src=x onerror="alert(1)">']
                        self.reply(popup, wrong)
                        expect(page.locator("#untrusted-model-output")).to_have_count(0)
                        expect(page.locator("#inlineAiRun")).to_be_enabled()
                        popup, request = self.start(page)
                        valid = self.response(request)
                        self.reply(popup, valid)
                        expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
                        expect(page.locator("#inlineAiResults")).to_contain_text("high")
                        expect(page.locator("#inlineAiRun")).to_be_enabled()
                        self.assertEqual(len(page.evaluate("window.__fixtureOpenCalls")), 2)
                        context.close()
            finally:
                browser.close()

    def test_valid_result_restores_on_reload_and_stays_with_its_report(self):
        first, second = review_run(groups=2), review_run(generated="2026-12-05T13:00:00Z", groups=2)
        write_dashboard(self.report, [first, second])
        with sync_playwright() as playwright:
            browser = self.launch(playwright)
            context = self.new_context(browser)
            try:
                page = context.new_page()
                page.goto(self.report.as_uri())
                self.open_menu(page)
                popup, request = self.start(page)
                self.reply(popup, self.response(request))
                expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
                page.reload()
                self.open_menu(page)
                expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
                self.assertEqual(page.evaluate("window.__fixtureOpenCalls"), [])
                popup, request = self.start(page)
                page.evaluate("chooseRun(1, 'aiReview')")
                self.reply(popup, self.response(request))
                expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
                page.evaluate("chooseRun(0, 'aiReview')")
                expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
            finally:
                context.close()
                browser.close()

    def test_disabled_storage_and_missing_subtle_still_allow_review(self):
        write_dashboard(self.report, [review_run(groups=1)])
        with sync_playwright() as playwright:
            browser = self.launch(playwright)
            context = self.new_context(browser, width=390, blocked_storage=True)
            context.add_init_script("Object.defineProperty(window.crypto, 'subtle', {value:undefined});")
            try:
                page = context.new_page()
                page.goto(self.report.as_uri())
                self.open_menu(page)
                vectors = ["", "abc", "한국어 검토 묶음", "x" * 55, "x" * 56,
                           "x" * 64, "long report " * 100000]
                actual = page.evaluate("values => values.map(value => inlineAiSha256(new TextEncoder().encode(value)))", vectors)
                self.assertEqual(actual, [hashlib.sha256(value.encode()).hexdigest() for value in vectors])
                popup, request = self.start(page)
                self.reply(popup, self.response(request))
                expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
                self.assertFalse(page.evaluate("document.documentElement.scrollWidth > window.innerWidth"))
            finally:
                context.close()
                browser.close()

    def test_real_private_bridge_requires_approval_and_restores_without_another_model_call(self):
        write_dashboard(self.report, [review_run(groups=2)])
        password = "private bridge fixture password"
        server = make_server("127.0.0.1", 0, password, self.report.parent / "private-store")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        origin = server.public_origin
        def review(payload):
            return self.response({"channel": "fixture", "payload": payload})["result"]
        try:
            with patch("inline_review_service.review_request", side_effect=review) as model:
                with sync_playwright() as playwright:
                    browser = self.launch(playwright)
                    context = browser.new_context(viewport={"width": 390, "height": 850})
                    def route(request):
                        if request.request.url.startswith((origin + "/", "file://")):
                            request.continue_()
                        else:
                            request.abort()
                    context.route("**/*", route)
                    try:
                        page = context.new_page()
                        page.goto(self.report.as_uri())
                        self.open_menu(page)
                        page.locator("#inlineAiService").fill(origin)
                        with page.expect_popup() as opened:
                            page.locator("#inlineAiRun").click()
                        popup = opened.value
                        expect(popup.locator("#password")).to_be_visible()
                        model.assert_not_called()
                        popup.locator("#password").fill(password)
                        popup.locator("#submit").click()
                        expect(popup.locator("#approve")).to_be_visible()
                        model.assert_not_called()
                        popup.locator("#approve").click()
                        expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
                        model.assert_called_once()
                        self.assertNotIn("fixture-secret-host", json.dumps(model.call_args.args[0]))
                        page.evaluate("localStorage.clear()")
                        page.reload()
                        self.open_menu(page)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
                        page.locator("#inlineAiService").fill(origin)
                        with page.expect_popup() as opened:
                            page.locator("#inlineAiRestore").click()
                        restored = opened.value
                        expect(restored.locator("#approve")).to_be_visible()
                        expect(restored.locator("#approve")).to_have_text("저장 결과 불러오기")
                        restored.locator("#approve").click()
                        expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
                        model.assert_called_once()
                    finally:
                        context.close()
                        browser.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
