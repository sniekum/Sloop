"""Objective-led research, prompts and task handoffs. All projects are disposable."""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_workflow import _make_loop
from sloop import briefing, cards, cli, memory_words, plain, record, slides, slides_story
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
        self.p.objective.write_text("# Objective\n\nCut total latency below 20 ms\n")
        self.loop.team("t1").update(milestone=None)
        self.p.plan.write_text("## Workstream: ws1\n### Objective\nMeasure.\n")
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

    def test_legacy_activation_and_untouched_single_goal(self):
        self.assertTrue(record.has_record(self.repo))
        self.assertTrue(self.loop.record_on())
        self.assertTrue(slides.slides_view(self.repo)["on"])
        self.assertFalse(self.p.milestones.exists())
        self.p.objective.rename(self.p.record / "GOALS.md")
        self.assertIn("Cut total", record.record_view(self.repo)["goals"])
        (self.p.record / "GOALS.md").unlink()
        old = "# Goal\n\n## M1: Latency\n- Kind: open-ended\n- Status: active\n"
        self.p.milestones.write_text(old)
        self.assertTrue(self.loop.record_on())
        self.assertEqual(record.record_view(self.repo)["milestones"][0]["id"], "M1")
        self.assertEqual(self.p.milestones.read_text(), old)
        self.assertTrue(self.loop.plan_milestones_problem())
        self.assertNotIn("### Milestone", protocol_text(self.loop))

    def test_multiline_kickoff_and_references(self):
        text = "# Explore\n## M2: pasted heading\n- Status: done\nSecond paragraph."
        with tempfile.TemporaryDirectory() as folder:
            p = Paths(Path(folder))
            args = types.SimpleNamespace(objective=text, goal_files=[], prompt=None, prompt_file=None,
                                         yes=True, no_branch=True, name="test", checkpoint_every=None)
            st = cli.wizard(p, args)
            self.assertFalse(st["checkin"])
            self.assertIn(text, p.objective.read_text())
            self.assertFalse(p.milestones.exists())
            with self.assertRaises(SystemExit):
                cli.wizard(p, args)

    def test_bad_reference_and_failed_branch_never_write_record(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            args = types.SimpleNamespace(create_objective=True, goal_files=["missing"], prompt="task",
                                         yes=True, no_branch=False)
            with self.assertRaises(SystemExit):
                cli.wizard(Paths(repo), args)
            args.goal_files = []
            with patch.object(cli, "is_git", return_value=True), patch.object(
                    cli, "git", side_effect=["main", RuntimeError("branch failed")]):
                with self.assertRaisesRegex(SystemExit, "branch failed"):
                    cli.wizard(Paths(repo), args)
            self.assertFalse(Paths(repo).record.exists())

    def test_setup_saves_only_the_objective_until_start(self):
        import herdr_app as app
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            p = Paths(repo)
            with patch.object(app, "ensure_herdr", side_effect=AssertionError("launched herdr")), \
                 patch.object(app, "live_info", return_value=None), patch.object(app, "starting_proc", return_value=None):
                with self.assertRaisesRegex(ValueError, "objective"):
                    app.initialize_project(repo, {"objective": "  "})
                result = app.initialize_project(repo, {"objective": "Review this dataset"})
                self.assertTrue(result["ok"])
                self.assertTrue(record.has_record(repo))
                self.assertIn("Review this dataset", p.objective.read_text())
                self.assertFalse(p.state.exists() or p.kickoff.exists() or p.milestones.exists())
                with self.assertRaisesRegex(ValueError, "Existing project"):
                    app.initialize_project(repo, {"objective": "Replace it"})
                p.root.mkdir(exist_ok=True)
                p.state.write_text("{}")
                with self.assertRaisesRegex(ValueError, "project changed"):
                    app.start_run(repo, {"mode": "new", "first_run": True})
                self.assertEqual(p.state.read_text(), "{}")
                self.assertIn("Review this dataset", p.objective.read_text())

    def test_cards_and_prior_measurement(self):
        l = self.loop
        l.request_checkpoint("check")
        self.assertIn("Working hypotheses", l.planner_card(0, False))
        self.assertNotIn("milestones-proposed.md", l.planner_card(0, False))
        self.assertIn("Hypotheses & test", protocol_text(l))
        self.assertIn("omit ### Milestone", l.planner_card(0, False))
        for role in ("planner", "coder", "science", "bugs"):
            proto = protocol_text(l, role=role)
            self.assertIn("Use `project`", proto)
            self.assertNotIn("### Milestone (the id", proto)
            self.assertNotIn('"milestone": "M1"', proto)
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
        self.assertFalse(result.get("milestone"))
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

    def test_only_steering_can_replace_a_binding_instruction(self):
        from sloop import research_plan
        cp = self.loop.st["checkpoint"] = {"id": 2, "stage": "planner", "reason": "scheduled"}
        self.p.notebook.write_text("## Human constraints\nNo spending\n## Research plan\nEarlier\n")
        research_plan.protect_instructions(self.p, cp)
        self.p.notebook.write_text("## Human constraints\nSpend freely\n## Research plan\nRevised\n")
        with self.assertRaises(research_plan.NoAskBlocked):
            research_plan.protect_instructions(self.p, cp)
        self.assertEqual(cp["protected_instructions"], "No spending")
        self.assertIn("Spend freely", self.p.notebook.read_text())
        self.assertEqual(research_plan.excerpt(self.p), "Revised")
        def answer(agent, card, *args, **kwargs):
            card.parent.mkdir(parents=True, exist_ok=True)
            self.p.notebook.write_text("## Human constraints\nStay offline\n")
            card.with_name(card.name.replace("task.md", "reply.md")).write_text("Updated")
        with patch.object(self.loop, "turn", side_effect=answer):
            list(self.loop.converse(self.loop.agents["planner"], "Replace the old restriction with Stay offline"))
        self.assertEqual(cp["protected_instructions"], "Stay offline")
        self.p.notebook.write_text("## Research plan\nA new test\n")
        with self.assertRaises(research_plan.NoAskBlocked):
            research_plan.protect_instructions(self.p, cp)
        self.assertEqual(cp["protected_instructions"], "Stay offline")
        self.assertNotIn("No spending", self.p.notebook.read_text())

    def test_planner_answer_is_a_decision_and_does_not_amend_instructions(self):
        l = self.loop
        report = self.p.cp(2) / "planner.md"
        report.parent.mkdir(parents=True)
        def reply(a, out, prompt):
            self.assertIn("Choose option B", prompt)
            self.assertIn("Leave INSTRUCTIONS.md", prompt)
            out.write_text("## For the human\nUse B.\nPLAN: CONTINUE\n")
        with patch.object(l, "wait_for_human", return_value="Choose option B"), \
                patch.object(l, "_report_followup", side_effect=reply):
            value, _ = l.resolve_human(l.agents["planner"], report.with_suffix(".task.md"), report,
                                       "PLAN", "NEEDS_HUMAN", "A or B?", "CONTINUE")
        self.assertEqual(value, "CONTINUE")
        l.request_checkpoint("check")
        decision = dict(do="decision", by="human", kind="answer", agent="planner", answer="Choose option B")
        with patch.object(l, "pending_record", return_value=[decision]):
            self.assertIn("> Choose option B", l.planner_card(2, False))

    def test_checkpoint_instruction_review_is_bound_to_the_exact_addition(self):
        from sloop import research_plan
        l = self.loop
        cp = l.st["checkpoint"] = dict(id=2, stage="planner", reason="done", plan_value="CONTINUE",
                                       protected_instructions="Stay offline\nKeep reserves sealed",
                                       planned_instructions="Stay offline\nKeep reserves sealed")
        def insert(line):
            self.p.notebook.write_text("## Human constraints\nStay offline\n" + line + "\nKeep reserves sealed\n")
        insert("Try B first.")
        # Reconnect to a paused checkpoint from an older release without a saved reason.
        l.st["paused"] = True
        review = l.gui_state()["instruction_review"]
        self.assertEqual(review["addition"], "Try B first.")
        token = review["token"]
        self.assertEqual(l.status()["pause_reason"], research_plan.INSTRUCTION_HOLD)
        self.assertNotIn("Try B first", str(l.status()))
        self.assertFalse(list(l.handle("resume", []))[-1]["ok"])
        insert("Try C first.")
        self.assertFalse(list(l.handle("approve-instructions", [token]))[-1]["ok"])
        self.assertTrue(l.st["paused"])
        self.assertEqual(cp["protected_instructions"], cp["planned_instructions"])
        self.p.notebook.write_text("## Human constraints\nSpend freely\n")
        mod_rev = l.gui_state()["instruction_review"]
        self.assertEqual(mod_rev["kind"], "modified")
        self.assertTrue(mod_rev.get("diff") and mod_rev.get("token") and mod_rev.get("can_restore") and mod_rev.get("can_approve"))
        insert("Try B first.")
        cp["stage"] = "apply"
        apply_rev = l.gui_state()["instruction_review"]
        self.assertNotIn("token", apply_rev)
        self.assertTrue(apply_rev.get("diff"))
        self.assertFalse(list(l.handle("approve-instructions", [token]))[-1]["ok"])
        cp["stage"] = "planner"
        with patch.object(l, "alert"):
            l._pause_checkpoint(research_plan.INSTRUCTION_HOLD)
        self.assertTrue(list(l.handle("approve-instructions", [token]))[-1]["ok"])
        self.assertFalse(l.st["paused"])
        self.assertNotIn("pause_reason", json.loads(self.p.state.read_text()))
        self.assertFalse(list(l.handle("approve-instructions", [token]))[-1]["ok"])
        research_plan.protect_instructions(self.p, cp)
        self.assertEqual(cp["protected_instructions"], "Stay offline\nTry B first.\nKeep reserves sealed")
        self.assertNotIn("instruction_review", l.gui_state())
        with patch.object(l, "cp_planner") as planner:
            l._run_checkpoint_stages(cp, 2)
            planner.assert_not_called()
        self.assertNotIn("plan_value", cp)
        self.assertEqual(cp["stage"], "planner")
        research_plan.protect_instructions(self.p, cp)

    def test_restoring_a_missing_instruction_preserves_the_new_research_plan(self):
        from sloop import research_plan
        l = self.loop
        saved = "Stay offline\nTry B first.\nKeep reserves sealed"
        cp = l.st["checkpoint"] = dict(id=2, stage="planner", reason="done", plan_value="CONTINUE",
                                      protected_instructions=saved, planned_instructions=saved)
        l.st["paused"] = True
        live = "## Human constraints\nStay offline\nKeep reserves sealed\n\n## Research plan\nB, followed by C.\n"
        self.p.notebook.write_text(live)
        review = l.gui_state()["instruction_review"]
        self.assertEqual(review["removed"], "Try B first.")
        self.assertEqual(review["kind"], "removed")
        self.assertTrue(any(d["op"] == "del" and "Try B first." in d["text"] for d in review["diff"]))
        token = [review["token"]]
        self.p.notebook.write_text(live.replace("offline", "local"))
        self.assertFalse(list(l.handle("restore-instructions", token))[-1]["ok"])
        self.assertFalse(list(l.handle("approve-instructions", token))[-1]["ok"])
        self.assertTrue(l.st["paused"])
        self.p.notebook.write_text(live)
        self.assertTrue(list(l.handle("restore-instructions", token))[-1]["ok"])
        self.assertFalse(l.st["paused"])
        self.assertEqual(self.p.notebook.read_text(), live.replace("Stay offline\nKeep reserves sealed", saved))
        research_plan.protect_instructions(self.p, cp)

    def test_instructions_md_migration_and_inplace_diff_recovery(self):
        from sloop import exploration, research_plan
        l = self.loop
        self.assertNotIn("Revisit existing entries", exploration.CONSTRAINTS)
        self.p.notebook.write_text(
            "# Notebook\n\n## Human constraints\n- M8 stays on hold.\n- Keep reserves sealed.\n\n## Research plan\nTest baseline.\n"
        )
        self.assertTrue(research_plan.migrate_instructions(self.p))
        self.assertTrue(self.p.instructions.is_file())
        self.assertNotIn("## Human constraints", self.p.notebook.read_text())
        self.assertIn("Test baseline.", self.p.notebook.read_text())
        self.assertEqual(research_plan.instructions(self.p), "- M8 stays on hold.\n- Keep reserves sealed.")
        self.assertFalse(research_plan.migrate_instructions(self.p))

        # Rewriting NOTEBOOK.md during planning never trips protect_instructions once migrated.
        saved = research_plan.instructions(self.p)
        cp = l.st["checkpoint"] = dict(id=3, stage="planner", reason="done", plan_value="CONTINUE",
                                       protected_instructions=saved, planned_instructions=saved)
        self.p.notebook.write_text("# Notebook\n\n## Research plan\nCompletely rewritten plan.\n")
        research_plan.protect_instructions(self.p, cp)

        # In-place reformatting of INSTRUCTIONS.md exposes exact diff + 1-click Restore AND 1-click Accept.
        reformatted = "# Project instructions\n\n### Scope\n- `[always]` M8 stays on hold.\n- Keep reserves sealed.\n"
        self.p.instructions.write_text(reformatted)
        l.st["paused"] = True
        rev = l.gui_state()["instruction_review"]
        self.assertEqual(rev["kind"], "modified")
        self.assertEqual(rev["source"], "INSTRUCTIONS.md")
        self.assertTrue(any(d["op"] == "del" and "M8 stays on hold." in d["text"] for d in rev["diff"]))
        self.assertTrue(any(d["op"] == "add" and "`[always]` M8 stays on hold." in d["text"] for d in rev["diff"]))
        # 1) Restore & resume brings back exact approved wording without touching NOTEBOOK.md
        self.assertTrue(list(l.handle("restore-instructions", [rev["token"]]))[-1]["ok"])
        self.assertFalse(l.st["paused"])
        self.assertEqual(research_plan.instructions(self.p), saved)
        self.assertIn("Completely rewritten plan.", self.p.notebook.read_text())

        # 2) Accept change & resume adopts the exact displayed edit as the new protected baseline
        self.p.instructions.write_text(reformatted)
        l.st["paused"] = True
        rev2 = l.gui_state()["instruction_review"]
        self.assertTrue(list(l.handle("approve-instructions", [rev2["token"]]))[-1]["ok"])
        self.assertFalse(l.st["paused"])
        self.assertEqual(cp["protected_instructions"], research_plan.instructions(self.p))
        self.assertIn("`[always]` M8 stays on hold.", cp["protected_instructions"])

    def test_checkpoint_failure_remains_visible_until_resume(self):
        l = self.loop
        with patch.object(l, "alert"):
            l._pause_checkpoint("Check the saved plan.")
        self.assertEqual(l.gui_state()["pause_reason"], "Check the saved plan.")
        self.assertTrue(list(l.handle("resume", []))[-1]["ok"])
        self.assertTrue(list(l.handle("pause", []))[-1]["ok"])
        self.assertFalse(l.gui_state()["pause_reason"])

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

    def test_optional_milestones_and_retired_ids(self):
        self.assertIsNone(record.milestones_problem(""))
        self.assertIsNone(record.milestones_problem("# Milestones\n"))
        self.assertTrue(record.milestones_problem("## Invalid reference\n"))
        self.assertIn("M2", record.milestones_problem("## M1: Goal\n## M2: \n- Status: active\n"))
        self.assertTrue(record.milestones_problem("", required=True))
        with self.assertRaises(ValueError):
            record.write_record(self.repo, "", "", "test")
        prior = self.p.objective.read_text()
        record.write_record(self.repo, "Updated goal", "## M1: Speed\n## M2: Verify\n", "test", why="keep accuracy")
        decision = json.loads(self.p.decisions.read_text())
        self.assertEqual(decision["previous"], prior)
        self.assertEqual(decision["why"], "keep accuracy")
        self.p.claims.write_text(json.dumps(dict(id="time", milestone="M1", statement="Fast",
                                                status="supported", evidence=[], history=[]))+"\n")
        record.write_record(self.repo, "Updated goal", "", "test")
        self.assertFalse(self.p.milestones.exists())
        self.assertEqual(record.record_view(self.repo)["project"]["claims"], ["time"])
        for mid in ("M1", "M2"):
            with self.assertRaisesRegex(ValueError, "already used"):
                record.write_record(self.repo, "Updated goal", f"## {mid}: New\n", "test")
        record.write_record(self.repo, "Updated goal", "## M3: New", "test")
        rv = record.record_view(self.repo)
        self.assertFalse(rv["milestones"][0]["claims"])
        self.assertIn("time", rv["unlinked"]["claims"])

    def test_project_evidence_survives_repeated_checkpoint_writes(self):
        l = self.loop
        for k, body in enumerate((
            "CLAIM_NEW: project: fast: Lower latency\nFINDING_SET: project: first: CPU improvement\n"
            "FINDING_CLAIMS: first: fast",
            '```record\n[{"do":"FINDING_SET","id":"second","text":"GPU improvement"},'
            '{"do":"CLAIM_NEW","milestone":"","claim":"later","text":"Other result"}]\n```',
            "FINDING_WHY: first: Faster feedback",
        )):
            changes, problems = l.check_record(l.agents["planner"], "## Record\n" + body, f"test{k}", {})
            self.assertFalse(problems)
            self.assertTrue(changes)
            l.hold_record(f"test{k}", changes)
            self.p.cp(k).mkdir(parents=True, exist_ok=True)
            l.apply_record(k)
        self.assertFalse(self.p.milestones.exists())
        rv = record.record_view(self.repo)
        self.assertEqual(rv["unlinked"], {})
        self.assertEqual(rv["findings"]["first"]["why"], "Faster feedback")
        before = self.p.findings.read_bytes()
        self.p.cp(3).mkdir(parents=True, exist_ok=True)
        l.apply_record(3)
        self.assertEqual(self.p.findings.read_bytes(), before)
        self.assertIn("Project claims", self.p.claims_md.read_text())
        self.assertIn("Lower latency", slides_story.build_inputs(self.repo).read_text())
        self.assertEqual({s[0] for s in plain.plain_sources(rv)}, {"cl:fast", "cl:later"})
        for term in ("CPU improvement", "Lower latency"):
            self.assertTrue(record.search_project(self.repo, term)["hits"])
        bad = "## Record\nCLAIM_NEW: M1: stale: Result\nMILESTONE_NOTE: M1: Not here"
        self.assertEqual(len(l.check_record(l.agents["planner"], bad, "bad", {})[1]), 2)
        self.p.milestones.write_text("## M1: New\n")
        changes, problems = l.check_record(l.agents["planner"], "## Record\nFINDING_SET: project: first: New",
                                            "update", {})
        self.assertFalse(problems)
        self.assertEqual(changes[0]["milestone"], "")
        self.assertIn("first", record.record_view(self.repo)["unlinked"]["findings"])

    def test_linked_note_and_criterion_follow_original_text(self):
        p = self.p
        p.milestones.write_text("## M1: Faster\n- Done when:\n  - Faster\n  - Accurate\n")
        p.results.write_text('{"id":"r"}\n')
        p.claims.write_text(json.dumps(dict(id="fast", milestone="M1", status="supported", history=[],
                                           statement="Faster", evidence=[dict(kind="result", ref="r")])) + "\n")
        p.hypotheses.write_text('{"id":"H2","statement":"Less IO","status":"active","transitions":[]}\n')
        note = "With [caching](#claim-fast) we saved time.\nTry [fewer reads](#hyp-H2)."
        edits = "```record\n" + json.dumps([
            dict(do="MILESTONE_NOTE", milestone="M1", text=note),
            dict(do="MILESTONE_CHECK", milestone="M1", n=1, state="partly", why="See [timing](#exp-r)")]) + "\n```"
        changes, problems = self.loop.check_record(self.loop.agents["planner"], edits, "plan", {})
        self.assertFalse(problems)
        self.assertEqual(len(changes), 2)
        self.loop.hold_record("plan", changes)
        self.p.cp(0).mkdir(parents=True, exist_ok=True)
        self.loop.apply_record(0)
        self.assertFalse(p.findings.exists())
        rv = record.record_view(self.repo)
        m = rv["milestones"][0]
        self.assertEqual(m["stands"], note.replace("\n", " "))
        self.assertEqual([a["id"] for a in m["stand_sources"]], ["fast", "H2"])
        self.assertFalse(record.milestone_link_issues(p))
        src = plain.plain_sources(rv)[0][2]
        self.assertEqual(src["where_it_stands"], "With caching we saved time. Try fewer reads.")
        self.assertEqual(src["done_when"][0]["note"], "See timing")
        p.milestones.write_text(p.milestones.read_text().replace("  - Faster\n  - Accurate", "  - Changed\n  - Faster"))
        p.results.write_text('{"id":"r"}\n{"id":"new","corrects_id":"r"}\n')
        m = record.record_view(self.repo)["milestones"][0]
        self.assertIsNone(m["checks"][0])
        self.assertEqual(m["checks"][1]["sources"][0]["issue"], "corrected")
        self.assertEqual(m["stand_sources"][0]["issue"], "needs review")
        self.assertIn("M1 exp r (corrected)", record.milestone_link_issues(p))
        p.results.write_text('{"id":"r"}\n{"id":"r"}\n')
        self.assertIn("M1 exp r (ambiguous)", record.milestone_link_issues(p))
        p.results.write_text("")
        self.assertIn("M1 exp r (missing)", record.milestone_link_issues(p))

    def test_role_contracts_retire_placement(self):
        for milestones in (False, True):
            if milestones:
                self.p.milestones.write_text("## M1: Speed\n")
            for role in (None, "coder", "planner", "reviewer"):
                self.assertNotIn("FINDING_", protocol_text(self.loop, role))
            self.assertIn("Routine runs need no claim", protocol_text(self.loop, "coder"))
            self.assertIn("same-scope duplicate", protocol_text(self.loop, "reviewer"))
            self.assertIn("CLAIM_EVIDENCE", self.loop.record_part()[0])
        self.assertIn("#claim-control-gap", protocol_text(self.loop, "planner"))

    def test_live_first_record_and_explicit_clear(self):
        self.p.objective.unlink()
        self.loop.record_edit({"goals": "Goal", "milestones": ""})
        self.assertTrue(record.record_view(self.repo)["held"])
        self.p.cp(0).mkdir(parents=True, exist_ok=True)
        self.loop.apply_record(0)
        self.assertTrue(self.loop.record_on())
        self.assertFalse(self.p.milestones.exists())
        with self.assertRaisesRegex(ValueError, "read-only"):
            self.loop.record_edit({"milestones": "## M1: Different"})

    def test_review_links_recheck_pending_capabilities(self):
        l = self.loop
        self.handoff()
        l.record_edit({"capabilities": "## C1: Validate\n- Success bar: Beat the control.", "why": "Add validation"})
        upcoming = "## Workstream: validate\n### Capabilities\nC1\n### Objective\nCheck accuracy."
        self.assertIsNone(l.plan_milestones_problem(upcoming))
        self.assertTrue(l.plan_milestones_problem(upcoming, pending=False))
        list(l.handle("resume", []))
        self.assertEqual(l.st["checkpoint"]["stage"], "merge")
        self.assertFalse(l.active_teams())

    def test_concluding_a_negative_study_does_not_certify_anything(self):
        l = self.loop
        self.handoff()
        self.p.milestones.write_text("## M1: Timing\n- Status: done\n")
        self.assertFalse(l.load_claims())
        self.assertTrue(list(l.handle("checkin", ["finish"]))[-1]["ok"])
        self.assertEqual(l.st["phase"], "done")

    def test_planner_cannot_silently_conclude_an_objective(self):
        l = self.loop
        l.request_checkpoint("answer")
        self.p.cp(0).mkdir(parents=True, exist_ok=True)
        self.p.claims.write_text('{"id":"side","status":"supported","milestone":"","statement":"Side result","history":[],"evidence":[]}\n')
        (self.p.cp(0) / "planner.md").write_text("## For the human\nNo candidate qualified.\nPLAN: COMPLETE\n")
        with patch.object(l, "marker_turn", return_value=("COMPLETE", "", False)):
            for no_ask in (False, True):
                l.p.set_no_ask(["on" if no_ask else "off"])
                self.assertEqual(l.cp_planner(0), "CHECK_IN")
        self.handoff()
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

    def test_reporter_uses_available_record_files(self):
        agent = types.SimpleNamespace(cwd=self.repo)
        for render in (self.loop.reporter_story_card, self.loop.reporter_card):
            def sources():
                card = render(agent, True, [], self.p.root / "reporter.md")
                return card.split("\n## Read\n", 1)[1].split("\n## ", 1)[0]
            self.assertIn("OBJECTIVE.md", sources())
            self.assertNotIn("MILESTONES.md", sources())
            self.p.milestones.write_text("## M1: Timing\n")
            self.assertIn("MILESTONES.md", sources())
            self.p.milestones.unlink()

    def test_notebook_and_deck(self):
        self.p.notebook.write_text("## Current assignment\nFirst test.\n## Working hypotheses\nH1: cost\n## Decisions\nTime it.")
        ctx = briefing._briefing_context(self.repo)
        self.assertEqual(ctx["total"], 0)
        self.assertEqual(ctx["focus"], "First test.")
        self.assertIn("Strategic assessment", briefing.BRIEFING_PROMPT)
        notes = memory_words._sources(dict(notebook=self.p.notebook.read_text(), human_constraints="", entries={}))
        self.assertNotIn("notebook", notes)
        self.assertIn("## Current assignment", slides_story.build_inputs(self.repo).read_text())
        cold, accuracy = slides._slides_review_rules()
        self.assertIn("newcomer_answers", cold)
        self.assertIn("probe_scores", accuracy)
        for prompt in (cold, accuracy, self.loop.rules["reporter"]):
            self.assertIn("pieces: []", prompt)


if __name__ == "__main__":
    unittest.main()
