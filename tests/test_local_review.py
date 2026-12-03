import json
import re
import sqlite3
import tempfile
import unittest
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook

import local_review as lr


class ReviewInboxTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name, "audit.xlsx")
        wb = Workbook()
        changes = wb.active
        changes.title = lr.CHANGES
        changes.append(["URL", "이전 상태", "현재 상태"])
        reviews = wb.create_sheet(lr.REVIEWS)
        reviews.append(["URL", "상태", "담당자", "메모"])
        domain = wb.create_sheet("demo.test")
        domain.append(["돌아가기"])
        domain.append(["No", "기능", "상태", "🎯 타겟 절대 경로 (URL)", "🔥 신규여부"])
        for n, suffix in enumerate(["101", "102", "103?action=x", "104", "105"], 1):
            url = "https://demo.test/orders/" + suffix
            state = "reported" if n == 4 else "false_positive"
            new = n == 5
            status = "NotProbed" if new else "200"
            if not new:
                changes.append([url, "403", status])
            reviews.append([url, state, "analyst", "<private>"])
            domain.append([n, "주문", status, url, "🆕 NEW" if new else "-"])
        secrets = wb.create_sheet(lr.SECRETS)
        secrets.append(["결과 파일", "JS 출처", "탐지기", "검증 상태"])
        for name in ["A", "B"]:
            secrets.append([name, "app.js", "Generic", "unverified"])
        wb.save(self.path)
        wb.close()
        items, self.secrets = lr.read_report(self.path)
        self.groups = lr.group_items(items)

    def test_exact_evidence_and_group_boundaries(self):
        self.assertEqual(sorted(map(len, self.groups.values())), [1, 1, 1, 2])
        self.assertEqual(len(self.secrets[("app.js", "Generic", "unverified")]), 2)
        html = lr.render(self.path, self.groups, self.secrets, {}, 0)
        for expected in ["대상 URL 5개", "판단 근거 부족 · 1묶음", "Review Queue · 3행", "demo.test · 4행",
                         "Status Changes · 3행", "&lt;private&gt;", "403 → 200", "인계에 포함"]:
            self.assertIn(expected, html)
        self.assertNotIn("<private>", html)

    def test_minimized_payload_and_cache(self):
        response = json.dumps({"choices": [{"message": {"content": '{"checks":["content"]}'}}]}).encode()
        with closing(sqlite3.connect(":memory:")) as db, patch.object(lr, "build_opener") as opener:
            opener.return_value.open.side_effect = lambda *a, **kw: BytesIO(response)
            suggestions, calls = lr.annotate(self.groups, db, 8731)
            self.assertEqual((len(suggestions), calls), (3, 2))
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:8731/v1/chat/completions")
            facts = json.loads(json.loads(request.data)["messages"][-1]["content"])
            self.assertEqual(set(facts), {"before", "after", "review"})
            self.assertEqual(lr.annotate(self.groups, db, 8731), (suggestions, 0))

    def test_workbook_review_masks_shared_urls_and_explains_missing_observations(self):
        url = "https://demo.test/saved?page=2&token=example_private_fixture"
        item = lr.Item(url, "", "NotProbed", "investigating", "", f"<메모> {url}",
                       [f"기록 {url}"], "문서", False)
        groups = lr.group_items([item])
        secrets = {(url, "검토", "미확인"): [(2, url)]}
        html = lr.render(self.path, groups, secrets, {}, 0)
        self.assertNotIn("example_private_fixture", html)
        alias, = set(re.findall(r"REDACTED-[a-f0-9]{32}", html))
        self.assertEqual(html.count("page=2&amp;token=" + alias), 5)
        self.assertIn("&lt;메모&gt;", html)
        self.assertIn("이전 상태 기록 없음 · 현재 NotProbed", html)
        self.assertIn("이 URL의 응답 결과가 보고서에 없", html)
        self.assertNotIn(alias, lr.render(self.path, groups, secrets, {}, 0))

    def test_model_error_keeps_offline_evidence(self):
        with closing(sqlite3.connect(":memory:")) as db, patch.object(lr, "model_checks", side_effect=OSError):
            self.assertEqual(lr.annotate(self.groups, db, 8731), ({}, 1))

    def test_no_ai_cli_keeps_workbook(self):
        before = self.path.read_bytes()
        with patch.object(lr, "model_checks", side_effect=AssertionError):
            lr.main(["--no-ai", str(self.path)])
        self.assertTrue(self.path.with_name("audit_review.html").exists())
        self.assertEqual(self.path.read_bytes(), before)

    def test_only_new_first_run(self):
        wb = Workbook()
        wb.active.title = lr.CHANGES
        wb.active.append(["URL", "이전 상태", "현재 상태"])
        wb.create_sheet(lr.REVIEWS).append(["URL", "상태", "담당자", "메모"])
        domain = wb.create_sheet("first.test")
        domain.append(["돌아가기"])
        domain.append(["No", "기능", "상태", "🎯 타겟 절대 경로 (URL)", "🔥 신규여부"])
        domain.append([1, "기타", 200, "https://first.test/a", "🆕 NEW"])
        wb.save(self.path)
        wb.close()
        with patch.object(lr, "model_checks", side_effect=AssertionError):
            lr.main([str(self.path)])
        self.assertIn("처음 관측 · 1묶음", self.path.with_name("audit_review.html").read_text())
