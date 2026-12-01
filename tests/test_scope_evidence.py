import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from domain_scope import scope_ct_filter, scope_inventory
from scope_evidence import evidence_hosts


def upload(name, obj):
    return (name, json.dumps(obj).encode())


class ScopeEvidenceTests(unittest.TestCase):
    def test_har_and_openapi_record_hosts_only(self):
        har = upload("a.har", {"log": {"entries": [{"request": {
            "url": "https://api.example.org:8443/a?token=DO-NOT-KEEP", "postData": {"text": "private"}}},
            {"request": {"url": "https://user:credentials@account.example.org/"}}, {"request": {"url": "/relative"}}]}})
        spec = upload("b.json", {"openapi": "3.1.0", "servers": [{"url": "https://api.example.org/v2"}], "paths": {
            "/c": {"servers": [{"url": "http://public.example.org/v2"}],
                   "get": {"servers": [{"url": "https://method.example.org:443/c"}]},
                   "example": {"servers": [{"url": "https://ignored.example.org"}]}}}})
        rows = evidence_hosts([har, spec])
        self.assertEqual({(r["host"], r["source"]) for r in rows}, {
            ("api.example.org", "OpenAPI"), ("api.example.org", "HAR"),
            ("method.example.org", "OpenAPI"), ("public.example.org", "OpenAPI")})
        self.assertNotIn("DO-NOT-KEEP", str(rows))
        self.assertNotIn("private", str(rows))

    def test_ct_is_namespace_limited_and_never_expands_wildcard_names(self):
        ct = upload("certificates.json", [{"name_value": "shop.example.org\n*.example.org\nother.test",
                                          "common_name": "evil-example.org"}])
        self.assertEqual(evidence_hosts([ct]), [])
        self.assertEqual(evidence_hosts([ct], "example.org"), [{"host": "shop.example.org", "source": "crt.sh"}])
        report = scope_inventory("example.org", "example.org\n*.example.org\nsecret.other.test",
                                 [{"host": "secret.other.test", "source": "crt.sh"}])
        self.assertNotIn("other.test", str(report))

    def test_named_program_ct_attachment_accepts_exact_second_domain(self):
        cert = upload("exports.json", [{"name_value": "shop.example.org\napi.partner.test\nstaff.partner.test"}])
        rules = "# program: Store\nshop.example.org\napi.partner.test\n# program: Other\nstaff.partner.test"
        rows = evidence_hosts([cert], scope_ct_filter("shop.example.org", rules))
        self.assertEqual([r["host"] for r in rows], ["api.partner.test", "shop.example.org"])

    def test_user_manifest_can_list_names_without_conferring_access(self):
        raw = upload("hosts.json", {"hosts": ["Example.ORG", "External.Test", {"host": "shop.example.org"}],
                                    "assets": [{"host": "shop.example.org"}], "secret": "do-not-keep"})
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "hosts.json"
            path.write_bytes(raw[1])
            rows = evidence_hosts([path])
        report = scope_inventory("example.org", "example.org\n*.example.org\nprivate.external.test", rows)
        assets = {r["host"]: r for r in report["assets"]}
        self.assertEqual(assets["external.test"]["state"], "review")
        self.assertEqual(assets["shop.example.org"]["state"], "in_scope")
        self.assertNotIn("private.external.test", str(report))
        self.assertNotIn("do-not-keep", str(report))

    def test_unrelated_documents_and_credentials_are_not_host_evidence(self):
        rows = evidence_hosts([("notes.md", b"not parsed"), upload("help.json", {"href": "https://ignore.test"}),
                               upload("swagger.json", {"swagger": "2.0", "host": "service.example.org:8443"})])
        self.assertEqual(rows, [{"host": "service.example.org", "source": "OpenAPI"}])
        with self.assertRaises(ValueError):
            evidence_hosts([("bad.har", b"not-json")])
