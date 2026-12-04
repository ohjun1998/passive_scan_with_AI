"""Collect public search index entries once per registered target, on its assigned worker."""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

from domain_scope import repository_targets


def scoped_url(url, target):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme not in ("http", "https") or parsed.username is not None:
            return False
    except ValueError:
        return False
    return host.endswith(target[1:]) if target.startswith("*.") else host == target


def collect(targets, search):
    output = {}
    for target in targets:
        try:
            urls = {row["href"] for row in search("site:" + target.removeprefix("*."))
                    if scoped_url(row.get("href"), target)}
            output[target] = sorted(urls)
        except Exception as exc:
            print(f"공개 검색 결과 미확보 ({type(exc).__name__})", flush=True)
            output[target] = None
    return output


if __name__ == "__main__":
    from duckduckgo_search import DDGS

    group, count = map(int, sys.argv[1:])
    targets = repository_targets(os.environ["TARGET_DOMAINS"])[group::count]
    if targets:
        with DDGS(timeout=10) as client:
            data = collect(targets, lambda query: client.text(query, max_results=10))
        Path(f"results/indexed_pages_{group:02d}.json").write_text(json.dumps(data), encoding="utf-8")
