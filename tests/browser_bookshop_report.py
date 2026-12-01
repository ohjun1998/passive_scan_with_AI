from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from bookshop_walk import BOOKSHOP_HOST, capture
from browser_bookshop import CATALOGUE
from report_dashboard import generate_dashboard
from test_dashboard import sample_workbook
from verify_bookshop_html import verify_report


class BookshopViewerTests(unittest.TestCase):
    def test_search_and_detail_packets_are_readable_on_mobile_and_desktop(self):
        stylesheet = '<link href="/assets/store.css" rel="stylesheet">'
        script = '<script src="/assets/catalogue.js"></script>'
        listing = CATALOGUE.replace("<main>", stylesheet + script + "<main>")
        detail = '<meta charset="utf-8">' + stylesheet + '<h1>파랑을 수집하는 시간</h1>'
        responses = {
            "/catalogue/": ("text/html; charset=utf-8", listing),
            "/catalogue/?q=%ED%8C%8C%EB%9E%91&category=": ("text/html; charset=utf-8", listing),
            "/books/blue-hour/": ("text/html; charset=utf-8", detail),
            "/assets/store.css": ("text/css", "body {color:#123}"),
            "/assets/catalogue.js": ("text/javascript", "// fixture"),
        }

        def get_response(origin, path, method, accept, *session):
            self.assertEqual(origin, "https://" + BOOKSHOP_HOST)
            self.assertEqual(method, "GET")
            mime, body = responses[path]
            return 200, {"content-type": mime}, body.encode(), {"Accept": accept}

        with TemporaryDirectory() as directory, patch("feature_walk.exchange", side_effect=get_response):
            work = Path(directory)
            walk = capture(BOOKSHOP_HOST, work / "capture.json")
            journey, = walk["features"]
            amounts = [sum(r["phase"] == p["index"] and r["state"] == "response" for r in journey["rows"])
                       for p in journey["phases"]]
            self.assertEqual(amounts, [3, 0, 3, 2])
            previous = work / "previous"
            previous.mkdir()
            wb = sample_workbook()
            self.addCleanup(wb.close)
            generate_dashboard(wb, previous / "passive_recon_report_old.html", [BOOKSHOP_HOST], [], work / "empty")
            report = work / "dashboard.html"
            generate_dashboard(wb, report, [BOOKSHOP_HOST], [], previous, response_counts={"302": 1}, feature_walk=walk)
            verify_report(report)
