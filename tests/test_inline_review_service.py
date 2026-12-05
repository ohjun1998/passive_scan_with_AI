"""Exercise the private saved-report bridge without a live account or target."""

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import inline_review_service as service
from test_inline_review_protocol import request_data


def reviewed(payload):
    indices = [str(int(group["id"][1:]) - 1) for group in payload["groups"]]
    result = {"version": payload["version"], "model": "gpt-6.2-sol", "effort": "high",
            "notes": {index: ["verify_rule"] for index in indices},
            "priorities": {index: "needs_evidence" for index in indices},
            "totalGroups": len(indices)}
    if payload["version"] == 2:
        result["candidates"] = {str(int(group["id"][1:]) - 1): [sample["id"] for sample in group["samples"]]
                                for group in payload["groups"]}
        result["basis"] = {index: ["route_name"] for index in indices}
    return result


class InlineReviewServiceTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data_dir = Path(temporary.name)
        self.password = "test-only secret passphrase"
        self.start_server()

    def start_server(self, cloud_review=None, *, public_origin=None, report_review_token=None):
        self.server = service.make_server("127.0.0.1", 0, self.password, self.data_dir, public_origin,
                                          cloud_review=cloud_review, report_review_token=report_review_token)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.origin = self.server.public_origin
        self.cookie = None
        status, _, body = self.request("GET", "/connect")
        self.assertEqual(status, 200)
        match = re.search(r'<meta\s+name="review-csrf"\s+content="([^"]+)"', body)
        self.assertIsNotNone(match, body)
        self.csrf = match.group(1)

    def request(self, method, path, data=None, headers=None):
        host, port = self.server.server_address[:2]
        connection = http.client.HTTPConnection(host, port, timeout=5)
        defaults = {"Host": urlsplit(self.origin).netloc}
        if method == "POST":
            defaults.update({"Origin": self.origin, "Content-Type": "application/json",
                             "X-Review-CSRF": getattr(self, "csrf", "")})
        if self.cookie:
            defaults["Cookie"] = self.cookie
        defaults.update(headers or {})
        body = json.dumps(data) if data is not None else None
        try:
            connection.request(method, path, body=body, headers=defaults)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode("utf-8")
        finally:
            connection.close()

    def login(self):
        status, headers, body = self.request("POST", "/api/login", {"password": self.password})
        self.assertEqual(status, 200, body)
        cookie = next(value for name, value in headers.items() if name.lower() == "set-cookie")
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.cookie = cookie.split(";", 1)[0]
        return body

    @patch("inline_review_service.review_request")
    def test_authentication_csrf_origin_and_host_are_all_required(self, model):
        payload = request_data()
        status, _, _ = self.request("POST", "/api/review", payload)
        self.assertEqual(status, 401)
        status, _, _ = self.request("POST", "/api/login", {"password": "incorrect fixture"})
        self.assertEqual(status, 401)
        login_body = self.login()
        self.assertNotIn(self.password, login_body)
        for headers in ({"X-Review-CSRF": ""}, {"Origin": "https://untrusted.example"},
                        {"Host": "untrusted.example"}):
            with self.subTest(headers=headers):
                status, _, _ = self.request("POST", "/api/review", payload, headers=headers)
                self.assertEqual(status, 403)
        status, headers, _ = self.request("GET", "/connect", headers={"Host": "untrusted.example"})
        self.assertEqual(status, 403)
        self.assertNotIn("Access-Control-Allow-Origin", headers)
        model.assert_not_called()

    @patch("inline_review_service.review_request", side_effect=reviewed)
    def test_cached_result_is_bound_to_report_and_selected_groups(self, model):
        self.login()
        payload = request_data()
        status, _, body = self.request("POST", "/api/review", payload)
        self.assertEqual(status, 200, body)
        expected = reviewed(payload)
        self.assertEqual(json.loads(body)["result"], expected)
        for endpoint in ("/api/review", "/api/result"):
            status, _, body = self.request("POST", endpoint, payload)
            self.assertEqual(status, 200, body)
            self.assertEqual(json.loads(body)["result"], expected)
        model.assert_called_once()

        for other in (request_data(report_id="b" * 64), request_data(group_id="G2")):
            status, _, _ = self.request("POST", "/api/result", other)
            self.assertEqual(status, 404)
        model.assert_called_once()
        status, _, body = self.request("POST", "/api/review", request_data(group_id="G2"))
        self.assertEqual(status, 200, body)
        self.assertEqual(model.call_count, 2)
        self.assertNotIn(self.password, body)
        self.assertNotIn("auth.json", body)

    @patch("inline_review_service.review_request", side_effect=reviewed)
    def test_invalid_metadata_is_rejected_without_model_or_result(self, model):
        self.login()
        invalid = request_data()
        invalid["groups"][0]["url"] = "https://private.example/?token=never-send"
        status, _, body = self.request("POST", "/api/review", invalid)
        self.assertEqual(status, 400, body)
        model.assert_not_called()
        self.assertNotIn("never-send", body)
        status, _, _ = self.request("POST", "/api/result", request_data())
        self.assertEqual(status, 404)

    @patch("inline_review_service.review_request")
    def test_only_an_authenticated_valid_url_batch_renews_live_connection(self, model):
        state = self.server.review_state
        expiry = time.time() + 45
        state.nonces[self.csrf] = expiry
        payload = {"version": 3, "reportId": "a" * 64, "records": [
            {"id": "U1", "path": "/api", "parameters": [], "status": "200"},
        ]}
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 401)
        self.assertEqual(state.nonces[self.csrf], expiry)
        self.login()
        self.assertEqual(self.request("POST", "/api/result", {**payload, "records": []})[0], 400)
        self.assertEqual(state.nonces[self.csrf], expiry)
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 404)
        self.assertGreater(state.nonces[self.csrf], expiry)
        expired = time.time() - 1
        state.nonces[self.csrf] = expired
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 403)
        self.assertEqual(state.nonces[self.csrf], expired)
        model.assert_not_called()

    @patch("inline_review_service.review_request", side_effect=reviewed)
    def test_saved_result_survives_service_restart_without_another_model_call(self, model):
        self.login()
        payload = request_data()
        status, _, body = self.request("POST", "/api/review", payload)
        self.assertEqual(status, 200, body)
        self.server.shutdown()
        self.server.server_close()
        self.start_server()
        self.login()
        status, _, body = self.request("POST", "/api/result", payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["result"], reviewed(payload))
        model.assert_called_once()

    @patch("inline_review_service.review_request", side_effect=reviewed)
    def test_url_review_cache_is_separate_from_aggregate_review_and_changed_samples(self, model):
        from copy import deepcopy
        from test_url_inline_review import url_request

        self.login()
        aggregate = request_data(group_id="G7")
        status, _, body = self.request("POST", "/api/review", aggregate)
        self.assertEqual(status, 200, body)
        payload = url_request()
        status, _, body = self.request("POST", "/api/result", payload)
        self.assertEqual(status, 404, body)
        model.assert_called_once()
        status, _, body = self.request("POST", "/api/review", payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(json.loads(body)["result"], reviewed(payload))
        self.assertEqual(model.call_count, 2)
        status, _, body = self.request("POST", "/api/review", payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(model.call_count, 2)

        changed = deepcopy(payload)
        changed["groups"][0]["samples"][0]["path"] = "/api/files/{value}"
        status, _, body = self.request("POST", "/api/result", changed)
        self.assertEqual(status, 404, body)
        self.assertEqual(model.call_count, 2)

    def test_concurrent_review_cannot_start_a_second_subscription_call(self):
        self.login()
        entered, release = threading.Event(), threading.Event()

        def blocked_model(payload):
            entered.set()
            if not release.wait(3):
                raise AssertionError("test did not release the model fixture")
            return reviewed(payload)

        with patch("inline_review_service.review_request", side_effect=blocked_model) as model:
            with ThreadPoolExecutor(max_workers=1) as executor:
                first = executor.submit(self.request, "POST", "/api/review", request_data())
                try:
                    self.assertTrue(entered.wait(2))
                    status, _, body = self.request("POST", "/api/review", request_data(group_id="G2"))
                    self.assertEqual(status, 409, body)
                    model.assert_called_once()
                finally:
                    release.set()
                status, _, body = first.result(timeout=5)
                self.assertEqual(status, 200, body)
            status, _, body = self.request("POST", "/api/review", request_data())
            self.assertEqual(status, 200, body)
            model.assert_called_once()

    def restart_with_cloud(self, cloud):
        self.server.shutdown()
        self.server.server_close()
        self.start_server(cloud)
        self.login()

    @staticmethod
    def cloud_batch():
        return {"version": 3, "reportId": "a" * 64, "records": [
            {"id": "U1", "path": "/api/{value}", "parameters": ["page"], "status": "200"},
        ]}

    @patch("inline_review_service.review_request")
    def test_cloud_batch_resumes_after_restart_and_keeps_cache_separate(self, local_model):
        payload = self.cloud_batch()
        local_result = {"version": 3, "model": "gpt-6.2-sol", "effort": "high", "reviews": {"U1": "check_context"}}
        cloud_result = {"version": 3, "model": "codex-cloud", "effort": "environment", "reviews": {"U1": "obtain_evidence"}}
        local_model.return_value = local_result
        self.login()
        self.assertEqual(json.loads(self.request("POST", "/api/review", payload)[2]), {"result": local_result})

        cloud = Mock(cache_scope="cloud-fixture-1")
        cloud.submit.return_value = "task_e_00000000000000000000000000000001"
        cloud.collect.side_effect = [None, cloud_result]
        self.restart_with_cloud(cloud)
        self.assertNotIn("__REVIEW_ENGINE__", self.request("GET", "/connect")[2])
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 404)
        status, _, body = self.request("POST", "/api/review", payload)
        self.assertEqual((status, json.loads(body)), (202, {"pending": True}))
        cloud.submit.assert_called_once_with(payload["records"])
        cloud.collect.assert_not_called()

        self.restart_with_cloud(cloud)
        self.assertEqual(self.request("POST", "/api/review", payload)[0], 202)
        status, _, body = self.request("POST", "/api/result", payload)
        self.assertEqual((status, json.loads(body)), (200, {"result": cloud_result}))
        self.assertEqual(json.loads(self.request("POST", "/api/review", payload)[2]), {"result": cloud_result})
        cloud.submit.assert_called_once()
        self.assertEqual(cloud.collect.call_count, 2)
        local_model.assert_called_once()

    def test_uncertain_submission_is_not_created_again(self):
        payload = self.cloud_batch()
        cloud = Mock(cache_scope="cloud-uncertain")
        cloud.submit.side_effect = service.CloudReviewError("Cloud 제출 여부를 확인할 수 없습니다.")
        self.restart_with_cloud(cloud)
        self.assertEqual(self.request("POST", "/api/review", payload)[0], 502)
        self.restart_with_cloud(cloud)
        for endpoint in ("/api/review", "/api/result"):
            status, _, body = self.request("POST", endpoint, payload)
            self.assertEqual(status, 502)
            self.assertIn("제출 여부", body)
        cloud.submit.assert_called_once()
        cloud.collect.assert_not_called()

    def test_confirmed_rejections_and_terminal_failures_can_be_retried_explicitly(self):
        payload = self.cloud_batch()
        cloud = Mock(cache_scope="cloud-retry")
        cloud.submit.side_effect = [service.CloudSubmissionRejected("Cloud 로그인 연결이 필요합니다."),
                                    "task_e_first", "task_e_retry"]
        cloud.collect.side_effect = [service.CloudReviewError("Cloud 조회 실패"),
                                     service.CloudTaskFailed("Cloud 작업 실패")]
        self.restart_with_cloud(cloud)
        self.assertEqual(self.request("POST", "/api/review", payload)[0], 502)
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 404)
        self.assertEqual(self.request("POST", "/api/review", payload)[0], 202)
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 502)
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 502)
        self.assertEqual(self.request("POST", "/api/result", payload)[0], 404)
        self.assertEqual(self.request("POST", "/api/review", payload)[0], 202)
        self.assertEqual(cloud.submit.call_count, 3)
        self.assertEqual(cloud.collect.call_count, 2)

    @staticmethod
    def report_quality_data():
        return {"metrics": {"totalUrls": 3, "observedUrls": 2, "missingStatus": 1,
                            "duplicateUrls": 0, "clientErrors": 0, "serverErrors": 0}}

    def restart_for_report_quality(self, cloud, token):
        self.server.shutdown()
        self.server.server_close()
        # The loopback HTTP server represents the handler behind the HTTPS proxy.
        self.start_server(cloud, public_origin="https://review.example.test", report_review_token=token)

    def test_report_quality_requires_its_own_https_service_credentials(self):
        path = "/api/report-quality"
        payload = self.report_quality_data()
        token = "fixture-report-quality-token-0123456789"
        self.assertEqual(self.request("POST", path, payload)[0], 404)
        cloud = Mock(cache_scope="cloud-report-quality")
        with self.assertRaises(service.ServiceError):
            service.make_server("127.0.0.1", 0, self.password, self.data_dir,
                                cloud_review=cloud, report_review_token=token)
        with self.assertRaises(service.ServiceError):
            service.make_server("127.0.0.1", 0, self.password, self.data_dir, "https://review.example.test",
                                cloud_review=cloud, report_review_token="짧은 토큰")
        self.restart_for_report_quality(cloud, token)
        self.login()
        self.assertEqual(self.request("POST", path, payload)[0], 401)
        self.cookie = None
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(self.request("POST", "/api/review", self.cloud_batch(), headers)[0], 401)
        self.assertEqual(self.request("POST", path, payload, {**headers, "Host": "elsewhere.example"})[0], 403)
        status, _, body = self.request("POST", path, payload, {"Authorization": "Bearer invalid-ü"})
        self.assertEqual(status, 401)
        self.assertNotIn("invalid-ü", body)
        for unsupported in ({**payload, "url": "https://private.example"},
                            {"metrics": {**payload["metrics"], "totalUrls": "3"}}):
            self.assertEqual(self.request("POST", path, unsupported, headers)[0], 400)
        self.assertEqual(self.request("POST", path, {"metrics": "a" * 2048}, headers)[0], 413)
        cloud.submit_summary.assert_not_called()
        cloud.submit.assert_not_called()

    def test_report_quality_accepts_only_aggregate_metrics_and_reuses_cloud_work(self):
        token = "fixture-report-quality-token-0123456789"
        cloud = Mock(cache_scope="cloud-report-quality")
        cloud.submit_summary.return_value = "task_e_summary"
        expected = {"checks": ["missing_status"]}
        cloud.collect_summary.side_effect = [None, expected]
        self.restart_for_report_quality(cloud, token)
        path = "/api/report-quality"
        headers = {"Authorization": f"Bearer {token}", "Origin": "", "X-Review-CSRF": ""}
        payload = self.report_quality_data()
        for _ in range(2):
            status, _, body = self.request("POST", path, payload, headers)
            self.assertEqual((status, json.loads(body)), (202, {"pending": True}))
        self.restart_for_report_quality(cloud, token)
        for _ in range(2):
            status, _, body = self.request("POST", path, payload, headers)
            self.assertEqual((status, json.loads(body)), (200, {"result": expected}))
            self.assertNotIn(token, body)
        cloud.submit_summary.assert_called_once_with(payload["metrics"])
        self.assertEqual(cloud.collect_summary.call_count, 2)
        cloud.collect_summary.assert_called_with("task_e_summary", payload["metrics"])
        cloud.submit.assert_not_called()
