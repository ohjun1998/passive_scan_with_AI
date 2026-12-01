import json
import unittest
from unittest.mock import patch

from host_archive_sources import collector_payload


class HostSourceTests(unittest.TestCase):
    def test_cross_domain_certificate_in_named_program(self):
        rules = "# program: Shop\nshop.example.test\napi.partner.test\n# program: Other\nunrelated.test"
        cert = {"name_value": "shop.example.test\napi.partner.test\nunrelated.test"}
        with patch("host_archive_sources.index_json", return_value=[cert]):
            result = collector_payload("crt-sh", "shop.example.test", rules)
        self.assertEqual(result["assetNames"], ["api.partner.test", "shop.example.test"])
        self.assertEqual(result["acceptedCount"], 1)

    def test_cdx_preserves_only_real_provider_evidence_and_reports_truncation(self):
        reply = [["timestamp", "original"], ["20260102000000", "https://app.example.test/p?q=private"],
                 ["20260103000000", "https://app.example.test/extra"]]
        with patch("host_archive_sources.index_json", return_value=reply) as lookup, patch("host_archive_sources.MAX_CDX", 1):
            result = collector_payload("wayback-cdx", "app.example.test", "*.example.test")
        self.assertEqual(result["state"], "partial")
        self.assertEqual(result["detail"], "limit")
        self.assertEqual(result["records"][0]["provider"], "Wayback Machine")
        self.assertTrue(result["records"][0]["firstArchive"].startswith("2026-01-02"))
        self.assertNotIn("private", json.dumps(result))
        self.assertEqual(lookup.call_args.args[1]["matchType"], "host")
        self.assertEqual(lookup.call_args.args[0], "https://web.archive.org/cdx/search/cdx")

    def test_ct_only_observes_policy_namespace_names_without_expanding_or_fetching(self):
        data = [{"common_name": "app.example.test",
                 "name_value": "app.example.test\napi.example.test\n*.example.test\nother.test"},
                {"name_value": "unrelated.example.test"}]
        with patch("host_archive_sources.index_json", return_value=data) as lookup:
            result = collector_payload("crt-sh", "app.example.test", "*.example.test\n!api.example.test")
        self.assertEqual(lookup.call_count, 1)
        self.assertEqual(result["assetNames"], ["api.example.test", "app.example.test"])
        self.assertEqual((result["inputCount"], result["acceptedCount"], result["rejectedCount"]), (2, 1, 1))
        self.assertNotIn("other.test", json.dumps(result))
        self.assertEqual(result["urls"], [])

    def test_source_outcomes_and_unauthorized_input(self):
        with patch("host_archive_sources.index_json", return_value=[]):
            empty = collector_payload("wayback-cdx", "app.example.test", "app.example.test")
        with patch("host_archive_sources.index_json", side_effect=TimeoutError):
            failed = collector_payload("wayback-cdx", "app.example.test", "app.example.test")
        with patch("host_archive_sources.index_json") as lookup:
            missing = collector_payload("crt-sh", "app.example.test", "app.example.test", missing=True)
            with self.assertRaises(ValueError):
                collector_payload("crt-sh", "app.example.test", "!app.example.test\n*.example.test")
            lookup.assert_not_called()
        self.assertEqual((empty["state"], failed["state"], missing["detail"]), ("ok", "failed", "missing_artifact"))
