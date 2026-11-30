import json
import os
from pathlib import Path
import subprocess
from unittest import TestCase
from unittest.mock import patch

from chatgpt_qa import choose, SubscriptionError


class SubscriptionTests(TestCase):
    def setUp(self):
        self.features = [{"id":"home","name":"홈 화면","open":"/private-path"}]

    @patch("chatgpt_qa.shutil.which", return_value="/bin/codex")
    @patch("chatgpt_qa.subprocess.run")
    def test_subscription_only_and_exact_model(self, run, _):
        def reply(args, **kwargs):
            self.assertNotIn("OPENAI_API_KEY", kwargs["env"])
            if "login" in args:
                return subprocess.CompletedProcess(args, 0, "", "Logged in using ChatGPT")
            self.assertEqual(args[args.index("--model")+1], "gpt-6.2-sol")
            self.assertIn('model_reasoning_effort="ultra"', args)
            self.assertIn('forced_login_method="chatgpt"', args)
            self.assertNotIn("/private-path", kwargs["input"])
            directory = Path(kwargs["cwd"])
            schema = json.loads((directory/"schema.json").read_text())
            self.assertEqual(schema["properties"]["next"]["enum"], ["home"])
            (directory/"choice.json").write_text('{"next":"home"}')
            return subprocess.CompletedProcess(args, 0, "", "")
        run.side_effect = reply
        with patch.dict(os.environ, {"OPENAI_API_KEY":"unused"}):
            self.assertEqual(choose("choose", self.features, 0), "home")

    @patch("chatgpt_qa.shutil.which", return_value="/bin/codex")
    @patch("chatgpt_qa.subprocess.run")
    def test_rejects_other_login_method(self, run, _):
        run.return_value = subprocess.CompletedProcess([], 0, "Logged in with API key", "")
        with self.assertRaises(SubscriptionError):
            choose("choose", self.features, 0)
        run.assert_called_once()

    @patch("chatgpt_qa.shutil.which", return_value="/bin/codex")
    @patch("chatgpt_qa.subprocess.run")
    def test_model_error_is_visible_and_no_fallback(self, run, _):
        run.side_effect = [subprocess.CompletedProcess([], 0, "Logged in using ChatGPT", ""),
                           subprocess.CompletedProcess([], 1, "", "Read-only file system")]
        with self.assertRaisesRegex(SubscriptionError, "읽기 전용"):
            choose("choose", self.features, 0)
        self.assertEqual(run.call_count, 2)
