import unittest

from feature_inventory import candidate_groups


class CandidateContextTests(unittest.TestCase):
    def test_observed_language_menu_has_one_candidate_for_its_options(self):
        actions = ["language-menu · Language selection menu 클릭", "language-menu · 결과 화면"]
        controls = [
            {"name": label, "role": "radio", "on": actions, "audience": "public"}
            for label in ("English", "Deutsch", "한국어")
        ]
        controls.append({"name": "Welcome", "role": "heading", "on": actions, "audience": "public"})
        controls.append({"name": "Standard delivery", "role": "radio", "audience": "public",
                         "on": ["language-menu · 화면 열기", *actions]})
        features = [{
            "id": "language-menu", "name": "언어 선택 메뉴 펼치기", "audience": "public",
            "actions": ["화면 열기", "Language selection menu 클릭"],
            "phases": [{"index": 0, "action": "화면 열기"}, {"index": 1, "action": "Language selection menu 클릭"}],
        }]
        groups = candidate_groups(controls, features)
        option_sets = [group["indices"] for group in groups if group["kind"] == "options"]
        self.assertEqual(option_sets, [[0, 1, 2]])
        all_indices = [index for group in groups for index in group["indices"]]
        self.assertNotIn(3, all_indices)

    def test_same_button_does_not_merge_across_panels_or_audiences(self):
        controls = [
            {"role": "button", "name": "조회", "on": ["overview · 결과 화면"],
             "scene": "overview", "context": panel, "audience": audience}
            for panel, audience in [
                ("주문", "public"), ("결제", "public"), ("결제", "merchant"),
            ]
        ]
        features = [{"id": "overview", "name": "홈", "actions": ["화면 열기"]}]
        groups = candidate_groups(controls, features)
        self.assertCountEqual([group["indices"] for group in groups], [[0], [1], [2]])
        self.assertCountEqual([group["audience"] for group in groups], ["public", "public", "merchant"])

    def test_old_radio_rows_without_group_evidence_do_not_invent_a_selector(self):
        controls = [
            {"name": "English", "role": "radio", "on": ["home · 결과 화면"], "audience": "public"},
            {"name": "Card", "role": "radio", "on": ["home · 결과 화면"], "audience": "public"},
        ]
        groups = candidate_groups(controls, [{"id": "home", "name": "홈"}])
        self.assertFalse(any(set(g["indices"]) == {0, 1} for g in groups))

    def test_search_field_and_button_share_a_candidate_but_delete_does_not(self):
        controls = [
            {"role": role, "name": name, "scene": "catalog", "context": "상품 검색",
             "audience": "public", "on": ["catalog · 화면 열기"]}
            for role, name in (("input", "검색어"), ("button", "검색"), ("button", "삭제"))
        ]
        groups = candidate_groups(controls, [{"id": "catalog", "name": "상품 목록"}])
        self.assertCountEqual([(g["kind"], g["indices"]) for g in groups],
                              [("form", [0, 1]), ("control", [2])])

    def test_explicit_group_name_takes_precedence_over_the_opened_menu_name(self):
        action = "Language selection menu 클릭"
        features = [{"id": "language-menu", "name": "언어 선택 메뉴 펼치기", "actions": [action]}]
        controls = [
            {"role": "radio", "name": option, "choice_group": group, "scene": "language-menu",
             "context": "설정", "audience": "public", "on": ["language-menu · " + action]}
            for option, group in (("English", "Language"), ("한국어", "Language"), ("Dark", "Theme"), ("Light", "Theme"))
        ]
        groups = candidate_groups(controls, features)
        names = {tuple(g["indices"]): g["name"] for g in groups if g["kind"] == "options"}
        self.assertEqual(set(names), {(0, 1), (2, 3)})
        self.assertIn("Theme", names[(2, 3)])
        self.assertNotEqual(names[(0, 1)], names[(2, 3)])

    def test_only_headings_with_feature_descriptions_are_candidate_evidence(self):
        heading = {"role": "heading", "name": "안내", "scene": "home", "on": ["home · 화면 열기"]}
        controls = [
            {**heading, "context": "목록"},
            {**heading, "context": "알림"},
            {**heading, "context": "결제", "description": "공과금 납부 서비스를 안내합니다."},
        ]
        groups = candidate_groups(controls, [{"id": "home", "name": "홈"}])
        self.assertEqual([(g["kind"], g["indices"]) for g in groups], [("description", [2])])
