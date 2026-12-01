from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from archive_observations import normalize_records
from host_inventory import build_recon, enrich_report, read_archive, write_report
from recon_history import compare, snapshot


class ReconHistoryTests(unittest.TestCase):
    host = "shop.example.test"
    policy = "*.example.test\n!admin.example.test"
    earlier = "2026-11-20T12:00:00+00:00"
    later = "2026-11-23T12:00:00+00:00"

    def run_at(self, ts, inputs, policy=None):
        shards = {name: {**normalize_records(rows, self.host), "state": state}
                  for name, (state, rows) in inputs.items()}
        return build_recon(self.host, policy or self.policy, shards, ts)

    def test_public_deltas_require_comparable_scope_and_source(self):
        base = "https://" + self.host
        old = self.run_at(self.earlier, {"gau": ("ok", [base+"/catalog?q=one", base+"/old"]),
                                         "waybackurls": ("ok", [base+"/unstable"])})
        new = self.run_at(self.later, {"gau": ("ok", [base+"/catalog?q=two", base+"/catalog?sort=abc", base+"/news"]),
                                       "waybackurls": ("failed", [])})
        delta = compare(new, snapshot(old))
        self.assertFalse(delta["complete"])
        self.assertEqual(delta["newPaths"], [base+"/news"])
        self.assertEqual(delta["newSignatures"], [{"url":base+"/catalog", "keys":["sort"], "keysRedacted":False}])
        self.assertEqual(delta["notObservedPaths"], [base+"/old"])
        self.assertEqual(delta["uncertainPaths"], [base+"/unstable"])
        self.assertEqual(compare(new)["state"], "no_baseline")
        self.assertEqual(compare(old, snapshot(new))["state"], "incompatible")
        different = deepcopy(new)
        different["policyId"] = "0" * 64
        self.assertEqual(compare(different, snapshot(old))["state"], "incompatible")

    def test_unknown_historical_field_names_do_not_create_a_false_change(self):
        base = "https://" + self.host + "/catalog"
        old = self.run_at(self.earlier, {"gau": ("ok", [base+"?q=one&opaque"])})
        new = self.run_at(self.later, {"gau": ("ok", [base+"?q=two&page=2"])})
        delta = compare(new, snapshot(old))
        self.assertEqual(delta["newSignatures"], [])
        self.assertEqual(delta["uncertainPaths"], [base])

    def test_html_enrichment_keeps_partial_source_status_and_prior_delta(self):
        base = "https://" + self.host
        old = self.run_at(self.earlier, {"gau": ("ok", [base+"/guide"])})
        new = self.run_at(self.later, {"gau": ("ok", [base+"/guide?lang=privatevalue"])})
        new["comparison"] = compare(new, snapshot(old))
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, dest = root/"initial.html", root/"enriched.html"
            write_report(new, src)
            enrich_report(src, dest, [("hosts.json", json.dumps({"hosts":["admin.example.test"]}).encode())])
            read = read_archive(dest)
            self.assertEqual(read["comparison"]["newSignatures"], new["comparison"]["newSignatures"])
            self.assertEqual(read["sources"], new["sources"])
            self.assertTrue(any(h["observed"] and h["state"]=="excluded" for h in read["scope"]["assets"]))
            self.assertNotIn("privatevalue", dest.read_text(encoding="utf-8"))
