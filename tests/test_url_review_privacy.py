"""Conservative cross-export URL shapes, without contacting any host."""

from copy import deepcopy
import json
import unittest

from url_review_privacy import (
    MAX_PARAMETERS, MAX_PATH, MAX_SEGMENTS, sanitize_parameter_name, sanitize_path,
    sanitize_sample, validate_sample,
)


class URLReviewPrivacyTests(unittest.TestCase):
    def test_samples_keep_semantic_route_names_and_no_url_values(self):
        raw = ("https://private-user:private-password@internal.private.test:8443/"
               "api/v1/users/123/orders?accountId=private-account&token=private-token#private-fragment")
        sample = sanitize_sample(raw, "U7", "200")
        self.assertEqual(sample, {"id": "U7", "path": "/api/v1/users/{value}/orders",
                                  "parameters": ["accountId", "token"], "status": "200"})
        serialized = json.dumps(sample)
        for secret in ("private-user", "private-password", "internal.private.test", "8443", "123",
                       "private-account", "private-token", "private-fragment", "https:"):
            self.assertNotIn(secret, serialized)
        self.assertEqual(validate_sample(sample), sample)

    def test_identifiers_unknown_words_and_nested_encoding_are_masked(self):
        cases = {
            "/api/users/alice/profile": "/api/users/{value}/profile",
            "/api/users/admin/profile": "/api/users/{value}/profile",
            "/api/users/profile": "/api/users/profile",
            "/api/users/me": "/api/users/me",
            "/token/admin": "/token/{value}",
            "/verify/admin": "/verify/{value}",
            "/resetPassword/admin": "/resetPassword/{value}",
            "/reset_password/admin": "/reset_password/{value}",
            "/accessToken/profile": "/accessToken/{value}",
            "/api_key/list": "/api_key/{value}",
            "/passwordReset/admin": "/passwordReset/{value}",
            "/login/admin": "/login/{value}",
            "/userAuthService/admin": "/userAuthService/{value}",
            "/signIn/profile": "/signIn/{value}",
            "/privateToken/admin": "/privateToken/{value}",
            "/api/orders/550e8400-e29b-41d4-a716-446655440000": "/api/orders/{value}",
            "/api/alice@example.com": "/api/{value}",
            "/api/%2561lice": "/api/{value}",
            "/api/%25252fadmin": "/api/{value}",
            "/api/%2fadmin": "/api/{value}",
            "/api/%5cadmin": "/api/{value}",
            "/api/%0aadmin": "/api/{value}",
            "/api/%ZZ": "/api/{value}",
            "/api/%ff": "/api/{value}",
            "/api/홍길동": "/api/{value}",
            "/api/../admin": "/api/{value}/admin",
            "/api/%2e%2e/admin": "/api/{value}/admin",
            "/api//v1///login/": "/api/v1/login",
            "/.git/config": "/.git/config",
            "/.env": "/.env",
            "/swagger.json": "/swagger.json",
            "/getUserProfile": "/getUserProfile",
        }
        for path, expected in cases.items():
            with self.subTest(path=path):
                self.assertEqual(sanitize_path(path), expected)
                self.assertEqual(sanitize_path(expected), expected)

    def test_dynamic_parameter_names_are_masked_and_values_never_enter_samples(self):
        raw = ("https://private.example/api?userId=123&filter%5Bstatus%5D=open&"
               "john%40example.com=secret&%2561ccountId=secret&token=secret&"
               "returnUrl=https%3A%2F%2Fprivate.example%2F%3Ftoken%3Dsecret")
        sample = sanitize_sample(raw, "U1", "not inspected")
        self.assertEqual(sample["parameters"], ["accountId", "filter[status]", "returnUrl", "token", "userId", "{param}"])
        self.assertEqual(sample["status"], "unrecorded")
        for name in ("session@example.com", "users[99]", "unfamiliar", "x_0123456789abcdef", "id%25252f", "id=value", "id\n"):
            with self.subTest(name=name):
                self.assertEqual(sanitize_parameter_name(name), "{param}")
        for name in ("accountId", "token", "filter[status]", "redirect_uri", "fileName", "X-API-Key"):
            self.assertEqual(sanitize_parameter_name(name), name)
        self.assertEqual(validate_sample(sample), sample)
        contact = sanitize_sample("https://private.example/api/users?email=alice%40private.example&phone=01012345678",
                                  "U2", "200")
        self.assertEqual(contact["parameters"], ["email", "phone"])
        self.assertNotIn("alice", json.dumps(contact))
        self.assertNotIn("01012345678", json.dumps(contact))

    def test_bounds_and_unusable_urls(self):
        sample = sanitize_sample("https://private.example/" + "/".join(["administration"] * 100)
                                 + "?" + "&".join(f"{key}=private" for key in
                                                 ("id", "token", "state", "page", "sort", "limit", "count", "name", "offset", "size")),
                                 "U123", 503)
        self.assertLessEqual(len(sample["path"]), MAX_PATH)
        self.assertLessEqual(len(sample["path"].split("/")) - 1, MAX_SEGMENTS)
        self.assertEqual(len(sample["parameters"]), MAX_PARAMETERS)
        self.assertEqual(validate_sample(sample), sample)
        for url in ("javascript:alert(1)", "//private.example/api", "/api/users", "https://private.example:bad/api",
                    "https://private.example/api\nusers", "https://private.example/api\\users", "x" * 8193, None):
            with self.subTest(url=url):
                self.assertIsNone(sanitize_sample(url, "U1", "200"))
        for identifier in ("U0", "U01", "U1234567890", "G1", 1, None):
            self.assertIsNone(sanitize_sample("https://private.example/api", identifier, "200"))

    def test_service_validation_rejects_raw_or_noncanonical_samples(self):
        base = {"id": "U1", "path": "/api/users/{value}", "parameters": ["id", "token"], "status": "200"}
        self.assertEqual(validate_sample(base), base)
        variants = []
        for field, value in (("url", "https://private.example/"), ("query", "id=private")):
            sample = deepcopy(base)
            sample[field] = value
            variants.append(sample)
        for field, value in (("path", "https://private.example/api"), ("path", "/api/users/alice"),
                             ("path", "/api/users/123"), ("path", "/api?token=private"),
                             ("path", "/api/%2fadmin"), ("path", "/api/#private"),
                             ("path", "/api/"), ("parameters", ["token", "id"]),
                             ("parameters", ["id", "id"]), ("parameters", ["alice@example.com"]),
                             ("parameters", ["id=private"]), ("status", "200 OK"),
                             ("id", "U0"), ("id", True)):
            sample = deepcopy(base)
            sample[field] = value
            variants.append(sample)
        for sample in variants:
            with self.subTest(sample=sample):
                with self.assertRaises(ValueError):
                    validate_sample(sample)
