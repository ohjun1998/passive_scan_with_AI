"""Regression checks for the offline business activity view."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import subprocess
import unittest
from unittest.mock import patch

from feature_walk import apply_activity_labels, catalog


class FeatureActivityTests(unittest.TestCase):
    def test_unsafe_controls_cannot_be_registered_as_read_only_actions(self):
        feature = {"id": "books", "name": "도서 목록", "open": "/books/", "expect_heading": "도서 목록"}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            for label in ("도서 삭제", "Create book", "Save changes", "검색"):
                with self.subTest(label=label):
                    step = {"role": "button", "name": label}
                    path.write_text(json.dumps({"read_only": True, "origin": "http://localhost",
                                                "features": [{**feature, "click": [step]}]}), encoding="utf-8")
                    if label == "검색":
                        self.assertEqual(catalog(path)["features"][0]["click"], [step])
                    else:
                        with self.assertRaises(ValueError):
                            catalog(path)

    def test_feature_selection_and_grouping_share_the_read_only_instruction(self):
        from feature_inventory import GROUP_PROMPT, READ_ONLY_POLICY
        from feature_walk import PROMPT
        self.assertTrue(READ_ONLY_POLICY.strip())
        for prompt in (PROMPT, GROUP_PROMPT):
            self.assertIn(READ_ONLY_POLICY, prompt)

    def test_model_can_choose_no_safe_feature(self):
        from feature_walk import pick
        options = [{"id": "list", "name": "목록"}]
        for provider, inference in (("local", "feature_walk.model_json"), ("chatgpt", "chatgpt_qa.infer")):
            with self.subTest(provider=provider), patch(inference, return_value={"next": ""}) as model:
                self.assertEqual(pick(provider, None, 8731, options, 0), "")
                schema = model.call_args.args[-2] if provider == "local" else model.call_args.args[-1]
                self.assertIn("", schema["properties"]["next"]["enum"])

    def test_optional_step_indices_still_select_the_correct_activity(self):
        profile = {"features": [{
            "id": "reset", "name": "Reset filter", "open": "/", "activity": "Browse",
            "open_activity": "Home",
            "click": [{"name": "Optional", "optional": True}, {"name": "All", "activity": "Posts"}],
        }]}
        walk = {"features": [{
            "id": "reset", "name": "Reset filter", "rows": [],
            "phases": [
                {"index": 0, "action": "화면 열기", "proof": []},
                {"index": 2, "action": "All 클릭", "proof": []},
            ],
        }]}
        apply_activity_labels(walk, profile)
        phases = walk["features"][0]["phases"]
        self.assertEqual([p["activity"] for p in phases], ["Home", "Posts"])
        self.assertNotEqual(phases[0]["activity_key"], phases[1]["activity_key"])

    def test_ambiguous_catalog_prefix_and_changed_action_stay_unmerged(self):
        first = {"id": "one", "name": "First", "open": "/", "click": [{"name": "Open"}]}
        second = {**first, "id": "two", "name": "Second"}
        longer = {**first, "id": "three", "name": "Third", "click": [*first["click"], {"name": "More"}]}
        walk = {"features": [{"id": "three", "phases": [
            {"index": 1, "action": "Open 클릭"},
            {"index": 2, "action": "Older caption 클릭"},
        ]}]}
        apply_activity_labels(walk, {"features": [first, second, longer]})
        original, changed = walk["features"][0]["phases"]
        self.assertEqual(original["activity"], "Third")
        self.assertNotIn("activity_key", changed)

    def test_common_steps_in_an_unlabelled_catalog_match_only_the_same_audience(self):
        standalone = {"id": "list", "name": "Public list", "open": "/", "click": [{"name": "Open"}]}
        private = {**standalone, "id": "private-list", "audience": "customer", "name": "Account list"}
        combined = {**standalone, "id": "combined", "name": "Combined",
                    "click": [*standalone["click"], {"name": "More"}]}
        walk = {"features": [{"id": combined["id"], "phases": [
            {"index": 1, "action": "Open 클릭"}, {"index": 2, "action": "More 클릭"},
        ]}]}
        apply_activity_labels(walk, {"features": [standalone, private, combined]})
        self.assertEqual([p["activity"] for p in walk["features"][0]["phases"]], ["Public list", "Combined"])

    def test_later_standalone_feature_is_only_attributed_at_its_completed_step(self):
        short_steps = [{"name": "Open"}, {"name": "View"}]
        standalone = {"id": "preview", "name": "Preview", "open": "/", "click": short_steps}
        combined = {**standalone, "id": "expanded", "name": "Expanded", "click": [*short_steps, {"name": "More"}]}
        walk = {"features": [{"id": "expanded", "phases": [
            {"index": i, "action": label} for i, label in enumerate(["화면 열기", "Open 클릭", "View 클릭", "More 클릭"])
        ]}]}
        apply_activity_labels(walk, {"features": [standalone, combined]})
        self.assertEqual([p["activity"] for p in walk["features"][0]["phases"]],
                         ["Expanded", "Expanded", "Preview", "Expanded"])

    def test_catalog_rejects_malformed_activity_labels(self):
        feature = {"id": "list", "name": "List", "open": "/", "expect_text": "List"}
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            for field in ({"activity": " "}, {"open_activity": False},
                          {"click": [{"role": "button", "name": "Browse", "activity": ["list"]}]}):
                with self.subTest(field=field):
                    path.write_text(json.dumps({"read_only": True, "origin": "http://localhost",
                                                "features": [{**feature, **field}]}), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        catalog(path)

    @unittest.skipUnless(shutil.which("node"), "Node is needed for the offline HTML viewer")
    def test_grouping_preserves_roles_evidence_and_observed_repetitions(self):
        dashboard = Path(__file__).resolve().parents[1] / "dashboard.html"
        script = r"""
const fs = require('node:fs');
const assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8').split('<script>')[1].split('</script>')[0];
const report = {changes:[], reviews:[], urls:[], scope:[], assets:[], groups:[], generated:''};
const element = {textContent:JSON.stringify({runs:[report]}), querySelectorAll:()=>[]};
const document = {getElementById:()=>element, addEventListener:()=>{}, documentElement:{dataset:{}}};
const api = new Function('document',source+'\nreturn {activityGroups,phaseEvidence}')(document);
function capture(id,audience) {
    const row = (suffix,path,traffic) => ({id:id+suffix,phase:1,path,method:'GET',state:'response',
        status:200,traffic,request_headers:{},headers:{},bytes:1,sha256:'abc',ms:1});
    return {id,name:id,audience,state:'화면 확인',actions:['전체 글 클릭'],
        phases:[{index:1,action:'전체 글 클릭',activity:'게시글 목록',activity_key:'posts',
            proof:[{method:'GET',path:'/posts',matches:[id+'-api']}]}],
        rows:[row('-asset','/logo.png','정적 리소스'),row('-api','/posts','기능 관련')]};
}
const groups = api.activityGroups({features:[capture('first','public'),capture('second','public'),
    capture('private','customer')]});
assert.equal(groups.length,2);
const repeats = [...groups.find(g=>g.audience==='public').actions.values()].flat();
assert.deepEqual(repeats.map(observation=>observation.f.id).sort(),['first','second']);
assert.equal([...groups.find(g=>g.audience==='customer').actions.values()].flat().length,1);
const partial=capture('partial','public');
partial.phases.push({...partial.phases[0],index:2,proof:[]});
const partialGroups=api.activityGroups({features:[partial]});
const partialSteps=[...partialGroups[0].actions.values()].flat();
assert.deepEqual(partialSteps.map(o=>o.completed),[true,false]);
const legacy = capture('legacy','public');
delete legacy.phases;
legacy.rows.forEach(row=>{ delete row.phase; row.action='전체 글 클릭'; });
const oldGroups=api.activityGroups({features:[legacy]});
const oldRows=oldGroups.flatMap(group=>[...group.actions.values()].flat().flatMap(observation=>observation.rows));
assert.deepEqual(oldRows.map(row=>row.id).sort(),['legacy-api','legacy-asset']);
for (const withPhases of [true,false]) {
    const source=capture('ambiguous','public');
    const caption=source.actions[0];
    source.actions=[caption,caption];
    source.phases.push({...source.phases[0],index:2,proof:[]});
    if (!withPhases) delete source.phases;
    source.rows=[{id:'unresolved',action:caption,method:'GET',path:'/deferred',state:'pending'}];
    const captures=api.activityGroups({features:[source]}).flatMap(group=>[...group.actions.values()].flat());
    assert.equal(captures.filter(obs=>obs.phase.index>=0).length,2);
    assert.deepEqual(captures.filter(obs=>obs.rows.length).map(obs=>[obs.phase.index,obs.rows.length]),[[-1,1]]);
    const html=api.phaseEvidence(captures.find(obs=>obs.phase.index===-1));
    assert.ok(html.includes('처리 결과 미확인 1건'));
    assert.ok(!html.includes('신규 전송 0건'));
    assert.ok(!html.includes('전송 오류'));
}
for (const observation of repeats) {
    const html=api.phaseEvidence(observation);
    assert.equal((html.match(/class="exchange"/g)||[]).length,2);
    assert.ok(html.indexOf('GET /posts')>=0 && html.indexOf('GET /posts')<html.indexOf('GET /logo.png'));
    assert.ok(html.includes(observation.f.id+'-api'));
    assert.ok(!html.includes('private-api'));
}
"""
        # Pass the UTF-8 script through stdin instead of the Windows command line.
        # The timeout includes Node startup on a shared CI runner.
        result = subprocess.run(
            [shutil.which("node"), "-", str(dashboard)], input=script,
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
