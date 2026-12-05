"""Select existing URL records for local measurement of batch quality."""

import re

from candidate_review import EXCLUDED


KEYWORD_THRESHOLD = 1000
BATCH_SIZE = 60
HTTP_URL = re.compile(r"^https?://", re.IGNORECASE | re.ASCII)
KEYWORD_EVIDENCE = re.compile(
    r"\[High-Value\]|^(?:호스트명|경로|쿼리|프래그먼트|응답 서버 정보|관측된 기술 정보) 키워드 \("
    r"|^키워드 일치 위치 미기록$"
)


def select_review_rows(run):
    """Count unique URLs before exclusions and retain each URL's last stored row."""
    unique = {}
    for row in run.get("urls") or []:
        if isinstance(row, (list, tuple)) and row and isinstance(row[0], str) and HTTP_URL.match(row[0]):
            unique[row[0]] = row

    keyword_mode = len(unique) >= KEYWORD_THRESHOLD
    keywords, excluded = set(), set()
    tables = run.get("extra") or []
    index = run.get("riskSourceIndex")
    if type(index) is int and 0 <= index < len(tables) and isinstance(tables[index], dict):
        for row in tables[index].get("rows") or []:
            if not isinstance(row, (list, tuple)) or len(row) < 4 or not isinstance(row[3], str):
                continue
            url = row[3]
            if url not in unique:
                continue
            reason = str(row[1] or "")
            if EXCLUDED.search(reason):
                excluded.add(url)
            elif keyword_mode and KEYWORD_EVIDENCE.search(reason):
                keywords.add(url)

    selected = [row for url, row in unique.items() if url not in excluded and (not keyword_mode or url in keywords)]
    return {
        "mode": "keyword" if keyword_mode else "all",
        "totalUrls": len(unique),
        "excludedUrls": len(excluded),
        "selectedUrls": len(selected),
        "batchCount": (len(selected) + BATCH_SIZE - 1) // BATCH_SIZE,
    }, selected
