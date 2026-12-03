"""Group saved report evidence and preserve links to the original records."""
from collections import Counter, defaultdict
from urllib.parse import urlsplit


RISK_SHEET = "검토 후보"
LEGACY_RISK_SHEET = "🚨 High Risk (고위험군)"
KEYWORDS = ("jenkins", "grafana", "kibana", "elastic", "admin", "dashboard")
RULE_LABELS = {
    "Warning": "검사 제외 규칙 일치",
    "Infra": "경로 패턴 일치 · 인프라/버전관리",
    "File": "경로 확장자 일치 · 설정/백업 파일",
    "Path": "경로 패턴 일치 · 관리자/디버그",
    "Param": "인증 관련 쿼리 패턴 일치",
}


def split_url(url):
    try:
        parts = urlsplit(url)
        if parts.hostname:
            return parts
    except ValueError:
        pass
    return None


def evidence_label(reason, url, server, technology):
    """Identify the field(s) behind an existing candidate; never infer a verified exposure."""
    reason = str(reason or "")
    for rule, label in RULE_LABELS.items():
        if f"[{rule}]" in reason:
            return label
    if "[High-Value]" not in reason:
        return reason or "기존 보고서의 근거 미기록"
    parts = split_url(url)
    fields = [
        ("호스트명", parts.hostname if parts else ""),
        ("경로", parts.path if parts else ""),
        ("쿼리", parts.query if parts else ""),
        ("프래그먼트", parts.fragment if parts else ""),
        ("응답 서버 정보", server),
        ("관측된 기술 정보", technology),
    ]
    labels = []
    for field, value in fields:
        matches = [keyword for keyword in KEYWORDS if keyword in str(value or "").lower()]
        if matches:
            labels.append(f"{field} 키워드 ({', '.join(matches)})")
    return " · ".join(labels) or "키워드 일치 위치 미기록"


def prepare_evidence(run):
    """Attach small groups of row indices. The item and observation records stay intact."""
    sources = list(run.get("extra", []))
    index = next((i for i, t in enumerate(sources) if t.get("title") in (RISK_SHEET, LEGACY_RISK_SHEET)), None)
    for i, table in enumerate(sources):
        if table.get("title") == "Summary Dashboard" and "🚩 고가치 타겟" in table.get("headers", ()):
            headers = ["키워드 일치 URL" if value == "🚩 고가치 타겟" else value for value in table["headers"]]
            sources[i] = {**table, "headers": headers}
    run["extra"] = sources
    risk_groups = {}
    evidence_by_url = defaultdict(set)
    if index is not None:
        source = sources[index]
        normalized = []
        for row_index, original in enumerate(source["rows"]):
            row = list(original)
            normalized.append(row)
            if len(row) < 4:
                continue
            status, url = row[2:4]
            server, tech = (row[7:9] + ["", ""])[:2]
            row[1] = evidence_label(row[1], url, server, tech)
            parts = split_url(url)
            host = parts.hostname if parts else "호스트 미기록"
            evidence_by_url[url].add(row[1])
            key = (host, row[1])
            if key not in risk_groups:
                risk_groups[key] = {"host": host, "evidence": row[1], "statuses": Counter(), "rows": []}
            group = risk_groups[key]
            group["statuses"][status or "상태 미기록"] += 1
            group["rows"].append(row_index)
        headers = list(source["headers"])
        for column, title in ((1, "규칙 일치 근거"), (3, "대상 URL")):
            if column < len(headers):
                headers[column] = title
        sources[index] = {**source, "title": RISK_SHEET, "headers": headers, "rows": normalized}
    changed_urls = (
        {row[0] for row in run.get("changes", []) if len(row) >= 3 and row[1] != row[2]}
        if (run.get("historyComparison") or {}).get("state") == "compared" else set()
    )
    review_groups = {}
    for position, item in enumerate(run.get("items", [])):
        parts = split_url(item["url"])
        host = parts.hostname if parts else "호스트 미기록"
        status = item.get("after") or "상태 미기록"
        clues = sorted(evidence_by_url.get(item["url"], ()))
        if clues:
            basis = " / ".join(clues)
        elif item["url"] in changed_urls:
            basis = "이전 상태와 달라짐"
        elif str(status).isdigit():
            basis = "HTTP 상태 관측"
        else:
            basis = "수집 URL 기록"
        key = (host, basis, status)
        if key not in review_groups:
            review_groups[key] = {"host": host, "evidence": basis, "status": status, "items": []}
        review_groups[key]["items"].append(position)
    run["riskSourceIndex"] = index
    run["riskGroups"] = list(risk_groups.values())
    run["reviewGroups"] = list(review_groups.values())
