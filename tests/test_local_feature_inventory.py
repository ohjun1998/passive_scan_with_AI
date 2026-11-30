import unittest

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
