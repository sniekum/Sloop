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
        loop.team("t2").update(active=True, workstream="ws2", title="Question 2", directive="D001", milestone="M1")
        for role in cfg.TEAM_ROLES:
            loop.st["agents"][f"t2.{role}"].update(fresh=False, turns=1, turns_since_reset=1, turns_since_compact=1)
    loop.save()
    return loop


class NetworkAccessTests(unittest.TestCase):
    def test_project_network_defaults_and_opt_out_survive_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            defaults = {"coder": True, "planner": True, "reviewer": False, "swarm": False}

            def switches(path):
                return {role: cfg.network_enabled(path, role) for role in defaults}

            try:
                with patch.object(cfg, "config_file", return_value=repo / "settings.py"):
                    cfg._load_user_config()
                    self.assertEqual(switches(repo), defaults)
                    cfg.update_user_config({"NETWORK_ACCESS": {"coder": False, "planner": False}}, repo=repo)
                    cfg._load_user_config()
                    self.assertEqual(switches(repo), dict(defaults, coder=False, planner=False))
                    self.assertEqual(switches(repo.parent), defaults)
                    cfg.update_user_config({"NETWORK_ACCESS": {"coder": True}}, repo=repo)
                    self.assertEqual(switches(repo), dict(defaults, planner=False))
            finally:
                cfg._load_user_config()

    def test_legacy_grant_follows_coder_only_and_can_be_revoked(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            config = repo / "settings.py"
            config.write_text(f"CODEX_NETWORK_PROJECTS = {[str(repo)]!r}\n")
            try:
                with patch.object(cfg, "config_file", return_value=config):
                    cfg._load_user_config()
                    self.assertTrue(cfg.network_enabled(repo, "coder"))
                    self.assertTrue(cfg.network_enabled(repo.parent, "coder"))
                    self.assertTrue(cfg.network_enabled(repo, "planner"))
                    for role in ("science", "bugs", "explorer", "synthesizer"):
                        self.assertFalse(cfg.network_enabled(repo, role))
                    cfg.update_user_config({"NETWORK_ACCESS": {"planner": True, "reviewer": True}}, repo=repo)
                    self.assertTrue(all(cfg.network_enabled(repo, r) for r in ("coder", "planner", "bugs", "science")))
                    cfg.update_user_config({"NETWORK_ACCESS": {"coder": False, "swarm": True}}, repo=repo)
                    cfg._load_user_config()
                    self.assertFalse(cfg.network_enabled(repo, "coder"))
                    self.assertTrue(all(cfg.network_enabled(repo, r) for r in ("explorer", "synthesizer", "planner")))
                    self.assertTrue(cfg.network_enabled(repo.parent, "planner"))
                    self.assertIsNone(cfg.network_enabled(repo, "reporter"))
                    config.write_text(f"CODEX_NETWORK_PROJECTS = {[str(repo)]!r}\nCODER_NETWORK_PROJECTS = []\n")
                    cfg._load_user_config()
                    self.assertFalse(cfg.network_enabled(repo, "coder"))
                    cfg.update_user_config({"NETWORK_ACCESS": {"coder": True}}, repo=repo)
                    self.assertTrue(cfg.network_enabled(repo, "coder"))
                    self.assertFalse(cfg.network_enabled(repo.parent, "coder"))
            finally:
                cfg._load_user_config()

    def test_session_overrides_preserve_provider_permissions(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(cfg, "_supports_session_settings", return_value=True):
            repo = Path(folder)
            path = repo / "settings.json"
            original = {"allow": ["command(git)"], "deny": ["write_file(*)"], "ask": ["read_url(private.test)"]}
            saved = json.dumps({"permissions": original, "model": "private"})
            path.write_text(saved)
            with patch.object(cfg, "agy_settings_file", return_value=path):
                for enabled, policy in ((True, "allow"), (False, "deny")):
                    with cfg.session_args("agy", ["--mode=auto"], enabled) as args:
                        self.assertEqual(args[:2], ["--mode=auto", "--settings"])
                        session = Path(args[-1])
                        expected = {**original, policy: original[policy] + ["read_url(*)"]}
                        self.assertEqual(json.loads(session.read_text()), {"permissions": expected})
                        self.assertEqual(session.stat().st_mode & 0o077, 0)
                    self.assertFalse(session.exists())
                    self.assertEqual(path.read_text(), saved)
                path.write_text("bad json")
                with cfg.session_args("agy", [], True) as args:
                    self.assertEqual(args, [])
            base = ["--permission-mode", "auto"]
            with cfg.session_args("claude", base, False) as args:
                self.assertEqual(args[:3], base + ["--settings"])
                settings = json.loads(args[-1])
                self.assertEqual(settings["sandbox"], {"network": {"strictAllowlist": True}})
                self.assertIn("WebFetch", settings["permissions"]["deny"])
            with cfg.session_args("claude", base, True) as args:
                self.assertEqual(args, base)
            for kind in ("agy", "claude"):
                custom = ["--settings", "mine.json"]
                with cfg.session_args(kind, custom, False) as args:
                    self.assertEqual(args, custom)
                with cfg.session_args(kind, [], None) as args:
                    self.assertEqual(args, [])

    def test_planner_and_reviewer_launch_and_headless_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            loop = _make_loop(repo)
            planner = loop.agents["planner"]
            reviewer = loop.agent_of("t1", "science")
            base = ["--sandbox", "workspace-write", "--ask-for-approval", "never"]
            with patch.object(cfg, "PLANNER_NETWORK_PROJECTS", [str(repo)]), \
                 patch.object(cfg, "_supports_session_settings", return_value=False), \
                 patch("sloop.loop.herdr"), patch.object(loop, "_send_prompt") as send:
                planner.kind = "claude"
                state = loop.st["agents"][planner.id]
                state.update(args=["--permission-mode", "auto"], started_args=[], started_codex_network=False)
                with patch.object(cfg, "PLANNER_NETWORK_PROJECTS", []):
                    self.assertTrue(loop.settings_changed(planner))
                    loop.start_agent(planner, "p1")
                    self.assertFalse(loop.settings_changed(planner))
                self.assertTrue(loop.settings_changed(planner))
                loop.start_agent(planner, "p1")
                loop.prompt_and_wait(planner, "plan")
                self.assertIn("Network access is allowed", send.call_args.args[-1])
                self.assertFalse(loop.settings_changed(planner))
            self.assertFalse(loop.settings_changed(planner))
            spec = {"kind": "codex", "args": base}
            with patch("sloop.loop.run_headless_turn") as run:
                loop._headless_review(reviewer, spec, "review")
                _, args, _, prompt = run.call_args.args
                self.assertIn("sandbox_workspace_write.network_access=false", args)
                self.assertIn('approval_policy="never"', args)
                self.assertNotIn("--ask-for-approval", args)
                self.assertIn("Use local resources only", prompt)
                with patch.object(cfg, "REVIEWER_NETWORK_PROJECTS", [str(repo)]):
                    loop._headless_review(reviewer, spec, "fix")
                    self.assertIn("sandbox_workspace_write.network_access=true", run.call_args.args[1])
                    self.assertIn("Network access is allowed", run.call_args.args[-1])
            self.assertEqual(spec["args"], ["--sandbox", "workspace-write", "--ask-for-approval", "never"])

    def test_stopped_agent_syncs_provider_kind_with_role_args(self):
        """A dead/inactive agent whose role switched CLIs in Settings must launch with the new --kind, not old kind + new flags."""
        with tempfile.TemporaryDirectory() as folder:
            repo = Path(folder).resolve()
            loop = _make_loop(repo)
            bugs = loop.agent_of("t1", "bugs")
            bugs.kind = "agy"
            loop.st["agents"][bugs.id].update(kind="agy", pane="wOld:p1", started_args=["--mode=auto"])
            loop.st["agents"][bugs.id].pop("args", None)
            new_spec = {"role": "bugs", "kind": "claude",
                        "args": ["--permission-mode", "auto", "--model", "claude-opus-5-5"],
                        "installed": True}
            sent = []
            with patch.object(loop, "role_spec", return_value=new_spec), \
                 patch.object(loop, "agent_alive", return_value=False), \
                 patch.object(loop, "new_workspace", return_value="wNew:p1"), \
                 patch("sloop.loop.time.sleep"), \
                 patch.object(cfg, "_supports_session_settings", return_value=False), \
                 patch("sloop.loop.herdr", side_effect=lambda *cmd: sent.append(cmd) or {}):
                loop.ensure_group([bugs], "loop:test:t1", repo)
            start_cmds = [c for c in sent if c[:2] == ("agent", "start")]
            self.assertEqual(len(start_cmds), 1)
            self.assertIn("--kind", start_cmds[0])
            self.assertEqual(start_cmds[0][start_cmds[0].index("--kind") + 1], "claude")
            self.assertIn("--permission-mode", start_cmds[0])
            self.assertEqual(bugs.kind, "claude")
            self.assertEqual(loop.st["agents"][bugs.id]["kind"], "claude")
            # Direct start_agent call also never mixes stale kind with new role args.
            bugs.kind = "agy"
            loop.st["agents"][bugs.id]["kind"] = "agy"
            sent.clear()
            with patch.object(loop, "role_spec", return_value=new_spec), \
                 patch.object(cfg, "_supports_session_settings", return_value=False), \
                 patch("sloop.loop.herdr", side_effect=lambda *cmd: sent.append(cmd) or {}):
                loop.start_agent(bugs, "wDirect:p1")
            self.assertEqual(sent[0][sent[0].index("--kind") + 1], "claude")
            self.assertEqual(loop.st["agents"][bugs.id]["kind"], "claude")


class TeamDisplayTests(unittest.TestCase):
    def test_team_names_are_display_only(self):
        from sloop.codeview import code_context
        from sloop.record import search_project
        from sloop.util import team_name

        self.assertEqual(team_name("t12"), "Team 12")
        self.assertEqual(team_name("Team t2"), "Team 2")
        self.assertEqual(team_name("t2-coder"), "t2-coder")
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            loop = _make_loop(repo, teams=2)
            card = loop.coder_card("t2", 4, fresh=True)
            self.assertIn("CODER (Team 2)", card)
            self.assertIn("team ID `t2`", card)
            loop.team("t2").update(last_step=4)
            d = loop.step_dir("t2", 4)
            d.mkdir(parents=True, exist_ok=True)
            (d / "coder.md").write_text("## For the human\nComparison complete.\n")
            self.assertEqual(loop.summaries()[0]["title"], "Team 2 (ws2), step 4")
            rows = [dict(kind="step", team="t2", step=4, summary="Comparison complete.", t=1,
                         verdicts=dict(bugs="OK", science="OK")), dict(kind="checkpoint", id=1, t=2)]
            loop.p.feed.write_text("".join(json.dumps(dict(row, run="test")) + "\n" for row in rows))
            ctx = code_context(repo, "step", "t2:4")
            self.assertEqual((ctx["label"], ctx["id"]), ("Team 2 step 4", "t2:4"))
            for query in ("team 2 comparison", "t2 comparison"):
                hit = next(h for h in search_project(repo, query)["hits"] if h["kind"] == "step")
                self.assertEqual((hit["title"], hit["id"]), ("Step 4 (Team 2)", "test:t2:4"))


class WorkflowProtocolTests(unittest.TestCase):
    def test_protocol_and_cards_delegate_questions_and_multi_trial_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            proto = protocol_text(loop)
            self.assertIn("one row per experiment or coherent sweep", proto)
            self.assertIn("### Mode\nexploration", proto)
            self.assertIn("Delegate scientific questions", proto)
            self.assertNotIn("Before each trial, record its ID", proto)
            self.assertIn("For confirmation only", proto)
            self.assertIn("WAITING", loop.rules["bugs"])
            self.assertIn("WAITING", loop.rules["science"])
            card = loop.coder_card("t1", 1, fresh=False)
            self.assertIn("Research mode: exploration", card)
            self.assertIn("sanity-check the measurement", card)
            self.assertNotIn("pre-trial prediction", card)
            self.assertIn("## Handoff", card)
            self.assertEqual(cfg.AUTONOMY_MODE, "high")
            self.assertEqual(cfg._coerce_setting("AUTONOMY_MODE", "standard"), "standard")
            with self.assertRaises(ValueError):
                cfg._coerce_setting("AUTONOMY_MODE", "bogus")
            self.assertIn("Autonomy mode: high", proto)
            self.assertIn("Default to autonomous judgment", proto)
            self.assertIn("Act on your recommendation", proto)
            self.assertIn("rare — only for hard external blockers", card)
            loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "stage": "planner"}
            pcard = loop.planner_card(1, fresh=False)
            self.assertIn("High autonomy (act on your recommendation)", pcard)
            from sloop.prompts import rules_signature
            sig_hi = rules_signature()
            with patch.object(cfg, "AUTONOMY_MODE", "standard"):
                self.assertNotEqual(sig_hi, rules_signature())
                self.assertIn("Autonomy mode: standard", protocol_text(loop))
                self.assertNotIn("High autonomy (act on your recommendation)", loop.planner_card(1, fresh=False))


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
                plan = loop.p.plan.read_text()
                loop.p.plan.write_text(plan + "CONTINUATION: INDEPENDENT\n")
                loop.cp_apply(1)
                self.assertTrue(loop.team("t1")["independent_continuation"])
                loop.p.plan.write_text(plan)
                self.assertFalse(ast["fresh"])
                self.assertFalse(reviewer["fresh"])

                # Completed directive (assignment boundary): trigger routine reset at 18
                loop.st["checkpoint"] = {"id": 2, "reason": "directive done", "stage": "apply", "plan_value": "CONTINUE"}
                loop.p.cp(2).mkdir(parents=True, exist_ok=True)
                (loop.p.cp(2) / "planner.md").write_text("## For the human\nNext.\n\nPLAN: CONTINUE\n")
                loop.team("t1")["directive_completed"] = True
                loop.cp_apply(2)
                self.assertFalse(loop.team("t1")["independent_continuation"])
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

    def apply(self, k, capability):
        loop = self.loop
        loop.st["checkpoint"] = {"id": k, "reason": "scheduled", "plan_value": "CONTINUE"}
        loop.p.plan.write_text(f"## Workstream: ws1\n### Capabilities\n{capability}\n### Objective\nTest.\n")
        loop.cp_apply(k)

    def test_wait_for_a_project_transition_then_reset_and_rebuild_from_notebook(self):
        self.apply(6, "C2")  # below threshold
        self.assertFalse(self.planner["fresh"])
        self.apply(7, "C2")  # threshold reached, same work
        self.assertFalse(self.planner["fresh"])
        self.apply(8, "C3")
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
        self.loop.team("t2").update(active=True, capabilities=["C2"])
        self.loop.team("t1").update(capabilities=["C1"], mode="exploration", directive_kind="")
        self.apply(7, "C1")
        self.assertFalse(self.planner["fresh"])

    def test_disabled_schedule_and_consecutive_planner_failures(self):
        loop = self.loop
        a = loop.agents["planner"]
        with patch.object(cfg, "PLANNER_RESET_CHECKPOINTS", 0), patch.object(cfg, "TRIGGER_MALFORMED_STREAK", 2):
            loop.note_malformed(a, True)
            loop.note_malformed(a, False)
            loop.note_malformed(a, True)
            self.apply(30, "C2")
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
            t1.update(step=2, steps_since_cp=1, phase="review", coder_status="STEP_DONE",
                      independent_continuation=True)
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
                loop.blocked_info["t2-coder"] = {"kind": "trust"}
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

    def test_bad_local_plan_cannot_authorize_a_changed_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo", teams=2, every=2)
            self.addCleanup(loop.pool.shutdown)
            loop.p.notebook.write_text("## Human constraints\nSpend at most 10")
            def turn(*args):
                loop.p.notebook.write_text("## Human constraints\nSpend at most 2")
                return "CONTINUE", "", True
            with patch.object(loop, "marker_turn", side_effect=turn), patch.object(loop, "alert"),                     patch.object(loop, "resolve_human", return_value=("CONTINUE","")):
                self.assertFalse(loop.local_replan_team("t1"))
            self.assertTrue(loop.st["paused"])
            self.assertIn("at most 2", loop.p.notebook.read_text())
            self.assertEqual(loop.st["checkpoint"]["protected_instructions"], "Spend at most 10")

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


class DeferredAssignmentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "repo", teams=2, every=2)
        self.lead, self.peer = loop.team("t1"), loop.team("t2")
        self.lead.update(step=2, steps_since_cp=1, phase="review", coder_status="STEP_DONE",
                         independent_continuation=True)
        self.peer.update(step=3, phase="coder", phase_started=time.time() - 600)
        loop.blocked.add("t2-coder")
        loop.blocked_info["t2-coder"] = {"kind": "trust", "since": time.time() - 600}
        loop.st["next_step"] = 4
        for stub in (patch.multiple(cfg, DEFER_ROUTINE_CHECKPOINT=True, PEER_STALL_MIN=5,
                                    TEAM_LOCAL_REPLAN=True, MAX_LOCAL_REPLANS_PER_TEAM=2),
                     patch.object(loop, "parallel", return_value=[("OK", "", False)] * 2),
                     patch.object(loop, "check_disk_guard", return_value=False),
                     patch.object(loop, "scan_record"), patch.object(loop, "step_feed"),
                     patch.object(loop, "fire_event")):
            stub.start()
            self.addCleanup(stub.stop)

    def test_uncertain_independence_blocks_continuation(self):
        loop = self.loop
        loop.phase_review("t1")
        self.assertFalse(loop.hold_needed("t1"))
        for team, change in [(self.lead, {"independent_continuation": False}),
                             (self.peer, {"workdir": "."}), (self.peer, {"workstream": "ws1"}),
                             (self.peer, {"integrate": ["merge"]}), (self.peer, {"error": "disk full"})]:
            with self.subTest(change=change), patch.dict(team, change):
                self.assertTrue(loop.hold_needed("t1"))
        loop.blocked.add("t2-coder")
        loop.blocked_info["t2-coder"] = {"kind": "approval"}
        loop._reconcile_deferred_checkpoint()
        self.assertIsNotNone(loop.st["checkpoint"])

    def test_merge_dependency_survives_task_card_until_review(self):
        loop = self.loop
        self.lead.update(integrate=["t2"], phase="coder")
        self.assertIn("integrate Team 2", loop.coder_card("t1", 2, fresh=False))
        self.assertTrue(loop._global_deferral_blocked())
        self.lead["phase"] = "review"
        loop.phase_review("t1")
        self.assertIsNotNone(loop.st["checkpoint"])
        self.assertFalse(self.lead["integrate"])

    def test_standing_order_preempts_local_planner_on_completed_step(self):
        self.lead.update(coder_status="DIRECTIVE_DONE")

        def on_event(event):
            if event == "step_done":
                self.loop.request_checkpoint("standing order")

        self.loop.fire_event.side_effect = on_event
        with patch.object(self.loop, "local_replan_team") as replan:
            self.loop.phase_review("t1")
            replan.assert_not_called()
        self.assertEqual(self.loop.st["checkpoint"]["reason"], "standing order")

    def test_only_explicit_team_question_allows_independent_work(self):
        loop = self.loop
        loop.blocked.clear()
        loop.blocked_info.clear()
        self.peer["phase_started"] = time.time()
        loop.phase_review("t1")
        agent = loop.agent_of("t2", "coder")
        report = loop.p.root / "question.md"

        def check_question(*args, **kwargs):
            q = loop.st["pending"][0]
            loop._reconcile_deferred_checkpoint()
            self.assertEqual(loop.hold_needed("t1"), expect_hold)
            self.assertNotIn("QUESTION_SCOPE", q["question"])
            loop.replies[q["id"]].put("answer")

        with patch("sloop.loop.rewrite_request_plain", return_value={}), patch.object(loop, "alert"), \
             patch.object(loop, "say_convo", side_effect=check_question):
            for scope, expect_hold in [("QUESTION_SCOPE: TEAM\n", False), ("", True)]:
                report.write_text("## Question for the human\nMay I proceed?\n" + scope
                                  + "STATUS: NEEDS_HUMAN: decision\n")
                loop.wait_for_human(agent, "decision", report, "STATUS")
        self.assertIsNotNone(loop.st.get("checkpoint"))

    def test_original_steps_drain_even_when_extra_step_is_slow_after_restart(self):
        loop = self.loop
        loop.phase_review("t1")
        self.lead.update(step=4, phase="coder", phase_started=time.time() - 600)
        loop.st["deferred_checkpoint"]["extra_steps"]["t1"] = 1
        self.peer.update(step=None, independent_continuation=True)
        loop.save()
        restored = Loop(loop.p, json.loads(loop.p.state.read_text()), loop.args)
        self.assertTrue(restored.hold_needed("t2"))
        with patch.object(restored, "check_disk_guard", return_value=False), \
             patch.object(restored, "marker_turn") as turn:
            restored.phase_coder("t2")
            turn.assert_not_called()
        restored._reconcile_deferred_checkpoint()
        self.assertIsNone(restored.st["deferred_checkpoint"])
        self.assertIn("scheduled", restored.st["checkpoint"]["reason"])
        self.assertEqual(restored.team("t1")["step"], 4)
        self.assertFalse(restored.hold_needed("t1"))

    def _planner(self, agent, card, make_card, out, *args):
        self.assertIn("CONTINUATION: INDEPENDENT", make_card(False))
        directive = out.with_suffix(".directive.md")
        directive.write_text("## Workstream: next\n### Milestone\nM1\n### Guidance\nCONTINUATION: INDEPENDENT\n")
        return "CONTINUE", "", False

    def test_finished_on_schedule_replans_and_keeps_original_checkpoint_due(self):
        loop = self.loop
        self.lead.update(coder_status="DIRECTIVE_DONE", independent_continuation=False)
        with patch.object(loop, "marker_turn", side_effect=self._planner):
            loop.phase_review("t1")
        self.assertEqual(self.lead["workstream"], "next")
        self.assertEqual(self.lead["local_replans_since_cp"], 1)
        self.assertEqual(self.lead["cp_steps"], [2])
        self.assertFalse(loop.hold_needed("t1"))
        dc = loop.st["deferred_checkpoint"]
        self.assertEqual(dc["in_flight"], {"t2": 3})
        self.assertIn("scheduled", dc["reason"])
        with patch.object(loop, "marker_turn", return_value=("STEP_DONE", "", False)):
            loop.phase_coder("t1")
            loop.phase_review("t1")
            loop.phase_coder("t1")
        self.assertEqual(dc["extra_steps"], {"t1": 2})
        loop._reconcile_deferred_checkpoint()
        self.assertIsNotNone(loop.st["checkpoint"])

    def test_peer_finishing_during_planning_cancels_local_assignment(self):
        self.lead.update(coder_status="DIRECTIVE_DONE")

        def finish_peer(*args):
            result = self._planner(*args)
            self.peer.update(step=None)
            return result

        with patch.object(self.loop, "marker_turn", side_effect=finish_peer):
            self.loop.phase_review("t1")
        self.assertEqual(self.lead["workstream"], "ws1")
        self.assertIsNotNone(self.loop.st["checkpoint"])

    def test_merely_long_turn_does_not_trigger_deferral_continuation(self):
        loop = self.loop
        loop.blocked.clear()
        loop.blocked_info.clear()
        # Peer is 10 minutes into a normal coder turn (no error, question, or terminal prompt)
        self.peer.update(step=3, phase="coder", phase_started=time.time() - 600)
        loop.phase_review("t1")
        dc = loop.st.get("deferred_checkpoint")
        self.assertIsInstance(dc, dict)
        self.assertFalse(dc["stalled"])
        self.assertTrue(loop.hold_needed("t1"))
        # Once the peer finishes step 3, checkpoint promotes immediately
        self.peer["step"] = None
        loop._reconcile_deferred_checkpoint()
        self.assertIsNone(loop.st.get("deferred_checkpoint"))
        self.assertIsNotNone(loop.st.get("checkpoint"))

    def test_health_trigger_wins_even_when_both_routine_triggers_fire(self):
        self.lead.update(coder_status="DIRECTIVE_DONE")
        self.lead["health"]["no_commit_streak"] = cfg.TRIGGER_NO_COMMIT_STEPS
        with patch.object(self.loop, "local_replan_team") as replan:
            self.loop.phase_review("t1")
            replan.assert_not_called()
        self.assertIn("no new commits", self.loop.st["checkpoint"]["reason"])


class WaitObjectionWakeTests(unittest.TestCase):
    def test_waiting_objection_wakes_once_preserves_timeout_and_avoids_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            loop = _make_loop(repo, teams=1, every=5)
            t = loop.team("t1")
            loop.st["next_step"] = 2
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

    def test_invalid_wait_after_wake_retains_monitor_even_on_resumed_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            t = loop.team("t1")
            monitor = {"kind": "file", "target": "DONE", "log": "job.log", "since": time.time() - 100,
                       "step": 1, "handled_objections": ["bugs:abc"]}
            loop.st["next_step"] = 2

            def report(a, card, make_card, out, *args, **kw):
                self.assertTrue(kw["fail_closed"])
                self.assertEqual(kw["resume"], resume)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(line + "\nSTATUS: WAITING\n")
                return "WAITING", "", False

            with patch.object(loop, "check_disk_guard", return_value=False), patch.object(loop, "scan_record"), \
                 patch.object(cfg, "ALLOW_WAIT_COMMANDS", False), patch.object(loop, "marker_turn", side_effect=report), \
                 patch.object(loop, "followup") as retry:
                for resume, line in [(False, ""), (True, "WAIT_FOR: file"), (True, "WAIT_FOR: cmd disabled"),
                                     (True, "WAIT_FOR: file stale\nWAIT_FOR: invalid")]:
                    with self.subTest(line=line):
                        t.update(phase="coder", step=2 if resume else None, wait=monitor.copy(),
                                 wait_review_wake={"step": 1, "wait": monitor.copy(), "roles": ["bugs"]})
                        if resume:
                            (loop.step_dir("t1", 2) / "coder.task.md").write_text("original")
                        loop.phase_coder("t1")
                        self.assertEqual(t["coder_status"], "WAITING")
                        self.assertEqual(t["wait"], monitor)
                        self.assertEqual(json.loads(loop.p.state.read_text())["teams"]["t1"]["wait"], monitor)
                        retry.assert_called_once()
                        retry.reset_mock()

    def test_bad_status_cannot_drop_a_live_wait_or_execute_a_disabled_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            t = loop.team("t1")
            t["wait"] = {"kind": "cmd", "target": "disabled", "step": 1}
            with patch.object(cfg, "ALLOW_WAIT_COMMANDS", False), \
                 patch.object(loop, "check_disk_guard", return_value=False), \
                 patch.object(loop, "marker_turn", return_value=("STEP_DONE", "", True)):
                with self.assertRaisesRegex(RuntimeError, "valid coder report"):
                    loop.phase_coder("t1")
                with patch("sloop.loop.subprocess.run") as run:
                    with self.assertRaisesRegex(RuntimeError, "disabled"):
                        loop.wait_met(t["wait"], "t1")
                    run.assert_not_called()
                self.assertEqual(t["wait"]["target"], "disabled")

    def test_distinct_issues_and_reviewers_wake_again_but_repeats_do_not(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cfg, "WAKE_ON_WAIT_OBJECTION", True), \
             patch.object(cfg, "TRIGGER_SINGLE_REVIEWER_CHANGES", 10):
            loop = _make_loop(Path(tmp) / "repo", every=10)
            loop.team("t1")["wait"] = {"kind": "file", "target": "DONE", "step": 1, "since": time.time()}
            prefix = "Long description of a control " * 6
            cases = [
                ([prefix + "A", "Check input"], [], ["bugs"]),
                (["Check input", prefix + "A", prefix + "B"], [], ["bugs"]),
                ([prefix + "A", prefix + "B"], ["Check input"], ["science"]),
                (["check   INPUT", prefix + "B"], ["Check input"], []),
            ]
            for n, (bugs, science, expected) in enumerate(cases, 1):
                t = loop.team("t1")
                t.update(step=n, phase="review", coder_status="WAITING", wait_review_wake=None)
                d = loop.step_dir("t1", n)
                d.mkdir(parents=True, exist_ok=True)
                verdicts = []
                for role, items in [("bugs", bugs), ("science", science)]:
                    verdict = "CHANGES" if items else "OK"
                    verdicts.append((verdict, "", False))
                    (d / f"review-{role}.md").write_text(
                        "## MUST FIX\n- " + "\n- ".join(items) + f"\n## For the human\nStep {n}\nVERDICT: {verdict}\n")
                with patch.object(loop, "parallel", return_value=verdicts), patch.object(loop, "step_feed"), \
                     patch.object(loop, "scan_record"), patch.object(loop, "fire_event"):
                    loop.phase_review("t1")
                self.assertEqual((t.get("wait_review_wake") or {}).get("roles", []), expected)
                if n == 1:  # Upgrade a monitor recorded by the previous coordinator.
                    t["wait"].pop("handled_objections")
                    loop.save()
                loop = Loop(loop.p, json.loads(loop.p.state.read_text()), loop.args)
            self.assertEqual(loop.team("t1")["phase"], "wait")
            self.assertEqual(len(loop.team("t1")["wait"]["handled_objections"]), 4)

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

    def test_woken_coder_dropping_unfinished_wait_gets_followup_and_review_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            t = loop.team("t1")
            orig_since = time.time() - 300
            monitor = {"kind": "file", "target": "runs/exp1/DONE", "log": "runs/exp1/run.log",
                       "since": orig_since, "step": 1, "objection_woken": True}

            # Case A: coder accidentally outputs STEP_DONE while job still running -> followup restores WAITING + orig_since
            loop.st["next_step"] = 2
            t.update(phase="coder", step=None, wait=dict(monitor),
                     wait_review_wake={"step": 1, "roles": ["bugs"], "wait": dict(monitor)})

            def fake_turn_drop(a, card, make_card, out, *args, **kw):
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("## For the human\nChecked.\n\nSTATUS: STEP_DONE\n")
                return "STEP_DONE", "", False

            def fake_followup_restore(a, msg):
                out = loop.step_dir("t1", 2) / "coder.md"
                out.write_text("## For the human\nStill running.\n\nWAIT_FOR: file runs/exp1/DONE\nSTATUS: WAITING\n")

            with patch.object(loop, "check_disk_guard", return_value=False), patch.object(loop, "scan_record"), \
                 patch.object(loop, "marker_turn", side_effect=fake_turn_drop), \
                 patch.object(loop, "followup", side_effect=fake_followup_restore) as fu:
                loop.phase_coder("t1")
            fu.assert_called_once()
            self.assertEqual(t["coder_status"], "WAITING")
            self.assertEqual(t["wait"]["since"], orig_since)
            self.assertIsNone(t.get("wait_dropped"))

            # Case B: coder confirms cancellation and keeps STEP_DONE -> reviewers warned via review_card
            loop.st["next_step"] = 3
            t.update(phase="coder", step=None, wait=dict(monitor),
                     wait_review_wake={"step": 1, "roles": ["science"], "wait": dict(monitor)})

            with patch.object(loop, "check_disk_guard", return_value=False), patch.object(loop, "scan_record"), \
                 patch.object(loop, "marker_turn", side_effect=fake_turn_drop), \
                 patch.object(loop, "followup") as fu:
                loop.phase_coder("t1")
            fu.assert_called_once()
            self.assertEqual(t["coder_status"], "STEP_DONE")
            self.assertIsNone(t["wait"])
            self.assertEqual(t["wait_dropped"]["target"], "runs/exp1/DONE")
            rcard = loop.review_card("t1", "bugs", 3, fresh=False)
            self.assertIn("Unfinished background job monitor dropped", rcard)
            self.assertIn("runs/exp1/DONE", rcard)

    def test_handoff_nudge_respects_deferred_ceiling(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            a = loop.agent_of("t1", "coder")
            a.kind = "claude"
            ast = loop.st["agents"][a.id]
            with patch.object(cfg, "CODER_COMPACT_TURNS", 8), patch.object(cfg, "CODER_RESET_TURNS", 16), \
                 patch.object(cfg, "RESET_AT_CHECKPOINT", False):
                # Healthy compaction -> eff_reset is 32, so turn 15 must NOT fire the nudge
                ast.update(turns=15, turns_since_reset=15, turns_since_compact=2, compact_status="ok")
                self.assertNotIn("Context reset is approaching", loop.coder_card("t1", 2, fresh=False))
                # Turn 30 (2 turns before 32 ceiling) DOES fire the nudge
                ast["turns_since_reset"] = 30
                self.assertIn("Context reset is approaching", loop.coder_card("t1", 2, fresh=False))
                # Failed compaction -> eff_reset drops to 16, so turn 14 DOES fire the nudge
                ast.update(turns_since_reset=14, compact_status="failed")
                self.assertIn("Context reset is approaching", loop.coder_card("t1", 2, fresh=False))


class SwarmAuthTests(unittest.TestCase):
    def test_eval_swarm_approval_phrases_and_options(self):
        from sloop.swarm import eval_swarm_approval

        q = "Option A: Run a 3-explorer swarm on X.\nOption B: Continue single-coder."
        for yes in ["A", "Option A", "1", "Option A: Run a 3-explorer swarm on X."]:
            self.assertEqual(eval_swarm_approval(yes, question=q), "grant")
        for no in ["B", "Avoid option A", "Explain A", "Don't swarm", "Go with your recommendation",
                   "Run a 3-explorer swarm on X?", "Yes", "Why option A?", "A: not yet"]:
            self.assertNotEqual(eval_swarm_approval(no, question=q), "grant")
        self.assertEqual(eval_swarm_approval("Run a 3-explorer swarm on X"), "grant")

    def test_charter_respects_approved_ceiling(self):
        from sloop.swarm import charter_heavy_limit
        for requested in (None, 0, 1, 3):
            self.assertEqual(charter_heavy_limit(1, requested), 1)
        self.assertEqual(charter_heavy_limit(3, 2), 2)
        self.assertEqual(charter_heavy_limit(0, 2), 2)

    def test_scoped_swarm_authorization(self):
        from sloop.swarm import queue_authorized_swarm
        import json
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo", teams=2)
            loop.add_note("Run a 3-explorer swarm on X", by="you")
            self.assertEqual(loop.swarm_auth_remaining(), 0)
            cp = {"id": 0, "swarm_authorized": True}
            body = "### Swarm\n- Explorers: 3\n- Goal: X"
            def queue(tid="t1", b=body):
                return queue_authorized_swarm(loop, tid, "ws", b, cp=cp)
            self.assertFalse(queue())
            loop.grant_swarm_auth("direct_planner", "run a 3-explorer swarm on X")
            self.assertFalse(queue("t2") or queue(b=body.replace("X", "Y")))
            self.assertTrue(queue())
            loop.st = json.loads(loop.p.state.read_text())
            self.assertFalse(queue("t2"))
            loop.team("t1")["directive"] = "D002"
            self.assertFalse(loop.dispatch_swarm("t1"))
            self.assertFalse(queue())

    def test_direct_planner_auth_boundaries(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            act = {"do": "swarm", "team": "t1", "goal": "Solve M2", "explorers": 3}
            loop.apply_actions([act])
            self.assertFalse(loop.team("t1").get("pending_swarm"))
            loop.grant_swarm_auth("direct_planner", "run a 3-explorer swarm on Solve M2")
            done = loop.apply_actions([act, act])
            self.assertEqual(sum("queued a 3-explorer swarm on Team 1" in d for d in done), 1)
            self.assertEqual(loop.swarm_auth_remaining(), 0)
            self.assertIsNotNone(loop.team("t1").get("pending_swarm"))
            # Planner's retired `note` action must not modify NOTES.md
            loop.add_note("Keep development data separate", by="you")
            before_notes = loop.p.notes.read_text() if loop.p.notes.exists() else ""
            done_note = loop.apply_actions([{"do": "note", "text": "Never use split B"}])
            self.assertTrue(any("retired" in d for d in done_note))
            self.assertEqual(loop.p.notes.read_text(), before_notes)
            self.assertNotIn("Never use split B", loop.p.notes.read_text())
            loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "stage": "planner"}
            pcard = loop.planner_card(1, fresh=False)
            self.assertIn("INSTRUCTIONS.md", pcard)
            self.assertNotIn("Revisit existing entries", pcard)
            mcard = loop.message_card(
                loop.agents["planner"], "m0001", "From now on, never use split B",
                loop.p.root / "inbox" / "m1.reply.md", loop.p.root / "inbox" / "m1.actions.json", False
            )
            self.assertIn("INSTRUCTIONS.md", mcard)
            self.assertNotIn('"do": "note"', mcard)

            loop.clear_swarm_auth(tid="t1")
            self.assertIsNone(loop.team("t1").get("pending_swarm"))

    def test_status_needs_human_counts_all_actionable_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            loop = _make_loop(Path(tmp) / "repo")
            self.assertEqual(loop.status()["needs_human"], 0)
            # 1) Open question
            loop.st["pending"].append({"id": "q1", "agent": "planner", "reason": "fork", "question": "A or B?"})
            self.assertEqual(loop.status()["needs_human"], 1)
            # 2) Review error
            loop.st["review_errors"].append({"id": "re1", "agent": "t1-bugs"})
            self.assertEqual(loop.status()["needs_human"], 2)
            # 3) Blocked terminal prompt
            loop.blocked.add("t1-coder")
            self.assertEqual(loop.status()["needs_human"], 3)
            # 4) Pending milestone proposal (approved/rejected proposals must not count)
            loop.st["proposals"] = [
                {"id": "mp1", "status": "pending"},
                {"id": "mp2", "status": "approved"},
            ]
            self.assertEqual(loop.status()["needs_human"], 4)
            # 5) Fired unacknowledged standing order (acked orders must not count)
            loop.st["orders"] = [
                {"id": "O1", "active": False, "when": "done", "then": "pause", "fired": {"t": 1}, "acked": False},
                {"id": "O2", "active": False, "when": "old", "then": "notify", "fired": {"t": 1}, "acked": True},
            ]
            self.assertEqual(loop.status()["needs_human"], 5)
            # 6) Team error + 7) Refactor error
            loop.team("t1")["error"] = "git conflict"
            loop.st["code_cleanup"] = {"status": "running", "error": "baseline failed"}
            self.assertEqual(loop.status()["needs_human"], 7)
            # Clearing everything brings needs_human back to 0
            loop.st["pending"].clear()
            loop.st["review_errors"].clear()
            loop.blocked.clear()
            loop.st["proposals"][0]["status"] = "approved"
            loop.st["orders"][0]["acked"] = True
            loop.team("t1")["error"] = None
            loop.st["code_cleanup"] = None
            self.assertEqual(loop.status()["needs_human"], 0)


if __name__ == "__main__":
    unittest.main()
