"""Private Codex Cloud service for Actions report-quality batches."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import stat
import threading
from urllib.parse import urlsplit

from codex_cloud_review import CodexCloudReview, CloudReviewError, CloudSubmissionRejected, CloudTaskFailed
from report_quality_protocol import validate_metrics

MAX_REPORT_QUALITY_BODY = 2048
REPORT_QUALITY_PATH = "/api/report-quality"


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
    def __init__(self, directory, cloud_review, report_review_token_hash):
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
        self.model_lock = threading.Lock()

    def connection(self):
        return sqlite3.connect(self.database, timeout=5)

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

    def save_cloud_result(self, fingerprint, task_id, result):
        with self.connection() as database:
            finished = database.execute("DELETE FROM cloud_review_tasks WHERE fingerprint = ? AND task_id = ?",
                                        (fingerprint, task_id)).rowcount
            if finished:
                database.execute("INSERT INTO reviews VALUES (?, ?, ?)",
                                 (fingerprint, fingerprint, json.dumps(result, ensure_ascii=False)))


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

    def reply(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(404, {"error": "페이지를 찾을 수 없습니다."})

    def do_POST(self):
        if self.path != REPORT_QUALITY_PATH:
            self.reply(404, {"error": "요청을 찾을 수 없습니다."})
            return
        self.handle_report_quality()

    def handle_report_quality(self):
        state = self.state
        if not self.allowed_host():
            self.reply(403, {"error": "허용되지 않은 주소입니다."})
            return
        authorization = self.headers.get("Authorization", "").encode("iso-8859-1")
        if not hmac.compare_digest(hashlib.sha256(authorization).digest(), state.report_review_token_hash):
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
            status, response = self.cloud_review_response(fingerprint, metrics)
        except (OSError, ValueError, sqlite3.Error):
            status, response = 502, {"error": "Codex Cloud 보고서 검토를 마치지 못했습니다."}
        finally:
            state.model_lock.release()
        self.reply(status, response)

    def cloud_review_response(self, fingerprint, metrics):
        state = self.state
        cloud = state.cloud_review
        saved = state.cached(fingerprint)
        if saved is not None:
            return 200, {"result": saved}
        task = state.cloud_task(fingerprint)
        if task is None:
            if state.reserve_cloud_task(fingerprint):
                try:
                    task_id = cloud.submit_summary(metrics)
                except CloudSubmissionRejected:
                    state.discard_cloud_task(fingerprint, None)
                    raise
                state.record_cloud_task(fingerprint, task_id)
            return 202, {"pending": True}

        task_id, = task
        if not task_id:
            raise CloudReviewError("Codex Cloud 제출 여부를 확인할 수 없습니다. Cloud 작업 목록에서 확인하세요.")
        try:
            result = cloud.collect_summary(task_id, metrics)
        except CloudTaskFailed:
            state.discard_cloud_task(fingerprint, task_id)
            raise
        if result is None:
            return 202, {"pending": True}
        state.save_cloud_result(fingerprint, task_id, result)
        saved = state.cached(fingerprint)
        return (200, {"result": saved}) if saved is not None else (202, {"pending": True})


def make_server(host, port, data_dir, public_origin, *, cloud_review, report_review_token):
    origin = canonical_origin(public_origin)
    if cloud_review is None or not origin.startswith("https://"):
        raise ServiceError("보고서 자동 검토에 HTTPS 주소와 Codex Cloud 환경이 필요합니다.")
    if (not isinstance(report_review_token, str) or not 32 <= len(report_review_token) <= 4096
            or any(not "!" <= char <= "~" for char in report_review_token)):
        raise ServiceError("보고서 자동 검토 토큰은 공백 없이 32자 이상의 ASCII 문자로 설정하세요.")
    token_hash = hashlib.sha256(f"Bearer {report_review_token}".encode("ascii")).digest()
    state = ReviewState(data_dir, cloud_review, token_hash)
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.public_origin = origin
    server.review_state = state
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--public-origin", required=True, help="HTTPS reverse proxy 주소 (예: https://review.example.com)")
    parser.add_argument("--data-dir", type=Path, default=Path.home() / ".local/share/passive-review")
    parser.add_argument("--cloud-env", required=True, help="보고서 검토를 실행할 Codex Cloud 환경 ID")
    parser.add_argument("--cloud-branch", help="Codex Cloud 작업에 사용할 환경의 브랜치")
    args = parser.parse_args(argv)
    try:
        cloud = CodexCloudReview(args.cloud_env, args.cloud_branch)
    except ValueError as error:
        parser.error(str(error))
    try:
        report_review_token = os.environ.pop("PASSIVE_REPORT_REVIEW_TOKEN", "")
        server = make_server(args.host, args.port, args.data_dir, args.public_origin,
                             cloud_review=cloud, report_review_token=report_review_token)
        print(f"비공개 AI 검토 실행부 시작: {server.public_origin}{REPORT_QUALITY_PATH}", flush=True)
        try:
            server.serve_forever()
        finally:
            server.server_close()
    except (OSError, ValueError):
        parser.exit(1, "실행부를 시작하지 못했습니다. 검토 토큰, 데이터 폴더 권한, 주소와 포트를 확인하세요.\n")
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    main()
