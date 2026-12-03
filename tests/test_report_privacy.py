"""Offline shared-export privacy and URL identity tests."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import parse_qsl, quote, urlsplit

from report_dashboard import read_dashboard
from report_privacy import ShareRedactor, has_private_query
from txt_to_excel import build_advanced_excel_report


class SharedReportPrivacyTests(unittest.TestCase):
    def test_embedded_links_structured_queries_and_references(self):
        token = "sample-private-field"
        address = "https://app.example/account?token=" + token + "&page=9"
        nested = "https://archive.example/?next=" + quote(address, safe="")
        value = {"urls": [address, nested], "evidence": "GET " + address + " HTTP/1.1",
                 "byUrl": {address: 1},
                 "query": [{"key": "token", "value": token}, {"key": "page", "value": "9"}],
                 "params": {"X-API-Key": token, "language": "ko"}}
        redactor = ShareRedactor()
        shared = redactor.redact_payload(value)
        self.assertNotIn(token, json.dumps(shared))
        public = shared["urls"][0]
        self.assertIn(public, shared["evidence"])
        self.assertIn(public, shared["byUrl"])
        self.assertEqual(parse_qsl(urlsplit(shared["urls"][1]).query)[0][1], public)
        alias = dict(parse_qsl(urlsplit(public).query))["token"]
        self.assertEqual(shared["query"], [{"key": "token", "value": alias}, {"key": "page", "value": "9"}])
        self.assertEqual(shared["params"], {"X-API-Key": alias, "language": "ko"})
        self.assertEqual(redactor.redact_payload({"params": {"access_token": [token, token]}}),
                         {"params": {"access_token": [alias, alias]}})
        self.assertEqual(redactor.redact_payload({"query": [["token", token], ["page", "9"]]}),
                         {"query": [["token", alias], ["page", "9"]]})
        self.assertEqual(shared, ShareRedactor().redact_payload(shared))
        self.assertIn(token, value["urls"][0])

    def test_encoded_names_distinct_spellings_fragments_and_empty_values(self):
        redactor = ShareRedactor()
        prefix = "https://app.example/?access%5Ftoken="
        urls = [prefix + v for v in ("one", "%6Fne", "two", "")]
        shared = [redactor.redact_text(url) for url in urls]
        self.assertEqual(len(set(shared)), 4)
        self.assertEqual(shared, [redactor.redact_text(url) for url in urls])
        self.assertEqual(shared[-1], urls[-1])
        self.assertTrue(all(has_private_query(u) for u in urls[:3] + shared[:3]))
        self.assertFalse(has_private_query(urls[-1]))
        self.assertFalse(has_private_query("/search?keynote=public&page=1"))
        self.assertNotEqual(shared[0], ShareRedactor().redact_text(urls[0]))
        fragment = "/page#ID_TOKEN=testing%20only&amp;lang=ko"
        self.assertTrue(has_private_query(fragment))
        self.assertNotIn("testing", redactor.redact_text(fragment))
        self.assertIn("&amp;lang=ko", redactor.redact_text(fragment))

    def test_generator_masks_every_public_export_and_retains_private_database_urls(self):
        sentinel = "fixture_private_only"
        urls = ["https://app.example/asset?token=" + sentinel + str(i) + "&page=7" for i in range(2)]
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "targets.txt").write_text("app.example\n", encoding="utf-8")
            (work / "results").mkdir()
            (work / "results/app.example_gau_00.txt").write_text("\n".join(urls), encoding="utf-8")
            out = work / "reports"
            html = build_advanced_excel_report(workspace=work, output_dir=out, offline=True, include_excel=False)
            public = next(out.glob("postman_collection_*.json")).read_text(encoding="utf-8")
            self.assertNotIn(sentinel, public)
            postman = json.loads(public)["item"][0]["item"]
            addresses = set()
            for item in postman:
                address = item["request"]["url"]
                self.assertEqual(parse_qsl(urlsplit(address["raw"]).query),
                                 [(q["key"], q["value"]) for q in address["query"]])
                self.assertTrue(address["query"][0]["value"].startswith("REDACTED-"))
                self.assertEqual(address["query"][1]["value"], "7")
                addresses.add(address["raw"])
            self.assertEqual(len(addresses), 2)
            self.assertNotIn(sentinel, html.read_text(encoding="utf-8"))
            report = read_dashboard(html)[0]
            self.assertNotIn(sentinel, json.dumps(report))
            self.assertEqual(len({v[0] for v in report["urls"]}), 2)
            with sqlite3.connect(out / "recon_history.db") as db:
                self.assertEqual({u for u, in db.execute("SELECT url FROM master_urls")}, set(urls))
