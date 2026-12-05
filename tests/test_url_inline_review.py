"""Review masked URL shapes with bounded results, never live URLs or accounts."""

from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import chatgpt_qa
from inline_review_protocol import ReviewInputError, review_request, validate_request


def url_request(*, report_id="a" * 64, group_id="G7", sample_id="U7"):
    return {"version": 2, "reportId": report_id, "groups": [{
        "id": group_id, "rule": "path_pattern", "records": 2,
        "statuses": {"200": 1, "403": 1},
        "samples": [{"id": sample_id, "path": "/api/users/{value}",
                     "parameters": ["id", "token"], "status": "200"}],
    }]}


def advice(group_id="G7", sample_id="U7"):
    return {"id": group_id, "checks": ["verify_rule", "obtain_evidence"],
            "priority": "review_first", "candidates": [sample_id],
            "basis": ["route_name", "parameter_names"]}


class UrlInlineReviewTests(unittest.TestCase):
    @patch("chatgpt_qa.infer")
    def test_masked_paths_and_parameter_names_reach_model_with_source_ids(self, infer):
        payload = url_request()
        original = deepcopy(payload)
        infer.return_value = {"advice": [advice()]}
        result = review_request(payload)
        self.assertEqual(payload, original)
        self.assertEqual(infer.call_args.kwargs, {"reasoning_effort": "high"})
        facts = infer.call_args.args[1]
        self.assertEqual(facts, {"groups": payload["groups"]})
        self.assertNotIn(payload["reportId"], json.dumps(facts))
        self.assertEqual(facts["groups"][0]["samples"][0]["path"], "/api/users/{value}")
        self.assertEqual(result, {
            "version": 2, "model": "gpt-6.2-sol", "effort": "high",
            "notes": {"6": ["verify_rule", "obtain_evidence"]},
            "priorities": {"6": "review_first"}, "totalGroups": 1,
            "candidates": {"6": ["U7"]},
            "basis": {"6": ["route_name", "parameter_names"]},
        })

    @patch("chatgpt_qa.infer")
    def test_raw_identifiers_and_unbounded_sample_fields_are_rejected_before_model(self, infer):
        variants = []
        for field, value in (
            ("path", "https://private.example/api/users/123"),
            ("path", "/api/users/123456"),
            ("path", "/api/users/superSecret"),
            ("path", "/api/users/{value}?token=secret"),
            ("path", "/api/users/{value}#secret"),
            ("path", "/api/%2fprivate-secret"),
            ("parameters", ["john@example.test"]),
            ("parameters", ["token=secret"]),
            ("parameters", ["id"] * 9),
            ("parameters", "id"),
            ("id", "U0"),
            ("id", "U7<script>"),
            ("status", "200 OK confidential"),
        ):
            payload = url_request()
            payload["groups"][0]["samples"][0][field] = value
            variants.append(payload)
        for field in ("url", "host", "query", "cookie", "headers", "body"):
            payload = url_request()
            payload["groups"][0]["samples"][0][field] = "never-send-secret"
            variants.append(payload)
        for samples in (None, {}, "url", [url_request()["groups"][0]["samples"][0]] * 4):
            payload = url_request()
            payload["groups"][0]["samples"] = samples
            variants.append(payload)
        for payload in variants:
            with self.subTest(payload=payload):
                with self.assertRaises(ReviewInputError):
                    review_request(payload)
        infer.assert_not_called()

    @patch("chatgpt_qa.infer")
    def test_sample_ids_cannot_repeat_within_or_across_groups(self, infer):
        within = url_request()
        within["groups"][0]["samples"] *= 2
        across = url_request()
        other = deepcopy(across["groups"][0])
        other["id"] = "G8"
        across["groups"].append(other)
        for payload in (within, across):
            with self.subTest(payload=payload):
                with self.assertRaises(ReviewInputError):
                    review_request(payload)
        infer.assert_not_called()

    @patch("chatgpt_qa.infer")
    def test_candidate_selection_is_bound_to_its_group_and_has_no_freeform_output(self, infer):
        payload = url_request()
        payload["groups"].append(url_request(group_id="G8", sample_id="U8")["groups"][0])
        good = [advice(), advice("G8", "U8")]
        invalid = []
        for field, value in (
            ("candidates", ["U8"]),
            ("candidates", ["U999"]),
            ("candidates", ["U7", "U7"]),
            ("candidates", "U7"),
            ("basis", ["confirmed vulnerability"]),
            ("basis", ["route_name", "route_name"]),
            ("basis", []),
            ("basis", ["route_name", "parameter_names", "status_context"]),
        ):
            answer = deepcopy(good)
            answer[0][field] = value
            invalid.append({"advice": answer})
        answer = deepcopy(good)
        answer[0]["explanation"] = "<script>arbitrary output</script>"
        invalid.append({"advice": answer})
        for response in invalid:
            with self.subTest(response=response):
                infer.return_value = response
                with self.assertRaises(chatgpt_qa.SubscriptionError):
                    review_request(payload)

    @patch("chatgpt_qa.infer")
    def test_no_selected_sample_means_no_candidate_in_that_group(self, infer):
        payload = url_request()
        payload["groups"][0]["samples"] = []
        infer.return_value = {"advice": [{**advice(), "priority": "needs_evidence",
                                           "candidates": [], "basis": ["missing_response"]}]}
        result = review_request(payload)
        self.assertEqual(result["candidates"], {"6": []})
        self.assertEqual(result["priorities"], {"6": "needs_evidence"})
        self.assertEqual(validate_request(payload)["groups"][0]["samples"], [])

