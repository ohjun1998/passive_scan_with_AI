"""Exercise registered list contracts using one loopback response per feature."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from browser_features import serving
from feature_walk import run
from report_dashboard import read_dashboard
from test_json_lists import LANGUAGES, POSTS


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append(self.path)
        record = {"ID": 3, "TITLE": "private-fixture-title", "CATEGORY": "general"}
        bodies = {"/posts": [record], "/empty": [], "/languages": [], "/error": {"error": "private-fixture-error"}}
        value = json.dumps(bodies[self.path]).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(value)))
        self.end_headers()
        self.wfile.write(value)


class ListDocumentBrowserTests(unittest.TestCase):
    def test_200_error_and_unexpected_empty_fail_without_repeating_requests(self):
        cases = [("posts", POSTS, "화면 확인", "nonempty"), ("empty", POSTS, "화면 확인", "empty"),
                 ("languages", LANGUAGES, "미확인", "invalid"), ("error", POSTS, "미확인", "invalid")]
        with TemporaryDirectory() as tmp, serving(ThreadingHTTPServer(("127.0.0.1", 0), Fixture)) as site:
            site.calls = []
            folder = Path(tmp)
            config = {"read_only": True, "origin": f"http://127.0.0.1:{site.server_port}",
                      "features": [{"id": name, "name": name, "open": "/" + name, "expect_url": "/" + name,
                                    "open_json_list": schema} for name, schema, _, _ in cases]}
            path = folder / "profile.json"
            path.write_text(json.dumps(config))
            report = run(path, folder / "out", provider="catalog", progress=lambda _: None)
            walk = read_dashboard(report)[0]["featureWalk"]
            self.assertEqual(site.calls, ["/" + name for name, _, _, _ in cases])
            self.assertEqual([(f["state"], f["json_list_check"]["state"]) for f in walk["features"]],
                             [(state, check) for _, _, state, check in cases])
            for feature in walk["features"]:
                self.assertTrue(feature["phases"][0]["proof"][0]["matches"])
            self.assertNotIn("private-fixture", report.read_text(encoding="utf-8"))
