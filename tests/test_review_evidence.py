"""Historical reports must distinguish URL naming clues from observed metadata."""
from collections import Counter
from copy import deepcopy
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from openpyxl import load_workbook

from report_dashboard import read_dashboard
from review_evidence import RISK_SHEET, evidence_label, prepare_evidence
from txt_to_excel import build_advanced_excel_report


def historical_run():
    # The old writer used one generic label for every location of a keyword.
    rows = [(f"https://admin.example.test/entry/{i:02}", "200", "Admin", "-") for i in range(35)]
    rows += [("https://admin.example.test/absent", "404", "Admin", "-"),
             ("https://site.example.test/admin", "404", "Admin", "-"),
             ("https://site.example.test/view", "200", "Grafana", "Grafana"),
             ("https://site.example.test/index", "200", None, "-")]
    run = {"generated": "2024-01-01T00:00:00+00:00", "scope": ["*.example.test"],
           "urls": [], "assets": [], "scripts": [], "images": [], "reviews": [], "changes": [],
           "secrets": [], "items": [], "groups": [], "model_calls": 0, "reviewed": False,
           "suggestions": {}, "extra": []}
    risk = {"title": "🚨 High Risk (고위험군)", "headers": ["No", "🚨 탐지 사유 / 위험도",
            "📡 응답 상태", "🎯 고위험 경로 (Endpoint)", "🏢 타겟 도메인", "🔥 신규여부",
            "🌟 신규 서브", "🌐 웹 서버", "🛠️ 기술 스택", "📂 소스 출처", "📜 발견된 JS 파일명"], "rows": []}
    run["extra"].append(risk)
    for index, (url, status, keyword, server) in enumerate(rows):
        host = urlsplit(url).hostname
        run["urls"].append([url, host, status, "기타", "GAU", "🆕 NEW", server, "-", "-"])
        run["items"].append({"url": url, "before": "", "after": status, "state": "unreviewed", "owner": "",
                             "note": "메모" if index == 0 else "", "refs": [f"목록 {index+1}행"],
                             "category": "기타", "new": True})
        run["reviews"].append([url, "unreviewed", "", run["items"][-1]["note"]])
        run["groups"].append(["처음 관측", url, [index]])
        if keyword:
            reason = f"🚩 [High-Value] 주요 관리자/인프라 패널 식별 ({keyword})"
            risk["rows"].append([str(index+1), reason, status, url, host, "🆕 NEW", "-", server, "-", "GAU", "-"])
    return run


class ReviewEvidenceTests(unittest.TestCase):
    def test_mixed_locations_and_query_parameter_rule_describe_observed_clue(self):
        label = evidence_label("🚩 [High-Value] 주요 관리자/인프라 패널 식별 (Admin, Dashboard)",
                               "https://admin.example.test/dashboard", "-", "-")
        self.assertIn("호스트명", label)
        self.assertIn("경로", label)
        parameter = evidence_label("🚨 [Param] 파라미터 내 평문 인증 토큰 포착",
                                   "https://site.example.test/list?token=", "-", "-")
        self.assertIn("쿼리", parameter)
        self.assertNotIn("포착", parameter)

    def test_legacy_risk_collapses_hostname_across_statuses_and_separates_path_and_response(self):
        run = historical_run()
        prepare_evidence(run)
        groups = run["riskGroups"]
        self.assertEqual(len(groups), 3)
        self.assertCountEqual([i for group in groups for i in group["rows"]], range(38))
        host, = [group for group in groups if group["host"] == "admin.example.test"]
        self.assertCountEqual(host["rows"], range(36))
        self.assertIn("호스트", host["evidence"])
        path, = [group for group in groups if 36 in group["rows"]]
        metadata, = [group for group in groups if 37 in group["rows"]]
        self.assertIn("경로", path["evidence"])
        self.assertRegex(metadata["evidence"], "응답|서버")
        self.assertNotEqual(path["evidence"], metadata["evidence"])

    def test_offline_first_snapshot_keeps_items_and_folds_original_workbook_rows(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "targets.txt").write_text("admin.example.test\n")
            results = root / "results"
            results.mkdir()
            urls = ["https://admin.example.test/one", "https://admin.example.test/two"]
            (results / "admin.example.test_gau_00.txt").write_text("\n".join(urls))
            output = build_advanced_excel_report(offline=True, workspace=root, output_dir=root / "reports")
            run, = read_dashboard(output)
            self.assertCountEqual([it["url"] for it in run["items"]], urls)
            self.assertFalse(any(it["new"] for it in run["items"]))
            self.assertEqual(len(run["reviewGroups"]), 1)
            workbook = load_workbook(output.with_suffix(".xlsx"))
            try:
                sheet = workbook[RISK_SHEET]
                self.assertEqual(sheet.cell(2, 12).value, 2)
                self.assertTrue(sheet.row_dimensions[2].collapsed)
                self.assertTrue(sheet.row_dimensions[3].hidden)
                self.assertCountEqual([sheet.cell(n, 4).value for n in (2, 3)], urls)
            finally:
                workbook.close()

    def test_status_change_requires_same_scope_change_record(self):
        run = historical_run()
        item = run["items"][-1]
        item["before"] = "202"
        run["changes"] = [[item["url"], "202", item["after"]]]
        prepare_evidence(run)
        self.assertEqual(run["reviewGroups"][-1]["evidence"], "HTTP 상태 관측")
        run["historyComparison"] = {"state": "compared"}
        prepare_evidence(run)
        self.assertEqual(run["reviewGroups"][-1]["evidence"], "이전 상태와 달라짐")

    def test_regenerating_prepared_report_preserves_provenance_and_group_indices(self):
        run = historical_run()
        prepare_evidence(run)
        source = run["extra"][run["riskSourceIndex"]]
        self.assertNotIn("고위험", source["title"])
        self.assertTrue(all("패널 식별" not in row[1] for row in source["rows"]))
        once = deepcopy(run)
        prepare_evidence(run)
        self.assertEqual(run, once)

    def test_review_groups_cover_original_items_once_with_separate_last_status(self):
        run = historical_run()
        prepare_evidence(run)
        groups = run["reviewGroups"]
        self.assertCountEqual([i for group in groups for i in group["items"]], range(39))
        totals = Counter()
        for group in groups:
            totals[group["host"], group["status"]] += len(group["items"])
            self.assertTrue(all(run["items"][i]["after"] == group["status"] for i in group["items"]))
        self.assertEqual(totals["admin.example.test", "200"], 35)
        self.assertEqual(totals["admin.example.test", "404"], 1)
        self.assertLess(len(groups), len(run["items"]))
        self.assertEqual(run["items"][0]["note"], "메모")
