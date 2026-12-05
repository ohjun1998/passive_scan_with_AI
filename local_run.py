"""Create a local Passive Scan dashboard from recorded data."""
import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from getpass import getpass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit, urlunsplit
import uuid
import webbrowser
from zipfile import BadZipFile, ZipFile

from openpyxl import Workbook

import local_review
from report_dashboard import is_http_status, read_dashboard, workbook_file_snapshot, workbook_snapshot, write_dashboard
from report_screenshots import image_name, merge_manifests

REPORT_NAME = re.compile(r"passive_recon_report_\d{8}_\d{4}(?:_review)?\.(?:html|xlsx)$", re.I)
def copy_images(source, dest):
    if not source.is_dir():
        return
    for item in source.iterdir():
        if image_name(item.name) and item.is_file() and not item.is_symlink():
            dest.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(item, dest / item.name)


def import_report(path, directory):
    runs = read_dashboard(path) if path.suffix.lower() == ".html" else [workbook_file_snapshot(path)]
    image_dir = directory / "screenshot_report" / "images"
    copy_images(path.parent / "screenshot_report" / "images", image_dir)
    manifest = path.parent / "screenshot_report" / "manifest.json"
    if manifest.is_file() and not manifest.is_symlink():
        image_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(manifest, image_dir.parent / manifest.name)
    if path.suffix.lower() == ".xlsx":
        runs[0]["images"] = sorted(p.name for p in image_dir.iterdir()) if image_dir.is_dir() else []
    else:
        # Keep known filenames even if only the HTML was selected. The viewer
        # can attach the matching files later without rewriting the report.
        runs[0]["images"] = list(dict.fromkeys(name for name in runs[0]["images"] if image_name(name)))
    output = directory / "dashboard.html"
    write_dashboard(output, runs)
    return output


def unpack_report(archive, dest, password, *, wrapped=True):
    """Copy only the expected report, images and optional history DB to a private stage."""
    with ZipFile(archive) as bundle:
        names = bundle.namelist()
        report_names = sorted(name for name in names if REPORT_NAME.fullmatch(name))
        if not report_names:
            inner = "passive_recon_report_secured.zip"
            if wrapped and names.count(inner) == 1:
                with bundle.open(inner) as source, (dest / inner).open("xb") as out:
                    shutil.copyfileobj(source, out)
                return unpack_report(dest / inner, dest, password, wrapped=False)
            raise ValueError("ZIP에서 Passive Scan HTML 또는 Excel 보고서를 찾지 못했습니다.")
        html = [n for n in report_names if n.lower().endswith(".html")]
        selected = (html or report_names)[-1]
        members = [info for info in bundle.infolist() if info.filename in (selected, "recon_history.db", "screenshot_report/manifest.json")
                   or (info.filename.startswith("screenshot_report/images/")
                       and image_name(info.filename.removeprefix("screenshot_report/images/")))]
        if sum(info.file_size for info in members) > shutil.disk_usage(dest).free:
            raise ValueError("ZIP 결과를 풀 디스크 여유 공간이 부족합니다.")
        if any(info.flag_bits & 1 for info in members) and not password:
            if password == "":
                raise ValueError("암호 ZIP입니다. ZIP 암호를 입력한 뒤 다시 실행하세요.")
            if not sys.stdin.isatty():
                raise ValueError("암호 ZIP입니다. 터미널에서 실행하거나 PASSIVE_SCAN_ZIP_PASSWORD를 지정하세요.")
            password = getpass("결과 ZIP 암호: ")
        for info in members:
            target = dest / info.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info, pwd=password.encode() if password else None) as source, target.open("xb") as out:
                shutil.copyfileobj(source, out)
        return dest / selected


def recorded_urls(path, *, response_counts=None):
    with path.open(encoding="utf-8-sig") as stream:
        har = json.load(stream)
    log = har.get("log") if isinstance(har, dict) else None
    entries = log.get("entries") if isinstance(log, dict) else None
    if not isinstance(entries, list):
        raise ValueError("HAR 파일에 log.entries 배열이 없습니다.")
    urls = {}
    hosts = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        request, response = entry.get("request"), entry.get("response")
        raw = request.get("url") if isinstance(request, dict) else None
        if not isinstance(raw, str) or re.search(r"[\x00-\x1f\x7f]", raw):
            continue
        try:
            parts = urlsplit(raw)
            host = parts.hostname
            if parts.scheme not in ("http", "https") or not host:
                continue
        except ValueError:
            continue
        url = urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path or "/", parts.query, ""))
        status = response.get("status") if isinstance(response, dict) else None
        if is_http_status(status):
            urls[url] = str(status)
            if response_counts is not None:
                response_counts[str(status)] += 1
        else:
            urls[url] = "ProbeError"
        hosts.add(host)
    return urls, sorted(hosts)


def from_har(path, directory, output_root):
    response_counts = Counter()
    observations, scope = recorded_urls(path, response_counts=response_counts)
    key = sha256(json.dumps(scope).encode()).hexdigest()[:16]
    prefix = "har-" + key + "-"
    previous = None
    for older in sorted(output_root.glob(prefix + "*/dashboard.html"), reverse=True):
        try:
            candidate = read_dashboard(older)[0]
        except (OSError, ValueError):
            continue
        if candidate["scope"] == scope and scope:
            previous = candidate
            break
    before = {r[0]: r[2] for r in previous["urls"]} if previous else {}
    reviews = {r[0]: r[1:] for r in previous["reviews"]} if previous else {}
    with closing(Workbook()) as wb:
        sheet = wb.active
        sheet.title = "HAR"
        sheet.append(["HAR 관측"])
        sheet.append(["No", "기능", "상태", "🎯 타겟 절대 경로 (URL)", "🔥 신규여부"])
        changes = wb.create_sheet(local_review.CHANGES)
        changes.append(["URL", "이전 상태", "현재 상태"])
        queue = wb.create_sheet(local_review.REVIEWS)
        queue.append(["URL", "상태", "담당자", "메모"])
        for index, (url, status) in enumerate(observations.items(), 1):
            if url in before and status != before[url]:
                changes.append([url, before[url], status])
            queue.append([url, *reviews.get(url, ["unreviewed", "", ""])])
            sheet.append([index, "", status, url, "-" if url in before else "🆕 NEW", "", "", "", "HAR", ""])
        current = workbook_snapshot(wb, generated=datetime.now(timezone.utc).isoformat(timespec="seconds"), scope=scope)
        current["responseStatusCounts"] = response_counts
    output = directory / "dashboard.html"
    write_dashboard(output, [current, previous] if previous else [current])
    return output, prefix


def run(source, output_root, *, ai=False, port=8731, password=None):
    source = source.expanduser().resolve(strict=True)
    output_root = output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".local-run-", dir=output_root) as tmp:
        stage = Path(tmp)
        result = stage / "report"
        result.mkdir(mode=0o700)
        prefix = "report-"
        if source.is_dir() and (source / "results").is_dir():
            if not (source / "targets.txt").is_file():
                raise ValueError("원시 결과 작업 폴더에는 targets.txt와 results/가 필요합니다.")
            from txt_to_excel import build_advanced_excel_report
            copy_images(source / "results" / "screenshots", result / "screenshot_report" / "images")
            merge_manifests(source / "results", result / "screenshot_report" / "manifest.json")
            output = build_advanced_excel_report(include_excel=False, offline=True, workspace=source, output_dir=result)
        elif source.suffix.lower() == ".har" and source.is_file():
            output, prefix = from_har(source, result, output_root)
        else:
            if source.is_dir():
                candidates = sorted(p for p in source.iterdir() if p.is_file() and REPORT_NAME.fullmatch(p.name))
                if (source / "dashboard.html").is_file():
                    candidates.append(source / "dashboard.html")
                if not candidates:
                    raise ValueError("보고서 폴더에서 지원하는 HTML 또는 XLSX 파일을 찾지 못했습니다.")
                source = next((p for p in reversed(candidates) if p.suffix.lower() == ".html"), candidates[-1])
            if source.suffix.lower() == ".zip":
                source = unpack_report(source, stage, password)
            if source.suffix.lower() not in {".html", ".xlsx"}:
                raise ValueError("HAR, Passive Scan HTML·XLSX·ZIP 또는 결과 폴더를 지정하세요.")
            output = import_report(source, result)
            history = source.parent / "recon_history.db"
            if history.is_file() and not history.is_symlink():
                shutil.copyfile(history, result / history.name)
        if ai:
            output = local_review.build_review(output, port=port)
        final = output_root / (prefix + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-") + uuid.uuid4().hex[:8])
        result.rename(final)
        return final / output.name


def choose_file(parser):
    try:
        import tkinter as tk
        from tkinter.filedialog import askopenfilename
    except ImportError:
        parser.error("파일 경로를 인자로 지정하세요. 파일 선택 창에는 tkinter가 필요합니다.")
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            return askopenfilename(title="로컬 Passive Scan 입력 선택",
                                   filetypes=[("보고서 및 기록", "*.har *.zip *.html *.xlsx"), ("모든 파일", "*")])
        finally:
            root.destroy()
    except tk.TclError:
        parser.error("파일 선택 창을 열 수 없습니다. 파일 또는 폴더 경로를 인자로 지정하세요.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="저장된 자료로 로컬 HTML 대시보드를 생성합니다.")
    parser.add_argument("input", nargs="?", type=Path, help="HAR, 결과 ZIP, HTML, XLSX, 또는 결과 작업 폴더")
    parser.add_argument("--output", type=Path, default=Path.home() / "PassiveScanReports", help="결과를 보관할 상위 폴더")
    parser.add_argument("--ai", action="store_true", help="이 PC의 Halogen으로 검토")
    parser.add_argument("--port", type=int, default=8731, help="Halogen 로컬 포트")
    parser.add_argument("--open", action="store_true", help="완료한 HTML을 기본 브라우저에서 열기")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port 값은 1~65535여야 합니다.")
    source = args.input or choose_file(parser)
    if not source:
        return
    try:
        output = run(Path(source), args.output, ai=args.ai, port=args.port,
                     password=os.environ.get("PASSIVE_SCAN_ZIP_PASSWORD"))
    except (OSError, ValueError, BadZipFile, RuntimeError, KeyError, sqlite3.Error) as exc:
        parser.exit(2, f"로컬 보고서 생성 실패: {exc}\n")
    print(output)
    if args.open or args.input is None:
        webbrowser.open(output.as_uri())


if __name__ == "__main__":
    main()
