"""Submit report review tasks to Codex Cloud and read their results as data."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory

from inline_review_protocol import MAX_RECORDS_PER_BATCH, RECORD_PROMPT, RECORD_VERSION, validate_record_decision
from report_quality_protocol import allowed_checks, validate_checks, validate_metrics
from url_review_privacy import validate_sample


RESULT_FILE = "passive_scan_cloud_result.json"
MAX_DIFF_BYTES = 64 * 1024
TASK_ID = re.compile(r"task_[A-Za-z0-9][A-Za-z0-9_-]{0,126}\Z")
TASK_URL = re.compile(r"https://(?:chatgpt\.com|chat\.openai\.com)/codex/(?:cloud/)?tasks/(task_[A-Za-z0-9][A-Za-z0-9_-]{0,126})\Z")
TASK_STATUS = re.compile(r"^\[(PENDING|READY|APPLIED|ERROR)\](?:\s|$)")
NEW_FILE_INDEX = re.compile(r"index 0{7,64}\.\.[a-f0-9]{7,64}\Z")
NEW_FILE_HUNK = re.compile(r"@@ -0,0 \+1(?:,([1-9][0-9]*))? @@\Z")
CLOUD_ENVIRONMENT_AUTH_FAILURE = (
    "GET https://chatgpt.com/backend-api/wham/environments failed: 401 Unauthorized; content-type="
)
_PENDING = object()
PROMPT_RESULT = f"""
검토할 자료는 아래 JSON뿐이다. 외부 도구나 네트워크에 접속하지 않는다. 저장소 파일은 읽거나 수정하지 않는다.
허용되는 유일한 파일 변경은 작업 공간 루트의 새 일반 파일 {RESULT_FILE}을 만드는 일이다.
JSON 객체에 advice 배열만 두고, 각 항목에는 입력의 id 문자열과 허용 확인 코드인 check 문자열만 둔다.
파일을 만든 뒤 이 임시 작업 공간에서 `git add -N -- {RESULT_FILE}`로 새 파일을 Codex Cloud 변경 사항에 포함한다.
마크다운, 기타 문장, 다른 Git 작업, 커밋, PR, 게시, 배포는 하지 않는다.

검토 데이터(JSON):
"""
SUMMARY_PROMPT = f"""
저장된 보고서의 수집 통계만 검토한다. 입력 JSON의 metrics는 전체 URL 기록 수, 상태 기록이 있는 URL 수,
상태가 없는 URL 수, 중복 URL 수, HTTP 4xx와 5xx 건수를 뜻한다.
allowedChecks에서 하나 이상의 항목을 골라 중요도 순으로 checks 배열에 넣는다. 항목은 한 번씩만 사용한다.
결과는 checks 필드만 담은 JSON 객체로 작업 공간 루트의 새 일반 파일 {RESULT_FILE}에 저장한다.
이 파일을 Codex Cloud 변경 사항에 포함하려면 git add -N -- {RESULT_FILE}만 실행한다.
외부 접속, 대상 조사, 저장소의 기존 파일 읽기·수정, 커밋 및 게시는 하지 않는다.

검토 데이터(JSON):
"""


class CloudReviewError(ValueError):
    """The task or result could not be confirmed and must not be resubmitted automatically."""


class CloudSubmissionRejected(CloudReviewError):
    """The submit command failed before it could create a Cloud task."""


class CloudTaskFailed(CloudReviewError):
    """Cloud reports a known terminal failure for the submitted task."""


def _validate_records(records):
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_RECORDS_PER_BATCH:
        raise ValueError("invalid review batch size")
    clean = [validate_sample(record) for record in records]
    if len({record["id"] for record in clean}) != len(clean):
        raise ValueError("duplicate record identifier")
    return clean


def _unique_object(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate JSON field")
        fields[key] = value
    return fields


def _result_from_diff(diff):
    if len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
        raise ValueError("oversized result diff")
    lines = diff.splitlines()
    if (len(lines) < 7 or lines[0] != f"diff --git a/{RESULT_FILE} b/{RESULT_FILE}"
            or lines[1] != "new file mode 100644" or not NEW_FILE_INDEX.fullmatch(lines[2])
            or lines[3] != "--- /dev/null" or lines[4] != f"+++ b/{RESULT_FILE}"):
        raise ValueError("expected one new result file")
    hunk = NEW_FILE_HUNK.fullmatch(lines[5])
    if not hunk:
        raise ValueError("invalid result hunk")
    body = lines[6:]
    if body[-1] == r"\ No newline at end of file":
        body.pop()
    if str(len(body)) != (hunk.group(1) or "1") or any(not line.startswith("+") for line in body):
        raise ValueError("unexpected result diff changes")
    return json.loads("\n".join(line[1:] for line in body), object_pairs_hook=_unique_object)


class CodexCloudReview:
    """A private execution service's configured Codex Cloud backend."""

    def __init__(self, environment, branch=None):
        if (not isinstance(environment, str) or not environment.strip() or len(environment) > 256
                or not environment.isprintable() or environment.strip().startswith("-")):
            raise CloudSubmissionRejected("Codex Cloud 환경 ID 또는 이름을 설정하세요.")
        if branch is not None and (not isinstance(branch, str) or not branch or len(branch) > 256
                                   or not branch.isprintable() or branch.startswith("-")
                                   or any(char.isspace() for char in branch)):
            raise CloudSubmissionRejected("Codex Cloud 검토에 사용할 브랜치 이름을 확인하세요.")
        self.environment = environment.strip()
        # Cloud CLI resolves the branch to main in the private non-Git work directory.
        self.branch = branch or "main"
        scope = json.dumps(["codex-cloud", 1, self.environment, self.branch], separators=(",", ":"))
        self.cache_scope = hashlib.sha256(scope.encode("utf-8")).hexdigest()

    @staticmethod
    def _executable():
        return shutil.which("codex.exe") or shutil.which("codex")

    @staticmethod
    def _run(executable, args, prompt=None):
        env = os.environ.copy()
        # Let the official CLI use the account credentials on this execution host.
        # Inherited API-key auth, debug mocks and custom task hosts are not needed here.
        for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "CODEX_CLOUD_TASKS_MODE",
                     "CODEX_CLOUD_TASKS_BASE_URL", "FORCE_COLOR", "CLICOLOR_FORCE"):
            env.pop(name, None)
        env["NO_COLOR"] = "1"
        try:
            with TemporaryDirectory(prefix="passive-cloud-cli-") as directory:
                return subprocess.run([executable, *args], input=prompt, cwd=directory, env=env,
                                      capture_output=True, encoding="utf-8", timeout=30)
        except subprocess.TimeoutExpired:
            raise CloudReviewError("Codex Cloud 응답을 확인하지 못했습니다. 현재 검토 상태를 다시 확인하세요.") from None
        except (OSError, UnicodeError):
            raise CloudReviewError("비공개 실행부에서 Codex CLI 명령을 처리하지 못했습니다.") from None

    def _submission_denied(self, stderr):
        # These CLI errors are emitted while resolving authentication/environment, before create_task.
        error = stderr.strip().partition("\n")[0].removeprefix("Error: ")
        # A create response can echo other errors in its body. Only classify the CLI's top-level error.
        if (error == "Not signed in. Please run 'codex login' to sign in with ChatGPT, then re-run 'codex cloud'."
                or error.startswith(CLOUD_ENVIRONMENT_AUTH_FAILURE)):
            raise CloudSubmissionRejected("비공개 실행부에서 codex login으로 ChatGPT 계정에 로그인하세요.")
        environment_errors = {
            "no cloud environments are available for this workspace",
            f"environment '{self.environment}' not found; run `codex cloud` to list available environments",
            f"environment label '{self.environment}' is ambiguous; run `codex cloud` to pick the desired environment id",
        }
        if error in environment_errors:
            raise CloudSubmissionRejected("Codex CLI에서 선택할 수 있는 Cloud 환경 ID를 확인하세요.")

    def submit(self, records):
        try:
            records = _validate_records(records)
        except ValueError:
            raise CloudSubmissionRejected("마스킹된 검토 기록의 형식이나 개수를 확인하세요.") from None
        facts = json.dumps({"records": records}, ensure_ascii=False, separators=(",", ":"))
        return self._submit_prompt(RECORD_PROMPT + "\n" + PROMPT_RESULT + facts)

    def submit_summary(self, metrics):
        try:
            metrics = validate_metrics(metrics)
            checks = allowed_checks(metrics)
        except ValueError:
            raise CloudSubmissionRejected("보고서 집계 형식을 확인하세요.") from None
        facts = json.dumps({"metrics": metrics, "allowedChecks": checks}, separators=(",", ":"))
        return self._submit_prompt(SUMMARY_PROMPT + facts)

    def _submit_prompt(self, prompt):
        executable = self._executable()
        if not executable:
            raise CloudSubmissionRejected("비공개 실행부에 Codex CLI를 설치하세요.")
        try:
            auth = self._run(executable, ["login", "status"])
        except CloudReviewError:
            raise CloudSubmissionRejected("비공개 실행부의 Codex 로그인 상태를 확인할 수 없습니다.") from None
        if auth.returncode or "logged in using chatgpt" not in (auth.stdout + auth.stderr).lower():
            raise CloudSubmissionRejected("비공개 실행부에서 codex login으로 ChatGPT 계정에 로그인하세요.")

        args = ["cloud", "exec", "--env", self.environment, "--branch", self.branch, "--attempts", "1", "-"]
        result = self._run(executable, args, prompt=prompt)
        if result.returncode:
            self._submission_denied(result.stderr)
            raise CloudReviewError("Codex Cloud가 작업 제출을 확인하지 않았습니다. Cloud의 작업 목록에서 기존 작업을 확인하세요.")
        match = TASK_URL.fullmatch(result.stdout.strip())
        if not match:
            raise CloudReviewError("Codex Cloud 작업 번호를 확인하지 못했습니다. Cloud의 작업 목록을 확인하세요.")
        return match.group(1)

    def collect(self, task_id, records):
        decision = self._collect_decision(task_id)
        if decision is _PENDING:
            return None
        try:
            reviews = validate_record_decision(_validate_records(records), decision)
        except (ValueError, RecursionError):
            raise CloudReviewError("Codex Cloud의 검토 결과 파일 또는 기록 ID가 요청과 일치하지 않습니다.") from None
        return {"version": RECORD_VERSION, "model": "codex-cloud", "effort": "environment", "reviews": reviews}

    def collect_summary(self, task_id, metrics):
        try:
            metrics = validate_metrics(metrics)
        except ValueError:
            raise CloudReviewError("보고서 집계 형식을 확인하세요.") from None
        decision = self._collect_decision(task_id)
        if decision is _PENDING:
            return None
        try:
            if not isinstance(decision, dict) or set(decision) != {"checks"}:
                raise ValueError
            checks = validate_checks(decision["checks"], metrics)
        except ValueError:
            raise CloudReviewError("Codex Cloud의 보고서 집계 검토 결과가 요청과 일치하지 않습니다.") from None
        return {"checks": checks}

    def _collect_decision(self, task_id):
        if not isinstance(task_id, str) or not TASK_ID.fullmatch(task_id):
            raise CloudReviewError("저장된 Codex Cloud 작업 번호가 올바르지 않습니다.")
        executable = self._executable()
        if not executable:
            raise CloudReviewError("비공개 실행부에 Codex CLI를 설치한 뒤 기존 작업 결과를 다시 확인하세요.")
        status = self._run(executable, ["cloud", "status", task_id])
        match = TASK_STATUS.match(status.stdout.strip())
        # The CLI can exit 1 even though a task is successfully queued or already applied.
        if not match or status.returncode not in (0, 1):
            raise CloudReviewError("Codex Cloud의 작업 상태를 확인하지 못했습니다. 실행부 로그인을 확인하세요.")
        state = match.group(1)
        if state == "PENDING":
            return _PENDING
        if state == "ERROR":
            raise CloudTaskFailed("Codex Cloud에서 검토 작업이 실패했습니다. 다시 실행할 수 있습니다.")
        if state == "READY" and status.returncode:
            raise CloudReviewError("Codex Cloud의 작업 결과 상태를 확인하지 못했습니다.")

        diff = self._run(executable, ["cloud", "diff", task_id, "--attempt", "1"])
        if diff.returncode:
            raise CloudReviewError("Codex Cloud의 검토 결과 파일을 가져오지 못했습니다. 기존 작업의 결과를 확인하세요.")
        try:
            return _result_from_diff(diff.stdout)
        except (ValueError, RecursionError):
            raise CloudReviewError("Codex Cloud의 검토 결과 파일 형식이 올바르지 않습니다.") from None
