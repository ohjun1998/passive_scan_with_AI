import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import local_run
from report_dashboard import read_dashboard
from test_dashboard import sample_workbook


def entry(url, status):
    return {"request": {"url": url, "headers": [{"name": "Cookie", "value": "COOKIE-SENTINEL"}],
                        "postData": {"text": "REQUEST-SENTINEL"}},
            "response": {"status": status, "content": {"text": "BODY-SENTINEL"}}}


class LocalRunTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "출력 공백"
        self.har = self.root / "브라우저 기록.har"
        sock = patch("socket.socket.connect", side_effect=AssertionError("Unexpected network access"))
        sock.start()
        self.addCleanup(sock.stop)

    def capture(self, *entries):
        self.har.write_text(json.dumps({"log": {"entries": entries}}), encoding="utf-8-sig")
        return local_run.run(self.har, self.output)

    def test_har_offline_capture_and_history(self):
        raw = "https://user:PASSWORD-SENTINEL@docs.example/안내?lang=ko#part"
        first = self.capture(entry(raw, 301), entry(raw, 200), entry("data:text/plain,skip", 200))
        self.assertEqual(read_dashboard(first)[0]["urls"][0][2], "200")
        self.assertEqual(read_dashboard(first)[0]["responseStatusCounts"], {"301": 1, "200": 1})
        text = first.read_text(encoding="utf-8")
        for secret in ["PASSWORD-SENTINEL", "BODY-SENTINEL", "COOKIE-SENTINEL", "REQUEST-SENTINEL"]:
            self.assertNotIn(secret, text)
        second = self.capture(entry(raw, 503))
        new, old = read_dashboard(second)
        self.assertEqual(new["changes"], [["https://docs.example/안내?lang=ko", "200", "503"]])
        self.assertEqual(old["urls"][0][2], "200")
        self.assertEqual(old["responseStatusCounts"], {"301": 1, "200": 1})
        third = self.capture(entry("https://different.example/", 0))
        self.assertEqual(len(read_dashboard(third)), 1)
        self.assertEqual(read_dashboard(third)[0]["urls"][0][2], "ProbeError")
        self.assertEqual(read_dashboard(third)[0]["responseStatusCounts"], {})

    def test_failed_final_attempt_does_not_erase_earlier_responses(self):
        url = "https://docs.example/path"
        output = self.capture(*(entry(url, status) for status in (200, 200, 403, 0, True)))
        run = read_dashboard(output)[0]
        self.assertEqual(run["responseStatusCounts"], {"200": 2, "403": 1})
        self.assertEqual([(r[0], r[2]) for r in run["urls"]], [(url, "ProbeError")])

    def test_optional_ai_and_unavailable_model(self):
        self.capture(entry("https://docs.example/", 200))
        self.har.write_text(json.dumps({"log": {"entries": [entry("https://docs.example/", 404)]}}))
        with patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.root / "cache")}), patch.object(
            local_run.local_review, "model_checks", side_effect=OSError
        ) as model:
            output = local_run.run(self.har, self.output, ai=True)
        self.assertEqual(model.call_count, 1)
        self.assertTrue(read_dashboard(output)[0]["reviewed"])
        self.assertTrue(output.with_name("dashboard.html").exists())

    def test_offline_raw_workspace(self):
        workspace = self.root / "원시 결과"
        results = workspace / "results"
        results.mkdir(parents=True)
        (workspace / "targets.txt").write_text("docs.example\n", encoding="utf-8")
        (results / "docs.example_gau_00.txt").write_text("https://docs.example/help\n", encoding="utf-8")
        probe = results / "httpx_results_00.json"
        probe.write_text('{"url":"https://docs.example/help","status_code":404}\n'
                         '{"url":"https://docs.example/help","status_code":200}\n')
        (workspace / "strike_out").mkdir()
        shutil.copyfile(probe, workspace / "strike_out" / probe.name)
        with patch("txt_to_excel.run_duckduckgo_dorking", side_effect=AssertionError), patch(
            "txt_to_excel.analyze_all_subdomains", side_effect=AssertionError
        ):
            output = local_run.run(workspace, self.output)
        self.assertTrue((output.parent / "recon_history.db").is_file())
        self.assertEqual(read_dashboard(output)[0]["urls"][0][2], "200")
        self.assertEqual(read_dashboard(output)[0]["responseStatusCounts"], {"404": 1, "200": 1})
        self.assertFalse((workspace / "reports").exists())

    def test_downloaded_zip_and_legacy_excel(self):
        source = self.root / "passive_recon_report_20261130_2100.xlsx"
        wb = sample_workbook()
        wb.save(source)
        wb.close()
        inner = self.root / "passive_recon_report_secured.zip"
        with ZipFile(inner, "w") as archive:
            archive.write(source, source.name)
            archive.writestr("screenshot_report/images/page.png", b"fixture")
            archive.writestr("screenshot_report/images/../../escape.png", b"invalid")
            archive.writestr("screenshot_report/images/CON.png", b"invalid")
        outer = self.root / "actions.zip"
        with ZipFile(outer, "w") as archive:
            archive.write(inner, inner.name)
        output = local_run.run(outer, self.output)
        run = read_dashboard(output)[0]
        self.assertEqual(run["images"], ["page.png"])
        self.assertFalse(list(self.output.rglob("escape.png")))
        self.assertEqual(len(run["urls"]), 2)
        again = local_run.run(output.parent, self.output)
        self.assertEqual(read_dashboard(again), [run])

    @unittest.skipUnless(shutil.which("zip"), "Info-ZIP is needed to create an encrypted fixture")
    def test_encrypted_input_and_atomic_failure(self):
        source = self.capture(entry("https://docs.example/", 200))
        fixture = self.root / "passive_recon_report_20261130_2100.html"
        shutil.copyfile(source, fixture)
        archive = self.root / "encrypted.zip"
        subprocess.run(["zip", "-q", "-P", "fixture-password", str(archive), fixture.name], cwd=self.root, check=True)
        before = set(self.output.iterdir())
        with self.assertRaises(RuntimeError):
            local_run.run(archive, self.output, password="invalid")
        self.assertEqual(set(self.output.iterdir()), before)
        result = local_run.run(archive, self.output, password="fixture-password")
        self.assertEqual(read_dashboard(result), read_dashboard(source))

    def test_empty_and_invalid_inputs(self):
        self.assertEqual(read_dashboard(self.capture())[0]["urls"], [])
        self.har.write_text("{}")
        before = set(self.output.iterdir())
        with self.assertRaises(ValueError):
            local_run.run(self.har, self.output)
        self.assertEqual(set(self.output.iterdir()), before)

    def test_cli_from_another_working_directory(self):
        self.har.write_text('{"log":{"entries":[]}}')
        actual = subprocess.run([sys.executable, str(Path(local_run.__file__).resolve()),
                                 str(self.har), "--output", str(self.output)],
                                cwd=self.root, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"},
                                capture_output=True, check=True)
        self.assertTrue(Path(actual.stdout.strip()).is_file())


if __name__ == "__main__":
    unittest.main()
