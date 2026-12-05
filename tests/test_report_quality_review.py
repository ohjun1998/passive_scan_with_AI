"""Verify aggregate-only review batches and saved HTML results."""

from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from report_dashboard import read_dashboard, write_dashboard
from report_quality_review import embed_report_quality_review, request_quality_review
from test_report_codec import example_run


ORIGIN = "https://review.example"
TOKEN = "quality-review-test-token-" + "a" * 16
METRICS = {"totalUrls": 4, "observedUrls": 3, "missingStatus": 1,
           "duplicateUrls": 1, "clientErrors": 1, "serverErrors": 1}
BATCH_METRICS = {"totalUrls": 3, "observedUrls": 2, "missingStatus": 1,
                 "duplicateUrls": 0, "clientErrors": 1, "serverErrors": 1}
SCOPE = {"mode": "all", "totalUrls": 3, "excludedUrls": 0, "selectedUrls": 3,
         "batchCount": 1, "completedBatches": 0, "completedUrls": 0}


def reply(status, data):
    response = BytesIO(json.dumps(data).encode())
    response.status = status
    return response


class ReportQualityReviewTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.report = Path(directory.name) / "report.html"
        current, previous = example_run(), example_run()
        sample = current["urls"][0]
        current["generated"] = "2025-01-02T00:00:00Z"
        current["urls"] = [
            ["https://docs.example/quality-fixture" + path, sample[1], status, *sample[3:]]
            for path, status in (("/one", "200"), ("/one", "404"), ("/two", "503"),
                                 ("/three", "NotProbed"))
        ]
        previous["reportQualityReview"] = {
            "state": "completed", "checks": ["consistent"],
            "metrics": {"totalUrls": 1, "observedUrls": 1, "missingStatus": 0,
                        "duplicateUrls": 0, "clientErrors": 0, "serverErrors": 0},
        }
        write_dashboard(self.report, [current, previous])
        self.before = read_dashboard(self.report)

    def test_waits_for_complete_aggregate_review_and_preserves_report_history(self):
        with (patch("report_quality_review.build_opener") as build,
              patch("report_quality_review.time.sleep")):
            open_request = build.return_value.open
            open_request.side_effect = [reply(202, {"pending": True}),
                                        reply(200, {"result": {"checks": ["missing_status", "http_errors"]}})]
            self.assertEqual(embed_report_quality_review(self.report, ORIGIN, TOKEN), "completed")
        self.assertEqual(open_request.call_count, 2)
        for call in open_request.call_args_list:
            request, = call.args
            self.assertEqual(request.full_url, ORIGIN + "/api/report-quality")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
            self.assertEqual(json.loads(request.data), {"metrics": BATCH_METRICS})
            self.assertNotIn(b"docs.example", request.data)
        current, previous = read_dashboard(self.report)
        self.assertEqual(current.pop("reportQualityReview"), {
            "state": "completed", "checks": ["missing_status", "http_errors"], "metrics": METRICS,
            "scope": {**SCOPE, "completedBatches": 1, "completedUrls": 3},
            "batches": [{"number": 1, "metrics": BATCH_METRICS, "checks": ["missing_status", "http_errors"]}],
        })
        self.assertEqual(current, self.before[0])
        self.assertEqual(previous, self.before[1])
        self.assertNotIn(TOKEN, self.report.read_text(encoding="utf-8"))

    def test_rejects_extra_response_data_and_still_saves_the_original_report(self):
        marker = "unexpected review text"
        with (patch("report_quality_review.build_opener") as build,
              patch("sys.stdout", new_callable=StringIO) as log):
            build.return_value.open.return_value = reply(200, {
                "result": {"checks": ["http_errors"], "comment": marker},
            })
            self.assertEqual(embed_report_quality_review(self.report, ORIGIN, TOKEN), "unavailable")
        current, previous = read_dashboard(self.report)
        self.assertEqual(current.pop("reportQualityReview"), {
            "state": "unavailable", "checks": [], "metrics": METRICS, "scope": SCOPE, "batches": [],
        })
        self.assertEqual(current, self.before[0])
        self.assertEqual(previous, self.before[1])
        self.assertNotIn(marker, log.getvalue())
        self.assertNotIn(marker, self.report.read_text(encoding="utf-8"))

    def test_rejects_inapplicable_checks_and_invalid_configuration(self):
        with patch("report_quality_review.build_opener") as build:
            build.return_value.open.return_value = reply(200, {"result": {"checks": ["consistent"]}})
            with self.assertRaises(ValueError):
                request_quality_review(ORIGIN, TOKEN, METRICS)
            build.reset_mock()
            for origin, token in (("http://localhost", TOKEN), (ORIGIN + "/other", TOKEN),
                                  (ORIGIN + "?debug=1", TOKEN), (ORIGIN, "short")):
                with self.subTest(origin=origin, token=token):
                    with self.assertRaises(ValueError):
                        request_quality_review(origin, token, METRICS)
            build.assert_not_called()

    def test_missing_configuration_embeds_status_without_a_request(self):
        with (patch("report_quality_review.build_opener") as build,
              patch("sys.stdout", new_callable=StringIO)):
            self.assertEqual(embed_report_quality_review(self.report, "", ""), "unavailable")
        build.assert_not_called()
        current, _ = read_dashboard(self.report)
        self.assertEqual(current["reportQualityReview"], {
            "state": "unavailable", "checks": [], "metrics": METRICS, "scope": SCOPE, "batches": [],
        })

    def test_keeps_completed_batch_when_the_last_record_times_out(self):
        current, previous = read_dashboard(self.report)
        sample = current["urls"][0]
        current["urls"] = [
            [f"https://docs.example/quality-fixture/{index}", sample[1], "200", *sample[3:]]
            for index in range(61)
        ]
        previous["suggestions"] = {previous["urls"][0][0]: ["fixture note"]}
        write_dashboard(self.report, [current, previous])
        before = read_dashboard(self.report)

        def review(origin, token, metrics, *, deadline):
            if metrics["totalUrls"] == 1:
                raise TimeoutError("fixture batch times out")
            return ["consistent"]

        with (patch("report_quality_review.request_quality_review", side_effect=review) as request,
              patch("sys.stdout", new_callable=StringIO)):
            self.assertEqual(embed_report_quality_review(self.report, ORIGIN, TOKEN), "partial")

        self.assertEqual(sorted(call.args[2]["totalUrls"] for call in request.call_args_list), [1, 60])
        current, previous = read_dashboard(self.report)
        result = current.pop("reportQualityReview")
        self.assertEqual(result["scope"], {"mode": "all", "totalUrls": 61, "excludedUrls": 0,
                                          "selectedUrls": 61, "batchCount": 2,
                                          "completedBatches": 1, "completedUrls": 60})
        self.assertEqual(result["checks"], ["consistent"])
        self.assertEqual(len(result["batches"]), 1)
        self.assertEqual(result["batches"][0]["number"], 1)
        self.assertEqual(result["batches"][0]["metrics"]["totalUrls"], 60)
        self.assertEqual([current, previous], before)

    def test_no_keyword_match_skips_all_requests(self):
        current, previous = read_dashboard(self.report)
        sample = current["urls"][0]
        current["urls"] = [
            [f"https://docs.example/quality-fixture/{index}", *sample[1:]] for index in range(1000)
        ]
        write_dashboard(self.report, [current, previous])

        with patch("report_quality_review.build_opener") as build:
            self.assertEqual(embed_report_quality_review(self.report, ORIGIN, TOKEN), "empty")

        build.assert_not_called()
        current, _ = read_dashboard(self.report)
        result = current["reportQualityReview"]
        self.assertEqual(result["scope"], {"mode": "keyword", "totalUrls": 1000, "excludedUrls": 0,
                                          "selectedUrls": 0, "batchCount": 0,
                                          "completedBatches": 0, "completedUrls": 0})
        self.assertEqual(result["metrics"]["totalUrls"], 1000)
        self.assertEqual(result["batches"], [])


if __name__ == "__main__":
    unittest.main()
