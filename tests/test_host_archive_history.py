from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from host_archive_history import WORKFLOW, artifact_name, latest_compatible, restore


class HistoryArtifactTests(unittest.TestCase):
    def test_key_hides_host_changes_with_relevant_rules_only(self):
        rules = "*.example.test"
        key = artifact_name("app.example.test", rules, "test")
        self.assertNotIn("example", key)
        self.assertEqual(key, artifact_name("app.example.test", rules + "\nother.test", "test"))
        self.assertNotEqual(key, artifact_name("app.example.test", rules + "\n!blog.example.test", "test"))
        self.assertNotEqual(key, artifact_name("api.example.test", rules, "test"))

    def test_reject_expired_other_workflows_pr_branches_and_future_runs(self):
        repo, key = "owner/repo", "hashed-checkpoint"
        def artifact(n, **extra):
            return {"name": key, "expired": False, "size_in_bytes": 100,
                    "workflow_run": {"id": n, "head_branch": "main"}, **extra}
        def api(route):
            if "/actions/artifacts?" in route:
                return {"artifacts": [artifact(5), artifact(6), artifact(7), artifact(8), artifact(9, expired=True),
                                      artifact(10), artifact(11)]}
            ident = int(route.split("/")[-1])
            self.assertIn(ident, {5, 6, 7, 8})
            return {"id": ident, "repository": {"full_name": repo}, "head_repository": {"full_name": repo},
                    "head_branch": "main", "status": "completed", "conclusion": "failure" if ident == 6 else "success",
                    "path": WORKFLOW if ident != 7 else ".github/workflows/other.yml",
                    "event": "pull_request" if ident == 8 else "workflow_dispatch"}
        self.assertEqual(latest_compatible(repo, key, 10, api), 5)

    def test_incomplete_restore_does_not_reuse_previous_file(self):
        with TemporaryDirectory() as tmp:
            dest = Path(tmp) / "previous.json"
            dest.write_text("{}")
            with patch("host_archive_history.latest_compatible", side_effect=ValueError):
                self.assertEqual(restore("test/repo", "key", 100, "pass", dest), "unavailable")
            self.assertFalse(dest.exists())
