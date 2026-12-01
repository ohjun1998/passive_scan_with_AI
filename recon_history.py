"""Compare observed archive evidence for one host and one disclosed scope policy."""
from datetime import datetime
import re

VERSION = 1


def snapshot(recon):
    assets = {row["host"]: sorted(row["sources"]) for row in recon["scope"]["assets"] if row["observed"]}
    paths = {}
    for path in recon["paths"]:
        paths[path["url"]] = [
            {"keys": v["keys"], "keysRedacted": v["keysRedacted"],
             "sources": sorted({e["source"] for e in v["evidence"]})}
            for v in path["variants"]]
    return {"version": VERSION, "host": recon["host"], "policyId": recon["policyId"],
            "generated": recon["generated"], "sources": {s["name"]: s["state"] for s in recon["sources"]},
            "assets": assets, "paths": paths}


def _source_set(variants):
    return {source for variant in variants for source in variant["sources"]}


def _signature(variant):
    return tuple(variant["keys"]), variant["keysRedacted"]


def compatible(prev, current):
    if not isinstance(prev, dict) or prev.get("version") != VERSION:
        return False
    if any(prev.get(k) != current[k] for k in ("host", "policyId")):
        return False
    if not re.fullmatch(r"[0-9a-f]{64}", current["policyId"]):
        return False
    try:
        then, now = (datetime.fromisoformat(s["generated"]) for s in (prev, current))
        return then.tzinfo is not None and now.tzinfo is not None and then < now
    except (KeyError, ValueError, TypeError):
        return False


def compare(recon, previous=None):
    current = snapshot(recon)
    result = {"state": "no_baseline", "previousAt": None, "complete": False, "commonSources": [],
              "newHosts": [], "newPaths": [], "newSignatures": [], "notObservedPaths": [], "uncertainPaths": []}
    if previous is None:
        return result
    if not compatible(previous, current):
        result["state"] = "incompatible"
        return result
    before, after = previous["sources"], current["sources"]
    healthy = {s for s in before.keys() & after.keys() if before[s] == after[s] == "ok"}
    result.update(state="compared", previousAt=previous["generated"], commonSources=sorted(healthy),
                  complete=bool(healthy) and healthy == before.keys() == after.keys())
    prior_paths = previous["paths"]
    for url, variants in current["paths"].items():
        if url not in prior_paths:
            if healthy & _source_set(variants):
                result["newPaths"].append(url)
            else:
                result["uncertainPaths"].append(url)
            continue
        known = {_signature(v) for v in prior_paths[url]}
        for v in variants:
            if _signature(v) in known:
                continue
            hidden_match = any(old["keysRedacted"] and set(old["keys"]) <= set(v["keys"])
                               for old in prior_paths[url])
            if v["keysRedacted"] or hidden_match or not healthy.intersection(v["sources"]):
                if url not in result["uncertainPaths"]:
                    result["uncertainPaths"].append(url)
                continue
            result["newSignatures"].append({"url": url, "keys": v["keys"], "keysRedacted": False})
    for url in sorted(prior_paths.keys() - current["paths"].keys()):
        # An archive dropping a hit does not establish that the target removed it.
        sources = _source_set(prior_paths[url])
        field = "notObservedPaths" if sources and sources <= healthy else "uncertainPaths"
        result[field].append(url)
    for name, sources in current["assets"].items():
        if name not in previous["assets"] and healthy.intersection(sources):
            result["newHosts"].append(name)
    return result
