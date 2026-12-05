"""Private, authenticated bridge between a saved report and ChatGPT-backed Codex."""

import argparse
from collections import defaultdict, deque
from functools import partial
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import threading
import time
from urllib.parse import urlsplit

from chatgpt_qa import SubscriptionError
from codex_cloud_review import CodexCloudReview, CloudReviewError, CloudSubmissionRejected, CloudTaskFailed
from inline_review_protocol import RECORD_VERSION, ReviewInputError, review_request, validate_request
from report_quality_protocol import validate_metrics

MAX_BODY = 64 * 1024
MAX_REPORT_QUALITY_BODY = 2048
REPORT_QUALITY_PATH = "/api/report-quality"
NONCE_LIFETIME = 1800
COOKIE = "passive_review_session"
PAGE = Path(__file__).with_name("inline_review_connect.html")


class ServiceError(ValueError):
    """A private review operation cannot be completed."""


def canonical_origin(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError
        parsed.port
        return f"{parsed.scheme}://{parsed.netloc}"
    except ValueError:
        raise ServiceError("공개 주소는 HTTPS origin만 지정하세요. 로컬 주소만 HTTP를 지원합니다.") from None


def private_directory(path):
    path = Path(path).expanduser()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = path.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_mode & 0o077:
        raise ServiceError("실행부 데이터 폴더에는 본인만 접근할 수 있어야 합니다 (권한 700).")
    if hasattr(os, "getuid") and metadata.st_uid != os.getuid():
        raise ServiceError("실행부 데이터 폴더는 본인 소유여야 합니다.")
    return path


class ReviewState:
    def __init__(self, password, directory, cloud_review=None, report_review_token_hash=None):
        if not isinstance(password, str) or len(password) < 16:
            raise ServiceError("실행부 로그인 암호는 16자 이상으로 설정하세요.")
        self.password_hash = hashlib.sha256(password.encode()).digest()
        self.directory = private_directory(directory)
        self.database = self.directory / "reviews.sqlite3"
        if self.database.is_symlink():
            raise ServiceError("검토 결과 파일은 일반 파일이어야 합니다.")
        fd = os.open(self.database, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600) if not self.database.exists() else None
        if fd is not None:
            os.close(fd)
        metadata = self.database.stat()
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
            raise ServiceError("검토 결과 파일에는 본인만 접근할 수 있어야 합니다 (권한 600).")
        with self.connection() as database:
            database.execute("CREATE TABLE IF NOT EXISTS reviews (fingerprint TEXT PRIMARY KEY, report_id TEXT NOT NULL, result TEXT NOT NULL)")
            database.execute("CREATE TABLE IF NOT EXISTS cloud_review_tasks (fingerprint TEXT PRIMARY KEY, task_id TEXT)")
        self.cloud_review = cloud_review
        self.report_review_token_hash = report_review_token_hash
        self.sessions = {}
        self.nonces = {}
        self.failures = defaultdict(deque)
        self.guard = threading.Lock()
        self.model_lock = threading.Lock()

    def connection(self):
        return sqlite3.connect(self.database, timeout=5)

    def nonce(self):
        value = secrets.token_urlsafe(32)
        with self.guard:
            now = time.time()
            self.nonces = {key: expiry for key, expiry in self.nonces.items() if expiry > now}
            self.nonces[value] = now + NONCE_LIFETIME
        return value

    def valid_nonce(self, value):
        with self.guard:
            return self.nonces.get(value, 0) > time.time()

    def renew_nonce(self, value):
        with self.guard:
            now = time.time()
            if self.nonces.get(value, 0) > now:
                self.nonces[value] = now + NONCE_LIFETIME

    def authenticated(self, cookie):
        with self.guard:
            return self.sessions.get(cookie, 0) > time.time()

    def login(self, password, client):
        with self.guard:
            now = time.time()
            failures = self.failures[client]
            while failures and failures[0] < now - 900:
                failures.popleft()
            if len(failures) >= 10:
                return None, 429
            provided = hashlib.sha256(password.encode()).digest() if isinstance(password, str) else b""
            if not hmac.compare_digest(provided, self.password_hash):
                failures.append(now)
                return None, 401
            self.failures.pop(client, None)
            self.sessions = {key: expiry for key, expiry in self.sessions.items() if expiry > now}
            cookie = secrets.token_urlsafe(32)
            self.sessions[cookie] = now + 8 * 3600
            return cookie, 200

    @staticmethod
    def fingerprint(payload, cloud_scope=None):
        if cloud_scope is not None:
            payload = {"cloud_scope": cloud_scope, "request": payload}
        content = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(content).hexdigest()

    def cached(self, fingerprint):
        with self.connection() as database:
            row = database.execute("SELECT result FROM reviews WHERE fingerprint = ?", (fingerprint,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, fingerprint, report_id, result):
        with self.connection() as database:
            database.execute("INSERT INTO reviews VALUES (?, ?, ?)",
                             (fingerprint, report_id, json.dumps(result, ensure_ascii=False)))

    def cloud_task(self, fingerprint):
        with self.connection() as database:
            return database.execute("SELECT task_id FROM cloud_review_tasks WHERE fingerprint = ?",
                                    (fingerprint,)).fetchone()

    def reserve_cloud_task(self, fingerprint):
        # A reservation without an ID may be a submission whose response was lost.
        with self.connection() as database:
            return database.execute("INSERT OR IGNORE INTO cloud_review_tasks VALUES (?, NULL)",
                                    (fingerprint,)).rowcount == 1

    def record_cloud_task(self, fingerprint, task_id):
        with self.connection() as database:
            database.execute("UPDATE cloud_review_tasks SET task_id = ? WHERE fingerprint = ? AND task_id IS NULL",
                             (task_id, fingerprint))

    def discard_cloud_task(self, fingerprint, task_id):
        with self.connection() as database:
            database.execute("DELETE FROM cloud_review_tasks WHERE fingerprint = ? AND task_id IS ?",
                             (fingerprint, task_id))

    def save_cloud_result(self, fingerprint, task_id, report_id, result):
        with self.connection() as database:
            finished = database.execute("DELETE FROM cloud_review_tasks WHERE fingerprint = ? AND task_id = ?",
                                        (fingerprint, task_id)).rowcount
            if finished:
                database.execute("INSERT INTO reviews VALUES (?, ?, ?)",
                                 (fingerprint, report_id, json.dumps(result, ensure_ascii=False)))


class Handler(BaseHTTPRequestHandler):
    server_version = "PrivateReview"
    sys_version = ""

    def log_message(self, *_):
        # No payloads, credentials, report identifiers or query strings enter access logs.
        pass

    @property
    def state(self):
        return self.server.review_state

    def allowed_host(self):
        return self.headers.get("Host") == urlsplit(self.server.public_origin).netloc

    def session_cookie(self):
        try:
            jar = SimpleCookie()
            jar.load(self.headers.get("Cookie", ""))
            return jar[COOKIE].value if COOKIE in jar else ""
        except Exception:
            return ""

    def reply(self, status, payload, *, cookie=None):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if cookie:
            secure = "; Secure" if self.server.public_origin.startswith("https:") else ""
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800{secure}")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self.allowed_host():
            self.reply(403, {"error": "허용되지 않은 주소입니다."})
            return
        if self.path == "/api/session":
            self.reply(200, {"authenticated": self.state.authenticated(self.session_cookie())})
            return
        if self.path != "/connect":
            self.reply(404, {"error": "페이지를 찾을 수 없습니다."})
            return
        nonce = self.state.nonce()
        cloud = self.state.cloud_review
        engine = "codex-cloud" if cloud is not None else "codex-cli"
        scope = hashlib.sha256(cloud.cache_scope.encode()).hexdigest() if cloud is not None else ""
        document = (PAGE.read_text(encoding="utf-8").replace("__REVIEW_CSRF__", nonce)
                    .replace("__REVIEW_ENGINE__", engine).replace("__REVIEW_SCOPE__", scope))
        body = document.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'nonce-" + nonce + "'; style-src 'nonce-" + nonce + "'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path == REPORT_QUALITY_PATH:
            self.handle_report_quality()
            return
        nonce = self.headers.get("X-Review-CSRF", "")
        if (not self.allowed_host() or self.headers.get("Origin") != self.server.public_origin
                or not self.state.valid_nonce(nonce)):
            self.reply(403, {"error": "연결을 다시 열어 로그인한 뒤 실행하세요."})
            return
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip() != "application/json":
            self.reply(415, {"error": "JSON 요청만 지원합니다."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_BODY:
                self.reply(413, {"error": "요청 크기가 허용 범위를 벗어났습니다."})
                return
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            self.reply(400, {"error": "요청 형식이 올바르지 않습니다."})
            return
        if self.path == "/api/login":
            if not isinstance(payload, dict) or set(payload) != {"password"}:
                self.reply(400, {"error": "로그인 요청 형식이 올바르지 않습니다."})
                return
            cookie, status = self.state.login(payload["password"], self.client_address[0])
            self.reply(status, {"ok": True} if cookie else {"error": "로그인할 수 없습니다. 암호와 재시도 시간을 확인하세요."}, cookie=cookie)
            return
        if self.path not in ("/api/review", "/api/result"):
            self.reply(404, {"error": "요청을 찾을 수 없습니다."})
            return
        if not self.state.authenticated(self.session_cookie()):
            self.reply(401, {"error": "실행부에 먼저 로그인하세요."})
            return
        try:
            payload = validate_request(payload)
        except ReviewInputError:
            self.reply(400, {"error": "검토 요청 형식이 올바르지 않습니다."})
            return
        if payload["version"] == RECORD_VERSION:
            self.state.renew_nonce(nonce)
            if self.state.cloud_review is not None:
                self.handle_cloud_review(payload)
                return
        fingerprint = self.state.fingerprint(payload)
        try:
            saved = self.state.cached(fingerprint)
            if saved is not None:
                self.reply(200, {"result": saved})
                return
            if self.path == "/api/result":
                self.reply(404, {"error": "이 보고서와 선택 범위에 저장된 검토 결과가 없습니다."})
                return
            if not self.state.model_lock.acquire(blocking=False):
                self.reply(409, {"error": "다른 AI 검토가 진행 중입니다. 완료 후 다시 실행하세요."})
                return
            try:
                # Check again after taking the single account's serialized model lock.
                saved = self.state.cached(fingerprint)
                if saved is None:
                    saved = review_request(payload)
                    self.state.save(fingerprint, payload["reportId"], saved)
                self.reply(200, {"result": saved})
            finally:
                self.state.model_lock.release()
        except SubscriptionError:
            self.reply(502, {"error": "ChatGPT 검토를 완료하지 못했습니다. 실행부의 Codex 로그인·모델 권한·사용 한도를 확인하세요."})
        except (OSError, ValueError, sqlite3.Error):
            self.reply(500, {"error": "검토 결과를 처리하거나 저장하지 못했습니다. 실행부의 상태를 확인하세요."})

    def handle_report_quality(self):
        state = self.state
        token_hash = state.report_review_token_hash
        if token_hash is None:
            self.reply(404, {"error": "요청을 찾을 수 없습니다."})
            return
        if not self.allowed_host():
            self.reply(403, {"error": "허용되지 않은 주소입니다."})
            return
        authorization = self.headers.get("Authorization", "").encode("iso-8859-1")
        if not hmac.compare_digest(hashlib.sha256(authorization).digest(), token_hash):
            self.reply(401, {"error": "보고서 자동 검토 인증을 확인하세요."})
            return
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip() != "application/json":
            self.reply(415, {"error": "JSON 요청만 지원합니다."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= MAX_REPORT_QUALITY_BODY:
                self.reply(413, {"error": "요청 크기가 허용 범위를 벗어났습니다."})
                return
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict) or set(payload) != {"metrics"}:
                raise ValueError
            metrics = validate_metrics(payload["metrics"])
        except (ValueError, RecursionError):
            self.reply(400, {"error": "보고서 검토 통계 형식이 올바르지 않습니다."})
            return
        cloud = state.cloud_review
        fingerprint = state.fingerprint({"type": "report-quality-v1", "metrics": metrics}, cloud.cache_scope)
        if not state.model_lock.acquire(blocking=False):
            self.reply(202, {"pending": True})
            return
        try:
            status, response = self.cloud_review_response(
                state, fingerprint, fingerprint, partial(cloud.submit_summary, metrics),
                lambda task_id: cloud.collect_summary(task_id, metrics))
        except (OSError, ValueError, sqlite3.Error):
            status, response = 502, {"error": "Codex Cloud 보고서 검토를 마치지 못했습니다."}
        finally:
            state.model_lock.release()
        self.reply(status, response)

    def handle_cloud_review(self, payload):
        state = self.state
        cloud = state.cloud_review
        fingerprint = state.fingerprint(payload, cloud.cache_scope)
        try:
            # A poll while another request is submitting or reading a task can try again.
            if not state.model_lock.acquire(blocking=False):
                if self.path == "/api/result":
                    self.reply(202, {"pending": True})
                else:
                    self.reply(409, {"error": "다른 AI 검토 요청을 처리 중입니다. 잠시 후 다시 실행하세요."})
                return
            try:
                records = payload["records"]
                status, response = self.cloud_review_response(
                    state, fingerprint, payload["reportId"], partial(cloud.submit, records),
                    lambda task_id: cloud.collect(task_id, records))
            finally:
                state.model_lock.release()
            self.reply(status, response)
        except CloudReviewError as error:
            self.reply(502, {"error": str(error)})
        except (OSError, ValueError, sqlite3.Error):
            self.reply(500, {"error": "Codex Cloud 검토 상태를 처리하지 못했습니다. 실행부의 상태를 확인하세요."})

    def cloud_review_response(self, state, fingerprint, report_id, submit, collect):
        saved = state.cached(fingerprint)
        if saved is not None:
            return 200, {"result": saved}
        task = state.cloud_task(fingerprint)
        if task is None:
            if self.path == "/api/result":
                return 404, {"error": "이 보고서와 선택 범위에 저장된 검토 결과가 없습니다."}
            if state.reserve_cloud_task(fingerprint):
                try:
                    task_id = submit()
                except CloudSubmissionRejected:
                    state.discard_cloud_task(fingerprint, None)
                    raise
                state.record_cloud_task(fingerprint, task_id)
            return 202, {"pending": True}

        task_id, = task
        if not task_id:
            raise CloudReviewError("Codex Cloud 제출 여부를 확인할 수 없습니다. Cloud 작업 목록에서 확인하세요.")
        try:
            result = collect(task_id)
        except CloudTaskFailed:
            state.discard_cloud_task(fingerprint, task_id)
            raise
        if result is None:
            return 202, {"pending": True}
        state.save_cloud_result(fingerprint, task_id, report_id, result)
        saved = state.cached(fingerprint)
        return (200, {"result": saved}) if saved is not None else (202, {"pending": True})


def make_server(host, port, password, data_dir, public_origin=None, *, cloud_review=None, report_review_token=None):
    if host not in ("127.0.0.1", "localhost") and public_origin is None:
        raise ServiceError("외부 접속을 허용하려면 HTTPS 공개 origin을 지정하세요.")
    origin = canonical_origin(public_origin) if public_origin else None
    token_hash = None
    if report_review_token is not None:
        if (not isinstance(report_review_token, str) or not 32 <= len(report_review_token) <= 4096
                or any(not "!" <= char <= "~" for char in report_review_token)):
            raise ServiceError("보고서 자동 검토 토큰은 공백 없이 32자 이상의 ASCII 문자로 설정하세요.")
        if cloud_review is None or origin is None or not origin.startswith("https://"):
            raise ServiceError("보고서 자동 검토에 HTTPS 주소와 Codex Cloud 환경이 필요합니다.")
        token_hash = hashlib.sha256(f"Bearer {report_review_token}".encode("ascii")).digest()
    state = ReviewState(password, data_dir, cloud_review, token_hash)
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    try:
        server.public_origin = origin or canonical_origin(f"http://{host}:{server.server_port}")
        server.review_state = state
    except Exception:
        server.server_close()
        raise
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--public-origin", help="HTTPS reverse proxy 주소 (예: https://review.example.com)")
    parser.add_argument("--data-dir", type=Path, default=Path.home() / ".local/share/passive-review")
    parser.add_argument("--password-file", type=Path, help="실행부 로그인 암호 파일; 권한 600 필요")
    parser.add_argument("--cloud-env", help="URL 단위 검토를 실행할 Codex Cloud 환경 ID")
    parser.add_argument("--cloud-branch", help="Codex Cloud 작업에 사용할 환경의 브랜치")
    args = parser.parse_args(argv)
    if args.cloud_branch is not None and args.cloud_env is None:
        parser.error("--cloud-branch와 함께 --cloud-env를 지정하세요.")
    try:
        cloud = CodexCloudReview(args.cloud_env, args.cloud_branch) if args.cloud_env is not None else None
    except ValueError as error:
        parser.error(str(error))
    try:
        password = os.environ.pop("PASSIVE_REVIEW_PASSWORD", "")
        report_review_token = os.environ.pop("PASSIVE_REPORT_REVIEW_TOKEN", None) or None
        if args.password_file:
            fd = os.open(args.password_file.expanduser(), os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "r", encoding="utf-8") as source:
                metadata = os.fstat(source.fileno())
                if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
                    raise ServiceError("암호 파일에는 본인만 접근할 수 있어야 합니다 (권한 600).")
                password = source.read(4097).rstrip("\r\n")
        if not password or len(password) > 4096 or any(c in password for c in "\r\n\0"):
            raise ServiceError("16자 이상의 실행부 로그인 암호를 암호 파일 또는 PASSIVE_REVIEW_PASSWORD로 설정하세요.")
        server = make_server(args.host, args.port, password, args.data_dir, args.public_origin,
                             cloud_review=cloud, report_review_token=report_review_token)
        print(f"비공개 AI 검토 실행부 시작: {server.public_origin}/connect", flush=True)
        try:
            server.serve_forever()
        finally:
            server.server_close()
    except (OSError, ValueError):
        parser.exit(1, "실행부를 시작하지 못했습니다. 암호 파일, 데이터 폴더 권한, 주소와 포트를 확인하세요.\n")
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    main()
