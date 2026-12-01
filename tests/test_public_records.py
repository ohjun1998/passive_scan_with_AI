"""Archived public-record parsing and reporting, exercised with saved provider responses."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from public_scan import scan
from report_dashboard import read_dashboard


class PublicRecordTests(unittest.TestCase):
    def test_provider_results_are_archived_without_live_status(self):
        host = "docs.example"
        responses = [
            [{"id": 12, "common_name": host, "issuer_name": "Example CA"}],
            {"archived_snapshots": {"closest": {
                "available": True, "timestamp": "20261102000000", "status": "200",
                "url": f"https://web.archive.org/web/20261102000000/https://{host}/",
            }}},
        ]
        with TemporaryDirectory() as temp, patch("public_scan.request_json", side_effect=responses) as provider:
            path, failures = scan(host, Path(temp), lambda step: None)
            run = read_dashboard(path)[0]
            self.assertEqual(failures, 0)
            self.assertEqual([call.args[0] for call in provider.call_args_list],
                             ["https://crt.sh/", "https://archive.org/wayback/available"])
            self.assertIn("Example CA", path.read_text(encoding="utf-8"))
            self.assertEqual(run["urls"][0][:3], [f"https://{host}/", host, "NotProbed"])

    def test_provider_failures_preserve_the_report(self):
        for responses, failures in (([OSError(), {"archived_snapshots": {}}], 1),
                                   ([OSError(), OSError()], 2)):
            with self.subTest(failures=failures), TemporaryDirectory() as temp, \
                    patch("public_scan.request_json", side_effect=responses):
                path, count = scan("docs.example", Path(temp), lambda step: None)
                run = read_dashboard(path)[0]
                self.assertEqual(count, failures)
                self.assertEqual(sum(source[1] == "조회 실패" for source in run["publicRecords"]), failures)
                self.assertEqual(run["urls"], [])
