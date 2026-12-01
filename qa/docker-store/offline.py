#!/usr/bin/env python3
"""Run the shipped synthetic archive kit via the actual local recon upload endpoint."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile


BASE = "https://shop.example.test"
TEST_MODULES = (
    "test_archive_observations", "test_program_scope", "test_scope_evidence", "test_host_archive_sources",
    "test_host_archive_history", "test_business_evidence", "test_recon_history", "test_web_recon",
)
ROLES = {"current.html": "current", "previous.html": "previous",
         "openapi.json": "evidence", "orders.har": "evidence"}


def check(condition, reason):
    if not condition:
        raise AssertionError(reason)


def run_tests(output, include_workflow):
    modules = [*TEST_MODULES, *(["workflow_host_collect"] if include_workflow else [])]
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    with (output / "test.log").open("w", encoding="utf-8") as log:
        result = unittest.TextTestRunner(stream=log, verbosity=2).run(suite)
    summary = {"modules": modules, "run": result.testsRun, "failures": len(result.failures),
               "errors": len(result.errors), "skipped": len(result.skipped),
               "unexpected_successes": len(result.unexpectedSuccesses)}
    if not result.wasSuccessful() or result.skipped:
        print((output / "test.log").read_text(encoding="utf-8"), file=sys.stderr)
        raise AssertionError("One or more offline regressions failed or were skipped")
    return summary


def exercise(kit, output):
    from report_dashboard import read_dashboard
    from test_web_recon import call, launcher, upload

    with ZipFile(kit) as z:
        check(z.testzip() is None, "Corrupt kit")
        items = [(role, name, z.read(name)) for name, role in ROLES.items()]

    def upload_and_read(server, selected, tmp, key):
        outcome = upload(server, selected)
        check(outcome["job"]["phase"] == "done", "HTTP upload processing failed")
        status, body = call(server, "GET", outcome["job"]["url"])
        check(status == 200 and body.startswith(b"<!doctype html>"), "Result download failed")
        path = tmp / (key + ".html")
        path.write_bytes(body)
        return read_dashboard(path)[0]["archiveRecon"], body

    with tempfile.TemporaryDirectory() as folder:
        tmp = Path(folder)
        with launcher(tmp / "runs") as server:
            recon, report = upload_and_read(server, items, tmp, "joined")
            no_baseline, _ = upload_and_read(server, [item for item in items if item[0] != "previous"], tmp, "first")
            no_docs, _ = upload_and_read(server, [item for item in items if item[0] != "evidence"], tmp, "nodocs")

    host = "shop.example.test"
    check(recon["host"] == host, "Wrong scope")
    paths = {p["url"]: p["variants"] for p in recon["paths"]}
    check(set(paths) == {BASE + p for p in ("/search", "/api/orders", "/returns")}, "Unexpected canonical path")
    variants = {tuple(v["keys"]): v for v in paths[BASE + "/search"]}
    check({k: v["count"] for k, v in variants.items()} == {("q",): 2, ("page","q"): 1, ("category",): 1},
          "Search signatures or source counts differ")
    q_rows = {e["source"]: e for e in variants[("q",)]["evidence"]}
    cdx, bare = q_rows["wayback-cdx"], q_rows["gau"]
    check((cdx["provider"], cdx["firstArchive"], cdx["lastArchive"]) ==
          ("Wayback Machine", "2025-01-01T01:01:01+00:00", "2025-01-01T01:01:01+00:00"),
          "Archive provider/timestamp missing or incorrect")
    check(bare["provider"] is None and bare["firstArchive"] is None and bare["lastArchive"] is None,
          "Bare archive output incorrectly acquired an upstream or a capture timestamp")

    assets = {a["host"]: a for a in recon["scope"]["assets"]}
    check(assets["beta.preview.example.test"]["state"] == "in_scope" and assets["beta.preview.example.test"]["observed"],
          "CT observation did not produce an in-scope host")
    check(assets["billing.preview.example.test"]["state"] == "excluded" and
          not assets["billing.preview.example.test"]["observed"], "Excluded host incorrectly considered observed")
    check(assets[host]["state"] == "in_scope" and "HAR" in assets[host]["sources"], "Target attachment evidence lost")

    sources = {s["name"]: s for s in recon["sources"]}
    check({k:(v["state"], v["acceptedCount"]) for k,v in sources.items()} == {
        "gau":("ok",5), "waybackurls":("failed",0), "wayback-cdx":("ok",1), "crt-sh":("ok",1)},
          "Incorrect per-collector outcomes")
    check("초과" in sources["waybackurls"]["detail"], "Timeout detail not preserved")

    groups = recon["business"]["groups"]
    order = next(group for group in groups if group["name"] == "주문 내역")
    operation = next(o for o in order["operations"] if (o["host"], o["method"], o["path"]) == (host,"GET","/api/orders"))
    proof = {e["kind"]: e for e in operation["evidence"]}
    check(proof["openapi"]["basis"] == "documented" and proof["har"]["status"] == 200 and
          proof["har"]["basis"] == "observed" and proof["archive_url"]["basis"] == "inferred",
          "Observed, documented or inferred evidence did not remain distinct")
    check(len({e["id"] for e in proof.values()}) == 3, "Evidence rows are not distinct")
    check(all(value not in report for value in (b"TEST_ONLY_771",b"q=mango",b"category=fruit",b"q=berry")),
          "Unredacted query value in exported HTML")

    diff = recon["comparison"]
    check(diff["state"] == "compared" and not diff["complete"], "Unhealthy source marked fully comparable")
    check(set(diff["commonSources"]) == {"crt-sh","gau","wayback-cdx"}, "Wrong baseline collector set")
    check(diff["newHosts"] == ["beta.preview.example.test"] and diff["newPaths"] == [BASE + "/returns"],
          "Wrong new hosts or paths")
    check(diff["uncertainPaths"] == [BASE + "/legacy"] and not diff["notObservedPaths"],
          "Path from a failed collector incorrectly marked absent")
    check({(x["url"], tuple(x["keys"])) for x in diff["newSignatures"]} ==
          {(BASE + "/search",("category",)), (BASE + "/search",("page","q"))}, "Wrong change in signatures")
    check(no_baseline["comparison"]["state"] == "no_baseline", "Absent previous report misclassified")
    check(not any(e["kind"]=="har" for g in no_docs["business"]["groups"] for o in g["operations"] for e in o["evidence"]),
          "HAR evidence unexpectedly present without attachment")

    target = output / "Passive_Scan_Recon_Enriched.html"
    target.write_bytes(report)
    return {"scenario":"synthetic archive evidence", "host":host, "uploads_completed":3,
            "sources":list(sources.values()), "path_count":len(paths), "signature_count":sum(map(len,paths.values())),
            "search_signatures":[{"keys":list(k),"source_record_count":v["count"]} for k,v in variants.items()],
            "search_q_capture_evidence":list(q_rows.values()), "assets":list(assets.values()),
            "documented_operation":operation, "comparison":diff,
            "without_previous":no_baseline["comparison"]["state"], "without_evidence_har_receipts":0,
            "output_html":target.name, "html_size_bytes":len(report), "html_sha256":hashlib.sha256(report).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--kit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--workflow", action="store_true", help="Also execute offline workflow shell tests (Linux bash, git, gpg, jq, zip)")
    args = parser.parse_args()
    repo = args.repo.resolve()
    sys.path[:0] = [str(repo), str(repo / "tests")]
    args.output.mkdir(parents=True, exist_ok=True)
    measured = exercise(args.kit, args.output)
    measured["regressions"] = run_tests(args.output, args.workflow)
    measured["fixture_sha256"] = hashlib.sha256(args.kit.read_bytes()).hexdigest()
    (args.output / "offline-summary.json").write_text(json.dumps(measured, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{measured['regressions']['run']} tests passed, {measured['uploads_completed']} report uploads verified; {args.output}")


if __name__ == "__main__":
    main()
