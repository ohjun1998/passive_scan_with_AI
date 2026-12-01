import copy
import unittest

from historical_product_cards import OOPS_HOME, historical_product_cards


def frozen_fixture():
    home = ["home · 화면 열기", "home · 결과 화면"]
    names = ["Fresh Avocado", "Fresh Pasta", "Unknown product"]
    controls = [{"role": role, "name": name, "audience": "public", "on": home}
                for name in names for role in ("link", "heading")]
    controls.extend({"role": "heading", "name": section, "audience": "public", "on": home}
                    for section in OOPS_HOME["sections"])
    groups = [{"kind": "control", "indices": [i]} for i, c in enumerate(controls) if c["role"] == "link"]
    report = {"name": OOPS_HOME["name"], "origin": OOPS_HOME["origin"],
              "inventory": {"source": OOPS_HOME["inventory_source"], "unmatched": controls},
              "features": [{"id": "home", "rows": [{"method": "GET", "path": "/", "status": 200,
                                                    "state": "response", "sha256": OOPS_HOME["home_sha256"]}]}]}
    return report, groups


class HistoricalCardTests(unittest.TestCase):
    def test_only_unique_source_matched_links_group_without_altering_observations(self):
        walk, groups = frozen_fixture()
        original = copy.deepcopy(walk)
        result = historical_product_cards(walk, groups)
        self.assertEqual(result[0]["indices"], [0, 2])
        self.assertEqual(result[0]["basis"], "pinned_source")
        self.assertEqual(result[1:], groups[2:])
        self.assertEqual(walk, original)
        self.assertEqual(historical_product_cards(walk, result), result)

    def test_wrong_capture_or_ambiguous_name_or_other_screen_stays_unmerged(self):
        walk, groups = frozen_fixture()
        changed = copy.deepcopy(walk)
        changed["features"][0]["rows"][0]["sha256"] = "other"
        self.assertEqual(historical_product_cards(changed, groups), groups)
        for update in ({"on": ["results · 화면 열기"]}, {"audience": "merchant"},
                       {"role": "button"}, {"context": "실제 관찰한 패널"}):
            changed = copy.deepcopy(walk)
            changed["inventory"]["unmatched"][0].update(update)
            self.assertEqual(historical_product_cards(changed, groups), groups)
        walk["inventory"]["unmatched"].append(copy.deepcopy(walk["inventory"]["unmatched"][0]))
        self.assertEqual(historical_product_cards(walk, groups), groups)
