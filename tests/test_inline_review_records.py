"""Individual URL review is bounded and only returns codes for stored records."""

from copy import deepcopy
import unittest
from unittest.mock import patch

import chatgpt_qa
from inline_review_protocol import ReviewInputError, review_request, validate_request
from inline_review_service import ReviewState


def record_request(*ids):
    return {"version": 3, "reportId": "a" * 64, "records": [
        {"id": f"U{id_}", "path": "/api/users/{value}",
         "parameters": ["id"], "status": "200"} for id_ in ids
    ]}


class InlineReviewRecordTests(unittest.TestCase):
    @patch("chatgpt_qa.infer")
    def test_all_60_records_reach_model_as_masked_facts_with_unique_ids(self, infer):
        ids = range(1, 61)
        payload = record_request(*reversed(ids))
        unchanged = deepcopy(payload)
        infer.return_value = {"advice": [{"id": f"U{id_}", "check": "check_context"}
                                        for id_ in reversed(ids)]}

        self.assertEqual(review_request(payload), {"version": 3, "model": "gpt-6.2-sol", "effort": "high",
                                                   "reviews": {f"U{id_}": "check_context" for id_ in ids}})
        self.assertEqual(infer.call_args.args[1], {"records": record_request(*ids)["records"]})
        self.assertEqual(infer.call_args.kwargs, {"reasoning_effort": "high"})
        self.assertEqual(payload, unchanged)

    def test_fingerprint_is_independent_of_record_order(self):
        first = validate_request(record_request(2, 10))
        second = validate_request(record_request(10, 2))
        self.assertEqual(ReviewState.fingerprint(first), ReviewState.fingerprint(second))
        self.assertEqual([record["id"] for record in first["records"]], ["U2", "U10"])

    @patch("chatgpt_qa.infer")
    def test_oversized_repeated_or_unsanitized_records_cannot_reach_model(self, infer):
        initial = record_request(1, 2)
        payloads = [record_request(), record_request(*range(1, 62)), record_request(1, 1),
                    dict(initial, groups=[]), dict(initial, version=3.0), dict(initial, reportId="bad")]
        for fields in ({"path": "https://example.test/api/users/123"}, {"parameters": ["id=token"]},
                       {"status": "200 OK"}, {"url": "https://example.test/"}):
            payload = deepcopy(initial)
            payload["records"][0].update(fields)
            payloads.append(payload)
        for payload in payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ReviewInputError):
                    review_request(payload)
        infer.assert_not_called()

    @patch("chatgpt_qa.infer")
    def test_model_must_return_exactly_one_allowed_code_for_each_record(self, infer):
        payload = record_request(1, 2)
        valid = {"id": "U1", "check": "check_context"}
        infer.return_value = {"advice": [valid, {"id": "U2", "check": "obtain_evidence"}]}
        self.assertEqual(review_request(payload)["reviews"], {"U1": "check_context", "U2": "obtain_evidence"})

        for advice in ([valid], [valid, valid], [valid, {"id": "U3", "check": "check_context"}],
                       [valid, {"id": "U2", "check": ["verify_rule"]}],
                       [valid, {"id": "U2", "check": "unrecognized"}],
                       [valid, {"id": "U2", "check": "verify_rule", "priority": "review_first"}]):
            with self.subTest(advice=advice):
                infer.return_value = {"advice": advice}
                with self.assertRaises(chatgpt_qa.SubscriptionError):
                    review_request(payload)
