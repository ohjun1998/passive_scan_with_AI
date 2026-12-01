import unittest

from domain_scope import allowed_host, scope_ct_filter, scope_decision, scope_inventory, scope_policy_fingerprint


class ProgramScopeTests(unittest.TestCase):
    def test_wildcard_requires_descendant_and_apex_needs_exact_rule(self):
        self.assertEqual(scope_decision("example.org", "*.example.org")["state"], "review")
        self.assertEqual(allowed_host("Example.ORG.", "example.org"), "example.org")
        self.assertEqual(allowed_host("a.b.example.org", "*.example.org"), "a.b.example.org")
        with self.assertRaises(ValueError):
            allowed_host("example.org", "*.example.org")
        self.assertEqual(scope_decision("api.notexample.org", "*.example.org")["state"], "review")

    def test_exclusions_precede_any_inclusion_without_excluding_wildcard_apex(self):
        rules = "*.example.org\n!*.internal.example.org\n!billing.example.org\nx.internal.example.org"
        for name in ("x.internal.example.org", "billing.example.org"):
            with self.subTest(name=name):
                self.assertEqual(scope_decision(name, rules)["state"], "excluded")
                with self.assertRaises(ValueError):
                    allowed_host(name, rules)
        self.assertEqual(scope_decision("internal.example.org", rules)["state"], "in_scope")
        with self.assertRaises(ValueError):
            allowed_host("x.example.org", "*.example.org\n!*.in valid")

    def test_assets_are_public_observations_or_explicit_local_rules(self):
        rules = "example.org\n*.example.org\napi.example.org\n!docs.example.org\nprivate.other.test\n*.other.test"
        result = scope_inventory("example.org", rules, [
            {"host": "api.example.org", "source": "archive"}, {"host": "API.example.org.", "source": "CT"},
            {"host": "api.example.org", "source": "archive"}, {"host": "docs.example.org", "source": "inventory"},
            "private.other.test", {"host": "bad input"}, {"host": "*.malformed"},
        ])
        assets = {r["host"]: r for r in result["assets"]}
        self.assertEqual(assets["api.example.org"]["sources"], ["CT", "archive"])
        self.assertTrue(assets["example.org"]["requested"])
        self.assertFalse(assets["example.org"]["observed"])
        self.assertEqual(assets["docs.example.org"]["state"], "excluded")
        self.assertEqual(assets["private.other.test"]["state"], "review")
        self.assertFalse(assets["private.other.test"]["rule"])
        self.assertNotIn("private.other.test", result["rules"])
        self.assertNotIn("*.other.test", str(result))

    def test_nearest_wildcard_keeps_neighboring_programs_private(self):
        rules = "*.example.org\n*.store.example.org\nallowed.store.example.org\nadmin.example.org"
        result = scope_inventory("shop.store.example.org", rules)
        self.assertEqual(result["namespace"], "store.example.org")
        self.assertNotIn("admin.example.org", str(result))
        self.assertIn("*.example.org", result["rules"])
        assets = {r["host"]: r for r in result["assets"]}
        self.assertFalse(assets["allowed.store.example.org"]["observed"])
        self.assertEqual(assets["shop.store.example.org"]["rule"], "*.store.example.org")
        self.assertNotIn("store.example.org", assets)

    def test_fingerprint_changes_only_on_relevant_policy_or_target_changes(self):
        base = "*.example.org\n*.store.example.org\n!blocked.store.example.org"
        a = scope_policy_fingerprint("web.store.example.org", base)
        same = "!blocked.store.example.org\n# memo\n*.EXAMPLE.org\n*.store.example.org\nprivate.other.test"
        self.assertEqual(a, scope_policy_fingerprint("web.store.example.org", same))
        self.assertNotEqual(a, scope_policy_fingerprint("other.store.example.org", base))
        self.assertNotEqual(a, scope_policy_fingerprint("web.store.example.org", base + "\n!extra.store.example.org"))
        self.assertNotEqual(a, scope_policy_fingerprint("web.store.example.org", base.replace("*.example.org", "")))

    def test_inherited_wildcard_can_decide_narrower_namespace_apex(self):
        rules = "*.example.org\n*.store.example.org\nprivate.other.test"
        result = scope_inventory("web.store.example.org", rules, ["store.example.org", "private.other.test"])
        assets = {r["host"]: r for r in result["assets"]}
        self.assertEqual(assets["store.example.org"]["state"], "in_scope")
        self.assertIn(assets["store.example.org"]["rule"], result["rules"])
        self.assertEqual(assets["private.other.test"]["state"], "review")

    def test_reenrichment_of_saved_rows_uses_disclosed_policy_and_observations(self):
        rules = "*.store.example.org\n*.example.org\nsibling.example.org\nunobserved.store.example.org"
        requested = "web.store.example.org"
        prior = scope_inventory(requested, rules, [{"host": requested, "source": "OpenAPI"}])
        new = [{"host": "store.example.org", "source": "HAR"}]
        combined = scope_inventory(requested, "\n".join(prior["rules"]), [*prior["assets"], *new])
        self.assertEqual(combined, scope_inventory(requested, rules, [{"host": requested, "source": "OpenAPI"}, *new]))
        self.assertNotIn("sibling.example.org", str(combined))

    def test_named_program_reports_disjoint_exact_hosts_and_preserves_global_exclusions(self):
        policy = """!internal.shop.example.org
!private.unrelated.test
# program: Store Korea
shop.example.org
api.partner.test
*.shop.example.org
!billing.shop.example.org
# program: Unrelated
private.unrelated.test
admin.other.test"""
        requested = "shop.example.org"
        names = [{"host": n, "source": "HAR"} for n in ["api.partner.test", "help.shop.example.org", "admin.other.test"]]
        scope = scope_inventory(requested, policy, names)
        self.assertEqual(scope["program"], "Store Korea")
        self.assertNotIn("private.unrelated.test", str(scope))
        self.assertNotIn("Unrelated", str(scope))
        assets = {r["host"]: r for r in scope["assets"]}
        self.assertEqual(assets["api.partner.test"]["state"], "in_scope")
        self.assertEqual(assets["help.shop.example.org"]["state"], "in_scope")
        self.assertEqual(assets["billing.shop.example.org"]["state"], "excluded")
        self.assertEqual(assets["internal.shop.example.org"]["state"], "excluded")
        self.assertEqual(assets["admin.other.test"]["state"], "review")
        self.assertFalse(assets["admin.other.test"]["rule"])
        self.assertEqual(scope_inventory(requested, "\n".join(scope["rules"]), names), scope)
        self.assertEqual(scope_policy_fingerprint(requested, policy),
                         scope_policy_fingerprint(requested, "\n".join(scope["rules"])))
        with self.assertRaises(ValueError):
            allowed_host("internal.shop.example.org", policy)

    def test_shared_hostname_between_named_programs_is_ambiguous(self):
        policy = "shared.example.org\n# program: A\nshared.example.org\n# program: B\n*.example.org"
        self.assertEqual(scope_decision("shared.example.org", policy)["state"], "review")
        with self.assertRaises(ValueError):
            allowed_host("shared.example.org", policy)
        with self.assertRaises(ValueError):
            scope_inventory("shared.example.org", policy)
        rules = "# program: A\na.example.org\n!b.test\n# program: B\nb.test"
        self.assertEqual(allowed_host("b.test", rules), "b.test")

    def test_named_ct_filters_exact_assets_wildcards_and_exclusions(self):
        policy = ("# program: A\nshop.example.org\napi.partner.test\n*.assets.example.org\n!blocked.assets.example.org"
                  "\n# program: B\nstaff.partner.test")
        visible = scope_ct_filter("shop.example.org", policy)
        self.assertTrue(visible("api.partner.test"))
        self.assertTrue(visible("a.assets.example.org"))
        for host in ["x.api.partner.test", "blocked.assets.example.org", "assets.example.org", "staff.partner.test"]:
            self.assertFalse(visible(host))
        scope = scope_inventory("shop.example.org", policy, [
            {"host": "api.partner.test", "source": "crt-sh"}, {"host": "staff.partner.test", "source": "crt-sh"}])
        self.assertNotIn("staff.partner.test", str(scope))
        self.assertEqual(next(r["sources"] for r in scope["assets"] if r["host"] == "api.partner.test"), ["crt-sh"])

    def test_global_ancestor_exclusion_not_applied_to_other_program_assets_after_roundtrip(self):
        policy = "!*.partner.test\n# program: Store\nshop.example.org\napi.partner.test\n# program: Other\nother.partner.test"
        scope = scope_inventory("shop.example.org", policy, ["other.partner.test"])
        self.assertEqual(next(r["state"] for r in scope["assets"] if r["host"] == "api.partner.test"), "excluded")
        self.assertEqual(next(r["state"] for r in scope["assets"] if r["host"] == "other.partner.test"), "review")
        self.assertEqual(scope_inventory("shop.example.org", "\n".join(scope["rules"]), ["other.partner.test"]), scope)


if __name__ == "__main__":
    unittest.main()
