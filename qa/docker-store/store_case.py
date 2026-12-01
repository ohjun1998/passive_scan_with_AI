"""Run the six catalogued read-only Juice Shop journeys on a local Docker host."""
import os
from collections import Counter
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

IMAGE = "bkimminich/juice-shop:v20.3.0"


def ready(port):
    for _ in range(90):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/", headers={"Host": "juice.localhost:24800"})
            response = conn.getresponse()
            if response.status == 200 and b"Juice Shop" in response.read(256 * 1024):
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(1)
    raise RuntimeError("Docker Juice Shop did not become ready on 127.0.0.1:24800.")


def main():
    repo = Path("/src")
    catalog = repo / "feature-catalogs/juice.json"
    profile = json.loads(catalog.read_text(encoding="utf-8"))
    assert profile["read_only"] and profile["origin"] == "http://juice.localhost:24800"
    output = Path("/out/juice")
    output.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(repo))
    from feature_walk import run
    from report_dashboard import read_dashboard

    ready(24800)
    image_id = os.environ["APP_IMAGE_ID"]
    report = run(catalog, Path("/tmp/qa-juice-report"), provider="catalog", progress=lambda m: print(m, flush=True))
    walk = read_dashboard(report)[0]["featureWalk"]
    rows = [r for f in walk["features"] for r in f.get("rows", [])]
    observed = [r for r in rows if r.get("state") == "response"]
    proof = [p for f in walk["features"] for ph in f.get("phases", []) for p in ph.get("proof", [])]
    summary = {"image": IMAGE, "image_id": image_id, "provider": walk["provider"], "origin": walk["origin"],
               "model_calls": walk["calls"], "method_counts": dict(Counter(r["method"] for r in observed)), "sent": walk["sent"], "stop": walk["stop"],
               "status_counts": dict(Counter(str(r["status"]) for r in observed)),
               "received": len(observed), "blocked": sum(r.get("state") == "blocked" for r in rows),
               "verified_get_checks": sum(bool(p["matches"]) for p in proof),
               "get_checks_total": len(proof),
               "features": [{k: f[k] for k in ("id", "name", "state", "json_list_check", "note") if k in f}
                            for f in walk["features"]]}
    for feature, entry in zip(walk["features"], summary["features"]):
        entry["phases"] = []
        for phase in feature["phases"]:
            receipts = [r for r in feature["rows"] if r.get("phase") == phase["index"] and r.get("state") == "response"]
            matched = {i for claim in phase.get("proof", []) for i in claim.get("matches", [])}
            entry["phases"].append({"index":phase["index"], "action":phase["action"], "received":len(receipts),
                                    "proof":[{k:r.get(k) for k in ("id", "method", "path", "status")} for r in receipts if r["id"] in matched]})
    shutil.copyfile(report, output / "dashboard.html")
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if ({f["id"] for f in walk["features"]} != {f["id"] for f in profile["features"]} or
            any(f["state"] != "화면 확인" for f in walk["features"])):
        raise SystemExit("One or more read-only journeys did not meet the screen checks. See saved report.")
    assert not walk["stop"] and walk["calls"] == 0 and all(r["method"] in {"GET","HEAD"} for r in observed)


if __name__ == "__main__":
    main()
