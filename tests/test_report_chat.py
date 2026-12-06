"""Run the local report viewer without a live account or target."""

from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock

from report_chat import make_server
from report_chat_auth import SignInError
from report_dashboard import write_dashboard
from test_report_codec import example_run


class ReportChatTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "fixture.html"
        current, previous = example_run(), example_run()
        current["generated"] = "2025-01-10T01:02:00Z"
        current["urls"][0][2] = "503"
        write_dashboard(path, [current, previous])
        self.original = path.read_bytes()
        self.path = path
        self.auth = Mock(connected=False)
        self.auth.begin.return_value = "https://auth.openai.com/api/accounts/authorize?state=fixture"
        self.auth.access_token.return_value = "fixture-provider-secret"
        self.model = Mock(return_value="5xx가 1건 늘었습니다.")
        self.server = make_server(path, auth=self.auth, infer=self.model)
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, payload=None, headers=None):
        with_context = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            with_context.request("GET" if payload is None else "POST", path,
                                 body=None if payload is None else json.dumps(payload), headers=headers or {})
            response = with_context.getresponse()
            return response.status, response.getheaders(), response.read().decode("utf-8")
        finally:
            with_context.close()

    def post(self, operation, payload, overrides=None):
        headers = {"Origin": self.server.origin, "X-Report-Chat": self.server.token,
                   "Content-Type": "application/json"}
        headers.update(overrides or {})
        status, _, body = self.request("/api/report-chat/" + operation, payload, headers)
        return status, json.loads(body)

    def test_view_uses_the_current_template_and_keeps_the_original_report(self):
        self.assertEqual(self.request("/")[0], 404)
        status, headers, html = self.request(self.server.report_path)
        self.assertEqual(status, 200)
        self.assertIn(("Cache-Control", "no-store"), headers)
        self.assertIn("connect-src 'self'", html)
        self.assertIn("script-src 'nonce-", html)
        self.assertIn('id="report-chat-config"', html)
        self.assertNotIn("fixture-provider-secret", html)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_sign_in_and_question_use_only_saved_report_counts(self):
        self.assertEqual(self.post("status", {})[1], {"connected": False})
        status, data = self.post("sign-in", {})
        self.assertEqual(status, 200)
        self.assertEqual(data["authorizationUrl"], self.auth.begin.return_value)
        self.auth.begin.assert_called_once_with(self.server.origin + "/auth/callback")
        self.assertEqual(self.request("/auth/callback?code=fixture&state=fixture")[0], 200)
        self.auth.complete.assert_called_once_with({"code": ["fixture"], "state": ["fixture"]})
        status, result = self.post("ask", {"question": "이전 실행보다 5xx가 늘었어?", "runIndex": 0})
        self.assertEqual(status, 200)
        self.assertEqual(result["answer"], "5xx가 1건 늘었습니다.")
        self.assertGreaterEqual(len(result["sources"]), 2)
        self.model.assert_called_once_with("fixture-provider-secret", {
            "intent": "http_5xx", "current": {"http_5xx": 1}, "previous": {"http_5xx": 0},
        })
        self.assertEqual(self.post("sign-out", {})[1], {"connected": False})
        self.auth.sign_out.assert_called_once_with()

    def test_rejects_cross_origin_and_unknown_questions_without_model_calls(self):
        payload = {"question": "5xx가 몇 건이야?", "runIndex": 0}
        for headers in ({"Origin": "https://elsewhere.example"}, {"X-Report-Chat": "incorrect"},
                        {"Host": "example.invalid"}):
            with self.subTest(headers=headers):
                self.assertEqual(self.post("ask", payload, headers)[0], 403)
        self.assertEqual(self.post("ask", {"question": "오늘 점심 뭐 먹지?", "runIndex": 0})[0], 400)
        self.auth.access_token.side_effect = SignInError("ChatGPT 로그인이 필요합니다.")
        self.assertEqual(self.post("ask", payload)[0], 401)
        self.model.assert_not_called()
