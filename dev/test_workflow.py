"""Workflow overhaul (v3) unit and integration tests using temporary repos and mocked herdr calls.
Run with: python3 dev/test_workflow.py -v"""
import json
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import config as cfg
from sloop.cards import _team_handoff_lines
from sloop.cli import base_state
from sloop.loop import Loop
from sloop.prompts import protocol_text
from sloop.util import Paths, save_json


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)


def _make_loop(repo: Path, teams: int = 1, every: int = 3) -> Loop:
    _init_git_repo(repo)
    branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, text=True).strip()
    st = base_state("20261222-test", repo, "test", branch, [], [], every)
    p = Paths(repo)
    p.root.mkdir(parents=True, exist_ok=True)
    p.directives.mkdir(parents=True, exist_ok=True)
    (p.root / "DIRECTIVE.md").write_text("# Directive D001 · workstream `ws1`\n### Objective\nTest question.\n")
    (p.root / "NOTEBOOK.md").write_text("# Notebook\n")
    (p.root / "PLAN.md").write_text(
        "# Plan P001\n## Workstream: ws1\n### Milestone\nM1\n### Objective\nTest question.\n"
    )
    save_json(p.state, st)
    loop = Loop(p, st, types.SimpleNamespace(wait_poll_sec=1))
    loop.add_team("t1")
    loop.team("t1").update(active=True, workstream="ws1", title="Question 1", directive="D001", milestone="M1")
    for role in cfg.TEAM_ROLES:
        loop.st["agents"][f"t1.{role}"].update(fresh=False, turns=1, turns_since_reset=1, turns_since_compact=1)
    if teams >= 2:
        loop.add_team("t2")
        loop.team("t2").update(active=True, workstream="ws2", title="Question 2", directive="D001", milestone="M1",
                               workdir=".")
        for role in cfg.TEAM_ROLES:
            loop.st["agents"][f"t2.{role}"].update(fresh=False, turns=1, turns_since_reset=1, turns_since_compact=1)
    loop.save()
    return loop


class WorkflowProtocolTests(unittest.TestCase):
    def test_protocol_and_cards_delegate_questions_and_multi_trial_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            proto = protocol_text(loop)
            self.assertIn("2–4 cheap, related", proto)
            self.assertIn("one completed line per trial", proto)
            self.assertIn("Delegate scientific questions", proto)
            self.assertIn("Before each trial, record its ID", proto)
            self.assertIn("WAITING", loop.rules["bugs"])
            self.assertIn("WAITING", loop.rules["science"])
            card = loop.coder_card("t1", 1, fresh=False)
            self.assertIn("2–4 cheap, related trials/controls", card)
            self.assertIn("## Handoff", card)


class CompactionAccountingTests(unittest.TestCase):
    def _run_turn(self, loop: Loop, a, label: str = "step"):
        out = loop.p.root / f"{label}.md"
        card = loop.p.root / f"{label}.task.md"

        def fake_prompt(agent, prompt):
            out.write_text("ok\nSTATUS: STEP_DONE\n")

        with patch.object(loop, "settle"), patch.object(loop, "wait_hold"), \
             patch.object(loop, "settings_changed", return_value=""), \
             patch.object(loop, "prompt_and_wait", side_effect=fake_prompt):
            return loop.turn(a, card, lambda f: "card", lambda: "OK" if out.exists() else None, "", label)

    def test_failed_compaction_preserves_count_and_cools_down_two_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            a = loop.agent_of("t1", "coder")
            a.kind = "claude"
            ast = loop.st["agents"][a.id]
            ast.update(turns=8, turns_since_reset=8, turns_since_compact=8, fresh=False, compact=True)
            with patch.object(cfg, "CODER_COMPACT_TURNS", 8), \
                 patch.object(cfg, "CODER_RESET_TURNS", 18), \
                 patch.object(loop, "compact_context", return_value=False) as mock_cmp:
                self._run_turn(loop, a, "t1")
                self.assertEqual(mock_cmp.call_count, 1)
                self.assertEqual(ast["compact_status"], "failed")
                self.assertEqual(ast["compact_cooldown"], 2)
                self.assertFalse(ast["compact"])
                # turns_since_compact was NOT reset to 0 (8 -> 9 after completed turn)
                self.assertEqual(ast["turns_since_compact"], 9)

                # Turn +1: even with checkpoint-triggered compact=True, cooldown skips automatic retry
                ast["compact"] = True
                self._run_turn(loop, a, "t2")
                self.assertEqual(mock_cmp.call_count, 1)
                self.assertEqual(ast["compact_cooldown"], 1)
                self.assertFalse(ast["compact"])

                # Turn +2: still in cooldown
                self._run_turn(loop, a, "t3")
                self.assertEqual(mock_cmp.call_count, 1)
                self.assertEqual(ast["compact_cooldown"], 0)

                # Turn +3: cooldown expired, automatic retry runs and succeeds
                mock_cmp.return_value = True
                self._run_turn(loop, a, "t4")
                self.assertEqual(mock_cmp.call_count, 2)
                self.assertEqual(ast["compact_status"], "ok")
                self.assertEqual(ast["compact_cooldown"], 0)
                self.assertEqual(ast["turns_since_compact"], 1)  # reset to 0 then +1 for completed turn

    def test_explicit_retry_bypasses_cooldown_and_unsupported_skips_auto(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            a = loop.agent_of("t1", "coder")
            a.kind = "claude"
            ast = loop.st["agents"][a.id]
            ast.update(turns=8, turns_since_reset=8, turns_since_compact=8, fresh=False,
                       compact_status="failed", compact_cooldown=2, compact_explicit=True)
            with patch.object(cfg, "CODER_COMPACT_TURNS", 8), \
                 patch.object(cfg, "CODER_RESET_TURNS", 18), \
                 patch.object(loop, "compact_context", return_value=True) as mock_cmp:
                self._run_turn(loop, a, "t_exp")
                self.assertEqual(mock_cmp.call_count, 1)
                self.assertEqual(ast["compact_status"], "ok")
                self.assertEqual(ast["compact_cooldown"], 0)

            # Unsupported provider (agy has empty COMPACT_COMMAND) never calls compact_context
            a.kind = "agy"
            ast.update(turns=8, turns_since_reset=8, turns_since_compact=8, fresh=False, compact=True)
            with patch.object(cfg, "CODER_COMPACT_TURNS", 8), \
                 patch.object(cfg, "CODER_RESET_TURNS", 18), \
                 patch.object(loop, "compact_context") as mock_cmp:
                self._run_turn(loop, a, "t_agy")
                self.assertEqual(mock_cmp.call_count, 0)
                self.assertEqual(ast["compact_status"], "unsupported")
                self.assertFalse(ast["compact"])

    def test_provider_change_clears_stale_failure_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            a = loop.agent_of("t1", "coder")
            a.kind = "codex"
            ast = loop.st["agents"][a.id]
            ast.update(turns=8, turns_since_reset=8, turns_since_compact=8, fresh=False,
                       compact_status="failed", compact_cooldown=2, compact_kind="claude")
            with patch.object(cfg, "CODER_COMPACT_TURNS", 8), \
                 patch.object(cfg, "CODER_RESET_TURNS", 18), \
                 patch.object(loop, "compact_context", return_value=True) as mock_cmp:
                self._run_turn(loop, a, "t_prov")
                self.assertEqual(mock_cmp.call_count, 1)
                self.assertEqual(ast["compact_status"], "ok")
                self.assertEqual(ast["compact_kind"], "codex")


class HandoffAndBoundaryResetTests(unittest.TestCase):
    def test_handoff_lines_include_latest_coder_note_and_discard_after_rollback_or_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            d1 = loop.step_dir("t1", 1)
            d1.mkdir(parents=True, exist_ok=True)
            (d1 / "coder.md").write_text(
                "## For the human\nTested baseline.\n\n## Handoff\nOpen question: why transfer drops.\nDead end: LR 1e-1 diverged.\n\nSTATUS: STEP_DONE\n"
            )
            loop.team("t1")["last_step"] = 1
            loop.feed_add({"kind": "step", "team": "t1", "step": 1, "workstream": "ws1",
                           "status": "STEP_DONE", "verdicts": {"bugs": "OK", "science": "OK"},
                           "summary": "Tested baseline."})

            coder = loop.agent_of("t1", "coder")
            rev = loop.agent_of("t1", "science")
            c_lines = "\n".join(_team_handoff_lines(loop, coder))
            r_lines = "\n".join(_team_handoff_lines(loop, rev))
            self.assertIn("Latest coder handoff note (from step 1", c_lines)
            self.assertIn("Dead end: LR 1e-1 diverged", c_lines)
            # Independent reviewer gets deterministic summary, not coder's speculative handoff
            self.assertNotIn("Latest coder handoff note", r_lines)
            self.assertIn("Step 1", r_lines)

            # Switching workstream discards previous workstream's handoff note
            loop.team("t1")["workstream"] = "ws_new"
            c_lines2 = "\n".join(_team_handoff_lines(loop, coder))
            self.assertNotIn("Dead end: LR 1e-1 diverged", c_lines2)

            # Rollback event in feed discards rolled-back steps entirely
            loop.team("t1")["workstream"] = "ws1"
            loop.feed_add({"kind": "rollback", "to": 0, "kept_under": "hl-abandoned"})
            self.assertEqual(_team_handoff_lines(loop, coder), [])

    def test_mid_directive_reset_deferred_when_compaction_healthy_and_honored_at_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            a = loop.agent_of("t1", "coder")
            a.kind = "claude"
            ast = loop.st["agents"][a.id]
            ast.update(turns=18, turns_since_reset=18, turns_since_compact=2, fresh=False, compact_status="ok")
            out = loop.p.root / "s1.md"
            card = loop.p.root / "s1.task.md"

            def fake_prompt(agent, prompt):
                out.write_text("done\nSTATUS: STEP_DONE\n")

            with patch.object(cfg, "CODER_COMPACT_TURNS", 8), \
                 patch.object(cfg, "CODER_RESET_TURNS", 18), \
                 patch.object(loop, "settle"), patch.object(loop, "wait_hold"), \
                 patch.object(loop, "settings_changed", return_value=""), \
                 patch.object(loop, "clear_context", return_value=True) as mock_clr, \
                 patch.object(loop, "prompt_and_wait", side_effect=fake_prompt):
                # At tsr=18 with healthy compaction: deferred mid-directive (ceiling is 2x = 36)
                loop.turn(a, card, lambda f: "card", lambda: "OK" if out.exists() else None, "", "s1")
                self.assertEqual(mock_clr.call_count, 0)

                # At tsr=36 (2x ceiling): hard reset triggers even mid-directive
                out.unlink()
                ast["turns_since_reset"] = 36
                loop.turn(a, card, lambda f: "card", lambda: "OK" if out.exists() else None, "", "s2")
                self.assertEqual(mock_clr.call_count, 1)

                # When compaction is failing: normal threshold (18) applies immediately
                out.unlink()
                ast.update(turns_since_reset=18, fresh=False, compact_status="failed")
                loop.turn(a, card, lambda f: "card", lambda: "OK" if out.exists() else None, "", "s3")
                self.assertEqual(mock_clr.call_count, 2)

    def test_cp_apply_keeps_open_directive_warm_and_resets_completed_directive(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            a = loop.agent_of("t1", "coder")
            a.kind = "claude"
            ast = loop.st["agents"][a.id]
            ast.update(turns=20, turns_since_reset=20, turns_since_compact=2, fresh=False, compact_status="ok")
            reviewer = loop.st["agents"]["t1.science"]
            reviewer.update(turns=6, turns_since_reset=6)
            loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "stage": "apply", "plan_value": "CONTINUE"}
            loop.p.cp(1).mkdir(parents=True, exist_ok=True)
            (loop.p.cp(1) / "planner.md").write_text("## For the human\nKeep going.\n\nPLAN: CONTINUE\n")

            with patch.object(cfg, "CODER_COMPACT_TURNS", 8), \
                 patch.object(cfg, "CODER_RESET_TURNS", 18), \
                 patch.object(cfg, "REVIEWER_RESET_TURNS", 6), \
                 patch.object(cfg, "RESET_AT_CHECKPOINT", False), \
                 patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False), \
                 patch.object(loop, "request_briefing"), \
                 patch.object(loop, "ensure_team_agents"), \
                 patch.object(loop, "archive_old"), \
                 patch.object(loop, "storage_hygiene"):
                # Open directive (directive_completed=False, same workstream): defer routine reset
                loop.team("t1")["directive_completed"] = False
                loop.cp_apply(1)
                self.assertFalse(ast["fresh"])
                self.assertFalse(reviewer["fresh"])

                # Completed directive (assignment boundary): trigger routine reset at 18
                loop.st["checkpoint"] = {"id": 2, "reason": "directive done", "stage": "apply", "plan_value": "CONTINUE"}
                loop.p.cp(2).mkdir(parents=True, exist_ok=True)
                (loop.p.cp(2) / "planner.md").write_text("## For the human\nNext.\n\nPLAN: CONTINUE\n")
                loop.team("t1")["directive_completed"] = True
                loop.cp_apply(2)
                self.assertTrue(ast["fresh"])
                self.assertTrue(reviewer["fresh"])
                self.assertFalse(loop.st["agents"]["t1.bugs"]["fresh"])

    def test_review_followup_survives_forced_clear_and_ignores_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            team = loop.team("t1")
            team.update(last_step=1, directive_held_back=True)
            prev = loop.step_dir("t1", 1)
            prev.mkdir(parents=True)
            (prev / "review-science.md").write_text("## MUST FIX\n- Repair the control.\nVERDICT: CHANGES\n")
            card = loop.review_card("t1", "science", 2, fresh=True)
            self.assertIn("Repair the control.", card)
            self.assertIn("review-science.md", card)
            team["handoff_floor"] = 1
            card = loop.review_card("t1", "science", 3, fresh=True)
            self.assertNotIn("Repair the control.", card)
            self.assertNotIn("Your previous review", card)


class PlannerRotationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "repo")
        self.planner = loop.st["agents"]["planner"]
        self.planner.update(fresh=False, turns=30, turns_since_reset=30, reset_checkpoint=3)
        for ctx in (patch.object(cfg, "PLANNER_RESET_CHECKPOINTS", 4),
                    patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False),
                    patch.object(loop, "request_briefing"), patch.object(loop, "ensure_team_agents"),
                    patch.object(loop, "archive_old"), patch.object(loop, "storage_hygiene")):
            ctx.start()
            self.addCleanup(ctx.stop)

    def apply(self, k, milestone):
        loop = self.loop
        loop.st["checkpoint"] = {"id": k, "reason": "scheduled", "plan_value": "CONTINUE"}
        loop.p.plan.write_text(f"## Workstream: ws1\n### Milestone\n{milestone}\n### Objective\nTest.\n")
        loop.cp_apply(k)

    def test_wait_for_a_project_transition_then_reset_and_rebuild_from_notebook(self):
        self.apply(6, "M2")  # below threshold
        self.assertFalse(self.planner["fresh"])
        self.apply(7, "M2")  # threshold reached, same work
        self.assertFalse(self.planner["fresh"])
        self.apply(8, "M3")
        self.assertTrue(self.planner["fresh"])
        loop = self.loop
        loop.st["checkpoint"] = {"id": 9, "reason": "next"}
        card = loop.p.root / "next.task.md"
        out = loop.p.root / "next.md"
        with patch.object(loop, "settle"), patch.object(loop, "settings_changed", return_value=""), \
             patch.object(loop, "clear_context", return_value=True) as clear, \
             patch.object(loop, "prompt_and_wait", side_effect=lambda *args: out.touch()):
            loop.turn(loop.agents["planner"], card, lambda fresh: loop.planner_card(9, fresh),
                      lambda: "ok" if out.exists() else None, "", "plan")
        clear.assert_called_once()
        self.assertIn("NOTEBOOK.md", card.read_text())
        self.assertEqual(self.planner["reset_checkpoint"], 9)
        self.assertFalse(self.planner["fresh"])

    def test_one_team_retiring_does_not_reset_the_planner(self):
        self.loop.add_team("t2")
        self.loop.team("t2").update(active=True, milestone="M2")
        self.apply(7, "M1")
        self.assertFalse(self.planner["fresh"])

    def test_disabled_schedule_and_consecutive_planner_failures(self):
        loop = self.loop
        a = loop.agents["planner"]
        with patch.object(cfg, "PLANNER_RESET_CHECKPOINTS", 0), patch.object(cfg, "TRIGGER_MALFORMED_STREAK", 2):
            loop.note_malformed(a, True)
            loop.note_malformed(a, False)
            loop.note_malformed(a, True)
            self.apply(30, "M2")
            self.assertFalse(self.planner["fresh"])
            loop.note_malformed(a, True)
            self.assertTrue(self.planner["fresh"])
            self.assertFalse(self.planner["compact"])


class CheckpointDeferralTests(unittest.TestCase):
    def test_checkpoint_waiters_distinguish_error_question_terminal_and_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo", teams=2, every=3)
            loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "stage": "merge", "at": time.time()}
            # Error with assigned step
            loop.team("t2").update(step=12, error="git auth failed", phase="coder", phase_started=time.time() - 600)
            w = loop.checkpoint_waiters()
            self.assertEqual(len(w), 1)
            self.assertEqual(w[0]["kind"], "error")
            self.assertEqual(w[0]["step"], 12)
            self.assertIn("Requests", w[0]["action"])

            # Question pending
            loop.team("t2").update(error=None)
            loop.st["pending"] = [{"id": "q1", "agent": "t2-coder", "since": time.time() - 300}]
            w = loop.checkpoint_waiters()
            self.assertEqual(w[0]["kind"], "question")
            self.assertIn("Answer", w[0]["action"])

            # Terminal prompt
            loop.st["pending"] = []
            loop.blocked.add("t2-coder")
            loop.blocked_info["t2-coder"] = {"since": time.time() - 180}
            w = loop.checkpoint_waiters()
            self.assertEqual(w[0]["kind"], "terminal")
            self.assertIn("terminal", w[0]["action"])

    def test_short_peer_holds_then_promotes_and_stalled_peer_allows_bounded_continuation(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo", teams=2, every=2)
            t1, t2 = loop.team("t1"), loop.team("t2")
            t1.update(step=2, steps_since_cp=1, phase="review", coder_status="STEP_DONE")
            t2.update(step=3, phase="coder", phase_started=time.time() - 30)  # short peer (30s)
            d = loop.step_dir("t1", 2)
            d.mkdir(parents=True, exist_ok=True)
            (d / "coder.md").write_text("## For the human\nStep 2.\n\nSTATUS: STEP_DONE\n")

            with patch.object(cfg, "DEFER_ROUTINE_CHECKPOINT", True), \
                 patch.object(cfg, "PEER_STALL_MIN", 5), \
                 patch.object(loop, "parallel", return_value=[("OK", "", False), ("OK", "", False)]), \
                 patch.object(loop, "resolve_human", side_effect=lambda a, c, o, k, v, det, df: (v, det)), \
                 patch.object(loop, "scan_record"), \
                 patch.object(loop, "fire_event"):
                loop.phase_review("t1")
                # Short peer in flight -> deferred (stalled=False), no global checkpoint yet
                self.assertIsNone(loop.st.get("checkpoint"))
                dc = loop.st.get("deferred_checkpoint")
                self.assertIsInstance(dc, dict)
                self.assertFalse(dc["stalled"])
                self.assertEqual(dc["in_flight"], {"t2": 3})
                # t1 holds while short peer finishes
                self.assertTrue(loop.hold_needed("t1"))

                # Peer now hits a terminal prompt -> reconcile marks stalled=True, releasing t1
                loop.blocked.add("t2-coder")
                loop._reconcile_deferred_checkpoint()
                self.assertTrue(loop.st["deferred_checkpoint"]["stalled"])
                self.assertFalse(loop.hold_needed("t1"))

                # Reaching cap (N=2 extra steps) forces global checkpoint
                loop.st["deferred_checkpoint"]["extra_steps"]["t1"] = 2
                self.assertTrue(loop.hold_needed("t1"))
                loop._reconcile_deferred_checkpoint()
                self.assertIsNotNone(loop.st.get("checkpoint"))
                self.assertIsNone(loop.st.get("deferred_checkpoint"))

    def test_short_peer_clearing_promotes_deferred_checkpoint_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo", teams=2, every=2)
            loop.st["deferred_checkpoint"] = {
                "due_at": time.time() - 60, "reason": "team t1: scheduled (every 2 steps)",
                "in_flight": {"t2": 3}, "extra_steps": {}, "stalled": False,
            }
            loop.team("t2")["step"] = None  # peer finished step 3!
            with patch.object(cfg, "DEFER_ROUTINE_CHECKPOINT", True):
                loop._reconcile_deferred_checkpoint()
                self.assertIsNotNone(loop.st.get("checkpoint"))
                self.assertIsNone(loop.st.get("deferred_checkpoint"))

    def test_global_request_wins_over_deferral_and_local_replan_rechecks_under_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo", teams=2, every=2)
            loop.st["deferred_checkpoint"] = {
                "due_at": time.time(), "reason": "team t1: scheduled (every 2 steps)",
                "in_flight": {"t2": 3}, "extra_steps": {}, "stalled": True,
            }
            loop.request_checkpoint("human asked for checkpoint")
            self.assertIsNone(loop.st.get("deferred_checkpoint"))
            self.assertIn("human asked for checkpoint", loop.st["checkpoint"]["reason"])

            # local_replan_team rejects assignment if global checkpoint exists when planner returns
            def fake_marker(a, card, make_card, out, key, default, label):
                out.write_text("## For the human\nNext.\n\nPLAN: CONTINUE\n")
                d_out = out.with_name(out.stem + ".directive.md")
                d_out.write_text("## Workstream: ws1_next\n### Milestone\nM1\n### Objective\nNext q.\n")
                return "CONTINUE", "", False

            with patch.object(loop, "marker_turn", side_effect=fake_marker), \
                 patch.object(loop, "resolve_human", side_effect=lambda a, c, o, k, v, det, df: (v, det)):
                self.assertFalse(loop.local_replan_team("t1"))
                self.assertEqual(loop.team("t1")["workstream"], "ws1")


class WaitObjectionWakeTests(unittest.TestCase):
    def test_waiting_objection_wakes_once_preserves_timeout_and_avoids_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            loop = _make_loop(repo, teams=1, every=5)
            t = loop.team("t1")
            orig_since = time.time() - 120
            t.update(step=1, phase="review", coder_status="WAITING",
                     wait={"kind": "file", "target": "runs/exp1/DONE", "log": "runs/exp1/run.log",
                           "since": orig_since, "step": 1})
            d1 = loop.step_dir("t1", 1)
            d1.mkdir(parents=True, exist_ok=True)
            (d1 / "coder.md").write_text("## For the human\nLaunched.\n\nWAIT_FOR: file runs/exp1/DONE\nSTATUS: WAITING\n")

            with patch.object(cfg, "WAKE_ON_WAIT_OBJECTION", True), \
                 patch.object(loop, "parallel", return_value=[("CHANGES", "", False), ("OK", "", False)]), \
                 patch.object(loop, "resolve_human", side_effect=lambda a, c, o, k, v, det, df: (v, det)), \
                 patch.object(loop, "scan_record"), \
                 patch.object(loop, "fire_event"):
                loop.phase_review("t1")
                self.assertEqual(t["phase"], "coder")
                self.assertIsNotNone(t["wait_review_wake"])
                self.assertEqual(t["wait_review_wake"]["roles"], ["bugs"])
                self.assertTrue(t["wait"]["objection_woken"])
                self.assertEqual(t["wait"]["since"], orig_since)

                # Coder card includes early wake instructions
                card = loop.coder_card("t1", 2, fresh=False)
                self.assertIn("Review feedback on your running background job", card)
                self.assertIn("runs/exp1/DONE", card)
                self.assertIn("runs/exp1/run.log", card)

                # Coder justifies continuing with same WAIT_FOR -> retains orig_since, no commit streak bump, no re-wake
                t["health"]["no_commit_streak"] = 0

                def fake_coder_turn(a, card_p, make_card, out, key, default, label, **kw):
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text("## For the human\nVerified valid.\n\nWAIT_FOR: file runs/exp1/DONE\nSTATUS: WAITING\n")
                    return "WAITING", "", False

                with patch.object(loop, "check_disk_guard", return_value=False), \
                     patch.object(loop, "marker_turn", side_effect=fake_coder_turn):
                    loop.phase_coder("t1")
                self.assertEqual(t["wait"]["since"], orig_since)
                self.assertTrue(t["wait"]["objection_woken"])
                self.assertEqual(t["health"]["no_commit_streak"], 0)
                self.assertIsNone(t["wait_review_wake"])

                # Next review with CHANGES on the SAME already-woken job enters wait (no infinite wake loop)
                loop.phase_review("t1")
                self.assertEqual(t["phase"], "wait")
                self.assertIsNone(t.get("wait_review_wake"))

    def test_job_completed_during_review_delivers_results_and_objections_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            loop = _make_loop(repo, teams=1, every=5)
            done_file = repo / "runs" / "exp1" / "DONE"
            done_file.parent.mkdir(parents=True, exist_ok=True)
            done_file.write_text("ok\n")
            t = loop.team("t1")
            t.update(step=1, phase="review", coder_status="WAITING",
                     wait={"kind": "file", "target": "runs/exp1/DONE", "since": time.time() - 60, "step": 1})
            d1 = loop.step_dir("t1", 1)
            d1.mkdir(parents=True, exist_ok=True)
            (d1 / "coder.md").write_text("## For the human\nLaunched.\n\nWAIT_FOR: file runs/exp1/DONE\nSTATUS: WAITING\n")

            with patch.object(cfg, "WAKE_ON_WAIT_OBJECTION", True), \
                 patch.object(loop, "parallel", return_value=[("OK", "", False), ("CHANGES", "", False)]), \
                 patch.object(loop, "resolve_human", side_effect=lambda a, c, o, k, v, det, df: (v, det)), \
                 patch.object(loop, "scan_record"), \
                 patch.object(loop, "fire_event"):
                loop.phase_review("t1")
                self.assertEqual(t["phase"], "coder")
                self.assertIsNone(t["wait"])
                self.assertIsNone(t.get("wait_review_wake"))
                self.assertEqual(t["wait_result"]["result"], "finished")
                self.assertEqual(t["wait_result"]["review_objections"], ["science"])
                card = loop.coder_card("t1", 2, fresh=False)
                self.assertIn("has finished", card)
                self.assertIn("Review objections on launch step 1", card)


if __name__ == "__main__":
    unittest.main()
