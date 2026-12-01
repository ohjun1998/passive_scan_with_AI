"""Run the registered, read-only VulnBank UI cases and export their observations."""
from collections import Counter
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory


ROOT = Path("/src")
OUTPUT = Path(os.getenv("BANK_OUTPUT", "/out/bank"))
ORIGIN = "http://vulnbank.localhost:24804"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def measure(walk, profile):
    rows = [row for feature in walk["features"] for row in feature.get("rows", [])]
    received = [row for row in rows if row.get("state") == "response"]
    failures = []
    if walk.get("stop"):
        failures.append("실행이 중단됐습니다.")
    if walk.get("provider") != "catalog" or walk.get("calls") != 0:
        failures.append("등록 순서 실행 또는 모델 호출 수가 예상과 다릅니다.")
    if [f["id"] for f in profile["features"]] != [f["id"] for f in walk["features"]]:
        failures.append("등록한 조회와 실행 기록의 순서 또는 개수가 일치하지 않습니다.")
    if any(r.get("method") not in {"GET", "HEAD"} for r in rows if r.get("state") in {"response", "failed"}):
        failures.append("조회 허용 범위 밖 메서드가 전송 기록에 있습니다.")

    receipts_by_role = Counter()
    proof_count = 0
    successful_checks = 0
    features = []
    for f in walk["features"]:
        feature_rows = f.get("rows", [])
        receipts = [r for r in feature_rows if r.get("state") == "response"]
        receipts_by_role[f.get("audience", "public")] += len(receipts)
        if f["state"] != "화면 확인":
            failures.append(f"{f['id']}: {f['state']}")
        evidence = {k:f[k] for k in ("id","name","state","audience","criteria","list_result","json_list_check","note") if k in f}
        evidence.update(received=len(receipts), blocked=sum(r.get("state")=="blocked" for r in feature_rows), phases=[])
        for phase in f.get("phases", []):
            phase_rows = [r for r in feature_rows if r.get("phase")==phase["index"]]
            observations = [r for r in phase_rows if r.get("state") == "response"]
            local = {r["id"]:r for r in observations}
            unique_proofs = {}
            for check in phase.get("proof", []):
                proof_count += 1
                hits = [local[key] for key in check.get("matches", []) if key in local]
                hits = [r for r in hits if r["method"]==check["method"] and r["path"]==check["path"] and 200<=r["status"]<300]
                if hits:
                    successful_checks += 1
                    unique_proofs.update({r["id"]:{k:r[k] for k in ("id","method","path","status")} for r in hits})
                else:
                    failures.append(f"{f['id']} / {phase['index']}: 지정 응답 미확인")
            evidence["phases"].append({
                "index":phase["index"], "action":phase["action"],
                "completed":phase.get("operation_completed"),
                "received":len(observations), "blocked":sum(r.get("state")=="blocked" for r in phase_rows),
                "failed":sum(r.get("state")=="failed" for r in phase_rows),
                "proof":list(unique_proofs.values()),
            })
        features.append(evidence)

    if not received:
        failures.append("수신 응답이 없습니다.")
    return {"origin":walk.get("origin"),"provider":walk.get("provider"),"model_calls":walk.get("calls"),
            "run_started":walk.get("started"),"run_finished":walk.get("finished"),
            "sent":walk.get("sent"),"stop":walk.get("stop"),"received":len(received),
            "blocked":sum(r.get("state")=="blocked" for r in rows),
            "failed":sum(r.get("state")=="failed" for r in rows),
            "method_counts":dict(Counter(r["method"] for r in received)),
            "status_counts":dict(Counter(str(r["status"]) for r in received)),
            "responses_by_role":dict(receipts_by_role),
            "block_reasons":dict(Counter(r.get("note","미기록") for r in rows if r.get("state")=="blocked")),
            "get_checks_total":proof_count,"verified_get_checks":successful_checks,
            "features":features,"failures":failures}


def main():
    sys.path.insert(0, str(ROOT))
    from feature_walk import run
    from feature_roles import prepared_sessions
    from report_dashboard import read_dashboard, write_dashboard

    OUTPUT.mkdir(parents=True, exist_ok=True)
    catalog = ROOT / "feature-catalogs/vulnbank.json"
    profile = json.loads(catalog.read_text())
    if profile.get("origin") != ORIGIN or profile.get("read_only") is not True:
        raise ValueError("Unexpected VulnBank QA catalog")
    focus = os.environ.get("BANK_FOCUS") or "baseline"
    if focus not in {"baseline","populated"}:
        raise ValueError("Unknown bank QA focus")
    if focus == "populated":
        flows = {"bill-history","merchant-history"}
        profile = dict(profile)
        profile["features"] = [f for f in profile["features"] if f["id"] in flows]
        if {f["id"] for f in profile["features"]} != flows:
            raise ValueError("The two documented history views must exist")
        markers={"bill-history":"Reference: QA-HISTORY-BILL-01","merchant-history":"QA-HISTORY-ORDER-01"}
        profile["features"]=[{**f,"expect_text":markers[f["id"]]} for f in profile["features"]]
        profile["reference"] = [ref for ref in profile.get("reference", []) if ref.get("id") in flows]
        profile.pop("baseline", None)
    start = now()
    result = {"origin":ORIGIN, "run_started":start, "failures":[], "features":[]}
    try:
        sessions = prepared_sessions(ORIGIN)
        with TemporaryDirectory(prefix="bank-ui-") as temp:
            if focus == "populated":
                catalog = Path(temp) / "history-views.json"
                catalog.write_text(json.dumps(profile, ensure_ascii=False))
            report = run(catalog, Path(temp), provider="catalog", progress=lambda label: print(label, flush=True))
            runs = read_dashboard(report)
            walk = runs[0]["featureWalk"]
            walk.update(started=start, finished=now())
            write_dashboard(report, runs)
            exported = report.read_bytes()
            if any(token.encode() in exported for token in sessions.values()):
                raise ValueError("Credential present in export")
            shutil.copyfile(report, OUTPUT / "dashboard.html")
            result = measure(walk, profile)
            result["prepared_roles"] = sorted(sessions)
            result["registered"] = len(profile["features"])
            budget = profile.get("request_limit", 160)
            result["request_budget"] = budget
            if not 0 < result["sent"] <= budget:
                result["failures"].append("등록한 요청 예산에서 벗어났습니다.")
            if focus == "populated":
                result["test_only_expected_markers"]=markers
                for view in result["features"]:
                    if view.get("list_result") != "표시된 항목 1건":
                        result["failures"].append(f"{view['id']}: 준비한 테스트 이력 1건의 화면 표시 미확인")
                if any(code != "200" for code in result["status_counts"]):
                    result["failures"].append("이력 확인 중 HTTP 200 이외의 응답이 있습니다.")
            if set(sessions) != {"customer","merchant"}:
                result["failures"].append("준비된 고객·가맹점 세션 중 하나 이상이 없습니다.")
        result["completed"] = not result["failures"]
    except Exception as exc:
        result["run_finished"] = now()
        result["completed"] = False
        result["failures"].append("보고서 실행 또는 검증 실패 · "+type(exc).__name__)
        if not (OUTPUT/"dashboard.html").exists():
            message = escape(" / ".join(result["failures"]))
            (OUTPUT/"dashboard.html").write_text('<!doctype html><html lang="ko"><meta charset="utf-8"><title>VulnBank 실행 상태</title><h1>브라우저 보고서를 만들지 못했습니다</h1><p>'+message+'</p></html>')
        raise
    finally:
        result["test_case"] = focus
        result["app_revision"] = os.environ.get("BANK_REVISION", "")
        result["app_image_id"] = os.environ.get("APP_IMAGE_ID", "")
        (OUTPUT/"summary.json").write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n")
    if result["failures"]:
        print("QA outcome:", "; ".join(result["failures"]),flush=True)
        raise SystemExit(1)
    print("QA status:", len(result["features"]), "registered features,",result["received"], "responses",flush=True)


if __name__=="__main__":
    main()
