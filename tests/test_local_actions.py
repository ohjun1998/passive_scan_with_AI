import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from actions_run import api
from domain_scope import allowed_host
from host_inventory import archive_urls, render
from report_dashboard import read_dashboard


class ActionsTests(unittest.TestCase):
    def test_scope_matches_complete_labels(self):
        entries = "# owner\r\nExample.Org\r\n*.Example.Org\r\nexact.test"
        self.assertEqual(allowed_host("a.b.example.org", entries), "a.b.example.org")
        self.assertEqual(allowed_host("Example.Org", entries), "example.org")
        for bad in ["notexample.org", "demo.exact.test", "*.example.org", "example.org/path", "127.0.0.1"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                allowed_host(bad, entries)

    def test_dispatch_http_contract(self):
        with patch("actions_run.build_opener") as builder:
            builder.return_value.open.return_value = io.BytesIO(b'{"workflow_run_id": 42}')
            result = api("/workflows/passive_recon.yml/dispatches", "test-only", {"ref":"main"})
            req = builder.return_value.open.call_args.args[0]
            self.assertEqual(req.get_method(), "POST")
            self.assertEqual(req.full_url, "https://api.github.com/repos/ohjun1998/passive_scan_with_AI/actions/workflows/passive_recon.yml/dispatches")
            self.assertEqual(req.get_header("X-github-api-version"), "2026-03-10")
            self.assertEqual(req.get_header("Authorization"), "Bearer test-only")
            self.assertEqual(result["workflow_run_id"], 42)

    def test_collectors_merge_without_cross_host_or_query(self):
        rows = ["https://example.org/path?q=private#hash", "https://example.org/path?other=1",
                "https://bad.example.org/extra", "https://me:password@example.org/extra"]
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            for name, raw in (("gau", rows), ("waybackurls", ["https://example.org/path"])):
                (folder / f"{name}.json").write_text(json.dumps({"host": "example.org", "urls": archive_urls(raw, "example.org")}))
            result = folder / "report.html"
            render("example.org", folder, result)
            [run] = read_dashboard(result)
            self.assertEqual(run["scope"], ["example.org"])
            self.assertEqual([r[0] for r in run["urls"]], ["https://example.org/path"])
            self.assertEqual(run["urls"][0][2], "NotProbed")
            self.assertEqual(run["urls"][0][4], "gau, waybackurls")
