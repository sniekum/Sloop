"""Offline coverage for research modes across planning, work, review and the record."""
import json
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
from sloop.record import directive_mode, registration_file_hash, registration_valid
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

    def test_kinds(self):
        from sloop.record import directive_fields, plan_kind
        self.assertEqual(plan_kind("```\n### Kind: build\n```"), "")
        self.assertEqual(plan_kind("### Mode: confirmation"), "test")
        self.assertEqual(plan_kind("### Kind\nSCOUT"), "scout")
        for body in ("### Kind: miss", "### Kind: scout\n### Kind: scout", "### Kind\nbuild\ntest",
                     "### Mode: confirmation\n### Kind: build", "### Kind: scout\n### Mode: confirmation"):
            with self.assertRaises(ValueError):
                directive_fields(body)
        self.checkpoint(1)
        self.p.plan.write_text("## Workstream: ws1\n### Kind: build\n### Why\nMeasure costs")
        self.loop.cp_apply(1)
        self.assertIn("### Kind\nbuild", (self.loop.loop_dir("t1") / "DIRECTIVE.md").read_text())
        self.assertIn("Activity kind: build", self.loop.coder_card("t1", 1, False))
        self.assertNotIn("PROGRESS:", self.loop.review_card("t1", "science", 1, False))
        self.assertIn("Quick independent", self.loop.review_card("t1", "science", 1, False))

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

        def broken(*args, **kwargs):
            self.p.plan.write_text(original + "\n### Mode\nbogus")
            return "CONTINUE", "", False

        with patch.object(loop, "marker_turn", side_effect=broken), patch.object(loop, "followup") as retry:
            from sloop.prompts import NoAskBlocked
            with self.assertRaises(NoAskBlocked):
                loop.cp_planner(3)
            self.assertEqual(retry.call_count, 1)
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
                self.assertFalse(loop.local_replan_team("t1"))
        self.assertEqual(self.team.pop("mode"), "exploration")
        (self.p.root / "DIRECTIVE.md").write_text("### Mode\nconfirmation\n")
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
                                                 mode="exploration", directive_kind="scout", directive="D001"))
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
        self.assertEqual(jsonl_dicts(self.p.results)[0]["directive_kind"], "scout")
        self.assertEqual(jsonl_dicts(self.p.results)[0]["run"], loop.st["run_id"])
        self.assertIn("late recorded as exploration", loop.review_card("t1", "science", 3, False))
        loop.phase_review("t1")
        step = [e for e in jsonl_dicts(self.p.feed) if e["kind"] == "step"][-1]
        self.assertEqual(step["directive_kind"], "scout")
        self.assertEqual((step["mode"], step["launch_step"], step["directive"]), ("exploration", 2, "D001"))
        self.assertIsNotNone(loop.st["checkpoint"])

    def test_steering_while_waiting_is_reviewed_once_before_replan(self):
        loop, team = self.loop, self.team
        old = ("### Milestone\nM1\n### Kind\nscout\n### Objective\nCompare two dyes.\n"
               "### Constraints\nUse bench A.\n### Stop\nEnd after 3 trials.")
        directive = self.p.directives / "D001-t1.md"
        directive.write_text("# Directive D001 · workstream `ws1`\n_From the planner's plan P001._\n\n"
                             + old + "\n## Other workstreams running in parallel\n- outdated peers\n")
        (self.p.root / "DIRECTIVE.md").write_text(directive.read_text())
        team.update(phase="wait", directive_kind="scout", wait=dict(
            kind="file", target="done", step=2, since=time.time(), mode="exploration",
            directive_kind="scout", directive="D001", registrations={"protocol.md":"first"}))
        self.checkpoint(1)
        self.p.plan.write_text("## Workstream: ws1\n" + old.replace("M1", "M2").replace("two dyes", "new dyes"))
        loop.cp_apply(1)
        self.assertIn("new dyes", loop.status()["teams"][0]["replan_after_wait"])
        self.assertEqual(team["milestone"], "M1")
        self.assertEqual((self.p.root / "DIRECTIVE.md").read_text(), directive.read_text())
        state = H.load_json(self.p.state, {})
        resumed = Loop(self.p, state, loop.args)
        self.addCleanup(resumed.pool.shutdown)
        team = resumed.team("t1")
        (loop.repo / "done").touch()
        resumed.phase_wait("t1")
        resumed.st["next_step"] = 3
        def collect(a, card, make, out, *args, **kwargs):
            self.assertIn("two dyes", make(False))
            self.assertIn("two dyes", make(True))
            self.assertEqual(team["origin_registrations"], {"protocol.md":"first"})
            self.p.results.write_text('{"team":"t1","step":2,"id":"returned","mode":"confirmation"}\n')
            return "STEP_DONE", "", False
        with patch.object(resumed, "marker_turn", side_effect=collect) as turn, \
                patch.object(resumed, "parallel", return_value=[("OK", "", False)] * 2), \
                patch.object(resumed, "fire_event", side_effect=RuntimeError("stop at phase boundary")):
            resumed.phase_coder("t1")
            for role in ("bugs", "science"):
                self.assertIn("two dyes", resumed.review_card("t1", role, 3, False))
            with self.assertRaisesRegex(RuntimeError, "phase boundary"):
                resumed.phase_review("t1")
            resumed.phase_coder("t1")
            self.assertEqual(turn.call_count, 1)
        state = H.load_json(self.p.state, {})
        self.assertIn("new dyes", state["checkpoint"]["after_wait"]["t1"])
        self.assertIn("new dyes", resumed.planner_card(state["checkpoint"]["id"], False))
        self.assertEqual(jsonl_dicts(self.p.results)[0]["mode"], "exploration")
        step = jsonl_dicts(self.p.feed)[-1]
        self.assertEqual((step["milestone"], step["directive"], step["results"]), ("M1", "D001", ["returned"]))

    def test_wait_comparison_ignores_only_presentation_and_generated_context(self):
        from sloop.record import directive_changes
        launch = ("# Directive D001 · workstream `x`\n_Local replan while other teams continue running._\n"
                  "### Kind\ntest\n### Milestone\nM1\n### Objective\nCompare A to B\n### Stop\nThree samples\n"
                  "### Constraints\nNo GPUs\n## Other workstreams running in parallel\n- team A")
        same = ("### Objective\n**Compare A**\n to B\n\n### Kind\ntest\n### Milestone\nM1\n"
                "### Mode\nexploration\n### Stop\nThree samples\n### Constraints\nNo GPUs")
        self.assertEqual(directive_changes(launch, same), [])
        for old, new, key in (("M1","M2","milestone"), ("No GPUs","One GPU","constraints"),
                              ("Three","Two","stop"), ("A**","C**","objective"), ("test","build","kind"),
                              ("exploration","confirmation","mode")):
            self.assertEqual(directive_changes(launch, same.replace(old, new)), [key])
        team = self.team
        team.update(phase="wait", directive_kind="test", wait=dict(mode="exploration", directive_kind="test", step=1,
                     target="done", kind="file", since=time.time(), directive="D001"))
        (self.p.root / "DIRECTIVE.md").write_text(launch)
        self.checkpoint(1)
        self.p.plan.write_text("## Workstream: ws1\n" + same)
        self.loop.cp_apply(1)
        self.assertFalse(team.get("replan_after_wait"))
        # A later, explicit return to the original job also supersedes an intervening replacement.
        self.checkpoint(2)
        self.p.plan.write_text("## Workstream: ws1\n" + same.replace("A**", "C**"))
        self.loop.cp_apply(2)
        self.assertIn("objective", team["replan_after_wait"])
        self.assertIn("Compare C to B", team["replan_after_wait"])
        self.checkpoint(3)
        self.loop.st["checkpoint"]["keep_assignments"] = True
        self.loop.cp_apply(3)
        self.assertIn("objective", team["replan_after_wait"])
        self.checkpoint(4)
        self.p.plan.write_text("## Workstream: ws1\n" + same)
        self.loop.cp_apply(4)
        self.assertFalse(team.get("replan_after_wait"))
        self.assertEqual(team["wait"]["step"], 1)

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
        import json
        loop, p = self.loop, self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Transfer\n- Status: active\n- Done when: [confirmation] Transfer works\n")
        loop.write_protocol()
        self.assertIn("Held-out claims require confirmation", p.protocol.read_text())
        p.results.write_text('{"id":"a","mode":"exploration","hypothesis":"h","expected":"e"}\n'
                             '{"id":"b","mode":"confirmation","registration":"p","hypothesis":"h","expected":"e"}\n')
        self.assertEqual([e["preregistered"] for e in H.experiments_view(loop.repo)], [False, False])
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
        self.assertTrue(change("planner", done, "d"))
        review = {"do": "CLAIM_STATUS", "claim": "c1", "status": "supported", "why": "verified external record",
                  "external_registration_ids": ["b"]}
        self.assertFalse(change("science", "```record\n" + json.dumps([review]) + "\n```", "s3"))
        saved = p.results.read_text()
        p.results.write_text(saved + '{"id":"b","mode":"confirmation"}\n')
        self.assertTrue(change("planner", done, "d"))
        p.results.write_text(saved)
        self.assertFalse(change("planner", done, "d"))
        loop.apply_record(1)
        self.assertEqual(loop.milestones()[0]["status"], "done")
        for label in ("[exploration]", "[confirmation]"):
            self.assertIn(label, p.claims_md.read_text())

    def test_file_first_seen_at_wait_is_not_a_prospective_registration(self):
        from sloop.loop_record import _result_confirmations
        loop, p = self.loop, self.p
        self.team.update(mode="confirmation", phase="coder")
        (p.directives / "D001-t1.md").write_text("### Objective\nCompare rules.\n")
        def launch(a, card, make, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            (loop.repo / "reg.md").write_text("File created during the launch turn.")
            out.write_text("REGISTRATION: reg.md\nWAIT_FOR: file done\nSTATUS: WAITING\n")
            return "WAITING", "", False
        with patch.object(loop, "marker_turn", side_effect=launch):
            loop.phase_coder("t1")
        self.team.update(phase="wait", step=None)
        (loop.repo / "done").touch()
        loop.phase_wait("t1")
        def finish(a, card, make, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("Done.\nSTATUS: STEP_DONE\n")
            p.results.write_text(json.dumps(dict(id="late", team="t1", step=1, mode="confirmation",
                hypothesis="H", expected="A", registration="reg.md", registration_verified="prospective_dispatch")))
            return "STEP_DONE", "", False
        with patch.object(loop, "marker_turn", side_effect=finish):
            loop.phase_coder("t1")
        row, = jsonl_dicts(p.results)
        self.assertFalse(_result_confirmations(p.results, loop.repo))
        self.assertEqual(row["registration_verified"], "launch_turn_only")
        self.assertIn("timing", " ".join(self.team["mode_warnings"]))
        self.assertEqual(H.experiments_view(loop.repo)[0]["registration_state"], "unverified")

    def test_wake_cannot_hide_a_rewritten_prior_prediction(self):
        loop, p = self.loop, self.p
        file = loop.repo / "reg.md"
        file.write_text("Original prediction")
        _, first = registration_file_hash(loop.repo, file.name)
        self.team.update(mode="confirmation", step_mode="confirmation", step=5, launch_step=3,
                         directive_registrations={"reg.md":dict(directive="D001", step=2, sha256=first)})
        file.write_text("A matching hash at the end of launch is too late.")
        _, second = registration_file_hash(loop.repo, file.name)
        self.team["origin_registrations"] = {"reg.md":second}
        self.assertFalse(loop._capture_registrations("t1", "See `reg.md` for context."))
        p.results.write_text(json.dumps(dict(id="changed", team="t1", step=3, mode="confirmation",
            hypothesis="H", expected="A", registration="reg.md")))
        loop.collect_results("t1")
        row, = jsonl_dicts(p.results)
        self.assertEqual(row["registration_verified"], "post_launch_modified")
        self.assertEqual(H.experiments_view(loop.repo)[0]["registration_state"], "changed")
        self.assertFalse(registration_valid(row, loop.repo))

    def test_confirmation_registration_provenance_and_replication_integrity(self):
        import json
        loop, p = self.loop, self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Held-out\n- Status: active\n- Done when: [confirmation] Pass held-out\n")
        # 1) Nonexistent registration file + corrects_id correction earns neither pre-registered nor replicated, and blocks closure.
        p.results.write_text(
            json.dumps({"id": "c-orig", "mode": "confirmation", "registration": "protocol/missing.json",
                        "hypothesis": "h", "expected": "e", "metrics": {"acc": 0.9}}) + "\n"
            + json.dumps({"id": "c-fix", "mode": "confirmation", "corrects_id": "c-orig",
                          "registration": "protocol/missing.json", "hypothesis": "h", "expected": "e",
                          "metrics": {"acc": 0.91}}) + "\n"
        )
        exps = {e["id"]: e for e in H.experiments_view(loop.repo)}
        self.assertFalse(exps["c-orig"]["preregistered"])
        self.assertEqual(exps["c-orig"]["superseded_by"], "c-fix")
        self.assertTrue(exps["c-fix"]["is_correction"])
        claim = {
            "id": "cl1", "milestone": "M1", "status": "supported",
            "evidence": [{"kind": "result", "ref": "c-orig", "mode": "confirmation", "t": 1},
                         {"kind": "result", "ref": "c-fix", "mode": "confirmation", "t": 2}],
            "history": [{"status": "proposed", "by": "t1-coder", "t": 1},
                        {"status": "supported", "by": "t1-science", "role": "science", "t": 3}],
        }
        res_map = {r["id"]: r for r in jsonl_dicts(p.results)}
        badges = H.claim_badges(claim, res_map, repo=loop.repo)
        self.assertNotIn("pre-registered", badges)
        self.assertNotIn("replicated", badges)
        self.assertIn("independently reviewed", badges)
        self.assertIsNotNone(loop.milestone_done_problem("M1", loop.milestones(), {"M1": {"[confirmation] Pass held-out": "met"}}, {"cl1": claim}))

        # 2) Pre-launch captured registration passes across WAITING + restart + non-Git repo; post-launch tamper fails.
        reg_file = loop.repo / "protocol" / "reg-1.json"
        reg_file.parent.mkdir(parents=True, exist_ok=True)
        reg_file.write_text('{"hypothesis": "h", "threshold": 0.9}\n')
        self.team.update(mode="confirmation", directive="D001", phase="coder", step=None)
        (p.directives / "D001-t1.md").write_text(
            "### Hypotheses & test\nH1 vs H2\n### Constraints\nREGISTRATION: protocol/reg-1.json\n")
        loop.st["next_step"] = 1
        def launch_coder(a, card, make, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("REGISTRATION: protocol/reg-1.json\nWAIT_FOR: file done.flag\nSTATUS: WAITING\n")
            return "WAITING", "", False
        with patch.object(loop, "marker_turn", side_effect=launch_coder):
            loop.phase_coder("t1")
        self.assertIn("protocol/reg-1.json", self.team["wait"]["registrations"])
        self.assertEqual(self.team["wait"]["assignment"]["excerpt"], "H1 vs H2")
        # A different directive is already available when the controller restarts.
        (p.directives / "D002-t1.md").write_text("### Hypotheses & test\nH3 vs H4")
        self.team.update(step=None, phase="wait", directive="D002")
        loop.save()
        restored = Loop(p, H.load_json(p.state, {}), loop.args)
        (loop.repo / "done.flag").touch()
        restored.phase_wait("t1")
        def finish_coder(a, card, make, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("Collected result.\nSTATUS: STEP_DONE\n")
            with p.results.open("a") as f:
                f.write(json.dumps({"id": "c-good", "team": "t1", "step": 2, "mode": "confirmation",
                                    "registration": "protocol/reg-1.json", "hypothesis": "h", "expected": "e",
                                    "metrics": {"acc": 0.93}}) + "\n")
            return "STEP_DONE", "", False
        with patch.object(restored, "marker_turn", side_effect=finish_coder), \
             patch.object(restored, "check_disk_guard", return_value=False):
            restored.phase_coder("t1")
        self.assertEqual(restored.team("t1")["assignment"]["excerpt"], "H1 vs H2")
        self.assertEqual(restored.team("t1")["assignment"]["directive"], "D001")
        restored.team("t1")["directive"] = "D001"  # same-directive second seed below
        good_row = [r for r in jsonl_dicts(p.results) if r["id"] == "c-good"][0]
        self.assertEqual(good_row["registration_verified"], "prospective_dispatch")
        # Independent second seed in the same directive earns prospective_prior_step + replicated.
        restored.team("t1").update(step=None, phase="coder")
        def seed2_coder(a, card, make, out, *args, **kwargs):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("Second seed.\nSTATUS: STEP_DONE\n")
            with p.results.open("a") as f:
                f.write(json.dumps({"id": "c-good-s2", "team": "t1", "step": 3, "mode": "confirmation",
                                    "registration": "protocol/reg-1.json", "hypothesis": "h", "expected": "e",
                                    "seed": 2, "metrics": {"acc": 0.92}}) + "\n")
            return "STEP_DONE", "", False
        with patch.object(restored, "marker_turn", side_effect=seed2_coder), \
             patch.object(restored, "check_disk_guard", return_value=False):
            restored.phase_coder("t1")
        s2_row = [r for r in jsonl_dicts(p.results) if r["id"] == "c-good-s2"][0]
        self.assertEqual(s2_row["registration_verified"], "prospective_prior_step")
        res_map2 = {r["id"]: r for r in jsonl_dicts(p.results)}
        claim2 = {
            "id": "cl2", "milestone": "M1", "status": "supported",
            "evidence": [{"kind": "result", "ref": "c-good", "mode": "confirmation", "t": 1},
                         {"kind": "result", "ref": "c-good-s2", "mode": "confirmation", "t": 2}],
            "history": [{"status": "proposed", "by": "t1-coder", "t": 1},
                        {"status": "supported", "by": "t1-science", "role": "science", "t": 3}],
        }
        self.assertNotIn("replicated", H.claim_badges(claim2, res_map2, repo=loop.repo))
        claim2["history"][-1]["replication_ids"] = ["c-good", "c-good-s2"]
        self.assertEqual(set(H.claim_badges(claim2, res_map2, repo=loop.repo)),
                         {"pre-registered", "independently reviewed", "replicated"})
        self.assertIsNone(loop.milestone_done_problem("M1", loop.milestones(), {"M1": {"[confirmation] Pass held-out": "met"}}, {"cl2": claim2}))
        # Tampering with the registration file after capture invalidates both badge and closure.
        reg_file.write_text('{"hypothesis": "changed after observation", "threshold": 0.5}\n')
        self.assertNotIn("pre-registered", H.claim_badges(claim2, res_map2, repo=loop.repo))
        self.assertIsNotNone(loop.milestone_done_problem("M1", loop.milestones(), {"M1": {"[confirmation] Pass held-out": "met"}}, {"cl2": claim2}))

    def test_protocol_comparison_can_be_used_as_written(self):
        from sloop.prompts import protocol_text
        from sloop.record import experiments_view
        coder = protocol_text(self.loop, "coder")
        rows = [json.loads(line) for line in coder.splitlines() if line.startswith('{"id":"example-')]
        self.assertEqual(len(rows), 2)
        self.assertEqual(sum(r["is_baseline"] for r in rows), 1)
        for name in ("comparison_group", "primary_metric", "metric_direction", "dataset", "split", "target", "budget"):
            self.assertTrue(rows[0][name])
            self.assertEqual(rows[0][name], rows[1][name])
        self.p.results.write_text("".join(json.dumps(dict(r, run="one")) + "\n" for r in rows))
        arms = experiments_view(self.p.repo)
        self.assertEqual(len({r["group_key"] for r in arms}), 1)
        self.assertTrue(arms[0]["group_key"].startswith("cg:"))
        self.assertEqual(sum(r["highest_observed"] for r in arms), 1)
        self.assertIn("REGISTRATION: protocol/reg-1.json", coder)
        self.assertIn("before launch", coder.lower())
        self.assertIn("Prediction: If", protocol_text(self.loop, "planner"))

    def test_role_protocols_and_autonomy_coherence(self):
        loop = self.loop
        self.checkpoint(1)
        loop.write_protocol()
        full = self.p.protocol.read_text()
        coder_p = (self.p.root / "PROTOCOL-coder.md").read_text()
        rev_p = (self.p.root / "PROTOCOL-reviewer.md").read_text()
        plan_p = (self.p.root / "PROTOCOL-planner.md").read_text()
        # Role-specific protocols substantially reduce coder/reviewer size vs full PROTOCOL.md
        self.assertLess(len(coder_p), len(full) * 0.65)
        self.assertLess(len(rev_p), len(full) * 0.70)
        self.assertIn("## CODER", coder_p)
        self.assertNotIn("## PLANNER", coder_p)
        self.assertNotIn("## BUG REVIEWER", coder_p)
        self.assertIn("## BUG REVIEWER", rev_p)
        self.assertIn("## SCIENCE REVIEWER", rev_p)
        self.assertNotIn("## CODER", rev_p)
        self.assertNotIn("## PLANNER", rev_p)
        self.assertIn("## PLANNER", plan_p)
        self.assertNotIn("## CODER", plan_p)
        # Fresh cards direct each role to its concise protocol with full reference pointer
        c_card = loop.coder_card("t1", 1, True)
        r_card = loop.review_card("t1", "science", 1, True)
        p_card = loop.planner_card(1, True)
        self.assertIn("PROTOCOL-coder.md", c_card)
        self.assertIn("PROTOCOL.md", c_card)
        self.assertIn("PROTOCOL-reviewer.md", r_card)
        self.assertIn("PROTOCOL.md", r_card)
        self.assertIn("PROTOCOL-planner.md", p_card)
        # AUTONOMY_MODE="standard" strips all high-autonomy contradictions across protocols & rules
        from sloop import config as cfg
        with patch.object(cfg, "AUTONOMY_MODE", "standard"):
            loop.refresh_rules()
            for p_txt in (self.p.protocol.read_text(),
                          (self.p.root / "PROTOCOL-coder.md").read_text(),
                          (self.p.root / "PROTOCOL-reviewer.md").read_text(),
                          (self.p.root / "PROTOCOL-planner.md").read_text()):
                self.assertIn("Autonomy mode: standard", p_txt)
                self.assertNotIn("Default to autonomous judgment", p_txt)
                self.assertNotIn("Act on your recommendation", p_txt)
            self.assertNotIn("High autonomy (act on your recommendation)", loop.planner_card(1, False))
            self.assertNotIn("rare — only for hard external blockers", loop.coder_card("t1", 1, False))

    def test_durable_hypothesis_ledger_and_selective_injection(self):
        import json
        loop, p = self.loop, self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("# Milestones\n\n## M1: Core\n- Status: active\n\n## M2: Later\n- Status: planned\n")
        self.team.update(workstream="ws1", milestone="M1")
        planner = loop.agents["planner"]
        report = (
            "## For the human\nOpened competing explanations.\n\n## Record\n"
            "HYPOTHESIS_SET: H1: M1: Spectral norm regularization fixes drift; Next test: Compare rank vs baseline\n"
            "HYPOTHESIS_SET: H2: M1: Drift comes from batch-norm statistics\n"
            "HYPOTHESIS_SET: H3: M2: Unrelated M2 idea\n"
            "HYPOTHESIS_SET: H4: M1: Heavy search tree helps\n"
            "```record\n"
            + json.dumps([
                {"do": "HYPOTHESIS_STATUS", "id": "H1", "status": "favored",
                 "prediction": "Spectral norm reduces drift < 0.05",
                 "observation": "Drift dropped to 0.03 while BN stayed at 0.14",
                 "interpretation": "Discriminating run separates H1 from H2",
                 "evidence_ids": ["exp-disc-1"]},
                {"do": "HYPOTHESIS_STATUS", "id": "H2", "status": "falsified",
                 "prediction": "Frozen BN removes drift", "observation": "Drift unchanged at 0.14",
                 "interpretation": "Contradicted by valid controlled ablation",
                 "evidence_ids": ["exp-disc-1"]},
                {"do": "HYPOTHESIS_STATUS", "id": "H3", "status": "inconclusive",
                 "interpretation": "Out-of-scope M2 run was noisy", "evidence_ids": []},
                {"do": "HYPOTHESIS_STATUS", "id": "H4", "status": "abandoned",
                 "interpretation": "Exceeded 4h compute budget without finishing", "evidence_ids": []},
            ]) + "\n```\nPLAN: CONTINUE\n"
        )
        out = p.cp(1) / "planner.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report)
        loop.scan_record(planner, out, {"checkpoint": 1})
        loop.apply_record(1)
        # Many-to-many results.jsonl link
        p.results.write_text(json.dumps({
            "id": "exp-disc-1", "team": "t1", "step": 2, "mode": "exploration",
            "hypothesis_ids": ["H1", "H2"], "metrics": {"drift": 0.03},
        }) + "\n")
        # Hypotheses survive notebook condensation & planner reset
        p.notebook.write_text("# Notebook\nCondensed summary without old hypotheses.\n")
        hyps = {h["id"]: h for h in H.hypotheses_view(loop.repo)}
        self.assertEqual(hyps["H1"]["status"], "favored")
        self.assertEqual(hyps["H2"]["status"], "falsified")
        self.assertEqual(hyps["H3"]["status"], "inconclusive")
        self.assertEqual(hyps["H4"]["status"], "abandoned")
        self.assertEqual([e["id"] for e in hyps["H1"]["experiments"]], ["exp-disc-1"])
        self.assertEqual([e["id"] for e in hyps["H2"]["experiments"]], ["exp-disc-1"])
        self.assertEqual(hyps["H2"]["latest_transition"]["observation"], "Drift unchanged at 0.14")
        # Selective injection: active H1 + in-scope ruled-out H2/H4 appear; out-of-scope closed H3 is excluded
        self.checkpoint(2)
        pcard = loop.planner_card(2, True)
        self.assertIn("H1", pcard)
        self.assertIn("H2", pcard)
        self.assertIn("H4", pcard)
        self.assertNotIn("H3", pcard)
        # Searchable via public search_project
        hits = H.search_project(loop.repo, "Spectral norm")["hits"]
        self.assertTrue(any(h["kind"] == "hypothesis" and h["target"] == "hyp:H1" for h in hits), hits)
        # Task/action-plan descriptions, oversized specs, and unfalsifiable hedges are rejected; concise falsifiable claims pass
        for bad_stmt, needle in (
            ("Test whether freezing normalization fixes drift", "falsifiable claim"),
            ("Run a 3-seed sweep of layer 8", "falsifiable claim"),
            ("We will evaluate approach B on split Z", "falsifiable claim"),
            ("Next step: compare weight decay vs BN", "falsifiable claim"),
            ("Proportional caps unlock 80% power—or identifies the exact minimum sample size required", "unfalsifiable"),
            ("A " + "detailed harness spec " * 15 + "clears all gates", "too long"),
        ):
            good, probs = H.parse_record_lines(f"HYPOTHESIS_SET: H9: M1: {bad_stmt}")
            self.assertFalse(good, bad_stmt)
            self.assertTrue(probs and needle in probs[0][1], (bad_stmt, probs))
        good_ok, probs_ok = H.parse_record_lines("HYPOTHESIS_SET: H9: M1: Freezing BN stats alone cuts drift below 0.05")
        self.assertEqual(len(good_ok), 1)
        self.assertFalse(probs_ok)

    def test_telemetry_guards_and_headless_exploration_reviews(self):
        import json
        from sloop import config as cfg, guards
        from sloop.loop_control import telemetry_summary
        loop, p = self.loop, self.p
        # Legacy run without telemetry.jsonl degrades cleanly (no fabricated wall/agent times)
        p.feed.write_text(
            json.dumps({"kind": "step", "run": loop.st["run_id"], "team": "t1", "step": 1, "verdicts": {"bugs": "OK", "science": "OK"}}) + "\n"
            + json.dumps({"kind": "step", "run": loop.st["run_id"], "team": "t1", "step": 2, "verdicts": {"bugs": "OK", "science": "CHANGES"}}) + "\n"
        )
        t0_legacy = telemetry_summary(loop.repo, run_id=loop.st["run_id"])
        self.assertFalse(t0_legacy["has_intervals"])
        self.assertIsNone(t0_legacy["wall_sec"])
        self.assertIsNone(t0_legacy["agent_sec"])
        self.assertEqual(t0_legacy["steps_total"], 2)
        self.assertEqual(t0_legacy["dual_ok_rate"], 0.5)
        # Overlapping parallel intervals merge cleanly for wall_sec while summing for agent_sec
        loop.record_interval("coding", 100.0, 160.0, team="t1", step=1, mode="exploration")
        loop.record_interval("coding", 120.0, 180.0, team="t2", step=2, mode="exploration")
        loop.record_interval("review", 180.0, 200.0, team="t1", step=1, mode="exploration", headless=True)
        tel = telemetry_summary(loop.repo, run_id=loop.st["run_id"])
        self.assertTrue(tel["has_intervals"])
        self.assertEqual(tel["wall_sec"], 100.0)   # [100, 200] merged
        self.assertEqual(tel["agent_sec"], 140.0)  # 60 + 60 + 20
        self.assertEqual(tel["phases"]["coding"], 120.0)
        self.assertEqual(tel["phases"]["review"], 20.0)
        self.assertEqual(tel["headless_reviews"], 1)
        # guards.json save/view warns prominently when sealed_paths is set with ISOLATE_LEAD_TEAM=False
        g_saved = guards.save(loop.repo, ["eval/score.py"], ["data/heldout"])
        self.assertEqual(g_saved["frozen_paths"], ["eval/score.py"])
        self.assertEqual(g_saved["sealed_paths"], ["data/heldout"])
        with patch.object(cfg, "ISOLATE_LEAD_TEAM", False):
            self.assertIn("ISOLATE_LEAD_TEAM", guards.view(loop.repo)["warning"])
        with patch.object(cfg, "ISOLATE_LEAD_TEAM", True):
            self.assertEqual(guards.view(loop.repo)["warning"], "")
        # HEADLESS_EXPLORATION_REVIEWS defaults False; when True applies ONLY to exploration steps (not confirmation)
        self.assertFalse(cfg.HEADLESS_EXPLORATION_REVIEWS)
        seen_headless = []
        def fake_review_turn(a, card, make_card, out, key, label, scope, step=None, checkpoint=None, force_headless=False):
            seen_headless.append((a.role, force_headless))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("PROGRESS: MEASUREMENT\nVERDICT: OK\n")
            return "OK", "", False
        with patch.object(cfg, "HEADLESS_EXPLORATION_REVIEWS", True), \
             patch.object(loop, "parallel", side_effect=lambda jobs: [fn(*a) for fn, *a in jobs]), \
             patch.object(loop, "review_turn", side_effect=fake_review_turn), \
             patch.object(loop, "resolve_human", side_effect=lambda a, c, o, k, v, d, df: (v, d)), \
             patch.object(loop, "scan_record"), \
             patch.object(loop, "step_feed", side_effect=lambda tid, n, v, **kw: {"kind": "step", "run": loop.st["run_id"], "team": tid, "step": n, "verdicts": v}):
            self.team.update(step=1, step_mode="exploration", mode="exploration", coder_status="STEP_DONE", wait=None)
            loop.phase_review("t1")
            self.team.update(step=2, step_mode="confirmation", mode="confirmation", coder_status="STEP_DONE", wait=None)
            loop.phase_review("t1")
        self.assertEqual(seen_headless[:2], [("bugs", True), ("science", True)])
        self.assertEqual(seen_headless[2:], [("bugs", False), ("science", False)])


if __name__ == "__main__":
    unittest.main()
