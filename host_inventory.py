"""Prepare an exact-host archive inventory for a collect dispatch."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit, urlunsplit

from domain_scope import allowed_host, domain_name

SOURCES = ("gau", "waybackurls")


def archive_urls(lines, host):
    urls = set()
    for line in lines:
        try:
            raw = line.strip()
            if not raw or any(ord(ch) < 32 for ch in raw):
                continue
            url = urlsplit(raw)
            if url.scheme not in ("http", "https") or url.hostname != host or url.username is not None:
                continue
            port = url.port
            netloc = host if port is None else f"{host}:{port}"
            urls.add(urlunsplit((url.scheme, netloc, url.path or "/", "", "")))
        except ValueError:
            continue
    return sorted(urls)


def render(host, directory, output):
    from openpyxl import Workbook
    from local_review import CHANGES, REVIEWS
    from report_dashboard import workbook_snapshot, write_dashboard

    urls = defaultdict(list)
    for source in SOURCES:
        data = json.loads((directory / f"{source}.json").read_text(encoding="utf-8"))
        if data["host"] != host or not isinstance(data["urls"], list):
            raise ValueError("수집 결과의 도메인 또는 형식이 일치하지 않습니다.")
        for url in archive_urls(data["urls"], host):
            urls[url].append(source)
    wb = Workbook()
    try:
        sheet = wb.active
        sheet.title = "공개 아카이브"
        sheet.append(["공개 아카이브에서 반환한 경로"])
        sheet.append(["번호", "분류", "상태", "🎯 타겟 절대 경로 (URL)", "🔥 신규여부"])
        wb.create_sheet(CHANGES).append(["URL", "이전 상태", "현재 상태"])
        wb.create_sheet(REVIEWS).append(["URL", "상태", "담당자", "메모"])
        for number, (url, sources) in enumerate(sorted(urls.items()), 1):
            sheet.append([number, "", "NotProbed", url, "", "", "", "", ", ".join(sources)])
        snapshot = workbook_snapshot(wb, generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), scope=[host])
        write_dashboard(output, [snapshot])
    finally:
        wb.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("scope", "normalize", "report"))
    parser.add_argument("--file", type=Path)
    args = parser.parse_args()
    if args.step == "scope":
        if os.environ["SCAN_MODE"] != "collect":
            parser.exit(1, "단일 도메인 입력에는 collect 모드를 선택하세요.\n")
        try:
            host = allowed_host(os.environ["TARGET_DOMAIN"], os.environ["TARGET_DOMAINS"])
        except ValueError as exc:
            parser.exit(1, str(exc) + "\n")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
            stream.write("host=" + host + "\n")
    elif args.step == "normalize":
        host = domain_name(os.environ["SCAN_HOST"])
        args.file.write_text(json.dumps({"host": host, "urls": archive_urls(sys.stdin, host)}), encoding="utf-8")
    else:
        render(domain_name(os.environ["SCAN_HOST"]), Path("inventory"), args.file)


if __name__ == "__main__":
    main()
