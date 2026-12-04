import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from report_dashboard import read_dashboard, read_feature_walk
from txt_to_excel import build_advanced_excel_report


HOST = "catalog.example"
ORIGIN = "https://" + HOST


def walk_fixture():
    action = "검색 버튼 클릭"
    return {
        "origin": ORIGIN, "name": "테스트 서점", "model": "등록 순서", "calls": 0,
        "features": [
            {"id": "search", "name": "도서 검색", "state": "화면 확인", "actions": [action],
             "phases": [{"index": 1, "action": action, "proof": [
                 {"method": "GET", "path": "/search", "matches": ["r1"]}]}],
             "rows": [{"id": "r1", "state": "response", "method": "GET", "path": "/search",
                       "status": 200, "phase": 1, "request_headers": {}, "headers": {}}]},
            {"id": "details", "name": "도서 상세", "state": "미확인", "note": "검색 결과에 도서가 없습니다.",
             "rows": []},
        ],
    }


class FeatureWalkReportTests(unittest.TestCase):
    def test_full_report_keeps_probe_counts_and_only_attaches_current_evidence(self):
        with TemporaryDirectory() as directory:
            workspace = Path(directory)
            (workspace / "targets.txt").write_text(HOST + "\n")
            results = workspace / "results"
            results.mkdir()
            (results / (HOST + "_katana_00.txt")).write_text(ORIGIN + "/\n")
            (results / "httpx_results_00.json").write_text(json.dumps({"url": ORIGIN + "/", "status_code": 302}))
            evidence = workspace / "walk.json"
            walk = walk_fixture()
            evidence.write_text(json.dumps(walk))
            previous = build_advanced_excel_report(workspace=workspace, output_dir=workspace / "previous_report",
                                                   include_excel=False, offline=True)
            self.assertNotIn("featureWalk", read_dashboard(previous)[0])
            report = build_advanced_excel_report(workspace=workspace, output_dir=workspace / "reports",
                                                 include_excel=False, offline=True, feature_walk_path=evidence)
            current, prior = read_dashboard(report)
            self.assertEqual(current["featureWalk"], walk)
            self.assertEqual(current["responseStatusCounts"], {"302": 1})
            self.assertEqual(current["responseStatusSource"], "url-probes")
            self.assertNotIn("featureWalk", prior)
            self.assertEqual(prior["responseStatusCounts"], {"302": 1})

    def test_report_rejects_wrong_origin_and_malformed_evidence(self):
        with TemporaryDirectory() as directory:
            evidence = Path(directory) / "walk.json"
            for bad in ({"origin": "https://other.example"},
                        {"origin": "https://user@" + HOST},
                        {"origin": ORIGIN + "/search"}, {"features": []},
                        {"features": [{"id": "search", "name": "검색", "state": "미확인", "rows": {}}]}):
                with self.subTest(bad=bad):
                    evidence.write_text(json.dumps({**walk_fixture(), **bad}))
                    with self.assertRaises(ValueError):
                        read_feature_walk(evidence, [HOST])
