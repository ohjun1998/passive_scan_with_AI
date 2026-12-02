"""Open the finished local report and compare its displayed packets with the capture audit."""
from collections import Counter
from pathlib import Path
import shutil
import sys
from urllib.parse import unquote

from playwright.sync_api import expect, sync_playwright

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bookshop_audit import audit_bookshop
from report_dashboard import read_dashboard


def expand(details):
    if not details.evaluate("node => node.open"):
        details.locator(":scope > summary").click()


def verify_phase(page, phase, captured_rows):
    panel = page.locator(f"#evidence-0-search-and-open-{phase['index']}")
    group = page.locator(".activity-group").filter(has=panel)
    action = group.locator(".activity-action").filter(has=panel)
    expect(group.locator(":scope > summary")).to_contain_text(phase["activity"])
    expand(group)
    caption = action.locator(":scope > summary")
    expect(caption).to_contain_text(phase["action"])
    rows = phase["rows"]
    responses = sum(row["state"] == "response" for row in rows)
    expect(caption).to_contain_text(f"응답 {responses}건")
    expand(action)
    if not rows:
        expect(panel.locator(".no-exchanges")).to_be_visible()

    displayed = panel.locator(".exchange").evaluate_all("""nodes => nodes.map(node =>
        [node.dataset.packetId, node.closest('[data-packet-kind]')?.dataset.packetKind])""")
    classified = Counter((row["id"], row["category"]) for row in rows)
    observed = Counter((row_id, "other" if kind in ("background", "related") else kind)
                       for row_id, kind in displayed)
    if classified != observed:
        raise AssertionError(f"{phase['action']} 패킷 분류 차이: 예상 {classified}, 화면 {observed}")

    for bucket in panel.locator("details[data-packet-kind]").all():
        expand(bucket)
    for row in rows:
        packet = panel.locator(f'.exchange[data-packet-id="{row["id"]}"]')
        summary = packet.locator(":scope > summary")
        expect(summary).to_be_visible()
        if row["path"].startswith("/"):
            expect(summary).to_contain_text(f'{row["method"]} {unquote(row["path"])}')
        if row["state"] == "response":
            expect(summary).to_contain_text(f'HTTP {row["status"]}')
        if row["category"] == "core":
            expand(packet)
            for heading in ("요청", "응답"):
                expect(packet.get_by_role("heading", name=heading, exact=True)).to_be_visible()
            request, response = packet.locator("pre").all()
            expect(request).to_contain_text(f'{row["method"]} {row["path"]}')
            expect(response).to_contain_text(f'HTTP {row["status"]}')
            recorded = captured_rows[row["id"]]
            for headers, visible in ((recorded.get("request_headers", {}), request),
                                     (recorded.get("headers", {}), response)):
                if headers:
                    expect(visible).to_contain_text(next(iter(headers)) + ":")


def verify_report(path):
    captures = read_dashboard(path)
    audited = audit_bookshop(captures[0])
    if audited["issues"]:
        raise AssertionError(" / ".join(audited["issues"]))
    journey = next(f for f in captures[0]["featureWalk"]["features"] if f["id"] == "search-and-open")
    captured_rows = {row["id"]: row for row in journey["rows"]}
    with sync_playwright() as pw:
        executable = shutil.which("google-chrome") or shutil.which("chromium")
        browser = pw.chromium.launch(executable_path=executable)
        for width in (1280, 390):
            page = browser.new_page(viewport={"width": width, "height": 800}, offline=True,
                                    service_workers="block")
            page.goto(path.resolve().as_uri())
            expect(page.get_by_role("columnheader", name="URL 검사 수신 응답")).to_be_visible()
            if width == 390:
                page.get_by_role("button", name="메뉴 열기").click()
            nav = page.locator("#navigation").get_by_role("button", name="기능별 요청·응답", exact=True)
            nav.click()
            badge = page.locator('.classification-audit[data-audit-state="verified"]')
            expect(badge).to_be_visible()
            expect(badge).to_contain_text(f"대조한 기록 {len(captured_rows)}건")
            counts = Counter(row["category"] for phase in audited["phases"] for row in phase["rows"])
            for label, category in (("핵심 요청", "core"), ("정적 리소스", "static")):
                stat = page.locator(".feature-stats > div").filter(has=page.get_by_text(label, exact=True))
                expect(stat.locator("dd")).to_have_text(f"{counts[category]}건")
            for phase in audited["phases"]:
                verify_phase(page, phase, captured_rows)
            if page.evaluate("document.documentElement.scrollWidth > innerWidth + 1"):
                raise AssertionError(f"{width}px 화면에서 보고서가 가로로 넘칩니다.")
            if len(captures) > 1 and not any(captures[1].get(key) for key in
                                             ("featureWalk", "featureWalks", "featureDiscovery")):
                page.locator("#runSelect").select_option("1")
                expect(page.get_by_role("heading", name="수집 결과 요약")).to_be_visible()
                expect(nav).to_have_count(0)
            print(f"HTML {width}px · 기능별 동작 {len(audited['phases'])}개 및 패킷 분류 확인")
            page.close()
        browser.close()


if __name__ == "__main__":
    verify_report(Path(sys.argv[1]))
