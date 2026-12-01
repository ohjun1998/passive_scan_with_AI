from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook

import local_review
import report_dashboard as dashboard


def sample_workbook():
    wb = Workbook()
    wb.active.title = local_review.CHANGES
    wb.active.append(["URL", "이전 상태", "현재 상태"])
    url = "https://docs.example/guide"
    wb.active.append([url, "404", "200"])
    queue = wb.create_sheet(local_review.REVIEWS)
    queue.append(["URL", "상태", "담당자", "메모"])
    queue.append([url, "investigating", "팀 A", "확인 </script><b>문자</b>"])
    sheet = wb.create_sheet("docs.example")
    sheet.append(["대시보드"])
    sheet.append(["No", "기능", "상태", "🎯 타겟 절대 경로 (URL)", "🔥 신규여부"])
    sheet.append([1, "문서", "200", url, "-", "-", "", "", "자료", "docs.js"])
    sheet.append([2, "문서", "NotProbed", url + "/new", "🆕 NEW"])
    return wb


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.wb = sample_workbook()
        self.addCleanup(self.wb.close)

    def make(self, destination, scope=("docs.example",)):
        output = self.root / destination / "passive_recon_report_20261130_2110.html"
        output.parent.mkdir(exist_ok=True)
        dashboard.generate_dashboard(self.wb, output, scope, [], self.root / "previous")
        return output

    def test_embedded_report_and_real_evidence(self):
        output = self.make("current")
        run = dashboard.read_dashboard(output)[0]
        self.assertNotIn("</script><b>문자", output.read_text())
        self.assertEqual(run["reviews"][0][-1], "확인 </script><b>문자</b>")
        self.assertEqual((len(run["urls"]), len(run["assets"]), len(run["changes"])), (2, 1, 1))
        self.assertEqual(run["scripts"], ["docs.js"])
        self.assertEqual(len(run["groups"]), 2)
        self.assertEqual(run["images"], [])
        self.assertNotIn("responseStatusCounts", run)

    def test_legacy_feature_reports_count_only_actual_received_responses(self):
        output = self.make("current")
        base = dashboard.read_dashboard(output)[0]
        first = {"features": [{"rows": [{"state": "response", "status": 200},
                                         {"state": "blocked", "status": 403},
                                         {"state": "failed"},
                                         {"state": "response", "status": 0}]}]}
        second = {"features": [{"rows": [{"state": "response", "status": 200},
                                          {"state": "response", "status": 401}]}]}
        dashboard.write_dashboard(output, [dict(base, featureWalk=first),
                                           dict(base, featureWalks=[first, second])])
        single, multiple = dashboard.read_dashboard(output)
        self.assertEqual(single["responseStatusCounts"], {"200": 1})
        self.assertEqual(multiple["responseStatusCounts"], {"200": 2, "401": 1})

    def test_previous_run_scope_and_history_depth(self):
        self.make("previous")
        current = self.make("current")
        runs = dashboard.read_dashboard(current)
        self.assertEqual(len(runs), 2)
        self.assertNotIn("runs", runs[1])
        self.assertEqual(len(dashboard.read_dashboard(self.make("other", ("other.example",)))), 1)

    def test_empty_workbook_and_legacy_conversion(self):
        self.wb[local_review.CHANGES].delete_rows(2)
        self.wb.remove(self.wb["docs.example"])
        self.wb[local_review.REVIEWS].delete_rows(2)
        xlsx = self.root / "old.xlsx"
        self.wb.save(xlsx)
        with patch("sys.argv", ["report_dashboard.py", str(xlsx)]):
            dashboard.main()
        run = dashboard.read_dashboard(xlsx.with_suffix(".html"))[0]
        self.assertEqual((run["urls"], run["groups"], run["changes"]), ([], [], []))
        self.assertEqual(run["generated"], "")

    def test_local_review_round_trip(self):
        output = self.make("current")
        original = output.read_bytes()
        with patch.object(local_review, "model_checks", return_value=["content"]) as model, patch.dict(
            "os.environ", {"XDG_CACHE_HOME": str(self.root / "cache")}
        ):
            local_review.main([str(output)])
            facts, _ = model.call_args.args
            self.assertEqual(set(facts), {"before", "after", "review"})
        reviewed = dashboard.read_dashboard(output.with_name(output.stem+"_review.html"))[0]
        self.assertEqual(reviewed["model_calls"], 1)
        self.assertEqual(reviewed["suggestions"]["https://docs.example/guide"], [local_review.CHECKS["content"]])
        self.assertEqual(output.read_bytes(), original)
