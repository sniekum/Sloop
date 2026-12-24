"""Offline coverage for research modes across planning, work, review and the record."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import herdr_loop as H
from sloop import config as cfg
from sloop.loop import Loop
from sloop.record import directive_mode
from sloop.util import jsonl_dicts
from test_workflow import _make_loop


class ResearchModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "repo")
        self.p, self.team = loop.p, loop.team("t1")
        for stub in (patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False),
                     patch.object(loop, "check_disk_guard", return_value=False),
                     patch.object(loop, "parallel", return_value=[("OK", "", False)] * 2),
                     patch.multiple(loop, **{name: (lambda *a, **kw: None) for name in
                                            ("request_briefing", "ensure_team_agents", "archive_old",
                                             "storage_hygiene", "fire_event")})):
            stub.start()
            self.addCleanup(stub.stop)

    def checkpoint(self, k):
        self.p.cp(k).mkdir(parents=True, exist_ok=True)
        self.loop.st["checkpoint"] = {"id": k, "stage": "planner", "reason": "test", "stage_started": time.time()}

    def test_optional_mode_field(self):
        for text in ("", "### Objective\nconfirmation", "### Model\nconfirmation",
                     "```md\n### Mode\nconfirmation\n```", "> ### Mode\n> confirmation"):
            self.assertEqual(H.plan_mode(text), "exploration")
        for text in ("### Mode\nconfirmation", "### mode: CONFIRMATION", "### Mode\n\nConfirmation\n### Why\nx"):
            mode, body = directive_mode(text)
            self.assertEqual(mode, "confirmation")
            self.assertIn("### Mode\nconfirmation", body)
            self.assertEqual(H.plan_mode(body), mode)
        for text in ("### Mode", "### Mode\n### Why\nconfirmation", "### Mode: both", "### Mode\nconfirmation\nexploration",
                     "### Mode\nexploration\n### Mode\nconfirmation"):
            with self.assertRaises(ValueError):
                H.plan_mode(text)

    def test_separate_team_modes_and_invalid_plan_at_apply(self):
        loop = self.loop
        self.checkpoint(1)
        self.p.plan.write_text("## Workstream: ws1\n### Mode: confirmation\n## Workstream: ws2\n### Objective\nDev")
        with patch.object(loop, "ensure_clone"), patch.object(loop, "max_teams", return_value=2):
            loop.cp_apply(1)
        self.assertIn("Research mode: confirmation", loop.coder_card("t1", 1, False))
        self.assertIn("Research mode: exploration", loop.coder_card("t2", 2, False))
        self.checkpoint(2)
        self.p.plan.write_text("## Workstream: ws1\n### Mode: discovery")
        with self.assertRaises(ValueError):
            loop.cp_apply(2)
        self.assertEqual(self.team["mode"], "confirmation")

    def test_global_assignment_resets_on_omission_and_fallback_preserves_local(self):
        loop = self.loop
        self.checkpoint(1)
        original = self.p.plan.read_text()
        self.p.plan.write_text(original + "\n### Mode: confirmation\n")
        loop.cp_apply(1)
        self.assertEqual(self.team["mode"], "confirmation")
        self.assertIn("### Mode\nconfirmation", (self.p.directives / "D002-t1.md").read_text())
        self.checkpoint(2)
        self.p.plan.write_text(original)
        loop.cp_apply(2)
        self.assertEqual(self.team["mode"], "exploration")
        self.team.update(workstream="local", directive="D003L1", mode="confirmation")
        self.checkpoint(3)

        def broken(*args):
            self.p.plan.write_text(original + "\n### Mode\nbogus")
            return "CONTINUE", "", False

        with patch.object(loop, "marker_turn", side_effect=broken), patch.object(loop, "followup") as retry:
            loop.cp_planner(3)
            self.assertEqual(retry.call_count, 1)
        loop.cp_apply(3)
        self.assertEqual(self.p.plan.read_text(), original)
        self.assertEqual((self.team["directive"], self.team["mode"]), ("D003L1", "confirmation"))

    def test_local_replan_and_legacy_restart(self):
        loop = self.loop
        with patch.object(loop, "_other_team_long_busy", return_value=True):
            def assign(a, card, make, out, *args):
                self.assertIn("current mode exploration", make(False))
                out.with_suffix(".directive.md").write_text("## Workstream: ws1\n### Mode\nconfirmation")
                return "CONTINUE", "", False

            with patch.object(loop, "marker_turn", side_effect=assign):
                self.assertTrue(loop.local_replan_team("t1"))
        self.assertEqual(self.team.pop("mode"), "confirmation")
        loop.save()
        restored = Loop(self.p, H.load_json(self.p.state, {}), loop.args)
        self.assertEqual(restored.team("t1")["mode"], "confirmation")
        self.team.update(step=7)
        loop.save()
        restored = Loop(self.p, H.load_json(self.p.state, {}), loop.args)
        self.assertEqual(restored.team("t1")["step_mode"], "unknown")
        legacy = restored.coder_card("t1", 7, False)
        self.assertIn("legacy step", legacy)
        self.assertNotIn("No formal pre-trial registration", legacy)

    def test_rules_and_both_reviewers(self):
        loop = self.loop
        self.checkpoint(1)
        self.p.notes.write_text("Existing evaluation rules still apply")
        loop.write_protocol()
        proto = self.p.protocol.read_text()
        for text in ("They override this protocol", "### Mode\nexploration", '"mode":"confirmation"',
                     "No formal pre-trial registration", "trial table", "custody", "independent evaluation"):
            self.assertIn(text, proto)
        for mode in ("exploration", "confirmation"):
            self.team.update(mode=mode, cp_steps=[1, 2], cp_modes={"1": "exploration", "2": "confirmation"})
            for fresh in (True, False):
                coder = loop.coder_card("t1", 3, fresh)
                self.assertIn("Research mode: " + mode, coder)
                self.assertIn('"mode": "' + mode + '"', coder)
                self.assertEqual("Before observation" in coder, mode == "confirmation")
                self.assertEqual("sanity-check" in coder, mode == "exploration")
                for role in ("science", "bugs"):
                    review = loop.review_card("t1", role, 3, fresh)
                    self.assertIn("Research mode: " + mode, review)
                    self.assertIn("- **" + mode.title() + ".**", review)
                    cp = loop.cp_review_card("t1", role, 1, fresh)
                    self.assertIn("Research mode: " + mode, cp)
                    self.assertIn("(exploration)", cp)
                    self.assertIn("(confirmation)", cp)
            self.assertIn("mode " + mode, loop.planner_card(1, False))
        self.assertIn("Never return `VERDICT: CHANGES` for missing pre-registration", proto)
        self.assertNotIn("CLAIMS.md", loop.cp_review_card("t1", "science", 1, False))

    def test_job_carries_mode_until_result_review(self):
        loop = self.loop
        self.team.update(phase="wait", wait=dict(kind="file", target="done", step=2, since=time.time(),
                                                 mode="exploration", directive="D001"))
        self.checkpoint(1)
        self.p.plan.write_text("## Workstream: ws1\n### Mode\nconfirmation")
        loop.cp_apply(1)
        self.assertEqual(self.team["directive"], "D001")
        (loop.repo / "done").touch()
        loop.phase_wait("t1")
        loop.st["next_step"] = 3
        def coder(a, card, make, out, *args, **kwargs):
            self.assertIn("Research mode: exploration", make(False))
            self.p.results.write_text('{"team":"t1","step":3,"id":"late","mode":"confirmation"}\n')
            return "STEP_DONE", "", False
        with patch.object(loop, "marker_turn", side_effect=coder):
            loop.phase_coder("t1")
        self.assertIsNone(self.team["wait_result"])
        self.assertEqual(jsonl_dicts(self.p.results)[0]["mode"], "exploration")
        self.assertIn("late recorded as exploration", loop.review_card("t1", "science", 3, False))
        loop.phase_review("t1")
        step = [e for e in jsonl_dicts(self.p.feed) if e["kind"] == "step"][-1]
        self.assertEqual((step["mode"], step["launch_step"], step["directive"]), ("exploration", 2, "D001"))
        self.assertIsNotNone(loop.st["checkpoint"])

    def test_owned_results_and_isolated_collection(self):
        p, loop = self.p, self.loop
        p.results.write_text('{"id":"legacy"}\n{"id":"dev","team":"t1","step":4,"mode":"confirmation"}\n'
                             '{"id":"peer","team":"t3","step":5,"mode":"confirmation"}\n')
        self.team.update(step=4, step_mode="exploration", results_mark=1)
        loop.collect_results("t1")
        loop.add_team("t2")
        loop.team("t2").update(step=6, step_mode="confirmation", results_mark=0)
        src = loop.team_dir("t2") / cfg.RESULTS_FILE
        src.parent.mkdir(exist_ok=True, parents=True)
        src.write_text('{"id":"test","step":6}\n')
        loop.collect_results("t2")
        loop.team("t2")["results_offset"] = 0
        loop.collect_results("t2")
        self.assertEqual([e.get("mode") for e in jsonl_dicts(p.results)],
                         [None, "exploration", "confirmation", "confirmation"])
        self.assertEqual(jsonl_dicts(src)[0]["mode"], "confirmation")

    def test_confirmation_does_not_upgrade_diagnostics_or_swarms(self):
        loop, p = self.loop, self.p
        self.team.update(mode="confirmation", step=4, step_mode="confirmation", results_mark=0)
        p.results.write_text('{"id":"diagnostic","step":4,"team":"t1","mode":"exploration"}\n'
                             '{"id":"unowned","step":7,"team":"t1","mode":"confirmation"}\n')
        loop.collect_results("t1")
        self.assertEqual([r["mode"] for r in jsonl_dicts(p.results)], ["exploration", "unknown"])
        with self.assertRaisesRegex(ValueError, "exploration"):
            loop.start_swarm("t1", "compare ideas")
        wd = loop.repo / "explorer"
        src = wd / cfg.RESULTS_FILE
        src.parent.mkdir(parents=True)
        src.write_text('{"id":"try","mode":"confirmation"}\n')
        loop._collect_explorer_results("t1", {"id": "sw", "round": 1}, "s1", wd, 0)
        self.assertEqual(jsonl_dicts(p.results)[-1]["mode"], "exploration")

    def test_claim_scope_and_order(self):
        loop, p = self.loop, self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Transfer\n- Status: active\n- Done when: [confirmation] Transfer works\n")
        loop.write_protocol()
        self.assertIn("Held-out claims require confirmation", p.protocol.read_text())
        p.results.write_text('{"id":"a","mode":"exploration","hypothesis":"h","expected":"e"}\n'
                             '{"id":"b","mode":"confirmation","registration":"p","hypothesis":"h","expected":"e"}\n')
        self.assertEqual([e["preregistered"] for e in H.experiments_view(loop.repo)], [True, False])
        def change(role, text, src):
            agent = loop.agents["planner"] if role == "planner" else loop.agent_of("t1", role)
            changes, problems = loop.check_record(agent, text, src, {})
            if not problems:
                loop.hold_record(src, changes)
            return problems
        done = "MILESTONE_CHECK: M1: 1: met: checked\nMILESTONE_STATUS: M1: done: checked"
        self.assertFalse(change("coder", "CLAIM_NEW: M1: c1: Measured on development\nCLAIM_EVIDENCE: c1: a: dev", "a"))
        self.assertFalse(change("science", "CLAIM_STATUS: c1: supported: checked", "s"))
        self.assertTrue(change("planner", done, "d"))
        self.assertFalse(change("coder", "CLAIM_EVIDENCE: c1: b: held-out test", "b"))
        self.assertTrue(change("planner", done, "d"))
        self.assertFalse(change("science", "CLAIM_STATUS: c1: supported: independently verified", "s2"))
        saved = p.results.read_text()
        p.results.write_text(saved + '{"id":"b","mode":"confirmation"}\n')
        self.assertTrue(change("planner", done, "d"))
        p.results.write_text(saved)
        self.assertFalse(change("planner", done, "d"))
        loop.apply_record(1)
        self.assertEqual(loop.milestones()[0]["status"], "done")
        for label in ("[exploration]", "[confirmation]"):
            self.assertIn(label, p.claims_md.read_text())


if __name__ == "__main__":
    unittest.main()
