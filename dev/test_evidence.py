"""Every reader sees the same reviewed comparisons, including after a correction or a rollback."""
import hashlib
import json
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from test_workflow import _make_loop
from sloop import briefing, brief_evidence, record
from sloop.util import jsonl_dicts


def write(path, rows):
    path.write_text("".join(json.dumps(i) + "\n" for i in rows))


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "p"
        self.loop = _make_loop(self.repo)
        self.addCleanup(self.loop.pool.shutdown)
        self.p = self.loop.p
        self.run = self.loop.st["run_id"]
        self.p.record.mkdir(exist_ok=True)
        self.p.objective.write_text("# Goal\nWhich method is better?\n")

    def rows(self):
        return {r["id"]: r for r in record.experiments_view(self.repo)}

    def measure(self, step, rid, score, verdict="OK", **kw):
        row = dict(id=rid, team="t1", run=self.run, step=step, comparison_group="treatment", mode="exploration",
                   primary_metric="score", metric_direction="max", metrics={"score": score}, feasible=True,
                   dataset="workbench", split="dev", unit="fraction", arm=rid)
        row.update(kw)
        with self.p.results.open("a") as f:
            f.write(json.dumps(row) + "\n")
        if verdict:
            self.loop.feed_add(dict(kind="step", team="t1", step=step, finalized=True, status="STEP_DONE",
                                    verdicts=dict(bugs="OK", science=verdict), results=[rid], mode=row["mode"],
                                    objections={"science":["Wrong control"]} if verdict == "CHANGES" else {},
                                    summary="Probe completed"))

    def comparison(self):
        self.measure(1, "reference", .30, is_baseline=True)
        self.measure(2, "reviewed", .85)
        for i in range(3, 28):
            self.measure(i, "arm-" + str(i), .42)
        self.measure(28, "disputed", .95, "CHANGES")
        self.measure(29, "ongoing", .99, None)

    def test_system_part_surfaces_a_live_pair_without_reordering_questions(self):
        from sloop import questions
        self.comparison()
        self.p.capabilities.write_text("## C1: Test transfer\n## C2: Generalize\n")
        links = [dict(id="older", question="What changed?", experiments=["reference"], earlier=True,
                      capabilities=["C2"], order=1),
                 dict(id="current", question="Which method transfers?", experiments=["reviewed"],
                      capabilities=["C1"], order=2),
                 dict(id="cross", question="Is that robust?", capabilities=["C1", "C2"], order=3)]
        entries, _ = questions.revise(self.p, {}, links, 1)
        write(self.p.knowledge, entries.values())
        rv = record.record_view(self.repo)
        one, two = rv["capabilities"]
        self.assertEqual(one["questions"], ["current", "cross"])
        self.assertEqual(two["questions"], ["older", "cross"])
        self.assertNotIn("comparison", two)
        self.assertEqual(one["comparison"], ["reviewed", "reference", "disputed", "ongoing"])
        piece = next(src for k, _, src, _ in questions.sources(rv) if k == "part:C1")
        self.assertEqual([r["id"] for r in piece["comparison"]], one["comparison"])
        self.assertEqual(piece["part"]["name"], "Test transfer")
        self.assertIn("Wrong control", str(piece["comparison"]))
        # A tempting alternative baseline can't be silently substituted.
        self.measure(31, "new", .92, baseline_id="outside")
        self.measure(32, "outside", .11, is_baseline=True, split="unrelated")
        self.assertNotIn("comparison", record.record_view(self.repo)["capabilities"][0])
        self.measure(33, "newer", .93, baseline_id="reference")
        self.assertEqual(record.record_view(self.repo)["capabilities"][0]["comparison"][0], "newer")
        self.measure(34, "challenged", .34, "CHANGES", is_baseline=True, corrects_id="reference")
        self.assertNotIn("comparison", record.record_view(self.repo)["capabilities"][0])

    def test_decisive_comparison_reaches_all_three_writers(self):
        from sloop import plain, questions
        self.comparison()
        self.measure(30, "zz-rescue", .91, notes="Detail. " * 400)
        rv = record.record_view(self.repo)
        rows = sorted(rv["experiments"], key=lambda r: r["id"])
        rv["questions"] = [dict(id="q1", parent=None, question="Does it transfer?", suspended=False,
                                issues=[], dev_only=True, experiments=[r["id"] for r in rows], hypotheses=[],
                                claims=[], topics=[], work=[], objections={}, key_results=[])]
        question = questions.sources(rv)[0][2]
        group = plain._experiment_source("expgrp:cg:any", rows)[2]
        self.assertGreater(group["omitted"], 0)
        self.assertLessEqual(len(json.dumps(group["runs"])), 4400)
        for source in (question, group):
            selected = {r["id"]: r for r in source["runs"]}
            self.assertTrue({"zz-rescue", "reference", "disputed", "ongoing"} <= selected.keys())
            self.assertIn("Wrong control", str(selected["disputed"]))
            self.assertEqual(selected["ongoing"]["review_status"], "awaiting")
            self.assertEqual(selected["zz-rescue"]["arm"], "zz-rescue")
        prompt, _, _ = brief_evidence.shortlist(self.repo)
        self.assertIn("#exp-zz-rescue", prompt)
        write(self.p.hypotheses, [dict(id="H1", transitions=[dict(status="active", evidence_ids=[r["id"] for r in rows])])])
        context = briefing._grounding(self.repo)[0]
        for key in ("zz-rescue", "reference", "disputed", "ongoing"):
            self.assertIn(key, context)
        rows[-1]["metrics"]["score"] = .92
        updated = questions.sources(rv)[0][2]
        self.assertNotEqual(question["source_hash"], updated["source_hash"])
        self.assertNotEqual(question["runs"], updated["runs"])
        self.assertIn("0.92", str(updated["runs"]))

    def test_large_sweep_and_unrelated_baseline(self):
        from sloop import plain, questions
        from sloop.comparisons import select
        rows = [dict(id=f"run-{i:02d}", mode="exploration", evidence_status="current", is_baseline=i == 0,
                     primary_metric="score", metric_direction="max", metrics={"score":i/30}, notes="x"*110,
                     comparison_group="cg1", feasible=True) for i in range(30)]
        group = plain._experiment_source("expgrp:cg:test", rows)[2]
        self.assertIn("run-29", {r["id"] for r in group["runs"]})
        q = dict(id="question", parent=None, question="Improvement?", suspended=False, issues=[],
                 dev_only=True, experiments=[e["id"] for e in rows], hypotheses=[], claims=[], topics=[],
                 work=[], objections={}, key_results=[])
        rv = dict(questions=[q], knowledge=[], hypotheses=[], experiments=rows)
        before = questions.sources(rv)[0][2]
        rows[-1]["metrics"]["score"] = -10
        after = questions.sources(rv)[0][2]
        self.assertNotEqual(before["runs"], after["runs"])
        q["key_results"] = ["run-21"]
        self.assertIn("run-21", {r["id"] for r in questions.sources(rv)[0][2]["runs"]})
        self.measure(1, "own", .4, is_baseline=True)
        self.measure(2, "own-candidate", .9)
        self.measure(3, "unrelated", .6, is_baseline=True, split="test")
        self.assertEqual([x["id"] for x in select(list(self.rows().values()), 2)], ["own-candidate", "own"])


    def test_only_cleared_measurements_lead(self):
        self.comparison()
        rows = self.rows()
        self.assertEqual([r for r in rows if rows[r]["best_feasible"]], ["reviewed"])
        self.assertEqual(rows["disputed"]["review_status"], "disputed")
        self.assertEqual(rows["ongoing"]["review_status"], "awaiting")
        self.assertTrue(rows["ongoing"]["highest_observed"])
        prompt, anchors, _ = brief_evidence.shortlist(self.repo)
        comp = json.loads(prompt.splitlines()[-1])["experiments"][0]
        self.assertEqual([r["ref"] for r in comp["arms"][:2]], ["#exp-reviewed", "#exp-reference"])
        self.assertIn("Wrong control", str(comp["disputed"]))
        self.assertIn("0.99", str(comp["awaiting"]))
        self.assertTrue({"#exp-reviewed", "#exp-reference", "#exp-disputed", "#exp-ongoing"} <= anchors)
        self.loop.feed_add(dict(kind="step", team="t1", step=30, finalized=True, status="STEP_DONE",
                                verdicts=dict(bugs="OK", science="OK"), corrected={"science":[28]}))
        self.assertEqual([r for r, x in self.rows().items() if x["best_feasible"]], ["disputed"])

    def test_no_match_and_no_review(self):
        self.measure(1, "a", .9, None)
        self.measure(2, "b", .95, None)
        self.assertFalse(any(e["best_feasible"] for e in self.rows().values()))
        self.assertIn("No reviewed comparison yet", brief_evidence.shortlist(self.repo)[0])
        self.measure(3, "no-metric", .8, primary_metric="")
        self.measure(4, "no-direction", .9, metric_direction="")
        self.measure(5, "other-unit", 95, unit="percent")
        self.assertFalse(any(e["best_feasible"] for e in self.rows().values()))

    def test_unmatched_baseline_cannot_establish_improvement(self):
        self.measure(1, "other", .2, is_baseline=True)
        self.measure(2, "candidate", .6, is_baseline="false", baseline_id="own")
        self.measure(3, "own", .1, "CHANGES", is_baseline=True)
        self.assertFalse(self.rows()["candidate"]["is_baseline"])
        self.assertIn("No matched baseline", brief_evidence.shortlist(self.repo)[0])

    def test_review_owner_and_late_job(self):
        self.measure(6, "job", .85, None)
        self.measure(7, "other", .9, None)
        self.loop.feed_add(dict(kind="step", team="t2", step=7, finalized=True, status="STEP_DONE",
                                verdicts=dict(bugs="OK", science="OK"), results=["other"]))
        self.loop.feed_add(dict(kind="step", team="t1", step=10, launch_step=6, finalized=True, status="STEP_DONE",
                                verdicts=dict(bugs="OK", science="OK"), results=["job"]))
        rows = self.rows()
        self.assertEqual(rows["job"]["review_status"], "reviewed")
        self.assertNotEqual(rows["other"]["review_status"], "reviewed")
        self.assertFalse(rows["other"]["best_feasible"])

    def test_registration_tracks_reviewed_work_until_merge(self):
        wd = self.p.root / "teams" / "t1"
        wd.mkdir(parents=True)
        team = self.loop.team("t1")
        team.update(workdir=str(wd.relative_to(self.repo)), active=True, step=10, launch_step=6)
        reg = wd / "protocol.md"
        reg.write_text("Predictions")
        self.measure(6, "job", .85, None, mode="confirmation", registration=reg.name,
                     registration_sha256=hashlib.sha256(reg.read_bytes()).hexdigest(),
                     registration_verified="prospective_dispatch", hypothesis="Transfer", expected="yes")
        self.loop.feed_add(dict(kind="step", team="t1", step=10, launch_step=6, finalized=True,
                                verdicts=dict(bugs="OK", science="OK"), results=["job"]))
        def check(expected):
            self.loop.save()
            self.assertEqual(self.rows()["job"]["registration_state"], expected)
        check("verified")
        team.update(step=None, cp_steps=[10], launch_step=None)
        check("verified")
        team.update(step=11)
        check("verified")
        reg.write_text("Altered")
        check("changed")
        team.update(step=None)
        self.loop.st["checkpoint"] = dict(stage="reviews")
        check("missing")
        (self.repo / reg.name).write_text("Predictions")
        check("verified")

    def registered(self):
        self.reg = self.repo / "register.md"
        self.reg.write_text("A prediction, before observation.")
        sha = hashlib.sha256(self.reg.read_bytes()).hexdigest()
        self.p.milestones.write_text("## M1: Transfer\n- Status: done\n- Done when: [confirmation] Transfer works\n")
        for n in range(1, 6):
            self.measure(n, "m" + str(n), .01*n, mode="confirmation", registration="register.md",
                         registration_sha256=sha, registration_verified="prospective_prior_step",
                         expected="change", hypothesis="Transfer", milestone="M1")
        write(self.p.claims, [dict(id="c"+str(n), milestone="M1", status="supported", statement="Transfer",
            evidence=[dict(kind="result", ref="m"+str(n), mode="confirmation", t=n)],
            history=[dict(by="a", status="proposed"), dict(by="s", role="science", status="supported", t=n+2)])
            for n in range(1, 6)])
        write(self.p.knowledge, [dict(id="transfer", question="Does it transfer?", parent="", order=1,
                                      claims=["c1"], experiments=["m1"])])
        write(self.p.hypotheses, [dict(id="H1", statement="Transfer", status="active", transitions=[])])

    def test_one_read_then_immediate_recheck(self):
        self.registered()
        calls = Counter()
        read_bytes, read_text = Path.read_bytes, Path.read_text
        def count(fn):
            def read(path, *a, **kw):
                calls[path] += 1
                return fn(path, *a, **kw)
            return read
        with patch.object(Path, "read_bytes", count(read_bytes)), patch.object(Path, "read_text", count(read_text)):
            rv = record.record_view(self.repo)
        self.assertIn("pre-registered", rv["claims"]["c1"]["badges"])
        for path in (self.reg, self.p.claims, self.p.hypotheses, self.p.feed, self.p.results, self.p.knowledge):
            self.assertEqual(calls[path], 1, path)
        for reader in (briefing.briefing_view, brief_evidence.shortlist):
            calls.clear()
            with patch.object(Path, "read_bytes", count(read_bytes)), patch.object(Path, "read_text", count(read_text)):
                reader(self.repo)
            for path in (self.reg, self.p.claims, self.p.hypotheses, self.p.feed, self.p.results, self.p.knowledge):
                self.assertEqual(calls[path], 1, (reader.__name__, path))
        self.reg.write_text("A different test.")
        rv = record.record_view(self.repo)
        self.assertNotIn("pre-registered", rv["claims"]["c1"]["badges"])
        self.assertTrue(rv["claims"]["c1"]["needs_review"])
        self.assertEqual(rv["milestones"][0]["status"], "done")
        self.assertTrue(rv["milestones"][0]["evidence_warning"])
        self.assertIn("registration", str(rv["questions"][0]["alerts"]).lower())
        self.assertFalse(any(x["best_feasible"] for x in rv["experiments"]))

    def test_rollback_of_correction_does_not_reinstate_defect(self):
        self.measure(1, "original", .95)
        self.loop.feed_add(dict(kind="checkpoint", id=1))
        self.measure(2, "other-id", .30, corrects_id="original")
        self.loop.feed_add(dict(kind="rollback", to=1))
        self.measure(3, "replacement", .40)
        rows = self.rows()
        self.assertEqual(rows["other-id"]["evidence_status"], "rolled_back")
        self.assertFalse(rows["original"]["best_feasible"])
        self.assertFalse(rows["other-id"]["best_feasible"])
        self.assertNotIn("#exp-original", brief_evidence.shortlist(self.repo)[1])

    def test_knowledge_dependent_skills_and_story_recheck_content(self):
        from sloop import knowledge, slides_story
        self.registered()
        sources = knowledge.supported_sources(self.p)
        self.assertIn("c1", sources)
        previous = sources["c1"][2]
        with patch.object(slides_story, "read_story", return_value=""), patch.object(
                slides_story, "parse_story", return_value=dict(key_sources=["result:m1"], key_findings=[])):
            first = slides_story.story_record_fingerprint(self.repo)
            rows = jsonl_dicts(self.p.results)
            rows[0]["metrics"]["score"] = .95
            write(self.p.results, rows)
            self.assertNotEqual(knowledge.supported_sources(self.p)["c1"][2], previous)
            self.assertNotEqual(first, slides_story.story_record_fingerprint(self.repo))
            current = slides_story.story_record_fingerprint(self.repo)
            self.reg.write_text("Replacement")
            self.assertNotEqual(current, slides_story.story_record_fingerprint(self.repo))
            self.assertNotIn("c1", knowledge.supported_sources(self.p))
    def chart(self, *refs, mode="strict"):
        from sloop import viz
        (self.repo / "scores.csv").write_text("x\n1\n")
        return viz.audit_viz_provenance(self.repo, dict(title="Current", kind="data", sources=["scores.csv"],
            series=[dict(name="Score", experiments=list(refs), files=["scores.csv"])]),
            {}, ["scores.csv"], dict(mode=mode), prompt="Current quality")

    def test_chart_audit_checks_past_the_preview(self):
        for tail in ([dict(id="unrelated", corrects_id="x")], [dict(id="x_correction")],
                     [dict(id="x")], [dict(id="x", status="withdrawn")]):
            with self.subTest(tail=tail):
                rows = [dict(id="x")] + tail if tail[-1].get("status") != "withdrawn" else tail
                write(self.p.results, rows + [dict(id=f"filler-{i}") for i in range(81)])
                self.assertTrue(self.chart("x")["strict_failures"])
                self.assertTrue(self.chart("x", mode="historical")["warnings"])
                self.assertFalse(self.chart("x", mode="historical")["strict_failures"])
        self.assertTrue(self.chart("no-such-id")["strict_failures"])

    def test_saved_chart_cannot_outlive_its_evidence(self):
        from sloop import viz
        self.comparison()
        self.assertTrue(self.chart("disputed")["strict_failures"])
        self.assertTrue(self.chart("ongoing")["strict_failures"])
        good = self.chart("reference", "reviewed")
        self.assertEqual(good["integrity"], "verified")
        with patch.object(viz, "viz_dir", return_value=self.p.root / "chart"):
            viz._save_index(self.repo, dict(items=[dict(id="a", versions=1, version=1, **good)]))
            out = viz._ver_dir(self.repo, "a", 1)
            out.mkdir(parents=True)
            (out / "version.json").write_text(json.dumps(dict(good, v=1, kind="data")))
            rows = jsonl_dicts(self.p.results)
            rows[1]["metrics"]["score"] = .18
            write(self.p.results, rows)
            self.assertEqual(viz.viz_item_view(self.repo, "a")["integrity"], "warning")
            self.assertIn("evidence changed", viz.render_viz_frame_html(
                self.repo, "a", standalone=True)[1].lower())
            write(self.p.results, rows + [dict(id="fix", corrects_id="reviewed")])
            self.assertTrue(viz.viz_item_view(self.repo, "a")["stale"])
            self.assertTrue(viz.viz_list_view(self.repo)["items"][0]["stale"])
