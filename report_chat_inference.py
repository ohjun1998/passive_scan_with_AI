"""Read-only report answers through delegated ChatGPT plan usage."""

from http.client import HTTPException
import json
import re
import time
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from local_review import NoRedirect
from report_chat_facts import validate_facts


API = "https://api.openai.com/v1"
MAX_STREAM_BYTES = 256 * 1024
MAX_LINE_BYTES = 64 * 1024
MAX_ANSWER_CHARS = 1600
MODEL_SLUG = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")
PREFERRED_MODEL = "gpt-6.2-sol"
INSTRUCTIONS = """저장된 수집 보고서를 설명하는 역할이다. input은 보고서에서 계산한 숫자만 담은 JSON이다.
intent는 질문의 집계 항목을 뜻하며 summary는 전체 요약을 뜻한다. current는 선택 실행이고 previous는 이전 실행이다.
url_count는 URL 기록 수, status_recorded는 HTTP 상태 기록 수, status_missing은 HTTP 상태 미기록 수,
duplicates는 중복 기록 수, http_2xx·http_3xx·http_4xx·http_5xx는 각 상태 범위의 응답 수다.
해당 숫자를 쉬운 한국어로 설명하고 previous가 주어졌으면 증감 방향과 건수를 말한다.
숫자가 없는 항목이나 변화 원인, 개별 주소 및 서버 동작은 추정하지 않는다. 도구를 사용하지 않는다.
간결한 일반 텍스트로 답한다."""


class InferenceError(Exception):
    """A report answer could not be retrieved."""


def _error_message(code=None, status=None):
    if code == "subscription_sharing_usage_limit_exceeded" or status == 429:
        return "이 앱의 ChatGPT 사용 한도를 확인하세요."
    if code == "subscription_sharing_user_not_eligible" or status == 403:
        return "이 계정의 ChatGPT 플랜 사용 권한을 확인하세요."
    if code == "subscription_sharing_usage_unavailable" or status == 503:
        return "현재 ChatGPT 플랜 사용 가능 여부를 확인할 수 없습니다. 잠시 뒤 다시 시도하세요."
    if status == 401:
        return "ChatGPT 연결을 다시 확인하세요."
    return "ChatGPT에서 답변을 가져오지 못했습니다. 잠시 뒤 다시 시도하세요."


def _select_model(opener, headers):
    request = Request(API + "/models", headers={**headers, "Accept": "application/json"})
    with opener.open(request, timeout=15) as reply:
        body = reply.read(MAX_STREAM_BYTES + 1)
    if len(body) > MAX_STREAM_BYTES:
        raise InferenceError("ChatGPT 모델 목록을 확인하지 못했습니다.")
    payload = json.loads(body)
    catalog = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(catalog, list):
        raise InferenceError("ChatGPT 모델 목록을 확인하지 못했습니다.")
    models = [entry["slug"] for entry in catalog if isinstance(entry, dict) and entry.get("visibility") == "list"
              and isinstance(entry.get("slug"), str) and MODEL_SLUG.fullmatch(entry["slug"])]
    if not models:
        raise InferenceError("이 계정에서 사용할 수 있는 ChatGPT 모델을 찾지 못했습니다.")
    return PREFERRED_MODEL if PREFERRED_MODEL in models else models[0]


def _events(reply):
    deadline = time.monotonic() + 90
    total = 0
    fields = []
    while (raw := reply.readline(MAX_LINE_BYTES + 1)):
        total += len(raw)
        if total > MAX_STREAM_BYTES or len(raw) > MAX_LINE_BYTES or time.monotonic() > deadline:
            raise InferenceError("ChatGPT 답변이 제한 시간 또는 크기를 초과했습니다.")
        line = raw.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            fields.append(line[5:].removeprefix(b" "))
        elif not line and fields:
            data = b"\n".join(fields)
            fields.clear()
            if data == b"[DONE]":
                return
            event = json.loads(data)
            if not isinstance(event, dict):
                raise InferenceError("ChatGPT 답변의 형식을 확인하지 못했습니다.")
            yield event


def _read_answer(reply):
    content_type = reply.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_type != "text/event-stream":
        raise InferenceError("ChatGPT의 스트리밍 답변을 받지 못했습니다.")
    pieces = []
    length = 0
    for event in _events(reply):
        kind = event.get("type")
        if kind == "response.output_text.delta":
            delta = event.get("delta")
            if not isinstance(delta, str):
                raise InferenceError("ChatGPT 답변의 형식을 확인하지 못했습니다.")
            length += len(delta)
            if length > MAX_ANSWER_CHARS:
                raise InferenceError("ChatGPT 답변이 너무 깁니다.")
            pieces.append(delta)
        elif kind == "response.completed":
            answer = "".join(pieces).strip()
            if answer:
                return answer
            raise InferenceError("ChatGPT에서 표시할 답변을 받지 못했습니다.")
        elif kind in ("response.failed", "response.incomplete", "error"):
            response = event.get("response")
            error = response.get("error") if isinstance(response, dict) else None
            code = error.get("code") if isinstance(error, dict) else event.get("code")
            raise InferenceError(_error_message(code))
    raise InferenceError("ChatGPT 답변이 완료되기 전에 연결이 끊겼습니다.")


def ask_chatgpt(access_token, facts):
    """Return an answer based only on validated report aggregates."""
    clean_facts = validate_facts(facts)
    if (not isinstance(access_token, str) or not 1 <= len(access_token) <= 16384
            or any(not "!" <= char <= "~" for char in access_token)):
        raise InferenceError("ChatGPT 연결을 다시 확인하세요.")
    headers = {"Authorization": f"Bearer {access_token}"}
    opener = build_opener(ProxyHandler({}), NoRedirect())
    try:
        model = _select_model(opener, headers)
        body = {"model": model, "instructions": INSTRUCTIONS, "store": False, "stream": True,
                "input": [{"role": "user", "content": json.dumps(clean_facts, separators=(",", ":"))}]}
        request = Request(API + "/responses", data=json.dumps(body).encode("utf-8"), headers={
            **headers, "Content-Type": "application/json", "Accept": "text/event-stream",
        })
        with opener.open(request, timeout=25) as reply:
            return _read_answer(reply)
    except HTTPError as error:
        error.close()
        raise InferenceError(_error_message(status=error.code)) from None
    except (HTTPException, OSError, ValueError, RecursionError):
        raise InferenceError(_error_message()) from None
