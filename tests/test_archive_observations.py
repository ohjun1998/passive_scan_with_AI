import json
import unittest

from archive_observations import MAX_PARAMETER_NAMES, normalize_records


class ArchiveObservationTests(unittest.TestCase):
    def test_keeps_name_sets_not_values_canonical_ports_and_duplicate_counts(self):
        host = "shop.example.test"
        captured = ["HTTPS://SHOP.example.test:443/search?q=lamp&q=table#fragment",
                    "https://shop.example.test/search?q=another",
                    "https://shop.example.test/search?page=2&q=lamp",
                    "https://shop.example.test/search?q=lamp&page=3",
                    "https://shop.example.test/search?category=light",
                    "https://shop.example.test:444/search?q=something",
                    "http://shop.example.test:80/search", "  "]
        data = normalize_records(captured, host)
        self.assertEqual(data["urls"], ["http://shop.example.test/search", "https://shop.example.test/search",
                                        "https://shop.example.test:444/search"])
        self.assertEqual((data["inputCount"], data["acceptedCount"], data["rejectedCount"]), (7, 7, 0))
        rows = [r for r in data["records"] if r["url"] == "https://shop.example.test/search"]
        self.assertEqual([(r["keys"], r["count"]) for r in rows],
                         [(["category"], 1), (["page", "q"], 2), (["q"], 2)])
        self.assertTrue(all(r["provider"] is None and r["firstArchive"] is None for r in rows))
        for value in ["lamp", "light", "another", "fragment", "something"]:
            self.assertNotIn(value, json.dumps(data))

    def test_omits_unsafe_names_values_unknown_providers_and_fragments(self):
        raw = ("https://EXAMPLE.test./path?token=SECRET&user%40example.test=secret&"
               "AKIAABCDEFGHIJKLMNOP=x&arbitrary-bare-value&invalid%FF=0&"
               "89abcdef-0123-abcd-8abc-0123456789ab=value&%EA%B2%80%EC%83%89=hidden&foo%5B%5D=bar")
        data = normalize_records([{"url": raw, "provider": "private@example.test", "timestamp": "bad time"}],
                                 "example.test")
        row = data["records"][0]
        self.assertEqual(row["keys"], ["foo[]", "token", "검색"])
        self.assertTrue(row["keysRedacted"])
        self.assertIsNone(row["provider"])
        for private in ["SECRET", "user", "private@", "AKIA", "arbitrary-bare", "89abcdef", "invalid%FF"]:
            self.assertNotIn(private, json.dumps(data))

    def test_structured_provider_and_date_bounds_are_not_assumed_for_plain_urls(self):
        url = "https://example.test/"
        data = normalize_records([url,
                                  {"original": url, "provider": "wayback", "timestamp": "20230905040302"},
                                  json.dumps({"url": url, "provider": "Internet Archive",
                                              "timestamp": "2024-01-01T01:00:00+01:00"}),
                                  {"url": url, "provider": "wayback", "timestamp": "2025-01-01"},
                                  {"url": url, "provider": "Common Crawl", "timestamp": "bad"}], "example.test")
        upstream = {r["provider"]: r for r in data["records"]}
        self.assertEqual(set(upstream), {None, "Wayback Machine", "Common Crawl"})
        self.assertEqual(upstream["Wayback Machine"]["count"], 3)
        self.assertEqual(upstream["Wayback Machine"]["firstArchive"], "2023-09-05T04:03:02+00:00")
        self.assertEqual(upstream["Wayback Machine"]["lastArchive"], "2024-01-01T00:00:00+00:00")
        self.assertIsNone(upstream["Common Crawl"]["firstArchive"])
        self.assertIsNone(upstream[None]["lastArchive"])

    def test_rejects_wrong_host_userinfo_invalid_authority_and_unbounded_names(self):
        rows = ["https://example.test@outsider.test/x", "https://name@example.test/x", "https://child.example.test/",
                "https://example.test:99999/a", "file://example.test/a", "https://example.test/line\nbreak",
                "{\"url\":", None, "https://outsider.test/?scope=example.test"]
        query = "&".join("field" + str(i) + "=hidden" for i in range(MAX_PARAMETER_NAMES + 3))
        data = normalize_records([*rows, "https://example.test/path?" + query], "example.test")
        self.assertEqual(data["acceptedCount"], 1)
        self.assertEqual(data["rejectedCount"], len(rows))
        self.assertEqual(len(data["records"][0]["keys"]), MAX_PARAMETER_NAMES)
        self.assertTrue(data["records"][0]["keysRedacted"])
