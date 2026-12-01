"""Verify a fixed, public demonstration bookstore and render the normal HTML report."""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
from html.parser import HTMLParser
from http.client import HTTPSConnection
import json
import os
from pathlib import Path
import tempfile
from time import monotonic
from urllib.parse import urljoin

from local_run import from_har
from report_dashboard import read_dashboard

HOST = "jjokbit-bookshop-qa.dhwns5285.chatgpt.site"
DETAIL = "/books/blue-hour/"
PATHS = ("/", "/catalogue/", "/api/catalog.json", "/health.json", DETAIL)
SITE_TITLE = "쪽빛문고"
BODY_LIMIT = 1024 * 1024


class Document(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []
        self.links = []

    def handle_data(self, content):
        self.text.append(content)

    def handle_starttag(self, tag, attributes):
        href = dict(attributes).get("href")
        if tag == "a" and href:
            self.links.append(href)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def fetch(path):
    connection = HTTPSConnection(HOST, timeout=15)
    started = datetime.now(timezone.utc).isoformat()
    before = monotonic()
    try:
        connection.request("GET", path, headers={"User-Agent": "JjokbitBookshopFixtureQA/1"})
        response = connection.getresponse()
        check(response.status == 200, f"{path} returned HTTP {response.status}; expected 200")
        data = response.read(BODY_LIMIT + 1)
        check(0 < len(data) <= BODY_LIMIT, f"{path}: unexpected response size")
        elapsed = round((monotonic() - before) * 1000)
        mime = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        expected_type = "application/json" if path.endswith(".json") else "text/html"
        check(mime == expected_type, f"{path}: expected {expected_type}, got {mime}")
        evidence = {
            "startedDateTime": started, "time": elapsed,
            "request": {"method": "GET", "url": f"https://{HOST}{path}"},
            "response": {"status": response.status, "statusText": response.reason,
                         "content": {"mimeType": mime, "size": len(data)}},
            "_sha256": sha256(data).hexdigest(),
        }
        return data.decode("utf-8-sig"), evidence
    finally:
        connection.close()


def verify_documents(contents):
    health = json.loads(contents["/health.json"])
    check(health.get("site") == "jjokbit-bookshop-qa" and health.get("status") == "ok"
          and health.get("schemaVersion") == 1, "Incorrect fixture health response")
    catalogue = json.loads(contents["/api/catalog.json"])
    books = catalogue["books"]
    check(catalogue["schemaVersion"] == 1 and isinstance(books, list) and len(books) >= 4,
          "Incorrect catalogue payload")
    titles = [book["title"] for book in books if book.get("path") == DETAIL]
    check(len(titles) == 1 and isinstance(titles[0], str) and titles[0].strip(),
          "Expected test book missing from the JSON catalogue")
    docs = {}
    for path in ("/", "/catalogue/", DETAIL):
        document = Document()
        document.feed(contents[path])
        check(SITE_TITLE in " ".join(document.text), f"Unexpected storefront HTML at {path}")
        docs[path] = document
    base = f"https://{HOST}"
    for source, dest in (("/", "/catalogue/"), ("/catalogue/", DETAIL)):
        targets = {urljoin(base + source, href) for href in docs[source].links}
        check(base + dest in targets, f"Missing expected link at {source}")
    check(titles[0] in " ".join(docs[DETAIL].text), "Book detail disagrees with catalogue data")
    return len(books)


def main():
    check(os.environ.get("TARGET_DOMAIN") == HOST, "This check accepts only its dedicated fixture hostname")
    contents, entries = {}, []
    for path in PATHS:
        contents[path], observation = fetch(path)
        entries.append(observation)
    book_count = verify_documents(contents)
    out = Path("jjokbit-result")
    out.mkdir(exist_ok=True)
    har = {"log": {"version": "1.2", "creator": {"name": "JjokbitBookshopFixtureQA", "version": "1"},
                   "entries": entries}}
    with tempfile.TemporaryDirectory() as temp:
        stage = Path(temp)
        capture = stage / "store.har"
        capture.write_text(json.dumps(har), encoding="utf-8")
        html, _ = from_har(capture, stage, stage)
        report, = read_dashboard(html)
        expected = {row["request"]["url"]: str(row["response"]["status"]) for row in entries}
        check({row[0]: row[2] for row in report["urls"]} == expected, "HTML URLs/statuses mismatch")
        check(report.get("responseStatusCounts") == dict(Counter(expected.values())), "HTTP totals mismatch")
        check(report["scope"] == [HOST] and "archiveRecon" not in report, "Unexpected report type")
        destination = out / "Jjokbit_Bookshop_Report.html"
        destination.write_bytes(html.read_bytes())
    summary = {"site": HOST, "catalogue_books": book_count, "observations": entries,
               "verified_url_count": len(expected), "report_sha256": sha256(destination.read_bytes()).hexdigest()}
    (out / "fixture-results.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"{len(entries)} HTTP responses verified in the HTML report; {book_count} catalogue entries")


if __name__ == "__main__":
    main()
