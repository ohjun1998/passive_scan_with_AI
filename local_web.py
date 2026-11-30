"""Loopback web interface for processing saved Passive Scan reports."""
import argparse
from datetime import datetime, timezone
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from urllib.parse import quote, unquote, urlsplit
import webbrowser

from public_scan import domain_name, scan
from local_run import REPORT_NAME, image_name, run

ROOT = Path(__file__).resolve().parent
RUN_NAME = re.compile(r"(?:(?:har|passive)-[0-9a-f]{16}|report)-(\d{8}T\d{12}Z)-[0-9a-f]{8}")
EXTENSIONS = {".har", ".html", ".xlsx", ".zip"}
CHUNK = 256 * 1024


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_report(name):
    return name in {"dashboard.html", "dashboard_review.html"} or (
        name.endswith(".html") and REPORT_NAME.fullmatch(name)
    )


def display_error(exc):
    if "Bad password for file" in str(exc):
        return "ZIP 암호가 맞지 않습니다. 암호를 확인한 뒤 다시 실행하세요."
    if isinstance(exc, FileNotFoundError):
        return "선택한 파일 또는 폴더를 찾지 못했습니다."
    return str(exc) or "입력 파일을 읽을 수 없습니다."


class ReportServer(ThreadingHTTPServer):
    def __init__(self, port, output):
        self.output = Path(output).expanduser().resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.token = secrets.token_hex(32)
        self.lock = Lock()
        self.job = {}
        super().__init__(("127.0.0.1", port), Handler)
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = f"http://{self.authority}"

    def signature(self, folder):
        return hmac.new(bytes.fromhex(self.token), folder.encode(), hashlib.sha256).hexdigest()[:32]

    def report_url(self, path):
        folder = path.parent.name
        return f"/results/{self.signature(folder)}/{folder}/{quote(path.name)}"

    def history(self):
        history = []
        folders = []
        for path in self.output.iterdir():
            match = RUN_NAME.fullmatch(path.name)
            if match and not path.is_symlink() and path.is_dir():
                try:
                    date = datetime.strptime(match[1], "%Y%m%dT%H%M%S%fZ").replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                folders.append((date, path))
        for date, folder in sorted(folders, reverse=True):
            files = sorted((p for p in folder.glob("*.html") if is_report(p.name) and not p.is_symlink()),
                           key=lambda p: (p.stem.endswith("_review"), p.name), reverse=True)
            if files:
                kind = {"har": "HAR", "passive": "Passive Scan"}.get(folder.name.split("-")[0], "저장 결과")
                domain_file = folder / "domain.txt"
                if kind == "Passive Scan" and domain_file.is_file() and not domain_file.is_symlink():
                    with domain_file.open(encoding="ascii", errors="replace") as stream:
                        kind = stream.read(253) + " · Passive Scan"
                history.append({"date": date.isoformat(), "kind": kind,
                                "review": files[0].stem.endswith("_review"), "url": self.report_url(files[0])})
            if len(history) == 10:
                break
        return history

    def begin(self, label):
        with self.lock:
            if self.job.get("phase") in {"upload", "running"}:
                return False
            self.job = {"id": secrets.token_hex(8), "phase": "upload", "label": label, "started": now()}
            return True

    def update(self, **fields):
        with self.lock:
            self.job.update(fields)

    def process(self, source, temporary, ai, port, password, domain):
        try:
            phase = "done"
            if domain:
                output, failures = scan(domain, self.output, lambda step: self.update(step=step))
                phase = ("done", "partial", "unavailable")[failures]
            else:
                output = run(source, self.output, ai=ai, port=port, password=password)
            self.update(phase=phase, step="", url=self.report_url(output), finished=now())
        except Exception as exc:
            self.update(phase="error", message=display_error(exc), finished=now())
        finally:
            if temporary:
                temporary.cleanup()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def response_headers(self, status, length, content_type, policy=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if policy:
            self.send_header("Content-Security-Policy", policy)
        self.end_headers()


    def reply(self, status, data=b"", content_type="application/json; charset=utf-8", policy=None):
        self.response_headers(status, len(data), content_type, policy)
        self.wfile.write(data)

    def json(self, status, obj):
        self.reply(status, json.dumps(obj, ensure_ascii=False).encode())

    def permitted(self, api=False):
        if self.headers.get("Host") != self.server.authority:
            self.json(403, {"error": "이 PC의 로컬 주소로 접속하세요."})
            return False
        if api:
            token = self.headers.get("X-Local-Session", "")
            origin = self.headers.get("Origin")
            if not hmac.compare_digest(token.encode(), self.server.token.encode()) or (
                origin is not None and origin != self.server.origin
            ):
                self.json(403, {"error": "실행 화면을 새로고침하세요."})
                return False
        return True

    def do_GET(self):
        path = urlsplit(self.path).path
        if not self.permitted(api=path.startswith("/api/")):
            return
        if path == "/":
            html = (ROOT / "local_web.html").read_text(encoding="utf-8").replace("__LOCAL_SESSION__", self.server.token)
            self.reply(200, html.encode(), "text/html; charset=utf-8",
                       "default-src 'none'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                       "connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
        elif path == "/api/state":
            with self.server.lock:
                job = self.server.job.copy()
            self.json(200, {"job": job, "history": self.server.history()})
        elif path.startswith("/results/"):
            self.serve_result(unquote(path).split("/")[2:])
        else:
            self.json(404, {"error": "페이지를 찾을 수 없습니다."})

    def serve_result(self, parts):
        if len(parts) not in (3, 5):
            return self.json(404, {})
        signature, folder, *names = parts
        if not RUN_NAME.fullmatch(folder) or not hmac.compare_digest(
            signature.encode(), self.server.signature(folder).encode()
        ):
            return self.json(404, {})
        allowed = (len(names) == 1 and is_report(names[0])) or (
            len(names) == 3 and names[:2] == ["screenshot_report", "images"] and image_name(names[2])
        )
        if not allowed:
            return self.json(404, {})
        path = self.server.output / folder
        for name in names:
            if path.is_symlink():
                return self.json(404, {})
            path = path / name
        if path.is_symlink() or not path.is_file():
            return self.json(404, {})
        # An opened report can run its viewer but has an opaque origin, separate from the launcher.
        policy = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
                  f"style-src 'unsafe-inline'; img-src {self.server.origin}; frame-ancestors 'none'; base-uri 'none'")
        with path.open("rb") as stream:
            self.response_headers(200, os.fstat(stream.fileno()).st_size,
                                  mimetypes.guess_type(path.name)[0] or "application/octet-stream", policy)
            shutil.copyfileobj(stream, self.wfile, CHUNK)

    def do_POST(self):
        if not self.permitted(api=True):
            return
        if self.path != "/api/run":
            return self.json(404, {})
        temporary = None
        reserved = False
        try:
            meta = json.loads(unquote(self.headers.get("X-Run-Options", "{}")))
            if not isinstance(meta, dict):
                raise ValueError("실행 옵션 형식이 올바르지 않습니다.")
            ai, port = meta.get("ai", False), meta.get("port", 8731)
            if type(ai) is not bool or type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("Halogen 포트는 1~65535 사이의 숫자로 지정하세요.")
            size = int(self.headers.get("Content-Length", "-1"))
            if size < 0 or "Transfer-Encoding" in self.headers:
                raise ValueError("입력 크기를 확인할 수 없습니다.")
            password = meta.get("password", "")
            if not isinstance(password, str):
                raise ValueError("ZIP 암호 형식이 올바르지 않습니다.")
            folder = meta.get("directory")
            domain = meta.get("domain")
            source = None
            if domain is not None:
                if folder is not None or size or "name" in meta:
                    raise ValueError("도메인 스캔에는 도메인 하나를 지정하세요.")
                domain = domain_name(domain)
                label = domain
            elif folder is not None:
                if not isinstance(folder, str) or not folder.strip() or size or folder.startswith(("//", "\\\\")):
                    raise ValueError("이 PC에 저장된 결과 폴더를 선택하세요.")
                source = Path(folder).expanduser()
                if not source.is_absolute() or not source.is_dir():
                    raise ValueError("존재하는 로컬 폴더의 전체 경로를 입력하세요.")
                label = source.name
            else:
                label = str(meta.get("name", "")).replace("\\", "/").rsplit("/", 1)[-1]
                suffix = Path(label).suffix.lower()
                if suffix not in EXTENSIONS or not size:
                    raise ValueError("HAR, 결과 ZIP, HTML 또는 XLSX 파일을 선택하세요.")
            if not self.server.begin(label):
                return self.json(409, {"error": "다른 보고서를 처리하고 있습니다."})
            reserved = True
            if domain is None and folder is None:
                temporary = TemporaryDirectory(prefix="passive-upload-")
                if size > shutil.disk_usage(temporary.name).free:
                    raise ValueError("업로드 파일을 저장할 공간이 부족합니다.")
                source = Path(temporary.name) / (label if REPORT_NAME.fullmatch(label) else "input" + suffix)
                self.connection.settimeout(120)
                with source.open("xb") as stream:
                    remaining = size
                    while remaining:
                        chunk = self.rfile.read(min(remaining, CHUNK))
                        if not chunk:
                            raise ValueError("파일 전송이 중단되었습니다. 다시 실행하세요.")
                        stream.write(chunk)
                        remaining -= len(chunk)
            self.server.update(phase="running")
            worker = Thread(target=self.server.process, args=(source, temporary, ai, port, password, domain), daemon=False)
            worker.start()
            temporary = None
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            message = display_error(exc)
            if reserved:
                self.server.update(phase="error", message=message, finished=now())
            return self.json(400, {"error": message})
        finally:
            if temporary is not None:
                temporary.cleanup()
        self.json(202, {"accepted": True})


def main():
    parser = argparse.ArgumentParser(description="Passive Scan with AI 로컬 웹 실행기")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--output", type=Path, default=Path.home() / "PassiveScanReports")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("포트 범위는 0~65535입니다.")
    try:
        server = ReportServer(args.port, args.output)
    except OSError as exc:
        parser.exit(1, f"로컬 서버를 시작할 수 없습니다. {exc}\n")
    with server:
        print(f"Passive Scan with AI · {server.origin}\n종료: Ctrl+C", flush=True)
        if not args.no_browser:
            webbrowser.open(server.origin)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
