"""Authenticate the local report viewer with the OpenAI open-source sign-in flow."""

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
from tempfile import NamedTemporaryFile
from threading import Lock
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID, uuid4


ISSUER = "https://auth.openai.com"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
TOKEN = ISSUER + "/api/accounts/oauth/token"
REVOKE = ISSUER + "/api/accounts/oauth/revoke"
JWKS = ISSUER + "/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
REGISTER = "dynamic_agent_client"
APP_NAME = "Passive Scan with AI"
PLAN_SCOPES = frozenset({"offline_access", "resource.invoke", "chatgpt.tokens.use.direct"})
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
CALLBACK_PATH = "/auth/callback"
RESPONSE_LIMIT = 64 * 1024
REQUEST_TIMEOUT = 10
PENDING_LIFETIME = 600
REFRESH_LEEWAY = 60
CLIENT_ID = re.compile(r"[A-Za-z0-9_-]{1,256}\Z")
SUBJECT_HASH = re.compile(r"[0-9a-f]{64}\Z")
TERMINAL_REFRESH_ERRORS = {
    "invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
    "refresh_token_invalidated", "refresh_token_reused", "invalid_client",
}


class SignInError(Exception):
    """A local sign-in failure whose message is safe to display."""


class _RemoteFailure(Exception):
    def __init__(self, status=0, code=""):
        self.status = status
        self.code = code


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


@dataclass(repr=False)
class _Attempt:
    redirect: str
    state: str
    nonce: str
    verifier: str
    client_id: str
    deadline: float


@dataclass(repr=False)
class _Session:
    access: str
    refresh: str
    scopes: frozenset[str]
    expiry: float


def _request(url, form=None, *, empty=False):
    body = urlencode(form).encode("ascii") if form is not None else None
    headers = {"Accept": "application/json"}
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    request = Request(url, data=body, headers=headers)
    try:
        with build_opener(ProxyHandler({}), _NoRedirect()).open(request, timeout=REQUEST_TIMEOUT) as response:
            status = response.status
            data = response.read(RESPONSE_LIMIT + 1)
    except HTTPError as error:
        code = ""
        with error:
            try:
                parsed = json.loads(error.read(4096))
                if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                    code = parsed["error"]
            except (OSError, ValueError, RecursionError):
                pass
        raise _RemoteFailure(error.code, code) from None
    except (OSError, ValueError):
        raise _RemoteFailure() from None
    if status != 200 or len(data) > RESPONSE_LIMIT:
        raise _RemoteFailure(status)
    if empty:
        return None
    try:
        content = json.loads(data)
    except (ValueError, RecursionError):
        raise _RemoteFailure(status) from None
    if not isinstance(content, dict):
        raise _RemoteFailure(status)
    return content


def _verify_identity(id_token, client_id, nonce):
    try:
        import jwt
    except ImportError:
        raise SignInError("보고서 채팅 로그인에 필요한 PyJWT[crypto]를 설치하세요.") from None

    message = "ChatGPT 로그인 응답의 신원을 확인하지 못했습니다."
    try:
        header = jwt.get_unverified_header(id_token)
        kid = header.get("kid")
        if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
            raise ValueError
        keys = _request(JWKS).get("keys")
        if not isinstance(keys, list):
            raise ValueError
        keys = [key for key in keys if isinstance(key, dict) and key.get("kid") == kid
                and key.get("kty") == "RSA" and key.get("alg", "RS256") == "RS256"
                and key.get("use", "sig") == "sig"]
        if len(keys) != 1:
            raise ValueError
        identity = jwt.decode(
            id_token, jwt.PyJWK.from_dict(keys[0], algorithm="RS256").key,
            algorithms=["RS256"], issuer=ISSUER, audience=client_id,
            options={"require": ["iss", "aud", "sub", "exp", "iat", "nonce"]}, leeway=5,
        )
        returned_nonce, subject = identity.get("nonce"), identity["sub"]
        audience = identity["aud"]
        if (not isinstance(returned_nonce, str)
                or not secrets.compare_digest(returned_nonce.encode(), nonce.encode())
                or not isinstance(subject, str) or not subject.strip()
                or identity.get("azp", client_id) != client_id
                or (isinstance(audience, list) and len(audience) > 1 and identity.get("azp") != client_id)):
            raise ValueError
        return subject
    except (jwt.PyJWTError, _RemoteFailure, TypeError, ValueError):
        raise SignInError(message) from None


def _redirect(redirect_uri):
    try:
        parts = urlsplit(redirect_uri)
        if (parts.scheme, parts.hostname, parts.path) != ("http", "127.0.0.1", CALLBACK_PATH):
            raise ValueError
        if not parts.port or parts.netloc != f"127.0.0.1:{parts.port}" or parts.query or parts.fragment:
            raise ValueError
    except (TypeError, ValueError):
        raise SignInError("보고서 앱의 로컬 로그인 주소를 확인하세요.") from None
    return redirect_uri


def _value(query, key, limit=4096):
    values = query.get(key, [])
    if not isinstance(values, list) or len(values) > 1:
        raise SignInError("ChatGPT 로그인 응답 형식이 올바르지 않습니다.")
    if not values:
        return ""
    value = values[0]
    if not isinstance(value, str) or len(value) > limit:
        raise SignInError("ChatGPT 로그인 응답 형식이 올바르지 않습니다.")
    return value


def _session(data, previous=None):
    access, refresh = data.get("access_token"), data.get("refresh_token")
    expires = data.get("expires_in")
    if (not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh
            or str(data.get("token_type", "")).lower() != "bearer"
            or type(expires) is not int or not 0 < expires <= 86_400
            or not access.isascii() or not refresh.isascii()
            or any(not 33 <= ord(char) <= 126 for char in access + refresh)):
        raise SignInError("ChatGPT 로그인에서 사용할 인증 정보가 반환되지 않았습니다.")
    scope_string = data.get("scope")
    scopes = frozenset(scope_string.split()) if isinstance(scope_string, str) else frozenset()
    if scope_string is None and previous is not None:
        scopes = previous.scopes
    if not PLAN_SCOPES <= scopes:
        raise SignInError("보고서 채팅에서 ChatGPT 구독 사용 권한을 허용하세요.")
    return _Session(access, refresh, scopes, time.monotonic() + expires)


def _install_local_state(path, content):
    """Install a private, complete file without overwriting a concurrent first writer."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="ascii", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(content + "\n")
        try:
            os.link(temporary, path)
        except FileExistsError:
            pass
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_host_id(path):
    # This UUID identifies an installation; it contains no account information or tokens.
    try:
        if not path.exists():
            _install_local_state(path, f"urn:uuid:{uuid4()}")
        with path.open(encoding="ascii") as file:
            value = file.read(96).strip()
        if not value.startswith("urn:uuid:") or value != f"urn:uuid:{UUID(value[9:])}":
            raise ValueError
        return value
    except (OSError, ValueError):
        raise SignInError("보고서 앱의 로컬 기기 설정을 읽거나 저장하지 못했습니다.") from None


def _read_registration(path):
    try:
        with path.open(encoding="ascii") as file:
            data = json.loads(file.read(1024))
        if not isinstance(data, dict) or set(data) != {"client_id", "subject_hash"}:
            raise ValueError
        client, subject = data["client_id"], data["subject_hash"]
        if (not isinstance(client, str) or client == REGISTER or not CLIENT_ID.fullmatch(client)
                or not isinstance(subject, str) or not SUBJECT_HASH.fullmatch(subject)):
            raise ValueError
        return client, subject
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        raise SignInError("저장된 ChatGPT 연결 등록 정보를 읽지 못했습니다.") from None


class ChatGPTAuth:
    """An OAuth connection whose credentials are scoped to this process."""

    def __init__(self, host_id_path=None):
        state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        self._host_id_path = Path(host_id_path) if host_id_path is not None else (
            state_home / "passive-scan-report-chat" / "host-id"
        )
        self._registration_path = self._host_id_path.with_name(self._host_id_path.name + "-registration")
        self._host_id = None
        self._lock = Lock()
        self._attempt = None
        self._client = None
        self._subject_hash = None
        self._session = None

    @property
    def connected(self):
        with self._lock:
            return self._session is not None

    def begin(self, redirect_uri):
        redirect_uri = _redirect(redirect_uri)
        with self._lock:
            if self._host_id is None:
                self._host_id = _read_host_id(self._host_id_path)
            if self._client is None:
                registration = _read_registration(self._registration_path)
                if registration:
                    self._client, self._subject_hash = registration
            attempt = _Attempt(redirect_uri, secrets.token_urlsafe(32), secrets.token_urlsafe(32),
                               secrets.token_urlsafe(64), self._client or REGISTER,
                               time.monotonic() + PENDING_LIFETIME)
            self._attempt = attempt
            challenge = base64.urlsafe_b64encode(hashlib.sha256(attempt.verifier.encode("ascii")).digest())
            params = {
                "client_id": attempt.client_id, "response_type": "code",
                "redirect_uri": attempt.redirect, "scope": SCOPES, "resource": RESOURCE,
                "ext_agent_host_id": self._host_id, "state": attempt.state, "nonce": attempt.nonce,
                "code_challenge": challenge.rstrip(b"=").decode("ascii"), "code_challenge_method": "S256",
            }
            if attempt.client_id == REGISTER:
                params["agent_name_hint"] = APP_NAME
            return AUTHORIZE + "?" + urlencode(params)

    def complete(self, query):
        with self._lock:
            attempt = self._attempt
            if attempt is None or not secrets.compare_digest(_value(query, "state").encode(), attempt.state.encode()):
                raise SignInError("로그인 요청을 확인하지 못했습니다. 보고서에서 다시 시작하세요.")
            self._attempt = None
            if time.monotonic() >= attempt.deadline:
                raise SignInError("로그인 요청이 만료됐습니다. 보고서에서 다시 시작하세요.")
            if _value(query, "error"):
                raise SignInError("ChatGPT 로그인이 완료되지 않았습니다. 사용 권한을 확인하세요.")
            returned_client = _value(query, "client_id", 256)
            if attempt.client_id == REGISTER:
                client = returned_client
            else:
                client = attempt.client_id
                if returned_client and returned_client != client:
                    raise SignInError("ChatGPT 로그인 응답의 연결 정보를 확인하지 못했습니다.")
            code = _value(query, "code")
            if not code or client == REGISTER or not CLIENT_ID.fullmatch(client):
                raise SignInError("ChatGPT 로그인 응답의 연결 정보를 확인하지 못했습니다.")
            try:
                data = _request(TOKEN, {
                    "grant_type": "authorization_code", "client_id": client,
                    "code": code, "code_verifier": attempt.verifier,
                    "redirect_uri": attempt.redirect, "resource": RESOURCE,
                })
            except _RemoteFailure:
                raise SignInError("ChatGPT 로그인에 실패했습니다. 보고서에서 다시 시작하세요.") from None
            id_token = data.get("id_token")
            if not isinstance(id_token, str) or not id_token:
                raise SignInError("ChatGPT 로그인에서 신원 확인 정보가 반환되지 않았습니다.")
            subject = _verify_identity(id_token, client, attempt.nonce)
            subject_hash = hashlib.sha256(f"{self._host_id}\0{subject}".encode()).hexdigest()
            if self._subject_hash is not None and not secrets.compare_digest(self._subject_hash, subject_hash):
                raise SignInError("이 보고서 앱에 처음 연결한 ChatGPT 계정으로 로그인하세요.")
            session = _session(data)
            if attempt.client_id == REGISTER:
                record = json.dumps({"client_id": client, "subject_hash": subject_hash})
                try:
                    _install_local_state(self._registration_path, record)
                except OSError:
                    raise SignInError("ChatGPT 연결 등록 정보를 로컬에 저장하지 못했습니다.") from None
                if _read_registration(self._registration_path) != (client, subject_hash):
                    raise SignInError("다른 앱 창에서 ChatGPT 연결을 설정했습니다. 보고서를 다시 열어 주세요.")
            self._client, self._subject_hash, self._session = client, subject_hash, session

    def access_token(self):
        with self._lock:
            session = self._session
            if session is None:
                raise SignInError("먼저 ChatGPT에 로그인하세요.")
            if time.monotonic() + REFRESH_LEEWAY < session.expiry:
                return session.access
            try:
                data = _request(TOKEN, {
                    "grant_type": "refresh_token", "client_id": self._client,
                    "refresh_token": session.refresh, "resource": RESOURCE,
                })
            except _RemoteFailure as error:
                if error.code in TERMINAL_REFRESH_ERRORS:
                    self._session = None
                    raise SignInError("ChatGPT 로그인 세션이 만료됐습니다. 다시 로그인하세요.") from None
                if time.monotonic() < session.expiry:
                    return session.access
                raise SignInError("ChatGPT 로그인 갱신에 실패했습니다. 잠시 후 다시 시도하세요.") from None
            try:
                self._session = _session(data, previous=session)
            except SignInError:
                self._session = None
                raise
            return self._session.access

    def sign_out(self):
        with self._lock:
            session, client = self._session, self._client
            self._session = self._attempt = None
        if session is None:
            return
        for attempt in range(2):
            try:
                _request(REVOKE, {"token": session.refresh, "token_type_hint": "refresh_token",
                                  "client_id": client}, empty=True)
                return
            except _RemoteFailure as error:
                if attempt or 0 < error.status < 500:
                    break
                time.sleep(0.3)
        raise SignInError("이 앱에서는 로그아웃했습니다. 연결 상태는 ChatGPT 설정에서 확인하세요.")
