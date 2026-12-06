import base64
import hashlib
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from report_chat_auth import (
    AUTHORIZE, ISSUER, JWKS, PLAN_SCOPES, REGISTER, RESOURCE, REVOKE, TOKEN,
    ChatGPTAuth, SignInError, _RemoteFailure, _request, _verify_identity,
)


CALLBACK = "http://127.0.0.1:8200/auth/callback"
CLIENT = "oaiapp_fixture"


def tokens(access="test-access", refresh="test-refresh", **changes):
    return {
        "access_token": access, "refresh_token": refresh, "token_type": "Bearer",
        "expires_in": 3600, "scope": " ".join(PLAN_SCOPES), "id_token": "test-identity",
        **changes,
    }


class ReportChatAuthTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "state" / "host-id"
        self.auth = ChatGPTAuth(self.path)

    def start(self, port=8200):
        redirect = f"http://127.0.0.1:{port}/auth/callback"
        url = self.auth.begin(redirect)
        self.assertEqual(url.split("?", 1)[0], AUTHORIZE)
        return parse_qs(urlsplit(url).query)

    def callback(self, params, **changes):
        return {"state": params["state"], "client_id": [CLIENT], "code": ["test-code"], **changes}

    @patch("report_chat_auth._verify_identity", return_value="user-key")
    @patch("report_chat_auth._request", return_value=tokens())
    def test_registration_verifies_pkce_and_identity_once(self, request, verify):
        query = self.start()
        self.assertEqual(query["client_id"], [REGISTER])
        self.assertEqual(query["redirect_uri"], [CALLBACK])
        self.assertEqual(query["resource"], [RESOURCE])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["ext_agent_host_id"], [self.path.read_text().strip()])
        self.assertTrue(self.path.read_text().startswith("urn:uuid:"))
        self.assertEqual(query["scope"][0].split(), [
            "openid", "profile", "email", "offline_access", "resource.invoke", "chatgpt.tokens.use.direct",
        ])

        with self.assertRaises(SignInError):
            self.auth.complete(self.callback(query, state=["different-state"]))
        request.assert_not_called()
        self.auth.complete(self.callback(query))
        url, form = request.call_args.args
        self.assertEqual(url, TOKEN)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=")
        self.assertEqual(challenge.decode(), query["code_challenge"][0])
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["client_id"], CLIENT)
        self.assertEqual(form["redirect_uri"], CALLBACK)
        verify.assert_called_once_with("test-identity", CLIENT, query["nonce"][0])
        self.assertTrue(self.auth.connected)
        self.assertEqual(self.auth.access_token(), "test-access")
        with self.assertRaises(SignInError):
            self.auth.complete(self.callback(query))
        self.assertEqual(request.call_count, 1)
        self.assertNotIn("test-access", self.path.read_text())

    @patch("report_chat_auth._verify_identity", return_value="user-key")
    @patch("report_chat_auth._request", return_value=tokens(scope="openid profile email"))
    def test_missing_plan_scope_fails_after_identity_check(self, request, verify):
        with self.assertRaisesRegex(SignInError, "구독 사용 권한"):
            self.auth.complete(self.callback(self.start()))
        self.assertFalse(self.auth.connected)
        verify.assert_called_once()

    @patch("report_chat_auth._verify_identity", return_value="user-key")
    @patch("report_chat_auth._request")
    def test_refresh_rotates_and_sign_out_revokes_latest_session(self, request, verify):
        request.side_effect = [tokens(expires_in=31), tokens("refreshed", "replacement"), None]
        self.auth.complete(self.callback(self.start()))
        self.assertEqual(self.auth.access_token(), "refreshed")
        self.assertEqual(self.auth.access_token(), "refreshed")
        refresh = request.call_args_list[1].args
        self.assertEqual(refresh, (TOKEN, {"grant_type": "refresh_token", "client_id": CLIENT,
                                          "refresh_token": "test-refresh", "resource": RESOURCE}))
        self.auth.sign_out()
        request.assert_called_with(REVOKE, {"token": "replacement", "token_type_hint": "refresh_token",
                                            "client_id": CLIENT}, empty=True)
        self.assertFalse(self.auth.connected)
        next_query = self.start(8300)
        self.assertEqual(next_query["client_id"], [CLIENT])
        self.assertNotIn("agent_name_hint", next_query)
        self.assertEqual(next_query["redirect_uri"], ["http://127.0.0.1:8300/auth/callback"])
        another = ChatGPTAuth(self.path).begin(CALLBACK)
        restarted = parse_qs(urlsplit(another).query)
        self.assertEqual(restarted["ext_agent_host_id"], next_query["ext_agent_host_id"])
        self.assertEqual(restarted["client_id"], [CLIENT])
        self.assertNotIn("agent_name_hint", restarted)
        registration = self.path.with_name(self.path.name + "-registration")
        contents = registration.read_text(encoding="ascii")
        self.assertEqual(set(json.loads(contents)), {"client_id", "subject_hash"})
        for secret in ("refreshed", "replacement", "user-key", "test-identity"):
            self.assertNotIn(secret, contents)
        if os.name != "nt":
            self.assertEqual(registration.stat().st_mode & 0o077, 0)

    @patch("report_chat_auth._verify_identity", side_effect=["user-key", "different-user"])
    @patch("report_chat_auth._request")
    def test_saved_client_rejects_different_account_after_restart(self, request, verify):
        request.side_effect = [tokens(), None, tokens()]
        self.auth.complete(self.callback(self.start()))
        self.auth.sign_out()
        self.auth = ChatGPTAuth(self.path)
        query = self.start()
        self.assertEqual(query["client_id"], [CLIENT])
        with self.assertRaisesRegex(SignInError, "처음 연결한"):
            self.auth.complete(self.callback(query))
        self.assertFalse(self.auth.connected)

    @patch("report_chat_auth.build_opener")
    def test_revocation_accepts_documented_empty_200_without_proxy(self, opener):
        response = BytesIO()
        response.status = 200
        opener.return_value.open.return_value = response
        self.assertIsNone(_request(REVOKE, {"token": "test-token"}, empty=True))
        proxy, _ = opener.call_args.args
        self.assertEqual(proxy.proxies, {})
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, REVOKE)
        self.assertEqual(request.get_method(), "POST")

    @patch("report_chat_auth._verify_identity", return_value="user-key")
    @patch("report_chat_auth._request")
    def test_terminal_refresh_failure_discards_connection(self, request, verify):
        request.side_effect = [tokens(expires_in=35), _RemoteFailure(400, "invalid_grant")]
        self.auth.complete(self.callback(self.start()))
        with self.assertRaisesRegex(SignInError, "다시 로그인"):
            self.auth.access_token()
        self.assertFalse(self.auth.connected)

    @patch("report_chat_auth._request")
    def test_only_loopback_callback_and_unexpired_single_state(self, request):
        for url in ("https://example.org/auth/callback", "http://localhost:8200/auth/callback",
                    CALLBACK + "?next=1", "http://127.0.0.1:8200/other"):
            with self.subTest(url=url), self.assertRaises(SignInError):
                self.auth.begin(url)
        with patch("report_chat_auth.time.monotonic", side_effect=[50, 900]):
            query = self.start()
            with self.assertRaisesRegex(SignInError, "만료"):
                self.auth.complete(self.callback(query))
        query = self.start()
        with self.assertRaises(SignInError):
            self.auth.complete(self.callback(query, state=["a", "b"]))
        with self.assertRaises(SignInError):
            self.auth.complete(self.callback(query, error=["access_denied"]))
        request.assert_not_called()

    @unittest.skipUnless(importlib.util.find_spec("jwt") and importlib.util.find_spec("cryptography"),
                         "requires PyJWT[crypto]")
    def test_identity_uses_fixed_jwks_and_checks_signature_and_claims(self):
        import jwt
        from cryptography.hazmat.primitives.asymmetric import rsa

        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        another_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
        public.update(kid="test-key", alg="RS256", use="sig")
        claims = {"iss": ISSUER, "aud": CLIENT, "sub": "test-subject",
                  "iat": int(time.time()), "exp": int(time.time()) + 300, "nonce": "correct"}
        with patch("report_chat_auth._request", return_value={"keys": [public]}) as request:
            signed = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key"})
            self.assertEqual(_verify_identity(signed, CLIENT, "correct"), "test-subject")
            request.assert_called_once_with(JWKS)
            variants = [
                jwt.encode(claims, another_key, algorithm="RS256", headers={"kid": "test-key"}),
                jwt.encode({**claims, "aud": "wrong"}, key, algorithm="RS256", headers={"kid": "test-key"}),
                jwt.encode({**claims, "nonce": "wrong"}, key, algorithm="RS256", headers={"kid": "test-key"}),
                jwt.encode({**claims, "iss": "https://wrong.example"}, key,
                           algorithm="RS256", headers={"kid": "test-key"}),
                jwt.encode({**claims, "exp": claims["iat"] - 30}, key, algorithm="RS256", headers={"kid": "test-key"}),
            ]
            for bad in variants:
                with self.assertRaises(SignInError):
                    _verify_identity(bad, CLIENT, "correct")
