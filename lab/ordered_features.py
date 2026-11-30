"""Apply only the model-selected order of our existing read-only QA fixtures."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
import feature_walk
from report_dashboard import read_dashboard, write_dashboard

app = sys.argv[1]
profile = feature_walk.catalog(root / "feature-catalogs" / (app + ".json"))
raw = (root / "lab/subscription-order.json").read_bytes()
order = json.loads(raw)[app]
features = {f["id"]:f for f in profile["features"]}
assert len(order) == len(features) and set(order) == set(features)
profile["features"] = [features[key] for key in order]
started = datetime.now(timezone.utc).isoformat(timespec="seconds")
with TemporaryDirectory() as tmp:
    path = Path(tmp) / "approved.json"
    path.write_text(json.dumps(profile, ensure_ascii=False), encoding="utf-8")
    report = feature_walk.run(path, root / "results", provider="catalog")
runs = read_dashboard(report)
walk = runs[0]["featureWalk"]
assert [f["id"] for f in walk["features"]] == order
walk["planning"] = {"source":"ChatGPT Work", "model":"gpt-6.2-sol", "effort":"ultra",
                    "order":order, "plan_sha256":sha256(raw).hexdigest()}
walk["started"] = started
walk["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
write_dashboard(report, runs)
