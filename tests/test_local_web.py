import json
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.parse import quote

from local_web import ReportServer


class LocalWebTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server = ReportServer(0, self.root / "saved")
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        client = HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            client.request(method, path, body, headers or {})
            response = client.getresponse()
            return response.status, response.read(), dict(response.headers)
        finally:
            client.close()

    def state(self):
        code, data, _ = self.request("GET", "/api/state", headers={"X-Local-Session": self.server.token})
        self.assertEqual(code, 200)
        return json.loads(data)

    def submit(self, options, body=b""):
        return self.request("POST", "/api/run", body, {
            "Origin": self.server.origin, "X-Local-Session": self.server.token,
            "X-Run-Options": quote(json.dumps(options))})[0]

    def finish(self):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            state = self.state()
            if state["job"]["phase"] in ("done", "partial", "unavailable", "remote_unknown", "error"):
                return state
            time.sleep(.015)
        self.fail("report worker timed out")

    def test_real_file_upload_and_history(self):
        code, html, _ = self.request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(self.server.token.encode(), html)
        body = b'{"log":{"entries":[{"request":{"url":"https://docs.example/guide"},"response":{"status":200}}]}}'
        self.assertEqual(self.submit({"name": "교본.har"}, body), 202)
        state = self.finish()
        self.assertEqual(state["job"]["phase"], "done", state)
        url = state["history"][0]["url"]
        self.assertEqual(url, state["job"]["url"])
        code, report, headers = self.request("GET", url)
        self.assertEqual(code, 200)
        self.assertIn(b"https://docs.example/guide", report)
        self.assertIn("sandbox allow-scripts", headers["Content-Security-Policy"])
        self.assertEqual(self.request("GET", url.rsplit("/", 1)[0]+"/recon_history.db")[0], 404)
        self.assertEqual(self.request("GET", url.replace("/results/", "/results/not-"))[0], 404)
        self.assertEqual(len(list(self.server.output.iterdir())), 1)

    def test_rejects_other_origins_and_paths(self):
        self.assertEqual(self.request("GET", "/", headers={"Host": "other.example"})[0], 403)
        self.assertEqual(self.request("GET", "/api/state")[0], 403)
        self.assertEqual(self.request("POST", "/api/run", b"", {"X-Local-Session": self.server.token,
                                                                 "Origin": "https://other.example"})[0], 403)
        self.assertEqual(self.submit({"name":"input.exe"}, b"x"), 400)
        self.assertEqual(self.submit({"directory":"relative/path"}), 400)
        self.assertEqual(self.submit({"directory":"//other.example/path"}), 400)

    def test_dispatch_uses_exact_target_and_links_to_its_run(self):
        with patch("actions_run.credential", return_value="test-only"), patch("actions_run.api", side_effect=[
            {"workflow_run_id": 123}, {"status": "completed", "conclusion": "success"}]) as api:
            self.assertEqual(self.submit({"domain": "HTTPS://Docs.Example/", "runner": "actions"}), 202)
            job = self.finish()["job"]
        self.assertEqual(api.call_args_list[0].args, ("/workflows/passive_recon.yml/dispatches", "test-only",
            {"ref":"main","inputs":{"target_domain":"docs.example","mode":"collect","screenshots":False}}))
        self.assertEqual(api.call_args_list[1].args, ("/runs/123", "test-only"))
        self.assertEqual(job["phase"], "done")
        self.assertTrue(job["remote_url"].endswith("/actions/runs/123"))
        self.assertNotIn("test-only", json.dumps(job))

    def test_dispatch_ambiguous_response_and_credentials(self):
        with patch("actions_run.credential", return_value="test-only"), patch(
            "actions_run.api", side_effect=ConnectionError()) as api:
            self.assertEqual(self.submit({"domain":"docs.example","runner":"actions"}), 202)
            self.assertEqual(self.finish()["job"]["phase"], "remote_unknown")
            self.assertEqual(api.call_count, 1)
        with patch("actions_run.credential", side_effect=ValueError("GitHub 로그인 필요")):
            self.assertEqual(self.submit({"domain":"docs.example","runner":"actions"}), 202)
            self.assertEqual(self.finish()["job"]["phase"], "error")
        self.assertEqual(self.submit({"domain":"*.docs.example","runner":"actions"}), 400)

    def test_domain_scan_through_to_html(self):
        fixture = [
            [{"id": 12, "common_name": "docs.example", "issuer_name": "Example CA"}],
            {"archived_snapshots":{"closest":{"available":True,"timestamp":"20261102000000","status":"200",
                                               "url":"https://web.archive.org/web/20261102000000/https://docs.example/"}}}
        ]
        with patch("public_scan.request_json", side_effect=fixture) as provider:
            self.assertEqual(self.submit({"domain": "docs.example"}), 202)
            state = self.finish()
        self.assertEqual(state["job"]["phase"], "done", state)
        endpoints = [call.args[0] for call in provider.call_args_list]
        self.assertEqual(endpoints, ["https://crt.sh/", "https://archive.org/wayback/available"])
        self.assertIn("docs.example", state["history"][0]["kind"])
        http_status, report, _ = self.request("GET", state["job"]["url"])
        self.assertEqual(http_status, 200)
        self.assertIn(b"Example CA", report)
        self.assertIn(b"NotProbed", report)
        self.assertEqual(self.submit({"domain": "*.docs.example"}), 400)

    def test_provider_failures_preserve_report(self):
        for responses, phase in [([OSError(), {"archived_snapshots":{}}], "partial"),
                                 ([OSError(), OSError()], "unavailable")]:
            with patch("public_scan.request_json", side_effect=responses):
                self.assertEqual(self.submit({"domain":"docs.example"}), 202)
                state = self.finish()
                self.assertEqual(state["job"]["phase"], phase)
                self.assertEqual(self.request("GET", state["job"]["url"])[0], 200)

    def test_bad_input_then_retry(self):
        self.assertEqual(self.submit({"name":"bad.har"}, b"{}"), 202)
        self.assertEqual(self.finish()["job"]["phase"], "error")
        self.assertEqual(self.submit({"name":"ok.har"}, b'{"log":{"entries":[]}}'), 202)
        self.assertEqual(self.finish()["job"]["phase"], "done")

    def test_saved_folder_and_concurrent_click(self):
        folder = self.root / "old"
        folder.mkdir()
        completed = Event()
        entered = Event()

        def wait_for_release(source, output, **kwargs):
            self.assertEqual(source, folder)
            entered.set()
            if not completed.wait(6):
                raise ValueError("timeout")
            raise ValueError("fixture complete")

        with patch("local_web.run", side_effect=wait_for_release):
            try:
                self.assertEqual(self.submit({"directory": str(folder)}), 202)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.submit({"name":"x.har"}, b"{}"),409)
            finally:
                completed.set()
            self.assertEqual(self.finish()["job"]["message"],"fixture complete")


if __name__ == "__main__":
    unittest.main()
