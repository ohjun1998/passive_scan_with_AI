"""Evaluate received HTTP during user actions in the annotated seven-app archive."""
import argparse
import json
from pathlib import Path

from packet_attribution import evaluate_corpus


REFERENCE = Path(__file__).resolve().parent / "tests/fixtures/attribution_seven_apps.json"
SUPPORTING = {"script", "stylesheet", "image", "font"}


def evaluate_archive(walks, reference):
    if (sorted(w["name"] for w in walks) != sorted(reference["sites"]) or
            any(w.get("github_run_id") != reference["run_id"] for w in walks)):
        raise ValueError("이 수동 검토 기준은 지정한 실행의 사이트 기록에만 적용됩니다.")
    traces, answers = [], {}
    reviewed = set()
    uncertain = received = receiving_actions = actions_total = 0
    for walk in walks:
        for feature in walk["features"]:
            actions = {p["index"]: "a" + str(p["index"]) for p in feature["phases"] if p["index"] > 0}
            actions_total += len(actions)
            if not actions:
                continue
            name = f"{walk['name']}/{feature['id']}"
            expected = reference["review"].get(walk["name"], {}).get(feature["id"], {})
            packets, labels, seen_actions = [], {}, set()
            for row in feature["rows"]:
                if row["state"] != "response" or row.get("phase") not in actions:
                    continue
                received += 1
                seen_actions.add(row["phase"])
                label = expected.get(row["id"])
                if row["id"] in expected:
                    reviewed.add((walk["name"], feature["id"], row["id"]))
                elif row["type"] not in SUPPORTING:
                    raise ValueError(f"판정이 누락된 수신 기록: {name} {row['id']}")
                if label == "unknown":
                    uncertain += 1
                    continue
                # Opaque IDs and browser resource classes only. A duration is not a start timestamp.
                key = f"p{len(packets) + 1}"
                packets.append({"id": key, "type": row["type"]})
                labels[key] = actions[label] if label is not None else None
            receiving_actions += len(seen_actions)
            if packets:
                traces.append({"name": name, "actions": [{"id": a} for a in actions.values()], "packets": packets})
                answers[name] = labels
    expected_rows = {(s, f, r) for s, fs in reference["review"].items() for f, rows in fs.items() for r in rows}
    if reviewed != expected_rows:
        raise ValueError("기준에 포함된 요청 기록을 찾을 수 없습니다.")
    result = evaluate_corpus(traces, answers)
    return {"observed_actions": actions_total, "actions_with_responses": receiving_actions, "received": received,
            "uncertain": uncertain, "score": result}


def write_reviewed_archive(output, runs, review):
    from feature_walk import apply_activity_labels, catalog
    from historical_product_cards import historical_product_cards
    from packet_attribution import FIXTURES
    from report_dashboard import with_candidate_groups, write_dashboard

    profiles = {profile["origin"]: profile for path in Path(__file__).with_name("feature-catalogs").glob("*.json")
                if (profile := catalog(path))}
    run = runs[0]
    walks = []
    for walk in run["featureWalks"]:
        profile = profiles[walk["origin"]]
        if walk["name"] != profile["name"]:
            raise ValueError("사이트 이름과 카탈로그가 일치하지 않습니다.")
        apply_activity_labels(walk, profile)
        walk = with_candidate_groups(walk)
        inventory = walk["inventory"]
        groups = historical_product_cards(walk, inventory["candidate_groups"])
        walks.append({**walk, "inventory": {**inventory, "candidate_groups": groups}})
    synthetic = evaluate_corpus(json.loads((FIXTURES / "attribution_observations.json").read_text(encoding="utf-8")),
                                json.loads((FIXTURES / "attribution_labels.json").read_text(encoding="utf-8")))
    def totals(score):
        return {k: v for k, v in score.items() if k != "traces"}
    evaluation = {"archive": {**review, "score": totals(review["score"])}, "fixture": totals(synthetic)}
    write_dashboard(output, [{**run, "featureWalks": walks, "attributionEvaluation": evaluation}, *runs[1:]])


def main():
    from report_dashboard import read_dashboard
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--output", type=Path, help="기존 실측 기록에 평가 결과를 추가한 HTML")
    args = parser.parse_args()
    runs = read_dashboard(args.report)
    review = evaluate_archive(runs[0]["featureWalks"], json.loads(REFERENCE.read_text(encoding="utf-8")))
    if args.output:
        write_reviewed_archive(args.output, runs, review)
    print(json.dumps(review, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
