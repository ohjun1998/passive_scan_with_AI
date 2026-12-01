import unittest

from archived_attribution import evaluate_archive


class ArchiveAttributionTests(unittest.TestCase):
    def setUp(self):
        self.rows = [{"state": "response", "id": "document", "phase": 1, "type": "document", "ms": 30},
                     {"state": "response", "id": "style", "phase": 1, "type": "stylesheet"},
                     {"state": "response", "id": "extra", "phase": 1, "type": "fetch"},
                     {"state": "blocked", "id": "blocked", "phase": 1, "type": "xhr"}]
        feature = {"id": "list", "phases": [{"index": 0}, {"index": 1}], "rows": self.rows}
        self.walks = [{"name": "example", "github_run_id": 1, "features": [feature]}]
        self.reference = {"sites": ["example"], "run_id": 1, "review": {"example": {
            "list": {"document": 1, "extra": "unknown"}}}}

    def test_old_duration_and_capture_phase_do_not_count_as_timing(self):
        r = evaluate_archive(self.walks, self.reference)
        self.assertEqual((r["received"], r["uncertain"], r["score"]["packet_count"]), (3, 1, 2))
        self.assertEqual((r["score"]["assigned"], r["score"]["missed_links"]), (0, 1))
        self.assertIsNone(r["score"]["precision"])

    def test_do_not_silently_score_an_unreviewed_response(self):
        self.rows[2]["id"] = "new"
        with self.assertRaises(ValueError):
            evaluate_archive(self.walks, self.reference)
        self.walks[0]["github_run_id"] = 2
        with self.assertRaises(ValueError):
            evaluate_archive(self.walks, self.reference)
