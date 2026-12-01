import json
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
import unittest

from feature_roles import prepared_sessions

from feature_inventory import clean, model_options, reconcile, validate_groups, traffic_kind


class FeatureInventoryTests(unittest.TestCase):
    def test_observed_control_is_not_credited_as_an_executed_function(self):
        control = {"name":"Remove order","role":"button","on":["home · 결과 화면"]}
        session = {"controls":{("button","remove order"):control},"truncated":False}
        profile = {"features":[{"id":"home","name":"홈"}],
                   "reference":[{"id":"remove","name":"주문 삭제","state":"상태 변경 제외",
                                 "basis":"삭제 처리","labels":["Remove order"]}]}
        inv = reconcile(profile,[{"id":"home","state":"화면 확인","actions":["화면 열기"]}],session)
        self.assertEqual([(r["state"],r["observed"]) for r in inv["items"]],[("상태 변경 제외",True),("실행 확인",False)])
        self.assertEqual(inv["visible_controls"],1)
        self.assertEqual(model_options([dict(id="a",name="기능",labels=["Matched"])],session)[0]["visible_labels"],[])

    def test_classification_indices_are_unique_within_evidence(self):
        good = {"groups":[{"name":"페이지 탐색","state":"조회 후보","indices":[0,1]}]}
        self.assertEqual(validate_groups(good,{0,1}),good["groups"])
        for ids in ([0,0], [3], [True], [0]):
            with self.assertRaises(ValueError):
                validate_groups({"groups":[{**good["groups"][0],"indices":ids}]},{0,1})
        self.assertEqual(clean("sent to ab@example.org"),"")
        self.assertEqual(traffic_kind("GET","/assets/logo.png","image",{}),"정적 리소스")
        self.assertEqual(traffic_kind("POST","/api/tracking","fetch",{}),"백그라운드")
        self.assertEqual(traffic_kind("GET","/search","xhr",{"business":["/search"]}),"기능 관련")

    def test_baseline_uses_independent_expected_features_and_public_card_evidence(self):
        profile={"features":[],"reference":[],"baseline":"vulnbank"}
        session={"controls":{},"truncated":False}
        rows=lambda: {r["id"]:r["result"] for r in reconcile(profile,[],session)["baseline"]}
        self.assertEqual(rows()["bill-overview"],"목록 누락")
        profile["reference"].append(dict(id="bill-overview",name="청구서 납부 안내",state="기능 안내",
                                         labels=["Bill Payments"],basis="공개 소개 카드"))
        self.assertEqual(rows()["bill-overview"],"화면 근거 누락")
        label=dict(role="heading",name="Bill Payments",on=["home · 화면 열기"],audience="customer")
        session["controls"][("customer","heading","bill payments")]=label
        self.assertEqual(rows()["bill-overview"],"화면 근거 누락")
        session["controls"][("public","heading","bill payments")]={**label,"audience":"public"}
        self.assertEqual(rows()["bill-overview"],"화면 근거 확인")

    def test_prepared_sessions_require_exact_local_origin(self):
        with TemporaryDirectory() as folder:
            path=Path(folder)/"roles.json"
            path.write_text(json.dumps({"origin":"http://localhost:8234","roles":{"customer":"private.test.token"}}))
            with patch.dict("os.environ",{"PASSIVE_QA_SESSIONS":str(path)}):
                self.assertEqual(prepared_sessions("http://localhost:8234"),{"customer":"private.test.token"})
                self.assertEqual(prepared_sessions("http://localhost:8235"),{})
                self.assertEqual(prepared_sessions("https://example.com"),{})

    def test_exact_clicked_label_survives_dynamic_dom_replacement(self):
        from feature_inventory import record_action
        session={"controls":{}}
        record_action(session,{"role":"button","name":"Open search"},"search","Open search 클릭","public",None)
        self.assertEqual(session["controls"][("public","button","open search")]["on"],["search · Open search 클릭"])
        record_action(session,{"role":"button","name":"Private"},"search","Private 클릭","merchant",set())
        self.assertEqual(len(session["controls"]),1)

    def test_step_evidence_is_not_shared_between_steps_with_same_name_or_endpoint(self):
        from feature_walk import evaluate_proof, start_phase
        result={"phases":[],"rows":[]}
        current={}
        for i,status in [(1,200),(2,404)]:
            start_phase(result,current,i,"Refresh",["/items"])
            result["rows"].append({"phase":i,"id":str(i),"state":"response","status":status,"_proof_slot":0})
        self.assertFalse(evaluate_proof(result))
        self.assertEqual([p["proof"][0]["matches"] for p in result["phases"]],[["1"],[]])
        self.assertNotIn("_proof_slot",result["rows"][0])

    def test_public_menu_can_be_visible_while_the_feature_requires_login(self):
        profile={"features":[],"reference":[dict(id="messages",name="쪽지함",labels=["Inbox"],
                 state="로그인 필요",basis="계정 전용",visible_to=["public","customer"])]}
        session={"controls":{1:dict(name="Inbox",role="button",on=["home · 화면 열기"],audience="public")},"truncated":False}
        entry=reconcile(profile,[],session)["items"][0]
        self.assertTrue(entry["observed"])
        self.assertEqual((entry["state"],entry["audience"]),("로그인 필요","customer"))
