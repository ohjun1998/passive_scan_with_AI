import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from candidate_review import chatgpt_qa, main, review_candidates
from report_dashboard import read_dashboard, write_dashboard
from test_report_codec import example_run


class CandidateReviewTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.report = Path(temp.name) / "test.html"
        self.url = "https://private-example.test/sensitive-path?token=confidential-query"
        run = example_run()
        run["extra"] = [{
            "title": "검토 후보",
            "headers": ["No", "근거", "상태", "대상 URL"],
            "rows": [[1, "[Warning]", "403", "https://private-example.test/excluded"],
                     [2, "[Path]", "200", self.url],
                     [3, "[Path]", "403", "https://private-example.test/another"],
                     [4, "confidential free-form evidence", "custom response", "https://other.test/path"]],
        }]
        run["items"][0]["note"] = "confidential review note"
        write_dashboard(self.report, [run])

    @patch("candidate_review.chatgpt_qa.infer")
    def test_subscription_uses_only_candidate_aggregates_and_keeps_original(self, infer):
        original = self.report.read_bytes()
        infer.return_value = {"advice": [{"id": "G2", "checks": ["compare_responses", "verify_rule"]}]}
        output = review_candidates(self.report, [2])
        facts = infer.call_args.args[1]
        self.assertEqual(infer.call_args.kwargs, {"reasoning_effort": "high"})
        self.assertEqual(facts, {"groups": [{"id": "G2", "rule": "path_pattern", "records": 2,
                                            "statuses": {"200": 1, "403": 1}}]})
        self.assertNotIn("private-example", json.dumps(facts))
        self.assertNotIn("confidential", json.dumps(facts))
        saved = read_dashboard(output)[0]
        self.assertEqual(saved["candidateAiReview"], {"model": "gpt-6.2-sol", "effort": "high",
                          "calls": 1, "totalGroups": 2, "notes": {"1": ["compare_responses", "verify_rule"]}})
        self.assertEqual(saved["riskGroups"], read_dashboard(self.report)[0]["riskGroups"])
        self.assertEqual(saved["urls"], read_dashboard(self.report)[0]["urls"])
        self.assertEqual(original, self.report.read_bytes())
        with self.assertRaises(FileExistsError):
            review_candidates(self.report, [2])
        infer.assert_called_once()

    @patch("candidate_review.chatgpt_qa.infer")
    def test_list_and_excluded_selection_make_no_model_calls(self, infer):
        with patch("builtins.print") as print_result:
            main([str(self.report), "--list"])
        labels = [args[0] for args, _ in print_result.call_args_list]
        self.assertIn("#2 · 2건", labels)
        self.assertIn("#3 · 1건", labels)
        self.assertNotIn("#1 · 1건", labels)
        with self.assertRaisesRegex(ValueError, "검사 제외"):
            review_candidates(self.report, [1])
        infer.assert_not_called()

    @patch("candidate_review.chatgpt_qa.infer")
    def test_out_of_scope_model_response_cannot_enter_report(self, infer):
        output = self.report.with_name("test_chatgpt_review.html")
        for answer in (
            {"advice": [{"id": "G1", "checks": ["verify_rule"]}]},
            {"advice": [{"id": "G2", "checks": ["arbitrary generated text"]}]},
            {"advice": [{"id": "G2", "checks": ["verify_rule", "verify_rule"]}]},
        ):
            with self.subTest(answer=answer):
                infer.return_value = answer
                with self.assertRaises(chatgpt_qa.SubscriptionError):
                    review_candidates(self.report, [2])
                self.assertFalse(output.exists())
