import json
import unittest

from report_chat_facts import ReportQuestionError, build_question, validate_facts


def run(statuses, *, scope=None, mode="full", generated="2026-12-05T15:30:00+00:00"):
    return {
        "urls": [[f"https://private.example/item/{index}", "private.example", status]
                 for index, status in enumerate(statuses)],
        "scope": ["private.example"] if scope is None else scope,
        "executionOptions": {"mode": mode},
        "generated": generated,
    }


class ReportChatFactsTests(unittest.TestCase):
    def test_comparison_uses_selected_run_and_one_numeric_metric(self):
        latest = run([200])
        current = run([500, 503, 200, "NotProbed"])
        current["responseStatusCounts"] = {"503": 37}
        previous = run([502, 302, "ProbeError"], generated="2026-12-04T11:00:00+00:00")
        facts, sources = build_question([latest, current, previous], "이전 실행보다 5xx가 늘었어?", 1)

        self.assertEqual(facts, {"intent": "http_5xx", "current": {"http_5xx": 2},
                                 "previous": {"http_5xx": 1}})
        self.assertEqual(sources, [
            {"label": "선택한 실행 · 2026-12-06 00:30", "value": "HTTP 5xx 2건"},
            {"label": "이전 실행 · 2026-12-04 20:00", "value": "HTTP 5xx 1건"},
        ])
        self.assertNotIn("private.example", json.dumps([facts, sources]))

    def test_local_summary_includes_url_rows_only_and_counts_duplicates(self):
        current = run([200, 301, 404, 503, "NotProbed", 799])
        current["urls"].extend([current["urls"][0], [None, "private.example", 201]])
        facts, _ = build_question([current], "수집 결과를 요약해 줘", 0)

        self.assertEqual(facts, {"intent": "summary", "current": {
            "url_count": 7, "status_recorded": 5, "status_missing": 2, "duplicates": 1,
            "http_2xx": 2, "http_3xx": 1, "http_4xx": 1, "http_5xx": 1,
        }})

    def test_multiple_requested_metrics_exclude_unrelated_counts(self):
        current = run([200, 404, 503, "TransportError"])
        facts, _ = build_question([current], "4xx와 5xx 각각 몇 건이야?", 0)
        self.assertEqual(facts, {"intent": "summary", "current": {"http_4xx": 1, "http_5xx": 1}})
        facts, _ = build_question([current], "중복 URL 수는?", 0)
        self.assertEqual(facts, {"intent": "duplicates", "current": {"duplicates": 0}})

    def test_missing_or_incompatible_comparisons_are_local_errors(self):
        current = run([500])
        question = "이전 실행과 5xx를 비교해 줘"
        with self.assertRaisesRegex(ReportQuestionError, "이전 실행 기록"):
            build_question([current], question, 0)
        for incompatible in (run([200], scope=["another.example"]), run([200], mode="collect")):
            with self.assertRaisesRegex(ReportQuestionError, "수집 범위 또는 모드"):
                build_question([current, incompatible], question, 0)

    def test_unsupported_query_and_invalid_run_do_not_guess(self):
        for question in ("HTTP 507 몇 건이야?", "private.example만 5xx 어때?", "5xx 비율", ""):
            with self.subTest(question=question), self.assertRaises(ReportQuestionError):
                build_question([run([200])], question, 0)
        with self.assertRaises(ReportQuestionError):
            build_question([run([200])], "5xx가 몇 건이야?", True)

    def test_disallows_model_fields_other_than_fixed_nonnegative_counts(self):
        valid = {"intent": "http_5xx", "current": {"http_5xx": 1}}
        self.assertEqual(validate_facts(valid), valid)
        for facts in (
            {**valid, "question": "user question"},
            {**valid, "current": {"http_5xx": True}},
            {**valid, "current": {"http_5xx": -1}},
            {**valid, "current": {"http_5xx": 2**53}},
            {**valid, "current": {"http_5xx": "1"}},
            {**valid, "previous": {"http_4xx": 1}},
            {**valid, "intent": "unknown"},
        ):
            with self.subTest(facts=facts), self.assertRaises(ValueError):
                validate_facts(facts)


if __name__ == "__main__":
    unittest.main()
