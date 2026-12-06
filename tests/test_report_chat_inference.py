"""Exercise delegated ChatGPT requests with synthetic report counts only."""

from io import BytesIO
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import report_chat_inference as inference


FACTS = {"intent": "http_5xx", "current": {"http_5xx": 12}, "previous": {"http_5xx": 8}}
TOKEN = "test-token"


def reply(data, content_type="application/json"):
    response = BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode("utf-8"))
    response.headers = {"Content-Type": content_type}
    return response


def stream(*events):
    data = b"".join(b"data: " + json.dumps(event).encode("utf-8") + b"\r\n\r\n" for event in events)
    return reply(data, "text/event-stream; charset=utf-8")


def model_reply(slug="gpt-6.2-sol"):
    return reply({"models": [{"visibility": "hidden", "slug": "hidden-model"},
                             {"visibility": "list", "slug": slug}]})


class InferenceTests(unittest.TestCase):
    def test_retrieves_entitled_model_and_sends_only_validated_counts(self):
        with patch.object(inference, "build_opener") as build:
            opener = build.return_value
            opener.open.side_effect = [model_reply("gpt-example"), stream(
                {"type": "response.output_text.delta", "delta": "이전 실행보다 "},
                {"type": "response.output_text.delta", "delta": "4건 늘었습니다."},
                {"type": "response.completed"},
            )]
            self.assertEqual(inference.ask_chatgpt(TOKEN, FACTS), "이전 실행보다 4건 늘었습니다.")
        proxy, redirects = build.call_args.args
        self.assertEqual(proxy.proxies, {})
        self.assertIsNone(redirects.redirect_request(None, None, 307, "", {}, "https://untrusted.test/"))
        catalog, request = [call.args[0] for call in opener.open.call_args_list]
        self.assertEqual((catalog.get_method(), catalog.full_url), ("GET", "https://api.openai.com/v1/models"))
        self.assertEqual((request.get_method(), request.full_url), ("POST", "https://api.openai.com/v1/responses"))
        for delivered in (catalog, request):
            self.assertEqual(delivered.get_header("Authorization"), "Bearer " + TOKEN)
        payload = json.loads(request.data)
        self.assertEqual(set(payload), {"model", "instructions", "store", "stream", "input"})
        self.assertEqual(payload["model"], "gpt-example")
        self.assertFalse(payload["store"])
        self.assertTrue(payload["stream"])
        message, = payload["input"]
        self.assertEqual(message["role"], "user")
        self.assertEqual(json.loads(message["content"]), FACTS)

    def test_rejects_unexpected_report_data_before_network_access(self):
        with patch.object(inference, "build_opener") as build, self.assertRaises(ValueError):
            inference.ask_chatgpt(TOKEN, {**FACTS, "url": "https://example.test/private"})
        build.assert_not_called()

    def test_reports_incomplete_and_limited_streams_without_partial_answers(self):
        delta = {"type": "response.output_text.delta", "delta": "확인되지 않은 문구"}
        for response, expected in (
            (stream(delta), "완료되기 전에"),
            (stream(delta, {"type": "response.failed", "response": {
                "error": {"code": "subscription_sharing_usage_limit_exceeded"},
            }}), "사용 한도"),
            (stream({"type": "response.output_text.delta", "delta": "X" * 1601},
                    {"type": "response.completed"}), "너무 깁니다"),
            (reply({}), "스트리밍 답변"),
        ):
            with (self.subTest(expected=expected), patch.object(inference, "build_opener") as build,
                  self.assertRaisesRegex(inference.InferenceError, expected) as raised):
                build.return_value.open.side_effect = [model_reply(), response]
                inference.ask_chatgpt(TOKEN, FACTS)
            self.assertNotIn(delta["delta"], str(raised.exception))

    def test_reports_http_error_without_raw_provider_text(self):
        with patch.object(inference, "build_opener") as build, self.assertRaisesRegex(
            inference.InferenceError, "사용 권한"
        ):
            build.return_value.open.side_effect = HTTPError(
                "https://api.openai.com/v1/models", 403, "private-error-text", {}, BytesIO(b"private-body"),
            )
            inference.ask_chatgpt(TOKEN, FACTS)
