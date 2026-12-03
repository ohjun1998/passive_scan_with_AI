"""Compare completed inventories and display only the status evidence they contain."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from report_dashboard import write_dashboard
from report_observations import NEW, PRIVATE, apply_observations, load_baseline

HOST = "example.test"
ORIGIN = "https://" + HOST


def snapshot(rows, **fields):
    return {
        "scope": [HOST], "generated": "2026-12-02T00:00:00Z",
        "urls": [[ORIGIN + path, HOST, status, "", "", NEW, "", "", ""] for path, status in rows],
        "assets": [[HOST, "NotProbed", "", "🌟 신규", len(rows)]], "scripts": [], "images": [],
        "changes": [], "reviews": [], "secrets": [], "items": [], "groups": [], "extra": [],
        "suggestions": {}, "model_calls": 0, **fields,
    }


class ObservationTests(unittest.TestCase):
    def test_verified_history_excludes_query_aliases_and_missing_http_evidence(self):
        prior = snapshot([("/ok", "200"), ("/old", "403"), ("/partial", "NotProbed"),
                          ("/?token=REDACTED-001", "404")], runId=7)
        current = snapshot([("/ok", "204"), ("/new", "500"), ("/partial", "200"),
                            ("/?token=different", "200")])
        current, baseline = apply_observations([current, prior])
        self.assertEqual(current["historyComparison"], {"state": "compared", "priorRun": 7,
                         "priorGenerated": prior["generated"], "added": 1, "notObserved": 1,
                         "changed": 1, "excluded": 1, "priorExcluded": 1})
        self.assertEqual(current["notObservedUrls"], [ORIGIN + "/old"])
        self.assertEqual(current["changes"], [[ORIGIN + "/ok", "200", "204"]])
        self.assertEqual([row[5] for row in current["urls"]], ["-", NEW, "-", PRIVATE])
        # Future reports can carry this historical run after its own baseline drops out.
        self.assertEqual(apply_observations([current])[0]["historyComparison"], current["historyComparison"])
        self.assertNotIn(NEW, {row[5] for row in baseline["urls"]})

    def test_history_failure_states_and_lookup_with_newer_incompatible_reports(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.dict(os.environ, {"REPORT_BASELINE_RESTORE": "failure"}):
                self.assertEqual(load_baseline(root, [HOST]), ("restore_failed", None))
            self.assertEqual(load_baseline(root, [HOST], "full"), ("unavailable", None))
            (root / "passive_recon_report_9.html").write_text("truncated")
            self.assertEqual(load_baseline(root, [HOST]), ("unreadable", None))
            write_dashboard(root / "passive_recon_report_8.html", [snapshot([], executionOptions={"mode": "bounded-probe"})])
            self.assertEqual(load_baseline(root, [HOST], "full"), ("incompatible", None))
            write_dashboard(root / "passive_recon_report_7.html", [snapshot([], scope=["other.test"])])
            write_dashboard(root / "passive_recon_report_6.html", [snapshot([], runId=6)])
            state, run = load_baseline(root, [HOST], "full")
            self.assertEqual((state, run["runId"]), ("compared", 6))

    def test_legacy_upgrade_records_assignment_and_missing_result_reasons(self):
        run = snapshot([("/", "404"), ("/x", "200"), ("/y", "Skipped(위험)"), ("/z", "NotProbed"),
                        ("/?x=1", "TransportError"), ("/failed", "ProbeError"), ("/older", "")],
                       urlCoverage={"assigned": 5}, historyComparison={"state": "restore_failed"},
                       extra=[{"title": "Summary Dashboard", "headers": ["신규 / 누적", "200 (OK)"],
                               "rows": [["7 / 7", "1"]]}])
        result = apply_observations([run])[0]
        summary = result["urlCoverage"]
        self.assertEqual(summary, {"assigned": 5, "total": 7, "counts": {
            "response": 2, "excluded": 1, "unlinked": 1, "transport": 1, "error": 1, "unknown": 1}})
        self.assertEqual(result["hostCoverage"][HOST], {"childTotal": 6, "childResponses": 1,
                                                        "roots": {ORIGIN: ["404"]}})
        self.assertNotIn(NEW, {row[5] for row in result["urls"]})
        self.assertEqual(result["extra"][0]["headers"][1], "2xx 성공")
        self.assertIn("기준선", result["extra"][0]["rows"][0][0])
