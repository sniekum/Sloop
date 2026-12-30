"""Temporary loop, real Git and simulated agents. No live project or model required."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import config as cfg, exploration, guards
from sloop.cards import review_objection_keys
from sloop.gitops import git, git_head, link_shared, setup_team_checkout, shared_entries
from sloop.util import jsonl_dicts
from test_workflow import _make_loop


class ExplorationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "repo", every=9)
        self.addCleanup(loop.pool.shutdown)
        self.p, self.t = loop.p, loop.team("t1")
        for stub in (patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False),
                     patch.object(loop, "check_disk_guard", return_value=False),
                     patch.object(loop, "parallel", return_value=[("OK", "", False)] * 2),
                     patch.multiple(loop, **{name: (lambda *a, **kw: None) for name in
                                            ("request_briefing", "ensure_team_agents", "archive_old",
                                             "storage_hygiene", "fire_event")})):
            stub.start()
            self.addCleanup(stub.stop)

    def review(self, step, label, mode="exploration", waiting=False, wake=False):
        self.t.update(step=step, phase="review", step_mode=mode, mode=mode, results_mark=0,
                      coder_status="WAITING" if waiting else "STEP_DONE", review_wake_step=wake,
                      wait={"kind": "file", "target": "done", "step": step} if waiting else None)
        folder = self.loop.step_dir("t1", step)
        folder.mkdir(parents=True)
        (folder / "review-science.md").write_text(f"PROGRESS: {label}\nVERDICT: OK\n")
        self.loop.phase_review("t1")
        return jsonl_dicts(self.p.feed)[-1]

    def test_build_candidate_keeps_both_reviews_and_earlier_objections(self):
        self.t.update(step_directive_kind="build", directive_kind="build", step_directive="D001")
        self.loop.parallel.return_value = [("OK", "", False), ("CHANGES", "", False)]
        row = self.review(1, "PREPARATION")
        self.assertTrue(row["science_build_exempt_eligible"])
        self.assertEqual(row["verdicts"], {"bugs":"OK", "science":"CHANGES"})
        self.assertEqual(exploration.science_objection(self.t), 1)
        self.loop.parallel.return_value = [("OK", "", False), ("SKIPPED", "", False)]
        self.assertFalse(self.review(2, "PREPARATION")["science_build_exempt_eligible"])
        self.assertEqual(exploration.science_objection(self.t), 1)
        self.assertIn("0001/review-science.md", self.loop.review_card("t1", "science", 3, True))
        self.loop.parallel.return_value = [("OK", "", False)] * 2
        self.assertFalse(self.review(3, "PREPARATION")["science_build_exempt_eligible"])
        self.assertIsNone(exploration.science_objection(self.t))

    def test_build_exclusions(self):
        base = dict(step=2, step_mode="exploration", step_directive_kind="build",
                    coder_status="STEP_DONE", step_directive="D1", build_last_directive="D1")
        eligible = exploration.build_exempt_eligible
        self.assertTrue(eligible(base, {}, "", 3))
        for field, val in [("step_mode", "confirmation"), ("step_directive_kind", "scout"),
                           ("coder_status", "DIRECTIVE_DONE"), ("coder_status", "WAITING"),
                           ("mode_warnings", ["legacy"]), ("wait_dropped", True),
                           ("build_pending", "global"), ("steps_since_cp", 2),
                           ("build_steps_in_directive", 2), ("build_directive_streak", 2),
                           ("review_wake_step", True)]:
            with self.subTest(field=field):
                self.assertFalse(eligible({**base, field: val}, {}, "", 3))
        self.assertFalse(eligible(base, {"results":["r1"]}, "", 3))
        self.assertFalse(eligible(base, {}, "## Record\nCLAIM_EVIDENCE: C1: r1", 3))
        self.assertFalse(eligible(base, {}, "## Record\nCLAIM_NEW: malformed", 3))

    def test_build_recheck_and_reviewed_reset(self):
        self.loop.add_team("t2")
        self.loop.team("t2").update(active=True, workstream="other", phase="wait", wait={"kind":"file"})
        self.t.update(step_directive_kind="build", directive_kind="build", step_directive="D001")
        with patch.object(cfg, "TEAM_LOCAL_REPLAN", True), \
             patch.object(self.loop, "local_replan_team", return_value=True) as local:
            for n in range(1, 4):
                row = self.review(n, "MEASUREMENT")
                self.assertNotIn("exploration_progress", row)
            local.assert_called_once_with("t1")
            self.assertIsNone(self.loop.st["checkpoint"])
        self.t["step_directive"] = "D002"
        self.review(4, "PREPARATION")
        self.assertTrue(exploration.build_notice(self.t))
        self.t.update(step_directive_kind="test", directive_kind="test")
        self.review(5, "LAUNCH", waiting=True)
        self.review(6, "MEASUREMENT", wake=True)
        self.assertEqual(self.t["build_directive_streak"], 2)
        self.review(7, "MEASUREMENT")
        self.assertEqual(self.t["build_directive_streak"], 0)

    def test_build_reassessment_preserves_scheduled_deferral(self):
        self.loop.st["checkpoint_every"] = 3
        self.loop.add_team("t2")
        self.loop.team("t2").update(active=True, workstream="other", phase="coder", step=7)
        self.t.update(step_directive_kind="build", directive_kind="build", step_directive="D001")
        with patch.object(self.loop, "_routine_checkpoint") as routine:
            for n in range(1, 4):
                self.review(n, "PREPARATION")
            routine.assert_called_once()
        self.assertTrue(routine.call_args[0][2])
        self.assertIsNone(self.loop.st["checkpoint"])

    def test_third_distinct_build_escalates(self):
        self.t.update(step_directive_kind="build", directive_kind="build")
        for n in range(1, 4):
            self.t["step_directive"] = str(n)
            self.review(n, "PREPARATION")
        self.assertIn("repeated builds", self.loop.st["checkpoint"]["reason"])

    def test_progress_is_not_measured_by_row_count(self):
        self.p.results.write_text('{"id":"smoke","team":"t1","step":1,"metrics":{"tests":400}}\n')
        row = self.review(1, "PREPARATION")
        self.assertEqual(row["results"], ["smoke"])
        self.assertEqual(row["prep_streak"], 1)
        self.assertIn("Prioritize the smallest", self.loop.coder_card("t1", 2, False))
        self.review(2, "PREPARATION", waiting=True)
        self.assertIsNone(self.loop.st["checkpoint"])
        self.assertIn("EXPLORATION STALLED", self.loop.review_card("t1", "science", 3, False))
        self.assertEqual(self.loop.health_summary()["preparing"], {"t1": 2})
        self.review(3, "PREPARATION")
        self.assertIn("3 preparation steps", self.loop.st["checkpoint"]["reason"])
        self.assertFalse(self.t.get("rot_flag"))
        self.assertIn("3 preparation steps", self.loop.planner_card(0, False))

    def test_wait_block_and_cleanup_do_not_create_false_stalls(self):
        self.review(1, "PREPARATION")
        self.review(2, "BLOCKED")
        self.review(3, "PREPARATION", waiting=True, wake=True)
        self.review(4, "PREPARATION", mode="confirmation")
        self.t["workstream"] = "cleanup"
        self.review(5, "PREPARATION")
        self.t["workstream"] = "ws1"
        self.assertEqual(self.t["prep_streak"], 1)
        self.assertEqual(self.review(6, "LAUNCH")["exploration_progress"], "unclassified")
        self.assertEqual(self.review(7, "LAUNCH", waiting=True)["prep_streak"], 0)
        self.assertEqual(self.review(8, "MEASUREMENT")["prep_streak"], 0)
        h = self.loop.health_summary()
        self.assertEqual(h["single_reviewed"], 0)
        self.assertEqual(h["exploration"]["total"], 5)
        self.assertEqual(h["exploration"]["launch"], 1)
        self.assertEqual(h["exploration"]["measurement"], 1)
        self.assertIsNone(self.loop.st["checkpoint"])

    def test_activity_summary_stops_at_rollback(self):
        self.review(1, "PREPARATION")
        self.loop.feed_add({"kind": "rollback", "to": 0})
        self.assertIsNone(self.loop.health_summary()["exploration"])
        self.review(2, "MEASUREMENT")
        self.assertEqual(self.loop.health_summary()["exploration"]["total"], 1)

    def test_exception_expires_at_four_and_checkpoint_preserves_short_streaks(self):
        self.review(1, "PREPARATION")
        self.review(2, "PREPARATION")
        self.p.cp(1).mkdir(parents=True)
        self.loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "stage": "apply", "stage_started": time.time()}
        self.p.plan.write_text("## Workstream: ws1\n### Guidance\nPREP_EXCEPTION: New solver needs one more step to test.\n")
        self.loop.cp_apply(1)
        self.assertEqual(self.t["prep_streak"], 2)
        self.review(3, "PREPARATION")
        self.assertIsNone(self.loop.st["checkpoint"])
        self.review(4, "PREPARATION")
        self.assertIn("4 preparation steps", self.loop.st["checkpoint"]["reason"])

    def test_local_replan_and_fourth_step_global(self):
        self.loop.add_team("t2")
        self.loop.team("t2").update(active=True, workstream="other", phase="wait", wait={"kind": "file"})
        self.t["prep_streak"] = 2
        with patch.object(cfg, "TEAM_LOCAL_REPLAN", True), \
             patch.object(self.loop, "local_replan_team", return_value=True) as local:
            self.review(3, "PREPARATION")
            local.assert_called_once_with("t1")
            self.assertIsNone(self.loop.st["checkpoint"])
            self.review(4, "PREPARATION")
            local.assert_called_once()
        self.assertIn("4 preparation", self.loop.st["checkpoint"]["reason"])

    def test_science_classification_and_card_scope(self):
        for role in cfg.REVIEW_ROLES:
            self.t.update(mode="exploration", coder_status="WAITING")
            card = self.loop.review_card("t1", role, 1, True)
            self.assertEqual("PROGRESS: MEASUREMENT" in card, role == "science")
            self.assertIn("Quick independent review", card)
            self.assertNotIn("the objective and progress so far", card)
            self.assertIn("DIRECTIVE.md", card)
            self.assertIn("PROTOCOL.md", card)
            self.assertNotIn("SHOULD FIX", card)
            self.assertNotIn("Suggested next", card)
            self.t.update(mode="confirmation")
            full = self.loop.review_card("t1", role, 1, True)
            self.assertIn("SHOULD FIX", full)
            self.assertNotIn("Quick independent", full)
        self.loop.request_checkpoint("regular")
        plan = self.loop.planner_card(0, False)
        for text in ("[always]", "[confirmation-only]", "PREP_EXCEPTION:", "cheapest authorized"):
            self.assertIn(text, plan)
        self.assertEqual(exploration.classify("PROGRESS: LAUNCH\nPROGRESS: BLOCKED", True), "unclassified")

    def test_progress_marker_never_changes_a_wait_objection(self):
        for header in ("## MUST FIX", "## For the team"):
            report = header + "\n- Broken control.\n"
            marked = report + "  **PROGRESS: PREPARATION**\nVERDICT: CHANGES"
            self.assertEqual(exploration.classify(marked, False), "preparation")
            self.assertEqual(review_objection_keys("science", report), review_objection_keys("science", marked))

    def test_effort_restoration(self):
        agent = self.loop.agent_of("t1", "science")
        args = ["--model", "opus", "--effort", "xhigh", "--keep"]
        spec = {"kind": "claude", "args": args, "installed": True}
        with patch.object(self.loop, "role_spec", return_value=spec):
            self.t.update(phase="review", step=1, step_mode="exploration")
            self.assertEqual(self.loop._task_spec(agent)["args"], ["--model", "opus", "--effort", "medium", "--keep"])
            self.t.update(step_mode="confirmation")
            self.assertEqual(self.loop._task_spec(agent)["args"], args)
            self.t.update(step_mode="exploration", phase="coder", step=None)
            self.assertEqual(self.loop._task_spec(agent)["args"], args)
            # Interactive reviewers keep role_spec args so transitions never kill & respawn panes.
            agent.kind = "claude"
            self.loop.st["agents"][agent.id].update(
                started_args=list(args), started_network=cfg.network_enabled(self.loop.repo, agent.role))
            self.t.update(phase="review", step=1, step_mode="exploration")
            self.assertEqual(self.loop.settings_changed(agent), "")
        self.assertEqual(exploration.classify("- **PROGRESS:** MEASUREMENT. Tested H1.", False), "measurement")
        self.assertEqual(exploration.classify("PROGRESS: PREPARATION — wiring harness", False), "preparation")
        self.t.update(prep_streak=1)
        with patch.object(self.loop, "parallel", return_value=[("CHANGES", "broken metric", False), ("OK", "", False)]):
            bad_row = self.review(10, "MEASUREMENT")
        self.assertEqual(bad_row["exploration_progress"], "unclassified")
        self.assertEqual(self.t["prep_streak"], 1)
        self.assertEqual(exploration.review_args("claude", ["--effort=low"]), ["--effort=low"])
        flags = ["--sandbox", "workspace-write", "-c", 'model_reasoning_effort="high"']
        self.assertEqual(exploration.review_args("codex", flags), flags[:-1] + ['model_reasoning_effort="medium"'])
        catalog = {"agy_variants": {"gemini": {"variants": {"medium": "gemini-medium"}}}}
        with patch.object(cfg, "model_catalog", return_value=catalog):
            self.assertEqual(exploration.review_args("agy", ["--model", "gemini-high"]), ["--model", "gemini-medium"])


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = _make_loop(Path(tmp.name) / "repo")
        self.addCleanup(self.loop.pool.shutdown)
        self.repo = self.loop.repo
        self.config = self.loop.p.root / "guards.json"
        self.config.write_text(json.dumps({"frozen_paths": ["app.py"], "sealed_paths": ["data/protected"]}))

    def test_freeze_stops_step_before_publication(self):
        def coder(*args, **kwargs):
            (self.repo / "app.py").write_text("changed\n")
            git(self.repo, "add", "app.py")
            git(self.repo, "commit", "-m", "accidental change")
            return "STEP_DONE", "", False
        with patch.object(self.loop, "check_disk_guard", return_value=False), \
             patch.object(self.loop, "marker_turn", side_effect=coder), \
             self.assertRaisesRegex(RuntimeError, "Frozen path app.py"):
            self.loop.phase_coder("t1")
        self.assertEqual(self.loop.team("t1")["phase"], "coder")
        self.assertFalse(self.loop.p.feed.exists())
        with self.assertRaisesRegex(RuntimeError, "Frozen path app.py"):
            self.loop.merge_teams({})
        # main_loop catches checkpoint RuntimeError and pauses cleanly instead of crashing.
        self.loop.team("t1")["step"] = None
        self.loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "stage": "merge", "stage_started": time.time()}
        with patch.object(self.loop, "all_parked", return_value=True), \
             patch.object(self.loop, "sync_threads"), \
             patch.object(self.loop, "alert", side_effect=lambda *a: self.loop.stop_req.set()) as alert, \
             patch.object(self.loop, "run_checkpoint", side_effect=RuntimeError("Frozen path app.py changed")):
            try:
                self.loop.main_loop()
            except Exception as exc:
                self.assertEqual(type(exc).__name__, "StopLoop")
        self.assertTrue(self.loop.st["paused"])
        alert.assert_called()

    def test_check_working_tree_and_rules(self):
        rules = guards.load(self.repo)
        base = git_head(self.repo)
        guards.check(self.repo, self.repo, rules, base)
        (self.repo / "app.py").write_text("local edit\n")
        with self.assertRaisesRegex(RuntimeError, "Frozen path"):
            guards.check(self.repo, self.repo, rules, base)
        self.config.write_text("{}")
        with self.assertRaisesRegex(RuntimeError, "changed during"):
            guards.check(self.repo, self.repo, rules, base)
        for invalid in ('{"frozen_paths":["../x"]}', '{"sealed_paths":["/x"]}', '{"bad_key":[]}', 'oops'):
            self.config.write_text(invalid)
            with self.assertRaises(RuntimeError):
                guards.load(self.repo)

    def test_guard_checks_fallback_clone_against_common_ancestor(self):
        self.loop.add_team("t2")
        t = self.loop.team("t2")
        t.update(active=True, workstream="second")
        wd = self.loop.team_dir("t2")
        wd.parent.mkdir(parents=True)
        git(self.repo, "clone", "--quiet", str(self.repo), str(wd))
        git(wd, "config", "user.name", "Test")
        git(wd, "config", "user.email", "test@example.com")
        git(wd, "checkout", "-b", t["branch"])
        for path in [self.repo, wd]:
            (path / path.name).write_text("independent change")
            git(path, "add", path.name)
            git(path, "commit", "-m", "independent work")
        self.loop.merge_teams({})
        self.assertTrue((self.repo / wd.name).exists())
        (wd / "app.py").write_text("changed")
        git(wd, "commit", "-am", "accidental edit")
        with self.assertRaisesRegex(RuntimeError, "frozen path"):
            self.loop.merge_teams({})
        self.assertEqual((self.repo / "app.py").read_text(), "x = 1\n")

    def test_swarm_cannot_promote_an_edit_to_a_frozen_file(self):
        branch = self.loop.st["branch"]
        git(self.repo, "checkout", "-b", "candidate")
        (self.repo / "app.py").write_text("changed\n")
        git(self.repo, "commit", "-am", "accidental edit")
        git(self.repo, "checkout", branch)
        with self.assertRaisesRegex(RuntimeError, "frozen path"):
            self.loop._promote_branch("t1", {"id": "sw"}, "candidate", "s1", "try")
        self.assertEqual((self.repo / "app.py").read_text(), "x = 1\n")

    def test_swarm_rejects_disqualified_explicit_promote_and_failed_branch_merge(self):
        self.config.unlink()
        branch = self.loop.st["branch"]
        git(self.repo, "checkout", "-b", "sw-s2")
        (self.repo / "win.py").write_text("ok = True\n")
        git(self.repo, "add", "win.py")
        git(self.repo, "commit", "-m", "valid candidate")
        git(self.repo, "checkout", branch)
        # Missing branch and dirty checkout both fail loudly instead of returning HEAD as a false promotion.
        with self.assertRaisesRegex(RuntimeError, "branch not found"):
            self.loop._promote_branch("t1", {"id": "sw"}, "nonexistent-branch", "s1", "missing")
        (self.repo / "app.py").write_text("dirty edit\n")
        with patch.object(self.loop, "alert") as alert, \
             self.assertRaisesRegex(RuntimeError, "uncommitted edits"):
            self.loop._promote_branch("t1", {"id": "sw"}, "sw-s2", "s2", "clean")
        alert.assert_called_once()
        git(self.repo, "checkout", "--", "app.py")
        # Explicit PROMOTE naming a DISQUALIFIED slot is rejected; valid non-disqualified s2 is chosen instead.
        sw = {
            "id": "sw1", "round": 1, "max_rounds": 1, "stage": "decide", "contract_file": ".herdr-loop/swarms/sw1/SWARM.md",
            "explorers": {
                "s1": {"status": "ready", "branch": "sw-s1", "approach": "buggy"},
                "s2": {"status": "ready", "branch": "sw-s2", "approach": "clean"},
            },
            "reviews": {"bugs": {"notes_by_slot": {"s1": "DISQUALIFIED: breaks eval", "s2": "VALID (not disqualified)."}}},
        }
        rdir = self.loop.swarm_dir("sw1") / "r1"
        rdir.mkdir(parents=True)
        out = rdir / "decide.md"
        out.write_text("## For the human\nPick s1.\nSWARM_DECISION: PROMOTE: s1\n")
        promoted = []
        with patch.object(self.loop, "marker_turn", return_value=("PROMOTE", "s1", False)), \
             patch.object(self.loop, "resolve_human", return_value=("PROMOTE", "s1")), \
             patch.object(self.loop, "scan_record"), \
             patch.object(self.loop, "followup") as followup, \
             patch.object(self.loop, "_close_swarm_agents"), \
             patch.object(self.loop, "_cleanup_round_worktrees"), \
             patch.object(self.loop, "_emit_swarm_feed"), \
             patch.object(self.loop, "_finish_swarm"), \
             patch.object(self.loop, "_promote_branch", side_effect=lambda *a: promoted.append(a[3]) or "abc1234"):
            with self.assertRaisesRegex(RuntimeError, "Candidates retained"):
                self.loop._swarm_stage_decide("t1", sw)
        followup.assert_called_once()
        self.assertEqual(promoted, [])

    def test_tracked_sealed_data_prevents_checkout_creation(self):
        self.config.write_text('{"sealed_paths":["app.py"]}')
        wd = self.repo.parent / "second"
        with self.assertRaisesRegex(RuntimeError, "sealed|Sealed"):
            setup_team_checkout(self.repo, wd, self.loop.st["branch"], "second")
        self.assertFalse(wd.exists())

    def test_sealed_children_exclude_the_shared_parent_and_alias(self):
        sealed = self.repo / "data" / "protected"
        sealed.mkdir(parents=True)
        (self.repo / "models").mkdir()
        (self.repo / "alias").symlink_to(sealed)
        wd = self.repo.parent / "worktree"
        wd.mkdir()
        self.assertEqual(shared_entries(self.repo, ["data", "alias", "models"]), ["models"])
        self.assertEqual(link_shared(self.repo, wd, ["data", "alias", "models"]), ["models"])
        self.assertFalse((wd / "data").exists())
        (wd / "data").symlink_to(self.repo / "data")
        with self.assertRaisesRegex(RuntimeError, "Sealed path"):
            guards.check(self.repo, wd, guards.load(self.repo))
        self.assertIn("data/protected", self.loop.coder_card("t1", 1, True))


if __name__ == "__main__":
    unittest.main()
