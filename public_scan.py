"""Collect public evidence for one host and write an offline Passive Scan dashboard."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
from ipaddress import ip_address
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from openpyxl import Workbook

from local_review import CHANGES, REVIEWS
from report_dashboard import read_dashboard, workbook_snapshot, write_dashboard


def domain_name(value):
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("도메인 하나를 입력하세요.")
    value = value.strip()
    try:
        parsed = urlsplit(value if "://" in value else "//" + value)
        if (parsed.scheme not in ("", "http", "https") or parsed.username is not None or parsed.password is not None
                or parsed.port is not None or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise ValueError
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
        if len(host) > 253 or "." not in host or not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")
        ) or host.split(".")[-1].isdigit():
            raise ValueError
        try:
            ip_address(host)
        except ValueError:
            return host
    except (UnicodeError, ValueError):
        pass
    raise ValueError("경로나 포트가 없는 도메인을 입력하세요. 예: example.com")


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request_json(endpoint, params):
    request = Request(endpoint + "?" + urlencode(params), headers={
        "Accept": "application/json", "User-Agent": "PassiveScanLocal/1.0 (public-records)"
    })
    limit = 16 * 1024 * 1024
    deadline = time.monotonic() + 45
    data = bytearray()
    with build_opener(NoRedirect()).open(request, timeout=20) as reply:
        while True:
            if time.monotonic() > deadline:
                raise TimeoutError("공개 기록 조회 시간 초과")
            chunk = reply.read1(65536)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("공개 출처의 응답 크기 초과")
    return json.loads(data)


def certificates(host):
    data = request_json("https://crt.sh/", {"q": host, "output": "json"})
    if not isinstance(data, list):
        raise ValueError("인증서 로그의 응답 형식 오류")
    by_id = {}
    for cert in data:
        if not isinstance(cert, dict):
            raise ValueError("인증서 로그의 행 형식 오류")
        names = str(cert.get("name_value") or "").lower().splitlines()
        if host not in names and host != str(cert.get("common_name") or "").lower():
            continue
        identifier = str(cert.get("id") or "")
        if identifier.isdecimal():
            by_id[identifier] = [identifier, str(cert.get("issuer_name") or ""),
                                 str(cert.get("not_before") or ""), str(cert.get("not_after") or "")]
    return sorted(by_id.values(), key=lambda row: (row[2], row[0]), reverse=True)


def archive_snapshot(host):
    url = "https://" + host + "/"
    data = request_json("https://archive.org/wayback/available", {"url": url})
    if not isinstance(data, dict) or not isinstance(data.get("archived_snapshots"), dict):
        raise ValueError("Wayback의 응답 형식 오류")
    record = data["archived_snapshots"].get("closest")
    if record is None:
        return []
    if not isinstance(record, dict) or type(record.get("available")) is not bool:
        raise ValueError("Wayback의 스냅샷 형식 오류")
    if not record["available"]:
        return []
    stamp = datetime.strptime(record["timestamp"], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return [[url, stamp.isoformat(), str(record.get("status", "")), str(record.get("url", ""))]]


def scan(host, output_root, progress):
    host = domain_name(host)
    key = sha256(host.encode()).hexdigest()[:16]
    prefix = f"passive-{key}-"
    stamp = datetime.now(timezone.utc)
    sources = []
    with closing(Workbook()) as wb:
        wb.active.title = CHANGES
        wb.active.append(["URL", "이전 상태", "현재 상태"])
        wb.create_sheet(REVIEWS).append(["URL", "상태", "담당자", "메모"])
        for name, reader, headers in (
            ("crt.sh", certificates, ["로그 ID", "발급자", "유효 기간 시작", "유효 기간 종료"]),
            ("Wayback Machine", archive_snapshot, ["조회 URL", "보관 시각 (UTC)", "보관 당시 상태", "스냅샷 주소"])
        ):
            progress(name + " 조회 중")
            try:
                rows = reader(host)
                state, note = ("기록 확인" if rows else "기록 없음"), ""
            except (OSError, HTTPException, ValueError, KeyError, TypeError) as exc:
                rows = []
                state = "조회 실패"
                if isinstance(exc, HTTPError):
                    note = f"공개 출처 HTTP {exc.code}"
                elif isinstance(exc, (TimeoutError, OSError, HTTPException)):
                    note = "공개 출처 연결 실패 또는 시간 초과"
                else:
                    note = "공개 출처 응답을 해석할 수 없습니다."
            sheet = wb.create_sheet(name)
            sheet.append(headers)
            for row in rows:
                sheet.append(row)
            sources.append([name, state, len(rows), note])
        progress("HTML 보고서 생성 중")
        current = workbook_snapshot(wb, generated=stamp.isoformat(timespec="seconds"), scope=[host])
    current["publicRecords"] = sources
    # Archive status describes the capture, never the current HTTP response of the host.
    if any(s[2] for s in sources):
        current["assets"] = [[host, "NotProbed", "", "", int(bool(sources[1][2]))]]
    if sources[1][2]:
        current["urls"] = [["https://" + host + "/", host, "NotProbed", "", "Wayback Machine", "", "", "", ""]]
    runs = [current]
    for old in sorted(output_root.glob(prefix + "*/dashboard.html"), reverse=True):
        try:
            prior = read_dashboard(old)[0]
        except (OSError, ValueError):
            continue
        if prior.get("scope") == [host] and "publicRecords" in prior:
            runs.append(prior)
            break
    final = output_root / (prefix + stamp.strftime("%Y%m%dT%H%M%S%fZ-") + uuid4().hex[:8])
    with TemporaryDirectory(dir=output_root, prefix=".passive-") as tmp:
        stage = Path(tmp) / "report"
        stage.mkdir(mode=0o700)
        write_dashboard(stage / "dashboard.html", runs)
        (stage / "domain.txt").write_text(host, encoding="ascii")
        stage.rename(final)
    failures = sum(s[1] == "조회 실패" for s in sources)
    return final / "dashboard.html", failures
