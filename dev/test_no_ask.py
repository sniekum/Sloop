"""No-ask policy, runtime enforcement and recovery without live agents."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import config as cfg
from sloop.cli import archive_previous
from sloop.loop import Loop
from sloop.prompts import NO_ASK, NoAskBlocked, marker_lines
from sloop.util import load_json
from test_workflow import _make_loop


class NoAskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "project")
        self.p, self.agent = loop.p, loop.agents["planner"]
        self.p.cp(1).mkdir(parents=True, exist_ok=True)
        self.card = self.p.cp(1) / "planner.task.md"
        self.out = self.p.cp(1) / "planner.md"
        loop.st["checkpoint"] = {"id": 1, "reason": "test"}

    def switch(self, state="on"):
        result = list(self.loop.handle("no-ask", [state]))[-1]
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.loop.status()["no_ask"], state == "on")

    def test_scope_restart_new_run_and_restore(self):
        self.assertFalse(self.p.no_ask)
        self.assertFalse(list(self.loop.handle("no-ask", ["maybe"]))[-1]["ok"])
        self.switch()
        self.loop.save()
        restarted = Loop(self.p, load_json(self.p.state, {}), self.loop.args)
        self.assertTrue(restarted.status()["no_ask"])
        self.assertFalse(_make_loop(self.p.repo.parent / "other").p.no_ask)
        archive_previous(self.p)
        self.assertTrue(self.p.no_ask)
        self.switch("off")
        self.assertIn("NEEDS_HUMAN", self.p.protocol.read_text())

    def test_protocol_and_task_cards(self):
        loop = self.loop
        self.p.record.mkdir(exist_ok=True)
        self.p.milestones.write_text("## M1: Evaluate\n- Status: active\n- Done when: verified\n")
        self.switch()
        cards = [self.p.protocol.read_text(), loop.planner_card(1, True), loop.coder_card("t1", 2, True),
                 loop.local_replan_card("t1", self.out, self.card, False)]
        for role in ("bugs", "science"):
            cards += [loop.review_card("t1", role, 2, False), loop.cp_review_card("t1", role, 1, True)]
        for card in cards:
            self.assertIn("No-ask mode is on", card)
            self.assertNotIn("NEEDS_HUMAN", card)
        self.assertNotIn("milestones-proposed.md", cards[1])
        for key in cfg.MARKERS:
            self.assertNotIn("NEEDS_HUMAN", "\n".join(marker_lines(key, no_ask=True)))
        self.switch("off")
        self.assertIn("PLAN: NEEDS_HUMAN", loop.planner_card(1, False))
        self.assertIn("STATUS: NEEDS_HUMAN", loop.coder_card("t1", 2, False))

    def test_no_grants_or_human_attribution(self):
        self.switch()
        self.out.write_text("PLAN: NEEDS_HUMAN: Approve swarm?\n")

        def decide(agent, prompt):
            self.assertNotIn("human answered", prompt)
            self.assertNotIn("NEEDS_HUMAN", prompt)
            self.out.write_text("Proceed independently.\nPLAN: CONTINUE\n")

        with patch.object(self.loop, "followup", side_effect=decide), \
             patch("sloop.loop.rewrite_request_plain", side_effect=AssertionError("unexpected rewrite")):
            self.assertEqual(self.loop.resolve_human(self.agent, self.card, self.out, "PLAN", "NEEDS_HUMAN",
                                                     "Approve swarm?", "COMPLETE"), ("CONTINUE", ""))
        self.assertFalse(self.loop.st["pending"])
        self.assertEqual(self.loop.st["q_seq"], 0)
        self.assertFalse(self.loop.pending_record())
        self.assertFalse(self.loop.swarm_auth_remaining())

    def test_headless_reviewer_makes_own_decision(self):
        self.switch()
        reviewer = self.loop.agent_of("t1", "science")
        self.out.write_text("VERDICT: NEEDS_HUMAN: Recheck?\n")

        def run(kind, args, cwd, prompt):
            self.assertIn("VERDICT: CHANGES", prompt)
            self.out.write_text("VERDICT: CHANGES: Missing measurement\n")

        with patch.object(cfg, "HEADLESS_REVIEWERS", True), patch("sloop.loop.run_headless_turn", side_effect=run):
            self.assertEqual(self.loop.resolve_human(reviewer, self.card, self.out, "VERDICT",
                                                     "NEEDS_HUMAN", "", "OK"), ("CHANGES", "Missing measurement"))

    def test_review_followups_keep_headless_mode_and_context(self):
        loop = self.loop
        a = loop.agent_of("t1", "science")
        card, out = self.p.root / "science.task.md", self.p.root / "science.md"
        card.write_text("Review the step.")
        out.write_text("VERDICT: NEEDS_HUMAN: Use the adjusted values?\n")
        replies = []
        def run(agent, spec, prompt):
            self.assertIn(card.name, prompt)
            self.assertIn(out.name, prompt)
            self.assertIn("prefer the raw values", prompt)
            replies.append(prompt)
            out.write_text("incomplete\n" if len(replies) == 1 else "VERDICT: CHANGES: Correct the table\n")
        with patch.object(cfg, "HEADLESS_REVIEWERS", False), \
                patch.object(loop, "wait_for_human", return_value="prefer the raw values"), \
                patch.object(loop, "followup", side_effect=AssertionError("no interactive reviewer")), \
                patch.object(loop, "_headless_review", side_effect=run):
            v, d, _ = loop.review_turn(a, card, None, out, "VERDICT", "step", "step", force_headless=True)
            self.assertEqual(loop.resolve_human(a, card, out, "VERDICT", v, d, "OK"), ("CHANGES", "Correct the table"))
            self.assertEqual(len(replies), 2)
            self.switch()
            out.write_text("VERDICT: NEEDS_HUMAN: Recheck?")
            with patch.object(loop, "wait_for_human", return_value=NO_ASK), \
                    patch.object(loop, "_headless_review", side_effect=lambda *args: out.write_text("VERDICT: OK")):
                self.assertEqual(loop.resolve_human(a, card, out, "VERDICT", "NEEDS_HUMAN", "", ""), ("OK", ""))

    def test_repeated_question_cannot_pass_review(self):
        self.switch()
        self.out.write_text("VERDICT: NEEDS_HUMAN: pass?\n")
        with patch.object(cfg, "HEADLESS_REVIEWERS", False), patch.object(self.loop, "followup") as send:
            with self.assertRaises(NoAskBlocked):
                self.loop.resolve_human(self.loop.agent_of("t1", "bugs"), self.card, self.out, "VERDICT",
                                        "NEEDS_HUMAN", "", "OK")
            self.assertEqual(send.call_count, 2)
        self.assertFalse(self.loop.st["pending"])

    def test_checkpoint_cannot_assume_early_completion(self):
        self.switch()
        self.out.write_text("PLAN: COMPLETE\n")
        with patch.object(self.loop, "marker_turn", return_value=("COMPLETE", "", False)), \
             patch.object(self.loop, "unfinished_milestones", return_value=[{"id": "M1", "status": "active"}]), \
             patch.object(self.loop, "followup") as send:
            with self.assertRaisesRegex(NoAskBlocked, "Missing check-in answer"):
                self.loop.cp_planner(1)
        self.assertNotIn("The human says", str(send.call_args_list))
        self.assertFalse(self.loop.st["pending"])

    def test_no_initial_plan_cannot_loop_forever(self):
        self.switch()
        self.p.plan.write_text("")
        with patch.object(self.loop, "marker_turn", return_value=("CONTINUE", "", False)), \
             patch.object(self.loop, "followup") as send:
            with self.assertRaisesRegex(NoAskBlocked, "initial plan"):
                self.loop.cp_planner(0)
            self.assertEqual(send.call_count, 1)
        self.assertFalse(self.loop.st["pending"])

    def test_mode_switch_during_rewrite(self):
        def switch_mid_rewrite(*args, **kwargs):
            self.switch()
            return {}
        with patch("sloop.loop.rewrite_request_plain", side_effect=switch_mid_rewrite), \
             patch.object(self.loop, "followup", side_effect=lambda *_: self.out.write_text("PLAN: CONTINUE")):
            self.loop.resolve_human(self.agent, self.card, self.out, "PLAN", "NEEDS_HUMAN", "why", "")
        self.assertEqual(self.loop.st["q_seq"], 1)
        self.assertFalse(self.loop.st["pending"])


if __name__ == "__main__":
    unittest.main()
