"""Run the production workflow shell steps on Linux with two offline collectors."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

import yaml

from local_run import unpack_report
from report_dashboard import read_dashboard

ROOT = Path(__file__).resolve().parents[1]


class WorkflowCollectTests(unittest.TestCase):
    def test_scope_collect_encrypt_merge_and_import(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/passive_recon.yml").read_text())["jobs"]
        steps = jobs["host-archives"]["steps"]
        scope = next(step["run"] for step in steps if step.get("id") == "scope")
        collect = next(step["run"] for step in steps if "SOURCE" in step.get("env", {}))
        report = next(step["run"] for step in jobs["host-report"]["steps"] if "SCAN_HOST" in step.get("env", {}))
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("host_inventory.py", "domain_scope.py", "local_review.py", "report_dashboard.py", "dashboard.html"):
                shutil.copyfile(ROOT / name, work / name)
            binaries = work / "bin"
            binaries.mkdir()
            fixtures = {"go": 'if [ "$1" = env ]; then pwd; fi',
                        "gau": 'test "$1" = docs.example && echo "https://docs.example/guide?private=1"',
                        "waybackurls": 'test "$1" = -no-subs && read -r h && test "$h" = docs.example && echo "https://docs.example/guide"'}
            for name, commands in fixtures.items():
                script = binaries / name
                script.write_text("#!/bin/sh\n" + commands + "\n")
                script.chmod(0o700)
            gnupg = work / "gnupg"
            gnupg.mkdir(mode=0o700)
            step_output = work / "step-output"
            env = dict(os.environ, PATH=f"{binaries}:{os.environ['PATH']}", GNUPGHOME=str(gnupg),
                       TARGET_DOMAIN="docs.example", TARGET_DOMAINS="docs.example", SCAN_MODE="collect",
                       REPORT_PASSWORD="fixture-only", GITHUB_OUTPUT=str(step_output))
            def execute(script):
                result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=work, env=env,
                                        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.assertEqual(result.returncode, 0, result.stdout)

            execute(scope)
            self.assertEqual(step_output.read_text(), "host=docs.example\n")
            env["SCAN_HOST"] = "docs.example"
            archive = work / "archive"
            archive.mkdir()
            for source in jobs["host-archives"]["strategy"]["matrix"]["source"]:
                env["SOURCE"] = source
                execute(collect)
                (work / f"{source}.gpg").rename(archive / f"{source}.gpg")
            execute(report)
            with ZipFile(work / "download.zip", "w") as bundle:
                bundle.write(work / "passive_recon_report_secured.zip", "passive_recon_report_secured.zip")
            dest = work / "extracted"
            dest.mkdir()
            report = unpack_report(work / "download.zip", dest, env["REPORT_PASSWORD"])
            [snapshot] = read_dashboard(report)
            self.assertEqual(snapshot["scope"], ["docs.example"])
            self.assertEqual([row[0] for row in snapshot["urls"]], ["https://docs.example/guide"])
            self.assertEqual(snapshot["urls"][0][4], "gau, waybackurls")
