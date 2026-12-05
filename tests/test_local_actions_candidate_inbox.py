from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import actions_candidate_inbox as inbox
from candidate_review import NoCandidateGroups, chatgpt_qa


def workflow_run(number, *, status="completed", conclusion="success"):
    return {"databaseId": 10000 + number, "number": number, "status": status,
            "conclusion": conclusion}


class ActionsCandidateInboxTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.password = b"test fixture password"
        self.artifact = self.enterContext(patch.object(inbox, "has_artifact", return_value=True))
        self.download = self.enterContext(patch.object(inbox, "download_report",
                                                       side_effect=self._test_report))
        self.review = self.enterContext(patch.object(inbox, "review_candidates",
                                                     side_effect=self._test_review))
        self.runs = self.enterContext(patch.object(inbox, "recent_runs"))
        self.enterContext(patch("builtins.print"))

    def _test_report(self, run_id, directory, password):
        self.assertEqual(password, self.password)
        path = directory / "passive_recon_report_20261205_1200.html"
        path.write_text(str(run_id), encoding="utf-8")
        return path

    @staticmethod
    def _test_review(path):
        reviewed = path.with_name(path.stem + "_chatgpt_review.html")
        reviewed.write_text("Reviewed " + path.read_text(encoding="utf-8"), encoding="utf-8")
        return reviewed

    def _poll(self, *runs):
        self.runs.return_value = list(runs)
        return inbox.poll(self.directory, self.password)

    def test_does_not_backfill_runs_already_seen_at_first_start(self):
        old = workflow_run(45)
        in_progress = workflow_run(46, status="in_progress", conclusion="")
        self.assertEqual(self._poll(old, in_progress), 0)
        self.assertEqual(self._poll(workflow_run(46), old), 0)
        self.artifact.assert_not_called()
        self.download.assert_not_called()
        self.review.assert_not_called()

    def test_later_completion_of_lower_run_is_processed_once(self):
        self.assertEqual(self._poll(), 0)
        slower = workflow_run(20, status="in_progress", conclusion="")
        ready = workflow_run(21)
        cancelled = workflow_run(22, conclusion="cancelled")
        self.assertEqual(self._poll(ready, slower, cancelled), 0)
        self.assertEqual(self._poll(ready, workflow_run(20), cancelled), 0)
        self.assertEqual(self._poll(workflow_run(20), cancelled, ready), 0)
        self.assertEqual([call.args[0] for call in self.artifact.call_args_list], [10021, 10020])
        self.assertEqual(self.review.call_count, 2)
        for run_id in (10020, 10021):
            saved = list((self.directory / str(run_id)).glob("*.html"))
            self.assertEqual([path.name for path in saved],
                             ["passive_recon_report_20261205_1200_chatgpt_review.html"])
            self.assertEqual(saved[0].read_text(encoding="utf-8"), f"Reviewed {run_id}")

    def test_successful_run_without_combined_report_does_not_download_or_call_ai(self):
        self.assertEqual(self._poll(), 0)
        self.artifact.return_value = False
        ready = workflow_run(4)
        self.assertEqual(self._poll(ready), 0)
        self.download.assert_not_called()
        self.review.assert_not_called()

    def test_subscription_failure_is_reported_without_repeating_model_attempt(self):
        self.assertEqual(self._poll(), 0)
        self.review.side_effect = chatgpt_qa.SubscriptionError("fixture error")
        ready = workflow_run(9)
        self.assertEqual(self._poll(ready), 1)
        self.assertEqual(self._poll(ready), 0)
        self.download.assert_called_once()
        self.review.assert_called_once()
        self.assertEqual(list(self.directory.rglob("*.html")), [])

    def test_empty_candidate_report_is_skipped(self):
        self.assertEqual(self._poll(), 0)
        self.review.side_effect = NoCandidateGroups("fixture has no candidates")
        ready = workflow_run(10)
        self.assertEqual(self._poll(ready), 0)
        self.assertEqual(self._poll(ready), 0)
        self.review.assert_called_once()
        self.assertEqual(list(self.directory.rglob("*.html")), [])
