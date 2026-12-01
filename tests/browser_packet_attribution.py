"""Observe a fixed, locally fulfilled page without giving the classifier its URLs."""
import shutil
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from packet_attribution import assign_packets


PAGE = """<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">
<button id="list">List</button><button id="detail">Detail</button>
<button id="toggle">Toggle panel</button><section id="panel" hidden>Info</section>
<script>
document.querySelector('#list').onclick = async () => {
  const result = await fetch('/list-data');
  document.querySelector('#list').dataset.done = await result.text();
};
document.querySelector('#detail').onclick = async () => {
  const icon = new Image();
  icon.src = '/detail-icon';
  document.body.append(icon);
  const result = await fetch('/detail-data');
  document.querySelector('#detail').dataset.done = await result.text();
};
document.querySelector('#toggle').onclick = () => { document.querySelector('#panel').hidden = false; };
</script>"""


class PacketAttributionBrowserTests(unittest.TestCase):
    def test_assigns_browser_request_starts_even_when_response_finishes_after_next_action(self):
        origin = "https://attribution-fixture.invalid"
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which("google-chrome") or shutil.which("chromium"))
            page = browser.new_page()
            held = []

            def fixture(route):
                url = urlsplit(route.request.url)
                if url.netloc != "attribution-fixture.invalid":
                    route.abort()
                elif url.path == "/":
                    route.fulfill(content_type="text/html", body=PAGE)
                elif url.path == "/list-data":
                    held.append(route)
                elif url.path == "/detail-data":
                    route.fulfill(content_type="text/plain", body="ok")
                elif url.path == "/detail-icon":
                    route.fulfill(content_type="image/svg+xml",
                                  body='<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>')
                else:
                    route.abort()

            actions = []

            def click(button):
                start = page.evaluate("performance.now()")
                page.locator("#" + button).click()
                actions.append({"id": button, "start_ms": start, "end_ms": page.evaluate("performance.now()")})

            page.route("**/*", fixture)
            page.goto(origin)
            page.evaluate("performance.clearResourceTimings()")
            with page.expect_request(origin + "/list-data"):
                click("list")
            click("detail")
            page.wait_for_function("document.querySelector('#detail').dataset.done === 'ok'")
            self.assertEqual(len(held), 1)
            held[0].fulfill(content_type="text/plain", body="ok")
            page.wait_for_function("document.querySelector('#list').dataset.done === 'ok'")
            click("toggle")
            self.assertTrue(page.locator("#panel").is_visible())
            page.wait_for_function("""performance.getEntriesByType('resource').some(
                entry => entry.initiatorType === 'img' && entry.responseEnd > 0)""")
            entries = page.evaluate("""performance.getEntriesByType('resource').map(entry => ({
                path: new URL(entry.name).pathname, start_ms: entry.startTime, end_ms: entry.responseEnd,
                type: entry.initiatorType === 'img' ? 'image' : entry.initiatorType
            }))""")
            browser.close()

        labels = {"/list-data": "list", "/detail-data": "detail", "/detail-icon": None}
        self.assertCountEqual([entry["path"] for entry in entries], labels)
        packets, expected = [], {}
        for i, entry in enumerate(entries):
            packet_id = str(i)
            path = entry.pop("path")
            if path == "/list-data":
                self.assertGreater(entry["end_ms"], actions[1]["end_ms"])
            packets.append({"id": packet_id, **entry})
            expected[packet_id] = labels[path]
        self.assertEqual(assign_packets(actions, packets), expected)
