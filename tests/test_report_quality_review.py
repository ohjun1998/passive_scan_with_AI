"""Verify the aggregate-only review request and saved HTML result."""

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
            self.assertEqual(json.loads(request.data), {"metrics": METRICS})
            self.assertNotIn(b"docs.example", request.data)
        current, previous = read_dashboard(self.report)
        self.assertEqual(current.pop("reportQualityReview"), {
            "state": "completed", "checks": ["missing_status", "http_errors"], "metrics": METRICS,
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
            "state": "unavailable", "checks": [], "metrics": METRICS,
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
            "state": "unavailable", "checks": [], "metrics": METRICS,
        })


if __name__ == "__main__":
    unittest.main()
