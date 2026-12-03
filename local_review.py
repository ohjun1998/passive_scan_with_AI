"""Generate an offline review inbox from a completed Passive Scan HTML report or v8.0.1 workbook."""
import argparse
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
import hashlib
from html import escape
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from zipfile import BadZipFile

from openpyxl import load_workbook
from report_privacy import ShareRedactor

CHANGES = "🔄 Status Changes"
REVIEWS = "📝 Review Queue"
SECRETS = "🔐 Secrets (검토)"
MODEL = "halogen-qwen3.8-flash-next"
PROMPT = """두 번의 HTTP 관측을 비교할 때 필요한 기존 근거를 선택한다.
응답은 {"checks":["..."]} JSON 한 개다. 다음 코드 중 최대 2개를 골라라.
account: 요청 계정과 세션의 비교 가능성. content: 응답 본문과 화면의 일치 여부.
collection: 수집 모드와 오류 기록. decision: 기존 판정 메모의 근거.
확인되지 않은 사실을 추가하지 않는다."""
CHECKS = {"account": "두 실행에 사용한 계정과 세션 조건을 대조하세요.",
          "content": "두 실행에서 저장한 응답 본문이 같은 기능의 화면인지 확인하세요.",
          "collection": "수집 모드와 오류 기록에서 두 관측을 비교할 수 있는지 확인하세요.",
          "decision": "기존 검토 메모의 판단 근거가 이번 관측에도 해당하는지 확인하세요."}
REVIEW_STATES = {"unreviewed", "investigating", "reported", "false_positive"}
HTTP = re.compile(r"[1-5][0-9]{2}")
OBJECT_ID = re.compile(r"(?:[0-9]+|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})")
SECTIONS = ("기존 검토 기록이 있는 변경", "그 밖의 상태 변경", "처음 관측", "판단 근거 부족")


@dataclass
class Item:
    url: str
    before: str
    after: str
    state: str
    owner: str
    note: str
    refs: list
    category: str
    new: bool


def rows(sheet, start, width):
    for number, cells in enumerate(sheet.iter_rows(min_row=start, max_col=width, values_only=True), start):
        values = tuple("" if value is None else str(value) for value in cells)
        if any(values):
            yield number, values


def read_report(path):
    with closing(load_workbook(path, read_only=True, data_only=True)) as wb:
        return read_workbook(wb)


def read_workbook(wb):
    if any(name not in wb for name in (CHANGES, REVIEWS)):
        raise ValueError("v8.0.1 보고서의 Status Changes 또는 Review Queue 시트가 없습니다.")
    reviews = {url: (state, owner, note, f"{REVIEWS} · {n}행")
               for n, (url, state, owner, note) in rows(wb[REVIEWS], 2, 4)}
    items = {}
    for n, (url, before, after) in rows(wb[CHANGES], 2, 3):
        items[url] = Item(url, before, after, "", "", "", [f"{CHANGES} · {n}행"], "", False)
    for sheet in wb:
        head = next(sheet.iter_rows(min_row=2, max_row=2, max_col=5, values_only=True), ())
        if len(head) < 5 or head[3:5] != ("🎯 타겟 절대 경로 (URL)", "🔥 신규여부"):
            continue
        for n, (_, category, status, url, marker) in rows(sheet, 3, 5):
            first_observation = marker.startswith("기준선") or marker == "최초 관측"
            is_new = marker == "🆕 NEW"
            saved = reviews.get(url)
            has_note = saved and (saved[0] not in ("", "unreviewed") or saved[1] or saved[2])
            if not url or (url not in items and not (first_observation or is_new or has_note)):
                continue
            ref = f"{sheet.title} · {n}행"
            if url not in items:
                items[url] = Item(url, "", status, "", "", "", [], category, is_new)
            items[url].category = category
            items[url].refs.append(ref)
    for item in items.values():
        if item.url in reviews:
            item.state, item.owner, item.note, ref = reviews[item.url]
            item.refs.append(ref)
        else:
            item.state = "기록 없음"
    secrets = defaultdict(list)
    if SECRETS in wb:
        for n, (result, source, detector, status) in rows(wb[SECRETS], 2, 4):
            secrets[(source, detector, status)].append((n, result))
    return list(items.values()), secrets


def group_items(items):
    groups = defaultdict(list)
    for item in items:
        try:
            url = urlsplit(item.url)
            if not url.hostname or url.scheme not in ("http", "https"):
                raise ValueError("URL")
            # Only generalize a terminal object ID. Keep API versions and parent IDs distinct.
            parts = url.path.split("/")
            if OBJECT_ID.fullmatch(parts[-1]):
                parts[-1] = "{ID}"
            label = f"{url.scheme}://{url.netloc}{'/'.join(parts)}"
            qualifiers = (url.query, url.fragment)
        except ValueError:
            label, qualifiers = item.url, ("", "")
        if not HTTP.fullmatch(item.after) or (not item.new and not HTTP.fullmatch(item.before)):
            section = SECTIONS[3]
        elif item.new:
            section = SECTIONS[2]
        elif item.state in REVIEW_STATES - {"unreviewed"}:
            section = SECTIONS[0]
        else:
            section = SECTIONS[1]
        key = (section, label, qualifiers, item.category, item.before, item.after,
               item.state, item.owner, item.note, item.new)
        groups[key].append(item)
    return groups


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def model_checks(facts, port):
    body = {"model": MODEL, "temperature": 0, "max_tokens": 160,
            "messages": [{"role": "system", "content": PROMPT},
                         {"role": "user", "content": json.dumps(facts)}]}
    request = Request(f"http://127.0.0.1:{port}/v1/chat/completions",
                      data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with build_opener(ProxyHandler({}), NoRedirect()).open(request, timeout=35) as reply:
        raw = reply.read(32769)
    if len(raw) > 32768:
        raise ValueError("모델 응답 크기 초과")
    result = json.loads(json.loads(raw)["choices"][0]["message"]["content"])
    codes = result["checks"]
    if not isinstance(codes, list) or not 1 <= len(codes) <= 2 or not all(
            isinstance(code, str) and code in CHECKS for code in codes):
        raise ValueError("모델 응답 형식 오류")
    return list(dict.fromkeys(codes))


def annotate(groups, db, port):
    db.execute("CREATE TABLE IF NOT EXISTS explanations (key TEXT PRIMARY KEY, codes TEXT NOT NULL)")
    suggestions = {}
    calls = 0
    available = True
    for key, entries in groups.items():
        item = entries[0]
        if item.new or not item.before:
            continue
        def safe_status(value):
            return value if HTTP.fullmatch(value) or value in {"ProbeError", "NotProbed"} else "unknown"
        facts = {"before": safe_status(item.before), "after": safe_status(item.after),
                 "review": item.state if item.state in REVIEW_STATES else "unknown"}
        digest = hashlib.sha256(json.dumps([MODEL, PROMPT, port, facts]).encode()).hexdigest()
        row = db.execute("SELECT codes FROM explanations WHERE key=?", (digest,)).fetchone()
        if row:
            suggestions[key] = json.loads(row[0])
        elif available:
            try:
                calls += 1
                codes = model_checks(facts, port)
            except (OSError, HTTPException, ValueError, KeyError, IndexError, TypeError) as exc:
                print(f"Halogen 응답을 사용할 수 없어 규칙 기반 검토를 계속합니다 ({type(exc).__name__}).", file=sys.stderr)
                available = False
                continue
            with db:
                db.execute("INSERT OR REPLACE INTO explanations VALUES (?,?)", (digest, json.dumps(codes)))
            suggestions[key] = codes
    return suggestions, calls


def render(path, groups, secrets, suggestions, calls):
    redactor = ShareRedactor()

    def html_text(value):
        return escape(redactor.redact_text(str(value)), quote=True)

    out = ["""<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>로컬 검토함</title><style>
*{box-sizing:border-box}body{background:#f5f7fa;color:#182b40;margin:0;font:16px/1.6 system-ui,sans-serif}main{max-width:1040px;margin:auto;padding:26px 18px 60px}header,details{background:white;border:1px solid #d2dce5;border-radius:8px;padding:14px 18px;margin:9px 0}h1,h2{line-height:1.3}h1{margin:0}h2{margin-top:32px}p{margin:6px 0}summary{cursor:pointer;font-weight:650}article{border-top:1px solid #dde4ea;padding:10px 0}small{color:#36566b}summary,p,small{overflow-wrap:anywhere}ul{padding-left:20px}</style><main><header><h1>로컬 검토함</h1>"""]
    count = sum(len(items) for items in groups.values())
    out.append(f"<p>{html_text(path.name)} · 대상 URL {count}개 · {len(groups)}묶음</p>"
               f"<small>로컬 AI 안내 {len(suggestions)}묶음 · 이번 모델 호출 시도 {calls}회</small></header>")
    for section in SECTIONS:
        selected = sorted((k for k in groups if k[0] == section), key=lambda k: (-len(groups[k]), k))
        out.append(f"<h2>{section} · {len(selected)}묶음</h2>")
        if not selected:
            out.append("<p>해당 항목이 없습니다.</p>")
        for key in selected:
            items = groups[key]
            first = items[0]
            if first.new:
                change = "신규 관측 · " + first.after
            elif first.before:
                change = f"{first.before} → {first.after}"
            else:
                change = "이전 상태 기록 없음 · 현재 " + (first.after or "상태 미기록")
            out.append(f"<details><summary>{html_text(key[1])} · {html_text(change)} · {len(items)}건</summary>"
                       '<label><input type="checkbox"> 인계에 포함</label>'
                       f'<p class="evidence">기능 분류 {html_text(first.category or "미분류")} · 검토 상태 {html_text(first.state)}</p>')
            if key in suggestions:
                out.append('<p class="evidence"><b>로컬 AI 검토 제안</b> ' + " ".join(CHECKS[c] for c in suggestions[key]) + "</p>")
            if section == SECTIONS[3]:
                out.append("<p>NotProbed는 이 URL의 응답 결과가 보고서에 없음을 뜻합니다. "
                           "ProbeError는 검사 결과에 유효한 HTTP 상태 코드가 없음을 뜻합니다.</p>")
            for item in items:
                out.append(f"<article><p>{html_text(item.url)}</p><small class='evidence'>{html_text(' / '.join(item.refs))}</small>")
                if item.owner or item.note:
                    out.append(f"<p class='evidence'>담당자 {html_text(item.owner or '미지정')} · 메모 {html_text(item.note or '없음')}</p>")
                out.append("</article>")
            out.append("</details>")
    out.append(f"<h2>Secret 탐지 기록 · {len(secrets)}묶음</h2>")
    if not secrets:
        out.append("<p>표시할 기록이 없습니다.</p>")
    for (source, detector, status), refs in sorted(secrets.items()):
        out.append(f"<details><summary>{html_text(detector)} · {html_text(status)} · {len(refs)}건</summary>"
                   f"<p>{html_text(source)}</p><ul>")
        out.extend(f"<li>{html_text(result)} · {SECRETS} {n}행</li>" for n, result in refs)
        out.append("</ul></details>")
    out.append(r"""<section><h2>인계 초안</h2><button type="button" id="draft">선택한 묶음으로 초안 만들기</button>
<p><textarea aria-label="인계 초안" rows="8" style="width:100%;box-sizing:border-box" readonly></textarea></p></section>
<script>
document.getElementById("draft").addEventListener("click", () => {
    const selected = Array.from(document.querySelectorAll("details input:checked"));
    const lines = selected.map(box => {
        const group = box.closest("details");
        const notes = Array.from(group.querySelectorAll(".evidence"), el => el.textContent);
        return [group.querySelector("summary").textContent, ...notes].join("\n");
    });
    document.querySelector("textarea").value = lines.join("\n\n") || "먼저 묶음을 펼쳐 인계할 항목을 선택하세요.";
});
</script></main></html>""")
    return "".join(out)


def build_review(path, *, no_ai=False, port=8731):
    output = path.with_name(path.stem + "_review.html")
    temp = None
    try:
        runs = None
        if path.suffix.lower() == ".html":
            from report_dashboard import read_dashboard, write_dashboard
            runs = read_dashboard(path)
            items = [Item(**record) for record in runs[0]["items"]]
        else:
            items, secrets = read_report(path)
        groups = group_items(items)
        suggestions, calls = {}, 0
        if not no_ai and any(item.before and not item.new for item in items):
            cache = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache") / "passive_scan_with_AI"
            cache.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(cache / "review.sqlite3")) as db:
                suggestions, calls = annotate(groups, db, port)
        if runs is not None:
            runs[0].update(reviewed=True, model_calls=calls, suggestions={
                item.url: [CHECKS[code] for code in suggestions[key]]
                for key in suggestions for item in groups[key]
            })
            write_dashboard(output, runs)
        else:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
                temp = Path(stream.name)
                stream.write(render(path, groups, secrets, suggestions, calls))
            temp.replace(output)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path, nargs="?")
    parser.add_argument("--no-ai", action="store_true")
    parser.add_argument("--port", type=int, default=8731, choices=range(1, 65536), metavar="PORT")
    args = parser.parse_args(argv)
    path = args.report
    if path is None:
        try:
            import tkinter as tk
            from tkinter.filedialog import askopenfilename
        except ImportError:
            parser.exit(2, "파일 선택기를 사용하려면 python3-tk를 설치하거나 보고서 경로를 지정하세요.\n")
        try:
            root = tk.Tk()
            root.withdraw()
            choice = askopenfilename(title="Passive Scan 보고서 선택", filetypes=[("Passive Scan", "*.html *.xlsx")])
            root.destroy()
        except tk.TclError:
            parser.exit(2, "화면이 없습니다. 인자로 보고서 경로를 지정하세요.\n")
        if not choice:
            return
        path = Path(choice)
    if path.suffix.lower() not in {".xlsx", ".html"}:
        parser.error("HTML 또는 Excel 보고서를 선택하세요.")
    try:
        output = build_review(path, no_ai=args.no_ai, port=args.port)
    except (OSError, sqlite3.Error, BadZipFile, ValueError) as exc:
        parser.exit(2, f"검토함 생성 실패: {exc}\n")
    print(output)


if __name__ == "__main__":
    main()
