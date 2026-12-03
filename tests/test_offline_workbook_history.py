"""Offline workbook regression tests for comparable history and HTTP coverage."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from txt_to_excel import build_advanced_excel_report


class WorkbookObservationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.results = self.root / "results"
        self.results.mkdir()

    def generate(self, host, paths, observations, destination="report"):
        self.urls = [path if path.startswith(("http://", "https://")) else "https://" + host + "/" + path
                     for path in paths]
        (self.root / "targets.txt").write_text(host + "\n", encoding="utf-8")
        (self.results / (host + "_gau_00.txt")).write_text("\n".join(self.urls), encoding="utf-8")
        (self.results / "httpx_results_00.json").write_text("\n".join(
            json.dumps(row) if not isinstance(row, str) else row for row in observations), encoding="utf-8")
        folder = self.root / destination
        report = build_advanced_excel_report(offline=True, workspace=self.root, output_dir=folder)
        workbook = load_workbook(report.with_suffix(".xlsx"), read_only=True, data_only=True)
        self.addCleanup(workbook.close)
        summary = list(workbook["Summary Dashboard"].values)
        self.summary = dict(zip(summary[0], summary[-1]))
        self.rows = {r[3]: r for r in list(workbook[host].values)[2:]}
        self.changes = [row[:3] for row in list(workbook["🔄 Status Changes"].values)[1:] if row[0]]
        self.assets = {r[2]: r for r in list(workbook["🌐 서브도메인 연혁(Wayback)"].values)[1:] if r[2]}
        workbook.close()

    def test_200_and_204_count_in_2xx_and_evidence_controls_missing_status_reason(self):
        host = "coverage.example"
        urls = ["https://" + host + "/" + str(i) for i in range(8)]
        self.generate(host, [str(i) for i in range(8)], [
            {"url": urls[0], "status_code": 204}, "truncated",
            {"url": urls[1], "status_code": 200},
            {"url": urls[2], "failed": True}, {"input": urls[3], "error": "dial tcp: connection refused"},
            {"url": urls[4]}, {"error": "timeout", "input": "not a URL"},
            {"url": urls[6], "status_code": "403"}, {"url": urls[0], "failed": True},
            {"url": urls[3], "failed": True}, {"url": urls[1]},
        ])
        self.assertNotIn("🟢 200 (OK)", self.summary)
        self.assertEqual(self.summary["🟢 2xx 성공"], 2)
        self.assertEqual([self.rows[u][2] for u in urls],
                         [204, 200, "ProbeError", "TransportError", "NotProbed", "NotProbed", 403, "NotProbed"])
        self.assertTrue(all("기준선" in row[4] for row in self.rows.values()))

    def test_changes_and_new_markers_require_verified_same_scope_snapshot(self):
        host = "scope.example"
        url = "https://" + host + "/keep"
        self.generate(host, ["keep", "old"], [{"url": url, "status_code": 200}], "previous_report")
        # A raw history DB can contain older or otherwise unrelated status values.
        with sqlite3.connect(self.root / "previous_report" / "recon_history.db") as db:
            db.execute("UPDATE probe_history SET status = '404'")
        self.generate(host, ["keep", "new"], [{"url": url, "status_code": 204}])
        self.assertEqual(self.changes, [(url, "200", "204")])
        self.assertEqual(self.rows[url][4], "-")
        self.assertEqual(self.rows["https://" + host + "/new"][4], "🆕 NEW")
        self.generate("other.example", ["first"], [])
        self.assertEqual(self.changes, [])
        self.assertIn("기준선", self.rows["https://other.example/first"][4])
        self.assertIn("기준선", self.summary["📊 누적 / 🔥 신규 URL"])

    def test_recorded_root_states_remain_distinct_from_child_url_coverage(self):
        host = "root.example"
        https = "https://" + host
        http = "http://" + host
        port = https + ":8443"
        paths = [https + "/", http + "/", port + "/", https + "/child", https + "/?lang=en"]
        self.generate(host, paths, [
            {"url": https + "/", "status_code": 200},
            {"url": http + "/", "status_code": 301},
            {"url": port + "/", "status_code": 403},
            {"url": https + "/child", "status_code": 404},
        ])
        row = self.assets[host]
        self.assertEqual(row[5:7], (1, 2))
        self.assertEqual(set(row[7].splitlines()), {https + " 200", http + " 301", port + " 403"})

    def test_first_snapshot_is_a_baseline_even_with_raw_db(self):
        host = "db.example"
        self.generate(host, ["existing"], [], "previous_report")
        for html in (self.root / "previous_report").glob("*.html"):
            html.unlink()
        self.generate(host, ["existing", "new"], [])
        self.assertEqual(self.changes, [])
        self.assertTrue(all("기준선" in row[4] for row in self.rows.values()))
