"""Select report quality counters locally for a bounded model question."""

from collections import Counter
from datetime import datetime, timedelta, timezone
import re

from report_observations import numeric_status, snapshot_mode
from report_quality_review import report_metrics


METRIC_LABELS = {
    "url_count": "URL 기록 수",
    "status_recorded": "HTTP 상태 기록",
    "status_missing": "HTTP 상태 미기록",
    "duplicates": "중복 URL",
    "http_2xx": "HTTP 2xx",
    "http_3xx": "HTTP 3xx",
    "http_4xx": "HTTP 4xx",
    "http_5xx": "HTTP 5xx",
}
_QUERY_PATTERNS = {
    "url_count": r"(?:전체|총)\s*(?:수집된?\s*)?url|(?<!중복 )(?<!중복된 )\burl\s*(?:은|이|의)?\s*(?:수|개수|몇|건수|총|count)|\btotal\s+urls?\b",
    "status_recorded": r"(?:http\s*)?상태\s*(?:가\s*)?기록(?:된|된\s*건수|이\s*있는)?|상태\s*확인|recorded\s+(?:http\s+)?statuses",
    "status_missing": r"미기록|미확인|상태\s*(?:가\s*)?(?:없는|없|누락)|missing\s+(?:http\s+)?status|unrecorded",
    "duplicates": r"중복|\bduplicate(?:s|d)?\b",
    "http_2xx": r"(?<![a-z0-9])2\s*xx(?![a-z0-9])|(?:성공|정상)\s*응답",
    "http_3xx": r"(?<![a-z0-9])3\s*xx(?![a-z0-9])|리다이렉트|리디렉션|redirects?",
    "http_4xx": r"(?<![a-z0-9])4\s*xx(?![a-z0-9])|클라이언트\s*오류|client\s+errors?",
    "http_5xx": r"(?<![a-z0-9])5\s*xx(?![a-z0-9])|서버\s*오류|server\s+errors?",
}
_SUMMARY = re.compile(r"요약|개요|상태별|상태\s*분포|overview|summary|status\s+distribution", re.I)
_COMPARE = re.compile(r"이전|직전|지난\s*(?:실행|번|회차)|전보다|비교|대비|차이|늘었|줄었|증가|감소|previous|prior|compar|chang|increas|decreas", re.I)
_UNSUPPORTED_SCOPE = re.compile(
    r"https?://|(?<![a-z0-9-])[a-z0-9-]+\.[a-z]{2,}(?![a-z0-9-])|도메인|호스트|고유\s*url|\bunique\s+url|비율|\brate\b|\bpercent|"
    r"어제|그제|\b\d{1,2}\s*월|\b\d{1,2}\s*일|취약점|재현|공격|\bexploit\b",
    re.I,
)
_REPORT_DATE = timezone(timedelta(hours=9))
_QUESTION_HELP = "보고서 전체의 URL 수, HTTP 2xx~5xx, 상태 미기록, 중복 또는 이전 실행과의 비교를 물어보세요."


class ReportQuestionError(ValueError):
    """The saved report cannot answer the question within the supported metrics."""


def validate_facts(facts):
    """Check the only data shape that can be forwarded to the model."""
    if not isinstance(facts, dict) or set(facts) not in (
        {"intent", "current"}, {"intent", "current", "previous"},
    ):
        raise ValueError("invalid report facts")
    intent = facts["intent"]
    current = facts["current"]
    if not isinstance(intent, str) or not isinstance(current, dict):
        raise ValueError("invalid report facts")
    keys = set(current)
    if (intent == "summary" and (len(keys) < 2 or not keys <= METRIC_LABELS.keys())
            or intent != "summary" and (intent not in METRIC_LABELS or keys != {intent})):
        raise ValueError("invalid report metric selection")
    for field in ("current", "previous"):
        if field not in facts:
            continue
        values = facts[field]
        if (not isinstance(values, dict) or set(values) != keys
                or any(type(value) is not int or not 0 <= value < 2**53 for value in values.values())):
            raise ValueError("invalid report counts")
    return facts


def _select_metrics(question):
    if not isinstance(question, str) or not 0 < len(question) <= 1000:
        raise ReportQuestionError(_QUESTION_HELP)
    normalized = " ".join(question.split())
    if _UNSUPPORTED_SCOPE.search(normalized):
        raise ReportQuestionError(_QUESTION_HELP)
    selected = [key for key, pattern in _QUERY_PATTERNS.items() if re.search(pattern, normalized, re.I)]
    if not selected and _SUMMARY.search(normalized):
        selected = list(METRIC_LABELS)
    if not selected:
        raise ReportQuestionError(_QUESTION_HELP)
    return selected, bool(_COMPARE.search(normalized))


def _counts(run, selected):
    base = report_metrics(run)
    counts = {
        "url_count": base["totalUrls"],
        "status_recorded": base["observedUrls"],
        "status_missing": base["missingStatus"],
        "duplicates": base["duplicateUrls"],
        "http_4xx": base["clientErrors"],
        "http_5xx": base["serverErrors"],
    }
    if "http_2xx" in selected or "http_3xx" in selected:
        families = Counter(str(row[2])[0] for row in run["urls"]
                           if isinstance(row, (list, tuple)) and len(row) > 2
                           and isinstance(row[0], str) and row[0] and numeric_status(row[2]))
        counts.update(http_2xx=families["2"], http_3xx=families["3"])
    return {key: counts[key] for key in selected}


def _source(run, label, counts):
    generated = run.get("generated")
    if isinstance(generated, str):
        try:
            stamp = datetime.fromisoformat(generated)
            if stamp.tzinfo is not None:
                stamp = stamp.astimezone(_REPORT_DATE)
            label += f" · {stamp:%Y-%m-%d %H:%M}"
        except (OverflowError, ValueError):
            pass
    value = " · ".join(f"{METRIC_LABELS[key]} {count:,}건" for key, count in counts.items())
    return {"label": label, "value": value}


def _previous_run(runs, run_index):
    if run_index + 1 >= len(runs):
        raise ReportQuestionError("이 HTML에 비교할 이전 실행 기록이 없습니다.")
    current, previous = runs[run_index], runs[run_index + 1]
    mode, previous_mode = snapshot_mode(current), snapshot_mode(previous)
    if (not current.get("scope") or set(current["scope"]) != set(previous.get("scope", []))
            or mode and previous_mode and mode != previous_mode
            or any((key in current) != (key in previous) for key in ("archiveRecon", "publicRecords"))):
        raise ReportQuestionError("선택한 실행과 수집 범위 또는 모드가 같은 이전 기록이 없습니다.")
    return previous


def build_question(runs, question, run_index):
    """Return numeric facts for the model and the local user-facing evidence."""
    if type(run_index) is not int or not 0 <= run_index < len(runs):
        raise ReportQuestionError("비교할 보고서 실행을 선택한 뒤 다시 질문해 주세요.")
    selected, compare = _select_metrics(question)
    run = runs[run_index]
    current = _counts(run, selected)
    facts = {"intent": selected[0] if len(selected) == 1 else "summary", "current": current}
    sources = [_source(run, "선택한 실행", current)]
    if compare:
        previous = _previous_run(runs, run_index)
        counts = _counts(previous, selected)
        facts["previous"] = counts
        sources.append(_source(previous, "이전 실행", counts))
    return validate_facts(facts), sources
