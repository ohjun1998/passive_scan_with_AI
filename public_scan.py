"""Collect public evidence for one host and write an offline Passive Scan dashboard."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from openpyxl import Workbook

from domain_scope import domain_name
from local_review import CHANGES, REVIEWS
from report_dashboard import read_dashboard, workbook_snapshot, write_dashboard
from request_load import build_request_load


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
    current["requestLoad"] = build_request_load(None, [host], mode="collect")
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
