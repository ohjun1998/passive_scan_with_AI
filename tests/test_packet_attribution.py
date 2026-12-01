import copy
import json
import unittest

from packet_attribution import FIXTURES, assign_packets, evaluate_corpus, observations_from_walk


class PacketAttributionTests(unittest.TestCase):
    def setUp(self):
        self.observations = json.loads((FIXTURES / "attribution_observations.json").read_text(encoding="utf-8"))
        self.labels = json.loads((FIXTURES / "attribution_labels.json").read_text(encoding="utf-8"))

    def test_independent_labels_expose_background_and_wrong_action(self):
        result = evaluate_corpus(self.observations, self.labels)
        self.assertEqual((result["trace_count"], result["action_count"], result["packet_count"]), (5, 13, 23))
        self.assertEqual((result["assigned"], result["true_links"], result["correct"]), (10, 13, 8))
        # Trace 2 p2 is a deferred request from a1 during a2; p4 is a periodic
        # refresh coinciding with a3. Neither includes its causal source in the input.
        self.assertEqual((result["background_inclusions"], result["wrong_action"]), (1, 1))
        self.assertEqual((result["false_inclusions"], result["missed_links"]), (2, 5))
        self.assertAlmostEqual(result["precision"], 0.8)
        self.assertAlmostEqual(result["recall"], 8 / 13)
        self.assertEqual((result["client_only_correct"], result["client_only_actions"]), (3, 4))
        self.assertEqual(result["late_responses_correct"], 2)
        self.assertEqual(result["late_responses"], 3)
        empty = result["traces"][-1]
        self.assertIsNone(empty["precision"])
        self.assertIsNone(empty["recall"])
        self.assertEqual(empty["client_only_correct"], 2)

    def test_response_end_routes_and_catalog_assignments_cannot_influence_predictions(self):
        trace = self.observations[0]
        baseline = assign_packets(trace["actions"], trace["packets"])
        self.assertEqual(baseline["p1"], "a1")
        misleading = copy.deepcopy(trace)
        for packet in misleading["packets"]:
            packet.update(end_ms=5000, path="/another-route", proof=["/another-route"],
                          action="a3", phase=2, expected="a3", traffic="기능 관련")
        self.assertEqual(baseline, assign_packets(misleading["actions"], misleading["packets"]))

    def test_overlap_missing_and_boundary_handling(self):
        overlap, incomplete = self.observations[2:4]
        self.assertEqual(assign_packets(overlap["actions"], overlap["packets"]),
                         {"p1": "a1", "p2": None, "p3": "a2", "p4": "a3", "p5": None})
        self.assertEqual(assign_packets(incomplete["actions"], incomplete["packets"]),
                         {"p1": None, "p2": "a1", "p3": None, "p4": None, "p5": None})
        actions = [{"id": "complete", "start_ms": 20, "end_ms": 40}, {"id": "unknown", "end_ms": 30}]
        packets = [{"id": "one", "type": "fetch", "start_ms": 25}, {"id": "two", "type": "fetch", "start_ms": 30}]
        self.assertEqual(assign_packets(actions, packets), {"one": None, "two": "complete"})

    def test_labels_must_cover_every_packet_and_refer_to_observed_gestures(self):
        trace = self.observations[0]
        labels = dict(self.labels[trace["name"]])
        del labels["p1"]
        with self.assertRaises(ValueError):
            evaluate_corpus([trace], {trace["name"]: labels})
        labels["p1"] = "another-session"
        with self.assertRaises(ValueError):
            evaluate_corpus([trace], {trace["name"]: labels})
        with self.assertRaises(ValueError):
            assign_packets(trace["actions"], [trace["packets"][0]] * 2)

    def test_walk_adapter_excludes_opening_unsent_and_uncompleted_and_redacts_evidence(self):
        walk = {"features": [{"phases": [
            {"index": 0, "kind": "open", "start_ms": 0, "end_ms": 50, "operation_completed": True},
            {"index": 1, "start_ms": 110, "end_ms": 200, "operation_completed": True, "proof": ["PRIVATE"]},
            {"index": 3, "start_ms": 220, "end_ms": 230, "operation_completed": False},
        ], "rows": [
            {"state":"response", "type":"document", "start_ms":5, "end_ms":110, "path":"PRIVATE"},
            {"state":"blocked", "type":"fetch", "start_ms":120},
            {"state":"response", "type":"xhr", "start_ms":124, "dispatch_ms":140, "end_ms":300,
             "phase":0, "traffic":"PRIVATE"},
            {"state":"response", "type":"fetch", "start_ms":125, "end_ms":202, "initiator":"prefetch"},
        ]}]}
        trace, = observations_from_walk(walk)
        self.assertNotIn("PRIVATE", str(trace))
        self.assertEqual([a["id"] for a in trace["actions"]], ["a2"])
        self.assertEqual(assign_packets(trace["actions"], trace["packets"]), {"p1":None, "p3":"a2", "p4":None})
        old = {"features": [{"phases": [{"index":0}, {"index":1}], "rows":[{"state":"response", "type":"fetch",
               "phase":1, "ms":1234, "action":"click", "traffic":"기능 관련"}]}]}
        old_trace, = observations_from_walk(old)
        self.assertIsNone(old_trace["packets"][0]["start_ms"])
        self.assertIsNone(old_trace["packets"][0]["end_ms"])
        self.assertEqual(assign_packets(old_trace["actions"], old_trace["packets"]), {"p1":None})

    def test_failed_and_skipped_steps_do_not_leave_unclosed_or_phantom_windows(self):
        from unittest.mock import patch
        from feature_walk import finish_phase, start_phase
        result, current = {"phases":[]}, {"_clock_origin_ns":1_000_000}
        with patch("feature_walk.time.monotonic_ns", side_effect=[2_000_000, 4_000_000, 5_000_000, 7_000_000]):
            start_phase(result, current, 0, "화면 열기", [])
            current["_window"]["operation_completed"] = True
            finish_phase(current)
            # Optional step 1 was unavailable. The second action timed out.
            start_phase(result, current, 2, "Lookup", [])
            finish_phase(current)
            finish_phase(current)
        self.assertEqual([(p["index"],p["start_ms"],p["end_ms"],p["operation_completed"]) for p in result["phases"]],
                         [(0,1,3,True),(2,4,6,False)])


class ObservedNetworkTimingTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_clock_keeps_late_response_on_request_start_and_excludes_unsent(self):
        import asyncio
        from threading import Event
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from feature_walk import Gate, finish_phase, start_phase

        gate = Gate("http://localhost", 2)
        result = {"rows": [], "phases": []}
        current = {"id": "case"}
        entered, release = Event(), Event()

        def exchange(*_):
            entered.set()
            if not release.wait(3):
                raise TimeoutError("fixture did not release response")
            return 200, {}, b"[]", {}

        def route(path):
            request = SimpleNamespace(url="http://localhost" + path, method="GET", resource_type="fetch",
                                      post_data_buffer=None, headers={})
            return SimpleNamespace(request=request, abort=AsyncMock(), fulfill=AsyncMock())

        start_phase(result,current,1,"List",[])
        current["_window"]["operation_completed"] = True
        with patch("feature_walk.exchange", side_effect=exchange):
            job = asyncio.create_task(gate.handle(route("/list"), {"/list"}, result["rows"], current))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait,2))
                finish_phase(current)
                start_phase(result,current,2,"Toggle",[])
                current["_window"]["operation_completed"] = True
            finally:
                release.set()
                await job
        await gate.handle(route("/not-permitted"), {"/list"}, result["rows"], current)
        finish_phase(current)
        received, blocked = result["rows"]
        self.assertLessEqual(received["start_ms"], received["dispatch_ms"])
        self.assertLessEqual(received["dispatch_ms"], result["phases"][0]["end_ms"])
        self.assertGreaterEqual(received["end_ms"], result["phases"][1]["start_ms"])
        self.assertEqual(received["ms"], round(received["end_ms"] - received["dispatch_ms"]))
        self.assertEqual(blocked["state"], "blocked")
        self.assertNotIn("dispatch_ms", blocked)
        self.assertNotIn("end_ms", blocked)
        trace, = observations_from_walk({"features": [result]})
        self.assertEqual(assign_packets(trace["actions"], trace["packets"]), {"p1": "a1"})
