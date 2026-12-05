"""Exercise Actions dispatch, routing and archive reporting with offline fixtures."""
import json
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
    def test_general_discovery_uses_full_opt_in_and_only_collected_pages(self):
        workflow = yaml.load((ROOT / ".github/workflows/passive_recon.yml").read_text(), Loader=yaml.BaseLoader)
        option = workflow["on"]["workflow_dispatch"]["inputs"]["feature_packet_classification"]
        self.assertEqual((option["type"], option["default"]), ("boolean", "false"))
        enabled_expr = "${{ inputs.mode == 'full' && inputs.feature_packet_classification }}"
        collector = next(step for step in workflow["jobs"]["recon-node"]["steps"]
                         if "./collect_urls.sh" in step.get("run", ""))
        self.assertEqual(collector["env"]["FEATURE_PACKET_CLASSIFICATION"], enabled_expr)
        steps = workflow["jobs"]["excel-reporter"]["steps"]
        report = next(step for step in steps if "txt_to_excel.py" in step.get("run", ""))
        self.assertEqual(report["env"]["FEATURE_PACKET_CLASSIFICATION"], enabled_expr)
        for general in ("false", "true"):
            result = subprocess.run(["bash", "-e", "-c", 'python() { echo "$@"; }\n' + report["run"]],
                                    env=dict(os.environ, FEATURE_PACKET_CLASSIFICATION=general,
                                             RUNNER_TEMP="/tmp"),
                                    capture_output=True, text=True, check=True)
            self.assertNotIn("--feature-walk", result.stdout.split())
            self.assertEqual("--feature-discovery" in result.stdout.split(), general == "true")

    def test_dispatch_uses_one_scope_for_all_modes(self):
        workflow = yaml.load((ROOT / ".github/workflows/passive_recon.yml").read_text(), Loader=yaml.BaseLoader)
        inputs = workflow["on"]["workflow_dispatch"]["inputs"]
        self.assertFalse(any("domain" in field.lower() for field in inputs))
        self.assertEqual(inputs["mode"]["default"], "full")
        self.assertEqual(set(inputs["mode"]["options"]), {"full", "collect", "bounded-probe"})
        self.assertEqual(inputs["external_verification"]["type"], "boolean")
        self.assertEqual(inputs["external_verification"]["default"], "false")

        jobs = workflow["jobs"]
        route = next(step for step in jobs["target-scope"]["steps"] if step.get("id") == "route")
        self.assertEqual(route["env"]["TARGET_DOMAINS"], "${{ secrets.TARGET_DOMAINS }}")
        self.assertEqual(route["env"]["SCAN_MODE"], "${{ inputs.mode }}")
        for name in ("host-archives", "host-report"):
            job = jobs[name]
            self.assertIn("archives", job["if"])
            self.assertIn("needs.target-scope.outputs.hosts", job["strategy"]["matrix"]["host"])
            scope = next(step for step in job["steps"] if step.get("id") == "scope")
            self.assertEqual(scope["env"]["SCOPE_INDEX"], "${{ matrix.host }}")
            self.assertEqual(scope["env"]["TARGET_DOMAINS"], route["env"]["TARGET_DOMAINS"])
        self.assertIn("repository", jobs["subdomain-discovery"]["if"])
        upload = next(s["with"]["name"] for s in jobs["host-archives"]["steps"]
                      if s.get("uses", "").startswith("actions/upload-artifact"))
        pattern = next(s["with"]["pattern"] for s in jobs["host-report"]["steps"]
                       if s.get("uses", "").startswith("actions/download-artifact"))
        self.assertIn("${{ matrix.host }}", upload)
        self.assertEqual(pattern, upload.replace("${{ matrix.source }}", "*"))

        with TemporaryDirectory() as tmp:
            output = Path(tmp, "output")
            for mode, targets, expected in (
                ("full", "docs.example", "repository"),
                ("bounded-probe", "docs.example", "repository"),
                ("collect", "docs.example", "archives"),
                ("collect", "one.example\ntwo.example", "repository"),
                ("collect", "# program: Docs\none.example\ntwo.example", "archives"),
            ):
                with self.subTest(mode=mode, targets=targets):
                    output.write_text("")
                    env = dict(os.environ, TARGET_DOMAINS=targets, SCAN_MODE=mode, GITHUB_OUTPUT=str(output))
                    process = subprocess.run(["bash", "-e", "-c", route["run"]], cwd=ROOT, env=env,
                                             capture_output=True, text=True, timeout=10)
                    self.assertEqual(process.returncode, 0, process.stderr)
                    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
                    self.assertEqual(outputs["route"], expected)
                    self.assertNotIn(".example", output.read_text())
                    if expected == "archives":
                        expected_indices = [0, 1] if targets.startswith("# program") else [0]
                        self.assertEqual(json.loads(outputs["hosts"]), expected_indices)

    def test_optional_ai_review_only_runs_between_report_generation_and_packaging(self):
        workflow = yaml.load((ROOT / ".github/workflows/passive_recon.yml").read_text(), Loader=yaml.BaseLoader)
        option = workflow["on"]["workflow_dispatch"]["inputs"]["ai_report_review"]
        self.assertEqual((option["type"], option["default"]), ("boolean", "false"))
        for job, generator in (("host-report", "host_inventory.py report"),
                               ("excel-reporter", "txt_to_excel.py")):
            with self.subTest(job=job):
                steps = workflow["jobs"][job]["steps"]
                generation = next(i for i, step in enumerate(steps) if generator in step.get("run", ""))
                review = next(i for i, step in enumerate(steps) if "report_quality_review.py" in step.get("run", ""))
                package = next(i for i, step in enumerate(steps)
                               if "zip -" in step.get("run", "") and "passive_recon_report_secured.zip" in step["run"]
                               and i > generation)
                self.assertLess(generation, review)
                self.assertLess(review, package)
                self.assertEqual(steps[review]["if"], "inputs.ai_report_review")
                self.assertEqual(steps[review]["continue-on-error"], "true")
                for key in ("PASSIVE_REPORT_REVIEW_ORIGIN", "PASSIVE_REPORT_REVIEW_TOKEN"):
                    self.assertEqual(steps[review]["env"][key], "${{ secrets." + key + " }}")
                    self.assertFalse(any(key in step.get("env", {}) for i, step in enumerate(steps) if i != review))

    def test_scope_source_failures_encrypt_compare_and_import(self):
        jobs = yaml.safe_load((ROOT / ".github/workflows/passive_recon.yml").read_text())["jobs"]
        steps = jobs["host-archives"]["steps"]
        scope = next(step["run"] for step in steps if step.get("id") == "scope")
        collect = next(step["run"] for step in steps if "SOURCE" in step.get("env", {}))
        report_steps = jobs["host-report"]["steps"]
        history = next(step["run"] for step in report_steps if step.get("id") == "history")
        generate = next(step["run"] for step in report_steps if step.get("id") == "report")
        package = next(step["run"] for step in report_steps if step.get("id") == "pack_report")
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
            # Use genuine symmetric encryption without starting an agent or caching the fixture password.
            (gnupg / "gpg.conf").write_text("no-symkey-cache\ns2k-count 16777216\n")
            step_output = work / "step-output"
            env = dict(os.environ, PATH=f"{binaries}:{os.environ['PATH']}", PYTHONPATH=str(ROOT), GNUPGHOME=str(gnupg),
                       TARGET_DOMAINS="docs.example", SCAN_MODE="collect", SCOPE_INDEX="0",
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
                outputs = dict(line.split("=", 1) for line in step_output.read_text().splitlines())
                env["REPORT_FILE"] = outputs["file"]
                execute(package)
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
            shutil.copyfile(ROOT / "host_inventory.py", Path(tmp, "host_inventory.py"))
            for policy in ("*.example.test\n  !private.example.test", "# PrOgRaM : one\napp.example.test"):
                with self.subTest(policy=policy):
                    result = subprocess.run(["bash", "-e", "-c", script], cwd=tmp, env=dict(os.environ,
                        TARGET_DOMAINS=policy, PYTHONPATH=str(ROOT)), capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((Path(tmp) / "targets.txt").exists())
