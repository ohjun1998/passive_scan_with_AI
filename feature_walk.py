"""Drive reviewed read-only UI journeys and group observed HTTP exchanges by action."""
import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import shutil
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urlsplit
from urllib.request import build_opener, ProxyHandler, Request
from uuid import uuid4

import chatgpt_qa
import feature_inventory
import feature_roles
from local_review import MODEL, NoRedirect
from report_dashboard import write_dashboard, read_dashboard
from request_timing import measure_request

PROMPT = feature_inventory.READ_ONLY_POLICY + (
    "등록된 조회 기능 중 다음에 확인할 기능 하나를 선택한다. 화면의 제목·메뉴는 기능 존재의 근거다. "
    "실제 조회 단계에서 관측한 통신만 해당 동작에 연결한다. "
    'JSON {"next":"목록에 있는 ID"}를 반환하고, 안전한 선택이 없으면 {"next":""}를 반환한다.'
)
MUTATION = re.compile(r"(?:^|[/?.&=_-])(?:logout|signout|delete|remove|destroy|create|update|edit|modify|save|submit|confirm|purchase|buy|pay|transfer|reset|unsubscribe|subscribe|revoke|toggle|enable|disable|checkout)(?:$|[/?.&=_-])", re.I)
MUTATING_CONTROL = re.compile(
    r"생성|수정|변조|삭제|작성|저장|등록|제출|탈퇴|결제하기|송금하기|주문하기|"
    r"\b(?:create|edit|modify|overwrite|update|save|delete|remove|destroy|erase|submit|"
    r"register|unsubscribe|revoke|purchase|checkout|pay now|place order|add to (?:cart|basket))\b",
    re.I,
)
READ_ONLY_CONTROL_NAME = re.compile(r"^(?![\s\S]*(?:" + MUTATING_CONTROL.pattern + r"))[\s\S]*$", re.I)
SAFE_HEADERS = ("content-type", "content-length", "cache-control", "content-security-policy",
                "referrer-policy", "x-content-type-options", "x-frame-options")
BODY_LIMIT = 12 * 1024 * 1024
JSON_CHECK_LIMIT = 1024 * 1024


def checked_path(value):
    if not isinstance(value, str) or len(value) > 2048 or not value.startswith("/") or not value.isascii():
        raise ValueError("경로는 같은 사이트의 /로 시작하는 ASCII 경로로 등록하세요.")
    decoded = unquote(unquote(value))
    if (decoded.startswith("//") or "#" in value or "\\" in decoded or re.search(r"[\x00-\x20\x7f]", decoded)
            or re.search(r"(?:^|/)\.{1,2}(?:/|$)", decoded) or MUTATION.search(decoded)):
        raise ValueError("실행할 수 없는 경로가 포함되어 있습니다.")
    return value


def catalog(path):
    c = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(c, dict) or c.get("read_only") is not True:
        raise ValueError("조회 전용으로 확인한 카탈로그가 필요합니다.")
    u = urlsplit(c["origin"])
    if (u.scheme not in ("http", "https") or not u.hostname or u.path or u.query or u.fragment
            or u.username is not None or u.password is not None or not u.port and u.netloc.endswith(":")):
        raise ValueError("origin에 스킴과 호스트, 필요한 경우 포트만 입력하세요.")
    loopback = u.hostname in ("localhost","127.0.0.1","::1") or u.hostname.endswith(".localhost")
    if not loopback and u.scheme != "https":
        raise ValueError("로컬 실습 이외의 실행 환경은 HTTPS가 필요합니다.")
    if type(c.get("request_limit",160)) is not int or not 1 <= c.get("request_limit",160) <= 300:
        raise ValueError("카탈로그 요청 예산은 1~300입니다.")
    shared = c.get("resources", [])
    if not isinstance(shared, list):
        raise ValueError("resources는 조회 확인된 경로 목록이어야 합니다.")
    for route in shared:
        checked_path(route)
    for prefix in c.get("static_roots", []):
        if checked_path(prefix)=="/" or not prefix.endswith("/") or "?" in prefix:
            raise ValueError("정적 파일 전용 디렉터리만 등록하세요.")
    features = c.get("features")
    if not isinstance(features, list) or not 1 <= len(features) <= 50:
        raise ValueError("조회 기능을 1~50개 등록하세요.")
    excluded_states = {"상태 변경 제외", "영향 미확인"}
    excluded_ids = {item["id"] for item in c.get("reference", []) if item.get("state") in excluded_states}
    ids = set()
    for f in features:
        key = f["id"]
        if key in excluded_ids or f.get("state") in excluded_states:
            raise ValueError("상태 변경 또는 영향 미확인 기능은 실행 시나리오에 등록할 수 없습니다.")
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", key) or key in ids or not isinstance(f["name"], str) or not 1 <= len(f["name"]) <= 100:
            raise ValueError("기능 ID와 이름을 확인하세요.")
        ids.add(key)
        if f.get("audience","public") not in feature_roles.ROLE_NAMES:
            raise ValueError("지원하는 QA 역할을 선택하세요.")
        checked_path(f["open"])
        if "open_json_list" in f:
            schema = f["open_json_list"]
            if not isinstance(schema, dict) or set(schema) != {"fields", "allow_empty"} or type(schema["allow_empty"]) is not bool:
                raise ValueError("시작 화면 목록의 필드와 빈 목록 허용 여부를 지정하세요.")
            fields = schema["fields"]
            if (not isinstance(fields, dict) or not 1 <= len(fields) <= 12
                    or any(not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]{0,63}", name)
                           or kind not in ("integer", "number", "text") for name, kind in fields.items())):
                raise ValueError("시작 화면 목록에서 확인할 필드와 형식을 지정하세요.")
        for route in f.get("session_paths",[]):
            if route not in [f["open"], *f.get("requests",[])]:
                raise ValueError("세션 사용 경로는 해당 시나리오의 등록된 경로여야 합니다.")
        for route in f.get("require_response",[]):
            if route not in f.get("requests",[]) or "?" in route:
                raise ValueError("검증할 응답 경로를 먼저 등록하세요.")
        for route in f.get("requests", []):
            checked_path(route)
        panel = f.get("result_panel")
        if panel is not None and (not isinstance(panel,dict) or not re.fullmatch(r"[.#][A-Za-z][A-Za-z0-9_-]{0,63}",panel.get("selector","")) or not isinstance(panel.get("caption"),str) or not panel["caption"].strip()):
            raise ValueError("결과 영역의 이름과 표시 문구를 확인하세요.")
        steps = f.get("click", [])
        if not isinstance(steps,list) or len(steps)>8:
            raise ValueError("기능별 클릭은 최대 8단계입니다.")
        activity_labels=[f.get("activity"), f.get("open_activity"), *(step.get("activity") for step in steps)]
        if any(v is not None and (not isinstance(v,str) or not v.strip() or len(v)>100) for v in activity_labels):
            raise ValueError("보고서의 업무 이름은 1~100자 문구로 지정하세요.")
        for spec in [f.get("open_proof", []), *(step.get("proof", []) for step in steps)]:
            if not isinstance(spec, list) or len(spec)>8 or any(not isinstance(path,str) or
                    path not in [f["open"], *f.get("requests",[])] for path in spec):
                raise ValueError("단계별 GET 응답 근거는 등록된 조회 경로여야 합니다.")
        for step in steps:
            if step.get("within") not in (None, "navigation", "dialog", "main") or type(step.get("optional", False)) is not bool or type(step.get("supporting",False)) is not bool:
                raise ValueError("클릭할 화면 영역 또는 선택 단계를 확인하세요.")
            kind = step.get("kind", "click")
            selectors = [step.get(k) for k in ("name", "placeholder", "contains_text", "exact_descendant", "label")]
            if kind == "select":
                selectors.append(step.get("value"))
            if any(isinstance(s, str) and MUTATING_CONTROL.search(s) for s in selectors):
                raise ValueError("상태 변경 동작은 실행 시나리오에 등록할 수 없습니다.")
            if kind not in ("click","fill","enter","select") or (kind in ("fill","enter") and step.get("role") not in ("textbox","searchbox")):
                raise ValueError("조회 동작 종류를 확인하세요.")
            if kind == "select" and (step.get("role")!="combobox" or not re.fullmatch(r"[\w][\w -]{0,59}",step.get("value",""))):
                raise ValueError("목록 조회에 사용할 고정 선택값을 확인하세요.")
            if kind == "fill" and not re.fullmatch(r"[\w][\w -]{0,59}",step.get("value","")):
                raise ValueError("검색 예시에는 고정된 일반 단어만 사용하세요.")
            if step.get("product_link") and (step.get("role") != "link" or not step.get("contains_text")):
                raise ValueError("제품 링크에는 확인할 상품 표시 이름이 필요합니다.")
            if step.get("role") not in ("link","button","tab","menuitem","textbox","searchbox","combobox") or not isinstance(step.get("name",""),str) or len(step.get("name",""))>100 or not any(step.get(x) for x in ("name","placeholder","contains_text","unique_role")):
                raise ValueError("클릭할 요소의 역할과 표시 이름이 필요합니다.")
        control=f.get("expect_control")
        if control is not None and (not isinstance(control,dict) or control.get("role") not in
                ("button","link","tab","menuitem","menuitemradio","menuitemcheckbox","radio","checkbox","combobox","searchbox","heading")
                or not isinstance(control.get("name"),str) or not 1<=len(control["name"].strip())<=100):
            raise ValueError("확인할 화면 요소의 역할과 표시 이름을 지정하세요.")
        if type(f.get("omit_images",False)) is not bool:
            raise ValueError("이미지 생략 설정에는 참 또는 거짓을 지정하세요.")
        listing=f.get("result_list")
        if listing is not None:
            if (not isinstance(listing,dict) or not re.fullmatch(r"[.#][A-Za-z][\w-]{0,63}",listing.get("container",""))
                    or not re.fullmatch(r"[.]?[A-Za-z][\w-]{0,63}",listing.get("item",""))
                    or not isinstance(listing.get("empty"),str) or not listing["empty"].strip()
                    or type(listing.get("min_cells",0)) is not int or not 0<=listing.get("min_cells",0)<=30):
                raise ValueError("목록 결과의 위치·행·빈 상태 문구를 확인하세요.")
        if not listing and not control and not any(isinstance(f.get(k),str) and f[k].strip() for k in ("expect_title","expect_text","expect_url","expect_heading","expect_excerpt")):
            raise ValueError("완료를 확인할 제목, 표시 문구 또는 URL을 지정하세요.")
    return c


class InvalidSelection(ValueError):
    pass


def pick(provider, model, port, remaining, previous_count):
    if provider == "chatgpt":
        return chatgpt_qa.choose(PROMPT, remaining, previous_count, allow_abstain=True)
    if provider == "catalog":
        return remaining[0]["id"]
    facts = {"remaining":remaining, "completed_count":previous_count}
    valid_ids = [f["id"] for f in remaining] + [""]
    schema = {"type":"object","properties":{"next":{"type":"string","enum":valid_ids}},
                  "required":["next"],"additionalProperties":False}
    key = model_json(provider, model, port, PROMPT, facts, schema, 96)["next"]
    if key not in valid_ids:
        raise InvalidSelection("모델이 남은 목록에 없는 기능을 선택했습니다.")
    return key


def model_json(provider, model, port, prompt, facts, schema, tokens):
    if provider == "chatgpt":
        return chatgpt_qa.infer(prompt, facts, schema)
    headers = {"Content-Type":"application/json"}
    if provider == "openai":
        token = os.environ.get("OPENAI_API_KEY")
        if not token:
            raise ValueError("OPENAI_API_KEY가 설정되지 않았습니다.")
        headers["Authorization"] = "Bearer " + token
        endpoint = "https://api.openai.com/v1/chat/completions"
    elif provider == "local":
        endpoint = f"http://127.0.0.1:{int(port)}/v1/chat/completions"
    else:
        raise ValueError("모델 공급자를 확인하세요.")
    body = {"model":model,"messages":[{"role":"system","content":prompt},
            {"role":"user","content":json.dumps(facts,ensure_ascii=False)}],"temperature":0,
            "max_tokens":tokens,"response_format":{"type":"json_schema","json_schema":{
                "name":"ui_result","strict":True,"schema":schema}}}
    def request_choice():
        req = Request(endpoint,data=json.dumps(body).encode(),headers=headers)
        with build_opener(ProxyHandler({}),NoRedirect()).open(req, timeout=90) as response:
            return json.loads(response.read(32769))
    try:
        answer = request_choice()
    except HTTPError as error:
        if provider != "local" or error.code not in (400, 422):
            raise
        body["response_format"] = {"type":"json_object"}
        answer = request_choice()
    return json.loads(answer["choices"][0]["message"]["content"])


def exchange(origin, path, method, accept, token=None, cookie=False):
    u = urlsplit(origin)
    host = u.hostname
    if host.endswith(".localhost") or host == "localhost":
        host = "127.0.0.1"
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(host, u.port, timeout=8)
    headers={"Host":u.netloc,"User-Agent":"PassiveScan-ReadOnlyQA/1","Accept":accept,"Accept-Encoding":"identity"}
    try:
        request_headers = headers.copy()
        if token:
            request_headers["Cookie" if cookie else "Authorization"] = ("token=" if cookie else "Bearer ") + token
        with measure_request("feature-browser", u.hostname) as timing:
            conn.request(method,path,headers=request_headers)
            resp=conn.getresponse()
            timing.status=resp.status
            safe={h:v[:2000] for h in SAFE_HEADERS if (v:=resp.getheader(h)) is not None}
            raw=resp.read(BODY_LIMIT+1)
        if len(raw)>BODY_LIMIT:
            raise ValueError("응답 본문 크기 한도 초과")
        if resp.getheader("Content-Encoding", "identity").lower() not in ("","identity"):
            raise ValueError("identity 인코딩 외 응답은 브라우저에 전달하지 않습니다.")
        return resp.status, safe, raw, headers
    finally:
        conn.close()


def step_caption(step):
    label=step.get("label") or step.get("name") or step.get("placeholder") or step.get("contains_text") or step.get("role") or "화면 요소"
    suffix={"fill":" 입력", "enter":" 검색 실행", "click":" 클릭","select":" 선택"}
    return label + suffix[step.get("kind","click")]


def apply_activity_labels(walk, profile):
    """Enrich recorded phases for display. Never add observations or grant requests."""
    catalog_features={f["id"]:f for f in profile["features"]}
    # A completed stand-alone route/sequence can also be a prerequisite of another
    # journey. Only infer a common activity from identical, unambiguous definitions.
    prefixes={}
    for f in catalog_features.values():
        signature=[{k:v for k,v in step.items() if k!="activity"} for step in f.get("click",[])]
        key=(f.get("audience","public"),f["open"],json.dumps(signature,sort_keys=True))
        prefixes.setdefault(key,[]).append(f)
    for journey in walk["features"]:
        f=catalog_features.get(journey["id"])
        if f is None or f.get("audience","public")!=journey.get("audience","public"):
            continue
        if "open_json_list" in f and "json_list_check" not in journey:
            journey["json_list_check"] = {"state": "unavailable", "reason": "이 실행에 목록 본문 검증 기록이 없습니다."}
        steps=f.get("click",[])
        for phase in journey.get("phases",[]):
            index=phase["index"]
            if type(index) is not int or not 0<=index<=len(steps):
                continue
            if phase["action"]!=("화면 열기" if index==0 else step_caption(steps[index-1])):
                continue
            explicit=f.get("open_activity") if index==0 else steps[index-1].get("activity")
            owner=f
            if not explicit and not f.get("activity"):
                prefix=[{k:v for k,v in step.items() if k!="activity"} for step in steps[:index]]
                key=(f.get("audience","public"),f["open"],json.dumps(prefix,sort_keys=True))
                matches=prefixes.get(key,[])
                if len(matches)==1:
                    owner=matches[0]
            name=explicit or owner.get("activity")
            phase["activity"]=name or owner["name"]
            phase["activity_key"]=("activity:"+name) if name else ("journey:"+owner["id"])
            if index and steps[index-1].get("supporting"):
                phase["supporting"]=True
    return walk


def elapsed_ms(current):
    return (time.monotonic_ns() - current["_clock_origin_ns"]) / 1_000_000


def finish_phase(current):
    # The receipt's eventual completion may be later than this observation window.
    phase = current.pop("_window", None)
    if phase is not None:
        phase["end_ms"] = elapsed_ms(current)


def start_phase(result, current, index, name, targets):
    if "_clock_origin_ns" not in current:
        current["_clock_origin_ns"] = time.monotonic_ns()
    finish_phase(current)
    current.update(action=name, phase=index, proof_targets=tuple(dict.fromkeys(targets)))
    current["proof_events"]=[asyncio.Event() for _ in current["proof_targets"]]
    phase = {"index":index, "action":name, "kind":"open" if index == 0 else "interaction",
             "start_ms":elapsed_ms(current), "operation_completed":False,
             "proof":[{"method":"GET","path":p.partition("?")[0],"matches":[]} for p in current["proof_targets"]]}
    result["phases"].append(phase)
    current["_window"] = phase


async def await_phase_proof(current):
    events=current["proof_events"]
    if events:
        try:
            await asyncio.wait_for(asyncio.gather(*(event.wait() for event in events)),timeout=12)
        except asyncio.TimeoutError:
            raise ValueError("해당 동작에서 요구한 GET 성공 응답을 확인하지 못했습니다.") from None


def evaluate_proof(result):
    phases={p["index"]:p for p in result["phases"]}
    for row in result["rows"]:
        slot=row.pop("_proof_slot", None)
        if slot is not None and row.get("state")=="response" and 200<=row["status"]<300:
            phases[row["phase"]]["proof"][slot]["matches"].append(row["id"])
    return all(item["matches"] for phase in phases.values() for item in phase["proof"])


class Gate:
    def __init__(self, origin, limit, static_roots=(), *, get_form_path=None, public_document_targets=()):
        self.origin, self.limit = origin, limit
        self.static_roots=tuple(static_roots)
        self.public_document_targets=frozenset(public_document_targets)
        self.form_destination = origin + checked_path(get_form_path) if get_form_path else "'none'"
        self.sent = 0
        self.last = 0.0
        self.serial = asyncio.Lock()
        self.stop = ""

    async def handle(self, route, paths, rows, feature):
        # Browser request observed before any admission queue or relay throttling.
        observed_ms = elapsed_ms(feature)
        req=route.request
        parts=urlsplit(req.url)
        path=parts.path+("?" + parts.query if parts.query else "")
        local = (parts.scheme,parts.netloc)==(urlsplit(self.origin).scheme,urlsplit(self.origin).netloc)
        label=feature["id"]
        row={"id":f"{label}-{len(rows)+1:03d}","method":req.method,
             "path":path.partition("?")[0] if local else "(다른 출처)", "type":req.resource_type, "action":feature["action"]}
        row["start_ms"] = observed_ms
        row["phase"]=feature.get("phase",0)
        # Preserve only predeclared public document targets, never arbitrary queries.
        if local and req.method=="GET" and req.resource_type=="document" and path in self.public_document_targets:
            row["request_target"]=path
        targets=feature.get("proof_targets", ())
        speculative=any("prefetch" in req.headers.get(h,"").lower() for h in ("purpose","sec-purpose")) or "next-router-prefetch" in req.headers
        if speculative:
            row["initiator"] = "prefetch"
        proof_event=None
        if local and req.method=="GET" and path in targets and not speculative and req.resource_type in ("document","xhr","fetch"):
            row["_proof_slot"]=targets.index(path)
            proof_event=feature["proof_events"][row["_proof_slot"]]
        row["traffic"]=feature_inventory.traffic_kind(req.method,parts.path,req.resource_type,feature)
        rows.append(row)
        async with self.serial:
            denied = self.stop
            static=False
            if req.resource_type in ("script","stylesheet","image","font") and parts.path.startswith(self.static_roots):
                try:
                    static=checked_path(path)==path and not parts.query and bool(re.fullmatch(
                        r"/[a-zA-Z0-9/_.@-]+\.(?:m?js|css|woff2?|png|jpe?g|svg|avif|ico|webp|gif)",parts.path,re.I))
                except ValueError:
                    pass
            if not denied and (not local or req.method not in ("GET","HEAD") or req.post_data_buffer is not None or (path not in paths and not static)):
                denied="등록 범위 밖 요청"
            if not denied and feature.get("omit_images") and req.resource_type=="image":
                denied="이 시나리오에서 이미지 생략"
            if not denied and self.sent>=self.limit:
                denied=self.stop="요청 예산 소진"
            if denied:
                if feature.get("audience","public")!="public" and path not in paths:
                    row["path"]="(미등록 경로)"
                row.update(state="blocked",note=denied)
                await route.abort()
                return
            await asyncio.sleep(max(0,1-(time.monotonic()-self.last)))
            self.last=time.monotonic()
            self.sent+=1
            row["dispatch_ms"] = elapsed_ms(feature)
            try:
                token = feature.get("session") if path in feature.get("session_paths", ()) else None
                status, head, data, sent=await asyncio.to_thread(exchange,self.origin,path,req.method,req.headers.get("accept","*/*"),token,
                    feature.get("audience")=="customer" and req.resource_type=="document")
                row["end_ms"] = elapsed_ms(feature)
                row.update(state="response",status=status,headers=head,request_headers=sent,bytes=len(data),
                           sha256=hashlib.sha256(data).hexdigest(),ms=round(row["end_ms"] - row["dispatch_ms"]))
                if status==429 or status>=500:
                    self.stop=f"HTTP {status} 수신"
                if 300<=status<400 and status!=304:
                    row["note"]="리디렉션을 따라가지 않음"
                deliver={k:v for k,v in head.items() if k!="content-length"}
                # Restrict browser-originated side effects; all actual HTTP uses exchange().
                deliver["content-security-policy"]=(deliver.get("content-security-policy","")+", " if deliver.get("content-security-policy") else "")+f"form-action {self.form_destination}; frame-src 'none'; object-src 'none'; worker-src 'none'"
                await route.fulfill(status=status,headers=deliver,body=data)
                if proof_event is not None and 200<=status<300:
                    proof_event.set()
            except (OSError, ValueError, http.client.HTTPException) as exc:
                self.stop="연결 또는 응답 처리 중단"
                row["end_ms"] = elapsed_ms(feature)
                row.update(state="failed",note=type(exc).__name__)
                await route.abort()


async def settle(page, browser_error):
    try:
        await page.wait_for_load_state("networkidle", timeout=60000)
    except browser_error:
        pass


def json_field_matches(value, kind):
    if kind == "integer":
        return type(value) is int
    if kind == "number":
        return type(value) is int or (type(value) is float and math.isfinite(value))
    return kind == "text" and isinstance(value, str) and bool(value.strip())


def check_json_list(raw, content_type, schema):
    """Check a previously received document. Export verdicts without names, values or body text."""
    mime = content_type.partition(";")[0].strip().lower()
    if mime != "application/json" and not (mime.startswith("application/") and mime.endswith("+json")):
        return {"state": "invalid", "reason": "응답의 콘텐츠 형식이 JSON이 아닙니다."}
    if len(raw) > JSON_CHECK_LIMIT:
        return {"state": "unavailable", "reason": "응답이 목록 본문 검증 한도(1 MiB)를 초과했습니다."}

    def reject_constant(_):
        raise ValueError("invalid JSON number")

    try:
        items = json.loads(raw, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return {"state": "invalid", "reason": "응답을 JSON으로 해석할 수 없습니다."}
    if not isinstance(items, list):
        return {"state": "invalid", "reason": "응답의 최상위 값이 목록이 아닙니다."}
    if not items:
        if schema["allow_empty"]:
            return {"state": "empty", "count": 0, "reason": "허용된 빈 JSON 목록을 확인했습니다."}
        return {"state": "invalid", "count": 0, "reason": "항목이 하나 이상 필요한 목록에 빈 배열이 반환됐습니다."}
    for item in items:
        if not isinstance(item, dict):
            return {"state": "invalid", "reason": "목록에 객체가 아닌 항목이 있습니다."}
        if not all(json_field_matches(item.get(name), kind) for name, kind in schema["fields"].items()):
            return {"state": "invalid", "reason": "목록 항목의 필수 필드 또는 값 형식이 일치하지 않습니다."}
    return {"state": "nonempty", "count": len(items), "reason": "모든 항목의 필수 필드와 값 형식을 확인했습니다."}


def expected_screen(feature):
    conditions = (("expect_title","페이지 제목 포함"), ("expect_url","최종 경로"), ("expect_heading","표시된 제목"),
                  ("expect_text","표시된 문구"), ("expect_excerpt","표시된 문구 일부"), ("expect_hidden","숨겨진 문구"))
    criteria = [name + " · " + feature[key] for key, name in conditions if key in feature]
    if "open_json_list" in feature:
        schema = feature["open_json_list"]
        criteria.append(("빈 목록 허용" if schema["allow_empty"] else "항목 1개 이상") + " · JSON 목록 필드 " + ", ".join(schema["fields"]))
    if feature.get("result_panel"):
        criteria.insert(0, "결과 영역 · " + feature["result_panel"]["caption"])
    if "result_list" in feature:
        criteria.append("목록의 데이터 행 또는 지정된 빈 상태 문구")
    if "expect_control" in feature:
        control=feature["expect_control"]
        criteria.append("표시된 요소 · "+control["role"]+" · "+control["name"])
    if "expect_option" in feature:
        criteria.append("선택 가능한 항목 · " + feature["expect_option"]["label"])
    criteria.extend("HTTP 2xx · " + path for path in feature.get("require_response",[]))
    return criteria


async def exercise(c, provider, model, port, limit, progress, *, get_form_path=None, public_document_targets=()):
    try:
        from playwright.async_api import async_playwright, Error as BrowserError
    except ImportError:
        raise RuntimeError("기능 실사용에는 requirements-web.txt 설치가 필요합니다.") from None
    gate=Gate(c["origin"],limit,c.get("static_roots", ()),get_form_path=get_form_path,
              public_document_targets=public_document_targets)
    remaining=c["features"].copy()
    sessions=feature_roles.prepared_sessions(c["origin"]) if any(f.get("audience") for f in remaining) else {}
    results=[]
    calls=0
    approved_labels={}
    for item in [*c.get("reference",[]), *remaining]:
        role=item.get("audience","customer" if item.get("state")=="로그인 필요" else "public")
        approved_labels.setdefault(role,set()).update(feature_inventory.normal(x) for x in item.get("labels",[]))
    ui_inventory = {"controls":{}, "truncated":False, "public_labels":approved_labels.get("public",set())}
    async with async_playwright() as pw:
        browser = None
        try:
            while remaining and not gate.stop:
                progress("다음 조회 기능 선택 중")
                try:
                    for attempt in range(2):
                        try:
                            # Open the explicitly configured home first so selection has real UI evidence.
                            if not results and any(f["id"]=="home" for f in remaining):
                                key = "home"
                            else:
                                if provider != "catalog":
                                    calls += 1
                                options = feature_inventory.model_options(remaining, ui_inventory)
                                key = await asyncio.to_thread(pick, provider, model, port, options, len(results))
                            break
                        except InvalidSelection:
                            if attempt:
                                raise
                except (OSError,ValueError,KeyError,IndexError,TypeError,http.client.HTTPException) as exc:
                    if isinstance(exc, HTTPError):
                        reason = f"HTTP {exc.code}"
                    elif isinstance(exc, (URLError, ConnectionError)):
                        reason = "모델 서버 연결 실패"
                    elif isinstance(exc, (InvalidSelection, chatgpt_qa.SubscriptionError)) or (provider == "openai" and not os.getenv("OPENAI_API_KEY")):
                        reason = str(exc)
                    else:
                        reason = type(exc).__name__
                    gate.stop = "모델 선택 실패 · " + reason
                    break
                if key == "":
                    gate.stop = "안전하게 실행할 조회 기능이 없어 중단했습니다."
                    break
                feature=next(f for f in remaining if f["id"]==key)
                remaining.remove(feature)
                progress(feature["name"]+" 실행 중")
                rows=[]
                result={"id":key,"name":feature["name"],"state":"미확인","rows":rows,"criteria":expected_screen(feature)}
                if "open_json_list" in feature:
                    result["json_list_check"] = {"state": "unavailable", "reason": "검증할 시작 화면의 성공 응답을 받지 못했습니다."}
                action = {"id":key, "action":"화면 열기", "business":set(feature.get("business", [])),
                          "_clock_origin_ns": time.monotonic_ns()}
                audience=feature.get("audience","public")
                token=sessions.get(audience)
                result["audience"]=audience
                result["actions"] = []
                result["phases"] = []
                results.append(result)
                if audience!="public" and not token:
                    result.update(state="로그인 필요",note="해당 역할의 준비된 로컬 세션 없음")
                    continue
                if browser is None:
                    chrome = shutil.which("google-chrome") or shutil.which("chromium")
                    if not chrome and not Path(pw.chromium.executable_path).exists():
                        progress("첫 실행용 Chromium 설치 중")
                        installer=await asyncio.create_subprocess_exec(sys.executable,"-m","playwright","install","chromium")
                        if await installer.wait():
                            raise RuntimeError("Chromium 설치 실패. 설치 로그를 확인하세요.")
                    browser=await pw.chromium.launch(executable_path=chrome or pw.chromium.executable_path,
                        args=["--proxy-server=http://127.0.0.1:9","--proxy-bypass-list=<-loopback>","--disable-quic",
                              "--force-webrtc-ip-handling-policy=disable_non_proxied_udp","--disable-background-networking"])
                action.update(omit_images=feature.get("omit_images",False),audience=audience,session=token,session_paths=set(feature.get("session_paths",[])))
                allowed_labels=None if audience=="public" else approved_labels.get(audience,set())
                paths=set(c.get("resources",[]))|set(feature.get("requests",[]))|{feature["open"]}
                ctx=await browser.new_context(service_workers="block",offline=True,accept_downloads=False)
                try:
                    await feature_roles.initialize_context(ctx,c["origin"],audience,token)
                    await ctx.route("**/*", lambda route: gate.handle(route,paths,rows,action))
                    await ctx.route_web_socket("**/*", lambda ws: ws.close())
                    page=await ctx.new_page()
                    page.set_default_timeout(8000)
                    start_phase(result,action,0,"화면 열기",[feature["open"], *feature.get("open_proof",[])])
                    response=await page.goto(c["origin"]+feature["open"],wait_until="domcontentloaded",timeout=120000)
                    if not response or not 200<=response.status<300:
                        raise ValueError("등록한 화면이 열리지 않았습니다.")
                    action["_window"]["operation_completed"] = True
                    result["actions"].append("화면 열기")
                    await await_phase_proof(action)
                    if schema := feature.get("open_json_list"):
                        try:
                            result["json_list_check"] = check_json_list(await response.body(), response.headers.get("content-type", ""), schema)
                        except BrowserError:
                            result["json_list_check"] = {"state": "unavailable", "reason": "브라우저에서 이미 수신한 목록 응답 본문을 읽을 수 없습니다."}
                        if result["json_list_check"]["state"] not in ("nonempty", "empty"):
                            raise ValueError(result["json_list_check"]["reason"])
                    if feature.get("click"):
                        await settle(page, BrowserError)
                    await feature_inventory.observe(page, ui_inventory, key, "화면 열기", allowed_labels, audience)
                    finish_phase(action)
                    for index,step in enumerate(feature.get("click",[]),1):
                        if gate.stop:
                            break
                        area = page.get_by_role(step["within"]) if step.get("within") else page
                        if "placeholder" in step:
                            control = area.get_by_placeholder(step["placeholder"], exact=True)
                        else:
                            control = area.get_by_role(step["role"], name=step.get("name") or None, exact=True)
                        if step.get("contains_text"):
                            control = control.filter(has_text=step["contains_text"])
                        if step.get("exact_descendant"):
                            control = control.filter(has=page.get_by_text(step["exact_descendant"], exact=True))
                        if step.get("optional") and not await control.is_visible():
                            continue
                        if await control.and_(page.get_by_role(step["role"], name=MUTATING_CONTROL)).count():
                            raise ValueError("상태 변경 동작은 실행할 수 없습니다.")
                        # Keep the name check bound to the action even if the DOM is replaced after inspection.
                        control = control.and_(page.get_by_role(step["role"], name=READ_ONLY_CONTROL_NAME))
                        if step.get("product_link"):
                            # Bind a single public product shown in the reviewed search result.
                            href = await control.get_attribute("href")
                            if not href or not re.fullmatch(r"/products/c[a-z0-9]{24}",href):
                                raise ValueError("상품 링크가 검토된 상세 경로와 다릅니다.")
                            paths.add(href)
                        kind = step.get("kind","click")
                        phase_name = step_caption(step)
                        targets=[href] if step.get("product_link") else []
                        start_phase(result,action,index,phase_name,[*targets,*step.get("proof",[])])
                        if kind == "fill":
                            await control.fill(step["value"])
                        elif kind == "select":
                            await control.select_option(label=step["value"])
                        elif kind == "enter":
                            await control.press("Enter")
                        else:
                            await control.click()
                        action["_window"]["operation_completed"] = True
                        result["actions"].append(action["action"])
                        feature_inventory.record_action(ui_inventory,step,key,action["action"],audience,allowed_labels)
                        if step.get("expect"):
                            await page.get_by_text(step["expect"], exact=True).first.wait_for(state="visible", timeout=25000)
                        if step.get("product_link"):
                            selected_url=c["origin"]+href
                            await page.wait_for_url(lambda url:url==selected_url,wait_until="domcontentloaded",timeout=30000)
                        await await_phase_proof(action)
                        await settle(page, BrowserError)
                        await feature_inventory.observe(page, ui_inventory, key, action["action"], allowed_labels, audience)
                        finish_phase(action)
                    if not gate.stop:
                        result_area = page
                        if panel := feature.get("result_panel"):
                            result_area = page.locator(panel["selector"]).filter(has=page.get_by_text(panel["caption"],exact=True))
                            await result_area.wait_for(state="visible")
                        if expected:=feature.get("expect_control"):
                            await result_area.get_by_role(expected["role"],name=expected["name"],exact=True).first.wait_for(state="visible",timeout=15000)
                        if "expect_text" in feature:
                            await result_area.get_by_text(feature["expect_text"],exact=True).first.wait_for(state="visible", timeout=30000)
                        if listing := feature.get("result_list"):
                            container=page.locator(listing["container"])
                            item=listing["item"]
                            if cells:=listing.get("min_cells"):
                                item+=f":has(> td:nth-child({cells}))"
                            populated=container.locator(item+":visible")
                            empty=container.get_by_text(listing["empty"],exact=True)
                            await populated.first.or_(empty).first.wait_for(state="visible",timeout=25000)
                            count=await populated.count()
                            result["list_result"]=f"표시된 항목 {count}건" if count else "빈 목록 표시"
                        if "expect_excerpt" in feature:
                            try:
                                await page.get_by_text(feature["expect_excerpt"], exact=False).first.wait_for(state="visible", timeout=8000)
                            except BrowserError:
                                raise ValueError(feature.get("missing_result", "기대했던 결과 문구가 표시되지 않았습니다.")) from None
                        if "expect_option" in feature:
                            option=feature["expect_option"]
                            select=page.get_by_role("combobox",name=option["name"],exact=True)
                            await select.wait_for(state="visible")
                            await select.get_by_role("option",name=option["label"],exact=True).wait_for(state="attached")
                        if "expect_hidden" in feature:
                            await result_area.get_by_text(feature["expect_hidden"], exact=True).first.wait_for(state="hidden")
                        if "expect_heading" in feature:
                            await page.get_by_role("heading", name=feature["expect_heading"], exact=True).first.wait_for(state="visible", timeout=30000)
                        if "expect_title" in feature:
                            await page.wait_for_function("(t) => document.title.toLowerCase().includes(t.toLowerCase())",
                                                         arg=feature["expect_title"], timeout=15000)
                        if "expect_url" in feature and page.url!=c["origin"]+feature["expect_url"]:
                            raise ValueError("화면 주소 불일치")
                        try:
                            await page.wait_for_load_state("networkidle",timeout=12000)
                        except BrowserError:
                            pass
                        await feature_inventory.observe(page, ui_inventory, key, "결과 화면", allowed_labels, audience)
                        received={r["path"] for r in rows if r.get("state")=="response" and 200<=r["status"]<300}
                        if not set(feature.get("require_response",[])).issubset(received):
                            raise ValueError("등록한 조회 요청의 성공 응답을 확인하지 못했습니다.")
                        result["state"]="화면 확인" if not gate.stop else "중단"
                except (BrowserError,ValueError) as exc:
                    result["note"]=str(exc).splitlines()[0][:160]
                finally:
                    finish_phase(action)
                    # Finish admitted requests before closing this feature's isolated context.
                    await ctx.unroute_all(behavior="wait")
                    await ctx.close()
                    if not evaluate_proof(result) and result["state"]=="화면 확인":
                        result.update(state="미확인",note="해당 동작에서 요구한 GET 성공 응답을 확인하지 못했습니다.")
                if gate.stop:
                    result["state"]="중단"
            results.extend({"id":f["id"],"name":f["name"],"state":"미실행","rows":[]} for f in remaining)
        finally:
            if browser is not None:
                await browser.close()
    metadata = {"reasoning_effort": chatgpt_qa.EFFORT, "auth": "ChatGPT 구독"} if provider == "chatgpt" else {}
    inventory = feature_inventory.reconcile(c, results, ui_inventory)
    if not gate.stop and provider != "catalog" and inventory["unmatched"]:
        await asyncio.to_thread(feature_inventory.group_controls, inventory, provider, model, port, model_json)
    return apply_activity_labels({**metadata, "inventory":inventory, "name":c.get("name", c["origin"]), "provider":provider,"model":model if provider!="catalog" else "등록 순서","calls":calls,
            "stop":gate.stop,"sent":gate.sent,"features":results,"origin":c["origin"]}, c)


def run(catalog_file, output, provider="chatgpt", port=8731, model=None, limit=None, progress=print):
    if provider not in ("chatgpt", "local", "openai", "catalog") or not 1 <= port <= 65535:
        raise ValueError("모델 공급자와 포트를 확인하세요.")
    from local_run import run as build_report
    from tempfile import TemporaryDirectory
    c=catalog(catalog_file)
    if limit is None:
        limit=c.get("request_limit",160)
    if type(limit) is not int or not 1<=limit<=300:
        raise ValueError("요청 예산은 1~300입니다.")
    if provider == "chatgpt":
        if model and model != chatgpt_qa.MODEL:
            raise ValueError("구독 모드 모델은 gpt-6.2-sol입니다.")
        model = chatgpt_qa.MODEL
    model=model or (os.getenv("OPENAI_MODEL","gpt-4.1-mini") if provider=="openai" else os.getenv("LOCAL_AI_MODEL",MODEL))
    data=asyncio.run(exercise(c,provider,model,port,limit,progress))
    entries=[{"request":{"url":c["origin"]+row["path"]},"response":{"status":row["status"]}}
             for f in data["features"] for row in f["rows"] if row.get("state")=="response"]
    output=Path(output).resolve()
    output.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(prefix=".feature-",dir=output) as tmp:
        stage=Path(tmp)
        har=stage/"traffic.har"
        har.write_text(json.dumps({"log":{"entries":entries}}))
        generated=build_report(har,stage/"reports")
        runs=read_dashboard(generated)
        runs[0]["featureWalk"]=data
        runs[0]["scope"]=[urlsplit(c["origin"]).hostname]
        write_dashboard(generated,runs)
        dest=output/("features-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ-")+uuid4().hex[:8])
        generated.parent.rename(dest)
    return dest/"dashboard.html"


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog",type=Path)
    p.add_argument("--output",type=Path,default=Path.home()/"PassiveScanReports")
    p.add_argument("--provider",choices=("chatgpt","local","openai","catalog"),default="chatgpt")
    p.add_argument("--model")
    p.add_argument("--port",type=int,default=8731)
    p.add_argument("--limit",type=int,help="앱의 등록된 요청 예산을 재지정합니다 (1~300).")
    a=p.parse_args()
    report=run(a.catalog,a.output,a.provider,a.port,a.model,a.limit)
    print(report)
