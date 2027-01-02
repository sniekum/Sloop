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

    def test_experiment_batches_separate_owners_and_comparison_basis(self):
        from sloop.record import experiments_view, experiment_groups
        base = dict(run="r", step=5, team="t1", mode="exploration", directive_kind="test")
        group = dict(base, comparison_group="g", split="dev", dataset="d")
        rows = [base, base, dict(base, run="r2"), group, dict(group, step=6),
                dict(group, split="test"), dict(group, mode="confirmation"), dict(group, budget=25),
                dict(base, run=None), dict(base, run=None), dict(base, is_baseline=True, retracted=True)]
        self.p.results.write_text("".join(json.dumps(dict(row, id=str(i))) + "\n" for i, row in enumerate(rows)))
        exps = experiments_view(self.p.repo)
        self.assertFalse(exps[0]["key_evidence"])
        groups = experiment_groups(exps)
        self.assertEqual(sorted(len(v) for v in groups.values()), [1]*6 + [2, 3])
        self.assertEqual([e["group_key"] for e in exps],
                         [e["group_key"] for e in experiments_view(self.p.repo)])

    def test_private_transcript_page_identity_and_legacy_hydration(self):
        from sloop.steering import view
        p = self.p
        run = self.loop.st["run_id"]
        self.loop.save()
        inbox = p.root / "inbox"
        inbox.mkdir(exist_ok=True)
        prompt, reply = "a"*4000, "b"*4000
        (inbox / "m0101.reply.md").write_text(reply+" end")
        (inbox / "m0101.task.md").write_text("Private\nThe human wrote:\n\n> "+prompt+"\n> tail\n\nhidden")
        rows = [dict(id=f"m{i:04}", run=run, t=i, prompt="hi", reply="ok") for i in range(101)]
        rows += [dict(id="m0101", run="other", t=101, prompt=prompt, reply=reply),
                 dict(id="m0101", run=run, t=102, prompt=prompt, reply=reply)]
        p.steering.write_text("".join(json.dumps(r)+"\n" for r in rows))
        page = view(p.repo)
        self.assertEqual(len(page["messages"]), 100)
        self.assertEqual(page["messages"][-1]["prompt"], prompt+"\ntail")
        self.assertEqual(page["messages"][-1]["reply"], reply+" end")
        self.assertEqual(page["messages"][-2]["reply"], reply)
        self.assertEqual(len(view(p.repo, page["earlier"])["messages"]), 3)

    def test_best_does_not_cross_runs_or_milestones(self):
        from sloop.record import experiments_view
        rows = [dict(id=str(i), run=run, milestone=ms, comparison_group="score", metric_direction="max",
                     primary_metric="score", metrics={"score": score})
                for i, (run, ms, score) in enumerate([("before", "M1", 9), ("now", "M1", 5),
                                                       ("now", "M1", 3), ("now", "M2", 7)])]
        self.p.results.write_text("".join(json.dumps(r)+"\n" for r in rows))
        self.assertFalse(any(r["best_feasible"] for r in experiments_view(self.p.repo)))
        self.p.feed.write_text("".join(json.dumps(memory.event(i + 1, run=r["run"], verdict="OK",
                                     results=[r["id"]], finalized=True)) + "\n" for i, r in enumerate(rows)))
        self.assertEqual([r["id"] for r in experiments_view(self.p.repo) if r["best_feasible"]], ["1"])

    def test_experiment_writeups_use_the_installed_rules(self):
        from sloop import plain
        rules = plain._plain_rules()
        self.assertIn("Explain the experiment to a reader", rules["writer"])
        self.assertIn("What changed and what was measured?", rules["cold_read"])
        self.assertIn("rearranges metric names", rules["review"])
        self.assertNotIn("## Accuracy check", rules["cold_read"])
        self.assertIsNone(plain._clean("experiment", {}, {"question":"What?", "takeaway":"A result."}))

    def test_experiment_report_requires_a_complete_published_step(self):
        from sloop import record
        rows = [dict(id=x, team="t1", run="r", step=4, group_key="step:g", evidence_status="current")
                for x in ("one", "two")]
        event = memory.event(4, results=["one", "two"], summary="**First check failed.**\n- Try a control.",
                             finalized=True)
        def reports(rs, events):
            return record.experiment_reports(self.p, rs, events)
        published = reports(rows, [event])["step:g"]
        self.assertEqual(published["headline"], "First check failed.")
        self.assertEqual(published["verdicts"]["science"], "CHANGES")
        self.assertFalse(reports(rows[:1], [event]))
        self.assertFalse(reports(rows, [dict(event, finalized=False)]))
        self.assertFalse(reports(rows, [dict(event, team="t2")]))
        self.assertFalse(reports(rows, [dict(event, run="different")]))
        self.assertFalse(reports(rows, [event, {"kind":"rollback", "run":"r", "to":0}]))
        self.assertFalse(reports([dict(rows[0], evidence_status="corrected"), rows[1]], [event]))

    def test_experiment_summary_retries_and_preserves_the_last_reviewed_version(self):
        from sloop import plain, record
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Search\n- Status: active\n")
        p.results.write_text("".join(json.dumps(dict(id=f"r{i}", run="r", team="t1", step=i,
                                                     metrics={"delay": i}))+"\n" for i in (1,2)))
        event = memory.event(1, results=["r1"], summary="The search got faster.", verdict="OK", finalized=True)
        p.feed.write_text(json.dumps(event)+"\n")
        key = "expgrp:" + record.record_view(p.repo)["experiments"][-1]["group_key"]
        scope = "comparison:" + key.split(":", 1)[1]
        calls = []
        valid = dict(question="Can we speed up search?", takeaway="The new index cut the wait in half.",
                     why="We measured only a small set of queries.")
        def fake(model, prompt, repo, env, proc, stopped, what):
            pieces = json.loads(prompt.rsplit("## Pieces\n```json\n", 1)[-1].split("```")[0])
            self.assertEqual([p["key"] for p in pieces], [key])
            calls.append(what)
            if what.startswith("Writing"):
                self.assertIn("The search got faster.", prompt)
                return {"items":{key: valid if len(calls) > 1 else {"gist":"wrong schema"}}}, ""
            return {"items":{key:{"pass": True, "answerable": 5, "clarity": 5, "accurate": allow}}}, ""
        model = dict(name="fake", kind="fake")
        with patch.object(plain, "plain_models", return_value=(model,model)), \
                patch.object(plain, "_cold_read_plain_chunk", return_value={}):
            allow = True
            self.assertEqual(plain.generate_plain(p.repo, milestone=scope, call=fake)["written"], 1)
            self.assertEqual(sum(x.startswith("Writing") for x in calls), 2)
            allow = False
            self.assertEqual(plain.generate_plain(p.repo, milestone=scope, force=True, call=fake)["written"], 0)
        self.assertEqual(plain.plain_view(p.repo, record.record_view(p.repo))["items"][key]["plain"], valid)
        p.feed.write_text(json.dumps(dict(event, summary="The earlier comparison used the wrong baseline."))+"\n")
        self.assertNotIn(key, plain.plain_view(p.repo, record.record_view(p.repo))["items"])
        with patch.object(plain, "plain_models", return_value=(model,model)), \
                patch.object(plain, "_cold_read_plain_chunk", return_value={}):
            p.feed.write_text(json.dumps(dict(event, summary="The search got faster. But the groups differed."))+"\n")
            self.assertEqual(plain.generate_plain(p.repo, milestone=scope, call=fake)["written"], 0)
        rv = record.record_view(p.repo)
        view = plain.plain_view(p.repo, rv)
        self.assertNotIn(key, view["items"])
        self.assertIn("did not pass review", view["last_error"])
        saved = json.loads(plain.plain_file(p.repo).read_text())["items"]
        sources = plain.all_sources(rv)
        self.assertNotIn(key, {s[0] for s in plain._plain_todo(rv, sources, saved, "", False)})
        self.assertEqual([s[0] for s in plain._plain_todo(rv, sources, saved, scope, False)], [key])

    def test_bounded_summaries_keep_old_and_individual_cache(self):
        from sloop import plain
        from sloop.util import save_json
        rows = [dict(id=f"x{i}", group_key=f"exp:x{i}", metrics={"score": 0.12}, mode="exploration",
                     evidence_status="current", notes="first", key_evidence=i == 44) for i in range(45)]
        rows += [dict(id=f"z{i}", group_key="step:abc", metrics={"v": i}) for i in range(3)]
        rv = {"experiments": rows}
        sources = plain.all_sources(rv, {"exp:z0"})
        auto = plain._plain_todo(rv, sources, {}, "", False)
        self.assertEqual(len(auto), 20)
        self.assertIn("expgrp:exp:x44", {s[0] for s in auto})
        self.assertEqual(len(plain._plain_todo(rv, sources, {}, "comparisons:older", False)), 20)
        self.assertEqual([s[0] for s in plain._plain_todo(rv, sources, {}, "runs:step:abc", False)], ["exp:z0"])
        saved = {k: dict(src=plain._hash(src), plain={"question":"What changed?", "takeaway":"Small gain."})
                 for k, _, src, _ in sources}
        save_json(plain.plain_file(self.p.repo), {"items": saved})
        with patch.object(plain, "record_view", return_value=rv), \
             patch.object(plain, "plain_models", return_value=({"name":"fake"}, None)):
            self.assertEqual(plain.generate_plain(self.p.repo, call=self.fail)["written"], 0)
            rows[0]["planner_citations"] = [{"id":"H1","status":"weakened"}]
            self.assertEqual(set(plain.plain_view(self.p.repo, rv)["items"]), set(saved))
            rows[0]["evidence_status"] = "withdrawn"
            view = plain.plain_view(self.p.repo, rv)
            self.assertNotIn("expgrp:exp:x0", view["items"])
            self.assertIn("exp:z0", view["items"])
            self.assertEqual(view["comparisons"], dict(ready=45, recent=1, older=0))
            self.assertEqual(view["stale"], 0)

    def test_brief_shortlist_preserves_counterevidence_and_validates_links(self):
        from sloop import brief_evidence as brief, briefing
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Test\n- Status: active\n- Done when: Test works\n")
        p.feed.write_text(json.dumps(memory.event(1, finalized=True, results=["x", "gone"],
                                                 objections={"science":["Missing baseline"]}))+"\n")
        p.results.write_text('{"id":"x","metrics":{"error":0.12}}\n{"id":"gone","retracted":true}\n'
                             '{"id":"pending","metrics":{"error":0.7}}\n')
        hyps = [dict(id=f"H{i}", status="favored" if i else "falsified", statement=f"Cause {i}",
                     transitions=[dict(eid=f"rev{i}", t=i, status="favored" if i else "falsified",
                                       interpretation="Tested", evidence_ids=["x"])]) for i in range(6)]
        p.hypotheses.write_text("".join(json.dumps(h)+"\n" for h in hyps))
        prompt, ids, table = brief.shortlist(p.repo)
        self.assertIn("Missing baseline", prompt)
        self.assertIn("#hyp-H0:rev0", prompt)
        self.assertIn("#exp-x", ids)
        self.assertTrue(table)
        self.assertNotIn("#exp-gone", ids)
        self.assertNotIn("#exp-pending", ids)
        text = "[test](#exp-x) [old](#exp-gone) [invented](#hyp-H0:wrong)"
        self.assertEqual(brief.checked_text(text, ids, True), "[test](#exp-x) old invented")
        table_md = "Next test.\n\n|Option|For|Against|\n|---|---|---|\n|A|B|C|\n"
        self.assertEqual(brief.checked_text(table_md, ids, False), "Next test.")
        self.assertIn("|Option|", brief.checked_text(table_md, ids, True))
        full, status = (briefing._revision(p.repo, full=True), briefing._revision(p.repo))
        p.knowledge_state.write_text('{"suspended":["topic"]}')
        self.assertNotEqual(full, briefing._revision(p.repo, full=True))
        self.assertEqual(status, briefing._revision(p.repo))

    def test_checkpoint_brief_uses_cached_comparison_once_across_visits(self):
        from sloop import briefing, plain, record
        from sloop.util import save_json
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Speedup\n- Status: active\n- Done when: Validated\n")
        p.knowledge.write_text(json.dumps(dict(id="speed", question="What speeds up search?", parent="",
                                              order=1, experiments=["bench-0"])) + "\n")
        rows = [dict(id=f"bench-{i}", comparison_group="speed", run="r", milestone="M1", step=1,
                     is_baseline=i == 0, team="t1", mode="exploration", metrics={"score":0.12+i*0.02})
                for i in range(2)]
        p.results.write_text("".join(json.dumps(r)+"\n" for r in rows))
        p.feed.write_text(json.dumps(memory.event(1, t=5, results=["bench-0","bench-1"],
                                                  verdict="OK", finalized=True))+"\n")
        sources = plain.all_sources(record.record_view(p.repo))
        key, _, src, _ = next(s for s in sources if s[0].startswith("expgrp:"))
        takeaway = "The variant helped on this development set."
        save_json(plain.plain_file(p.repo), {"items": {key: dict(src=plain._hash(src), plain=dict(takeaway=takeaway),
                                                                 review={"pass": True})}})

        def write(model, cmd, *args):
            prompt = next(arg for arg in cmd if takeaway in arg)
            self.assertNotIn("### Big picture", prompt)
            for heading in ("#q-speed", "### Recent progress", "### Sticking points & tensions", "### Coming next", "### Strategic assessment"):
                self.assertIn(heading, prompt)
            self.assertNotIn("Skip this section", prompt)
            return "A lead.\n\n### Recent discoveries & changes\n- [Test](#exp-bench-1) and [invalid](#exp-ghost)", ""

        model = {"ok": True, "name": "fixture", "kind": "claude"}
        with patch.object(briefing, "resolve_briefing_model", return_value=(model,"","",[])), \
             patch.object(briefing, "run_readonly", side_effect=write) as writer:
            data = briefing.generate_briefing(p.repo)
            self.assertIn("#exp-bench-1", data["text"])
            self.assertNotIn("#exp-ghost", data["text"])
            self.assertEqual(briefing.briefing_view(p.repo, since=4)["steps"], 1)
            self.assertEqual(briefing.briefing_view(p.repo, since=6)["steps"], 0)
            with p.results.open("a") as f:
                f.write(json.dumps(dict(id="correction", corrects_id="bench-1"))+"\n")
            self.assertIsNone(briefing.briefing_view(p.repo)["brief"])
            writer.assert_called_once()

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
        from sloop.prompts import protocol_text
        loop, out = self.loop, self.p.root / "report"
        oid = loop.add_order(when="loss below target", then="pause")
        form = "ORDER_MET: O<n>: YES: <one-line evidence>"
        for role in ("coder", "reviewer", "planner"):
            self.assertIn(form, protocol_text(loop, role))
        self.assertIn(form, "\n".join(loop.orders_block()))
        with patch.object(loop, "alert") as alert:
            for why in ("target reached", "not yet", "YES: not met", "YES: maybe", "YES: ready\ncomment", "YES: ready?"):
                out.write_text(f"ORDER_MET: {oid}: {why}\nSTATUS: STEP_DONE")
                loop.scan_orders(out, loop.agent_of("t1", "coder"))
            self.assertFalse(alert.called)
            marker = form.replace("O<n>", oid).replace("<one-line evidence>", "loss 0.1")
            out.write_text(marker + "\nSTATUS: STEP_DONE")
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

    def test_science_checkpoints_rotate_corrections_without_self_review(self):
        from sloop.cards import _correction_review
        loop, p = self.loop, self.p
        p.record.mkdir(exist_ok=True)
        p.objective.write_text("# Objective\nCheck assumptions")
        p.results.write_text('{"id":"old"}\n{"id":"middle","corrects_id":"old"}\n'
                             '{"id":"new","corrects_id":"middle"}\n')
        claims = [dict(id=f"sample-{i}", status="supported", statement="A result", milestone="M1",
                       evidence=[dict(kind="result", ref="old", t=1)],
                       history=[dict(by="t1-science" if i == 0 else "import", status="supported", t=2)])
                  for i in range(6)]
        p.claims.write_text("".join(json.dumps(c)+"\n" for c in claims))
        loop.st["checkpoint"] = dict(id=1, reason="scheduled", stage="reviews")
        loop.hold_record("test", [dict(do="claim_status", claim="sample-5")])
        first = loop.cp_review_card("t1", "science", 1, False)
        self.assertIn("sample-1 → new", first)
        self.assertIn("sample-2 → new", first)
        self.assertNotIn("sample-0", first)
        self.assertNotIn("Recheck earlier", loop.cp_review_card("t1", "bugs", 1, False))
        self.assertNotIn("sample-1", loop.review_card("t1", "science", 1, False))
        self.assertIn("sample-4 → new", str(_correction_review(loop, "t1", 2)))
        loop.add_team("t2")
        loop.team("t2")["active"] = True
        cards = [str(_correction_review(loop, t, 1)) for t in ("t1", "t2")]
        self.assertNotIn("sample-0", cards[0])
        self.assertIn("sample-0", cards[1])
        self.assertEqual("".join(cards).count("sample-1"), 1)
        self.assertNotIn("sample-5", str(_correction_review(loop, "t1", 3)))

    def test_summary_progress_survives_denied_process_probe(self):
        import time
        from sloop import jobs, plain
        marker = plain.plain_busy_file(self.p.repo)
        progress = dict(pid=135, t=time.time(), done=1, total=3)
        marker.write_text(json.dumps(progress))
        with patch.object(jobs.os, "kill", side_effect=PermissionError):
            self.assertEqual(plain.is_plain_busy(self.p.repo), progress)
            self.assertTrue(marker.exists())
        with patch.object(jobs.os, "kill", side_effect=ProcessLookupError):
            self.assertFalse(plain.is_plain_busy(self.p.repo))
            self.assertFalse(marker.exists())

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

    def test_feed_new_count_precedes_pagination_and_follows_filters(self):
        from sloop.feed import feed_view
        rows = [dict(kind="step", t=i, step=i, team="t1" if i % 2 else "t2") for i in range(1, 66)]
        rows.extend([dict(kind="question", t=66, id=1), dict(kind="answer", t=67, id=1)])
        self.p.feed.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.assertEqual(feed_view(self.p.repo)["new_count"], 0)
        self.assertEqual(feed_view(self.p.repo, since=2)["new_count"], 64)
        self.assertEqual(feed_view(self.p.repo, since=2, limit=1, team="t2")["new_count"], 31)
        self.assertEqual(feed_view(self.p.repo, since=66)["new_count"], 0)

    def test_history_pages_and_search_across_runs(self):
        from sloop import feed, record, brief_evidence
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.objective.write_text("# Goal\nTest\n")
        rows = [dict(memory.event(i, finalized=True, verdict="OK"), t=i, summary=f"Observed method{i}.")
                for i in range(1, 651)]
        rows[2].update(verdicts={"bugs":"OK", "science":"CHANGES"}, objections={"science":["Control incomplete"]})
        rows.append(dict(rows[2], run="new", summary="Another run.", event_id="0123456789abcdef"))
        p.feed.write_text("".join(json.dumps(x) + "\n" for x in rows))
        page = feed.feed_view(p.repo)
        expected = list(range(650, -1, -1))
        seen = [e["n"] for e in page["entries"]]
        self.assertEqual(len(seen), 60)
        with p.feed.open("a") as f:
            f.write(json.dumps(dict(rows[-1], step=4, event_id="newest")) + "\n")
        while page["more"]:
            page = feed.feed_view(p.repo, before=page["entries"][-1]["event_ref"])
            self.assertTrue(page["newer"])
            seen.extend(e["n"] for e in page["entries"])
            self.assertLessEqual(len(seen), len(rows))
        self.assertEqual(expected, seen)
        newer = feed.feed_view(p.repo, after=page["entries"][0]["event_ref"])
        self.assertEqual(newer["entries"][-1]["n"], page["entries"][0]["n"] + 1)
        hit = next(x for x in record.search_project(p.repo, "method3.")["hits"] if x["kind"] == "step")
        self.assertEqual(hit["target"], "event:2")  # legacy ordinal link
        ref = hit["event_ref"]
        self.assertIn("#feed-" + ref, brief_evidence.shortlist(p.repo)[1])
        p.feed.write_text(json.dumps(dict(kind="question", run="x", id=7)) + "\n" + p.feed.read_text())
        for key in (ref, "event:3"):
            around = feed.feed_view(p.repo, around=key)
            found = next(x for x in around["entries"] if x["event_ref"] == ref)
            self.assertEqual((found["run"], found["n"]), ("r", 3))
            self.assertEqual(found["objections"]["science"], ["Control incomplete"])
        self.assertTrue(feed.feed_view(p.repo, around="absent")["cursor_missing"])
        self.assertTrue(feed.feed_view(p.repo, before=ref, team="t9")["cursor_missing"])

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

    def test_dispatch_pins_a_contrast_and_never_counts_mentions(self):
        from sloop.util import pin_assignment
        t = dict(step=7, step_directive="D001", step_mode="exploration")
        f = self.p.directives / "D001-t1.md"
        prediction = "If the signal matters, removing it will halve accuracy. Otherwise accuracy will stay flat."
        for body, kind in [
            ("See H1 and H2.", "context"),
            ("H1 predicts a decline. H1 predicts no change.", "context"),
            ("H1 predicts no change. H2 predicts no change.", "context"),
            ("H1 predicts a decline. H2 predicts no change. H1 vs H2 is our key test.", "expected"),
            (prediction, "expected"),
            ("setup details " * 1000 + "\nPrediction: " + prediction, "expected"),
            ("If uncertain, ask. Otherwise proceed.", "context"),
        ]:
            with self.subTest(kind=kind, text=body[-60:]):
                f.write_text("### Hypotheses & test\n" + body)
                data = pin_assignment(self.p, "run", "t1", t)
                self.assertEqual(data["kind"], kind)
                self.assertLessEqual(len(data["excerpt"]), 500)
                if prediction in body:
                    self.assertIn(prediction, data["excerpt"])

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
        self.assertEqual(pin["kind"], "context")
        (p.directives / "D001-t1.md").write_text("### Hypotheses & test\nH-CA2n predicts a fall. H-CA2b predicts a rise.")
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

    def test_reviewed_status_and_decisions_change_independently(self):
        from sloop import briefing
        from sloop.util import save_json
        p = self.p
        p.record.mkdir(exist_ok=True)
        save_json(p.state, {"run_id": "r", "paused": False})
        p.feed.write_text(json.dumps(memory.event(2, finalized=True, verdict="OK", t=2, results=["r2"],
                                                 summary="The baseline won."))+"\n")
        old = briefing._revision(p.repo)
        version = briefing._revision(p.repo, full=True)
        save_json(briefing.briefing_file(p.repo), dict(t=3, revision=version, evidence_version=1,
                  status_revision=old, text="Working now.\n\n### Big picture\nShared goal.\n\n### Next steps & decisions\nApprove this proposal."))
        save_json(p.state, {"run_id": "r", "paused": True})
        self.assertNotEqual(briefing._revision(p.repo), old)
        self.assertEqual(briefing._revision(p.repo, full=True), version)
        with p.feed.open("a") as feed:
            feed.write('{"kind":"proposal_decided","id":"mp1","approved":true,"t":4}\n')
        with patch.object(briefing, "resolve_briefing_model", return_value=(None,"","",[])):
            data = briefing.briefing_view(p.repo)
        self.assertIn("Shared goal", data["brief"]["text"])
        self.assertNotIn("Approve", data["brief"]["text"])
        self.assertIn("Nothing is running right now", data["status"]["text"])
        self.assertEqual(data["reviewed_t"], 2)
        self.assertIn("baseline won", data["reviewed_update"])
        p.pending.write_text('{"events":[{"claim":"c","status":"contested"}]}')
        self.assertNotEqual(briefing._revision(p.repo, full=True), version)

    def test_readable_step_when_writer_has_not_run(self):
        from sloop import briefing, record
        from sloop.summary_util import summary_sentence
        from sloop.util import save_json
        p = self.p
        save_json(p.state, {"run_id": "r"})
        text = ("## For the human\n```\nDo not show this.\n```\n@@ fixture.py\n" +
                "Broken fragment " * 30 + "\n- **Headline:** t1-coder found a 0.25 gain. Another sentence.")
        event = memory.event(2, finalized=True, verdict="OK", t=19, results=["r2"], summary=text)
        p.feed.write_text(json.dumps(event) + "\n")
        self.assertEqual(summary_sentence(text), "Team 1 found a 0.25 gain.")
        self.assertFalse(summary_sentence("### Layout\n| a | b |\n+docs/raw.py\nBadly truncated…"))
        self.assertFalse(summary_sentence("A _raw_token spoils this line."))
        with patch.object(briefing, "resolve_briefing_model", return_value=(None,"","",[])):
            view = briefing.briefing_view(p.repo)
        self.assertEqual(view["reviewed_t"], 19)
        self.assertEqual(view["reviewed_update"], "Last reviewed step · Team 1 found a 0.25 gain.")
        self.assertIn("Nothing is running right now", view["status"]["text"])
        rows = [dict(id="r2", team="t1", run="r", step=2, group_key="step:g", evidence_status="current")]
        report = record.experiment_reports(p, rows, [event])["step:g"]
        self.assertEqual(report["headline"], summary_sentence(text))
        self.assertEqual(report["summary"], text)

    def test_currently_running_tracks_live_work_and_updates_independently(self):
        import os, time as _time
        from sloop import briefing
        from sloop.util import save_json
        p = self.p
        p.directives.mkdir(parents=True, exist_ok=True)
        (p.directives / "D005-t1.md").write_text("### In plain words\nTest 192-sentence IOI readout\nChecking backup heads.\n")
        p.feed.write_text(json.dumps(memory.event(2, finalized=True, verdict="OK", t=2, results=["r2"],
                                                 summary="Older step finished.")) + "\n")
        save_json(p.state, {
            "run_id": "r", "phase": "running", "paused": False,
            "teams": {"t1": {"id": "t1", "active": True, "directive": "D005", "workstream": "ioi",
                             "phase": "coder", "step": 5, "mode": "exploration", "phase_started": _time.time() - 10}},
        })
        with patch.object(briefing, "_controller_pid", return_value=12345), \
             patch.object(briefing, "resolve_briefing_model", return_value=({"ok": True, "name": "test"}, "", "", [])), \
             patch.object(briefing, "read_live_config_values", return_value={"BRIEFING_STATUS_MIN": 15}):
            live = briefing._current_status(p.repo, None)
            self.assertIn("Step 5", live["text"])
            self.assertIn("192-sentence IOI readout", live["text"])
            self.assertNotIn("Older step finished", live["text"])
            self.assertTrue(briefing.status_due(p.repo, _time.time()))
            # Even while full Project Brief is busy, Currently running generates independently.
            save_json(briefing.briefing_busy_file(p.repo), {"pid": os.getpid(), "t": _time.time()})
            try:
                with patch.object(briefing, "run_readonly_turn",
                                  return_value=("Team 1 is running the 192-sentence IOI readout on Step 5.", "", "")):
                    res = briefing.generate_status(p.repo, trigger="activity")
            finally:
                briefing.briefing_busy_file(p.repo).unlink(missing_ok=True)
            self.assertIn("192-sentence IOI readout", res["text"])
            self.assertFalse(briefing.status_due(p.repo, _time.time()))
            # A later full Project Brief never clobbers the live Currently running text.
            later_brief = {"text": "Old checkpoint lead.", "t": _time.time() + 100}
            cur = briefing._current_status(p.repo, later_brief)
            self.assertEqual(cur["text"], "Team 1 is running the 192-sentence IOI readout on Step 5.")
            # When a new step starts, status_due triggers immediately and live text switches to Step 6.
            save_json(p.state, {
                "run_id": "r", "phase": "running", "paused": False,
                "teams": {"t1": {"id": "t1", "active": True, "directive": "D005", "workstream": "ioi",
                                 "phase": "review", "step": 6, "mode": "exploration", "phase_started": _time.time() - 10}},
            })
            self.assertTrue(briefing.status_due(p.repo, _time.time()))
            cur2 = briefing._current_status(p.repo, later_brief)
            self.assertIn("Step 6", cur2["text"])
            self.assertIn("review", cur2["text"])
            self.assertNotIn("Step 5", cur2["text"])
        with patch.object(briefing, "_controller_pid", return_value=12345), \
             patch.object(briefing, "read_live_config_values", return_value={"BRIEFING_STATUS_MIN": 0}):
            self.assertFalse(briefing.status_due(p.repo, 0))

    def test_registration_file_is_distinct_from_prospective_timing(self):
        from sloop import record
        p = self.p
        file = p.repo / "prediction.md"
        file.write_text("Prediction before the test")
        _, stamp = record.registration_file_hash(p.repo, file.name)
        r = dict(id="test", hypothesis="New method", expected="Faster", mode="confirmation",
                 registration=file.name, registration_sha256=stamp)
        def state():
            p.results.write_text(json.dumps(r)+"\n")
            return record.experiments_view(p.repo)[0]["registration_state"]
        self.assertEqual(state(), "unverified")
        # Legacy jobs captured the file only after the coder had already launched the experiment.
        r.update(registration_verified="prospective_launch")
        self.assertEqual(state(), "unverified")
        self.assertFalse(record.registration_valid(r, p.repo))
        r.update(registration_verified="prospective_dispatch")
        self.assertEqual(state(), "verified")
        file.write_text("Different prediction")
        self.assertEqual(state(), "changed")
        file.unlink()
        self.assertEqual(state(), "missing")
        r.pop("registration")
        self.assertEqual(state(), "none")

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
            self.assertNotIn("96%", briefing._current_status(p.repo, None).get("text", ""))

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
