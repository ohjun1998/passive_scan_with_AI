"""Smoke test the instrumented CLI against a fixed loopback-only HTTP fixture."""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"<html><title>Local timing fixture</title></html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def check(tool):
    gobin = subprocess.check_output(["go", "env", "GOBIN"], text=True).strip()
    if not gobin:
        gopath = subprocess.check_output(["go", "env", "GOPATH"], text=True).strip().split(os.pathsep)[0]
        gobin = Path(gopath) / "bin"
    binary = Path(gobin) / tool
    with TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            target = f"http://127.0.0.1:{port}/timing-fixture"
            work = Path(directory)
            scope = work / "hosts.txt"
            scope.write_text("127.0.0.1\n", encoding="utf-8")
            events = work / "request_load.jsonl"
            env = {**os.environ, "REQUEST_LOAD_TOOL": tool, "REQUEST_LOAD_FILE": str(events),
                   "REQUEST_LOAD_SCOPE_FILE": str(scope), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
            subprocess.run([str(binary), "-duc", "-silent", "-u", target], cwd=work, env=env,
                           check=True, timeout=60)
            rows = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()]
            if not any(r["status"] == 200 for r in rows):
                raise RuntimeError("The loopback target response was not observed")
            for row in rows:
                if (set(row) != {"id", "tool", "host", "startUs", "endUs", "status", "outcome"}
                        or row["tool"] != tool or row["host"] != "127.0.0.1"
                        or row["outcome"] not in ("response", "failed", "timeout")
                        or row["startUs"] <= 0 or row["startUs"] > row["endUs"]):
                    raise RuntimeError("Unexpected request timing data")
            print(f"{tool} recorded {len(rows)} local intervals.")
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=["katana", "httpx"])
    check(parser.parse_args().tool)
