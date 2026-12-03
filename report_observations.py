"""Describe what two saved URL inventories can actually establish."""
from collections import Counter, defaultdict
import os
import re
from urllib.parse import urlsplit

from report_privacy import has_private_query


FIRST = "기준선 · 최초 관측"
NO_COMPARISON = "기준선 · 비교 불가"
NEW = "🆕 NEW"
PRIVATE = "비교 제외"


def _normal_snapshot(run):
    return not ("archiveRecon" in run or "publicRecords" in run)


def snapshot_mode(run):
    return (run.get("executionOptions") or {}).get("mode") or (run.get("requestLoad") or {}).get("mode")


def _same_scope(prior, expected, mode):
    prior_mode = snapshot_mode(prior)
    return bool(expected and _normal_snapshot(prior) and set(prior["scope"]) == expected
                and not (mode and prior_mode and mode != prior_mode))


def load_baseline(previous_dir, scope, mode=None):
    from report_dashboard import read_dashboard

    expected = set(scope)
    invalid = False
    incompatible = False
    for path in sorted(previous_dir.glob("passive_recon_report_*.html"), reverse=True):
        try:
            prior = read_dashboard(path)[0]
        except (OSError, ValueError, TypeError, KeyError):
            invalid = True
            continue
        if (any(not isinstance(entry, str) for entry in prior["scope"])
                or any(not isinstance(row, list) or len(row) < 6 or not isinstance(row[0], str)
                       for row in prior["urls"])
                or any(not isinstance(row, list) or len(row) < 4 or not isinstance(row[0], str)
                       for row in prior["assets"])):
            invalid = True
            continue
        if _same_scope(prior, expected, mode):
            return "compared", prior
        incompatible = True
    if incompatible:
        return "incompatible", None
    if invalid:
        return "unreadable", None
    if os.environ.get("REPORT_BASELINE_RESTORE") == "failure":
        return "restore_failed", None
    return "unavailable", None


def compare_url_statuses(prior, current_urls):
    current = set(current_urls)
    private = {url for url in current if has_private_query(url)}
    matched = {row[0]: row[2] for row in prior["urls"]
               if row[0] in current and row[0] not in private}
    return matched, private


def numeric_status(status):
    return re.fullmatch(r"[1-5][0-9]{2}", str(status)) is not None


def classify_result(status):
    if numeric_status(status):
        return "response"
    return {"Skipped(위험)": "excluded", "Static(생략)": "excluded",
            "TransportError": "transport", "ProbeError": "error",
            "NotProbed": "unlinked"}.get(status, "unknown")


def coverage(run):
    counts = Counter()
    host_stats = defaultdict(lambda: {"childTotal": 0, "childResponses": 0, "roots": {}})
    for url, host, status, *_ in run["urls"]:
        classification = classify_result(status)
        counts[classification] += 1
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if parsed.scheme not in ("http", "https"):
            continue
        host = host or parsed.hostname
        if not host:
            continue
        if parsed.path in ("", "/") and not parsed.query and not parsed.fragment:
            # Keep ports/protocols separate when a host has multiple root observations.
            origin = parsed.scheme + "://" + parsed.netloc.rsplit("@", 1)[-1]
            host_stats[host]["roots"].setdefault(origin, set()).add(str(status))
        else:
            host_stats[host]["childTotal"] += 1
            host_stats[host]["childResponses"] += classification == "response"
    for stats in host_stats.values():
        stats["roots"] = {key: sorted(values) for key, values in stats["roots"].items()}
    summary = dict(run.get("urlCoverage") or {})
    summary.update(counts={key: counts[key] for key in
                          ("response", "excluded", "unlinked", "transport", "error", "unknown")},
                   total=len(run["urls"]))
    return summary, dict(host_stats)


def _extra_markers(tables, markers, comparable, baseline_label, asset_marks):
    """Remove legacy NEW flags / unverified per-target deltas when reissuing v1 HTML."""
    updated = []
    for original in tables:
        headers = list(original.get("headers", ()))
        rows = original.get("rows", [])
        if original.get("title") == "Summary Dashboard":
            legacy = any("200 (OK)" in str(cell) for cell in headers)
            headers = [str(cell).replace("200 (OK)", "2xx 성공") for cell in headers]
            indices = [i for i, header in enumerate(headers) if "신규" in header and "/" in header]
            rows = [list(row) for row in rows]
            for row in rows:
                for column in indices:
                    if column >= len(row):
                        continue
                    value = str(row[column])
                    # Legacy cumulative DB deltas and saved first-run figures have no verified snapshot denominator.
                    if not comparable or legacy or "기준선" in value:
                        total = value.split(" / ", 1)[0]
                        row[column] = total + " / " + ("비교 표 참조" if comparable else baseline_label)
        elif any("신규여부" in str(header) for header in headers):
            url_col = next((i for i, h in enumerate(headers) if "고위험 경로" in str(h) or h == "대상 URL"), None)
            if url_col is not None:
                new_col = next(i for i, h in enumerate(headers) if "신규여부" in str(h))
                host_col = next((i for i, h in enumerate(headers) if "신규 서브" in str(h)), None)
                rows = [list(row) for row in rows]
                for row in rows:
                    if len(row) <= max(url_col, new_col):
                        continue
                    url = row[url_col]
                    row[new_col] = markers.get(url, "비교 근거 없음" if comparable else baseline_label)
                    if host_col is not None and host_col < len(row):
                        try:
                            host = urlsplit(url).hostname
                        except ValueError:
                            host = None
                        row[host_col] = asset_marks.get(host, "비교 근거 없음" if comparable else baseline_label)
        updated.append(dict(original, headers=headers, rows=rows))
    return updated


def apply_observations(runs):
    """Prepare comparable current/prior views; preserve saved verified historical snapshots."""
    output = []
    for i, original in enumerate(runs):
        if not _normal_snapshot(original):
            output.append(original)
            continue
        run = dict(original)
        run["urlCoverage"], run["hostCoverage"] = coverage(run)
        next_run = runs[i + 1] if i + 1 < len(runs) else None
        matching = next_run is not None and _same_scope(next_run, set(run["scope"]), snapshot_mode(run))
        saved = run.get("historyComparison") or {}
        if (not matching and next_run is None and saved.get("state") == "compared"
                and all(type(saved.get(k)) is int for k in ("added", "changed", "notObserved"))
                and isinstance(saved.get("priorGenerated"), str) and isinstance(run.get("notObservedUrls"), list)):
            # A historical report can carry its verified counts after the older snapshot is dropped.
            output.append(run)
            continue
        urls = {row[0] for row in run["urls"]}
        state = saved.get("state", "unavailable")
        if matching:
            state = "compared"
        elif next_run is not None:
            state = "incompatible"
        elif state == "compared":
            state = "unavailable"
        history = {"state": state}
        baseline_label = FIRST if state == "unavailable" else NO_COMPARISON
        if matching:
            previous, private = compare_url_statuses(next_run, urls)
            old = {row[0] for row in next_run["urls"]}
            missing = sorted(url for url in old - urls if not has_private_query(url))
            markers = {url: PRIVATE if url in private else "-" if url in previous else NEW for url in urls}
            run["changes"] = [[row[0], previous[row[0]], row[2]] for row in run["urls"]
                              if row[0] in previous and numeric_status(previous[row[0]])
                              and numeric_status(row[2]) and str(previous[row[0]]) != str(row[2])]
            history.update(priorGenerated=next_run["generated"], added=sum(mark == NEW for mark in markers.values()),
                           notObserved=len(missing), changed=len(run["changes"]),
                           excluded=len(private), priorExcluded=sum(has_private_query(url) for url in old))
            if next_run.get("runId"):
                history["priorRun"] = next_run["runId"]
            run["notObservedUrls"] = missing
            prior_hosts = {row[0] for row in next_run["assets"]}
        else:
            markers = dict.fromkeys(urls, baseline_label)
            run["notObservedUrls"] = []
            prior_hosts = set()
        run["historyComparison"] = history
        run["urls"] = [[*row[:5], markers[row[0]], *row[6:]] for row in run["urls"]]
        run["assets"] = [[*row[:3], ("🌟 신규" if row[0] not in prior_hosts else "-") if matching else baseline_label,
                          *row[4:]] for row in run["assets"]]
        asset_marks = {row[0]: row[3] for row in run["assets"]}
        run["extra"] = _extra_markers(run.get("extra", []), markers, matching, baseline_label, asset_marks)
        run["items"] = [dict(item, new=markers.get(item.get("url")) == NEW) for item in run.get("items", [])]
        output.append(run)
    return output
