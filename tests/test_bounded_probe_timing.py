import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from safe_probe import probe


class BoundedProbeTimingTests(unittest.TestCase):
    def test_failed_attempt_and_throttle_response_have_intervals_and_no_extra_requests(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            input_file = root / "roots.txt"
            input_file.write_text("https://a.example/\nhttps://b.example/\nhttps://c.example/\n")
            output = root / "httpx_results_00.json"
            timing = root / "request_load_bounded-probe_00.jsonl"
            opener = Mock()
            error = HTTPError("https://b.example/", 429, "rate limit", {}, io.BytesIO())
            opener.open.side_effect = [URLError(TimeoutError("test")), error]
            self.addCleanup(error.close)
            pause = Mock()
            with patch.dict(os.environ, {"REQUEST_LOAD_FILE": str(timing)}):
                probe(input_file, output, opener=opener, pause=pause)
            intervals = [event for line in timing.read_text().splitlines() if "startUs" in (event := json.loads(line))]
            self.assertEqual([(e["host"], e["status"]) for e in intervals],
                             [("a.example", None), ("b.example", 429)])
            self.assertTrue(all(e["tool"] == "bounded-probe" and 0 < e["startUs"] <= e["endUs"] for e in intervals))
            self.assertLessEqual(intervals[0]["endUs"], intervals[1]["startUs"])
            self.assertEqual(len({e["id"] for e in intervals}), 2)
            self.assertEqual(json.loads(output.read_text()), {"url": "https://b.example/", "status_code": 429})
            self.assertEqual([call.args[0].get_method() for call in opener.open.call_args_list], ["HEAD", "HEAD"])
            pause.assert_called_once_with(2)
