"""Verify feature-scoped browser traffic against a real loopback HTTP server."""
import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import shutil
import unittest
from unittest.mock import patch

from playwright.sync_api import sync_playwright, expect
from browser_report_navigation import choose_report_page
from feature_walk import exercise, run as run_features
from report_dashboard import read_dashboard


@contextmanager
def serving(server):
    with server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(5)


class App(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.received.append(self.path)
        if self.path=="/my-list":
            self.server.session_headers.append(self.headers.get("Authorization"))
        pages = {
            "/items": b'[]',
            "/delayed": b"""<button onclick="setTimeout(()=>fetch('/late'),850)">Lookup</button>
                <button onclick="this.textContent='Done'">Continue</button><p>Ready</p>""",
            "/refresh": b"""<button onclick="fetch('/items')">Refresh</button>
                <p>Current results</p><script>fetch('/items')</script>""",
            "/my-list": b'<button>Order History</button><button>Personal Example Name</button><table><tbody id="rows"><tr><td>Fixture</td><td>Complete</td></tr></tbody></table>',
            "/catalog": b"""<nav><a href="/detail">Details</a></nav>
                <script>fetch('/catalog', {method:'POST',body:'x'}).catch(()=>{});
                fetch('/logout').catch(()=>{});</script>""",
            "/detail": b"<h1>Product detail</h1>",
            "/list": b"""<img src="/image.png"><p>Old item</p><button aria-label="Details" onclick="document.querySelector('.result').hidden=false"><span>Apple</span></button>
                <button aria-label="Details"><span>Green Apple</span></button>
                <section class="result" hidden><h2>Results</h2><p>Selected apple</p></section>""",
        }
        status=404 if self.path=="/items" and self.server.received.count("/items")==2 else 200
        self.answer(429 if self.path == "/busy" else status, pages.get(self.path,b""), "text/html")

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            self.server.received.append(self.path)
            self.answer(400,b"", "text/plain")
            return
        query = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        facts = json.loads(query["messages"][1]["content"])
        self.server.prompts.append(facts)
        key = facts["remaining"][0]["id"]
        answer = {"choices":[{"message":{"content":json.dumps({"next":key})}}]}
        self.answer(200,json.dumps(answer).encode(),"application/json")


class FeatureBrowserTests(unittest.TestCase):
    def test_destructive_button_is_not_clicked_by_an_ambiguous_selector(self):
        html = ('<meta charset="utf-8"><h1>도서 목록</h1>'
                '<button aria-label="도서 삭제" onclick="location.href=\'/next\'">선택</button>')
        profile = {"origin": "https://catalog.example", "read_only": True, "features": [{
            "id": "books", "name": "도서 목록", "open": "/", "requests": ["/next"],
            "click": [{"role": "button", "unique_role": True}], "expect_heading": "도서 목록",
        }]}
        reply = (200, {"content-type": "text/html; charset=utf-8"}, html.encode(), {})
        with patch("feature_walk.exchange", return_value=reply) as exchange:
            walk = asyncio.run(exercise(profile, "catalog", None, 0, 3, lambda _: None))
        [journey] = walk["features"]
        self.assertIn("상태 변경", journey["note"])
        self.assertEqual(journey["actions"], ["화면 열기"])
        self.assertEqual([call.args[1] for call in exchange.call_args_list], ["/"])

    def test_click_pairs_gate_and_saved_report(self):
        with TemporaryDirectory() as tmp, serving(ThreadingHTTPServer(("127.0.0.1",0),App)) as site:
            site.received, site.prompts = [], []
            folder = Path(tmp)
            profile = {
                "read_only":True, "name":"QA example", "origin":f"http://127.0.0.1:{site.server_port}",
                "features":[
                    {"id":"detail","name":"상품 상세","labels":["Details"],"open":"/catalog","requests":["/detail"],
                     "click":[{"within":"navigation","role":"link","name":"Details","proof":["/detail"]}],
                     "expect_text":"Product detail"},
                    {"id":"busy","name":"한도 응답","open":"/busy","expect_title":"Busy"},
                    {"id":"later","name":"다음 기능","open":"/later","expect_title":"Later"}
                ]
            }
            config = folder / "sample.json"
            config.write_text(json.dumps(profile), encoding="utf-8")
            path = run_features(config, folder / "reports", provider="local", port=site.server_port)
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
                report = browser.new_page()
                report.goto(path.as_uri())
                summary = report.locator("html[data-screen=dashboard] #content")
                expect(summary).to_be_visible()
                expect(report.locator(".feature-group")).to_have_count(0)
                choose_report_page(report, "실제 요청·응답")
                expect(report.get_by_role("heading", name="실제 요청·응답", level=1)).to_be_visible()
                expect(report.get_by_role("heading",name="기능 점검 범위")).to_be_visible()
                expect(report.locator(".activity-group").first).to_be_attached()
                expect(report.locator(".activity-action summary").filter(has_text="상품 상세 - Details 클릭")).to_have_count(1)
                phase = report.locator("#evidence-0-detail-1")
                expect(phase.locator(".verified-exchanges .exchange summary")).to_contain_text("GET /detail")
                report.locator(".coverage-state summary").filter(has_text="실행 확인").first.click()
                report.get_by_role("button",name="동작과 통신 열기").first.click()
                expect(report.locator(".exchange summary").filter(has_text="GET /detail")).to_have_count(1)
                choose_report_page(report, "대시보드")
                expect(summary).to_be_visible()
                expect(report.locator(".exchange")).to_have_count(0)
                browser.close()
            data = read_dashboard(path)[0]["featureWalk"]
            self.assertEqual([f["state"] for f in data["features"]],["화면 확인","중단","미실행"])
            self.assertEqual(data["stop"],"HTTP 429 수신")
            self.assertEqual(site.received,["/catalog","/detail","/busy"])
            self.assertEqual(data["sent"],3)
            self.assertTrue(next(x for x in data["inventory"]["items"] if x["id"]=="detail")["observed"])
            self.assertEqual(data["features"][0]["actions"],["화면 열기","Details 클릭"])
            self.assertEqual(data["calls"],len(site.prompts))
            self.assertEqual(set(site.prompts[0]),{"remaining","completed_count"})
            rows=data["features"][0]["rows"]
            self.assertTrue(any(r["method"]=="POST" and r["state"]=="blocked" for r in rows))
            self.assertTrue(any(r["path"]=="/logout" and r["state"]=="blocked" for r in rows))
            received=next(r for r in rows if r["path"]=="/detail")
            self.assertEqual(received["status"],200)
            self.assertIn("Host", received["request_headers"])
            self.assertEqual(received["headers"]["content-type"],"text/html")

    def test_exact_product_and_new_results_container(self):
        with TemporaryDirectory() as tmp, serving(ThreadingHTTPServer(("127.0.0.1",0),App)) as site:
            site.received = []
            folder = Path(tmp)
            profile = {"read_only":True,"origin":f"http://127.0.0.1:{site.server_port}",
                "features":[{"id":"selection","name":"선택 결과","open":"/list",
                    "click":[{"role":"button","name":"Details","exact_descendant":"Apple"}],
                    "result_panel":{"selector":".result","caption":"Results"},"expect_control":{"role":"heading","name":"Results"},
                    "requests":["/image.png"],"omit_images":True,
                    "expect_text":"Selected apple","expect_hidden":"Old item"}]}
            config = folder/"profile.json"
            config.write_text(json.dumps(profile),encoding="utf-8")
            path = run_features(config, folder/"out", provider="catalog", progress=lambda message:None)
            walk = read_dashboard(path)[0]["featureWalk"]
            result = walk["features"][0]
            self.assertEqual(result["state"],"화면 확인")
            self.assertEqual(result["actions"],["화면 열기","Details 클릭"])
            self.assertEqual(walk["sent"],1)
            self.assertNotIn("/image.png",site.received)
            self.assertTrue(any(r.get("note")=="이 시나리오에서 이미지 생략" for r in result["rows"]))
            self.assertIn("결과 영역 · Results",result["criteria"])

    def test_prepared_role_list_and_unavailable_role(self):
        import json
        with TemporaryDirectory() as tmp, serving(ThreadingHTTPServer(("127.0.0.1",0),App)) as site:
            site.received, site.session_headers = [], []
            folder, origin = Path(tmp), f"http://127.0.0.1:{site.server_port}"
            path, sessions = folder/"config.json", folder/"sessions.json"
            token = "temporary.test.credential"
            sessions.write_text(json.dumps({"origin":origin,"roles":{"merchant":token}}))
            listing={"container":"#rows","item":"tr","min_cells":2,"empty":"No rows"}
            f={"id":"available","name":"가맹점 내역","audience":"merchant","open":"/my-list",
               "session_paths":["/my-list"],"result_list":listing}
            path.write_text(json.dumps({"read_only":True,"origin":origin,"features":[f,{**f,"id":"unavailable","audience":"customer"}]}))
            with patch.dict("os.environ",{"PASSIVE_QA_SESSIONS":str(sessions)}):
                result_path=run_features(path,folder/"results",provider="catalog",progress=lambda msg:None)
            walk=read_dashboard(result_path)[0]["featureWalk"]
            self.assertEqual(walk["features"][0]["list_result"],"표시된 항목 1건")
            self.assertEqual(walk["features"][1]["state"],"로그인 필요")
            self.assertFalse(walk["features"][1]["rows"])
            self.assertEqual(site.session_headers,["Bearer "+token])
            self.assertNotIn(token,result_path.read_text())
            self.assertIn("Order History",[c["name"] for c in walk["inventory"]["unmatched"]])
            self.assertNotIn("Personal Example Name",result_path.read_text())
            self.assertTrue(walk["inventory"]["withheld"])

    def test_initial_response_does_not_pass_failed_refresh(self):
        with TemporaryDirectory() as tmp, serving(ThreadingHTTPServer(("127.0.0.1",0),App)) as site:
            site.received=[]
            folder=Path(tmp)
            profile={"read_only":True,"origin":f"http://127.0.0.1:{site.server_port}","features":[
                {"id":"refresh","name":"목록 새로고침","open":"/refresh","requests":["/items"],
                 "click":[{"role":"button","name":"Refresh","proof":["/items"]}],"expect_text":"Current results"}]}
            path=folder/"config.json"
            path.write_text(json.dumps(profile))
            report=run_features(path,folder/"out",provider="catalog",progress=lambda msg:None)
            data=read_dashboard(report)[0]["featureWalk"]
            f=data["features"][0]
            self.assertEqual(f["state"],"미확인")
            self.assertEqual([(r["phase"],r["status"]) for r in f["rows"] if r["path"]=="/items"],[(0,200),(1,404)])
            self.assertEqual(f["phases"][1]["proof"][0]["matches"],[])

    def test_unregistered_menu_items_survive_a_long_catalog_without_being_opened(self):
        from feature_inventory import VISIBLE_CONTROLS
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            page=browser.new_page()
            page.set_content("<main>"+''.join('<a href="#item">Item '+str(i)+'</a>' for i in range(210))+
                             '<button aria-expanded="false" onclick="this.nextElementSibling.hidden=false">Tools</button>'
                             '<div hidden><div role="tab">Bulletins</div></div><label>Username</label>'
                             '<input value="sensitive"><input type="submit" value="Find"></main>')
            page.get_by_role("button",name="Tools").click()
            data=page.evaluate(VISIBLE_CONTROLS,{"privateView":False,"approved":[],"words":[]})
            self.assertTrue(data["truncated"])
            self.assertEqual(len(data["items"]),180)
            labels={(x["role"],x["name"]) for x in data["items"]}
            self.assertTrue({("tab","Bulletins"),("input","Username"),("button","Find")}.issubset(labels))
            self.assertNotIn("sensitive",str(data["items"]))
            browser.close()


    def test_delayed_read_is_recorded_before_the_next_click(self):
        with TemporaryDirectory() as tmp, serving(ThreadingHTTPServer(("127.0.0.1",0),App)) as site:
            site.received=[]
            folder=Path(tmp); config=folder/"delayed.json"
            f={"id":"flow","name":"연속 조회","open":"/delayed","requests":["/late"],
               "click":[{"role":"button","name":"Lookup","proof":["/late"]},{"role":"button","name":"Continue"}],"expect_text":"Done"}
            config.write_text(json.dumps({"read_only":True,"origin":f"http://127.0.0.1:{site.server_port}","features":[f]}))
            out=run_features(config,folder/"out",provider="catalog",progress=lambda msg:None)
            result=read_dashboard(out)[0]["featureWalk"]["features"][0]
            self.assertEqual(result["state"],"화면 확인")
            self.assertEqual([(r["phase"],r["path"]) for r in result["rows"]],[(0,"/delayed"),(1,"/late")])
            from packet_attribution import assign_packets, observations_from_walk
            opening, lookup, proceed = result["phases"]
            self.assertEqual([p["kind"] for p in result["phases"]], ["open", "interaction", "interaction"])
            self.assertTrue(all(p["operation_completed"] for p in result["phases"]))
            self.assertLessEqual(opening["end_ms"], lookup["start_ms"])
            self.assertLessEqual(lookup["end_ms"], proceed["start_ms"])
            response = result["rows"][1]
            self.assertLessEqual(lookup["start_ms"], response["start_ms"])
            self.assertLess(response["start_ms"], lookup["end_ms"])
            self.assertLessEqual(response["start_ms"], response["dispatch_ms"])
            self.assertLessEqual(response["dispatch_ms"], response["end_ms"])
            self.assertEqual(response["ms"], round(response["end_ms"] - response["dispatch_ms"]))
            trace, = observations_from_walk({"features":[result]})
            self.assertEqual(assign_packets(trace["actions"], trace["packets"]), {"p1":None, "p2":"a2"})
