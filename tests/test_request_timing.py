import asyncio
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from urllib.error import HTTPError, URLError

import feature_walk
import js_assets
from request_timing import measure_request


class RequestTimingTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.log = self.directory / "events.jsonl"
        env = patch.dict(os.environ, REQUEST_LOAD_FILE=str(self.log))
        env.start()
        self.addCleanup(env.stop)

    def events(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def test_concurrent_js_downloads_and_admission(self):
        barrier = Barrier(2)
        response = MagicMock(status=200, headers={"Content-Type": "text/javascript"})
        response.__enter__.return_value = response
        def read(limit):
            barrier.wait(3)
            return b"js"

        response.read.side_effect = read
        opener = Mock()
        opener.open.return_value = response
        hosts = {"assets.example.test"}
        urls = ["https://assets.example.test/private.js?token=A",
                "https://assets.example.test/private.js?token=B",
                "https://outside.example.test/app.js"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            files = list(pool.map(lambda u: js_assets.download(u, hosts, self.directory, opener), urls))
        self.assertEqual(opener.open.call_count, 2)
        self.assertIsNone(files[2])
        first, second = self.events()
        self.assertNotEqual(first["id"], second["id"])
        self.assertLess(max(first["startUs"], second["startUs"]), min(first["endUs"], second["endUs"]))
        for event in (first, second):
            self.assertEqual((event["tool"], event["host"], event["status"], event["outcome"]),
                             ("js-download", "assets.example.test", 200, "response"))
        self.assertNotIn("private", self.log.read_text())
        self.assertNotIn("?token", self.log.read_text())

    def test_http_errors_and_transport_timeouts(self):
        opener = Mock()
        url = "https://example.test/script.js"
        opener.open.side_effect = [HTTPError(url, 429, "", {}, io.BytesIO()), URLError(TimeoutError())]
        for _ in range(2):
            self.assertIsNone(js_assets.download(url, {"example.test"}, self.directory, opener))
        self.assertEqual([(e["status"], e["outcome"]) for e in self.events()], [(429, "response"), (None, "timeout")])

    def test_browser_gate_counts_only_actual_calls_and_omits_session_data(self):
        gate = feature_walk.Gate("https://shop.example.test", 1)
        result = {"rows": [], "phases": []}
        action = {"id": "feature", "session": "sensitive", "session_paths": ["/data?private=yes"]}
        feature_walk.start_phase(result, action, 0, "open", [])
        response = Mock(status=503)
        response.read.return_value = b"body"
        response.getheader.side_effect = lambda name, default=None: default
        connection = Mock()
        connection.getresponse.return_value = response

        def route(path):
            req = SimpleNamespace(url=gate.origin + path, method="GET", resource_type="fetch",
                                  headers={}, post_data_buffer=None)
            return SimpleNamespace(request=req, abort=AsyncMock(), fulfill=AsyncMock())

        async def exercise():
            paths = {"/data?private=yes"}
            await gate.handle(route("/blocked"), paths, result["rows"], action)
            await gate.handle(route("/data?private=yes"), paths, result["rows"], action)

        with patch("feature_walk.http.client.HTTPSConnection", return_value=connection):
            asyncio.run(exercise())
        connection.request.assert_called_once()
        [event] = self.events()
        self.assertEqual((event["tool"], event["status"], event["host"]), ("feature-browser", 503, "shop.example.test"))
        for value in ("/blocked", "/data", "sensitive", "private", "body"):
            self.assertNotIn(value, self.log.read_text())

    def test_missing_telemetry_destination_does_not_change_result(self):
        self.log.mkdir()  # A write fails but its sibling partial marker remains writable.
        with patch.dict(os.environ, REQUEST_LOAD_FILE=str(self.log)):
            with patch("sys.stderr", new=io.StringIO()) as warning, measure_request("feature-browser", "example.test") as timing:
                timing.status = 204
            self.assertIn("누락", warning.getvalue())
            self.assertTrue(Path(str(self.log) + ".partial").exists())
