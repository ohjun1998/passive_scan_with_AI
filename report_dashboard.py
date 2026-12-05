"""Build a self-contained viewer for a completed Passive Scan report."""
import argparse
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from openpyxl import load_workbook

from local_review import CHANGES, REVIEWS, SECRETS, group_items, read_workbook

from report_codec import dashboard_blocks, unpack_document
from report_observations import apply_observations, load_baseline, snapshot_mode
from report_privacy import ShareRedactor
from review_evidence import prepare_evidence
from report_screenshots import screenshot_assets
TEMPLATE = Path(__file__).with_name("dashboard.html")
SUBDOMAINS = "🌐 서브도메인 연혁(Wayback)"


def records(sheet, start=2, width=None):
    for row in sheet.iter_rows(min_row=start, max_col=width, values_only=True):
        if any(cell is not None for cell in row):
            yield ["" if cell is None else str(cell) for cell in row]


def hostname(url):
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


def workbook_snapshot(wb, *, generated, scope=(), scripts=(), images=()):
    observations = {}
    domains = {}
    js = set(scripts)
    additional = []
    for sheet in wb:
        if sheet.title in (SECRETS, CHANGES, REVIEWS):
            continue
        if sheet.title == SUBDOMAINS:
            for _, status, name, first_seen, marker in records(sheet, width=5):
                domains[name] = [name, status, first_seen, marker]
            continue
        head = next(sheet.iter_rows(min_row=2, max_row=2, max_col=5, values_only=True), ())
        if head[3:5] != ("🎯 타겟 절대 경로 (URL)", "🔥 신규여부"):
            cells = list(records(sheet, 1))
            if cells:
                additional.append({"title": sheet.title, "headers": cells[0], "rows": cells[1:]})
            continue
        for cells in records(sheet, 3):
            _, category, status, url, marker, _, server, tech, source, files = (cells + [""] * 10)[:10]
            if not url:
                continue
            host = hostname(url)
            observations[url] = [url, host, status, category, source, marker, server, tech, files]
            if host:
                domains.setdefault(host, [host, "", "", ""])
            if files not in ("", "-"):
                js.update(files.split(", "))
            if re.search(r"\.m?js(?:[?#]|$)", url, re.I):
                js.add(url)
    items, secrets = read_workbook(wb)
    for source, _, _ in secrets:
        if source:
            js.add(source)
    positions = {item.url: i for i, item in enumerate(items)}
    groups = [[key[0], key[1], [positions[item.url] for item in group]]
              for key, group in group_items(items).items()]
    counts = Counter(row[1] for row in observations.values())
    return {
        "generated": generated, "scope": sorted(set(scope)), "urls": list(observations.values()),
        "assets": [domains[h] + [counts[h]] for h in sorted(domains)],
        "scripts": sorted(js), "images": sorted(images),
        "changes": list(records(wb[CHANGES], width=3)), "reviews": list(records(wb[REVIEWS], width=4)),
        "secrets": [[source, detector, state, name] for (source, detector, state), entries in secrets.items()
                    for _, name in entries],
        "items": [asdict(item) for item in items], "groups": groups, "suggestions": {}, "model_calls": 0,
        "reviewed": False, "extra": additional,
    }


def read_dashboard(path):
    document = path.read_text(encoding="utf-8")
    payload = unpack_document(document)
    runs = payload.get("runs")
    if not isinstance(runs, list) or not runs:
        raise ValueError("실행 기록을 찾을 수 없습니다.")
    arrays = ("scope", "urls", "assets", "scripts", "images", "changes", "reviews",
              "secrets", "items", "groups", "extra")
    for run in runs:
        if (not isinstance(run, dict) or any(not isinstance(run.get(key), list) for key in arrays)
                or not isinstance(run.get("suggestions"), dict) or type(run.get("model_calls")) is not int
                or not isinstance(run.get("generated"), str)):
            raise ValueError("HTML 보고서의 실행 데이터 형식이 올바르지 않습니다.")
    return runs


def with_candidate_groups(walk):
    inventory = walk.get("inventory") if isinstance(walk, dict) else None
    if not isinstance(inventory, dict) or "candidate_groups" in inventory or not isinstance(inventory.get("unmatched"), list):
        return walk
    from feature_inventory import candidate_groups
    groups = candidate_groups(inventory["unmatched"], walk.get("features", []))
    return {**walk, "inventory": {**inventory, "candidate_groups": groups}}


def is_http_status(status):
    return type(status) is int and 100 <= status <= 599


def feature_response_counts(walks):
    counts = Counter()
    for walk in walks:
        if not isinstance(walk, dict) or not isinstance(walk.get("features"), list):
            return None
        for feature in walk["features"]:
            if not isinstance(feature, dict) or not isinstance(feature.get("rows"), list):
                return None
            for row in feature["rows"]:
                if isinstance(row, dict) and row.get("state") == "response" and is_http_status(row.get("status")):
                    counts[str(row["status"])] += 1
    return counts


def write_dashboard(path, runs):
    prepared = []
    for index, run in enumerate(runs):
        item = run.copy()
        assets = screenshot_assets(run, path.parent if index == 0 else None)
        if assets:
            item["imageAssets"] = assets
        else:
            item.pop("imageAssets", None)
        walks = []
        if isinstance(run.get("featureWalks"), list):
            walks = [with_candidate_groups(walk) for walk in run["featureWalks"]]
            item["featureWalks"] = walks
        elif isinstance(run.get("featureWalk"), dict):
            item["featureWalk"] = with_candidate_groups(run["featureWalk"])
            walks = [item["featureWalk"]]
        if walks and run.get("responseStatusSource") != "url-probes":
            counts = feature_response_counts(walks)
            if counts is not None:
                item["responseStatusCounts"] = counts
        prepared.append(item)
    prepared = apply_observations(prepared)
    for item in prepared:
        prepare_evidence(item)
    prepared = ShareRedactor().redact_payload(prepared)
    document = TEMPLATE.read_text(encoding="utf-8").replace("<!--REPORT_DATA-->", dashboard_blocks(prepared), 1)
    temporary = None
    try:
        with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(document)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_feature_walk(path, scope):
    walk = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(walk, dict) or not isinstance(walk.get("origin"), str):
        raise ValueError("기능별 브라우저 기록에 사이트 주소가 필요합니다.")
    origin = urlsplit(walk["origin"])
    if (origin.scheme != "https" or origin.hostname not in scope
            or origin.netloc != origin.hostname or origin.path not in ("", "/")
            or origin.query or origin.fragment):
        raise ValueError("기능별 브라우저 기록의 사이트 주소가 이번 보고서의 대상과 일치하지 않습니다.")
    features = walk.get("features")
    if not isinstance(features, list) or not features:
        raise ValueError("기능별 브라우저 기록에 실행한 시나리오 또는 미실행 사유가 필요합니다.")
    for feature in features:
        if (not isinstance(feature, dict) or not all(isinstance(feature.get(k), str) and feature[k]
                                                    for k in ("id", "name", "state"))
                or not isinstance(feature.get("rows"), list)
                or not all(isinstance(row, dict) and isinstance(row.get("state"), str) for row in feature["rows"])):
            raise ValueError("기능별 브라우저 기록의 시나리오 또는 요청·응답 형식이 올바르지 않습니다.")
    return walk


def generate_dashboard(wb, output, scope, scripts, previous_dir, *, response_counts=None, feature_walk=None,
                       feature_discovery=None, request_load=None, execution_options=None, baseline=None):
    images = output.parent / "screenshot_report" / "images"
    formats = {".png", ".jpg", ".jpeg", ".webp"}
    names = [p.name for p in images.iterdir() if p.is_file() and p.suffix.lower() in formats] if images.is_dir() else []
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    current = workbook_snapshot(wb, generated=stamp, scope=scope, scripts=scripts, images=names)
    if response_counts is not None:
        current["responseStatusCounts"] = response_counts
    if feature_discovery is not None:
        current["featureDiscovery"] = feature_discovery
    if request_load is not None:
        current["requestLoad"] = request_load
    if execution_options is not None:
        current["executionOptions"] = execution_options
    if feature_walk is not None:
        current["featureWalk"] = feature_walk
        # The main dashboard counts URL probes; browser responses appear in the feature view.
        current["responseStatusSource"] = "url-probes"
    runs = [current]
    state, prior = baseline if baseline is not None else load_baseline(previous_dir, current["scope"], snapshot_mode(current))
    current["historyComparison"] = {"state": state}
    assigned = os.environ.get("REPORT_ASSIGNED_URLS", "")
    if assigned.isascii() and assigned.isdecimal():
        current["urlCoverage"] = {"assigned": int(assigned)}
    run_number = os.environ.get("GITHUB_RUN_NUMBER", "")
    if run_number.isascii() and run_number.isdecimal():
        current["runId"] = int(run_number)
    if prior is not None:
        # Only the new run's image directory accompanies the artifact.
        runs.append(dict(prior, images=[]))
    write_dashboard(output, runs)


def workbook_file_snapshot(path):
    match = re.fullmatch(r"passive_recon_report_(\d{8}_\d{4})", path.stem)
    stamp = datetime.strptime(match[1], "%Y%m%d_%H%M").isoformat(timespec="minutes") if match else ""
    with closing(load_workbook(path, read_only=True, data_only=True)) as wb:
        return workbook_snapshot(wb, generated=stamp)


def main():
    parser = argparse.ArgumentParser(description="보관한 Excel 보고서를 오프라인 HTML 대시보드로 변환합니다.")
    parser.add_argument("workbook", type=Path)
    args = parser.parse_args()
    path = args.workbook
    snapshot = workbook_file_snapshot(path)
    output = path.with_suffix(".html")
    write_dashboard(output, [snapshot])
    print(output)


if __name__ == "__main__":
    main()
