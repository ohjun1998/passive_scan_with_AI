"""Verify scanner timing sidecars reach the appropriate standalone HTML report."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

import yaml

from host_inventory import render
from report_dashboard import read_dashboard
from txt_to_excel import build_advanced_excel_report


HOST = "service.example"
EPOCH_US = 1_795_000_000_000_000


def attempt(tool, name, start, end, status, host=HOST):
    return {"tool": tool, "id": name, "host": host, "status": status,
            "startUs": EPOCH_US + start * 1_000_000, "endUs": EPOCH_US + end * 1_000_000}


class LoadReportTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bash"), "Actions uses bash")
    def test_actions_report_receives_run_mode_and_actual_worker_count(self):
        workflow = Path(__file__).resolve().parents[1] / ".github/workflows/passive_recon.yml"
        jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
        step = next(s for s in jobs["excel-reporter"]["steps"] if "txt_to_excel.py" in s.get("run", ""))
        self.assertEqual(step["env"]["LOAD_MODE"], "${{ inputs.mode }}")
        self.assertEqual(step["env"]["REPORT_EXTERNAL_VERIFICATION"],
                         "${{ inputs.mode == 'full' && inputs.external_verification }}")
        worker_count = len(jobs["recon-node"]["strategy"]["matrix"]["group"])
        for mode, expected, screenshots in (("full", worker_count, True), ("bounded-probe", 1, False),
                                             ("collect", None, False)):
            with self.subTest(mode=mode):
                env = dict(os.environ, LOAD_MODE=mode, SCREENSHOTS=str(screenshots).lower(),
                           FEATURE_PACKET_CLASSIFICATION="false", BOOKSHOP="false",
                           REPORT_EXTERNAL_VERIFICATION=str(mode == "full").lower())
                output = subprocess.check_output(["bash", "-eu", "-c",
                    'python() { printf "%s\\n" "$@"; }\n' + step["run"]], env=env, text=True)
                args = output.splitlines()
                self.assertEqual(args[args.index("--load-mode") + 1], mode)
                self.assertEqual("--load-screenshots" in args, screenshots)
                self.assertEqual("--no-load-screenshots" in args, not screenshots)
                self.assertIn("--no-feature-discovery", args)
                self.assertEqual("--report-external-verification" in args, mode == "full")
                self.assertEqual("--no-report-external-verification" in args, mode != "full")
                if expected is None:
                    self.assertNotIn("--load-workers", args)
                else:
                    self.assertEqual(int(args[args.index("--load-workers") + 1]), expected)

    def test_sharded_full_report_separates_load_from_url_counts_and_previous_run(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "targets.txt").write_text(HOST + "\n")
            results = work / "results"
            results.mkdir()
            # Preserve a pre-telemetry report containing a probe that returned 200.
            (results / "httpx_results_00.json").write_text(json.dumps({"url": "https://" + HOST, "status_code": 200}))
            (results / (HOST + "_katana_00.txt")).write_text("https://" + HOST + "\n")
            def report(directory, **options):
                return build_advanced_excel_report(workspace=work, output_dir=work / directory,
                                                   offline=True, include_excel=False, **options)

            previous = report("previous_report")
            self.assertNotIn("requestLoad", read_dashboard(previous)[0])
            for shard, rows in {
                "katana_00": [attempt("katana", "navigation", 0, 3, 200)],
                "katana_01": [attempt("katana", "next", 3, 5, 503)],
                "js-download_01": [attempt("js-download", "asset", 1, 4, 429),
                                   attempt("js-download", "out-of-scope", 1, 5, 200, "outside.example")],
            }.items():
                (results / f"request_load_{shard}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            current, prior = read_dashboard(report("reports", load_mode="full", load_screenshots=True, load_workers=2))
            load = current["requestLoad"]
            self.assertEqual(current["executionOptions"],
                             {"mode": "full", "screenshots": True, "externalVerification": None,
                              "featurePacketClassification": None})
            self.assertEqual((load["requests"], load["peak"], load["peakAtMs"]), (3, 2, EPOCH_US // 1000 + 1000))
            self.assertEqual({r["tool"]: r["count"] for r in load["atPeak"]}, {"katana": 1, "js-download": 1})
            self.assertEqual((load["http429"], load["http5xx"]), (1, 1))
            self.assertEqual([row["host"] for row in load["hosts"]], [HOST])
            self.assertIn("gowitness", load["unmeasuredTools"])
            self.assertTrue(load["partial"])
            self.assertGreater(load["missingShards"], 0)
            self.assertEqual(current["responseStatusCounts"], {"200": 1})
            self.assertNotIn("requestLoad", prior)

    def test_archive_run_knows_zero_but_missing_full_intervals_are_unknown(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "targets.txt").write_text(HOST + "\n")
            results = work / "results"
            results.mkdir()
            archive = render(HOST, results, work / "archives.html")
            load = read_dashboard(archive)[0]["requestLoad"]
            self.assertEqual((load["state"], load["requests"]), ("archive-only", 0))
            full = build_advanced_excel_report(workspace=work, output_dir=work / "full",
                                               offline=True, include_excel=False, load_mode="full", load_workers=1)
            missing = read_dashboard(full)[0]["requestLoad"]
            self.assertEqual(missing["state"], "no-data")
            self.assertGreater(missing["missingShards"], 0)
