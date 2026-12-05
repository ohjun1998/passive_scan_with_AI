"""Offline checks of the Actions collector, its per-node output and the HTML report."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from report_dashboard import read_dashboard
from test_feature_walk_report import walk_fixture, HOST as CATALOG_HOST
from txt_to_excel import build_advanced_excel_report, get_safe_domain, read_crawl_features


PROJECT = Path(__file__).resolve().parents[1]
HOST = "office.example"
HOME_URL = "https://" + HOST + "/"


def response_row(path, body, source=None):
    request = {"method": "GET", "endpoint": HOME_URL + path}
    if source:
        request.update(source=source, tag="a", attribute="href")
    return {"request": request, "response": {"status_code": 200, "headers": {"Content-Type": "text/html; charset=utf-8"},
                                             "body": body}}


ROWS = [
    response_row("", """<!doctype html><html><body><a href="/inbox">결재함</a>
        <form action="/approve" method="post"><button type="submit">승인</button></form>
        <button type="button"><svg aria-hidden="true"></svg></button>
        </body></html>"""),
    response_row("inbox", "<html><body><h1>결재함</h1></body></html>", source=HOME_URL),
]


def executable(path, script):
    path.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    path.chmod(0o755)


@unittest.skipUnless(shutil.which("bash"), "collect_urls.sh requires bash")
class CrawlFeatureWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        executable(self.bin / "katana", """
echo "$@" >> calls.log
case " $* " in
  *" -jsonl "*) cat "$FIXTURES/rows.jsonl" ;;
  *) cat "$FIXTURES/urls.txt" ;;
esac
""")
        for tool in ("gau", "waybackurls"):
            executable(self.bin / tool, "cat >/dev/null\n")
        executable(self.bin / "uro", "cat\n")
        (self.root / "rows.jsonl").write_text("".join(json.dumps(row) + "\n" for row in ROWS))
        self.expected_urls = "".join(row["request"]["endpoint"] + "\n" for row in ROWS)
        (self.root / "urls.txt").write_text(self.expected_urls)

    def collect(self, name, mode, enabled):
        work = self.root / name
        work.mkdir()
        # Actions workers consume tagged host lines, the report job consumes the original scope.
        (work / "targets.txt").write_text(f"{HOST}:{HOST}\n")
        for filename in ("collect_urls.sh", "crawl_feature_inventory.py"):
            shutil.copy2(PROJECT / filename, work / filename)
        env = dict(os.environ, PATH=str(self.bin) + os.pathsep + os.environ["PATH"],
                   PYTHONPATH=str(PROJECT), SCAN_MODE=mode, FEATURE_PACKET_CLASSIFICATION=enabled,
                   FIXTURES=str(self.root))
        subprocess.run(["bash", "collect_urls.sh", "00"], cwd=work, env=env,
                       check=True, capture_output=True, text=True, timeout=15)
        (work / "targets.txt").write_text(HOST + "\n")
        return work

    def test_one_crawl_preserves_urls_and_reports_features_for_unregistered_site(self):
        enabled = self.collect("enabled", "full", "true")
        disabled = self.collect("disabled", "full", "false")
        for workspace in (enabled, disabled):
            self.assertEqual(len((workspace / "calls.log").read_text().splitlines()), 1)
            self.assertEqual((workspace / "results" / f"{HOST}_katana_00.txt").read_text(), self.expected_urls)
        enabled_args = (enabled / "calls.log").read_text().split()
        disabled_args = (disabled / "calls.log").read_text().split()
        self.assertIn("-jsonl", enabled_args)
        self.assertIn("-omit-raw", enabled_args)
        self.assertEqual([flag for flag in enabled_args if flag not in {"-jsonl", "-omit-raw"}], disabled_args)
        self.assertFalse(list((disabled / "results").glob("*_features_*.json")))

        report = build_advanced_excel_report(workspace=enabled, output_dir=enabled / "reports",
                                             offline=True, include_excel=False, feature_discovery=True)
        current = read_dashboard(report)[0]
        self.assertNotIn("featureWalk", current)
        pages = current["featureDiscovery"]["pages"]
        self.assertTrue(any(page["url"] == HOME_URL for page in pages))
        self.assertTrue(all(page["scopeTarget"] == HOST for page in pages))
        features = [feature for page in pages for feature in page["features"]]
        self.assertTrue(any(f["label"] == "결재함" and f["state"] == "observed" for f in features))
        self.assertTrue(any(f["label"] == "승인" and f["state"] == "state_change" for f in features))
        self.assertTrue(any(f["state"] == "unknown" for f in features))

        off_report = build_advanced_excel_report(workspace=enabled, output_dir=enabled / "off-report",
                                                 offline=True, include_excel=False)
        self.assertNotIn("featureDiscovery", read_dashboard(off_report)[0])

    def test_reports_distinguish_overlapping_collection_targets(self):
        results = self.root / "results"
        results.mkdir()
        exact = "docs.office.example"
        wildcard = "*.office.example"
        url = f"https://{exact}/help"
        shard = {"version": 1, "limitations": {}, "pages": [
            {"url": url, "scopeTarget": "unverified.example", "features": []},
            {"url": "https://other.example/help", "features": []},
        ]}
        for target in (exact, wildcard):
            prefix = get_safe_domain(target)
            (results / f"{prefix}_katana_00.txt").write_text(url + "\n", encoding="utf-8")
            (results / f"{prefix}_features_00.json").write_text(json.dumps(shard), encoding="utf-8")

        pages = read_crawl_features(results, (exact, wildcard))["pages"]
        self.assertEqual([(page["url"], page["scopeTarget"]) for page in pages],
                         [(url, wildcard), (url, exact)])

    def test_generic_site_and_imported_walk_share_one_report(self):
        work = self.collect("mixed", "full", "true")
        walk = walk_fixture()
        (work / "targets.txt").write_text("\n".join([HOST, CATALOG_HOST]) + "\n")
        evidence = work / "walk.json"
        evidence.write_text(json.dumps(walk))
        report = build_advanced_excel_report(workspace=work, output_dir=work / "reports",
                                             offline=True, include_excel=False, feature_discovery=True,
                                             feature_walk_path=evidence)
        current = read_dashboard(report)[0]
        self.assertTrue(any(page["url"] == HOME_URL for page in current["featureDiscovery"]["pages"]))
        self.assertEqual(current["featureWalk"], walk)

    def test_archive_only_mode_makes_no_katana_call_and_missing_input_is_visible(self):
        work = self.collect("archive", "collect", "true")
        self.assertFalse((work / "calls.log").exists())
        self.assertFalse(list((work / "results").glob("*_features_*.json")))
        # Model a completed full URL shard whose feature sidecar was lost before reporting.
        (work / "results" / f"{HOST}_katana_00.txt").write_text(self.expected_urls)
        report = build_advanced_excel_report(workspace=work, output_dir=work / "reports",
                                             offline=True, include_excel=False, feature_discovery=True)
        inventory = read_dashboard(report)[0]["featureDiscovery"]
        self.assertEqual(inventory["pages"], [])
        self.assertGreater(inventory["missingInputs"], 0)
