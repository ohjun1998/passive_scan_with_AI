import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from feature_walk import JSON_CHECK_LIMIT, apply_activity_labels, catalog, check_json_list


CATALOGS = Path(__file__).resolve().parents[1] / "feature-catalogs"


def schema_for(app, feature):
    return next(f["open_json_list"] for f in catalog(CATALOGS / f"{app}.json")["features"] if f["id"] == feature)


POSTS = schema_for("loop", "public-posts")
LANGUAGES = schema_for("juice", "language-list")


class JsonListTests(unittest.TestCase):
    def test_body_and_values_are_not_retained(self):
        records = [{"ID": 1, "TITLE": "fixture-private-value", "CATEGORY": "general"},
                   {"ID": 2, "TITLE": "fixture-other-value", "CATEGORY": "security"}]
        actual = check_json_list(json.dumps(records).encode(), "application/json;charset=utf-8", POSTS)
        self.assertEqual((actual["state"], actual["count"]), ("nonempty", 2))
        self.assertEqual(set(actual), {"state", "count", "reason"})
        self.assertNotIn("fixture-", json.dumps(actual))

    def test_normal_empty_and_unexpected_empty(self):
        actual = check_json_list(b"[]", "application/json", POSTS)
        self.assertEqual((actual["state"], actual["count"]), ("empty", 0))
        actual = check_json_list(b"[]", "application/json", LANGUAGES)
        self.assertEqual((actual["state"], actual["count"]), ("invalid", 0))

    def test_error_wrong_mime_deep_json_and_field_failures(self):
        good = {"ID": 1, "TITLE": "ok", "CATEGORY": "general"}
        for raw, mime in [
            (b'{"error":"fixture-private"}', "application/json"),
            (b"[true]", "application/json"), (b"[{}", "application/json"),
            (b"[[NaN]]", "application/json"), (b"[]", "text/html"),
            (b"[" * 2000 + b"]" * 2000, "application/json"),
            *[(json.dumps([good, broken]).encode(), "application/json") for broken in
              ({}, {**good, "ID": True}, {**good, "TITLE": "  "})],
        ]:
            with self.subTest(raw=raw[:26], mime=mime):
                result = check_json_list(raw, mime, POSTS)
                self.assertEqual(result["state"], "invalid")
                self.assertNotIn("fixture-private", json.dumps(result))
        limit = check_json_list(b" " * (JSON_CHECK_LIMIT + 1), "application/json", POSTS)
        self.assertEqual(limit["state"], "unavailable")

    def test_pinned_language_item_contract(self):
        language = {"key": "en", "lang": "English", "percentage": 95.5, "gauge": "full"}
        valid = check_json_list(json.dumps([language]).encode(), "application/json", LANGUAGES)
        self.assertEqual((valid["state"], valid["count"]), ("nonempty", 1))
        for broken in ({**language, "percentage": True}, {**language, "lang": None}, {"key": "en"}):
            self.assertEqual(check_json_list(json.dumps([broken]).encode(), "application/json", LANGUAGES)["state"], "invalid")

    def test_catalog_schema_is_validated(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.json"
            feature = {"id": "list", "name": "List", "open": "/", "expect_url": "/"}
            for schema in ([1], {}, {"fields": {}, "allow_empty": True},
                           {"fields": {"id": "integer"}, "allow_empty": "yes"},
                           {"fields": {"id": "wrong"}, "allow_empty": False}):
                path.write_text(json.dumps({"origin": "http://localhost", "read_only": True,
                                            "features": [{**feature, "open_json_list": schema}]}))
                with self.subTest(schema=schema), self.assertRaises(ValueError):
                    catalog(path)

    def test_historical_http_success_has_no_content_verdict(self):
        profile = catalog(CATALOGS / "loop.json")
        old = {"id": "public-posts", "state": "화면 확인", "rows": [{"status": 200, "bytes": 276}]}
        walk = {"features": [old]}
        apply_activity_labels(walk, profile)
        self.assertEqual(old["json_list_check"]["state"], "unavailable")
        self.assertNotIn("count", old["json_list_check"])
        self.assertEqual(old["state"], "화면 확인")
        old["json_list_check"] = {"state": "empty", "count": 0, "reason": "fixture"}
        apply_activity_labels(walk, profile)
        self.assertEqual(old["json_list_check"]["state"], "empty")
