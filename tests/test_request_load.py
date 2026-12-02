"""Offline regression tests for exact overlap, coverage and report limits."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from request_load import build_request_load


BASE = 1_800_000_000_000_000
HOST = "app.example.test"
OTHER = "edge.example.test"


def event(identifier, tool, first, end, status=200, host=HOST, **more):
    return {"id": identifier, "tool": tool, "host": host, "startUs": BASE + first, "endUs": BASE + end,
            "status": status, **more}


class RequestLoadTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.results = Path(temp.name)

    def shard(self, tool, events=(), group="00"):
        path = self.results / f"request_load_{tool}_{group}.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in events), encoding="utf-8")
        return path

    def read(self, *, targets=(HOST, OTHER), **options):
        return build_request_load(self.results, targets, **options)

    def test_measured_overlap_per_bin_host_and_tool_across_workers(self):
        self.shard("katana", [event("k", "katana", 200_000, 2_000_000, 429)])
        self.shard("httpx", [event("h", "httpx", 800_000, 1_050_000, 503, host=OTHER)], group="01")
        self.shard("httpx", [event("i", "httpx", 1_000_000, 1_100_000, host=OTHER)])
        self.shard("js-download", [event("j", "js-download", 2_000_000, 2_100_000, None, outcome="timeout")])
        got = self.read(mode="full")
        self.assertFalse(got["partial"])
        self.assertEqual((got["state"], got["requests"], got["peak"], got["peakAtMs"]),
                         ("measured", 4, 3, BASE // 1000 + 1000))
        self.assertEqual(got["atPeak"], [{"tool": "katana", "count": 1}, {"tool": "httpx", "count": 2}])
        self.assertEqual([(b["peak"], b["starts"], b["http429"], b["http5xx"]) for b in got["bins"]],
                         [(2, 2, 1, 1), (3, 1, 0, 0), (1, 1, 0, 0)])
        self.assertEqual([h["peak"] for h in got["hosts"]], [2, 1])
        self.assertEqual([(got[k]) for k in ("http429", "http5xx", "errors", "timeouts")], [1, 1, 1, 1])

    def test_half_open_carry_equal_starts_and_ends_and_empty_gap(self):
        self.shard("bounded-probe", [
            event("a", "bounded-probe", 100_000, 2_000_000),
            event("b", "bounded-probe", 2_000_000, 3_000_000),
            event("c", "bounded-probe", 4_000_000, 4_000_000)])
        got = self.read(mode="bounded-probe", expected_workers=1)
        self.assertEqual(got["peak"], 1)
        self.assertEqual(got["zeroDuration"], 1)
        self.assertEqual([b["peak"] for b in got["bins"]], [1, 1, 1, 0, 0])
        self.assertEqual(got["bins"][1]["peakAtMs"], BASE // 1000 + 1000)
        self.assertEqual([b["starts"] for b in got["bins"]], [1, 0, 1, 0, 1])

    def test_distinguishes_archive_legacy_unmeasured_and_complete_empty(self):
        self.assertIsNone(self.read())
        self.assertEqual(build_request_load(None, (), mode="collect")["state"], "archive-only")
        absent = self.read(mode="full", screenshots=True, bookshop=True, expected_workers=20)
        self.assertEqual(absent["state"], "no-data")
        self.assertEqual(absent["missingShards"], 60)
        self.assertIn("gowitness", absent["unmeasuredTools"])
        self.shard("bounded-probe")
        empty = self.read(mode="bounded-probe", expected_workers=1)
        self.assertEqual((empty["state"], empty["partial"], empty["requests"]), ("empty", False, 0))
        self.shard("httpx", [event("h", "httpx", 0, 1000)])
        self.assertEqual(self.read(mode="bounded-probe")["requests"], 0)
        self.assertEqual(self.read(mode="collect")["requests"], 0)

    def test_dedup_conflicts_truncated_file_and_privacy(self):
        first = event("a", "httpx", 1, 5)
        conflict = event("conflict", "httpx", 2, 3)
        path = self.shard("httpx", [first, first, conflict, dict(conflict, status=403),
                                    dict(first, id="e", host="https://secret.example.test/private"),
                                    dict(first, id="e", host="private.example.test"),
                                    dict(first, id="e", host="example.test"),
                                    dict(first, id="f", outcome="failed", status=503),
                                    dict(first, id="bad", endUs=BASE - 1),
                                    dict(first, id="\ud800"), {"type": "coverage", "tool": "httpx", "omitted": 3}])
        with path.open("ab") as stream:
            stream.write(b"x" * 5000 + b"\n{" )
        path.with_suffix(".jsonl.partial").touch()
        got = self.read(mode="full", targets=("*.example.test", "!private.example.test"))
        self.assertEqual((got["requests"], got["duplicates"], got["invalidEvents"], got["filteredEvents"]),
                         (2, 1, 5, 3))
        self.assertEqual((got["partialShards"], got["omittedEvents"], got["errors"], got["http5xx"]), (1, 3, 1, 1))
        self.assertTrue(got["partial"])
        self.assertNotIn("private", json.dumps(got))
        self.assertNotIn("secret", json.dumps(got))

    def test_limit_keeps_global_peak_and_carries_between_coarse_buckets(self):
        events = [event(str(i), "katana", 0, 20 * 86400 * 1_000_000, host=f"h{i}.example.test") for i in range(10)]
        self.shard("katana", events)
        with patch("request_load.MAX_HOST_ROWS", 3):
            got = self.read(targets=("*.example.test",))
        self.assertEqual((got["peak"], got["hostsOmitted"]), (10, 7))
        self.assertGreater(got["bucketSeconds"], 1)
        self.assertLessEqual(len(got["bins"]), 360)
        self.assertTrue(all(b["peak"] == 10 for b in got["bins"]))
        self.assertEqual(sum(b["starts"] for b in got["bins"]), 10)
