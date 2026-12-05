"""Bounded metadata-only requests for the report's on-demand review menu."""

import re

import chatgpt_qa
from candidate_review import CHECKS, MAX_GROUPS, validate_advice


VERSION = 1
MAX_RECORDS = 1_000_000
RULES = frozenset(("path_pattern", "file_pattern", "query_pattern", "keyword_match", "other"))
PRIORITIES = ("review_first", "needs_evidence", "later")
GROUP_ID = re.compile(r"G[1-9][0-9]{0,8}\Z")
REPORT_ID = re.compile(r"[a-f0-9]{64}\Z")
STATUS = re.compile(r"[1-5][0-9]{2}\Z")
PROMPT = """이미 저장된 보고서의 규칙 일치 묶음을 사람이 대조하기 쉽게 정리한다.
입력은 익명 묶음 ID, 규칙 종류, 기록 건수와 HTTP 상태 집계뿐이다.
URL, 응답 본문, 세션, 권한 정책, 실제 기능 동작은 제공되지 않는다.
모든 id를 정확히 한 번 반환하고, 확인할 관점 1~2개와 자료를 검토할 순서를 선택한다.
compare_responses: 상태가 섞여 있어 보관된 기록의 수집 조건과 응답 형식을 대조한다.
obtain_evidence: 응답이 없거나 상태 코드만 있어 보관된 원본 근거가 필요하다.
verify_rule: 경로·이름·확장자 규칙이 무엇에 일치했는지 기존 기록에서 확인한다.
check_context: 규칙 일치와 저장된 기능 분류·수집 맥락의 관련성을 확인한다.
review_first: 현재 집계를 기존 기록과 우선 대조할 만하다.
needs_evidence: 집계만으로 검토 순서를 정하기 어려워 기존 원본 자료가 필요하다.
later: 다른 묶음과 대조한 뒤 확인할 수 있다. 안전 또는 오탐 판정을 뜻하지 않는다.
priorities는 사람의 기록 검토 순서이며 취약점·공격 가능성·영향의 판정이 아니다.
추가 요청, 재현 절차, 페이로드, 명령을 작성하지 않는다. 출력 스키마의 코드만 반환한다."""


class ReviewInputError(ValueError):
    """A request contains data outside the explicitly allowed aggregates."""


def validate_request(payload):
    message = "검토 요청은 보고서 식별자와 최대 20개의 익명 집계만 포함해야 합니다."
    if (not isinstance(payload, dict) or set(payload) != {"version", "reportId", "groups"}
            or type(payload["version"]) is not int or payload["version"] != VERSION
            or not isinstance(payload["reportId"], str) or not REPORT_ID.fullmatch(payload["reportId"])
            or not isinstance(payload["groups"], list) or not 1 <= len(payload["groups"]) <= MAX_GROUPS):
        raise ReviewInputError(message)
    seen, groups = set(), []
    for group in payload["groups"]:
        if (not isinstance(group, dict) or set(group) != {"id", "rule", "records", "statuses"}
                or not isinstance(group["id"], str) or not GROUP_ID.fullmatch(group["id"])
                or group["id"] in seen or not isinstance(group["rule"], str) or group["rule"] not in RULES
                or type(group["records"]) is not int or not 1 <= group["records"] <= MAX_RECORDS
                or not isinstance(group["statuses"], dict) or len(group["statuses"]) > 501):
            raise ReviewInputError(message)
        statuses = group["statuses"]
        if (any(not isinstance(code, str) or (code != "unrecorded" and not STATUS.fullmatch(code))
                or type(count) is not int or not 0 < count <= group["records"]
                for code, count in statuses.items()) or sum(statuses.values()) > group["records"]):
            raise ReviewInputError(message)
        seen.add(group["id"])
        groups.append({**group, "statuses": dict(sorted(statuses.items()))})
    return {"version": VERSION, "reportId": payload["reportId"],
            "groups": sorted(groups, key=lambda group: int(group["id"][1:]))}


def result_schema(ids):
    return {"type": "object", "properties": {"advice": {
        "type": "array", "items": {"type": "object", "properties": {
            "id": {"type": "string", "enum": ids},
            "checks": {"type": "array", "items": {"type": "string", "enum": list(CHECKS)}},
            "priority": {"type": "string", "enum": list(PRIORITIES)},
        }, "required": ["id", "checks", "priority"], "additionalProperties": False},
    }}, "required": ["advice"], "additionalProperties": False}


def review_request(payload):
    request = validate_request(payload)
    groups = request["groups"]
    ids = [group["id"] for group in groups]
    # Only allowlisted aggregates cross the model boundary; reportId stays local to the service.
    decision = chatgpt_qa.infer(PROMPT, {"groups": groups}, result_schema(ids), reasoning_effort="high")
    if (not isinstance(decision, dict) or set(decision) != {"advice"}
            or not isinstance(decision["advice"], list) or len(decision["advice"]) != len(ids)):
        raise chatgpt_qa.SubscriptionError("모델의 검토 결과 형식이 올바르지 않습니다.")
    advice, priorities = [], {}
    for item in decision["advice"]:
        if (not isinstance(item, dict) or set(item) != {"id", "checks", "priority"}
                or not isinstance(item["priority"], str) or item["priority"] not in PRIORITIES):
            raise chatgpt_qa.SubscriptionError("모델의 검토 순서 코드가 올바르지 않습니다.")
        advice.append({"id": item["id"], "checks": item["checks"]})
        if isinstance(item["id"], str) and item["id"] in ids:
            priorities[str(int(item["id"][1:]) - 1)] = item["priority"]
    selected = [int(group["id"][1:]) - 1 for group in groups]
    notes = validate_advice({"advice": advice}, selected)
    return {"version": VERSION, "model": chatgpt_qa.MODEL, "effort": "high",
            "notes": notes, "priorities": priorities, "totalGroups": len(groups)}
