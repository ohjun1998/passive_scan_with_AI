"""Summarize the HTML in an existing Katana JSONL stream without issuing requests."""
import argparse
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import unquote, urljoin, urlsplit

from domain_scope import domain_name
from feature_inventory import UI_WORDS, normal


MAX_PAGES = 200
MAX_CONTROLS = 80
MAX_OBSERVATIONS = 10000
MAX_HTML = 512 * 1024
MAX_HEADING_TEXT = 128
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
HIDDEN = {"script", "style", "template", "noscript", "head"}
LABEL_WORDS = set(UI_WORDS) | set("""
    approval approvals inbox outbox approve reject pending document documents archive catalogue catalog
    product products book books library read open close go back next previous more show hide expand
    collapse sort apply reset articles article post posts board boards notice notices login logout
    delete remove edit save create add update publish cancel confirm submit send purchase checkout
    cart basket add to sign in out log register change detail settings info about contact support
    profile settings employee employees list search news welcome dashboard home tasks request requests
    orders read only all my help contact page pages team projects project files file view download
    menu navigation main detail details results content readmore results actions filters find
    결재 결재함 받은 보낸 문서함 문서 기안함 대기 완료 반려 승인 거절 상신 업무 현황 결재목록
    상품 상품목록 상세 상세보기 상품상세 검색 검색결과 결과 도서 도서검색 도서목록 서점
    도서관 게시판 공지사항 게시글 글 공지 목록조회 열기 닫기 접기 펼치기 펼쳐보기 더보기
    삭제 삭제하기 수정 수정하기 작성 작성하기 등록 저장 취소 확인 보내기 발송 제출 추가
    담기 장바구니 구매하기 주문하기 결제하기 로그아웃 로그인 회원가입 비밀번호 변경 초기화
    계정관리 메뉴 다음 이전 페이지 처음 마지막 이동 자료실 새로고침 도움 새 글 홈 통계
    데이터 파일 사용자 정보 관리 인사 조직 부서 그룹 프로젝트 검색하기 상세조회 읽기
    출발 도착 항공권 예약 일정 객실 호텔 여행 신청 처리 결과조회 환불하기 열람 상태
    filters actions action navigation 검색창 검색어 이름 정렬 조건 상세정보 방문 예약조회
""".split())
ROUTE_WORDS = LABEL_WORDS | set("api index html htm asp aspx jsp php v1 v2 v3 public app admin web user users articles products catalogue catalog".split())
SENSITIVE_PARENT = re.compile(r"^(?:reset|verify|token|tokens|invite|key|auth|session|secret|users?|people|customers?|members?|contacts?)$", re.I)
STATIC_PART = re.compile(r"[a-z]{2,25}(?:[-_.][a-z]{1,16}){0,3}\Z")
PRIVATE_LABEL = re.compile(r"@|://|\d{3,}|[A-Za-z0-9_=-]{24,}|(?:secret|password|token|인증번호)\s*[:=]", re.I)
READ_LABEL = re.compile(r"(?:내역|목록|조회|조회하기|대기함|현황|이력|상태|보기)\s*$|^(?:view|list|show)\b", re.I)
HIDDEN_STYLE = re.compile(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important\s*)?(?:;|$)", re.I)
MUTATION = re.compile(
    r"삭제|수정|작성|저장|등록|취소|반려|승인|상신|거절|로그아웃|탈퇴|보내기|발송|제출|구매하기|결제하기|주문하기|"
    r"담기|초기화|변경|추가|신청하기|환불하기|송금|"
    r"\b(?:delete|remove|edit|save|create|update|write|publish|submit|approve|reject|revoke|"
    r"purchase|checkout|unsubscribe|logout|sign out|log out|cancel|send|reset|add)\b", re.I,
)


def scoped_url(value, hosts):
    if not isinstance(value, str) or len(value) > 8192 or "\\" in value or any(c.isspace() or ord(c) < 32 for c in value):
        return None
    try:
        parts = urlsplit(value)
        host = domain_name(parts.hostname or "")
        if host not in hosts or parts.scheme not in {"https", "http"} or parts.username is not None:
            return None
        origin = parts.scheme + "://" + host
        if parts.port not in (None, 443 if parts.scheme == "https" else 80):
            origin += ":" + str(parts.port)
        return origin, parts.path or "/", parts.query
    except (UnicodeError, ValueError):
        return None


def view_url(parts):
    origin, path, _ = parts
    # Unknown path segments can contain names or credentials even if short and alphabetic.
    visible = []
    previous = ""
    for part in path.split("/")[:16]:
        known = all(token.casefold() in ROUTE_WORDS for token in re.split(r"[-_.]", part))
        # Keep unfamiliar route names such as /timetables; mask identifiers, token-like
        # segments and the value following user, reset and credential paths.
        public = not part or (not SENSITIVE_PARENT.fullmatch(previous) and (known or STATIC_PART.fullmatch(part)))
        visible.append(part if public else "{…}")
        previous = part
    if path.count("/") > 15:
        visible.append("{…}")
    return origin + "/".join(visible)


def key(parts):
    # Query values distinguish actual requests in memory. Never serialize them or their hashes.
    origin, path, query = parts
    return sha256((origin + path + ("?" + query if query else "")).encode("utf-8", "surrogatepass")).digest()


def safe_label(value, explicit=False, in_record=False):
    label = " ".join(value.split())
    words = normal(label).split()
    if not 0 < len(label) <= 64 or PRIVATE_LABEL.search(label) or not re.fullmatch(r"[\w가-힣][\w가-힣 .·()/+&-]*", label):
        return ""
    if all(word in LABEL_WORDS for word in words):
        return label
    # A row/card caption can be someone's name or the title of a private record.
    # Explicit accessibility labels and other short UI captions may use new vocabulary.
    if in_record and not explicit:
        return ""
    if re.fullmatch(r"[A-Z][a-z]+ [A-Z][a-z]+", label) and not explicit and not any(w in LABEL_WORDS for w in words):
        return ""
    return label


class MarkupLimit(Exception):
    pass


class Controls(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack = []
        self.items = []
        self.base_href = None
        self.names = {}
        self.heading = None
        self.truncated = False

    def handle_starttag(self, tag, pairs):
        if len(self.stack) >= 128:
            raise MarkupLimit
        attrs = dict((k, v or "") for k, v in pairs)
        if tag == "base" and self.base_href is None and "href" in attrs:
            self.base_href = attrs["href"]
        _, hidden, active, name_ref, record, form_method, menu, heading = (
            self.stack[-1] if self.stack else (None, False, None, "", False, "", "", False)
        )
        hidden = (hidden or tag in HIDDEN or "hidden" in attrs
                  or "inert" in attrs or attrs.get("aria-hidden", "").lower() == "true"
                  or (tag == "input" and attrs.get("type", "").lower() == "hidden")
                  or HIDDEN_STYLE.search(attrs.get("style", "")))
        kind = ""
        if (tag == "a" and "href" in attrs) or attrs.get("role") == "link":
            kind = "link"
        elif tag == "form":
            kind = "form"
        elif tag in {"button", "summary"} or attrs.get("role") == "button":
            kind = "button"
        elif tag in {"select", "textarea", "input"} and attrs.get("type", "").lower() != "hidden":
            kind = "control"

        record = record or tag in {"tr", "article", "option", "dd"}
        if not hidden and not record:
            if tag == "h1" and self.heading is None:
                self.heading = ""
                heading = True
            if tag == "nav" or attrs.get("role") in {"navigation", "menu", "menubar"}:
                menu = safe_label(attrs.get("aria-label", ""), in_record=True) or menu
        if tag == "form":
            form_method = attrs.get("method", "get").lower()
        identifier = attrs.get("for") if tag == "label" else attrs.get("id")
        if identifier and len(identifier) <= 120 and len(self.names) < 600:
            name_ref = ("label:" if tag == "label" else "id:") + identifier
            self.names.setdefault(name_ref, "")
        if kind and not hidden:
            active = None
            if len(self.items) >= MAX_CONTROLS:
                self.truncated = True
            else:
                hint = attrs.get("aria-label") or attrs.get("title") or attrs.get("placeholder", "")
                if tag == "input" and attrs.get("type", "").lower() in {"submit", "button", "reset"}:
                    hint = hint or attrs.get("value", "")
                    kind = "button"
                ref = attrs.get("href", "") if kind == "link" else attrs.get("action", "") if tag == "form" else ""
                submits = (tag == "button" and attrs.get("type", "submit").lower() == "submit") or (
                    tag == "input" and attrs.get("type", "").lower() in {"submit", "image"})
                method = form_method if tag == "form" else ""
                if submits:
                    method = attrs.get("formmethod", form_method).lower()
                    if "form" in attrs and not method:
                        method = "unknown"
                active = {"kind": kind, "ref": ref, "hint": hint[:256], "text": "", "record": record,
                          "ids": attrs.get("aria-labelledby", "").split()[:8], "id": attrs.get("id", ""),
                          "form_method": method, "menu": menu,
                          "scripted": tag != "a" or "onclick" in attrs or "download" in attrs
                          or attrs.get("role", "link") != "link"}
                self.items.append(active)
        if not hidden and active and tag == "img":
            self.add_text(active, attrs.get("alt", ""))
        if tag not in VOID:
            self.stack.append((tag, hidden, active, name_ref, record, form_method, menu, heading))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    @staticmethod
    def add_text(item, text):
        if len(item["text"]) < 160:
            item["text"] += text[:160-len(item["text"])]

    def handle_data(self, data):
        if self.stack:
            tag, hidden, active, name_ref, record, _, _, heading = self.stack[-1]
            if name_ref and tag not in HIDDEN and len(self.names[name_ref]) < 128:
                self.names[name_ref] += data[:128-len(self.names[name_ref])]
            if active and not hidden and active["kind"] in {"link", "button"}:
                self.add_text(active, data)
            if heading and not hidden and not record and len(self.heading) <= MAX_HEADING_TEXT:
                self.heading += data[:MAX_HEADING_TEXT + 1 - len(self.heading)]


def page_features(body, url, page_parts, hosts, truncated):
    parser = Controls()
    try:
        parser.feed(body[:MAX_HTML])
        parser.close()
    except MarkupLimit:
        parser.truncated = True
    try:
        base = urljoin(url, parser.base_href) if parser.base_href else url
    except ValueError:
        base = ""
    items = []
    for control in parser.items:
        named_by = " ".join(parser.names.get("id:" + value, "") for value in control["ids"]).strip()
        hint = named_by or control["hint"] or parser.names.get("label:" + control["id"], "")
        original = (hint or control["text"]).strip()
        label = safe_label(original, explicit=bool(hint), in_record=control["record"])
        ref = control["ref"]
        target = None
        if ref and not ref.startswith("#") and base:
            try:
                target = scoped_url(urljoin(base, ref), hosts)
            except ValueError:
                pass
            if target and target[0] != page_parts[0]:
                target = None
        destination_words = re.sub(r"[-_/?.&=]", " ", unquote(ref))[:2048]
        if MUTATION.search(destination_words) or (MUTATION.search(original) and not READ_LABEL.search(original)):
            state = "state_change"
        elif control["form_method"] not in {"", "get"} or not label or (control["kind"] == "link" and not target):
            state = "unknown"
        else:
            state = "candidate"
        item = {"kind": control["kind"], "label": label or "이름 미확인", "target": view_url(target) if target else "", "state": state}
        if control["menu"]:
            item["menu"] = control["menu"]
        if state != "state_change" and control["kind"] == "link" and target and not control["scripted"] and key(target) != key(page_parts):
            item["_target"] = key(target)
        items.append(item)
    truncated["featuresTruncated"] |= parser.truncated
    truncated["bodiesTruncated"] |= len(body) > MAX_HTML
    heading = parser.heading or ""
    menu = safe_label(heading, in_record=True) if len(heading) <= MAX_HEADING_TEXT else ""
    return items, menu


def consume(stream, hosts, emit_url):
    pages = {}
    exchanges = {}
    limits = dict.fromkeys(("pagesTruncated", "featuresTruncated", "observationsTruncated", "bodiesTruncated"), False)
    limits["malformedRecords"] = 0
    for line in stream:
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError, RecursionError):
            limits["malformedRecords"] += 1
            continue
        request = row.get("request") if isinstance(row, dict) else None
        if not isinstance(request, dict):
            limits["malformedRecords"] += 1
            continue
        endpoint = request.get("endpoint")
        if not isinstance(endpoint, str) or not endpoint or re.search(r"[\x00\r\n\ud800-\udfff]", endpoint):
            limits["malformedRecords"] += 1
            continue
        # Mirrors Katana's non-verbose screen output for the existing URL consumers.
        emit_url(endpoint)
        parts = scoped_url(endpoint, hosts)
        response = row.get("response")
        if not parts or request.get("method") != "GET" or not isinstance(response, dict) or row.get("error"):
            continue
        status = response.get("status_code")
        if type(status) is not int or not 100 <= status <= 599:
            continue
        page_key = key(parts)
        source = scoped_url(request.get("source"), hosts)
        if source and source[0] == parts[0] and request.get("tag") == "a" and request.get("attribute") == "href":
            pair = (key(source), page_key)
            if pair in exchanges:
                if exchanges[pair] != status:
                    exchanges[pair] = None  # Differing responses cannot be represented by one status.
            elif len(exchanges) < MAX_OBSERVATIONS:
                exchanges[pair] = status
            else:
                limits["observationsTruncated"] = True
        headers = response.get("headers") or {}
        mime = next((v for k, v in headers.items() if k.lower().replace("_", "-") == "content-type"), "") if isinstance(headers, dict) else ""
        body = response.get("body")
        if not isinstance(mime, str) or mime.split(";")[0].strip().lower() not in {"text/html", "application/xhtml+xml"}:
            continue
        if not (200 <= status < 300 and isinstance(body, str) and body and page_key not in pages):
            continue
        if len(pages) >= MAX_PAGES:
            limits["pagesTruncated"] = True
            continue
        try:
            features, menu = page_features(body, endpoint, parts, hosts, limits)
        except (AssertionError, ValueError, RecursionError):
            limits["malformedRecords"] += 1
            continue
        page = {"url": view_url(parts), "method": "GET", "status": status, "features": features}
        if menu:
            page["menu"] = menu
        pages[page_key] = page
    for source, page in pages.items():
        for feature in page["features"]:
            target = feature.pop("_target", None)
            status = exchanges.get((source, target))
            if status is not None:
                feature.update(state="observed", observed={"method": "GET", "status": status})
    return {"version": 1, "pages": list(pages.values()), "limitations": limits}


def main():
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--scope", type=Path, required=True)
    options.add_argument("--output", type=Path, required=True)
    args = options.parse_args()
    hosts = set()
    for line in args.scope.read_text(encoding="utf-8").splitlines():
        try:
            hosts.add(domain_name(line))
        except ValueError:
            continue
    inventory = consume(sys.stdin.buffer, hosts, print)
    with NamedTemporaryFile("w", dir=args.output.parent, encoding="utf-8", delete=False) as temp:
        json.dump(inventory, temp, ensure_ascii=False, separators=(",", ":"))
    Path(temp.name).replace(args.output)


if __name__ == "__main__":
    main()
