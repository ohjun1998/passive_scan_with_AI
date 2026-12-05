"""Verify the official CLI adapter and Cloud result boundary with offline fixtures."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from codex_cloud_review import (
    CloudReviewError,
    CloudSubmissionRejected,
    CloudTaskFailed,
    CodexCloudReview,
    RESULT_FILE,
)


TASK = "task_e_10abcbee2345"
TASK_URL = f"https://chatgpt.com/codex/tasks/{TASK}\n"
SIGNED_IN = subprocess.CompletedProcess([], 0, "", "Logged in using ChatGPT\n")
RECORDS = [
    {"id": "U51", "path": "/api/{value}", "parameters": ["id"], "status": "200"},
    {"id": "U52", "path": "/items", "parameters": [], "status": "unrecorded"},
]
DECISIONS = [
    {"id": "U52", "check": "obtain_evidence"},
    {"id": "U51", "check": "check_context"},
]
METRICS = {
    "totalUrls": 40, "observedUrls": 30, "missingStatus": 10,
    "duplicateUrls": 3, "clientErrors": 2, "serverErrors": 1,
}


def reply(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def result_diff(content):
    body = content.splitlines()
    return "\n".join([
        f"diff --git a/{RESULT_FILE} b/{RESULT_FILE}",
        "new file mode 100644",
        "index 0000000..9123abc",
        "--- /dev/null",
        f"+++ b/{RESULT_FILE}",
        f"@@ -0,0 +1,{len(body)} @@",
        *[f"+{line}" for line in body],
        "",
    ])


@patch("codex_cloud_review.shutil.which", return_value="/opt/bin/codex")
@patch("codex_cloud_review.subprocess.run")
class CodexCloudReviewTests(unittest.TestCase):
    def setUp(self):
        self.cloud = CodexCloudReview("review-environment", "maim")

    def test_submits_only_validated_metadata_through_stdin(self, run, _):
        run.side_effect = [SIGNED_IN, reply(TASK_URL)]
        blocked_env = dict(OPENAI_API_KEY="fake-api-key", CODEX_API_KEY="fake-codex-key",
                           CODEX_ACCESS_TOKEN="fake-access-token", CODEX_CLOUD_TASKS_MODE="mock",
                           CODEX_CLOUD_TASKS_BASE_URL="https://untrusted.example")
        with patch.dict("os.environ", {**blocked_env, "NO_COLOR": "0"}):
            self.assertEqual(self.cloud.submit(RECORDS), TASK)

        self.assertEqual(run.call_args_list[0].args[0], ["/opt/bin/codex", "login", "status"])
        sent = run.call_args_list[1]
        self.assertEqual(sent.args[0], ["/opt/bin/codex", "cloud", "exec", "--env", "review-environment",
                                          "--branch", "maim", "--attempts", "1", "-"])
        self.assertEqual(json.loads(sent.kwargs["input"].split("검토 데이터(JSON):\n", 1)[1]), {"records": RECORDS})
        self.assertIn(f"git add -N -- {RESULT_FILE}", sent.kwargs["input"])
        self.assertFalse(set(blocked_env) & sent.kwargs["env"].keys())
        self.assertEqual(sent.kwargs["env"]["NO_COLOR"], "1")
        self.assertFalse(Path(sent.kwargs["cwd"]).exists())
        self.assertTrue(sent.kwargs["capture_output"])

    def test_raw_urls_other_fields_and_duplicate_ids_are_rejected_before_cli(self, run, _):
        unsafe = deepcopy(RECORDS)
        unsafe[0]["path"] = "https://fixture.example/?token=never-send"
        extra = deepcopy(RECORDS)
        extra[0]["hostname"] = "fixture.example"
        for records in (unsafe, extra, [RECORDS[0], RECORDS[0]], []):
            with self.subTest(records=records), self.assertRaises(CloudSubmissionRejected):
                self.cloud.submit(records)
        run.assert_not_called()

    def test_summary_sends_only_report_counts_and_fixed_check_codes(self, run, _):
        run.side_effect = [SIGNED_IN, reply(TASK_URL)]
        self.assertEqual(self.cloud.submit_summary(METRICS), TASK)
        sent = run.call_args.kwargs["input"]
        facts = json.loads(sent.split("검토 데이터(JSON):\n", 1)[1])
        self.assertEqual(facts["metrics"], METRICS)
        self.assertEqual(set(facts), {"metrics", "allowedChecks"})
        self.assertIn("duplicates", facts["allowedChecks"])
        self.assertIn("http_errors", facts["allowedChecks"])
        self.assertNotIn("https://", sent)

    def test_summary_rejects_non_numeric_or_unexpected_fields_before_cli(self, run, _):
        for invalid in ({**METRICS, "urls": ["https://fixture.example"]},
                        {**METRICS, "missingStatus": "10"}, {**METRICS, "serverErrors": True}):
            with self.subTest(invalid=invalid), self.assertRaises(CloudSubmissionRejected):
                self.cloud.submit_summary(invalid)
        run.assert_not_called()

    def test_summary_collects_only_applicable_check_codes(self, run, _):
        run.return_value = reply("[PENDING] report QA\n", returncode=1)
        self.assertIsNone(self.cloud.collect_summary(TASK, METRICS))
        approved = {"checks": ["missing_status", "http_errors"]}
        run.side_effect = [reply("[READY] report QA\n"), reply(result_diff(json.dumps(approved)))]
        self.assertEqual(self.cloud.collect_summary(TASK, METRICS), approved)
        for result in (None, {**approved, "note": "unexpected"},
                       {"checks": ["duplicates", "duplicates"]}, {"checks": ["consistent"]}):
            run.side_effect = [reply("[READY] report QA\n"), reply(result_diff(json.dumps(result)))]
            with self.subTest(result=result), self.assertRaises(CloudReviewError):
                self.cloud.collect_summary(TASK, METRICS)

    def test_unauthenticated_or_missing_environment_is_definitively_rejected(self, run, _):
        run.return_value = reply(stderr="Logged in using an API key\n")
        with self.assertRaises(CloudSubmissionRejected):
            self.cloud.submit(RECORDS)
        self.assertEqual(run.call_count, 1)
        run.reset_mock()
        run.side_effect = [SIGNED_IN, reply(stderr=("Error: environment 'review-environment' not found; "
                                                  "run `codex cloud` to list available environments\n"), returncode=1)]
        with self.assertRaises(CloudSubmissionRejected):
            self.cloud.submit(RECORDS)
        self.assertEqual(run.call_count, 2)

    def test_only_the_reported_pre_create_environment_401_releases_the_reservation(self, run, _):
        lookup_error = ("GET https://chatgpt.com/backend-api/wham/environments failed: "
                        "401 Unauthorized; content-type=application/json; body=private response")
        run.side_effect = [SIGNED_IN, reply(stderr=f"Error: {lookup_error}\n", returncode=1)]
        with self.assertRaises(CloudSubmissionRejected) as error:
            self.cloud.submit(RECORDS)
        self.assertNotIn("private response", str(error.exception))

        create_error = ("Error: http error: create_task failed: POST https://chatgpt.com/backend-api/wham/tasks "
                        f"failed: 401 Unauthorized; content-type=application/json; body=\n{lookup_error}")
        run.side_effect = [SIGNED_IN, reply(stderr=create_error, returncode=1)]
        with self.assertRaises(CloudReviewError) as error:
            self.cloud.submit(RECORDS)
        self.assertNotIsInstance(error.exception, CloudSubmissionRejected)

    def test_ambiguous_submission_does_not_expose_cli_output_or_claim_rejection(self, run, _):
        for failure in (reply(stderr="private backend response", returncode=1),
                        reply(f"https://untrusted.example/codex/tasks/{TASK}\n"),
                        subprocess.TimeoutExpired("cloud", 30)):
            run.side_effect = [SIGNED_IN, failure]
            with self.subTest(failure=failure), self.assertRaises(CloudReviewError) as error:
                self.cloud.submit(RECORDS)
            self.assertNotIsInstance(error.exception, CloudSubmissionRejected)
            self.assertNotIn("private backend response", str(error.exception))

    def test_collect_preserves_pending_and_distinguishes_terminal_failure(self, run, _):
        run.return_value = reply("[PENDING] review\nenv • now\nno diff\n", returncode=1)
        self.assertIsNone(self.cloud.collect(TASK, RECORDS))
        self.assertEqual(run.call_args.args[0], ["/opt/bin/codex", "cloud", "status", TASK])
        run.return_value = reply("[ERROR] review\n", returncode=1)
        with self.assertRaises(CloudTaskFailed):
            self.cloud.collect(TASK, RECORDS)
        run.return_value = reply(stderr="private backend status", returncode=1)
        with self.assertRaises(CloudReviewError) as error:
            self.cloud.collect(TASK, RECORDS)
        self.assertNotIsInstance(error.exception, CloudTaskFailed)
        self.assertNotIn("private backend status", str(error.exception))

    def test_collect_returns_only_the_validated_ephemeral_file(self, run, _):
        patch_text = result_diff(json.dumps({"advice": DECISIONS}, indent=2))
        run.side_effect = [reply("[READY] review\n"), reply(patch_text)]
        self.assertEqual(self.cloud.collect(TASK, RECORDS), {
            "version": 3, "model": "codex-cloud", "effort": "environment",
            "reviews": {"U51": "check_context", "U52": "obtain_evidence"},
        })
        self.assertEqual(run.call_args.args[0], ["/opt/bin/codex", "cloud", "diff", TASK, "--attempt", "1"])

    def test_applied_task_can_be_collected_without_applying_any_diff(self, run, _):
        patch_text = result_diff(json.dumps({"advice": DECISIONS})) + "\\ No newline at end of file\n"
        run.side_effect = [reply("[APPLIED] review\n", returncode=1), reply(patch_text)]
        self.assertEqual(self.cloud.collect(TASK, RECORDS)["reviews"]["U51"], "check_context")

    def test_collect_rejects_other_diffs_and_foreign_duplicate_or_invalid_decisions(self, run, _):
        decisions = json.dumps({"advice": DECISIONS})
        good = result_diff(decisions)
        bad_diffs = (
            good + "diff --git a/other.py b/other.py\n",
            good.replace("new file mode 100644", "new file mode 120000"),
            good.replace(RESULT_FILE, "nested/result.json"),
            good.replace("@@ -0,0 +1,1 @@", "@@ -0,0 +1,2 @@"),
            result_diff(decisions.replace("U52", "U53")),
            result_diff(decisions.replace("U52", "U51")),
            result_diff(decisions.replace("check_context", "unexpected")),
            result_diff(decisions.replace('"id": "U52"', '"id": "U52", "id": "U52"')),
            result_diff("z" * (64 * 1024)),
        )
        for patch_text in bad_diffs:
            run.side_effect = [reply("[READY] review\n"), reply(patch_text)]
            with self.assertRaises(CloudReviewError) as error:
                self.cloud.collect(TASK, RECORDS)
            self.assertNotIsInstance(error.exception, CloudTaskFailed)

    def test_rejects_invalid_task_ids_without_cli(self, run, _):
        for identifier in ("--help", f"https://chatgpt.com/codex/tasks/{TASK}", "", None):
            with self.subTest(identifier=identifier), self.assertRaises(CloudReviewError):
                self.cloud.collect(identifier, RECORDS)
        run.assert_not_called()

    def test_cache_scope_changes_with_the_execution_environment_or_branch(self, *_):
        self.assertEqual(self.cloud.cache_scope, CodexCloudReview("review-environment", "maim").cache_scope)
        self.assertNotEqual(self.cloud.cache_scope, CodexCloudReview("other-environment", "maim").cache_scope)
        self.assertNotEqual(self.cloud.cache_scope, CodexCloudReview("review-environment", "main").cache_scope)
        self.assertEqual(CodexCloudReview("review-environment").cache_scope,
                         CodexCloudReview("review-environment", "main").cache_scope)
