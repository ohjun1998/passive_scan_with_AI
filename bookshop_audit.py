"""Independently verify bookstore action/HTTP associations in a generated report."""
from collections import Counter
import re

from bookshop_walk import BOOKSHOP_HOST, BOOKSHOP_ORIGIN
from packet_attribution import BACKGROUND_INITIATORS, clock


# Expected public transactions for this scenario. These are independent of the
# capture's per-phase target list and of the classifications emitted by the renderer.
CATALOGUE = "/catalogue/"
SEARCH = "/catalogue/?q=%ED%8C%8C%EB%9E%91&category="
DETAIL = "/books/blue-hour/"
STEPS = (
    ("도서 검색", "화면 열기", CATALOGUE),
    ("도서 검색", "검색어 ‘파랑’ 입력", None),
    ("도서 검색", "검색 클릭", SEARCH),
    ("도서 상세 보기", "검색 결과 ‘파랑을 수집하는 시간’ 클릭", DETAIL),
)
RESOURCES = {"/assets/store.css": "stylesheet", "/assets/catalogue.js": "script"}
CATEGORIES = {"core": "핵심 응답", "static": "정적 리소스", "other": "기타 관찰",
              "blocked": "전송 전 차단", "failed": "전송 오류", "unmatched": "대조 불일치"}
PUBLIC_TARGETS = {CATALOGUE, SEARCH, DETAIL}
RESOURCE_TYPES = {"document", "stylesheet", "script", "image", "media", "font", "xhr", "fetch",
                  "texttrack", "eventsource", "websocket", "manifest", "other", "ping"}


def public_row(row):
    """Never echo arbitrary URLs, query strings, header values or response bodies to CI."""
    path = row.get("path")
    target = row.get("request_target")
    if target in PUBLIC_TARGETS and path == target.partition("?")[0]:
        path = target
    elif path not in RESOURCES and path not in (CATALOGUE, DETAIL):
        path = "(공개 대조 목록 외)"
    row_id = row.get("id")
    status = row.get("status")
    return {
        "id": row_id if isinstance(row_id, str) and re.fullmatch(r"search-and-open-\d{3,}", row_id) else "?",
        "method": row.get("method") if row.get("method") in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"} else "?",
        "path": path, "type": row.get("type") if row.get("type") in RESOURCE_TYPES else "?",
        "status": status if type(status) is int and 100 <= status <= 599 else None,
        "state": row.get("state") if row.get("state") in {"response", "blocked", "failed"} else "unknown",
    }


def audit_bookshop(run):
    issues, phases = [], []
    result = {"issues": issues, "phases": phases}
    walk = run.get("featureWalk") or {}
    if BOOKSHOP_HOST not in run.get("scope", []) or walk.get("origin") != BOOKSHOP_ORIGIN:
        issues.append("보고서 범위와 기능 기록에서 쪽빛문고 원본을 확인할 수 없습니다.")
        return result
    journeys = [f for f in walk.get("features", []) if f.get("id") == "search-and-open"]
    if len(journeys) != 1:
        issues.append("쪽빛문고 검색·상세 보기 시나리오를 하나로 식별할 수 없습니다.")
        return result
    journey = journeys[0]
    if journey.get("state") != "화면 확인":
        issues.append("검색 결과와 상세 화면 확인을 모두 완료하지 못했습니다.")
    observed = journey.get("phases", [])
    if [p.get("index") for p in observed] != list(range(len(STEPS))):
        issues.append("기록된 동작 번호 또는 순서가 네 단계 시나리오와 일치하지 않습니다.")
    if journey.get("actions") != [action for _, action, _ in STEPS]:
        issues.append("완료한 브라우저 동작 목록이 네 단계 시나리오와 일치하지 않습니다.")

    windows, proof_ids = {}, {}
    disputed_phases, disputed_checks = set(), set()
    for index, (activity, action, target) in enumerate(STEPS):
        phases.append({"index": index, "activity": activity, "action": action, "rows": []})
        matches = [p for p in observed if type(p.get("index")) is int and p["index"] == index]
        if len(matches) != 1:
            issues.append(f"{action} · 동작 기록 누락 또는 중복")
            continue
        phase = matches[0]
        start, end = clock(phase.get("start_ms")), clock(phase.get("end_ms"))
        if start is not None and end is not None and 0 <= start < end:
            windows[index] = (start, end)
        else:
            issues.append(f"{action} · 동작 시간 범위 미확인")
        if (phase.get("activity_key") != "activity:" + activity or phase.get("activity") != activity
                or phase.get("action") != action or phase.get("operation_completed") is not True
                or phase.get("kind") != ("open" if index == 0 else "interaction")):
            issues.append(f"{action} · 기능명, 동작명 또는 완료 기록 불일치")
            disputed_phases.add(index)
        checks = phase.get("proof", [])
        expected = [("GET", target.partition("?")[0])] if target else []
        if [(p.get("method"), p.get("path")) for p in checks] != expected:
            disputed_checks.add(index)
            issues.append(f"{action} · 등록한 증빙 조건 불일치")
        proof_ids[index] = [row_id for p in checks for row_id in p.get("matches", [])]

    rows = journey.get("rows", [])
    claims = Counter(row_id for ids in proof_ids.values() for row_id in ids)
    row_counts = Counter(row.get("id") for row in rows)
    if any(n != 1 or row_counts[k] != 1 for k, n in claims.items()):
        issues.append("증빙 ID가 중복되었거나 해당하는 HTTP 행을 하나로 식별할 수 없습니다.")
    if walk.get("sent") != sum(r.get("state") in ("response", "failed") for r in rows):
        issues.append("전송 건수와 응답·전송 오류 행의 합계가 다릅니다.")
    orphan = {"index": -1, "activity": "미분류", "action": "동작 연결 미확인", "rows": []}
    for row in rows:
        item = public_row(row)
        index = row.get("phase")
        known = type(index) is int and 0 <= index < len(phases)
        group = phases[index] if known else orphan
        group["rows"].append(item)
        row_id = row.get("id")
        start = clock(row.get("start_ms"))
        owners = [i for i, (lo, hi) in windows.items() if start is not None and lo <= start < hi]
        if (not known or owners != [index] or index in disputed_phases or row.get("action") != group["action"]
                or item["id"] == "?" or row_counts[row_id] != 1):
            item["category"] = "unmatched"
            issues.append(f"{item['id']} · 요청 시작 시각·행 ID·동작 기록 불일치")
            continue
        state = item["state"]
        status = item["status"]
        target = STEPS[index][2]
        if state in ("response", "failed"):
            sent, received = clock(row.get("dispatch_ms")), clock(row.get("end_ms"))
            if sent is None or received is None or not start <= sent <= received:
                item["category"] = "unmatched"
                issues.append(f"{item['id']} · 요청 전송·응답 종료 시각 불일치")
                continue
        document = (target is not None and row.get("request_target") == target
                    and row.get("path") == target.partition("?")[0] and item["method"] == "GET"
                    and item["type"] == "document" and state == "response" and status is not None
                    and 200 <= status < 300 and row.get("traffic") == "기능 관련"
                    and row.get("initiator") not in BACKGROUND_INITIATORS)
        claimed = row_id in proof_ids.get(index, [])
        if document != claimed or claims[row_id] != int(claimed) or ((document or claimed) and index in disputed_checks):
            item["category"] = "unmatched"
            issues.append(f"{item['id']} · 공개 요청 주소·HTTP 결과와 동작의 증빙 ID 불일치")
        elif document:
            item["category"] = "core"
        elif state in ("blocked", "failed"):
            item["category"] = state
        elif state != "response" or status is None:
            item["category"] = "unmatched"
            issues.append(f"{item['id']} · HTTP 처리 상태 불명")
        elif row.get("path") in RESOURCES:
            if (item["method"] == "GET" and item["type"] == RESOURCES[row["path"]]
                    and row.get("traffic") == "정적 리소스"):
                item["category"] = "static"
            else:
                item["category"] = "unmatched"
                issues.append(f"{item['id']} · 정적 리소스의 메서드·유형 또는 분류 불일치")
        else:
            item["category"] = "other"
    for group, (_, action, target) in zip(phases, STEPS):
        if target and not any(row["category"] == "core" for row in group["rows"]):
            issues.append(f"{action} · 지정한 문서의 성공 응답 미확인")
    if orphan["rows"]:
        phases.append(orphan)
    return result


def audit_summary(result):
    rows = [row for phase in result["phases"] for row in phase["rows"]]
    counts = Counter(row["category"] for row in rows)
    return {"state": "review" if result["issues"] else "verified", "checked": sum(counts.values()),
            "counts": {category: counts[category] for category in CATEGORIES}, "issues": result["issues"].copy(),
            "unmatchedIds": sorted({r["id"] for r in rows if r["category"] == "unmatched" and r["id"] != "?"})}


def print_bookshop_audit(run):
    result = audit_bookshop(run)
    if (run.get("featureWalk") or {}).get("classificationAudit") != audit_summary(result):
        result["issues"].append("보고서에 표시한 대조 결과와 원본 행에서 다시 계산한 결과가 다릅니다.")
    print("\n### 쪽빛문고 기능별 요청·응답 대조\n")
    for phase in result["phases"]:
        rows = phase["rows"]
        responses = sum(row["state"] == "response" for row in rows)
        print(f"\n**{phase['activity']} / {phase['action']}** · 관찰 {len(rows)}건 · 수신 응답 {responses}건\n")
        for row in rows:
            status = row["status"] if row["state"] == "response" else "응답 없음"
            print(f"- `{row['id']}` · {CATEGORIES[row['category']]} · "
                  f"`{row['method']} {row['path']}` · {row['type']} · {status}")
    print()
    if result["issues"]:
        for reason in result["issues"]:
            print(f"- 확인 필요 · {reason}")
        raise ValueError("쪽빛문고 기능·HTTP 분류 대조 실패")
    print("대조 통과 · 모든 관찰 행의 동작을 요청 시작 시각과 비교하고, 지정한 문서의 성공 응답을 확인했습니다.")
