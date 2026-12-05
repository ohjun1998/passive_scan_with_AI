import io
import json
import unittest
from unittest.mock import patch

import crawl_feature_inventory as inventory


HOME = "https://shop.example/home"


def response(endpoint, body="", **request):
    return {"request": {"method": "GET", "endpoint": endpoint, **request},
            "response": {"status_code": 200, "headers": {"content-type": "text/html"}, "body": body}}


def collect(*rows):
    urls = []
    stream = io.StringIO("\n".join(json.dumps(row) if not isinstance(row, str) else row for row in rows))
    result = inventory.consume(stream, {"shop.example"}, urls.append)
    return result, urls


class CrawlFeatures(unittest.TestCase):
    def test_source_method_query_and_real_response_required(self):
        page = response(HOME, """
            <a href="/orders?filter=one">Orders</a><a href="/orders?filter=two">History</a>
            <a href="/search">Search</a><a href="/help">Help</a><a href="/profile">Profile</a>""")
        observed = response("https://shop.example/orders?filter=one", source=HOME, tag="a", attribute="href")
        wrong_page = response("https://shop.example/search", source=HOME+"?other=1", tag="a", attribute="href")
        css = response("https://shop.example/help", source=HOME, tag="link", attribute="href")
        failed = response("https://shop.example/profile", source=HOME, tag="a", attribute="href")
        failed["error"] = "failed"
        snapshot, _ = collect(observed, wrong_page, css, failed, page)
        features = {f["label"]: f for f in snapshot["pages"][0]["features"]}
        self.assertEqual(features["Orders"]["observed"], {"method": "GET", "status": 200})
        for label in ("History", "Search", "Help", "Profile"):
            self.assertEqual(features[label]["state"], "candidate")
        self.assertNotIn("filter=", json.dumps(snapshot))

    def test_markup_is_not_executed_and_only_reviewed_labels_are_exposed(self):
        page = response(HOME, """
            <script>fetch("/anything")</script><button hidden>Search</button>
            <div aria-hidden="true"><button>My</button></div><template><a href="/home">Home</a></template>
            <form action="/delete/PrivateAlice" method="post" aria-label="삭제">
              <input type="password" value="DO-NOT-OUTPUT"><input type="submit" value="삭제">
            </form>
            <button>Jane Doe</button><button><img alt="Search"></button><span>unused</span>
            <a href="https://elsewhere.example/elsewhere" aria-label="Open"></a>
            <a href="/orders/PrivateAlice?secret=AliceSecret" title="Orders"></a>
            <a href="/help" onclick="private()">Help</a>""")
        page["request"]["headers"] = {"Authorization": "PrivateAccess"}
        page["response"]["headers"]["set-cookie"] = "PrivateCookie"
        snapshot, urls = collect({"nonsense": 42}, "unparseable", page,
                                 response("https://elsewhere.example/no"), response("https://shop.example/help", source=HOME, tag="a", attribute="href"))
        self.assertEqual(snapshot["limitations"]["malformedRecords"], 2)
        self.assertEqual(urls[:2], [HOME, "https://elsewhere.example/no"])
        features = snapshot["pages"][0]["features"]
        self.assertEqual([f["state"] for f in features if f["label"] == "삭제"], ["state_change", "state_change"])
        self.assertEqual(sum(f["label"] == "Search" for f in features), 1)
        self.assertEqual(next(f for f in features if f["label"] == "Help")["state"], "candidate")
        self.assertTrue(any(f["kind"] == "button" and f["label"] == "이름 미확인" for f in features))
        self.assertEqual(next(f for f in features if f["label"] == "Orders")["target"], "https://shop.example/orders/{…}")
        report = json.dumps(snapshot, ensure_ascii=False)
        for secret in ("Private", "DO-NOT-OUTPUT", "Jane", "unused", "elsewhere", "AliceSecret"):
            self.assertNotIn(secret, report)

    def test_base_url_origin_port_and_fragment(self):
        page = response(HOME, '<head><base href="https://other.example/"></head><a href="/help">Help</a>'
                        '<a href="https://shop.example:444/search">Search</a><a href="#details">More</a>')
        snapshot, _ = collect(page)
        self.assertTrue(all(f["state"] == "unknown" and f["target"] == "" for f in snapshot["pages"][0]["features"]))

    def test_visible_heading_and_enclosing_navigation_provide_menu_labels(self):
        page = response(HOME, """
            <div style="display:none"><h1>설정</h1></div>
            <article><h1>고객 정보</h1></article>
            <h1>주문 <span aria-hidden="true">PrivateCaption</span><span>목록</span></h1>
            <nav aria-label="주문 메뉴">
              <a href="/orders">주문내역</a>
              <div role="navigation" aria-label="고객센터 메뉴"><a href="/help">도움말</a></div>
              <a href="/receipts">영수증</a>
            </nav>
            <button>검색</button>""")
        result, _ = collect(page)
        observed = result["pages"][0]
        self.assertEqual(observed["menu"], "주문 목록")
        self.assertEqual({feature["label"]: feature.get("menu") for feature in observed["features"]},
                         {"주문내역": "주문 메뉴", "도움말": "고객센터 메뉴", "영수증": "주문 메뉴", "검색": None})
        self.assertNotIn("PrivateCaption", json.dumps(result))

    def test_private_and_hidden_menu_labels_are_omitted(self):
        page = response(HOME, """
            <div hidden><h1>거래내역</h1></div>
            <h1>Jane Doe</h1>
            <nav hidden aria-label="설정 메뉴"><button>초기화</button></nav>
            <nav aria-label="customer@example.com"><button>검색</button></nav>
            <div role="menu" aria-label="Jane Projects"><button>다운로드</button></div>
            <article><nav aria-label="고객센터 메뉴"><button>확인</button></nav></article>""")
        result, _ = collect(page)
        observed = result["pages"][0]
        self.assertNotIn("menu", observed)
        self.assertEqual([feature["label"] for feature in observed["features"]], ["검색", "다운로드", "확인"])
        self.assertTrue(all("menu" not in feature for feature in observed["features"]))
        report = json.dumps(result, ensure_ascii=False)
        for label in ("거래내역", "Jane", "customer@example.com", "설정 메뉴", "고객센터 메뉴"):
            self.assertNotIn(label, report)

    def test_unfamiliar_service_controls_and_accessible_names(self):
        page = response(HOME, '''
            <a href="/timetables">운행 시간표</a><a aria-labelledby="caption" href="/loans"><svg></svg></a>
            <span id="caption">대출 현황</span><button aria-label="승인 내역 조회"></button>
            <label for="station">출발역</label><input id="station" value="private person">
            <button>조회 내역 삭제</button><span style="display:none"><button>비공개</button></span>
            <form method="post" action="/requests" aria-label="확인"><button>확인</button></form>
            <div role="button" aria-label="배차 현황"></div>
            <a href="/missinglabel"><svg></svg></a>
            <a href="/users/alice">프로필</a>''')
        seen = response("https://shop.example/timetables", source=HOME, tag="a", attribute="href")
        icon = response("https://shop.example/missinglabel", source=HOME, tag="a", attribute="href")
        snapshot, _ = collect(page, seen, icon)
        items = snapshot["pages"][0]["features"]
        by_name = {f["label"]: f for f in items}
        self.assertEqual(by_name["운행 시간표"]["state"], "observed")
        self.assertEqual(by_name["운행 시간표"]["target"], "https://shop.example/timetables")
        self.assertEqual(by_name["대출 현황"]["state"], "candidate")
        self.assertEqual(by_name["승인 내역 조회"]["state"], "candidate")
        self.assertEqual(by_name["조회 내역 삭제"]["state"], "state_change")
        self.assertNotIn("비공개", by_name)
        self.assertEqual(by_name["출발역"]["kind"], "control")
        self.assertEqual(by_name["배차 현황"]["kind"], "button")
        self.assertEqual(by_name["이름 미확인"]["state"], "observed")
        self.assertEqual([f["state"] for f in items if f["label"] == "확인"], ["unknown", "unknown"])
        self.assertNotIn("alice", json.dumps(snapshot))
        self.assertNotIn("private person", json.dumps(snapshot))

    def test_limits_and_json_content_type(self):
        with patch.object(inventory, "MAX_PAGES", 1), patch.object(inventory, "MAX_CONTROLS", 1):
            rows = [response(HOME, "<button>View</button><button>Search</button>"), response(HOME+"?two=1", "<a>test</a>")]
            api = response("https://shop.example/api", "<a href='x'>Open</a>")
            api["response"]["headers"] = {"content-type": "application/json"}
            result, urls = collect(api, *rows)
        self.assertEqual(len(urls), 3)
        self.assertEqual(len(result["pages"]), 1)
        self.assertTrue(result["limitations"]["pagesTruncated"])
        self.assertTrue(result["limitations"]["featuresTruncated"])
