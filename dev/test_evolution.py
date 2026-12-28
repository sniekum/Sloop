"""Focused controller and evidence regressions using offline, disposable projects."""
import json
import unittest
from unittest.mock import patch

import test_memory as memory
from sloop.util import read_marker


class Evolution(unittest.TestCase):
    def setUp(self):
        self.fx = memory.SkillTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.loop, self.p = self.fx.loop, self.fx.p

    def test_final_marker(self):
        out = self.p.root / "report"
        for body in ["They said VERDICT: OK", "VERDICT: OK?\n", "VERDICT: OK\nmore",
                     "VERDICT: CHANGES\nVERDICT: OK", "VERDICT: OK: VERDICT: CHANGES",
                     "## MUST FIX\n- Bad baseline\nVERDICT: OK"]:
            out.write_text(body)
            self.assertIsNone(read_marker(out, "VERDICT"), body)
        out.write_text("## MUST FIX\nNone. Resolved.\n1. Explained\n**VERDICT: OK**\n")
        self.assertEqual(read_marker(out, "VERDICT"), ("OK", ""))
        out.write_text("WAIT_FOR: file done\nWAIT_LOG: log\n`STATUS: WAITING`")
        self.assertEqual(read_marker(out, "STATUS"), ("WAITING", ""))

    def test_watchpoint(self):
        loop, out = self.loop, self.p.root / "report"
        oid = loop.add_order(when="loss below target", then="pause")
        with patch.object(loop, "alert") as alert:
            for why in ("not yet", "YES: not met", "YES: maybe", "YES: ready\ncomment", "YES: ready?"):
                out.write_text(f"ORDER_MET: {oid}: {why}\nSTATUS: STEP_DONE")
                loop.scan_orders(out, loop.agent_of("t1", "coder"))
            self.assertFalse(alert.called)
            out.write_text(f"ORDER_MET: {oid}: YES: loss 0.1\nSTATUS: STEP_DONE")
            for _ in range(2):
                loop.scan_orders(out, loop.agent_of("t1", "coder"))
            alert.assert_called_once()
            self.assertTrue(loop.st["paused"])

    def test_scheduled_stop_held_before_housekeeping(self):
        loop = self.loop
        loop.add_order(event="next_checkpoint", then="stop")
        def held(k):
            saved = json.loads(self.p.state.read_text())
            self.assertTrue(saved["paused"] and loop.stop_req.is_set())
            self.assertFalse(saved["orders"][-1]["active"])
            self.assertTrue(loop.hold_needed("t1"))
        loop.storage_hygiene.side_effect = held
        with patch.object(loop, "alert"):
            self.fx.apply(1, [])
        loop.storage_hygiene.assert_called_once()

    def test_reassignment_preserves_interrupted_candidates(self):
        loop = self.loop
        t = loop.team("t1")
        t.update(directive="D001", phase="swarm", swarm=dict(id="sw001", stage="decide", directive="D001",
                 explorers={"s2": {"branch": "keep", "status": "ready"}}))
        folder = loop.swarm_dir("sw001")
        folder.mkdir(parents=True)
        with patch.object(loop, "_cleanup_round_worktrees") as cleanup:
            self.fx.apply(1, [])
        cleanup.assert_not_called()
        self.assertEqual(json.loads((folder / "interrupted.json").read_text())["explorers"]["s2"]["branch"], "keep")
        self.assertEqual((t["directive"], t["phase"], t["swarm"]), ("D002", "coder", None))
        t["pending_swarm"] = {"scope": {"directive": "D002"}}
        self.fx.apply(2, [])
        self.assertIsNone(t["pending_swarm"])

    def test_invalid_decision_retains_candidates(self):
        loop = self.loop
        sw = dict(id="sw001", round=1, max_rounds=1, explorers={"s3": {"status": "ready"}})
        for decision in [("NO_WINNER", "", True), ("PROMOTE", "s2", False), ("NEXT_ROUND", "", False)]:
            with patch.object(loop, "marker_turn", return_value=decision), patch.object(loop, "followup"), \
                 patch.object(loop, "_promote_branch") as promote, patch.object(loop, "_cleanup_round_worktrees") as clean:
                with self.assertRaisesRegex(RuntimeError, "Candidates retained"):
                    loop._swarm_stage_decide("t1", sw)
                self.assertFalse(promote.called or clean.called)

    def test_assessment_with_no_rotation(self):
        loop = self.loop
        loop.st["checkpoint"] = {"id": 1, "reason": "scheduled"}
        self.p.cp(1).mkdir(parents=True, exist_ok=True)
        loop.team("t1")["cp_steps"] = [1]
        with patch.object(loop, "parallel", return_value=[("STUCK", "unresolved", False),
                                                         ("DRIFTING", "weak proxy", False)]):
            loop.cp_reviews(1)
        self.assertIn("weak proxy", loop.planner_card(1, False))
        self.assertIn("STUCK", str(loop.status()["teams"][0]["assessments"]))
        self.assertFalse(loop.team("t1").get("rot_flag"))

    def test_credit_follows_delivered_revision_only(self):
        from sloop import skills
        self.fx.mode("auto")
        self.fx.apply(1, [self.fx.warning])
        t = self.loop.team("t1")
        t.update(step=4)
        self.loop.coder_card("t1", 4, fresh=False)
        t["skill_selection"]["offered_steps"] = [3, 4]
        skills.card_written(self.loop, self.loop.agent_of("t1", "coder"))
        src = self.loop.st["run_id"] + "/t1/4"
        offers = skills._all_offers(self.p)
        self.assertEqual(list(offers), [src])
        for k in (2, 3):
            a = dict(offers[src]["W1"], checkpoint=k, source=src, skill_id="W1", status="helped")
            skills._save_assessments(self.p, k, [a])
        item = skills._snapshot(self.p, self.loop.st["skill_version"])["entries"]["W1"]
        def count(rows):
            return skills._skill_stats(self.p, rows, {"W1": item})["W1"]["helped"]
        self.assertEqual(count({src: {}}), 1)
        self.assertEqual(count({}), 0)
        item["action"] = "Revised"
        self.assertEqual(count({src: {}}), 0)

    def test_global_import_preserves_local_drafts(self):
        from sloop import skills
        from sloop.util import save_json
        root = skills._root(self.p)
        root.mkdir(exist_ok=True)
        rows = skills.evidence(self.p)
        local = dict(id="pass1", drafts=[self.fx.warning], stamp_version=2,
                     sources={"r/t1/1": skills.source_stamp(rows["r/t1/1"])})
        save_json(root / "learned.json", local)
        with patch.object(skills, "global_library_list", return_value=[dict(self.fx.warning, key="G")]):
            skills.seed_global_priors(self.p.repo)
        self.assertEqual(json.loads((root / "learned.json").read_text()), local)
        for name in ("pass1", "pass2"):
            save_json(root / "learned.json", dict(local, id=name))
            self.assertEqual(len(skills.history_drafts(self.p, rows)["drafts"]), 2)

    def test_lineage_excludes_only_affected_results(self):
        from sloop.record import result_supersession
        from sloop import skills
        rows = [dict(id="r2"), dict(id="new", corrects_id="r2"), dict(id="old", retracted=True),
                dict(id="dup"), dict(id="dup")]
        status = result_supersession(rows)["status"]
        self.assertEqual([status(x) for x in ("r2", "new", "old", "none", "dup")],
                         ["corrected", "current", "withdrawn", "missing", "ambiguous"])
        self.p.results.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.assertFalse(skills._valid(self.fx.strategy, skills.evidence(self.p)))

    def test_ordinary_gate_needs_review_of_replacement(self):
        from sloop.record import result_supersession, unsettled_results
        rows = [{"id": "orig"}, {"id": "redo", "corrects_id": "orig"}]
        self.p.results.write_text("".join(json.dumps(x) + "\n" for x in rows))
        cl = dict(milestone="M1", status="supported", evidence=[dict(kind="result", ref="orig", t=1)],
                  history=[dict(by="coder"), dict(by="review", role="science", status="supported", t=2)])
        def check():
            return self.loop.milestone_done_problem("M1", [{"id": "M1"}], {}, {"claim": cl})
        self.assertIn("needs science review", check())
        cl["evidence"].append(dict(kind="result", ref="redo", t=3))
        self.assertIn("needs science review", check())
        cl["history"].append(dict(cl["history"][-1], t=4))
        self.assertFalse(unsettled_results(cl, result_supersession(rows)))
        self.assertIsNone(check())

    def test_reverse_citations_and_as_of_cutoff(self):
        from sloop import feed, record, skills
        p = self.p
        p.record.mkdir(exist_ok=True)
        rows = [dict(id="r" + str(i), metrics={"score": i}) for i in range(1, 13)]
        p.results.write_text("".join(json.dumps(x) + "\n" for x in rows))
        ev = memory.event(5, finalized=True, results=[r["id"] for r in rows])
        p.feed.write_text(json.dumps(ev) + "\n")
        def ids():
            return [r["id"] for r in feed.feed_view(p.repo)["entries"][0]["poe"]]
        self.assertEqual(ids(), ["r1", "r2", "r3", "r4"])
        tr = dict(checkpoint=3, evidence_ids=["r6", "r7"], t=5)
        p.hypotheses.write_text("".join(json.dumps(dict(id=k, transitions=[tr])) + "\n" for k in ("H1", "H2")))
        self.assertEqual(ids()[:2], ["r6", "r7"])
        self.assertEqual(record.ResultLinks(p, rows,  as_of=4).preview(ev, 2), ["r1", "r2"])
        self.assertEqual(record.experiments_view(p.repo)[-6]["hypothesis_ids"], ["H1", "H2"])
        self.assertIn("r7", next(skills._facts(p, skills.evidence(p)))["results"])

    def test_dispatch_excerpt_and_source_identity(self):
        from sloop.util import pin_assignment, assignment_source
        t = dict(step=1, step_directive="D001", step_mode="exploration")
        f = self.p.directives / "D001-t1.md"
        f.write_text("### Hypotheses & test\n" + "preface " * 350 + "\nH1 expects A. H2 expects B.")
        a = pin_assignment(self.p, "run", "t1", t)
        self.assertLessEqual(len(a["excerpt"]), 500)
        self.assertIn("H2 expects B", a["excerpt"])
        self.assertTrue(assignment_source(self.p.repo, a["file"], a["sha256"]))
        f.write_text("### Hypotheses & test\n" + "preface " * 350 + "H1 predicts 3. H2 predicts 7.")
        b = pin_assignment(self.p, "run", "t1", t)
        self.assertEqual((b["kind"], b["excerpt"]), ("expected", "H1 predicts 3. H2 predicts 7."))
        f.write_text("### Objective\nExplore H3")
        self.assertFalse(assignment_source(self.p.repo, a["file"], a["sha256"]))
        self.assertEqual(pin_assignment(self.p, "run", "t1", t)["kind"], "context")

    def test_revision_is_immutable_on_replay(self):
        h = {}
        def apply(**kw):
            self.loop.apply_change(dict(hypothesis="H1", checkpoint=1, **kw), {}, "", [], {}, hypotheses=h)
        apply(do="hypothesis_set", statement="first", eid="a", next_test="A")
        for _ in range(2):
            apply(do="hypothesis_status", status="active", interpretation="tied", eid="b", next_test="B")
        tr = h["H1"]["transitions"]
        self.assertEqual(len(tr), 2)
        self.assertEqual((tr[0]["next_test"], tr[1]["next_test"], tr[1]["previous_test"]), ("A", "B", "A"))
        self.assertEqual(tr[1]["run"], self.loop.st["run_id"])

    def test_planner_comparison_budget(self):
        from sloop.cards import _checkpoint_comparisons
        loop = self.loop
        rows = []
        for i in range(1, 4):
            tid = f"t{i}"
            if i > 1:
                loop.add_team(tid)
            loop.team(tid)["cp_steps"] = list(range(1, 6))
            rows += [memory.event(n, run=loop.st["run_id"], team=tid, finalized=True,
                                  objections={"science": ["weak control"]}) for n in range(1, 6)]
        self.p.feed.write_text("".join(json.dumps(x) + "\n" for x in rows))
        pointers, comparisons = _checkpoint_comparisons(loop, loop.st["teams"])
        self.assertEqual((len(pointers), len(comparisons)), (15, 3))

    def test_scoped_notebook_ids(self):
        from sloop.record import parse_record_lines, working_hypotheses
        from sloop.util import pin_assignment
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.notebook.write_text("## Working hypotheses\n| `H-CA2n` | old |\n- H2a one\n- H-CA2b two\n")
        self.assertEqual(working_hypotheses(p)[1], ["H-CA2n", "H2a", "H-CA2b"])
        good, bad = parse_record_lines("HYPOTHESIS_SET: h-CA2n: M1: compare inputs\n"
                                       "HYPOTHESIS_STATUS: H-CA2n: active: test needed")
        self.assertFalse(bad)
        self.assertEqual([r["hypothesis"] for r in good], ["H-CA2n"] * 2)
        for hid in ("H-", "H-word", "H-CA/1", "H2a!"):
            self.assertTrue(parse_record_lines(f"HYPOTHESIS_SET: {hid}: M1: text")[1])
        p.hypotheses.write_text('{"id":"H-CA2n","statement":"ledger"}\n')
        text, unmatched = working_hypotheses(p)
        self.assertNotIn("old", text)
        self.assertEqual(unmatched, ["H2a", "H-CA2b"])
        (p.directives / "D001-t1.md").write_text("### Hypotheses & test\nH-CA2n vs H-CA2b")
        pin = pin_assignment(p, "r", "t1", dict(step=3, step_directive="D001", step_mode="exploration"))
        self.assertEqual(pin["kind"], "expected")

    def test_explicit_notebook_alias_is_one_hypothesis(self):
        from sloop.record import working_hypotheses, experiments_view, hypothesis_aliases
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.hypotheses.write_text('{"id":"H2a","aliases":["H-CA2n"],"statement":"original"}\n')
        p.notebook.write_text("## Working hypotheses\n| H-CA2n | prior |\n| H-CA2b | distinct |")
        text, ids = working_hypotheses(p)
        self.assertEqual(ids, ["H-CA2b"])
        self.assertIn("H2a / H-CA2n", text)
        p.results.write_text('{"id":"r2","hypothesis_id":"H-CA2n"}\n')
        self.assertEqual(experiments_view(p.repo)[0]["declared_hypotheses"], ["H2a"])
        ledger = self.loop.load_hypotheses()
        self.loop.apply_change(dict(do="hypothesis_status", hypothesis="H-CA2n", status="weakened"),
                               {}, "", [], {}, hypotheses=ledger)
        self.assertEqual(list(ledger), ["H2a"])
        self.assertEqual(ledger["H2a"]["status"], "weakened")
        self.assertFalse(hypothesis_aliases(dict(ledger, H3={"aliases":["H-CA2n"]})))

    def test_closed_latest_and_unmatched_notebook(self):
        from sloop.record import working_hypotheses
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Test\n")
        p.notebook.write_text("## Working hypotheses\nH1 old explanation\nH99 unknown\n")
        events = [dict(id=f"H{n}", status="active", statement="current") for n in range(1, 8)]
        events.append(dict(id="H8", status="falsified", transitions=[
            dict(t=3, eid="unique", status="falsified", interpretation="Control failed to match")]))
        p.hypotheses.write_text("".join(json.dumps(x) + "\n" for x in events))
        h = self.loop.record_summary()["hypotheses"]
        self.assertEqual((h["active_count"], len(h["active"]), h["latest"]["eid"]), (7, 5, "unique"))
        text, todo = working_hypotheses(p)
        self.assertEqual(todo, ["H99"])
        self.assertNotIn("old explanation", text)

    def test_correction_during_status_refresh(self):
        from sloop import briefing
        p = self.p
        p.results.write_text('{"id":"x","metrics":{"score":0.96}}\n{"id":"pending","metrics":{"score":0.89}}\n')
        p.feed.write_text(json.dumps(memory.event(1, finalized=True, results=["x"])) + "\n")
        context, sources = briefing._grounding(p.repo)
        self.assertIn("0.96", sources)
        self.assertNotIn("0.89", sources)
        with self.assertRaises(ValueError):
            briefing._check_status("Accuracy was 81%.", "0.96")
        briefing._check_status("Accuracy was 96%.", "0.96")
        def writer(*args, **kwargs):
            with p.results.open("a") as f:
                f.write('{"id":"fixed","corrects_id":"x","metrics":{"score":0.81}}\n')
            return "Accuracy was 96%.", "", ""
        with patch.object(briefing, "resolve_briefing_model", return_value=({"ok": True, "name": "test"}, "", "", [])), \
             patch.object(briefing, "run_readonly_turn", side_effect=writer):
            result = briefing.generate_status(p.repo)
            self.assertIn("changed", result["error"])
            self.assertNotIn("text", briefing._current_status(p.repo, None))

    def test_mixed_receipt_replay(self):
        from sloop.feed import feed_view
        l, p = self.loop, self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Test\n- Status: active\n- Done when: Test works\n")
        with self.assertRaisesRegex(ValueError, "cannot mark"):
            l.human_change(dict(do="milestone_status", milestone="M1", status="done", why="early"))
        edits = [dict(do="claim_new", claim="sample", text="A", eid="a", milestone="M1", line="new"),
                 dict(do="milestone_status", status="done", why="early", eid="b", milestone="M1", line="done")]
        l.hold_record("", edits)
        l.feed_add(dict(kind="step", step=5, team="t1", record_ids=["a", "b"], record=["new", "done"]))
        for _ in range(2):
            self.assertEqual([x["eid"] for x in l.apply_record(1)], ["a"])
        receipts = json.loads((p.cp(1) / "record-applied.json").read_text())["outcomes"]
        l.feed_add(dict(kind="checkpoint", id=1, outcomes=receipts))
        self.assertIn("cannot mark", receipts[1]["reason"])
        self.assertEqual([x["outcome"] for x in feed_view(p.repo)["entries"][1]["receipts"]], ["applied", "skipped"])

    def test_rollback_preflight_and_detached_jobs(self):
        from sloop.prompts import NoAskBlocked
        from sloop.gitops import git_head
        loop = self.loop
        self.fx.apply(1, [])
        t = loop.team("t1")
        t.update(wait=dict(kind="file", target="out.json", mode="exploration", step=4))
        loop.hold_record("", [dict(do="decision", eid="q1", by="human", why="verify separately")])
        dirty = self.p.repo / "untracked.txt"
        dirty.write_text("keep")
        old = git_head(self.p.repo)
        with self.assertRaisesRegex(NoAskBlocked, "uncommitted"):
            loop.do_rollback({"rollback_to": 1})
        self.assertEqual(git_head(self.p.repo), old)
        self.assertIn("out.json", str(t["wait"]))
        dirty.unlink()
        with patch.object(loop, "alert"):
            loop.do_rollback({"rollback_to": 1})
        self.assertIsNone(t["wait"])
        self.assertEqual(loop.st["detached_jobs"][0]["wait"]["target"], "out.json")
        self.assertFalse(loop.pending_record())
        self.assertIn("verify separately", (self.p.cp(1) / "displaced.json").read_text())
