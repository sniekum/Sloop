"""Open-ended goals, research prompts and task handoffs. All projects are disposable."""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_workflow import _make_loop
from sloop import briefing, cards, cli, memory_words, record, slides, slides_story
from sloop.loop import Loop
from sloop.prompts import protocol_text
from sloop.util import Paths


class TaskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        self.loop = _make_loop(self.repo)
        self.p = self.loop.p
        self.p.record.mkdir()
        goal, ms = record.quick_record("Cut total latency below 20 ms")
        self.p.objective.write_text(goal)
        self.p.milestones.write_text(ms)
        for target in ("request_briefing", "request_slides", "ensure_team_agents", "archive_old", "storage_hygiene"):
            mock = patch.object(self.loop, target)
            mock.start()
            self.addCleanup(mock.stop)

    def handoff(self, answer="No feasible candidate."):
        l = self.loop
        k = len(l.st["checkpoints"])
        l.st["checkpoint"] = {"id": k, "plan_value": "CHECK_IN", "reason": "done"}
        self.p.cp(k).mkdir(parents=True, exist_ok=True)
        (self.p.cp(k) / "planner.md").write_text("## For the human\n" + answer + "\nPLAN: CHECK_IN\n")
        l.cp_apply(k)
        self.assertTrue(l.st["paused"])
        self.assertEqual(l.st["waiting_checkin"]["text"], answer)

    def test_kind_only_changes_the_explicit_record(self):
        self.assertTrue(record.record_view(self.repo)["open_ended"])
        ms = self.p.milestones.read_text()
        ordinary = ms.replace("- Kind: open-ended\n", "")
        self.assertEqual(record.milestones_diff(ms, ordinary)[0]["fields"], ["kind"])
        for text in (ordinary, ms.replace("open-ended", "other"), ms + "\n## M2: Verify\n"):
            self.p.milestones.write_text(text)
            self.assertFalse(self.loop.is_open_ended())
        self.p.milestones.write_text(ms)
        self.p.capabilities.write_text("## C1: Runner\n- Status: planned\n")
        self.assertFalse(self.loop.is_open_ended())
        self.p.capabilities.write_text("## C1: Runner\n- Status: dropped\n")
        self.assertTrue(self.loop.is_open_ended())

    def test_multiline_kickoff_and_references(self):
        text = "# Explore\n## M2: pasted heading\n- Status: done\nSecond paragraph."
        goal, ms = record.quick_record(text)
        self.assertIn(text, goal)
        self.assertEqual([(m["id"], m["status"]) for m in record.parse_milestones(ms)], [("M1", "active")])
        with self.assertRaises(ValueError):
            record.quick_record(" \n")
        with self.assertRaises(SystemExit):
            cli.wizard(self.p, types.SimpleNamespace(quick_task=True))
        self.assertEqual(self.loop.milestones()[0]["status"], "active")

    def test_bad_reference_and_failed_branch_never_write_record(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            args = types.SimpleNamespace(quick_task=True, goal_files=["missing"], prompt="task",
                                         yes=True, no_branch=False)
            with self.assertRaises(SystemExit):
                cli.wizard(Paths(repo), args)
            args.goal_files = []
            with patch.object(cli, "is_git", return_value=True), patch.object(
                    cli, "git", side_effect=["main", RuntimeError("branch failed")]):
                with self.assertRaisesRegex(SystemExit, "branch failed"):
                    cli.wizard(Paths(repo), args)
            self.assertFalse(Paths(repo).record.exists())

    def test_cards_and_prior_measurement(self):
        l = self.loop
        l.request_checkpoint("check")
        self.assertIn("Working hypotheses", l.planner_card(0, False))
        self.assertNotIn("milestones-proposed.md", l.planner_card(0, False))
        self.assertIn("Hypotheses & test", protocol_text(l))
        self.assertIn("expected vs. observed", l.coder_card("t1", 2, True))
        row = dict(kind="step", run=l.st["run_id"], team="t1", step=1, mode="exploration",
                   workstream="ws1", directive="D001", exploration_progress="measurement", summary="Old observation")
        self.p.feed.write_text(json.dumps(row) + "\n")
        self.assertIn("Old observation", l.review_card("t1", "science", 2, True))
        self.assertNotIn("Prior reviewed measurement", l.review_card("t1", "bugs", 2, True))
        with self.p.feed.open("a") as f:
            f.write('{"kind":"rollback"}\n')
        self.assertFalse(cards._prior_measurement(l, "t1"))

    def test_no_empty_plan_fallback_or_duplicate_on_restart(self):
        l = self.loop
        self.p.plan.write_text("## Workstream: stale\n### Objective\nRepeat.\n")
        self.handoff()
        self.assertFalse(l.active_teams())
        st = json.loads(self.p.state.read_text())
        resumed = Loop(self.p, st, types.SimpleNamespace(wait_poll_sec=1))
        self.assertEqual(len([m for m in st["convo"] if m["kind"] == "checkin"]), 1)
        self.assertTrue(st["paused"])
        self.assertTrue(list(resumed.handle("checkin", ["off"]))[-1]["ok"])
        self.assertTrue(st["paused"])
        list(resumed.handle("resume", []))
        self.assertEqual(st["checkpoint"]["stage"], "planner")
        self.assertFalse(st.get("waiting_checkin"))
        self.assertFalse(resumed.active_teams())
        list(resumed.handle("resume", []))
        self.assertEqual(st["checkpoint"]["id"], 1)

    def test_handoff_does_not_consume_live_job(self):
        t = self.loop.team("t1")
        t.update(phase="wait", wait={"kind": "file", "step": 4, "mode": "exploration"})
        self.handoff()
        self.assertEqual(t["wait"]["step"], 4)
        self.assertTrue(t["active"])
        list(self.loop.handle("resume", []))
        self.assertEqual(self.loop.st["checkpoint"]["stage"], "merge")

    def test_invalid_milestone_and_informal_result(self):
        self.p.plan.write_text("## Workstream: ws1\n### Objective\nMeasure.\n")
        self.assertIsNone(self.loop.plan_milestones_problem())
        self.p.plan.write_text(self.p.plan.read_text() + "### Milestone\nM22\n")
        self.assertTrue(self.loop.plan_milestones_problem())
        self.loop.team("t1").update(step=1, step_mode="exploration", results_mark=0)
        row = dict(id="E1", step=1, team="t1", hypothesis="H1", expected="faster", metrics={"ms": 27})
        self.p.results.write_text(json.dumps(row) + "\n")
        self.loop.collect_results("t1")
        result = json.loads(self.p.results.read_text())
        self.assertEqual(result["milestone"], "M1")
        self.assertFalse(record._preregistered(result))

    def test_long_exchange_persists_without_bloating_live_state(self):
        from sloop.steering import view
        loop = self.loop
        def answer(agent, card, *args, **kwargs):
            card.parent.mkdir(exist_ok=True)
            card.with_suffix("").with_suffix(".reply.md").write_text("r"*70000)
        with patch.object(loop, "turn", side_effect=answer):
            response = list(loop.converse(loop.agents["planner"], "p"*6000, client_id="unique"))[-1]
        item = view(loop.repo)["messages"][-1]
        self.assertEqual(item["reply"], "r"*65536)
        self.assertEqual(item["prompt"], "p"*6000)
        self.assertEqual(item["client_id"], "unique")
        for entry in loop.st["convo"][-2:]:
            self.assertLessEqual(len(entry["text"]), 4000)
            for field in ("msg_id", "run_id", "client_id"):
                self.assertEqual(entry[field], response[field])
        self.assertEqual(loop.st["steering_rev"], 1)

    def test_conversation_uses_real_controller_state(self):
        l = self.loop
        self.handoff()
        acts = []
        def answer(agent, card, make_card, *args, **kwargs):
            self.assertIn("Paused after this answer", make_card(True))
            card.parent.mkdir(parents=True, exist_ok=True)
            card.with_name(card.name.replace("task.md", "reply.md")).write_text("Answer")
            card.with_name(card.name.replace("task.md", "actions.json")).write_text(json.dumps(acts))
        with patch.object(l, "turn", side_effect=answer):
            for action in ([], [{"do": "tell"}], [{"do": "checkpoint"}], [{"do": "swarm"}]):
                acts[:] = action
                list(l.converse(l.agents["planner"], "What did it show?"))
                self.assertTrue(l.st["paused"])
                self.assertFalse(l.st["checkpoint"])
                self.assertFalse(l.team("t1").get("pending_swarm"))
            # Non-starting actions (like standing orders or cadence settings) still apply during check-in.
            acts[:] = [{"do": "set", "checkpoint_every": 7}]
            list(l.converse(l.agents["planner"], "Checkpoints every 7 steps please"))
            self.assertTrue(l.st["paused"])
            self.assertEqual(l.st["checkpoint_every"], 7)
            # gui_state preserves convo IDs so the UI slices pre-check-in messages accurately.
            g = l.gui_state()
            self.assertIn(l.st["waiting_checkin"]["id"], [m.get("id") for m in g["convo"]])
            # A resume error does not lose the reply or strand the UI.
            l.st["pending"].append({"id": "q1", "agent": "planner", "reason": "r", "question": "q", "since": 0})
            acts[:] = [{"do": "resume"}]
            res = list(l.converse(l.agents["planner"], "Try starting now"))[-1]
            self.assertTrue(res["ok"])
            self.assertIn("couldn't resume", res["msg"])
            self.assertTrue(l.st["paused"])
            l.st["pending"].clear()
            acts[:] = [{"do": "resume"}]
            list(l.converse(l.agents["planner"], "Now measure input overhead"))
        self.assertEqual(l.st["checkpoint"]["request"], "Now measure input overhead")
        self.assertFalse(l.st["paused"])
        self.assertTrue(l.recheck.is_set())

    def test_checkin_direct_swarm_uses_only_the_new_assignment(self):
        l = self.loop
        self.handoff()
        def answer(agent, card, *args, **kwargs):
            card.parent.mkdir(parents=True, exist_ok=True)
            card.with_name(card.name.replace("task.md", "reply.md")).write_text("Replanning.")
        with patch.object(l, "turn", side_effect=answer):
            for message in ("Run a 3-explorer swarm on t2", "Run a 3-explorer swarm on t99 for X", "Run a swarm on X?"):
                list(l.converse(l.agents["planner"], message))
                self.assertTrue(l.st["paused"])
            list(l.converse(l.agents["planner"], "Run a 3-explorer swarm on X"))
        self.assertFalse(l.st["paused"])
        self.assertFalse(l.team("t1").get("pending_swarm"))
        auth = json.loads(self.p.state.read_text())["swarm_auth"]
        self.assertEqual((auth["goal"], auth["team"], auth["explorers"], auth["directive"]),
                         ("X", "t1", 3, f"D{l.st['checkpoint']['id'] + 1:03d}"))

    def test_edit_goal_keeps_evidence_and_status(self):
        prior = self.p.objective.read_text()
        self.p.milestones.write_text(self.p.milestones.read_text() + "- Where it stands: see E1\n")
        goal, ms = record.edited_goal(self.repo, prior, "Reduce latency\nwithout sacrificing accuracy.")
        self.assertIn("see E1", ms)
        self.assertIn("- Objective: Reduce latency without sacrificing accuracy.", ms)
        record.write_record(self.repo, goal, ms, "test", why="keep accuracy")
        decision = json.loads(self.p.decisions.read_text())
        self.assertEqual(decision["previous"], prior)
        self.assertEqual(decision["why"], "keep accuracy")
        with self.assertRaises(ValueError):
            record.edited_goal(self.repo, prior, "stale")
        self.loop.record_edit({"goals": "An updated objective"})
        with self.assertRaises(ValueError):
            record.edited_goal(self.repo, goal, "overlapping")

    def test_graduating_replans_before_dispatch(self):
        l = self.loop
        self.handoff()
        ms = self.p.milestones.read_text().replace("- Kind: open-ended\n", "") + "\n## M2: Validate\n"
        l.record_edit({"milestones": ms, "why": "Add validation"})
        list(l.handle("resume", []))
        cp = l.st["checkpoint"]
        self.assertEqual(cp["stage"], "merge")
        cp.update(stage="apply", goal_shape=True, goal_edits=l.goal_edit_ids(), plan_value="CONTINUE")
        l.cp_apply(1)
        self.assertFalse(l.is_open_ended())
        self.assertEqual(cp["stage"], "planner")
        self.assertFalse(l.active_teams())
        self.assertEqual(l.milestones()[0]["id"], "M1")

    def test_conclusion_needs_supported_evidence(self):
        l = self.loop
        self.handoff()
        self.p.milestones.write_text(self.p.milestones.read_text().replace("Status: active", "Status: done"))
        self.assertFalse(list(l.handle("checkin", ["finish"]))[-1]["ok"])
        self.assertTrue(l.st["paused"])
        self.p.claims.write_text(json.dumps({"id": "x", "milestone": "M1", "status": "supported"}) + "\n")
        self.assertTrue(list(l.handle("checkin", ["finish"]))[-1]["ok"])
        self.assertEqual(l.st["phase"], "done")

    def test_cleanup_returns_to_answer(self):
        l = self.loop
        self.handoff()
        for cancel in (True, False):
            l.ask_cleanup({"size": "light"})
            self.assertFalse(l.st["paused"])
            if cancel:
                l.cancel_cleanup()
            else:
                l.st["code_cleanup"].update(status="running", cp=0)
                l.st["checkpoint"].update(plan_value="CHECK_IN")
                l.cp_apply(1)
            self.assertTrue(l.st["paused"])
            self.assertEqual(l.st["waiting_checkin"]["text"], "No feasible candidate.")
            self.assertFalse(l.active_teams())
            self.assertEqual(sum(m["kind"] == "checkin" for m in l.st["convo"]), 1)

    def test_no_stale_plan_even_when_recent(self):
        l = self.loop
        self.handoff()
        list(l.handle("resume", []))
        with patch.object(l, "marker_turn", return_value=("CONTINUE", "", False)), \
             patch.object(l, "scan_record"), patch.object(l, "followup"):
            from sloop.prompts import NoAskBlocked
            with self.assertRaises(NoAskBlocked):
                l.cp_planner(1)
        self.assertFalse(l.active_teams())

    def test_notebook_and_deck(self):
        self.p.notebook.write_text("## Current assignment\nFirst test.\n## Working hypotheses\nH1: cost\n## Decisions\nTime it.")
        ctx = briefing._briefing_context(self.repo)
        self.assertTrue(ctx["open_ended"])
        self.assertEqual(ctx["focus"], "First test.")
        self.assertNotIn("Current milestone", briefing._project_prompt(self.repo, briefing.BRIEFING_PROMPT))
        notes = memory_words._sources(dict(notebook=self.p.notebook.read_text(), human_constraints="", entries={}))
        self.assertNotIn("notebook", notes)
        rules = slides_story.deck_rules(self.loop.rules, True)
        self.assertIn("pieces: []", rules["reporter"])
        self.assertNotIn("System Status Board", rules["reporter"])
        self.assertIn("Next", slides_story.build_inputs(self.repo).read_text())
        cold, accuracy = slides._slides_review_rules()
        self.assertIn("newcomer_answers", slides_story.task_review(cold, True))
        self.assertNotIn("Final System Status Board", slides_story.task_review(accuracy))
        self.assertIn("probe_scores", slides_story.task_review(accuracy))


if __name__ == "__main__":
    unittest.main()
