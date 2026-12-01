import unittest

from feature_inventory import candidate_groups


class ProductCardTests(unittest.TestCase):
    def test_valid_group_retains_raw_indices_with_inappropriate_roles_excluded(self):
        controls = [
            {"role": role, "name": name, "scene": "home", "screen": "Store", "audience": "public",
             "on": ["home · 화면 열기"], "card_group": "cards-1"}
            for role, name in (("link", "Bread"), ("button", "Purchase"), ("link", "Coffee"))
        ]
        groups = candidate_groups(controls, [{"id": "home", "name": "Store"}])
        self.assertCountEqual([(g["kind"], g["indices"]) for g in groups],
                              [("product_cards", [0, 2]), ("control", [1])])

    def test_legacy_product_names_and_private_labels_remain_individual(self):
        controls = [
            {"role": "link", "name": name, "audience": audience, "on": ["home · 화면 열기"]}
            for name, audience in (("Fresh Avocado", "public"), ("Fresh Pasta", "public"),
                                   ("Customer", "customer"), ("Account", "customer"))
        ]
        for row in controls[2:]:
            row.update(scene="home", context="Offers", card_group="cards-1")
        groups = candidate_groups(controls, [{"id": "home", "name": "Storefront"}])
        self.assertCountEqual([(g["kind"], g["indices"]) for g in groups],
                              [("control", [i]) for i in range(4)])

    def test_structural_ids_from_different_scenes_do_not_combine(self):
        controls = [
            {"role": "link", "name": name, "scene": scene, "screen": "Store", "context": "Products",
             "audience": "public", "on": [scene + " · 화면 열기"], "card_group": "cards-1"}
            for scene, name in (("home", "Fresh Avocado"), ("search", "Fresh Pasta"))
        ]
        groups = candidate_groups(controls, [{"id": "home"}, {"id": "search"}])
        self.assertCountEqual([(g["kind"], g["indices"]) for g in groups], [("control", [0]), ("control", [1])])
