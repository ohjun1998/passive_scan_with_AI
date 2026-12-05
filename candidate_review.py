"""Organize the saved rule-match candidates using a signed-in ChatGPT subscription."""
import argparse
from collections import Counter
from pathlib import Path
import re

import chatgpt_qa
from report_dashboard import read_dashboard, write_dashboard
from review_evidence import RULE_LABELS, prepare_evidence


REASONING_EFFORT = "high"
MAX_GROUPS = 20
CHECKS = ("compare_responses", "obtain_evidence", "verify_rule", "check_context")
EXCLUDED = re.compile(r"^검사 제외 규칙 일치(?:$|[ ·/])|^\[Warning\]")
HTTP_STATUS = re.compile(r"[1-5][0-9]{2}\Z")
RULE_KINDS = {
    RULE_LABELS["Infra"]: "path_pattern",
    RULE_LABELS["Path"]: "path_pattern",
    RULE_LABELS["File"]: "file_pattern",
    RULE_LABELS["Param"]: "query_pattern",
}
PROMPT = """이미 저장된 보고서의 규칙 일치 묶음을 담당자가 검토하기 쉽게 정리한다.
제공된 집계는 URL 메타데이터와 상태 코드뿐이다. 응답 본문, 세션, 권한 정책은 제공되지 않는다.
각 id에 대해 기존 기록을 대조할 관점 1~2개를 선택한다. 모든 id를 정확히 한 번만 반환한다.
compare_responses: 상태가 섞여 있어 저장된 응답의 형식과 수집 조건을 비교할 필요가 있다.
obtain_evidence: 기록이 없거나 상태 코드만으로 내용을 설명할 수 없어 기존 응답 근거가 필요하다.
verify_rule: 이름, 경로, 확장자, 쿼리 규칙은 실제 동작과 별개이므로 일치 근거를 확인해야 한다.
check_context: 저장된 기능 분류 및 수집 맥락과 규칙 일치의 관련성을 확인해야 한다.
취약점이나 보안 영향의 유무를 판정하지 않는다. 추가 요청, 재현 단계, 페이로드, 명령은 작성하지 않는다.
출력 스키마의 id와 코드만 반환한다."""


class NoCandidateGroups(ValueError):
    """The saved report has no rule-match groups to send for review."""


def candidate_indices(run):
    """Use the same index and exclusion boundary as the report's rule-match tab."""
    return [index for index, group in enumerate(run.get("riskGroups", []))
            if not EXCLUDED.search(group["evidence"])]


def select_indices(eligible, group_numbers):
    if not group_numbers:
        return eligible[:MAX_GROUPS]
    selected = list(dict.fromkeys(number - 1 for number in group_numbers))
    if len(selected) > MAX_GROUPS:
        raise ValueError(f"한 번에 최대 {MAX_GROUPS}묶음까지 정리할 수 있습니다.")
    allowed = set(eligible)
    if any(index not in allowed for index in selected):
        raise ValueError("규칙 일치 탭의 묶음 번호를 지정하세요. 검사 제외 묶음은 지원하지 않습니다.")
    return selected


def group_facts(run, index):
    group = run["riskGroups"][index]
    rule = RULE_KINDS.get(group["evidence"], "keyword_match" if "키워드" in group["evidence"] else "other")
    statuses = Counter()
    for status, count in group["statuses"].items():
        if type(count) is int and 0 < count <= len(group["rows"]):
            statuses[status if isinstance(status, str) and HTTP_STATUS.fullmatch(status) else "unrecorded"] += count
    return {"id": f"G{index + 1}", "rule": rule, "records": len(group["rows"]), "statuses": dict(statuses)}


def result_schema(ids):
    return {
        "type": "object",
        "properties": {
            "advice": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "string", "enum": ids},
                                   "checks": {"type": "array", "items": {"type": "string", "enum": list(CHECKS)}}},
                    "required": ["id", "checks"], "additionalProperties": False,
                },
            },
        },
        "required": ["advice"], "additionalProperties": False,
    }


def validate_advice(result, selected):
    ids = {f"G{index + 1}": str(index) for index in selected}
    notes = {}
    message = "구독 모델 응답의 묶음 번호 또는 검토 코드가 올바르지 않습니다."
    if not isinstance(result, dict) or set(result) != {"advice"}:
        raise chatgpt_qa.SubscriptionError(message)
    rows = result["advice"]
    if not isinstance(rows, list) or len(rows) != len(ids):
        raise chatgpt_qa.SubscriptionError(message)
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"id", "checks"}:
            raise chatgpt_qa.SubscriptionError(message)
        key = ids.get(row["id"]) if isinstance(row["id"], str) else None
        checks = row["checks"]
        if (key is None or key in notes or not isinstance(checks, list) or not 1 <= len(checks) <= 2
                or not all(isinstance(code, str) and code in CHECKS for code in checks)
                or len(set(checks)) != len(checks)):
            raise chatgpt_qa.SubscriptionError(message)
        notes[key] = checks
    return notes


def load_candidates(path):
    runs = read_dashboard(path)
    prepare_evidence(runs[0])
    return runs, candidate_indices(runs[0])


def review_candidates(path, group_numbers=()):
    output = path.with_name(path.stem + "_chatgpt_review.html")
    if output.exists():
        raise FileExistsError(f"기존 결과를 덮어쓰지 않습니다: {output}")
    runs, eligible = load_candidates(path)
    selected = select_indices(eligible, group_numbers)
    if not selected:
        raise NoCandidateGroups("정리할 규칙 일치 묶음이 없습니다.")
    groups = [group_facts(runs[0], index) for index in selected]
    result = chatgpt_qa.infer(PROMPT, {"groups": groups}, result_schema([g["id"] for g in groups]),
                              reasoning_effort=REASONING_EFFORT)
    runs[0]["candidateAiReview"] = {"model": chatgpt_qa.MODEL, "effort": REASONING_EFFORT,
                                    "calls": 1, "totalGroups": len(eligible),
                                    "notes": validate_advice(result, selected)}
    write_dashboard(output, runs)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, help="기존 Passive Scan HTML 보고서")
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--group", type=int, action="append", help="규칙 일치 탭의 묶음 번호 (반복 지정 가능)")
    select.add_argument("--list", action="store_true", help="묶음 번호와 건수만 표시 (모델 호출 없음)")
    args = parser.parse_args(argv)
    if args.report.suffix.lower() != ".html":
        parser.error("Passive Scan HTML 보고서를 지정하세요.")
    try:
        if args.list:
            runs, eligible = load_candidates(args.report)
            for index in eligible:
                print(f"#{index + 1} · {len(runs[0]['riskGroups'][index]['rows']):,}건")
            print(f"규칙 일치 {len(eligible):,}묶음")
        else:
            print(review_candidates(args.report, args.group or ()))
    except (OSError, ValueError) as error:
        parser.exit(2, f"ChatGPT 검토 후보 정리 실패: {error}\n")


if __name__ == "__main__":
    main()
