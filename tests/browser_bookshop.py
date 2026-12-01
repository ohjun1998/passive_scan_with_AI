"""Exercise the fixed bookstore journey against offline page responses in Chromium."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from bookshop_walk import BOOKSHOP_HOST, capture


CATALOGUE = """<!doctype html><html lang="ko"><meta charset="utf-8"><main>
<h1>도서 목록</h1>
<form method="get" action="/catalogue/">
  <label>검색<input type="search" name="q" placeholder="책 제목이나 저자"></label>
  <label>분야<select name="category"><option value="">전체 분야</option></select></label>
  <button type="submit">검색</button>
</form>
<p id="book-count">도서 4권</p>
<article><a href="/books/blue-hour/"><h3>파랑을 수집하는 시간</h3></a></article>
<script>if(new URLSearchParams(location.search).get("q")==="파랑")
 document.querySelector("#book-count").textContent="도서 1권";</script></main></html>"""


class BookshopBrowserTests(unittest.TestCase):
    def test_form_submit_and_selected_detail_have_distinct_document_responses(self):
        sent = []

        def get_page(origin, path, method, accept, *session):
            self.assertEqual(origin, "https://" + BOOKSHOP_HOST)
            self.assertEqual(method, "GET")
            if path == "/books/blue-hour/":
                page = '<meta charset="utf-8"><h1>파랑을 수집하는 시간</h1>'
            elif path in ("/catalogue/", "/catalogue/?q=%ED%8C%8C%EB%9E%91&category="):
                page = CATALOGUE
            else:
                self.fail("Unregistered fixture request")
            sent.append(path)
            return 200, {"content-type": "text/html; charset=utf-8"}, page.encode(), {"Accept": accept}

        with TemporaryDirectory() as tmp, patch("feature_walk.exchange", side_effect=get_page):
            output = Path(tmp, "walk.json")
            self.assertIsNone(capture("*.chatgpt.site", output))
            self.assertFalse(output.exists())
            capture(BOOKSHOP_HOST, output)
            walk = json.loads(output.read_text())
        self.assertEqual(sent, ["/catalogue/", "/catalogue/?q=%ED%8C%8C%EB%9E%91&category=", "/books/blue-hour/"])
        [journey] = walk["features"]
        self.assertEqual(journey["state"], "화면 확인", journey.get("note"))
        opening, typing, search, detail = journey["phases"]
        self.assertEqual([p["activity"] for p in (opening, typing, search, detail)],
                         ["도서 검색", "도서 검색", "도서 검색", "도서 상세 보기"])
        self.assertFalse(any(row["phase"] == typing["index"] for row in journey["rows"]))
        responses = {r["id"]: r for r in journey["rows"] if r["state"] == "response"}
        for phase, path in ((search, "/catalogue/"), (detail, "/books/blue-hour/")):
            [matched] = phase["proof"][0]["matches"]
            row = responses[matched]
            self.assertEqual((row["phase"], row["path"], row["method"], row["status"]),
                             (phase["index"], path, "GET", 200))
            self.assertLessEqual(row["start_ms"], row["dispatch_ms"])
            self.assertLessEqual(row["dispatch_ms"], row["end_ms"])
            self.assertGreater(row["bytes"], 0)
