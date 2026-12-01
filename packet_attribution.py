"""Offline evaluation of business packet attribution from browser observations.

Each trace contains the gestures of one browser session, their half-open observation
windows, and request start/response end times on a common millisecond clock.
The classifier consumes only request start, resource type and optional initiator
mechanism. URLs, catalog routes, operation names, phase IDs and labels are ignored.
"""
import argparse
from collections import Counter
import json
from math import isfinite
from pathlib import Path


FIXTURES = Path(__file__).resolve().parent / "tests" / "fixtures"
BUSINESS_TYPES = {"document", "xhr", "fetch"}
ANCILLARY_TYPES = {"image", "script", "stylesheet", "font", "media", "texttrack", "manifest"}
BACKGROUND_INITIATORS = {"timer", "prefetch", "preload"}


def clock(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value):
        return value
    return None


def unique_rows(rows, key):
    indexed = {}
    for row in rows:
        identifier = row[key]
        if not isinstance(identifier, str) or not identifier or identifier in indexed:
            raise ValueError(f"Missing or duplicate {key}: {identifier!r}")
        indexed[identifier] = row
    return indexed


def window(action):
    start, end = clock(action.get("start_ms")), clock(action.get("end_ms"))
    if start is not None and end is not None and end < start:
        raise ValueError(f"Inverted action window: {action['id']}")
    return start, end


def decision(windows, packet):
    kind = packet.get("type")
    if kind in ANCILLARY_TYPES:
        return None, "resource"
    if packet.get("initiator") in BACKGROUND_INITIATORS:
        return None, "background"
    if kind not in BUSINESS_TYPES:
        return None, "unknown_resource"
    at = clock(packet.get("start_ms"))
    if at is None:
        return None, "missing_start"
    matches = []
    for action_id, (start, end) in windows.items():
        if (start is not None and at < start) or (end is not None and at >= end):
            continue
        if start is None or end is None:
            return None, "missing_window"
        matches.append(action_id)
    if len(matches) == 1:
        return matches[0], "assigned"
    return None, "overlap" if matches else "outside_window"


def packet_decisions(actions, packets):
    windows = {key: window(row) for key, row in unique_rows(actions, "id").items()}
    return {key: decision(windows, row) for key, row in unique_rows(packets, "id").items()}


def assign_packets(actions, packets):
    """Return a guessed action ID, or None when no link can be inferred."""
    return {key: target for key, (target, _) in packet_decisions(actions, packets).items()}


def observations_from_walk(walk, trace_prefix="walk"):
    """Export recorded receive events and completed UI operations, with opaque local IDs.

    Include page-load traffic as potential negatives, but never offer page opening as
    a target gesture. Old files keep missing times as null instead of deriving time
    or ownership from phase labels. IDs are based on original positions so an
    independent reviewer can trace labels back to the report.
    """
    traces = []
    for j, feature in enumerate(walk.get("features", []), 1):
        if not feature.get("phases") and not feature.get("rows"):
            continue
        actions, packets = [], []
        for i, phase in enumerate(feature.get("phases", []), 1):
            if phase.get("kind") == "open" or phase.get("index") == 0 or phase.get("operation_completed") is False:
                continue
            actions.append({"id": f"a{i}", "start_ms": clock(phase.get("start_ms")),
                            "end_ms": clock(phase.get("end_ms"))})
        for i, row in enumerate(feature.get("rows", []), 1):
            if row.get("state") != "response":
                continue
            packet = {"id": f"p{i}", "type": row.get("type"), "start_ms": clock(row.get("start_ms")),
                      "end_ms": clock(row.get("end_ms"))}
            if row.get("initiator") in BACKGROUND_INITIATORS:
                packet["initiator"] = row["initiator"]
            packets.append(packet)
        traces.append({"name": f"{trace_prefix}/j{j}", "actions": actions, "packets": packets})
    return traces


def observations_from_report(path):
    from report_dashboard import read_dashboard
    current = read_dashboard(path)[0]
    walks = current.get("featureWalks") or ([current["featureWalk"]] if current.get("featureWalk") else [])
    if not walks:
        raise ValueError("선택한 보고서의 최신 실행에 기능별 브라우저 기록이 없습니다.")
    return [trace for i, walk in enumerate(walks, 1) for trace in observations_from_walk(walk, f"s{i}")]


def rate(numerator, denominator):
    return numerator / denominator if denominator else None


def score_trace(trace, labels):
    actions = unique_rows(trace["actions"], "id")
    packets = unique_rows(trace["packets"], "id")
    predictions = packet_decisions(actions.values(), packets.values())
    if labels.keys() != packets.keys() or any(v is not None and v not in actions for v in labels.values()):
        raise ValueError(f"Expected one adjudicated label per packet from trace {trace['name']!r}")
    counts = Counter(action_count=len(actions), packet_count=len(packets))
    reasons = Counter()
    expected_actions, predicted_actions = set(), set()
    for key, (predicted, reason) in predictions.items():
        expected = labels[key]
        reasons[reason] += 1
        if expected is not None:
            expected_actions.add(expected)
            counts["true_links"] += 1
            start = clock(packets[key].get("start_ms"))
            response_end = clock(packets[key].get("end_ms"))
            action_end = clock(actions[expected].get("end_ms"))
            if (start is not None and response_end is not None and action_end is not None
                    and start < action_end <= response_end):
                counts["late_responses"] += 1
                counts["late_responses_correct"] += predicted == expected
        if predicted is not None:
            predicted_actions.add(predicted)
            counts["assigned"] += 1
            if expected is None:
                counts["background_inclusions"] += 1
            elif predicted != expected:
                counts["wrong_action"] += 1
            else:
                counts["correct"] += 1
    counts["false_inclusions"] = counts["assigned"] - counts["correct"]
    counts["missed_links"] = counts["true_links"] - counts["correct"]
    counts["unassigned"] = len(packets) - counts["assigned"]
    client_only = actions.keys() - expected_actions
    counts["client_only_actions"] = len(client_only)
    counts["client_only_correct"] = len(client_only - predicted_actions)
    return counts, reasons


METRICS = ("action_count", "packet_count", "true_links", "assigned", "correct",
           "false_inclusions", "missed_links", "background_inclusions", "wrong_action", "unassigned",
           "client_only_actions", "client_only_correct", "late_responses", "late_responses_correct")


def summary(counts):
    return {**{key: counts[key] for key in METRICS},
            "precision": rate(counts["correct"], counts["assigned"]),
            "recall": rate(counts["correct"], counts["true_links"])}


def evaluate_corpus(observations, labels):
    """Predict from observations alone, then score against separately supplied labels."""
    traces = unique_rows(observations, "name")
    if traces.keys() != labels.keys():
        raise ValueError("Trace names must match across observation and annotation files")
    totals, all_reasons = Counter(), Counter()
    details = []
    for name, trace in traces.items():
        counts, reasons = score_trace(trace, labels[name])
        totals.update(counts)
        all_reasons.update(reasons)
        details.append({"name": name, **summary(counts), "decision_counts": dict(reasons)})
    return {"trace_count": len(details), **summary(totals), "decision_counts": dict(all_reasons), "traces": details}


def main():
    parser = argparse.ArgumentParser(description="기록된 동작과 패킷의 연결을 독립된 정답 파일로 평가합니다.")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--observations", type=Path, help="동작 및 요청 관찰 기록 JSON")
    source.add_argument("--report", type=Path, help="기능별 기록이 있는 Passive Scan HTML")
    parser.add_argument("--labels", type=Path, help="각 패킷과 실제 동작을 연결한 독립 정답 JSON")
    parser.add_argument("--export-observations", action="store_true", help="분류에 사용하는 관찰값만 JSON으로 출력")
    args = parser.parse_args()
    if not args.export_observations and (args.report or args.observations) and not args.labels:
        parser.error("사용자 기록을 평가하려면 --labels에 독립 정답 파일을 지정하세요.")
    if args.report:
        observations = observations_from_report(args.report)
    else:
        source_path = args.observations or FIXTURES / "attribution_observations.json"
        observations = json.loads(source_path.read_text(encoding="utf-8"))
    if args.export_observations:
        result = observations
    else:
        labels_path = args.labels or FIXTURES / "attribution_labels.json"
        result = evaluate_corpus(observations, json.loads(labels_path.read_text(encoding="utf-8")))
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
