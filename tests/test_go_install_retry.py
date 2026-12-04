"""Exercise dependency-install recovery with fake Go processes and no network calls."""
import contextlib
import io
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

import yaml

from telemetry import go_retry, install_http_tool


MODULE = "example.test/tool@v1.0.0"


def result(code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(["go", "install", MODULE], code, stdout, stderr)


class GoInstallRetryTests(unittest.TestCase):
    def test_success_preserves_command_directory_and_environment(self):
        environment = {"GOWORK": "off", "GOSUMDB": "sum.golang.org", "GOPROXY": "https://proxy.golang.org,direct"}
        with patch.object(go_retry.subprocess, "run", return_value=result(stdout="done\n")) as run, \
                patch.object(go_retry.time, "sleep") as sleep, contextlib.redirect_stdout(io.StringIO()):
            go_retry.run_go(["install", "-mod=readonly", "./cmd/katana"], cwd=Path("source"), env=environment)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["go", "install", "-mod=readonly", "./cmd/katana"])
        self.assertEqual(kwargs["cwd"], Path("source"))
        self.assertEqual(kwargs["env"], environment)
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertNotIn("GODEBUG", environment)
        sleep.assert_not_called()

    def test_download_json_error_in_stdout_is_retried_without_polluting_json(self):
        failure = json.dumps({"Error": "read https://proxy.golang.org/x.zip: unexpected EOF"})
        metadata = '{"Path":"example.test/tool","Version":"v1.0.0","Sum":"h1:verified"}\n'
        stdout = io.StringIO()
        with patch.object(go_retry.subprocess, "run", side_effect=[result(1, failure), result(stdout=metadata)]) as run, \
                patch.object(go_retry.time, "sleep") as sleep, contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(io.StringIO()):
            returned = go_retry.run_go(["mod", "download", "-json", MODULE], capture_stdout=True)
        self.assertEqual(returned, metadata)
        self.assertEqual(json.loads(returned)["Sum"], "h1:verified")
        self.assertEqual(stdout.getvalue(), "")
        self.assertEqual(run.call_count, 2)
        sleep.assert_called_once_with(go_retry.RETRY_DELAYS[0])

    def test_http2_retry_changes_transport_only_and_preserves_parent_environment(self):
        environment = {"GODEBUG": "x509sha1=1,http2client=1", "GOWORK": "off", "GOSUMDB": "sum.golang.org"}
        failure = "read https://proxy.golang.org/x.zip: stream error: stream ID 1; INTERNAL_ERROR; received from peer"
        environments = []
        outcomes = iter([result(1, stderr=failure), result()])
        def run_fake(*args, **kwargs):
            environments.append(dict(kwargs["env"]))
            return next(outcomes)

        with patch.object(go_retry.subprocess, "run", side_effect=run_fake), \
                patch.object(go_retry.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
            go_retry.run_go(["install", MODULE], env=environment)
        first, second = environments
        self.assertEqual(first["GODEBUG"], "x509sha1=1,http2client=1")
        values = dict(item.split("=", 1) for item in second["GODEBUG"].split(","))
        self.assertEqual(values, {"x509sha1": "1", "http2client": "0"})
        self.assertEqual(second["GOWORK"], "off")
        self.assertEqual(second["GOSUMDB"], "sum.golang.org")
        self.assertEqual(environment["GODEBUG"], "x509sha1=1,http2client=1")

    def test_sum_database_transport_failure_is_retried(self):
        failure = "verifying module: reading https://sum.golang.org/lookup/x: stream error: stream ID 85; INTERNAL_ERROR; received from peer"
        with patch.object(go_retry.subprocess, "run", side_effect=[result(1, stderr=failure), result()]) as run, \
                patch.object(go_retry.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
            go_retry.run_go(["install", MODULE])
        self.assertEqual(run.call_count, 2)
        self.assertNotEqual(run.call_args_list[1].kwargs["env"].get("GOSUMDB"), "off")

    def test_connection_reset_is_retried(self):
        for failure in (
            "go: downloading example.test/tool: connection reset by peer",
            "go: invalid version: git ls-remote: connection reset by peer",
        ):
            with self.subTest(failure=failure), \
                    patch.object(go_retry.subprocess, "run", side_effect=[result(1, stderr=failure), result()]) as run, \
                    patch.object(go_retry.time, "sleep"), contextlib.redirect_stderr(io.StringIO()):
                go_retry.run_go(["install", MODULE])
            self.assertEqual(run.call_count, 2)

    def test_retry_exhaustion_preserves_the_original_failure(self):
        failure = "read https://proxy.golang.org/x.zip: i/o timeout"
        with patch.object(go_retry.subprocess, "run", return_value=result(1, stderr=failure)) as run, \
                patch.object(go_retry.time, "sleep") as sleep, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(subprocess.CalledProcessError) as raised:
                go_retry.run_go(["install", MODULE])
        self.assertEqual(run.call_count, 3)
        self.assertEqual(sleep.call_args_list, [call(delay) for delay in go_retry.RETRY_DELAYS])
        self.assertEqual(raised.exception.returncode, 1)
        self.assertIn("i/o timeout", raised.exception.stderr)

    def test_permanent_failures_are_not_retried(self):
        failures = [
            "./main.go:7: undefined: MissingSymbol",
            "verifying module: checksum mismatch\nSECURITY ERROR\nstream error: INTERNAL_ERROR",
            "go: errors parsing go.mod: unknown directive",
        ]
        for failure in failures:
            with self.subTest(failure=failure), \
                    patch.object(go_retry.subprocess, "run", return_value=result(1, stderr=failure)) as run, \
                    patch.object(go_retry.time, "sleep") as sleep, contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(subprocess.CalledProcessError):
                    go_retry.run_go(["install", MODULE])
                run.assert_called_once()
                sleep.assert_not_called()

    def test_environment_defaults_are_inherited_without_disabling_verification(self):
        with patch.dict(os.environ, {"GOWORK": "off", "GOSUMDB": "sum.golang.org"}), \
                patch.object(go_retry.subprocess, "run", return_value=result()) as run:
            go_retry.run_go(["install", MODULE])
        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment["GOWORK"], "off")
        self.assertEqual(environment["GOSUMDB"], "sum.golang.org")

    @unittest.skipIf(os.name == "nt", "Executable fixture uses a POSIX shebang")
    def test_direct_helper_cli_invokes_go_without_a_shell(self):
        root = Path(__file__).resolve().parents[1]
        with TemporaryDirectory() as tmp:
            fake_go = Path(tmp) / "go"
            fake_go.write_text("#!" + sys.executable + "\nimport json,sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
            fake_go.chmod(0o755)
            completed = subprocess.run(
                [sys.executable, str(root / "telemetry" / "go_retry.py"), "install", MODULE],
                env={**os.environ, "PATH": tmp + os.pathsep + os.environ["PATH"]},
                capture_output=True, text=True, check=True,
            )
        self.assertEqual(json.loads(completed.stdout), ["install", MODULE])

    def test_installer_cli_can_import_the_shared_runner(self):
        root = Path(__file__).resolve().parents[1]
        completed = subprocess.run(
            [sys.executable, str(root / "telemetry" / "install_http_tool.py"), "--help"],
            capture_output=True, text=True, check=True,
        )
        self.assertIn("katana", completed.stdout)
        self.assertIn("httpx", completed.stdout)

    def test_workflow_routes_each_go_install_through_retry_helper(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / ".github" / "workflows" / "passive_recon.yml").read_text(encoding="utf-8")
        jobs = yaml.safe_load(source)["jobs"]
        install_steps = [step["run"] for job in jobs.values() for step in job.get("steps", [])
                         if "run" in step and "telemetry/go_retry.py install" in step["run"]]
        for tool in ["subfinder", "gau", "waybackurls", "jsluice", "gowitness"]:
            with self.subTest(tool=tool):
                self.assertTrue(any(tool in step for step in install_steps), tool)
        self.assertNotIn("go install ", source)
        self.assertNotIn("GOSUMDB: off", source)
        self.assertNotIn("GOSUMDB=off", source)


class InstrumentedInstallerTests(unittest.TestCase):
    def make_module(self, directory):
        filename = "pkg/engine/common/http.go"
        source = "package common\nfunc clientSetup() {\n\tclient.CheckRetry = policy()\n}\n"
        anchor = "\tclient.CheckRetry = policy()"
        path = Path(directory) / filename
        path.parent.mkdir(parents=True)
        path.write_text(source, encoding="utf-8")
        settings = ("v1.0.0", filename, "common", "client", anchor,
                    hashlib.sha256(source.encode()).hexdigest())
        metadata = {"Path": "github.com/projectdiscovery/katana", "Version": "v1.0.0",
                    "Sum": "h1:verified", "Dir": directory}
        return path, source, settings, metadata

    def test_pinned_source_is_patched_once_then_built_readonly(self):
        with TemporaryDirectory() as directory:
            path, source, settings, metadata = self.make_module(directory)
            def fake_go(args, **kwargs):
                if args[0] == "mod":
                    self.assertEqual(args, ["mod", "download", "-json", "github.com/projectdiscovery/katana@v1.0.0"])
                    self.assertTrue(kwargs["capture_stdout"])
                    return json.dumps(metadata)
                self.assertEqual(args, ["install", "-mod=readonly", "./cmd/katana"])
                self.assertEqual(kwargs["env"]["GOWORK"], "off")
                work = kwargs["cwd"]
                patched = (work / settings[1]).read_text(encoding="utf-8")
                self.assertEqual(patched.count("observeHTTPClients("), 1)
                self.assertLess(patched.index("observeHTTPClients("), patched.index(settings[4]))
                observer = (work / "pkg/engine/common/request_load_observer.go").read_text(encoding="utf-8")
                self.assertIn("package common", observer.splitlines())
                return ""

            with patch.dict(install_http_tool.TOOLS, {"katana": settings}), \
                    patch.object(install_http_tool, "run_go", side_effect=fake_go) as run:
                install_http_tool.install("katana")
            self.assertEqual(run.call_count, 2)
            self.assertEqual(path.read_text(encoding="utf-8"), source)

    def test_wrong_metadata_stops_before_patch_and_build(self):
        with TemporaryDirectory() as directory:
            path, source, settings, metadata = self.make_module(directory)
            for change in ({"Version": "v1.0.1"}, {"Path": "example.test/katana"}, {"Sum": ""}):
                with self.subTest(change=change), \
                        patch.dict(install_http_tool.TOOLS, {"katana": settings}), \
                        patch.object(install_http_tool, "run_go", return_value=json.dumps({**metadata, **change})) as run:
                    with self.assertRaisesRegex(ValueError, "verify"):
                        install_http_tool.install("katana")
                    run.assert_called_once()
                    self.assertEqual(path.read_text(encoding="utf-8"), source)

    def test_corrupted_source_or_missing_anchor_stops_before_build(self):
        with TemporaryDirectory() as directory:
            path, source, settings, metadata = self.make_module(directory)
            changed = source + "// changed\n"
            missing_anchor = source.replace(settings[4], "\tother()")
            for replacement, expected in ((changed, settings),
                                          (missing_anchor, (*settings[:-1], hashlib.sha256(missing_anchor.encode()).hexdigest()))):
                with self.subTest(replacement=replacement):
                    path.write_text(replacement, encoding="utf-8")
                    with patch.dict(install_http_tool.TOOLS, {"katana": expected}), \
                            patch.object(install_http_tool, "run_go", return_value=json.dumps(metadata)) as run:
                        with self.assertRaisesRegex(ValueError, "reviewed insertion point"):
                            install_http_tool.install("katana")
                        run.assert_called_once()
