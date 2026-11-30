"""Dispatch and follow a single-host collect run in the project repository."""
from http.client import HTTPException
import json
import os
import subprocess
from urllib.error import HTTPError
from urllib.request import Request, build_opener

from public_scan import NoRedirect

REPO = "ohjun1998/passive_scan_with_AI"
WORKFLOW = "passive_recon.yml"
RUNS_PAGE = f"https://github.com/{REPO}/actions/runs/"
WORKFLOW_PAGE = f"https://github.com/{REPO}/actions/workflows/{WORKFLOW}"
API = f"https://api.github.com/repos/{REPO}/actions"


def credential():
    token = os.getenv("GH_TOKEN")
    if token:
        return token.strip()
    try:
        result = subprocess.run(["gh", "auth", "token", "--hostname", "github.com"],
                                capture_output=True, text=True, timeout=8, check=True)
        if result.stdout.strip():
            return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    raise ValueError("이 PC에서 gh auth login으로 GitHub에 로그인하거나 실행기 환경에 GH_TOKEN을 설정하세요.")


def api(path, token, body=None):
    request = Request(API + path, data=json.dumps(body).encode() if body is not None else None, headers={
        "Accept": "application/vnd.github+json", "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2026-03-10", "Content-Type": "application/json",
        "User-Agent": "PassiveScan-Local-Web"
    })
    try:
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            raw = response.read(512 * 1024)
    except HTTPError as exc:
        hints = {401: "GitHub 로그인을 확인하세요.", 403: "저장소의 Actions 쓰기 권한 및 API 사용 한도를 확인하세요.",
                 404: "비공개 저장소 접근 권한과 워크플로를 확인하세요.",
                 422: "main의 워크플로 입력과 설정을 확인하세요."}
        if exc.code < 500:
            raise ValueError(f"GitHub HTTP {exc.code}. " + hints.get(exc.code, "GitHub 요청이 거절되었습니다.")) from None
        raise ConnectionError("GitHub 서비스 응답 오류") from None
    except (OSError, HTTPException) as exc:
        raise ConnectionError("GitHub API 연결을 확인하세요.") from exc
    try:
        return json.loads(raw) if raw else {}
    except (UnicodeError, ValueError):
        raise ConnectionError("GitHub 응답을 해석할 수 없습니다.") from None


def dispatch(domain, token):
    response = api(f"/workflows/{WORKFLOW}/dispatches", token, {
        "ref": "main", "inputs": {"target_domain": domain, "mode": "collect", "screenshots": False}})
    run_id = response.get("workflow_run_id") if isinstance(response, dict) else None
    return run_id if type(run_id) is int and run_id > 0 else None


def status(run_id, token):
    result = api(f"/runs/{run_id}", token)
    return result["status"], result.get("conclusion")
