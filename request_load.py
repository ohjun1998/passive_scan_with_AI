"""Aggregate client-observed HTTP intervals without making network requests."""
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache
from itertools import groupby
import json
from pathlib import Path
import re
import sqlite3

from domain_scope import ScopeRule, domain_name


TOOLS = ("katana", "httpx", "js-download", "bounded-probe", "feature-browser", "bookshop", "gowitness")
SHARD = re.compile(r"request_load_(" + "|".join(TOOLS) + r")(?:_([a-zA-Z0-9_-]+))?\.jsonl$")
MAX_BINS = 360
MAX_HOST_ROWS = 50
MAX_LINE = 4096
MAX_EPOCH_US = 4102444800 * 1_000_000  # 2100-01-01, well within JavaScript's date range.


def _host_filter(targets):
    rules = []
    for entry in targets:
        token = entry.strip()
        if not token or token.startswith("#"):
            continue
        excluded = token.startswith("!")
        value = token.lstrip("!").strip()
        wildcard = value.startswith("*.")
        try:
            rules.append(ScopeRule(domain_name(value[2:] if wildcard else value), wildcard, excluded))
        except ValueError:
            if excluded:
                return lambda raw: None  # An invalid exclusion must not widen scope.

    @lru_cache(maxsize=4096)
    def permitted(raw):
        try:
            host = domain_name(raw)
        except ValueError:
            return None
        if host != raw.lower().rstrip("."):
            return None  # Telemetry contains a host only.
        matches = [rule for rule in rules if rule.matches(host)]
        return host if matches and not any(rule.excluded for rule in matches) else None

    return permitted


def _read_lines(stream):
    """Discard oversized input a chunk at a time. No request payload is expected here."""
    while line := stream.readline(MAX_LINE + 1):
        if len(line) > MAX_LINE:
            while line and not line.endswith(b"\n"):
                line = stream.readline(MAX_LINE + 1)
            yield None
            continue
        try:
            record = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            record = None
        yield record if isinstance(record, dict) else None


def _store(db, row, tool, host_filter, summary):
    if row is None or row.get("tool") != tool:
        summary["invalidEvents"] += 1
        return False
    if row.get("type") == "coverage":
        omitted = row.get("omitted", 0)
        if type(omitted) is not int or omitted < 0 or type(row.get("partial", False)) is not bool:
            summary["invalidEvents"] += 1
            return False
        summary["omittedEvents"] += omitted
        return bool(row.get("partial"))
    identifier = row.get("id")
    raw_host = row.get("host")
    start, end, status = row.get("startUs"), row.get("endUs"), row.get("status")
    outcome = row.get("outcome", "failed" if status is None else "response")
    if (not isinstance(identifier, str) or not re.fullmatch(r"[a-zA-Z0-9_./:-]{1,120}", identifier)
            or not isinstance(raw_host, str) or type(start) is not int or type(end) is not int
            or not 0 <= start <= end < MAX_EPOCH_US or "status" not in row
            or (status is not None and (type(status) is not int or not 100 <= status <= 599))
            or outcome not in ("response", "failed", "timeout") or (outcome == "response" and status is None)):
        summary["invalidEvents"] += 1
        return False
    host = host_filter(raw_host)
    if not host:
        summary["filteredEvents"] += 1
        return False
    values = (tool, identifier, host, start, end, status, outcome)
    inserted = db.execute("INSERT OR IGNORE INTO events VALUES (?, ?, ?, ?, ?, ?, ?, 1)", values)
    if not inserted.rowcount:
        previous = db.execute("SELECT host, start, end, status, outcome FROM events WHERE tool=? AND id=?",
                              (tool, identifier)).fetchone()
        if previous == values[2:]:
            summary["duplicates"] += 1
        else:
            # A conflicting ID cannot establish which timing was observed.
            db.execute("UPDATE events SET usable=0 WHERE tool=? AND id=?", (tool, identifier))
            summary["invalidEvents"] += 1
    return False


def _bucket_width(first, last):
    span = (last - first) // 1_000_000
    for seconds in (1, 5, 10, 30, 60, 300, 600, 1800, 3600, 7200, 21600, 86400):
        width = seconds * 1_000_000
        if last // width - first // width + 1 <= MAX_BINS:
            return width
    return ((span // 86400) // (MAX_BINS - 1) + 1) * 86400 * 1_000_000


def _counts():
    return {"requests": 0, "peak": 0, "peakAtMs": None, "http429": 0, "http5xx": 0, "errors": 0, "timeouts": 0}


def _count(target, status, outcome):
    target["requests"] += 1
    if status == 429:
        target["http429"] += 1
    if status is not None and status >= 500:
        target["http5xx"] += 1
    if outcome != "response":
        target["errors"] += 1
        target["timeouts"] += outcome == "timeout"


def _update_peak(target, count, timestamp):
    if count <= target["peak"]:
        return False
    target["peak"] = count
    target["peakAtMs"] = timestamp // 1000
    return True


def _summarize(db, report):
    first, last, last_occupied = db.execute(
        "SELECT min(start), max(end), max(max(start,end-1)) FROM events WHERE usable=1"
    ).fetchone()
    if first is None:
        return
    width = _bucket_width(first, last_occupied)
    origin = first // width * width
    bins = [{"startMs": instant // 1000, "atPeak": [], **_counts()}
            for instant in range(origin, last_occupied + 1, width)]
    hosts, tools = defaultdict(_counts), defaultdict(_counts)
    by_host, by_tool = Counter(), Counter()
    active = 0
    previous = first

    # Temporary SQLite sorts can spill to disk. Process boundaries in UTC order across all runners.
    # Finishes come before starts at the same instant, including on bucket boundaries.
    boundaries = db.execute("""
        SELECT start AS instant, 1 AS opening, tool, host, status, outcome, end>start AS lasting
          FROM events WHERE usable=1
        UNION ALL
        SELECT end, 0, tool, host, NULL, NULL, 1 FROM events WHERE usable=1 AND end>start
        ORDER BY instant, opening
    """)
    for instant, changes in groupby(boundaries, key=lambda row: row[0]):
        if active and instant > previous:
            composition = None
            first_bin, last_bin = (previous - origin) // width, (instant - 1 - origin) // width
            for index in range(first_bin, last_bin + 1):
                when = max(previous, origin + index * width)
                if _update_peak(bins[index], active, when):
                    if composition is None:
                        composition = [{"tool": name, "count": by_tool[name]} for name in TOOLS if by_tool[name]]
                    bins[index]["atPeak"] = composition
            if _update_peak(report, active, previous):
                report["atPeak"] = composition or [
                    {"tool": name, "count": by_tool[name]} for name in TOOLS if by_tool[name]]
        for _, opening, tool, host, status, outcome, lasting in changes:
            if opening:
                bucket = bins[(instant - origin) // width]
                for target in (report, tools[tool], hosts[host], bucket):
                    _count(target, status, outcome)
                if not lasting:
                    report["zeroDuration"] += 1
                    continue
                active += 1
                by_tool[tool] += 1
                by_host[host] += 1
                _update_peak(tools[tool], by_tool[tool], instant)
                _update_peak(hosts[host], by_host[host], instant)
            else:
                active -= 1
                by_tool[tool] -= 1
                by_host[host] -= 1
        previous = instant

    for bucket in bins:
        bucket["starts"] = bucket.pop("requests")
    host_names = sorted(hosts, key=lambda host: (-hosts[host]["peak"], -hosts[host]["requests"], host))
    report.update(firstMs=first // 1000, lastMs=last // 1000, bucketSeconds=width // 1_000_000,
                  bins=bins, hostsOmitted=max(0, len(host_names) - MAX_HOST_ROWS),
                  hosts=[{"host": name, **hosts[name]} for name in host_names[:MAX_HOST_ROWS]],
                  tools=[{"tool": name, **tools[name]} for name in TOOLS if name in tools])


def build_request_load(results, targets, *, mode=None, screenshots=False, feature_walk=False, expected_workers=None):
    """Return a dashboard snapshot for this run. Legacy inputs with no timings have no snapshot."""
    expected = set()
    if mode == "full":
        expected.update(("katana", "httpx", "js-download"))
        if feature_walk:
            # Imported browser evidence may use the old timing shard name.
            browser_tool = "bookshop" if any(Path(results).glob("request_load_bookshop*.jsonl")) else "feature-browser"
            expected.add(browser_tool)
        if screenshots:
            expected.add("gowitness")
    elif mode == "bounded-probe":
        expected.add("bounded-probe")
    report = {**_counts(), "mode": mode, "state": "no-data", "firstMs": None, "lastMs": None,
              "bucketSeconds": None, "atPeak": [], "bins": [], "tools": [], "hosts": [], "hostsOmitted": 0,
              "measuredTools": [], "unmeasuredTools": [], "missingShards": 0, "partialShards": 0,
              "omittedEvents": 0, "invalidEvents": 0, "duplicates": 0, "filteredEvents": 0,
              "zeroDuration": 0, "partial": False, "truncated": False}
    if mode == "collect":
        report["state"] = "archive-only"
        return report
    paths = sorted(p for p in Path(results).glob("request_load*.jsonl") if SHARD.fullmatch(p.name))
    if mode is None and not paths:
        return None
    host_filter = _host_filter(targets)
    accepted = defaultdict(set)
    with closing(sqlite3.connect("")) as db:
        db.execute("CREATE TABLE events(tool, id, host, start INTEGER, end INTEGER, status INTEGER, "
                   "outcome, usable INTEGER, PRIMARY KEY(tool,id)) WITHOUT ROWID")
        for path in paths:
            tool, shard = SHARD.fullmatch(path.name).groups()
            if mode is not None and tool not in expected:
                continue
            partial = path.with_suffix(".jsonl.partial").exists()
            try:
                with path.open("rb") as stream:
                    for row in _read_lines(stream):
                        if _store(db, row, tool, host_filter, report):
                            partial = True
                accepted[tool].add(shard)
            except OSError:
                partial = True
            report["partialShards"] += partial
        _summarize(db, report)
    if expected_workers is not None:
        sharded = expected.intersection({"katana", "httpx", "js-download", "bounded-probe"})
        for tool in sharded:
            required = {f"{i:02d}" for i in range(1 if tool == "bounded-probe" else expected_workers)}
            report["missingShards"] += len(required.difference(accepted.get(tool, ())))
    report["measuredTools"] = sorted(accepted)
    report["unmeasuredTools"] = sorted(expected.difference(accepted))
    report["partial"] = bool(report["unmeasuredTools"] or report["missingShards"] or report["partialShards"]
                             or report["omittedEvents"] or report["invalidEvents"])
    if report["requests"]:
        report["state"] = "measured"
    elif accepted and not report["partial"]:
        report["state"] = "empty"
    return report
