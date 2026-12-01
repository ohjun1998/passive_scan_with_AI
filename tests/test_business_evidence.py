import json
import unittest

from business_evidence import (attach_archive_evidence, build_business_evidence, merge_business_evidence,
                               validate_business_evidence)


HOST = "billing.example"
ORIGIN = "https://" + HOST


def enc(data):
    return json.dumps(data, ensure_ascii=False).encode()


def spec(paths, servers=None):
    return {"openapi": "3.1.0", "servers": [{"url": ORIGIN}] if servers is None else servers,
            "paths": {p: {m: {"tags": [name]} for m, name in methods} for p, methods in paths.items()}}


def receipt(url, method="GET", status=200):
    return {"request": {"url": url, "method": method, "headers": [{"name": "Authorization", "value": "never-export-me"}],
                        "postData": {"text": "never-export-me"}},
            "response": {"status": status, "content": {"text": "never-export-me"}},
            "pageref": "never-export-me"}


def har(*rows):
    return enc({"log": {"entries": list(rows)}})


class EvidenceTests(unittest.TestCase):
    def test_imports_mixed_files_in_any_order_and_links_receipts_without_values(self):
        files = {"old.har": har(receipt(ORIGIN+"/api/bills/123456?token=never-export-me"),
                                receipt(ORIGIN+"/private/never-export-me"), receipt("https://other.example/path")),
                 "help.html": b'<h1>Billing</h1><p>never-export-me</p>',
                 "api.json": enc(spec({"/api/bills/{id}": [("get", "Billing")]})),
                 "bind.json": enc({"passiveEvidence": 1, "documents": [{"file":"help.html", "business":"Billing",
                                        "url":ORIGIN+"/help/bills?token=never-export-me", "kind":"help"}]}),
                 "scope.json": enc({"hosts":["ignored.example"]})}
        archive = [ORIGIN+"/api/bills/789?token=never-export-me"]
        result = build_business_evidence(HOST, files, archive)
        self.assertEqual(len(result["groups"]), 1)
        group = result["groups"][0]
        self.assertEqual(group["name"], "Billing")
        self.assertEqual({e["kind"] for e in group["evidence"]}, {"manual","help"})
        self.assertEqual(group["operations"][0]["path"], "/api/bills/{id}")
        rows = group["operations"][0]["evidence"]
        self.assertEqual([e["basis"] for e in rows], ["documented","observed","inferred"])
        self.assertEqual(rows[1]["locator"], "entry 1")
        self.assertEqual(rows[1]["status"], 200)
        self.assertEqual(len({e["id"] for e in rows}), 3)
        self.assertEqual(len(result["sources"]), 4)
        self.assertEqual(result["unassigned"][0]["path"], "")
        self.assertNotIn("never-export-me", str(result))
        self.assertNotIn("123456", str(result))
        self.assertNotIn("789", str([e["locator"] for e in rows]))
        self.assertEqual(attach_archive_evidence(HOST, result, archive), result)
        self.assertEqual(merge_business_evidence(HOST, result, result), result)

    def test_help_canonical_and_spec_binding(self):
        files = {"api.json": enc(spec({"/list":[("get","Payments")]}, servers=[{"url":"/v2"}])),
                 "help.html": f'<link rel="canonical" href="{ORIGIN}/support"><title>Payments</title>'.encode(),
                 "meta.json": enc({"passiveEvidence":1, "documents":[
                     {"file":"api.json", "url":ORIGIN+"/docs/api.json"},
                     {"business":"Payments", "url":ORIGIN+"/help/send", "operations":[{"method":"POST","path":"/pay"}]}]})}
        result = build_business_evidence(HOST, files)
        group = result["groups"][0]
        self.assertEqual({op["path"] for op in group["operations"]}, {"/v2/list", "/pay"})
        self.assertEqual({e["kind"] for e in group["evidence"]}, {"archive_page", "manual"})

    def test_conflicting_document_templates_and_cross_origin_stay_separate(self):
        data = spec({"/orders/{id}":[("get","First")], "/orders/{name}":[("get","Second")],
                     "/orders/current":[("get","Current"), ("post","Create")]})
        content = {"api.json":enc(data), "net.har":har(receipt(ORIGIN+"/orders/abc"), receipt(ORIGIN+"/orders/current"),
                  receipt(ORIGIN+":9443/orders/current"), receipt("http://"+HOST+"/orders/current"),
                  receipt("https://user:pw@"+HOST+"/orders/current"), receipt(ORIGIN+"/orders/current",status=0))}
        result = build_business_evidence(HOST, content, [ORIGIN+"/orders/current",ORIGIN+"/orders/z"])
        self.assertEqual(len(result["unassigned"]), 3)
        flat = [e for g in result["groups"] for op in g["operations"] for e in op["evidence"]]
        self.assertEqual([e["kind"] for e in flat].count("har"), 1)
        self.assertNotIn("archive_url", [e["kind"] for e in flat])

    def test_browser_report_distinguishes_verified_click_and_coincident_fetch(self):
        phase = {"index":1, "activity":"Balances", "proof":[{"method":"GET","path":"/api/balances","matches":["read-002"]}]}
        rows = [{"id":"read-002","method":"GET","path":"/api/balances","state":"response","status":200,"phase":1},
                {"id":"read-003","method":"GET","path":"/side/private-slug","state":"response","status":200,"phase":1},
                {"id":"read-004","method":"POST","path":"/api/remove","state":"blocked","phase":1}]
        walk = {"origin":ORIGIN,"features":[{"name":"account","phases":[phase],"rows":rows}]}
        payload = {"schema":1,"runs":[{"featureWalk":walk}]}
        page = b'<script type="application/json" id="report-data">'+enc(payload)+b'</script>'
        result = build_business_evidence(HOST, {"r.html":page, "net.har":har(receipt(ORIGIN+"/api/balances"))})
        op = result["groups"][0]["operations"][0]
        self.assertEqual(result["groups"][0]["name"], "Balances")
        self.assertEqual([e["kind"] for e in op["evidence"]], ["browser","har"])
        self.assertIn("read-002",op["evidence"][0]["locator"])
        self.assertEqual(len(result["unassigned"]), 1)
        self.assertNotIn("private-slug",str(result))

    def test_saved_ai_candidate_cites_only_the_matched_public_ui_record(self):
        ui = {"unmatched": [{"on":["home"], "audience":"public"}, {"on":["account"], "audience":"customer"}],
              "groups": [{"name":"Catalog", "audience":"public", "indices":[0,1,80]},
                         {"name":"Hidden", "audience":"customer", "indices":[1]}]}
        walk = {"origin":ORIGIN,"inventory":ui,"features":[]}
        data = enc({"schema":1,"runs":[{"featureWalk":walk}]})
        g = build_business_evidence(HOST, {"prior.json":data})["groups"]
        self.assertEqual(len(g),1)
        self.assertEqual(g[0]["operations"],[])
        self.assertEqual(len(g[0]["evidence"]),1)
        self.assertEqual((g[0]["evidence"][0]["basis"],g[0]["evidence"][0]["locator"]),("inferred","site 1, UI element 1"))

    def test_bad_documents_and_injected_fields(self):
        files={"bad.json":b'{}', "broken.json":b'{', "other.html":b'<body>Private</body>'}
        result=build_business_evidence(HOST,files)
        self.assertEqual([s["state"] for s in result["sources"]],["error","error","unbound"])
        with self.assertRaises(ValueError):
            validate_business_evidence(HOST,{**result,"headers":{"Authorization":"abc"}})
        with self.assertRaises(ValueError):
            build_business_evidence(HOST,[("../a.json",b'{}')])
        with self.assertRaises(ValueError):
            build_business_evidence(HOST,[("a.json",b'{}'),("A.json",b'{}')])

    def test_tagged_yaml_available_or_source_status(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("Optional PyYAML unavailable")
        raw=yaml.safe_dump(spec({"/list":[("get","Payments")]})).encode()
        r=build_business_evidence(HOST,{"api.yaml":raw,"tag.yaml":b'!!python/object/apply:os.system ["false"]'})
        self.assertEqual(r["groups"][0]["name"],"Payments")
        self.assertEqual(r["sources"][1]["state"],"error")

    def test_later_conflicting_document_no_longer_claims_an_observed_link(self):
        old = build_business_evidence(HOST, {"one.json":enc(spec({"/users":[("get","Management")]})),
                                            "events.har":har(receipt(ORIGIN+"/users"))}, [ORIGIN+"/users"])
        new = build_business_evidence(HOST, {"two.json":enc(spec({"/users":[("get","Profiles")]}))})
        merged = merge_business_evidence(HOST, old, new)
        self.assertEqual(len(merged["unassigned"]),1)
        for group in merged["groups"]:
            self.assertEqual([e["kind"] for e in group["operations"][0]["evidence"]],["openapi"])

    def test_reimport_with_documentation_resolves_previous_unassigned(self):
        network = {"capture.har":har(receipt(ORIGIN+"/orders/42"))}
        first = build_business_evidence(HOST, network)
        second = build_business_evidence(HOST, {**network, "api.json":enc(spec({"/orders/{id}":[("get","Orders")]}))})
        merged = merge_business_evidence(HOST, first, second)
        self.assertEqual(merged["unassigned"], [])
        self.assertEqual(len(merged["sources"]), 2)
