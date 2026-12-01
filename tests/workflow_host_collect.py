"""Exercise the production single-host shell with offline fixtures only."""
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
    def test_scope_source_failures_encrypt_compare_and_import(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/passive_recon.yml").read_text())["jobs"]
        steps = jobs["host-archives"]["steps"]
        scope = next(step["run"] for step in steps if step.get("id") == "scope")
        collect = next(step["run"] for step in steps if "SOURCE" in step.get("env", {}))
        report_steps = jobs["host-report"]["steps"]
        history = next(step["run"] for step in report_steps if step.get("id") == "history")
        generate = next(step["run"] for step in report_steps if step.get("id") == "report")
        self.assertIn("always()", jobs["host-report"]["if"])
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("host_inventory.py", "host_archive_sources.py", "host_archive_history.py"):
                shutil.copyfile(ROOT / name, work / name)
            binaries = work / "bin"
            binaries.mkdir()
            fixtures = {
                "go": 'if [ "$1" = env ]; then pwd; fi',
                "gau": 'test "$1" = docs.example && echo "https://docs.example/guide?private=secretvalue"\n'
                       'if [ -n "$SECOND" ]; then echo "https://docs.example/guide?sort=anothersecret"; fi',
                "waybackurls": 'test "$1" = -no-subs && read -r h && test "$h" = docs.example && echo "https://docs.example/guide"\nexit 2',
                "gh": """if [ "$1" = "run" ]; then
  cp prior.gpg "${9}/checkpoint.gpg"
elif [ -z "$SECOND" ]; then echo '{"artifacts":[]}'
elif echo "$2" | grep -q 'artifacts?'; then
  name=${2#*name=}; name=${name%%&*}
  printf '{"artifacts":[{"name":"%s","expired":false,"size_in_bytes":100,"workflow_run":{"id":1,"head_branch":"main"}}]}' "$name"
else
  echo '{"id":1,"event":"workflow_dispatch","head_branch":"main","path":".github/workflows/passive_recon.yml","status":"completed","conclusion":"success","repository":{"full_name":"owner/repo"},"head_repository":{"full_name":"owner/repo"}}'
fi"""
            }
            for name, commands in fixtures.items():
                script = binaries / name
                script.write_text("#!/bin/sh\n" + commands + "\n")
                script.chmod(0o700)
            gnupg = work / "gnupg"
            gnupg.mkdir(mode=0o700)
            step_output = work / "step-output"
            env = dict(os.environ, PATH=f"{binaries}:{os.environ['PATH']}", PYTHONPATH=str(ROOT), GNUPGHOME=str(gnupg),
                       TARGET_DOMAIN="docs.example", TARGET_DOMAINS="docs.example", SCAN_MODE="collect",
                       REPORT_PASSWORD="fixture-only", GITHUB_OUTPUT=str(step_output), GITHUB_REPOSITORY="owner/repo",
                       GITHUB_RUN_ID="1", BASELINE_STATE="none")
            def execute(script):
                result = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=work, env=env,
                                        text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout)

            execute(scope)
            self.assertEqual(step_output.read_text(), "host=docs.example\n")
            env["SCAN_HOST"] = "docs.example"
            archive = work / "archive"
            archive.mkdir()
            for iteration in range(2):
                if iteration:
                    env.update(SECOND="1", GITHUB_RUN_ID="2", BASELINE_STATE="found")
                execute(history)
                self.assertIn("state=" + env["BASELINE_STATE"], step_output.read_text())
                self.assertEqual((work / "previous.json").exists(), bool(iteration))
                # One collector succeeds, another emits usable data before failing.
                # The two missing artifacts must not suppress the report.
                for source in ("gau", "waybackurls"):
                    env["SOURCE"] = source
                    execute(collect)
                    (work / f"{source}.gpg").replace(archive / f"{source}.gpg")
                execute(generate)
                (work / "checkpoint.gpg").replace(work / "prior.gpg")
                for shard in (work / "inventory").glob("*.json"):
                    self.assertNotIn("secretvalue", shard.read_text())
                bundle = work / "download.zip"
                with ZipFile(bundle, "w") as packed:
                    packed.write(work / "passive_recon_report_secured.zip", "passive_recon_report_secured.zip")
                dest = work / f"extracted-{iteration}"
                dest.mkdir()
                report = unpack_report(bundle, dest, env["REPORT_PASSWORD"])
                [snapshot] = read_dashboard(report)
                recon = snapshot["archiveRecon"]
                self.assertEqual(snapshot["scope"], ["docs.example"])
                self.assertEqual([row[0] for row in snapshot["urls"]], ["https://docs.example/guide"])
                self.assertEqual({s["name"]: s["state"] for s in recon["sources"]}, {
                    "gau":"ok", "waybackurls":"partial", "wayback-cdx":"failed", "crt-sh":"failed"})
                self.assertNotIn("anothersecret", report.read_text())
                if iteration:
                    self.assertEqual(recon["comparison"]["state"], "compared")
                    self.assertEqual([v["keys"] for v in recon["comparison"]["newSignatures"]], [["sort"]])
                else:
                    self.assertEqual(recon["comparison"]["state"], "no_baseline")
                for f in (work / "inventory").glob("*.json"):
                    f.unlink()
                (work / "passive_recon_report_secured.zip").unlink()

    def test_broad_workflow_with_exclusions_stops_before_any_collector(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/passive_recon.yml").read_text())["jobs"]
        script = next(s["run"] for s in jobs["subdomain-discovery"]["steps"] if "TARGET_DOMAINS" in s.get("env", {}))
        with TemporaryDirectory() as tmp:
            for policy in ("*.example.test\n  !private.example.test", "# PrOgRaM : one\napp.example.test"):
                with self.subTest(policy=policy):
                    result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp, env=dict(os.environ,
                        TARGET_DOMAINS=policy), capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((Path(tmp) / "targets.txt").exists())
