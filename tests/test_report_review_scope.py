"""Preserve the report's existing URL selection when computing review batches."""

import unittest

from report_review_scope import BATCH_SIZE, select_review_rows


def report(url_count):
    urls = [[f"https://example.test/page/{index}", "example.test", "200"] for index in range(url_count)]
    evidence = []
    return {"urls": urls, "extra": [{"rows": []}, {"rows": evidence}], "riskSourceIndex": 1}, urls, evidence


class ReportReviewScopeTests(unittest.TestCase):
    def test_less_than_threshold_keeps_existing_records_in_url_order(self):
        run, urls, evidence = report(999)
        replacement = [urls[0][0], urls[0][1], "404"]
        urls.extend((replacement, ["ftp://example.test/entry", "example.test", "200"]))
        evidence.extend(([None, "[Warning] sample", "200", urls[1][0]],
                         [None, "경로 키워드 (예시)", "200", urls[2][0]]))

        scope, rows = select_review_rows(run)

        self.assertEqual(scope, {"mode": "all", "totalUrls": 999, "excludedUrls": 1,
                                 "selectedUrls": 998, "batchCount": 17})
        self.assertIs(rows[0], replacement)
        self.assertEqual(rows[1:], urls[2:999])
        self.assertEqual(len(rows[16 * BATCH_SIZE:]), 38)

    def test_threshold_uses_only_saved_keyword_matches_with_exclusions(self):
        run, urls, evidence = report(1000)
        reasons = ["[High-Value] sample", "경로 키워드 (예시)", "키워드 일치 위치 미기록"]
        evidence.extend([None, reasons[index % len(reasons)], "200", row[0]] for index, row in enumerate(urls[:62]))
        evidence.extend(([None, "검사 제외 규칙 일치 · sample", "200", urls[0][0]],
                         [None, "경로 패턴 일치 · sample", "200", urls[62][0]],
                         [None, "[High-Value] sample", "200", "https://example.test/unrecorded"],
                         [None, "[Warning] duplicate evidence", "200", urls[0][0]]))
        run["extra"][0]["rows"].append([None, "[High-Value] unrelated table", "200", urls[63][0]])

        scope, rows = select_review_rows(run)

        self.assertEqual(scope, {"mode": "keyword", "totalUrls": 1000, "excludedUrls": 1,
                                 "selectedUrls": 61, "batchCount": 2})
        self.assertEqual(rows, urls[1:62])
        self.assertEqual(len(rows[BATCH_SIZE:]), 1)

    def test_large_archive_without_keyword_evidence_has_no_batches(self):
        run, _, _ = report(1001)
        run.pop("riskSourceIndex")

        self.assertEqual(select_review_rows(run), ({
            "mode": "keyword", "totalUrls": 1001, "excludedUrls": 0, "selectedUrls": 0, "batchCount": 0,
        }, []))


if __name__ == "__main__":
    unittest.main()
