from contextlib import redirect_stdout
import asyncio
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from bookshop_audit import (BOOKSHOP_HOST, BOOKSHOP_ORIGIN, audit_bookshop, audit_summary,
                           print_bookshop_audit)
from bookshop_walk import PUBLIC_DOCUMENT_TARGETS
from feature_walk import Gate
from report_dashboard import generate_dashboard, read_dashboard
from test_dashboard import sample_workbook


def sample_run():
    actions = ["화면 열기", "검색어 ‘파랑’ 입력", "검색 클릭", "검색 결과 ‘파랑을 수집하는 시간’ 클릭"]
    targets = ["/catalogue/", None, "/catalogue/?q=%ED%8C%8C%EB%9E%91&category=", "/books/blue-hour/"]
    stages, rows = [], []
    for i, (action, target) in enumerate(zip(actions, targets)):
        activity = "도서 상세 보기" if i == 3 else "도서 검색"
        start = i * 100
        checks = []
        stages.append({"index": i, "activity_key": "activity:" + activity, "activity": activity, "action": action,
                       "operation_completed": True, "kind": "open" if i == 0 else "interaction",
                       "start_ms": start, "end_ms": start + 90, "proof": checks})
        if not target:
            continue
        assets = [("/assets/store.css", "stylesheet")]
        if i != 3:
            assets.append(("/assets/catalogue.js", "script"))
        for path, kind in [(target, "document"), *assets]:
            row_id = f"search-and-open-{len(rows) + 1:03d}"
            row = {"id": row_id, "phase": i, "action": action, "type": kind, "path": path.split("?")[0],
                   "start_ms": start + 10, "dispatch_ms": start + 20, "end_ms": start + 25,
                   "method": "GET", "status": 200, "state": "response", "traffic": "정적 리소스"}
            if kind == "document":
                row.update(request_target=target, traffic="기능 관련")
                checks.append({"method": "GET", "path": row["path"], "matches": [row_id]})
            rows.append(row)
    feature = {"id": "search-and-open", "name": "도서 검색 후 상세 보기", "state": "화면 확인",
               "actions": actions, "phases": stages, "rows": rows}
    return {"scope": [BOOKSHOP_HOST], "featureWalk": {"name": "쪽빛문고", "origin": BOOKSHOP_ORIGIN,
                                                       "sent": len(rows), "features": [feature]}}


class BookshopAuditTests(unittest.TestCase):
    def test_capture_never_exports_an_unregistered_query_or_cross_origin_target(self):
        search = "/catalogue/?q=%ED%8C%8C%EB%9E%91&category="
        gate = Gate(BOOKSHOP_ORIGIN, 5, public_document_targets=PUBLIC_DOCUMENT_TARGETS)
        gate.stop = "테스트용 전송 중지"
        feature = {"id": "search-and-open", "action": "검색 클릭", "_clock_origin_ns": time.monotonic_ns()}
        for url, resource, approved in ((BOOKSHOP_ORIGIN + search, "document", True),
                                        (BOOKSHOP_ORIGIN + search + "&session=private", "document", False),
                                        (BOOKSHOP_ORIGIN + search, "fetch", False),
                                        ("https://other.invalid" + search, "document", False)):
            row_list = []
            request = SimpleNamespace(url=url, method="GET", resource_type=resource, headers={})
            asyncio.run(gate.handle(SimpleNamespace(request=request, abort=AsyncMock()), set(), row_list, feature))
            self.assertEqual(row_list[0].get("request_target"), search if approved else None)
            self.assertNotIn("private", str(row_list))

    def test_generated_report_saves_verdict_only_for_new_run_and_recomputes_on_read(self):
        run = sample_run()
        walk = run["featureWalk"]
        with TemporaryDirectory() as directory:
            d = Path(directory)
            old = d / "previous"
            old.mkdir()
            previous_html = old / "passive_recon_report_yesterday.html"
            wb = sample_workbook()
            self.addCleanup(wb.close)
            # Render an older, retained walk without issuing a new verification verdict.
            from report_dashboard import write_dashboard, workbook_snapshot
            old_snapshot = workbook_snapshot(wb, generated="yesterday", scope=run["scope"])
            write_dashboard(previous_html, [{**old_snapshot, "featureWalk": walk}])
            report = d / "passive_recon_report_today.html"
            generate_dashboard(wb, report, run["scope"], [], old, response_counts={}, feature_walk=walk)
            current, previous = read_dashboard(report)
        self.assertNotIn("classificationAudit", previous["featureWalk"])
        result = audit_bookshop(current)
        self.assertEqual(result["issues"], [])
        self.assertEqual([len(p["rows"]) for p in result["phases"]], [3, 0, 3, 2])
        summary = current["featureWalk"]["classificationAudit"]
        self.assertEqual(summary["checked"], 8)
        self.assertEqual((summary["counts"]["core"], summary["counts"]["static"]), (3, 5))
        with redirect_stdout(StringIO()):
            print_bookshop_audit(current)
            summary["checked"] = 0
            with self.assertRaises(ValueError):
                print_bookshop_audit(current)

    def test_lookalike_catalogue_documents_do_not_cross_actions(self):
        for bad in ("/catalogue/", None, "/catalogue/?q=other"):
            run = sample_run()
            row = run["featureWalk"]["features"][0]["rows"][3]
            row["request_target"] = bad
            summary = audit_summary(audit_bookshop(run))
            self.assertEqual(summary["state"], "review")
            self.assertIn(row["id"], summary["unmatchedIds"])

    def test_wrong_type_method_state_prefetch_previously_or_twice_claimed_not_core(self):
        for change in ({"type": "script"}, {"method": "HEAD"}, {"status": 304},
                       {"state": "blocked"}, {"initiator": "prefetch"}, {"start_ms": 0}):
            with self.subTest(change=change):
                run = sample_run()
                f = run["featureWalk"]["features"][0]
                f["rows"][3].update(change)
                summary = audit_summary(audit_bookshop(run))
                self.assertIn(f["rows"][3]["id"], summary["unmatchedIds"])
        run = sample_run()
        f = run["featureWalk"]["features"][0]
        f["phases"][2]["proof"][0]["matches"].append(f["rows"][0]["id"])
        summary = audit_summary(audit_bookshop(run))
        self.assertIn(f["rows"][0]["id"], summary["unmatchedIds"])
        self.assertIn("증빙 ID", " ".join(summary["issues"]))

    def test_failed_or_unrelated_attempts_are_counted_separately_without_guessing(self):
        run = sample_run()
        f = run["featureWalk"]["features"][0]
        typing = f["phases"][1]
        for kind, state in enumerate(("blocked", "failed", "response")):
            f["rows"].append({"id": f"search-and-open-01{kind}", "action": typing["action"], "phase": 1,
                              "type": "fetch", "path": "/private/value?authentication=secret", "method": "GET",
                              "state": state, "start_ms": 102, "dispatch_ms": 123, "end_ms": 250,
                              "status": 200 if state == "response" else None})
        run["featureWalk"]["sent"] += 2
        result = audit_bookshop(run)
        self.assertEqual(result["issues"], [])
        self.assertEqual([r["category"] for r in result["phases"][1]["rows"]], ["blocked", "failed", "other"])
        self.assertNotIn("secret", str(result))
        run["featureWalk"]["classificationAudit"] = audit_summary(result)
        with redirect_stdout(StringIO()) as logs:
            print_bookshop_audit(run)
        self.assertNotIn("/private", logs.getvalue())

    def test_duplicate_or_unowned_rows_and_overlapping_windows_are_disputed(self):
        for corrupt in ("id", "orphan", "overlap", "label", "proofpath"):
            with self.subTest(corrupt=corrupt):
                run = sample_run()
                f = run["featureWalk"]["features"][0]
                if corrupt == "id":
                    f["rows"][3]["id"] = f["rows"][0]["id"]
                elif corrupt == "orphan":
                    f["rows"][3]["phase"] = 99
                elif corrupt == "overlap":
                    f["phases"][1]["end_ms"] = 280
                elif corrupt == "label":
                    f["phases"][2]["activity_key"] = "activity:도서 상세 보기"
                else:
                    f["phases"][2]["proof"][0]["path"] = "/books/blue-hour/"
                result = audit_bookshop(run)
                self.assertIn(f["rows"][3]["id"], audit_summary(result)["unmatchedIds"])

    def test_old_or_incomplete_walk_cannot_be_certified(self):
        run = sample_run()
        f = run["featureWalk"]["features"][0]
        for row in f["rows"]:
            row.pop("request_target", None)
        f["phases"].pop()
        f["state"] = "미확인"
        self.assertEqual(audit_summary(audit_bookshop(run))["state"], "review")
