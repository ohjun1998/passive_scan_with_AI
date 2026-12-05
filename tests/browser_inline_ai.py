"""Exercise report-only AI review using an isolated popup, never a live model."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch

from playwright.sync_api import expect, sync_playwright

from report_dashboard import write_dashboard
from test_report_codec import example_run
from inline_review_service import SubscriptionError, make_server
from url_review_privacy import sanitize_sample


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
                 f"https://host-{number}.fixture-secret-host.test/api/users/{1000 + number}/orders?accountId=private-account-{number}&token=private-query-{number}"]
                for number in range(groups))
    run["extra"] = [{"title": "검토 후보", "headers": ["No", "근거", "상태", "대상 URL"],
                     "rows": rows}]
    return run


def url_review_run(total, *, matches=0, excluded=False):
    run = review_run(generated=f"2026-12-05T12:{total % 60:02}:00Z", groups=0)
    template = run["urls"][0]
    host = "fixture-private-host.test"
    addresses = [f"https://{host}/dashboard/{number}?token=fixture-private-token-{number}"
                 for number in range(total)]
    run["urls"] = [[url, host, "201" if number < matches else "200", *template[3:]]
                   for number, url in enumerate(addresses)]
    run["urls"].append(list(run["urls"][0]))
    reason_rows = [[number + 1, "[High-Value]", "200", url]
                   for number, url in enumerate(addresses[:matches])]
    reason_rows.append([matches + 1, "[Path]", "200", addresses[-1]])
    if excluded:
        reason_rows.append([matches + 2, "[Warning]", "200", addresses[0]])
    run["extra"][0]["rows"] = reason_rows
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

    def open_menu(self, page, *, legacy=True):
        page.locator("#openMenu").click()
        navigation = page.locator("#navigation")
        direct = navigation.get_by_role("button", name="AI 검토", exact=True)
        if direct.count():
            direct.click()
        else:
            navigation.get_by_role("button", name="검토함", exact=True).click()
            page.locator('#sectionNavigation [data-view="aiReview"]').click()
        expect(page.locator("html")).to_have_attribute("data-screen", "aiReview")
        if legacy:
            toggle = page.locator("#inlineAiLegacy")
            if page.locator("#inlineAiStatus").is_hidden():
                toggle.click()
            expect(page.locator("#inlineAiStatus")).to_be_visible()
        else:
            expect(page.locator("#inlineAiV3Status")).to_be_visible()

    def start(self, page):
        page.locator("#inlineAiService").fill(ORIGIN)
        page.locator("#inlineAiUrlConsent").check()
        with page.expect_popup() as opened:
            page.locator("#inlineAiRun").click()
        popup = opened.value
        popup.wait_for_function("window.received?.type === 'passive-ai-request'")
        return popup, popup.evaluate("window.received")

    @staticmethod
    def response(request):
        indices = [str(int(group["id"][1:]) - 1) for group in request["payload"]["groups"]]
        candidates = {str(int(group["id"][1:]) - 1): [sample["id"] for sample in group["samples"][:1]]
                      for group in request["payload"]["groups"]}
        return {"type": "passive-ai-result", "channel": request["channel"],
                "reportId": request["payload"]["reportId"], "result": {
                    "version": 2, "model": "gpt-6.2-sol", "effort": "high",
                    "notes": {index: ["verify_rule"] for index in indices},
                    "priorities": {index: "review_first" for index in indices},
                    "candidates": candidates,
                    "basis": {index: ["route_name", "parameter_names"] for index in indices},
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
                        expect(page.locator("#inlineAiRun")).to_be_disabled()
                        expect(page.locator("#inlineAiUrlConsent")).not_to_be_checked()
                        page.locator("#inlineAiUrlConsent").check()
                        first_choice = page.locator("[data-inline-ai-group]").first
                        first_choice.uncheck()
                        expect(page.locator("#inlineAiUrlConsent")).not_to_be_checked()
                        expect(page.locator("#inlineAiRun")).to_be_disabled()
                        page.locator("[data-inline-ai-group]").first.check()
                        popup, request = self.start(page)
                        payload = request["payload"]
                        self.assertEqual(request["operation"], "review")
                        self.assertEqual(payload["version"], 2)
                        self.assertRegex(payload["reportId"], r"^[0-9a-f]{64}$")
                        self.assertEqual(len(payload["groups"]), 20)
                        self.assertEqual(payload["groups"][0]["id"], "G2")
                        for group in payload["groups"]:
                            self.assertEqual(set(group), {"id", "rule", "records", "statuses", "samples"})
                            self.assertEqual(group["rule"], "path_pattern")
                            self.assertEqual(len(group["samples"]), 1)
                            sample = group["samples"][0]
                            self.assertEqual(sample["path"], "/api/users/{value}/orders")
                            self.assertEqual(set(sample["parameters"]), {"accountId", "token"})
                            self.assertRegex(sample["id"], r"^U[1-9][0-9]*$")
                        self.assertEqual(json.loads(page.locator("#inlineAiPayloadPreview").text_content()), payload)
                        serialized = json.dumps(payload)
                        for private in ("fixture-secret-host", "private-account", "private-query", "1000", "https://", "REDACTED-"):
                            self.assertNotIn(private, serialized)
                        expect(page.locator("#inlineAiRun")).to_be_disabled()
                        valid = self.response(request)
                        # An unrelated window cannot impersonate the trusted popup.
                        page.evaluate("""message => window.dispatchEvent(new MessageEvent('message', {
                          origin:'https://review.fixture.test', source:window, data:message
                        }))""", valid)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
                        # Even the correct popup cannot forge another origin.
                        page.evaluate("""message => window.dispatchEvent(new MessageEvent('message', {
                          origin:'https://untrusted.fixture.test', source:window.__fixturePopup, data:message
                        }))""", valid)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
                        # Correct origin and channel, wrong report: no result may enter the page.
                        wrong = deepcopy(valid)
                        wrong["reportId"] = "f" * 64
                        self.reply(popup, wrong)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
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
                        selected = page.locator('#inlineAiResults [data-inline-ai-url="U2"]')
                        expect(selected).to_have_count(1)
                        selected.click()
                        expect(page.get_by_role("dialog")).to_contain_text("host-0.fixture-secret-host.test")
                        expect(page.get_by_role("dialog")).to_contain_text("/api/users/1000/orders")
                        page.keyboard.press("Escape")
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
                expect(page.locator("#inlineAiUrlConsent")).not_to_be_checked()
                expect(page.locator("#inlineAiRun")).to_be_disabled()
                self.assertEqual(page.evaluate("window.__fixtureOpenCalls"), [])
                popup, request = self.start(page)
                page.evaluate("chooseRun(1, 'aiReview')")
                page.locator("#inlineAiLegacy").click()
                self.reply(popup, self.response(request))
                expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
                page.evaluate("chooseRun(0, 'aiReview')")
                expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
            finally:
                context.close()
                browser.close()

    def test_only_bound_samples_and_allowlisted_reasons_can_become_candidates(self):
        write_dashboard(self.report, [review_run(groups=2)])
        with sync_playwright() as playwright:
            browser = self.launch(playwright)
            context = self.new_context(browser)
            try:
                page = context.new_page()
                page.goto(self.report.as_uri())
                self.open_menu(page)
                for corruption in ("foreign_sample", "cross_group", "freeform_basis", "legacy_result"):
                    with self.subTest(corruption=corruption):
                        popup, request = self.start(page)
                        invalid = self.response(request)
                        result = invalid["result"]
                        key = next(iter(result["candidates"]))
                        if corruption == "foreign_sample":
                            result["candidates"][key] = ["U999999"]
                        elif corruption == "cross_group":
                            foreign = request["payload"]["groups"][1]["samples"][0]["id"]
                            result["candidates"][key] = [foreign]
                        elif corruption == "freeform_basis":
                            result["basis"][key] = ["<script>not a reason</script>"]
                        else:
                            result["version"] = 1
                            del result["candidates"]
                            del result["basis"]
                        self.reply(popup, invalid)
                        expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
                        expect(page.locator("#inlineAiRun")).to_be_enabled()
                        popup.close()
                popup, request = self.start(page)
                self.reply(popup, self.response(request))
                expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
            finally:
                context.close()
                browser.close()

    def test_browser_sanitizer_matches_service_privacy_boundary(self):
        write_dashboard(self.report, [review_run(groups=1)])
        urls = [
            "https://private.example/api/users/123/profile?accountId=private-value&token=never-send#fragment-secret",
            "https://private.example/api/users/admin/orders?filter[name]=private-name&page=2",
            "https://private.example/auth/token/admin?api_key=raw-secret",
            "https://private.example/admin/export.csv?account_id=private-value&format=secret",
            "https://private.example/api/files/%252Fprivate%252Fdownload?path=%2Fsecret&john@example.com=private-value",
            "https://private.example/api/customers/%E9%87%91%E5%90%89%E7%AB%A5?email=private-email@example.com",
            "https://private.example/reset-password/login;sessionid=secret?redirect_uri=https%3A%2F%2Fprivate.example",
            "https://private.example/.git/config?secret_token_abcdef0123456789=never-send",
            "https://private.example/api/%25252566iles?%25252574oken=secret",
            "https://private.example/api/forbidden%2Fprivate%2Fsecret?query=private-value",
            "https://private.example/resetPassword/admin?code=never-send",
            "https://private.example/reset_password/admin?code=never-send",
            "https://private.example/accessToken/profile?code=never-send",
            "https://private.example/api/../admin?query=private-value",
            "https://private.example/api/%2e%2e/admin?query=private-value",
            "https://name:private-password@private.example/api/config?%ZZ=never-send",
            "https://private.example/api\\users?query=private-value",
            "http://private.example:invalid/api?query=private-value",
            "javascript:alert(1)",
        ]
        with sync_playwright() as playwright:
            browser = self.launch(playwright)
            context = self.new_context(browser)
            try:
                page = context.new_page()
                page.goto(self.report.as_uri())
                actual = page.evaluate("values => values.map((url,index) => inlineAiSanitizeSample(url,'U'+(index+1),'200'))", urls)
                expected = [sanitize_sample(url, f"U{index + 1}", "200") for index, url in enumerate(urls)]
                self.assertEqual(actual, expected)
                serialized = json.dumps(actual)
                for private in ("private.example", "private-value", "private-name", "raw-secret", "fragment-secret",
                                "private-email", "private-password", "never-send", "abcdef0123456789"):
                    self.assertNotIn(private, serialized)
            finally:
                context.close()
                browser.close()

    def test_samples_are_distinct_bounded_and_legacy_cache_is_not_url_review(self):
        run = review_run(groups=1)
        run["extra"][0]["rows"].extend([
            [3, "[Path]", "200", "https://host-0.fixture-secret-host.test/api/users/2000/orders?accountId=other&token=other"],
            [4, "[Path]", "200", "https://host-0.fixture-secret-host.test/admin/export.csv?format=csv"],
            [5, "[Path]", "200", "https://host-0.fixture-secret-host.test/api/files/download?filename=private-file"],
            [6, "[Path]", "200", "https://host-0.fixture-secret-host.test/login?redirect_uri=private-return"],
        ])
        write_dashboard(self.report, [run])
        with sync_playwright() as playwright:
            browser = self.launch(playwright)
            context = self.new_context(browser)
            try:
                page = context.new_page()
                page.goto(self.report.as_uri())
                self.open_menu(page)
                page.wait_for_function("inlineAiState().reportId.length === 64")
                page.evaluate("""() => {
                  const old={version:1,model:'gpt-6.2-sol',effort:'high',totalGroups:1,
                    notes:{'1':['verify_rule']},priorities:{'1':'review_first'}};
                  const entry=JSON.stringify({ids:[1],result:old}),id=inlineAiState().reportId;
                  localStorage.setItem('passive-ai-result-'+id,entry);
                  localStorage.setItem('passive-ai-url-result-v2-'+id,entry);
                }""")
                page.reload()
                self.open_menu(page)
                expect(page.locator("#inlineAiResults")).not_to_contain_text("gpt-6.2-sol")
                popup, request = self.start(page)
                [group] = request["payload"]["groups"]
                self.assertEqual(group["records"], 5)
                self.assertEqual([sample["id"] for sample in group["samples"]], ["U2", "U4", "U5"])
                self.assertEqual(len(group["samples"]), 3)
                self.assertEqual(json.loads(page.locator("#inlineAiPayloadPreview").text_content()), request["payload"])
                self.reply(popup, self.response(request))
                expect(page.locator("#inlineAiResults")).to_contain_text("gpt-6.2-sol")
                self.assertEqual(page.locator("#inlineAiResults [data-inline-ai-url]").count(), 1)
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
                        page.locator("#inlineAiUrlConsent").check()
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
                        page.locator("#inlineAiUrlConsent").check()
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

    def test_all_and_keyword_threshold_batches_and_partial_restore(self):
        write_dashboard(self.report, [url_review_run(999), url_review_run(1000, matches=62, excluded=True)])
        password = "private bridge threshold fixture password"
        server = make_server("127.0.0.1", 0, password, self.report.parent / "private-threshold-store")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = server.public_origin
        captured = []
        failed = False

        def model_response(payload):
            nonlocal failed
            self.assertEqual(payload["version"], 3)
            self.assertNotIn("fixture-private", json.dumps(payload))
            records = payload["records"]
            captured.append(records)
            if len(records) == 1 and not failed:
                failed = True
                raise SubscriptionError("fixture temporary model failure")
            return {"version": 3, "model": "gpt-6.2-sol", "effort": "high",
                    "reviews": {record["id"]: "check_context" for record in records}}

        with patch("inline_review_service.review_request", side_effect=model_response) as model:
            with sync_playwright() as playwright:
                browser = self.launch(playwright)
                context = browser.new_context()

                def route(request):
                    if request.request.url.startswith((origin + "/", "file://")):
                        request.continue_()
                    else:
                        request.abort()

                context.route("**/*", route)
                page = context.new_page()
                page.goto(self.report.as_uri())
                self.open_menu(page, legacy=False)

                def connect(button="Run"):
                    page.locator("#inlineAiV3Service").fill(origin)
                    page.locator("#inlineAiV3Consent").check()
                    with page.expect_popup() as opened:
                        page.locator(f"#inlineAiV3{button}").click()
                    return opened.value

                popup = connect()
                popup.locator("#password").fill(password)
                popup.locator("#submit").click()
                expect(popup.locator("#summary")).to_contain_text(re.compile(r"999개.*17배치"))
                model.assert_not_called()
                popup.locator("#approve").click()
                expect(popup.locator("#status")).to_contain_text("결과를 전달했습니다")
                self.assertEqual([len(records) for records in captured], [60] * 16 + [39])
                self.assertEqual(len({record["id"] for records in captured for record in records}), 999)
                expect(page.locator("#inlineAiV3Completed")).to_have_text("999")
                popup.close()

                page.evaluate("chooseRun(1, 'aiReview')")
                expect(page.locator("#inlineAiV3Total")).to_have_text(re.compile(r"1[,.\s]?000"))
                expect(page.locator("#inlineAiV3Excluded")).to_have_text("1")
                popup = connect()
                expect(popup.locator("#summary")).to_contain_text(re.compile(r"61개.*2배치"))
                popup.locator("#approve").click()
                expect(popup.locator("#status")).to_contain_text("ChatGPT 검토를 완료하지 못했습니다")
                self.assertEqual([len(records) for records in captured[17:]], [60, 1])
                self.assertEqual({record["status"] for records in captured[17:] for record in records}, {"201"})
                self.assertEqual(model.call_count, 19)
                popup.close()

                popup = connect("Restore")
                popup.locator("#approve").click()
                expect(popup.locator("#status")).to_contain_text("결과가 없는 배치 1개")
                expect(page.locator("#inlineAiV3Completed")).to_have_text("60")
                self.assertEqual(model.call_count, 19)
                popup.close()

                popup = connect()
                popup.locator("#approve").click()
                expect(popup.locator("#status")).to_contain_text("결과를 전달했습니다")
                self.assertEqual([len(records) for records in captured[17:]], [60, 1, 1])
                expect(page.locator("#inlineAiV3Completed")).to_have_text("61")
                context.close()
                browser.close()

    def test_cloud_batch_is_submitted_once_then_polled_and_displayed_in_the_same_report(self):
        write_dashboard(self.report, [url_review_run(3)])
        password = "private cloud bridge fixture password"
        cloud = Mock(cache_scope="browser-cloud-fixture")
        cloud.submit.return_value = "task_e_00000000000000000000000000000001"
        result = {"version": 3, "model": "codex-cloud", "effort": "environment",
                  "reviews": {f"U{i}": "check_context" for i in range(1, 4)}}
        cloud.collect.side_effect = [None, result]
        server = make_server("127.0.0.1", 0, password, self.report.parent / "private-cloud-store",
                             cloud_review=cloud)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        origin = server.public_origin
        with sync_playwright() as playwright:
            browser = self.launch(playwright)
            context = browser.new_context()

            def route(request):
                if request.request.url.startswith((origin + "/", "file://")):
                    request.continue_()
                else:
                    request.abort()

            context.route("**/*", route)
            page = context.new_page()
            page.goto(self.report.as_uri())
            self.open_menu(page, legacy=False)
            page.locator("#inlineAiV3Service").fill(origin)
            page.locator("#inlineAiV3Consent").check()
            with page.expect_popup() as opened:
                page.locator("#inlineAiV3Run").click()
            popup = opened.value
            popup.locator("#password").fill(password)
            popup.locator("#submit").click()
            expect(popup.locator("#approve")).to_have_text("Codex Cloud 검토 실행")
            expect(page.locator("#inlineAiV3Provider")).to_have_text("Codex Cloud")
            cloud.submit.assert_not_called()
            popup.locator("#approve").click()
            expect(page.locator("#inlineAiV3Status")).to_contain_text("Codex Cloud 결과")
            expect(page.locator("#inlineAiV3Completed")).to_have_text("3", timeout=15000)
            expect(page.locator("#inlineAiV3ResultProvider")).to_have_text("Codex Cloud")
            cloud.submit.assert_called_once()
            self.assertEqual(cloud.collect.call_count, 2)
            self.assertNotIn("fixture-private", json.dumps(cloud.submit.call_args.args[0]))
            context.close()
            browser.close()
