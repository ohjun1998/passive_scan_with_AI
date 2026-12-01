import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import secret_findings


QA = "ghp_fixtureOnly"


def line(detector, raw):
    return json.dumps({"SourceMetadata": {"Data": {"Filesystem": {"file": "/saved/app.js"}}},
                       "DetectorName": detector, "Raw": raw, "Verified": True}) + "\n"


class SecretTests(unittest.TestCase):
    def test_off_never_reads_token_or_verifies_finding(self):
        for env in ({}, {"EXTERNAL_VERIFICATION": "false", "QA_VERIFICATION_TOKEN": QA}):
            verify = Mock()
            out = io.StringIO()
            secret_findings.summarize([line("Github", QA)], out, secret_findings.configured_qa_token(env), verify)
            verify.assert_not_called()
            self.assertEqual(out.getvalue(), "app.js\tGithub\t미검증\n")

    def test_on_only_checks_registered_github_token_and_caches_across_files(self):
        verify = Mock(return_value="검증됨 (등록한 QA 토큰)")
        token = secret_findings.configured_qa_token({"EXTERNAL_VERIFICATION": "true", "QA_VERIFICATION_TOKEN": QA})
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            os.mkdir(work / "results")
            for name in ("one", "two"):
                (work / "results" / f"{name}_js_files_00").mkdir()
            binary = work / "fixture-scanner"
            binary.write_text("#!/bin/sh\ncat <<'END'\n" +
                              "".join(line(detector, raw) for detector, raw in
                                      [("Other", QA), ("Github", QA + "extra"), ("Github", QA)]) + "END\n")
            binary.chmod(0o700)
            previous = Path.cwd()
            self.addCleanup(os.chdir, previous)
            os.chdir(work)
            with patch.dict(os.environ, EXTERNAL_VERIFICATION="true", QA_VERIFICATION_TOKEN=token), \
                 patch("sys.argv", ["secret_findings.py", "00"]), \
                 patch.object(secret_findings, "verify_qa_token", verify), \
                 patch.object(secret_findings, "offline_command", return_value=[str(binary)]):
                secret_findings.main()
            expected = "app.js\tOther\t미검증\napp.js\tGithub\t미검증\napp.js\tGithub\t검증됨 (등록한 QA 토큰)\n"
            for name in ("one", "two"):
                self.assertEqual((work / "results" / f"{name}_trufflehog_00.txt").read_text(), expected)
            verify.assert_called_once_with(token)
            self.assertFalse(list(work.glob("results/*.json")))

    def test_authentication_binds_configured_token_to_fixed_https_destination(self):
        for code, expected in [(200, "검증됨"), (401, "인증 거부"), (302, "판정 보류"), (429, "판정 보류")]:
            with self.subTest(code=code), patch.object(secret_findings, "HTTPSConnection") as connect:
                conn = connect.return_value
                conn.getresponse.return_value.__enter__.return_value.status = code
                self.assertTrue(secret_findings.verify_qa_token(QA).startswith(expected))
                connect.assert_called_once_with("api.github.com", timeout=5)
                conn.request.assert_called_once_with("GET", "/user", headers={
                    "Authorization": "Bearer " + QA, "User-Agent": "passive-scan-qa"})
                conn.close.assert_called_once()

    def test_reject_invalid_settings_and_isolate_offline_scanner(self):
        for env in ({"EXTERNAL_VERIFICATION": "yes"}, {"EXTERNAL_VERIFICATION": "true"},
                    {"EXTERNAL_VERIFICATION": "true", "QA_VERIFICATION_TOKEN": "unrelated"}):
            with self.assertRaises(ValueError):
                secret_findings.configured_qa_token(env)
        with patch.object(secret_findings.shutil, "which", return_value="/usr/local/bin/trufflehog"), \
             patch.object(secret_findings.os, "getuid", return_value=1001, create=True), \
             patch.object(secret_findings.os, "getgid", return_value=1001, create=True), \
             patch.object(secret_findings.os, "geteuid", return_value=1001, create=True):
            command = secret_findings.offline_command(Path("results/saved"))
        self.assertEqual(command[:5], ["sudo", "-n", "unshare", "--net", "--"])
        for flag in ("--reuid=1001", "--regid=1001", "--no-new-privs", "--no-update", "--no-verification"):
            self.assertIn(flag, command)
        self.assertNotIn("--only-verified", command)
