"""The Actions service exposes only token-authenticated aggregate reviews."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock
from urllib.parse import urlsplit

import inline_review_service as service


ORIGIN = "https://review.example.test"
TOKEN = "fixture-report-quality-token-0123456789"
METRICS = {"totalUrls": 3, "observedUrls": 2, "missingStatus": 1,
           "duplicateUrls": 0, "clientErrors": 0, "serverErrors": 0}
RESULT = {"checks": ["missing_status"]}


class InlineReviewServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.cloud = Mock(cache_scope="cloud-report-quality")
        self.cloud.submit_summary.return_value = "task_e_summary"
        self.cloud.collect_summary.return_value = RESULT
        self.start_server()

    def start_server(self):
        # Loopback HTTP represents the connection behind the HTTPS reverse proxy.
        self.server = service.make_server("127.0.0.1", 0, self.data_dir, ORIGIN,
                                          cloud_review=self.cloud, report_review_token=TOKEN)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def restart_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.start_server()

    def request(self, method, path, data=None, headers=None):
        host, port = self.server.server_address[:2]
        connection = http.client.HTTPConnection(host, port, timeout=5)
        defaults = {"Host": urlsplit(ORIGIN).netloc}
        if method == "POST":
            defaults.update({"Content-Type": "application/json", "Authorization": f"Bearer {TOKEN}"})
        defaults.update(headers or {})
        body = json.dumps(data) if data is not None else None
        try:
            connection.request(method, path, body=body, headers=defaults)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode("utf-8")
        finally:
            connection.close()

    def review(self, data=None, headers=None):
        status, _, response = self.request(
            "POST", service.REPORT_QUALITY_PATH, {"metrics": METRICS} if data is None else data, headers)
        return status, json.loads(response)

    def test_service_requires_https_cloud_and_a_dedicated_token(self):
        for origin, cloud, token in (
                ("http://localhost:8765", self.cloud, TOKEN), (ORIGIN, None, TOKEN),
                (ORIGIN, self.cloud, ""), (ORIGIN, self.cloud, "짧은 토큰")):
            with self.subTest(origin=origin, token_valid=token == TOKEN), self.assertRaises(service.ServiceError):
                service.make_server("127.0.0.1", 0, self.data_dir, origin,
                                    cloud_review=cloud, report_review_token=token)

    def test_retired_browser_routes_cannot_run_or_restore_a_review(self):
        for method, path in (
                ("GET", "/connect"), ("GET", "/api/session"), ("POST", "/api/login"),
                ("POST", "/api/review"), ("POST", "/api/result"), ("GET", service.REPORT_QUALITY_PATH)):
            with self.subTest(method=method, path=path):
                status, headers, body = self.request(method, path, {"metrics": METRICS} if method == "POST" else None)
                self.assertEqual(status, 404, body)
                self.assertNotIn("Set-Cookie", headers)
        self.cloud.submit_summary.assert_not_called()
        self.cloud.collect_summary.assert_not_called()

    def test_only_authenticated_numeric_aggregate_payloads_reach_cloud(self):
        self.assertEqual(self.review(headers={"Authorization": ""})[0], 401)
        status, body = self.review(headers={"Authorization": "Bearer invalid-ü"})
        self.assertEqual(status, 401)
        self.assertNotIn("invalid-ü", str(body))
        self.assertEqual(self.review(headers={"Host": "elsewhere.example"})[0], 403)
        self.assertEqual(self.review(headers={"Content-Type": "text/plain"})[0], 415)
        for payload, expected in (
                ({"metrics": METRICS, "url": "https://private.example"}, 400),
                ({"metrics": {**METRICS, "totalUrls": "3"}}, 400),
                ({"metrics": {**METRICS, "serverErrors": True}}, 400),
                ({"metrics": "a" * 2048}, 413)):
            self.assertEqual(self.review(payload)[0], expected)
        self.cloud.submit_summary.assert_not_called()

    def test_report_quality_reuses_pending_and_completed_cloud_work_after_restart(self):
        self.cloud.collect_summary.side_effect = [None, RESULT]
        for _ in range(2):
            self.assertEqual(self.review(), (202, {"pending": True}))
        self.restart_server()
        for _ in range(2):
            status, body = self.review()
            self.assertEqual((status, body), (200, {"result": RESULT}))
            self.assertNotIn(TOKEN, str(body))
        self.cloud.submit_summary.assert_called_once_with(METRICS)
        self.assertEqual(self.cloud.collect_summary.call_count, 2)
        self.cloud.collect_summary.assert_called_with("task_e_summary", METRICS)

    def test_server_reuses_only_identical_metrics(self):
        self.assertEqual(self.review()[0], 202)
        self.assertEqual(self.review()[0], 200)
        changed = {**METRICS, "clientErrors": 1}
        self.assertEqual(self.review({"metrics": changed})[0], 202)
        self.cloud.submit_summary.assert_called_with(changed)
        self.assertEqual(self.cloud.submit_summary.call_count, 2)

    def test_unknown_submission_is_never_repeated_after_restart(self):
        self.cloud.submit_summary.side_effect = service.CloudReviewError("unexpected task response")
        self.assertEqual(self.review()[0], 502)
        self.restart_server()
        status, body = self.review()
        self.assertEqual(status, 502)
        self.assertNotIn("unexpected task response", str(body))
        self.cloud.submit_summary.assert_called_once_with(METRICS)
        self.cloud.collect_summary.assert_not_called()

    def test_confirmed_rejection_and_terminal_failure_leave_the_batch_retryable(self):
        self.cloud.submit_summary.side_effect = [service.CloudSubmissionRejected("test"), "task_e_one", "task_e_two"]
        self.cloud.collect_summary.side_effect = service.CloudTaskFailed("test")
        self.assertEqual(self.review()[0], 502)
        self.assertEqual(self.review()[0], 202)
        self.assertEqual(self.review()[0], 502)
        self.assertEqual(self.review()[0], 202)
        self.assertEqual(self.cloud.submit_summary.call_count, 3)

    def test_concurrent_requests_cannot_run_multiple_cloud_commands(self):
        entered, release = threading.Event(), threading.Event()

        def blocked_submit(metrics):
            self.assertEqual(metrics, METRICS)
            entered.set()
            if not release.wait(3):
                raise AssertionError("test did not release the model fixture")
            return "task_e_summary"

        self.cloud.submit_summary.side_effect = blocked_submit
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(self.review)
            try:
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.review({"metrics": {**METRICS, "clientErrors": 1}}), (202, {"pending": True}))
                self.cloud.submit_summary.assert_called_once()
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5), (202, {"pending": True}))
        self.assertEqual(self.review(), (200, {"result": RESULT}))
        self.cloud.submit_summary.assert_called_once()
