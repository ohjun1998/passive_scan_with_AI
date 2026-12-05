"""Embed an aggregate quality review in an existing HTML report."""

import argparse
import json
import os
from pathlib import Path
import time
from urllib.request import HTTPRedirectHandler, Request, build_opener

from inline_review_service import canonical_origin
from report_dashboard import read_dashboard, write_dashboard
from report_quality_protocol import validate_checks, validate_metrics


MAX_WAIT_SECONDS = 360
MAX_RESPONSE_BYTES = 2048


def report_metrics(run):
    urls = set()
    total = observed = client_errors = server_errors = 0
    for row in run["urls"]:
        if not isinstance(row, (list, tuple)) or not row or not isinstance(row[0], str) or not row[0]:
            continue
        total += 1
        urls.add(row[0])
        value = str(row[2]) if len(row) > 2 else ""
        if len(value) != 3 or not value.isascii() or not value.isdecimal():
            continue
        status = int(value)
        if 100 <= status < 600:
            observed += 1
            client_errors += 400 <= status < 500
            server_errors += 500 <= status < 600
    return validate_metrics({
        "totalUrls": total, "observedUrls": observed, "missingStatus": total - observed,
        "duplicateUrls": total - len(urls), "clientErrors": client_errors, "serverErrors": server_errors,
    })


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def request_quality_review(origin, token, metrics):
    origin = canonical_origin(origin)
    if not origin.startswith("https://") or not 32 <= len(token) <= 4096 or any(not "!" <= c <= "~" for c in token):
        raise ValueError("invalid report review service configuration")
    body = json.dumps({"metrics": validate_metrics(metrics)}, separators=(",", ":")).encode("ascii")
    request = Request(origin + "/api/report-quality", data=body, headers={
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    })
    opener = build_opener(NoRedirect())
    deadline = time.monotonic() + MAX_WAIT_SECONDS
    while (remaining := deadline - time.monotonic()) > 0:
        with opener.open(request, timeout=min(65, remaining)) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise ValueError("report review response is too large")
            payload = json.loads(data)
            if response.status == 200 and isinstance(payload, dict) and set(payload) == {"result"}:
                result = payload["result"]
                if isinstance(result, dict) and set(result) == {"checks"}:
                    return validate_checks(result["checks"], metrics)
            if response.status != 202 or payload != {"pending": True}:
                raise ValueError("invalid report review response")
        time.sleep(min(5, max(0, deadline - time.monotonic())))
    raise TimeoutError("report review did not finish in time")


def embed_report_quality_review(path, origin, token):
    runs = read_dashboard(path)
    metrics = report_metrics(runs[0])
    review = {"state": "unavailable", "checks": [], "metrics": metrics}
    if origin and token:
        try:
            checks = request_quality_review(origin, token, metrics)
        except (OSError, ValueError, RecursionError):
            print("AI 검토 결과를 가져오지 못했습니다. 실행부 설정과 작업 상태를 확인하세요.")
        else:
            review.update(state="completed", checks=checks)
    else:
        print("AI 검토 실행부 주소 또는 토큰이 설정되지 않았습니다.")
    runs[0]["reportQualityReview"] = review
    write_dashboard(path, runs)
    return review["state"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    path = parser.parse_args().report
    state = embed_report_quality_review(path, os.environ.get("PASSIVE_REPORT_REVIEW_ORIGIN", ""),
                                       os.environ.get("PASSIVE_REPORT_REVIEW_TOKEN", ""))
    if state == "completed":
        print("Codex Cloud의 수집 기록 품질 검토를 HTML에 포함했습니다.")


if __name__ == "__main__":
    main()
