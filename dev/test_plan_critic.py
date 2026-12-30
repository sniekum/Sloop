"""Checkpoint plan review using a temporary repository and stubbed model calls."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import config as cfg, plan_critic as critic
from sloop.herdr import StopLoop
from sloop.brief_evidence import shortlist
from sloop.prompts import NoAskBlocked
from sloop.record import parse_record_lines
from test_workflow import _make_loop


class CriticTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "repo")
        self.addCleanup(loop.pool.shutdown)
        self.p = loop.p
        self.d = loop.p.cp(3)
        self.d.mkdir(parents=True)
        self.report = self.d / "planner.md"
        self.report.write_text("## For the human\nRun a comparison.\nPLAN: CONTINUE\n")
        self.cp = loop.st["checkpoint"] = dict(
            id=3, stage="plan_critique", plan_value="CONTINUE", planner_started=0,
            validated_plan=loop.p.plan.read_text(), draft_edits=[], reason="scheduled")
        self.stub(cfg, "reload_if_changed", return_value=False)
        self.stub(cfg, "PLAN_CRITIC_ENABLED", True)
        self.original_choose = critic.choose_model
        self.model = self.stub(critic, "choose_model", return_value=dict(kind="agy", name="Test Model"))
        self.ask = self.stub(critic, "_ask", return_value=("Valid.\nPLAN_VERDICT: APPROVE", ""))
        self.turn = self.stub(loop, "turn", side_effect=AssertionError("Unexpected revision"))

    def stub(self, obj, key, *args, **kwargs):
        p = patch.object(obj, key, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def test_triggers(self):
        cp = dict(self.cp, id=1)
        self.assertEqual(critic.triggers(self.loop, cp), [])
        self.assertIn("initial plan", critic.triggers(self.loop, dict(cp, id=0)))
        for v in ("COMPLETE", "CHECK_IN"):
            self.assertFalse(critic.triggers(self.loop, dict(self.cp, plan_value=v)))
        self.assertFalse(critic.triggers(self.loop, dict(self.cp, keep_assignments=True)))
        for extra in (dict(assessments={"t1.bugs": "STUCK"}), dict(proposal_ready=True),
                      dict(goal_edits=["e1"]), dict(handoff={"text": "New task"}),
                      dict(draft_edits=parse_record_lines("HYPOTHESIS_SET: H1: M1: A new idea")[0]),
                      dict(draft_edits=[dict(do="hypothesis_status", status="weakened")])):
            with self.subTest(extra):
                self.assertTrue(critic.triggers(self.loop, dict(cp, **extra)))
        for extra in ("\n### Mode\nconfirmation", "\n## Workstream: extra\n### Objective\nRun probe."):
            self.assertTrue(critic.triggers(self.loop, dict(cp, validated_plan=cp["validated_plan"] + extra)))
        self.assertTrue(critic.triggers(self.loop, dict(cp, validated_plan=cp["validated_plan"].replace("M1", "M2"))))
        self.assertFalse(critic.triggers(self.loop, dict(self.cp, validated_plan=cp["validated_plan"] + "\n### Kind\nbuild")))
        self.loop.team("t1").update(directive_kind="scout")
        self.assertIn("change in research approach", critic.triggers(
            self.loop, dict(cp, validated_plan=cp["validated_plan"] + "\n### Kind\ntest")))
        self.loop.st["code_cleanup"] = {"status": "running"}
        self.assertFalse(critic.triggers(self.loop, self.cp))
        self.loop.st["code_cleanup"] = None
        cfg.PLAN_CRITIC_ENABLED = False
        critic.critique(self.loop, self.cp)
        self.assertEqual(self.cp["plan_critique"]["outcome"], "skipped")
        self.ask.assert_not_called()

    def test_packet_and_approve_replay(self):
        self.loop.add_team("t2")
        self.loop.team("t2").update(active=True, workstream="other")
        review = self.loop.cp_dir("t2", 3) / "review-science.md"
        review.parent.mkdir(parents=True, exist_ok=True)
        review.write_text("## For the human\nIsolated evidence." + "x" * 50000)
        self.cp["draft_edits"] = parse_record_lines("MILESTONE_NOTE: M1: deferred note")[0]
        critic.critique(self.loop, self.cp)
        packet = critic.packet(self.loop, self.cp)
        self.assertLess(len(packet.encode()), 25000)
        self.assertIn("Isolated evidence.", packet)
        self.assertIn("deferred note", packet)
        self.assertIn("Test question.", packet)
        self.assertEqual(self.cp["plan_critique"]["outcome"], "approved")
        self.assertTrue((self.d / "draft/plan-draft.md").exists())
        self.cp["plan_critique"].pop("verdict")
        self.cp["plan_critique"].pop("outcome")
        critic.critique(self.loop, self.cp)
        self.ask.assert_called_once()
        self.turn.assert_not_called()

    def test_long_plans_do_not_hide_other_teams_or_controls(self):
        self.cp["plan_critique"] = {"trigger_reasons":["scheduled"]}
        self.cp["draft_edits"] = [dict(do="claim_evidence", line="x" * 6000)]
        self.p.notebook.write_text("## Human constraints\nStay within budget.\n## Current assignment\n" + "a " * 8000)
        self.report.write_text("## For the human\n" + "Planning. " * 500)
        streams = []
        for i in range(1, 9):
            tid = f"t{i}"
            if i > 1:
                self.loop.add_team(tid)
            self.loop.team(tid).update(active=True, workstream=f"ws{i}", cp_steps=[i])
            self.loop.feed_add(dict(kind="step", step=i, team=tid, finalized=True, status="STEP_DONE",
                                    summary="x"*2000, verdicts={"bugs":"OK","science":"CHANGES"},
                                    objections={"science":[f"Flaw-{i} " + "extra " * 500]}))
            streams.append(f"## Workstream: ws{i}\n### Objective\nGoal-{i} " + "背景 " * 2000 +
                           f"\n### Hypotheses & test\nTest-{i}\n### Out of scope\nLimit-{i}\n"
                           f"### Constraints\nBoundary-{i}\n### Done when\nStop-{i}\n")
        self.cp.update(validated_plan="\n".join(streams))
        packet = critic.packet(self.loop, self.cp)
        self.assertLessEqual(len(packet.encode()), 24500)
        for i in range(1, 9):
            for thing in ("Goal", "Test", "Limit", "Boundary", "Flaw", "Stop"):
                self.assertIn(f"{thing}-{i}", packet)

    def test_fail_open(self):
        for text, err in [("", "timed out"), ("PLAN_VERDICT: UNKNOWN", ""),
                          ("PLAN_VERDICT: APPROVE\nPLAN_VERDICT: CHALLENGE", ""),
                          ("2. Missing control\nPLAN_VERDICT: CHALLENGE", "")]:
            (self.d / "plan-critique.md").unlink(missing_ok=True)
            cp = dict(self.cp)
            self.ask.return_value = (text, err)
            critic.critique(self.loop, cp)
            self.assertEqual(cp["plan_critique"]["outcome"], "error_skipped")
            self.assertEqual(self.p.plan.read_text(), cp["validated_plan"])
        self.model.return_value = None
        critic.critique(self.loop, self.cp)
        self.assertEqual(self.cp["plan_critique"]["outcome"], "error_skipped")

    def challenge(self, action):
        self.ask.return_value = ("1. Add control\n2. Change setting\nPLAN_VERDICT: CHALLENGE", "")
        self.turn.side_effect = action
        critic.critique(self.loop, self.cp)

    def test_stop_revision_and_resume_partial(self):
        def stop(*args, **kwargs):
            self.loop.stop_req.set()
            raise StopLoop("stopped")
        with self.assertRaises(StopLoop):
            self.challenge(stop)
        self.assertEqual(self.cp["stage"], "plan_critique")
        self.assertEqual(self.cp["plan_critique"]["verdict"], "CHALLENGE")
        self.loop.stop_req.clear()
        before = self.p.plan.read_text()
        def revise(a, task, make, check, *args, **kwargs):
            self.assertIn("planner-revised.md", make(False))
            f = self.d / "revision"
            (f / "PLAN.md").write_text(before.replace("Test question", "Test control"))
            (f / "NOTEBOOK.md").write_text("Use a control")
            (f / "planner-revised.md").write_text(
                "## For the human\nWe added a control.\n## Critique decisions\n"
                "1. REVISE: Added control.\n2. OVERRULE: Setting already fixed.\nPLAN: CONTINUE\n")
            return check(), False
        self.challenge(revise)
        self.ask.assert_called_once()
        self.assertEqual(self.cp["plan_critique"]["outcome"], "revised_partial")
        self.assertEqual(self.p.plan.read_text(), before)
        critic.finalize(self.loop, self.cp)
        critic.finalize(self.loop, self.cp)
        self.assertIn("Test control", self.p.plan.read_text())
        self.assertIn("We added", self.report.read_text())
        self.assertEqual(self.p.notebook.read_text(), "Use a control")
        self.assertEqual((self.d / "draft/plan-draft.md").read_text(), before)

    def test_invalid_revision_publishes_nothing(self):
        original = self.p.notebook.read_text()
        draft = self.d / "skills-proposal.json"
        draft.write_text('{"base_version":1}')
        def invalid(a, task, make, check, *args, **kwargs):
            f = self.d / "revision"
            (f / "NOTEBOOK.md").write_text("bad notebook")
            (f / "skills-proposal.json").write_text("{}")
            (f / "knowledge-proposal.json").write_text("{}")
            (f / "planner-revised.md").write_text("PLAN: NEEDS_HUMAN")
            self.assertIsNone(check())
            return None, True
        self.challenge(invalid)
        critic.finalize(self.loop, self.cp)
        self.assertEqual(self.cp["plan_critique"]["outcome"], "revision_failed_kept_draft")
        self.assertEqual(self.p.notebook.read_text(), original)
        self.assertEqual(draft.read_text(), '{"base_version":1}')
        self.assertFalse((self.d / "knowledge-proposal.json").exists())

    def test_same_provider_and_overruled_reasons_reach_brief(self):
        self.model.return_value = dict(kind=self.loop.agents["planner"].kind, name="Same provider")
        def overrule(a, task, make, check, *args, **kwargs):
            (self.d / "revision/planner-revised.md").write_text(
                "## For the human\nKeeping this path.\n## Critique decisions\n"
                "1. OVERRULE: Existing control suffices.\n2. OVERRULE: Fixed in advance.\nPLAN: CONTINUE\n")
            return check(), False
        self.challenge(overrule)
        info = self.cp["plan_critique"]
        self.assertEqual(info["outcome"], "overruled")
        self.assertFalse(info["cross_provider"])
        self.loop.feed_add(dict(kind="checkpoint", id=3, plan_critique=info))
        prompt = shortlist(self.loop.repo)[0]
        self.assertIn("Add control", prompt)
        self.assertIn("Existing control suffices", prompt)
        self.assertIn("Fixed in advance", prompt)

    def test_revised_record_and_order_replace_draft(self):
        self.p.milestones.parent.mkdir(exist_ok=True)
        self.p.milestones.write_text("## M1: Test\nStatus: active\nObjective: Probe.\nDone when: Checked.\n")
        self.report.write_text("## For the human\nProbe.\n## Record\nMILESTONE_NOTE: M1: old note\n"
                               "ORDER_MET: O1: YES: Old condition.\nPLAN: CONTINUE\n")
        self.cp["draft_edits"] = self.loop.scan_record(
            self.loop.agents["planner"], self.report, {"checkpoint": 3}, hold=False)
        self.loop.st["orders"] = [dict(id="O1", active=True, when="First", then="pause"),
                                  dict(id="O2", active=True, when="Second", then="pause")]
        self.stub(self.loop, "alert")
        def revise(a, task, make, check, *args, **kwargs):
            (self.d / "revision/planner-revised.md").write_text(
                "## For the human\nRevising scope.\n## Critique decisions\n"
                "1. REVISE: Control now recorded.\n2. REVISE: Setting now recorded.\n"
                "## Record\nMILESTONE_NOTE: M1: control and setting\n"
                "ORDER_MET: O2: YES: Validated.\nPLAN: CONTINUE\n")
            return check(), False
        self.challenge(revise)
        self.assertEqual(self.cp["plan_critique"]["outcome"], "revised")
        self.assertFalse(self.loop.pending_record())
        self.cp["stage"] = "finalize_plan"
        critic.finalize(self.loop, self.cp)
        critic.finalize(self.loop, self.cp)
        self.assertEqual([r["text"] for r in self.loop.pending_record()], ["control and setting"])
        self.assertEqual([o["active"] for o in self.loop.st["orders"]], [True, False])
        self.loop.alert.assert_called_once()

    def test_external_change_during_review_blocks_publication(self):
        critic.critique(self.loop, self.cp)
        self.report.write_text("Unexpected replacement\nPLAN: CONTINUE\n")
        scan = self.stub(self.loop, "scan_orders")
        with self.assertRaises(NoAskBlocked):
            critic.finalize(self.loop, self.cp)
        scan.assert_not_called()

    def test_auto_selection_and_override(self):
        chosen = dict(kind="codex", ok=True)
        # This test calls the actual resolver, with model availability stubbed.
        with patch.object(cfg, "PLAN_CRITIC_MODEL", ""), \
             patch.object(cfg, "resolve_model_setting", return_value=(chosen, "", "", [])) as resolve:
            self.assertEqual(self.original_choose("agy"), chosen)
            resolve.assert_called_with("PLAN_CRITIC_MODEL", "codex:gpt-6.3-astra@high")
            self.original_choose("codex")
            resolve.assert_called_with("PLAN_CRITIC_MODEL", "agy:gemini-4-neon@high")
        with patch.object(cfg, "PLAN_CRITIC_MODEL", "claude:opus@high"), \
             patch.object(critic, "resolve_cross_provider_reviewer", return_value=(chosen, "", "")) as resolve:
            self.original_choose("agy")
            resolve.assert_called_once_with("PLAN_CRITIC_MODEL", "agy", reload=False)

    def test_stop_during_review(self):
        def stop(*a):
            self.loop.stop_req.set()
            return "", "cancelled"
        self.ask.side_effect = stop
        with self.assertRaises(StopLoop):
            self.loop._run_checkpoint_stages(self.cp, 3)
        self.assertNotIn("outcome", self.cp["plan_critique"])
        self.loop.stop_req.clear()
        self.ask.side_effect = None
        apply = self.stub(self.loop, "cp_apply")
        self.stub(self.loop, "cp_planner", side_effect=AssertionError("draft replayed"))
        self.loop._run_checkpoint_stages(self.cp, 3)
        apply.assert_called_once_with(3)
        self.assertEqual(self.cp["stage"], "apply")

    def test_stale_scope_replans_without_replaying_verdict(self):
        critic.critique(self.loop, self.cp)
        self.cp["goal_edits"] = ["old"]
        self.assertTrue(critic.stale(self.loop, self.cp))
        self.assertNotIn("plan_critique", self.cp)
        self.assertEqual(self.cp["stage"], "planner")
        self.assertFalse(self.report.exists())
        self.assertTrue(list(self.d.glob("superseded-*/plan-critique.md")))

    def test_orders_proposals_and_records_wait_for_final_report(self):
        self.p.milestones.parent.mkdir(exist_ok=True)
        ms = "## M1: Probe\nStatus: active\nObjective: Explain.\nDone when: Reproduced.\n"
        self.p.milestones.write_text(ms)
        (self.d / "milestones-proposed.md").write_text(ms.replace("Probe", "Compare"))
        self.report.write_text("## For the human\nReady.\n## Record\nMILESTONE_NOTE: M1: new note\n"
                               "ORDER_MET: O1: YES: Finished.\nPLAN: CONTINUE\n")
        self.loop.st["orders"] = [{"id":"O1", "active":True, "when":"Finished", "then":"pause"}]
        self.cp.update(stage="planner", stage_started=0)
        self.stub(self.loop, "marker_turn", return_value=("CONTINUE", "", False))
        fire = self.stub(self.loop, "fire_order")
        self.loop.scan_orders(self.report, self.loop.agents["planner"])
        self.cp["plan_value"] = self.loop.cp_planner(3)
        fire.assert_not_called()
        self.assertFalse(self.loop.pending_record())
        self.assertFalse(self.loop.st.get("proposals"))
        self.assertTrue(self.cp["proposal_ready"])
        self.cp.update(stage="plan_critique")
        critic.critique(self.loop, self.cp)
        self.cp.update(stage="finalize_plan")
        critic.finalize(self.loop, self.cp)
        fire.assert_called_once()
        self.assertEqual(len(self.loop.pending_record()), 1)
        self.assertEqual(len(self.loop.st["proposals"]), 1)

    def test_agent_info_reflects_live_and_latest_critique(self):
        # Idle before any critique
        self.loop.st["checkpoint"] = None
        info = critic.agent_info(self.loop.repo, self.loop.st, planner_kind="agy")
        self.assertIsNotNone(info)
        self.assertEqual(info["label"], "plan-critic")
        self.assertEqual(info["role"], "plan_critic")
        self.assertTrue(info["readonly"])
        self.assertEqual(info["activity"], "idle")
        self.assertEqual(info["turns"], 0)
        self.assertIsNone(info["latest_critique"])

        # Reviewing an active checkpoint
        active = {"id": 3, "stage": "plan_critique", "stage_started": 0,
                  "plan_critique": {"trigger_reasons": ["entering confirmation"]}}
        live = critic.agent_info(self.loop.repo, self.loop.st, planner_kind="agy", active_cp=active)
        self.assertEqual(live["activity"], "reviewing checkpoint c03")
        self.assertEqual(live["active_reasons"], ["entering confirmation"])

        # Completed critique with saved plan-critique.md
        (self.d / "plan-critique.md").write_text("Looks solid.\nPLAN_VERDICT: APPROVE\n")
        self.loop.st["checkpoints"].append({
            "id": 3,
            "plan_critique": {"outcome": "approved", "verdict": "APPROVE", "model": "GPT-6.3-Astra (High)",
                              "provider": "codex", "cross_provider": True, "trigger_reasons": ["initial plan"],
                              "summary": "Looks solid.", "duration_sec": 12.4},
        })
        done = critic.agent_info(self.loop.repo, self.loop.st, planner_kind="agy")
        self.assertEqual(done["turns"], 1)
        self.assertEqual(done["latest_critique"]["checkpoint"], 3)
        self.assertEqual(done["latest_critique"]["outcome"], "approved")
        self.assertTrue(done["latest_critique"]["file"].endswith("c03/plan-critique.md"))

        # Hidden when disabled and not actively running
        with patch.object(cfg, "PLAN_CRITIC_ENABLED", False):
            self.assertIsNone(critic.agent_info(self.loop.repo, self.loop.st, planner_kind="agy"))


if __name__ == "__main__":
    unittest.main()
