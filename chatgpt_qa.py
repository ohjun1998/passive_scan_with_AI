"""Request bounded structured output from a ChatGPT-authenticated Codex CLI."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

MODEL = "gpt-6.2-sol"
EFFORT = "ultra"


class SubscriptionError(ValueError):
    """Failure to obtain a decision using the selected subscription model."""


def infer(prompt, facts, schema, *, reasoning_effort=EFFORT):
    if reasoning_effort not in (EFFORT, "high"):
        raise SubscriptionError("지원하지 않는 구독 모델 추론 강도입니다.")
    executable = shutil.which("codex.exe") or shutil.which("codex")
    if not executable:
        raise SubscriptionError("Codex CLI를 설치하고 codex login으로 ChatGPT에 로그인하세요.")
    env = os.environ.copy()
    for name in ("OPENAI_API_KEY", "CODEX_API_KEY"):
        env.pop(name, None)
    try:
        status = subprocess.run([executable, "login", "status"], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=15, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SubscriptionError("Codex 로그인 상태를 확인할 수 없습니다.") from error
    if status.returncode or "logged in using chatgpt" not in (status.stdout + status.stderr).lower():
        raise SubscriptionError("codex login에서 ChatGPT 계정으로 로그인하세요.")

    with TemporaryDirectory(prefix="passive-qa-model-") as temp:
        directory = Path(temp)
        (directory / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
        review_args = (["--disable", "hooks", "--disable", "multi_agent", "--disable", "multi_agent_v2",
                        "-c", 'approval_policy="never"'] if reasoning_effort == "high" else [])
        args = [executable, "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
                "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "apps",
                *review_args,
                "-c", 'forced_login_method="chatgpt"', "-c", 'web_search="disabled"',
                "-c", f'model_reasoning_effort="{reasoning_effort}"', "--model", MODEL,
                "--output-schema", "schema.json", "--output-last-message", "choice.json", "-"]
        try:
            result = subprocess.run(args, input=prompt+"\n"+json.dumps(facts, ensure_ascii=False),
                                    cwd=directory, env=env, capture_output=True, timeout=240,
                                    encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as error:
            raise SubscriptionError("구독 모델 응답 대기 시간 240초를 초과했습니다.") from error
        except OSError as error:
            raise SubscriptionError("Codex CLI를 시작할 수 없습니다.") from error
        if result.returncode:
            reason = (result.stderr + result.stdout).lower()
            if "read-only file system" in reason:
                raise SubscriptionError("Codex 실행 환경이 읽기 전용이라 구독 모델을 시작할 수 없습니다.")
            if "limit" in reason or "quota" in reason:
                raise SubscriptionError("Codex 사용 한도를 확인하세요.")
            raise SubscriptionError("Codex 모델 호출 실패. CLI 버전, 모델 접근 권한과 네트워크를 확인하세요.")
        output = directory / "choice.json"
        try:
            if output.stat().st_size > 65536:
                raise ValueError("oversized")
            decision = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise SubscriptionError("구독 모델의 선택 결과를 읽을 수 없습니다.") from error
        return decision


def choose(prompt, features, completed, *, allow_abstain=False):
    ids = [feature["id"] for feature in features]
    if allow_abstain:
        ids.append("")
    schema = {"type":"object", "properties":{"next":{"type":"string","enum":ids}},
              "required":["next"], "additionalProperties":False}
    facts = {"remaining":[{k:f[k] for k in ("id","name","visible_labels") if k in f} for f in features], "completed_count":completed}
    decision = infer(prompt, facts, schema)
    if not isinstance(decision, dict) or decision.get("next") not in ids:
        raise SubscriptionError("구독 모델이 남은 조회 기능 목록 밖의 값을 반환했습니다.")
    return decision["next"]
