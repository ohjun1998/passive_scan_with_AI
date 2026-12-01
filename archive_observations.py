"""Normalize public archive observations for one host without keeping query values."""
from datetime import datetime, timezone
import json
import re
from urllib.parse import unquote_plus, urlsplit, urlunsplit

from domain_scope import domain_name


MAX_URL_LENGTH = 65536
MAX_PARAMETER_NAMES = 64
# Examples include "sort", "filter[type]" and names written in Korean.
PARAMETER_NAME = re.compile(r"[^\W\d][\w.-]*(?:\[[\w.-]*\])*\Z")
OPAQUE_NAME = re.compile(
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|(?:gh[pousr]_|github_pat_|sk[-_](?:live|test|proj)[-_])"
    r"|(?:^|[^a-f\d])[a-f\d]{16,}(?:$|[^a-f\d])|\d{8,}|[a-z\d]{25,}"
    r"|^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$",
    re.IGNORECASE,
)
PROVIDERS = {
    "wayback": "Wayback Machine", "wayback machine": "Wayback Machine", "internet archive": "Wayback Machine",
    "commoncrawl": "Common Crawl", "common crawl": "Common Crawl",
    "otx": "AlienVault OTX", "alienvault": "AlienVault OTX", "alienvault otx": "AlienVault OTX",
    "urlscan": "URLScan", "urlscan.io": "URLScan",
}


def query_signature(query):
    names = set()
    redacted = False
    for part in query.split("&"):
        if not part:
            continue
        encoded, separator, _ = part.partition("=")
        # An unlabelled query can be a search term or opaque token. Do not infer a name.
        if not separator:
            redacted = True
            continue
        try:
            name = unquote_plus(encoded, encoding="utf-8", errors="strict")
        except UnicodeDecodeError:
            redacted = True
            continue
        if len(name) > 64 or not PARAMETER_NAME.fullmatch(name) or OPAQUE_NAME.search(name):
            redacted = True
            continue
        names.add(name)
    ordered = sorted(names)
    return tuple(ordered[:MAX_PARAMETER_NAMES]), redacted or len(ordered) > MAX_PARAMETER_NAMES


def archive_timestamp(value):
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        if re.fullmatch(r"[0-9]{14}", value):
            stamp = datetime.strptime(value, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
        else:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
        return stamp.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError, OverflowError):
        return None


def read_record(item):
    if isinstance(item, str):
        item = item.strip()
        if len(item) > MAX_URL_LENGTH:
            return None, None, None
        if not item.startswith("{"):
            return item, None, None
        try:
            item = json.loads(item)
        except (ValueError, RecursionError):
            return None, None, None
    if not isinstance(item, dict):
        return None, None, None
    source = item.get("provider")
    provider = PROVIDERS.get(source.strip().casefold()) if isinstance(source, str) else None
    return item.get("url") or item.get("original"), provider, archive_timestamp(item.get("timestamp"))


def observation(raw, host):
    if (not isinstance(raw, str) or len(raw) > MAX_URL_LENGTH or "\\" in raw or
            any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in raw)):
        return None
    try:
        url = urlsplit(raw)
        if url.scheme not in ("http", "https") or url.username is not None or not url.hostname:
            return None
        actual_host = url.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if actual_host != host:
            return None
        port = url.port
    except (ValueError, UnicodeError):
        return None
    default = 443 if url.scheme == "https" else 80
    authority = host if port in (None, default) else f"{host}:{port}"
    canonical = urlunsplit((url.scheme, authority, url.path or "/", "", ""))
    keys, redacted = query_signature(url.query)
    return canonical, keys, redacted


def normalize_records(lines, host):
    """Accept URL lines or {url|original, provider?, timestamp?} archive records.

    Count accepted source rows, including repetitions. A record groups equal paths,
    safe parameter-name sets, redaction status and stated upstream. Missing capture
    bounds are null; no timestamp or underlying provider is inferred from a tool.
    """
    host = domain_name(host)
    groups = {}
    input_count = accepted = 0
    for item in lines:
        if isinstance(item, str) and not item.strip():
            continue
        input_count += 1
        raw, provider, stamp = read_record(item)
        parsed = observation(raw, host)
        if parsed is None:
            continue
        accepted += 1
        url, keys, redacted = parsed
        key = (url, keys, redacted, provider or "")
        if key not in groups:
            groups[key] = {"url": url, "keys": list(keys), "keysRedacted": redacted, "count": 0,
                           "provider": provider, "firstArchive": None, "lastArchive": None}
        record = groups[key]
        record["count"] += 1
        if stamp is not None:
            if record["firstArchive"] is None or stamp < record["firstArchive"]:
                record["firstArchive"] = stamp
            if record["lastArchive"] is None or stamp > record["lastArchive"]:
                record["lastArchive"] = stamp
    return {"host": host, "urls": sorted({key[0] for key in groups}), "records": [groups[key] for key in sorted(groups)],
            "inputCount": input_count, "acceptedCount": accepted, "rejectedCount": input_count - accepted}
