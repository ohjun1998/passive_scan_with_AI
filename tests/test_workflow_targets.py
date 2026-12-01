import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from domain_scope import repository_targets, workflow_archive_hosts


ROOT = Path(__file__).resolve().parents[1]


class WorkflowTargetTests(unittest.TestCase):
    def test_repository_modes_share_one_list(self):
        entries = "# memo\nDocs.Example.\n*.assets.example\ndocs.example\n"
        self.assertEqual(repository_targets(entries), ["*.assets.example", "docs.example"])
        for mode in ("full", "bounded-probe", "collect"):
            with self.subTest(mode=mode):
                self.assertEqual(workflow_archive_hosts(entries, mode), [])
        self.assertEqual(workflow_archive_hosts("only.example", "full"), [])
        self.assertEqual(workflow_archive_hosts("only.example", "bounded-probe"), [])
        self.assertEqual(workflow_archive_hosts("*.example.org", "collect"), [])

    def test_single_exact_collect_uses_normalized_host(self):
        entries = "Docs.Example.\n# memo\nhttps://docs.example/\n"
        self.assertEqual(workflow_archive_hosts(entries, "collect"), ["docs.example"])

    def test_structured_collect_keeps_permitted_explicit_seeds(self):
        entries = ("!global.example.org\n# program: One\napi.example.org\napp.example.org\n"
                   "global.example.org\n*.assets.example.org\n!api.example.org\n"
                   "# program: Two\na.example.net\n*.example.net\n")
        self.assertEqual(workflow_archive_hosts(entries, "collect"), ["a.example.net", "app.example.org"])
        for mode in ("full", "bounded-probe"):
            with self.assertRaises(ValueError):
                workflow_archive_hosts(entries, mode)
        with self.assertRaises(ValueError):
            repository_targets(entries)

    def test_unusable_or_ambiguous_scope_fails_before_collection(self):
        invalid = ("", "# memo", "docs.example\nmal formed", "docs.example\n!bad input",
                   "# program: One\n*.example.org", "docs.example\n!docs.example",
                   "# program: One\napp.example.org\n# program: Two\n*.example.org")
        for entries in invalid:
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                workflow_archive_hosts(entries, "collect")
        with self.assertRaises(ValueError):
            workflow_archive_hosts("docs.example", "invalid")

    def test_only_indices_cross_jobs_and_real_host_stays_in_the_local_step(self):
        with TemporaryDirectory() as tmp:
            output = Path(tmp) / "step-output"
            def run(command, entries, **overrides):
                output.write_text("")
                env = dict(os.environ, TARGET_DOMAINS=entries, SCAN_MODE="collect", GITHUB_OUTPUT=str(output))
                env.update(overrides)
                result = subprocess.run([sys.executable, str(ROOT / "host_inventory.py"), command],
                                        env=env, capture_output=True, text=True)
                return result.returncode, output.read_text()

            entries = "# program: Store\nz.example\na.example"
            self.assertEqual(run("route", entries), (0, "route=archives\nhosts=[0,1]\n"))
            self.assertEqual(run("scope", entries, SCOPE_INDEX="1"), (0, "host=z.example\n"))
            for bad_index in ("-1", "2", "1.0", ""):
                with self.subTest(index=bad_index):
                    self.assertEqual(run("scope", entries, SCOPE_INDEX=bad_index), (1, ""))
            self.assertEqual(run("route", "a.example\nb.example"), (0, "route=repository\nhosts=[]\n"))
            at_limit = "# program: Store\n" + "\n".join(f"h{i}.example" for i in range(64))
            self.assertEqual(run("route", at_limit)[0], 0)
            self.assertEqual(run("route", at_limit + "\nextra.example"), (1, ""))
