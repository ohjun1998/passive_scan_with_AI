"""Collect public archive/CT observations for one already authorized exact host."""
import argparse
from datetime import datetime, timezone
from http.client import HTTPException
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from archive_observations import normalize_records
from domain_scope import allowed_host, domain_name, scope_ct_filter


TOOLS = {"gau": "github.com/lc/gau/v2/cmd/gau@v2.2.4",
         "waybackurls": "github.com/tomnomnom/waybackurls@v0.1.0"}
SOURCES = (*TOOLS, "wayback-cdx", "crt-sh")
MAX_CDX = 2500
MAX_CERTS = 2000
MAX_REPLY = 12 * 1024 * 1024
MAX_TOOL_OUTPUT = 32 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def index_json(endpoint, params):
    # Endpoints below are fixed public indexes. Never fetch a URL found in an index.
    request = Request(endpoint + "?" + urlencode(params), headers={
        "User-Agent": "PassiveScanArchiveInventory/1", "Accept": "application/json"})
    deadline = time.monotonic() + 50
    data = bytearray()
    with build_opener(NoRedirect()).open(request, timeout=15) as response:
        while len(data) <= MAX_REPLY:
            if time.monotonic() >= deadline:
                raise TimeoutError()
            chunk = response.read1(65536)
            if not chunk:
                return json.loads(data)
            data.extend(chunk)
    raise ValueError("provider size limit")


def public_index(source, host, rules):
    if source == "wayback-cdx":
        rows = index_json("https://web.archive.org/cdx/search/cdx", {
            "url": host, "matchType": "host", "output": "json", "fl": "timestamp,original", "limit": MAX_CDX + 1})
        if not isinstance(rows, list) or (rows and rows[0] != ["timestamp", "original"]):
            raise ValueError("invalid CDX response")
        records = []
        invalid = False
        for row in rows[1:MAX_CDX+1]:
            if not isinstance(row, list) or len(row) != 2 or not all(isinstance(v, str) for v in row):
                invalid = True
                continue
            records.append({"url": row[1], "timestamp": row[0], "provider": "Wayback Machine"})
        limited = len(rows) > MAX_CDX + 1
        return records, [], {}, "partial" if invalid or limited else "ok", "limit" if limited else "malformed" if invalid else ""
    certs = index_json("https://crt.sh/", {"q": host, "output": "json"})
    if not isinstance(certs, list):
        raise ValueError("invalid CT response")
    accept_name = scope_ct_filter(host, rules)
    names = set()
    matched = 0
    invalid = False
    for cert in certs[:MAX_CERTS]:
        if not isinstance(cert, dict) or not isinstance(cert.get("name_value"), str):
            invalid = True
            continue
        sans = {n.rstrip(".").lower() for n in cert["name_value"].splitlines()}
        if host not in sans and str(cert.get("common_name", "")).rstrip(".").lower() != host:
            continue
        matched += 1
        for name in sans:
            try:
                name = domain_name(name)
            except ValueError:
                continue
            if accept_name(name):
                names.add(name)
    limited = len(certs) > MAX_CERTS
    checked = min(MAX_CERTS, len(certs))
    stats = {"inputCount": checked, "acceptedCount": matched, "rejectedCount": checked - matched}
    return [], sorted(names), stats, "partial" if invalid or limited else "ok", "limit" if limited else "malformed" if invalid else ""


def limit_tool_output():
    import resource
    resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_TOOL_OUTPUT, MAX_TOOL_OUTPUT))


def collect_tool(source, host):
    try:
        subprocess.run(["go", "install", TOOLS[source]], check=True, timeout=420,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        gopath = subprocess.run(["go", "env", "GOPATH"], capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return [], "failed", "install_failed"
    binary = str(Path(gopath) / "bin" / source)
    args = [binary, host] if source == "gau" else [binary, "-no-subs"]
    lines = []
    reason = ""
    with tempfile.TemporaryFile() as stream:
        try:
            result = subprocess.run(args, input=(host + "\n").encode() if source == "waybackurls" else b"",
                                    stdout=stream, stderr=subprocess.DEVNULL, timeout=480, preexec_fn=limit_tool_output)
            if result.returncode:
                reason = "collector_failed"
        except (OSError, subprocess.SubprocessError) as exc:
            reason = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "collector_failed"
        stream.seek(0)
        for raw in stream:
            # A killed collector may leave half a URL at the end of its output.
            if reason and not raw.endswith(b"\n"):
                continue
            try:
                lines.append(raw.decode("utf-8"))
            except UnicodeDecodeError:
                reason = reason or "malformed"
    return lines, ("partial" if lines else "failed") if reason else "ok", reason


def collector_payload(source, host, rules, missing=False):
    host = allowed_host(host, rules)
    names = []
    lines = []
    stats = {}
    if missing:
        state, detail = "failed", "missing_artifact"
    elif source in TOOLS:
        lines, state, detail = collect_tool(source, host)
    else:
        try:
            lines, names, stats, state, detail = public_index(source, host, rules)
        except (ValueError, OSError, HTTPException) as exc:
            state = "failed"
            detail = "provider_http_" + str(exc.code) if isinstance(exc, HTTPError) else (
                "malformed" if isinstance(exc, ValueError) else "provider_unavailable")
    record = normalize_records(lines, host)
    return {**record, **stats, "source": source, "state": state, "detail": detail, "assetNames": names,
            "collectedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", choices=SOURCES)
    parser.add_argument("output", type=Path)
    parser.add_argument("--missing", action="store_true")
    args = parser.parse_args()
    payload = collector_payload(args.source, os.environ["SCAN_HOST"], os.environ["TARGET_DOMAINS"], args.missing)
    args.output.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
