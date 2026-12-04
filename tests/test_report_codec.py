"""Round-trip and data separation guarantees for the self-contained report."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from report_codec import DATA_TAG, dashboard_blocks, script_data
from report_dashboard import read_dashboard, workbook_snapshot, write_dashboard
from test_dashboard import sample_workbook


def example_run():
    book = sample_workbook()
    try:
        return workbook_snapshot(book, generated="2025-01-01T00:00:00Z", scope=["docs.example"])
    finally:
        book.close()


def manifest(document):
    return json.loads(document.split(DATA_TAG, 1)[1].split("</script>", 1)[0])


class ReportCodecTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "report.html"

    def test_lossless_sections_literal_references_and_html_across_runs(self):
        current, previous = example_run(), example_run()
        first_url = current["urls"][0][0]
        note = "</script><b>문자 & 기호</b>"
        current["suggestions"] = {first_url: ["@0", "@@1", "@01"], "@0": [note, "", "@"]}
        current["items"][0]["@0"] = first_url
        current["items"][1]["@0"] = note
        current["extra"] = [{"title": note, "headers": ["@0"], "rows": [[note], ["@3"]]}]
        previous["urls"].reverse()
        # Older snapshots can have heterogeneous item keys and empty arrays.
        previous["items"][0]["legacy"] = "@label"
        previous["reviews"] = []
        previous["changes"] = []
        report = dashboard_blocks([current, previous])
        self.assertNotIn(note, report)
        parsed = manifest(report)
        self.assertEqual(parsed["schema"], 2)
        for descriptor, expected in zip(parsed["runs"], (current, previous), strict=True):
            self.assertNotIn("urls", descriptor["head"])
            counts = descriptor["summary"]
            for name, field in (("urlCount", "urls"), ("assetCount", "assets"),
                                ("reviewCount", "reviews"), ("changeCount", "changes")):
                self.assertEqual(counts[name], len(expected[field]))
            self.assertEqual(counts["statuses"], {"200": 1, "NotProbed": 1})
        self.output.write_text(report, encoding="utf-8")
        self.assertEqual(read_dashboard(self.output), [current, previous])

    def test_host_summary_remains_bounded_and_counts_unassigned_urls(self):
        run = example_run()
        template = run["urls"][0]
        hosts = ["a.test"] * 5 + ["b.test"] * 4 + [""] * 3 + ["c.test"] * 2 + ["d.test"]
        run["urls"] = [[f"https://demo.test/{i}", host, *template[2:]] for i, host in enumerate(hosts)]
        stats = manifest(dashboard_blocks([run]))["runs"][0]["summary"]
        self.assertEqual(stats["topHosts"], [["a.test", 5], ["b.test", 4], ["", 3], ["c.test", 2]])
        self.assertEqual(stats["urlCount"], len(hosts))

    def test_read_legacy_inline_snapshot(self):
        run = example_run()
        self.output.write_text(DATA_TAG + script_data({"schema": 1, "runs": [run]}) + "</script>",
                               encoding="utf-8")
        self.assertEqual(read_dashboard(self.output), [run])

    def test_shared_file_masks_secrets_before_writing_pools_and_references(self):
        run = example_run()
        sentinel = "fake-private-fixture-"
        addresses = []
        for i, row in enumerate(run["urls"]):
            row[0] = "https://docs.example/guide?token=" + sentinel + str(i)
            addresses.append(row[0])
        run["suggestions"] = {url: ["@0"] for url in addresses}
        run["extra"] = [{"title": "Source", "headers": ["url"], "rows": [[u] for u in addresses]}]
        write_dashboard(self.output, [run])
        document = self.output.read_text(encoding="utf-8")
        self.assertNotIn(sentinel, document)
        self.assertEqual(manifest(document)["schema"], 2)
        public, = read_dashboard(self.output)
        urls = [row[0] for row in public["urls"]]
        self.assertEqual(len(set(urls)), 2)
        self.assertEqual(public["suggestions"], {url: ["@0"] for url in urls})
        self.assertEqual(public["extra"][0]["rows"], [[u] for u in urls])
        self.assertTrue(all("token=REDACTED-" in url for url in urls))
