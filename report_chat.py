"""Open a saved Passive Scan report with on-demand ChatGPT questions."""

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import sys
from threading import Lock
from urllib.parse import parse_qs, urlsplit
import webbrowser

from report_chat_auth import CALLBACK_PATH, ChatGPTAuth, SignInError
from report_chat_facts import ReportQuestionError, build_question
from report_chat_inference import InferenceError, ask_chatgpt
from report_codec import dashboard_blocks, script_data
from report_dashboard import TEMPLATE, read_dashboard
from report_screenshots import screenshot_assets


API = "/api/report-chat/"
LOOPBACK = "127.0.0.1"


def render_report(runs, directory, token):
    # Use our dashboard script even when opening a report from an older build.
    template = TEMPLATE.read_text(encoding="utf-8")
    nonce = secrets.token_urlsafe(24)
    template = template.replace("script-src 'unsafe-inline'", f"script-src 'nonce-{nonce}'", 1)
    template = template.replace("base-uri 'none'", "connect-src 'self'; base-uri 'none'", 1)
    template = template.replace("<script>", f'<script nonce="{nonce}">', 1)
    if template.count("<!--REPORT_CHAT_CONFIG-->") != 1:
        raise ValueError("보고서 채팅 설정 위치를 찾지 못했습니다.")
    config = '<script type="application/json" id="report-chat-config">' + script_data({"token": token}) + "</script>"
    template = template.replace("<!--REPORT_CHAT_CONFIG-->", config, 1)
    prepared = [dict(run, imageAssets=screenshot_assets(run, directory if index == 0 else None))
                for index, run in enumerate(runs)]
    return template.replace("<!--REPORT_DATA-->", dashboard_blocks(prepared), 1).encode("utf-8")


class ReportChatHandler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # Callback URLs and the private report address must not reach logs.
        pass

    def respond(self, status, data, content_type="application/json; charset=utf-8"):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if isinstance(data, dict) else data
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def valid_host(self):
        return self.headers.get_all("Host") == [f"{LOOPBACK}:{self.server.server_port}"]

    def do_GET(self):
        if not self.valid_host():
            self.respond(HTTPStatus.FORBIDDEN, {"error": "로컬 주소에서 보고서를 여세요."})
            return
        if self.path == self.server.report_path:
            self.respond(HTTPStatus.OK, self.server.document, "text/html; charset=utf-8")
            return
        if self.path.partition("?")[0] == CALLBACK_PATH:
            try:
                query = parse_qs(urlsplit(self.path).query, max_num_fields=16)
                self.server.auth.complete(query)
            except (SignInError, ValueError):
                message = "ChatGPT 연결에 실패했습니다. 보고서 화면에서 다시 로그인해 주세요."
                status = HTTPStatus.BAD_REQUEST
            else:
                message = "ChatGPT 연결을 완료했습니다. 보고서 화면으로 돌아가 질문하세요."
                status = HTTPStatus.OK
            self.respond(status, message.encode("utf-8"), "text/plain; charset=utf-8")
            return
        self.respond(HTTPStatus.NOT_FOUND, {"error": "페이지를 찾을 수 없습니다."})

    def do_POST(self):
        tokens = self.headers.get_all("X-Report-Chat", [])
        if (not self.valid_host() or self.headers.get_all("Origin") != [self.server.origin]
                or len(tokens) != 1 or not tokens[0].isascii()
                or not secrets.compare_digest(tokens[0], self.server.token)):
            self.respond(HTTPStatus.FORBIDDEN, {"error": "처음 열린 보고서 화면에서 다시 요청해 주세요."})
            return
        try:
            data = self.read_request()
            result = self.request_result(data)
        except SignInError as error:
            self.respond(HTTPStatus.UNAUTHORIZED, {"error": str(error)})
        except InferenceError as error:
            self.respond(HTTPStatus.BAD_GATEWAY, {"error": str(error)})
        except ReportQuestionError as error:
            self.respond(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except (ValueError, RecursionError):
            self.respond(HTTPStatus.BAD_REQUEST, {"error": "보고서 질문 요청 형식을 확인해 주세요."})
        else:
            self.respond(HTTPStatus.OK, result)

    def read_request(self):
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get_content_type() != "application/json" or len(lengths) != 1
                or not 0 < int(lengths[0]) <= 4096 or self.headers.get("Transfer-Encoding")):
            raise ValueError
        data = json.loads(self.rfile.read(int(lengths[0])))
        if not isinstance(data, dict):
            raise ValueError
        return data

    def request_result(self, data):
        auth = self.server.auth
        if self.path == API + "ask":
            if set(data) != {"question", "runIndex"}:
                raise ValueError
            facts, sources = build_question(self.server.runs, data["question"], data["runIndex"])
            with self.server.answer_lock:
                answer = self.server.infer(auth.access_token(), facts)
            return {"answer": answer, "sources": sources}
        if data:
            raise ValueError
        if self.path == API + "status":
            return {"connected": auth.connected}
        if self.path == API + "sign-in":
            return {"authorizationUrl": auth.begin(self.server.origin + CALLBACK_PATH)}
        if self.path == API + "sign-out":
            auth.sign_out()
            return {"connected": False}
        raise ValueError


def make_server(report, *, auth=None, infer=ask_chatgpt):
    runs = read_dashboard(report)
    token = secrets.token_urlsafe(32)
    document = render_report(runs, report.parent, token)
    server = ThreadingHTTPServer((LOOPBACK, 0), ReportChatHandler)
    server.origin = f"http://{LOOPBACK}:{server.server_port}"
    server.report_path = "/report/" + secrets.token_urlsafe(32)
    server.runs = runs
    server.token = token
    server.document = document
    server.auth = ChatGPTAuth() if auth is None else auth
    server.infer = infer
    server.answer_lock = Lock()
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="다운로드한 Passive Scan HTML 보고서")
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않고 접속 주소만 표시")
    args = parser.parse_args()
    try:
        server = make_server(args.report.expanduser().resolve())
    except (OSError, ValueError, RecursionError):
        parser.error("Passive Scan HTML 보고서를 열 수 없습니다.")
    with server:
        url = server.origin + server.report_path
        print(f"브라우저에서 보고서를 여세요. {url}\n종료하려면 Ctrl+C를 누르세요.", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            try:
                server.auth.sign_out()
            except SignInError as error:
                print(error, file=sys.stderr)


if __name__ == "__main__":
    main()
