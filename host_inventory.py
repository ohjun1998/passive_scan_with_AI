"""Create single-host archive reports from saved evidence and a compatible prior run."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

from archive_observations import archive_timestamp, normalize_records, observation, query_signature, PROVIDERS
from domain_scope import (allowed_host, domain_name, repository_targets, scope_ct_filter, scope_inventory,
                          scope_policy_fingerprint, workflow_archive_hosts)
from recon_history import compare, snapshot

SOURCES = ("gau", "waybackurls", "wayback-cdx", "crt-sh")
STATES = ("ok", "partial", "failed")


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def archive_urls(lines, host):
    """Canonical URL-only view for callers using the original import format."""
    return normalize_records(lines, host)["urls"]


def number(value):
    if type(value) is not int or not 0 <= value < 2 ** 53:
        raise ValueError("수집 기록 건수가 올바르지 않습니다.")
    return value


def safe_record(row, host):
    url = row["url"]
    parsed = observation(url, host)
    if not parsed or parsed[0] != url:
        raise ValueError("아카이브 경로의 호스트 또는 형식이 올바르지 않습니다.")
    keys = row["keys"]
    if not isinstance(keys, list) or len(keys) > 64 or not all(
            isinstance(k, str) and query_signature(k + "=") == ((k,), False) for k in keys):
        raise ValueError("아카이브 파라미터 이름이 올바르지 않습니다.")
    if type(row["keysRedacted"]) is not bool or row.get("provider") not in (None, *PROVIDERS.values()):
        raise ValueError("아카이브 출처 또는 파라미터 근거가 올바르지 않습니다.")
    return {**{k: row.get(k) for k in ("url", "keysRedacted", "provider")}, "keys": sorted(set(keys)),
            "count": number(row["count"]), "firstArchive": archive_timestamp(row.get("firstArchive")),
            "lastArchive": archive_timestamp(row.get("lastArchive"))}


EXPLANATIONS = {
    "limit": "출처의 조회 한도에 도달했습니다.", "malformed": "일부 자료를 해석할 수 없었습니다.",
    "install_failed": "수집 도구 설치에 실패했습니다.", "collector_failed": "수집 도구가 정상 종료되지 않았습니다.",
    "timeout": "출처 조회 시간이 초과됐습니다.", "provider_unavailable": "원자료 제공처에 연결하지 못했습니다.",
    "missing_artifact": "해당 출처의 결과 파일을 받지 못했습니다.",
}


def source_meta(data, name):
    state = data.get("state", "ok")
    if state not in STATES or data.get("source", name) != name:
        raise ValueError("수집 상태 또는 출처가 올바르지 않습니다.")
    detail = data.get("detail", "")
    if not isinstance(detail, str) or len(detail) > 200:
        raise ValueError("수집 상태 설명을 확인하세요.")
    if detail.startswith("provider_http_") and detail[14:].isdigit():
        detail = "원자료 제공처 HTTP " + detail[14:]
    detail = EXPLANATIONS.get(detail, detail)
    if not detail and state == "ok" and name in ("gau", "waybackurls"):
        detail = "도구 실행 완료 · 개별 원자료 제공처의 응답 상태는 미기록"
    return {"name": name, "state": state, "detail": detail, "collectedAt": archive_timestamp(data.get("collectedAt")),
            **{k: number(data.get(k, 0)) for k in ("inputCount", "acceptedCount", "rejectedCount")}}


def build_recon(host, policy, shards, generated=None):
    from business_evidence import build_business_evidence
    allowed_host(host, policy)
    sources, observations = [], []
    by_url = defaultdict(lambda: defaultdict(list))
    accept_asset = scope_ct_filter(host, policy)
    for name in SOURCES:
        shard = shards.get(name, {"host": host, "state": "failed", "detail": "수집 결과 없음", "records": []})
        if shard.get("host") != host:
            raise ValueError("수집 결과의 호스트가 다릅니다.")
        if "records" not in shard:
            legacy = normalize_records(shard["urls"], host)
            # The original collector discarded query strings before storing its URL list.
            for r in legacy["records"]:
                r["keysRedacted"] = True
            shard = {**legacy, **shard}
        meta = source_meta(shard, name)
        sources.append(meta)
        for row in shard["records"]:
            r = safe_record(row, host)
            if not r["count"] or meta["state"] == "failed":
                raise ValueError("수집 실패나 빈 기록에 관찰값이 들어 있습니다.")
            key = (tuple(r["keys"]), r["keysRedacted"])
            by_url[r["url"]][key].append({"source": name, **{k:r[k] for k in ("provider","firstArchive","lastArchive","count")}})
        if shard["records"]:
            observations.append({"host": host, "source": name})
        for asset in shard.get("assetNames", ()):
            try:
                asset = domain_name(asset)
            except ValueError:
                continue
            if meta["state"] != "failed" and accept_asset(asset):
                observations.append({"host": asset, "source": name})
    paths = []
    for url, groups in sorted(by_url.items()):
        variants = [{"keys": list(keys), "keysRedacted": redacted, "count": sum(e["count"] for e in evidence),
                     "evidence": evidence} for (keys,redacted),evidence in sorted(groups.items())]
        paths.append({"url": url, "variants": variants})
    return {"version": 1, "host": host, "generated": generated or timestamp(), "sources": sources, "paths": paths,
            "scope": scope_inventory(host, policy, observations), "policyId": scope_policy_fingerprint(host, policy),
            "business": build_business_evidence(host, [], archive_urls=tuple(by_url))}


def write_report(recon, output):
    from openpyxl import Workbook
    from local_review import CHANGES, REVIEWS
    from report_dashboard import workbook_snapshot, write_dashboard
    from request_load import build_request_load
    wb = Workbook()
    try:
        sheet = wb.active
        sheet.title = "공개 아카이브"
        sheet.append(["공개 아카이브에서 반환한 경로"])
        sheet.append(["번호", "분류", "상태", "🎯 타겟 절대 경로 (URL)", "🔥 신규여부"])
        wb.create_sheet(CHANGES).append(["URL", "이전 상태", "현재 상태"])
        wb.create_sheet(REVIEWS).append(["URL", "상태", "담당자", "메모"])
        new = set(recon["comparison"]["newPaths"])
        for i, path in enumerate(recon["paths"], 1):
            labels = sorted({e["source"] for v in path["variants"] for e in v["evidence"]})
            sheet.append([i, "", "NotProbed", path["url"], "🆕 NEW" if path["url"] in new else "",
                          "", "", "", ", ".join(labels)])
        run = workbook_snapshot(wb, generated=recon["generated"], scope=[recon["host"]])
    finally:
        wb.close()
    run["archiveRecon"] = recon
    run["requestLoad"] = build_request_load(None, [recon["host"]], mode="collect")
    write_dashboard(output, [run])


def render(host, directory, output, *, policy=None, baseline=None, snapshot_path=None):
    policy = host if policy is None else policy
    shards = {}
    for name in SOURCES:
        path = directory / (name + ".json")
        if path.is_file():
            shards[name] = json.loads(path.read_text(encoding="utf-8"))
    recon = build_recon(host, policy, shards)
    previous = json.loads(baseline.read_text(encoding="utf-8")) if baseline and baseline.is_file() else None
    recon["comparison"] = compare(recon, previous)
    if previous is None and os.environ.get("BASELINE_STATE") == "unavailable":
        recon["comparison"]["lookupFailed"] = True
    write_report(recon, output)
    if snapshot_path:
        snapshot_path.write_text(json.dumps(snapshot(recon), ensure_ascii=False), encoding="utf-8")
    return output


def read_archive(path):
    from business_evidence import validate_business_evidence
    from report_dashboard import read_dashboard
    run = read_dashboard(path)[0]
    if len(run["scope"]) != 1:
        raise ValueError("단일 호스트 아카이브 보고서를 선택하세요.")
    host = domain_name(run["scope"][0])
    data = run.get("archiveRecon")
    if data is None:
        # Legacy exact-host exports contain just the collector attribution and NotProbed paths.
        if run.get("publicRecords") is not None or run.get("featureWalk") or run.get("featureWalks") or not run["urls"]:
            raise ValueError("이 파일에서 단일 호스트 아카이브 수집 근거를 확인할 수 없습니다.")
        shards = {}
        for row in run["urls"]:
            if len(row) < 5 or row[2] != "NotProbed":
                raise ValueError("단일 호스트 아카이브 HTML을 선택하세요.")
            for name in row[4].split(", "):
                if name not in ("gau", "waybackurls"):
                    raise ValueError("이전 보고서의 수집 출처가 일치하지 않습니다.")
                shards.setdefault(name, {"host": host, "urls": [], "state": "partial",
                                         "detail": "이전 형식 · 출처 상태 미기록"})["urls"].append(row[0])
        recon = build_recon(host, host, shards, run["generated"])
        recon["scope"]["rules"] = [host]
        recon["policyId"] = "legacy-unknown"
        recon["comparison"] = compare(recon)
        return recon

    if data["host"] != host or data.get("version") != 1 or not archive_timestamp(run["generated"]):
        raise ValueError("아카이브 보고서의 호스트, 시각 또는 형식이 일치하지 않습니다.")
    scope = data["scope"]
    policy = "\n".join(scope["rules"])
    allowed_host(host, policy)
    # Reconstruct data used by the HTML template. Original HTML and extra sheets are never served.
    shards = {}
    for source in data["sources"]:
        name = source["name"]
        if name not in SOURCES or name in shards:
            raise ValueError("저장된 보고서에 알 수 없는 출처가 있습니다.")
        shards[name] = {**source_meta(source, name), "host": host, "records": []}
    for path_row in data["paths"]:
        for variant in path_row["variants"]:
            for evidence in variant["evidence"]:
                name = evidence["source"]
                shards[name]["records"].append({**evidence, "url": path_row["url"],
                                                "keys": variant["keys"], "keysRedacted": variant["keysRedacted"]})
    rebuilt = build_recon(host, policy, shards, run["generated"])
    if data["policyId"] != rebuilt["policyId"] and data["policyId"] != "legacy-unknown":
        raise ValueError("보고서의 범위 규칙과 비교 기준이 일치하지 않습니다.")
    rebuilt["policyId"] = data["policyId"]
    rebuilt["scope"] = scope_inventory(host, policy, scope["assets"])
    validate_business_evidence(host, data["business"])
    rebuilt["business"] = data["business"]
    rebuilt["comparison"] = saved_comparison(data.get("comparison"), host)
    return rebuilt


def saved_comparison(raw, host):
    empty = {"state": "no_baseline", "previousAt": None, "commonSources": [], "complete": False,
             "newHosts": [], "newPaths": [], "newSignatures": [], "notObservedPaths": [], "uncertainPaths": []}
    if not isinstance(raw, dict) or raw.get("state") not in ("compared", "incompatible", "no_baseline"):
        return empty
    result = {**empty, "state": raw["state"]}
    if raw.get("lookupFailed") is True:
        result["lookupFailed"] = True
    if raw["state"] != "compared":
        return result
    result.update(previousAt=archive_timestamp(raw.get("previousAt")), complete=raw.get("complete") is True,
                  commonSources=sorted(set(raw.get("commonSources", ())) & set(SOURCES)))
    result["newHosts"] = sorted({domain_name(h) for h in raw.get("newHosts", ())})
    for key in ("newPaths", "notObservedPaths", "uncertainPaths"):
        result[key] = archive_urls(raw.get(key, ()), host)
    for sig in raw.get("newSignatures", ()):
        checked = safe_record({**sig, "count": 1}, host)
        result["newSignatures"].append({k: checked[k] for k in ("url", "keys", "keysRedacted")})
    return result


def enrich_report(report_path, output_path, files=(), previous=None):
    from business_evidence import attach_archive_evidence, build_business_evidence, merge_business_evidence
    from scope_evidence import evidence_hosts
    try:
        recon = read_archive(Path(report_path))
        host, scope = recon["host"], recon["scope"]
        files = list(files)
        if files:
            hosts = evidence_hosts(files, scope_ct_filter(host, "\n".join(scope["rules"])))
            recon["scope"] = scope_inventory(host, "\n".join(scope["rules"]), [*scope["assets"], *hosts])
            joined = merge_business_evidence(host, recon["business"], build_business_evidence(host, files))
            recon["business"] = attach_archive_evidence(host, joined, [p["url"] for p in recon["paths"]])
        if previous:
            recon["comparison"] = compare(recon, snapshot(read_archive(Path(previous))))
        write_report(recon, Path(output_path))
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("보고서 또는 참고 자료의 근거 형식을 확인하세요.") from exc
    return output_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", choices=("route", "targets", "scope", "normalize", "report", "enrich"))
    parser.add_argument("--file", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--evidence", type=Path, action="append", default=[])
    args = parser.parse_args()
    if args.step in ("route", "scope"):
        try:
            hosts = workflow_archive_hosts(os.environ.get("TARGET_DOMAINS", ""), os.environ.get("SCAN_MODE"))
            if len(hosts) * len(SOURCES) > 256:
                raise ValueError(f"GitHub Actions의 실행당 256개 매트릭스 한도로 인해 정확한 호스트를 {256 // len(SOURCES)}개씩 나눠 등록하세요.")
            if args.step == "route":
                route = "archives" if hosts else "repository"
                indices = json.dumps(list(range(len(hosts))), separators=(",", ":"))
                output = f"route={route}\nhosts={indices}\n"
            else:
                index = os.environ.get("SCOPE_INDEX", "0")
                if not index.isascii() or not index.isdecimal() or int(index) >= len(hosts):
                    raise ValueError("단일 호스트 수집 대상 번호가 등록된 범위를 벗어났습니다.")
                output = f"host={hosts[int(index)]}\n"
        except ValueError as exc:
            parser.exit(1, str(exc) + "\n")
        with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as stream:
            stream.write(output)
    elif not args.file:
        parser.error("--file 파일을 지정하세요.")
    elif args.step == "targets":
        try:
            targets = repository_targets(os.environ.get("TARGET_DOMAINS", ""))
        except ValueError as exc:
            parser.exit(1, str(exc) + "\n")
        args.file.write_text("\n".join(targets) + "\n", encoding="utf-8")
    elif args.step == "normalize":
        shard = normalize_records(sys.stdin, domain_name(os.environ["SCAN_HOST"]))
        shard.update(source=os.environ["SOURCE"], state=os.environ.get("SOURCE_STATE","ok"),
                     detail=os.environ.get("SOURCE_DETAIL",""), collectedAt=timestamp())
        args.file.write_text(json.dumps(shard, ensure_ascii=False), encoding="utf-8")
    elif args.step == "enrich":
        if not args.output:
            parser.error("--output HTML 경로를 지정하세요.")
        enrich_report(args.file, args.output, ((p.name, p.read_bytes()) for p in args.evidence), args.baseline)
    else:
        render(domain_name(os.environ["SCAN_HOST"]), Path("inventory"), args.file,
               policy=os.environ["TARGET_DOMAINS"], baseline=args.baseline, snapshot_path=args.snapshot)


if __name__ == "__main__":
    main()
