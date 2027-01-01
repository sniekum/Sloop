"""The history updater is opt-in and pinned to published evidence, never live models."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_narrative import step, passage
from sloop import comparisons, narrative, plain, questions, reading, record
from sloop.evidence import EvidenceSnapshot


class ReadingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.p = EvidenceSnapshot(self.repo).p
        self.p.root.mkdir()
        self.p.record.mkdir()
        self.p.objective.write_text("# Objective\nDo shortcuts help?")
        for mock in [patch.object(plain.cfg, "PLAIN_COLD_READ", False),
                     patch.object(plain, "plain_models", return_value=({"name":"Writer"}, {"name":"Reviewer"}))]:
            mock.start()
            self.addCleanup(mock.stop)
        self.calls = []
        self.bad = False

    def feed(self, *events):
        self.p.feed.write_text("".join(json.dumps(e)+"\n" for e in events))
        return [e["event_ref"] for e in EvidenceSnapshot(self.repo).events]

    def fake(self, model, prompt, *args):
        self.calls.append(prompt)
        pieces = json.loads(prompt.split("## Pieces\n```json\n")[-1].split("\n```")[0])
        def reply(piece):
            if model["name"] == "Reviewer":
                return {"pass": True, "answerable": 5, "clarity": 5, "accurate": True}
            if piece["kind"] == "experiment":
                return dict(question="Did it work?", takeaway="The shortcut failed.", why="The test was hard.")
            return {"chapters":[passage(story="There were 999 failures.") if self.bad else passage()]}
        return {"items":{i["key"]:reply(i) for i in pieces}}, ""

    def test_partial_window_retry_and_noop(self):
        one, two, three = self.feed(step(1), step(2), step(3, summary="Future discovery."))
        with self.assertRaises(ValueError):
            reading.prepare(self.repo, two, three)
        first = reading.prepare(self.repo, one, two)
        self.assertEqual(first["calls"], 2)
        self.assertFalse(self.calls)
        self.bad = True
        job = lambda: plain.generate_plain(self.repo, milestone=first["scope"], call=self.fake)
        self.assertEqual(job()["failed_stories"], 1)
        self.assertIn("unsupported numbers", self.calls[-1])
        self.assertNotIn("Future discovery", str(self.calls))
        self.assertEqual(reading.prepare(self.repo, one, two)["counts"]["failed"], 1)
        retry = narrative.view(self.repo)["ranges"][0]
        self.assertEqual(retry["retry_end"], two)
        self.assertIn("unsupported numbers", retry["reason"])
        self.bad = False
        self.assertEqual(job()["written"], 1)
        self.assertEqual(reading.prepare(self.repo, one, two)["calls"], 0)
        with self.assertRaisesRegex(ValueError, "changed"):
            job()
        up_to_date = reading.prepare(self.repo, one, two)
        self.assertEqual(plain.generate_plain(self.repo, milestone=up_to_date["scope"], call=self.fake)["written"], 0)
        page = narrative.view(self.repo)
        self.assertEqual(page["ranges"][0]["state"], "partial")
        self.assertEqual(page["arcs"][0]["chapters"][0]["sources"], [[one, two]])
        self.assertEqual(page["arcs"][0]["chapters"][1]["events"][0]["ref"], three)
        self.assertEqual(reading.prepare(self.repo, one, three)["counts"]["changed"], 1)

    def test_resume_only_unfinished_windows(self):
        refs = self.feed(*(step(i) for i in range(1, 26)))
        preview = reading.prepare(self.repo, refs[0], refs[-1], "story")
        self.assertEqual(preview["calls"], 6)
        first = plain.generate_plain(self.repo, milestone=preview["scope"], max_workers=1, call=self.fake,
                                     is_stopped=lambda: len(self.calls) >= 3, keep_job_on_stop=lambda: True)
        self.assertTrue(first["resumable"])
        self.assertEqual(first["written"], 1)
        resumed = plain.generate_plain(self.repo, resume=True, call=self.fake)
        self.assertEqual(resumed["written"], 2)
        self.assertEqual(len(self.calls), 7)
        self.assertEqual(resumed["history_update"]["turns"], 7)
        self.assertEqual(resumed["history_update"]["remaining"], 0)
        self.assertIn('"continuity":', self.calls[3])
        self.assertNotIn('"continuity":', self.calls[0])
        self.assertEqual(reading.prepare(self.repo, refs[0], refs[-1])["calls"], 0)

    def test_change_during_review_does_not_publish(self):
        one, = self.feed(step(1))
        first = reading.prepare(self.repo, one, one)
        def race(*args):
            self.p.objective.write_text("# Objective\nA different problem.")
            return self.fake(*args)
        result = plain.generate_plain(self.repo, milestone=first["scope"], call=race)
        self.assertIn("changed", result["error"])
        self.assertFalse(narrative.view(self.repo)["arcs"][0]["chapters"][0]["paragraphs"])
        with self.assertRaisesRegex(ValueError, "changed"):
            plain.generate_plain(self.repo, milestone=first["scope"], call=self.fake)

    def test_split_groups_controls_and_selection(self):
        rows = [dict(id="r"+str(n), run="first", step=1, team="t1", metrics={"cost":3}) for n in range(31)]
        for i,r in enumerate(rows[11:]):
            r.update(metrics={"score": i, "stays": 0 if i == 19 else 5}, arm="arm"+str(i),
                     primary_metric="score", metric_direction="max", comparison_group="trial")
        self.p.results.write_text("".join(json.dumps(r)+"\n" for r in rows))
        raw = self.p.results.read_bytes()
        first, = self.feed(step(1, results=[r["id"] for r in rows]))
        rv = record.record_view(self.repo)
        self.assertFalse(any(r["best_feasible"] for r in rv["experiments"]))
        summaries = [s for _, kind, s, _ in plain.all_sources(rv) if kind == "experiment"]
        self.assertEqual(sorted(len(s["runs"]) for s in summaries), [11,20])
        self.assertTrue(all("scope" in s and s["step_report"] for s in summaries))
        page = narrative.view(self.repo)
        self.assertEqual(page["arcs"][0]["chapters"][0]["events"][0]["comparisons"], ["r11"])
        preview = reading.prepare(self.repo, first, first)
        self.assertEqual(preview["counts"]["experiment"], 2)
        self.assertEqual(plain.generate_plain(self.repo, milestone=preview["scope"], call=self.fake)["written"], 3)
        self.assertEqual(reading.prepare(self.repo, first, first)["calls"], 0)
        self.assertEqual(self.p.results.read_bytes(), raw)

    def test_diagnostic_labels_require_exact_report_and_row(self):
        report = "The short diagnostic used 24 examples. Full evaluation used 179."
        src = dict(runs=[dict(id="probe", metrics={"stays":18})], step_report=report)
        item = dict(result="probe", metric="stays", quote=report.split(".")[0], label="Diagnostic of 24 examples")
        labels = plain._annotations(src, [dict(item, result="other"), dict(item, label="All 179"),
                                           dict(item, quote="A fabricated quote."), item])
        self.assertEqual([r["value"] for r in labels], [18])
        self.assertNotIn("quote", labels[0])
        self.assertNotIn("labels", src)

    def test_unranked_preview_preserves_cited_ties_regardless_of_registry_order(self):
        from random import Random
        rows = [dict(id=str(i), primary_metric="changes", metric_direction="max", ranking_unknown=True,
                     key_evidence=i in (0, 2, 19), is_baseline=i == 0, review_status="reviewed",
                     evidence_status="current", metrics={"changes": 14 if i in (3, 6) else 5 if i in (2, 4) else 0})
                for i in range(20)]
        for seed in range(10):
            Random(seed).shuffle(rows)
            self.assertEqual([r["id"] for r in comparisons.table_sample(rows)], ["0","3","6","2","4","19"])
            self.assertEqual(len(rows), 20)

    def test_conflicting_limits_and_known_shortcut(self):
        case = dict(_comparison=True, comparison_group="test", primary_metric="switches", run="A",
                    evidence_status="current", review_status="reviewed", is_baseline=False,
                    metric_direction="max", constraints={"unchanged":{"min":53}})
        rows = [dict(case, id="method", metrics={"switches":5, "unchanged":54}),
                dict(case, id="always", comparison_role="shortcut", metrics={"switches":14, "unchanged":0}),
                dict(case, id="average", is_baseline=True, metrics={"switches":5, "unchanged":56})]
        comparisons._mark_best_feasible(rows)
        self.assertEqual(rows[1]["eligible"], "control")
        self.assertFalse(rows[1]["best_feasible"])
        rows[1]["constraints"] = {"unchanged":{"min":2}}
        comparisons._mark_best_feasible(rows)
        self.assertTrue(all(r["ranking_unknown"] and not r["best_feasible"] for r in rows))

    def test_unexpected_reviewer_interruption_does_not_publish_or_reject_a_draft(self):
        ref, = self.feed(step(1))
        preview = reading.prepare(self.repo, ref, ref)
        def interrupted(model, *args):
            if model["name"] == "Reviewer":
                raise OSError("Temporary loss of connection")
            return self.fake(model, *args)
        result = plain.generate_plain(self.repo, milestone=preview["scope"], call=interrupted)
        self.assertFalse(result["ok"])
        self.assertEqual(result["history_update"]["turns"], 2)
        self.assertEqual(result["history_update"]["remaining"], 1)
        self.assertEqual(reading.prepare(self.repo, ref, ref)["counts"].get("missing"), 1)
        self.assertEqual(result["failed_stories"], 0)

    def test_history_yields_and_counts_interrupted_calls(self):
        refs = self.feed(*(step(n) for n in range(1,16)))
        preview = reading.prepare(self.repo, refs[0], refs[-1])
        self.p.state.write_text(json.dumps(dict(report_pending=dict(stage="plain", plain=True))))
        self.assertFalse(reading.live_due(self.p))
        with patch.object(plain, "REWRITES", plain.REWRITES + 1):
            with self.assertRaisesRegex(ValueError, "settings changed"):
                plain.generate_plain(self.repo, milestone=preview["scope"], call=self.fake)
        with patch.object(reading, "sock_path", return_value=self.p.state):
            result = plain.generate_plain(self.repo, milestone=preview["scope"], call=self.fake)
        self.assertFalse(result["ok"])
        self.assertEqual(result["history_update"]["turns"], 0)
        self.assertEqual(result["history_update"]["remaining"], 2)
        self.assertFalse(self.calls)
        self.p.state.write_text("{}")
        with patch.object(plain.cfg, "PLAIN_COLD_READ", True):
            post = reading.prepare(self.repo, refs[0], refs[-1])
            result = plain.generate_plain(self.repo, milestone=post["scope"], call=self.fake)
            self.assertEqual(result["history_update"]["turns"], len(self.calls))
            self.assertLessEqual(len(self.calls), post["max_calls"])

    def test_review_links_are_local_and_rechecked(self):
        self.p.capabilities.write_text("## C1: Compare\n- Success bar: Beat chance.\n")
        self.p.results.write_text(json.dumps(dict(id="trial", run="first", team="t1", step=1, metrics={"n":2}))+"\n")
        ref, = self.feed(step(1, results=["trial"]))
        links = dict(v=3, links={"s1":["part:C1","result:trial"]})
        with patch("sloop.slides.latest_navigation", return_value=links):
            choices = reading.review_links(self.repo, ref, ref)["links"]
            self.assertEqual(len(choices), 1)
            self.assertFalse(choices[0]["selected"])
            chosen = {choices[0]["pin"]:True}
            reading.review_links(self.repo, ref, ref, chosen)
            self.assertTrue(reading.review_links(self.repo, ref, ref)["links"][0]["selected"])
            self.assertFalse(record.record_view(self.repo)["capabilities"][0]["results"])
            self.p.results.write_text(self.p.results.read_text().replace('"n": 2', '"n": 3'))
            with self.assertRaisesRegex(ValueError, "changed"):
                reading.review_links(self.repo, ref, ref, chosen)

    def test_activity_search_and_lazy_step_details(self):
        from sloop.feed import feed_view
        rows = [dict(id=i, run="first", team="t1", step=1, metrics={"hits":3, "miss":0},
                     primary_metric="hits", comparison_group="x", metric_direction="max") for i in ("a","b")]
        self.p.results.write_text("".join(json.dumps(r)+"\n" for r in rows))
        ref, _ = self.feed(step(1, results=["a","b"]), step(2, verdicts=dict(science="CHANGES", bugs="OK"),
                           objections={"science":["Check the small population."]}))
        result = feed_view(self.repo, kind="issues", query="population Small", limit=1)
        self.assertEqual(result["matching"], 1)
        self.assertNotIn("tests", result["entries"][0])
        page = feed_view(self.repo, around=ref)
        entry = next(e for e in page["entries"] if e["event_ref"] == ref)
        self.assertEqual(entry["tests"][0]["total"], 2)

    def test_earlier_wording_only_restores_matching_approved_sources(self):
        ref, = self.feed(step(1))
        for _ in range(2):
            plain.generate_plain(self.repo, milestone="timeline", force=True, call=self.fake)
        key = "story:"+ref
        prior = reading.previous_version(self.repo, key)
        self.assertTrue(prior["token"])
        self.assertTrue(reading.previous_version(self.repo, key, prior["token"])["restored"])
        self.feed(step(1, summary="Changed observation."))
        with self.assertRaises(ValueError):
            reading.previous_version(self.repo, key, prior["token"])

    def test_show_extremes_and_ties_without_ranking(self):
        rows = [dict(id=f"r{i}", metrics={"score":a,"stays":b}, primary_metric="score",
                     metric_direction="max", ranking_unknown=True, is_baseline=i==0,
                     evidence_status="current", review_status="reviewed")
                for i,(a,b) in enumerate([(0,58),(5,58),(5,58),(1,56),(0,58),(14,0),(14,0),(0,58)])]
        for data in (rows, list(reversed(rows))):
            sample = comparisons.table_sample(data)
            self.assertLessEqual(len(sample), 6)
            self.assertTrue({"r0","r1","r2","r5","r6"} <= {r["id"] for r in sample})
            self.assertFalse(any(r.get("best_feasible") for r in sample))

    def test_objective_only_overview_needs_reviewed_evidence(self):
        row = dict(id="r", metrics=dict(score=4), review_status="awaiting", evidence_status="current")
        view = dict(goals="Test the rule", experiments=[row])
        self.assertEqual(questions.sources(view), [])
        row["review_status"] = "reviewed"
        overview, = questions.sources(view)
        self.assertEqual(overview[2]["recent"][0]["id"], "r")
        self.assertTrue(overview[2]["project_overview"])

    def test_required_metric_and_number_provenance(self):
        metrics = {str(i):i for i in range(20)}
        metrics["stays"] = 0
        arm = comparisons.compact_arm(dict(primary_metric="9", metrics=metrics, denominator=14,
                                            constraints={"stays":{"min":3}}))
        self.assertEqual(arm["metrics"]["stays"], 0)
        events = [dict(step=678, summary="Five switches.", measurements=[arm])]
        src = dict(events=events, preceding="Earlier there were 27.")
        text = "Step 678 caught 5 of 14. Previously 27."
        self.assertIsNone(narrative.clean(src, dict(chapters=[passage(story=text)])))
        self.assertTrue(narrative.clean(src, dict(chapters=[passage(story=text, uses_preceding=True)])))
        self.assertIsNone(narrative.clean(src, dict(chapters=[passage(story="It caught 678.")])))

    def test_comparison_labels_slide_fallbacks_and_narrative_search(self):
        from sloop import slides
        self.p.capabilities.write_text("## C1: Find sites\n- Status: partial\n- Idea: Screen heads.\n")
        self.p.claims.write_text(json.dumps(dict(id="m12-ioi-raw-slug", statement="Raw slug claim about switches.",
                                                 status="supported", history=[dict(status="supported", t=10)])) + "\n")
        self.p.results.write_text("\n".join(json.dumps(r) for r in [
            dict(id="r1", team="t1", step=1, run="first", comparison_group="d220-1-alpha_check", primary_metric="score",
                 metric_direction="max", metrics={"score": 1}),
            dict(id="r2", team="t1", step=1, run="first", comparison_group="d220-1-alpha_check", primary_metric="score",
                 metric_direction="max", metrics={"score": 2}),
            dict(id="r3", team="t1", step=1, run="first", comparison_group="d220-1-beta_check", primary_metric="score",
                 metric_direction="max", metrics={"score": 3}),
            dict(id="r4", team="t1", step=1, run="first", comparison_group="d220-1-beta_check", primary_metric="score",
                 metric_direction="max", metrics={"score": 4}),
        ]) + "\n")
        ref, = self.feed(step(1, results=["r1", "r2", "r3", "r4"], summary="Two distinct comparisons on switches."))
        self.p.slides.mkdir(parents=True, exist_ok=True)
        (self.p.slides / "deck.html").write_text(
            '<section class="slide" data-slide-id="c1-idea"><h2>C1 (Idea): Find sites</h2><p>Switches explained.</p></section>'
            '<section class="slide" data-slide-id="status"><h2>System Status</h2><p>C1 works on dev.</p></section>'
        )
        (self.p.slides / "storyline.json").write_text(json.dumps(dict(
            main_point="Agents test switches across two tasks.",
            pieces=[dict(id="c1", name="Find sites", capability="C1")],
            slides=[
                dict(id="c1-idea", section="system", headline="C1 (Idea): Find sites", sub="Screens heads for switches."),
                dict(id="status", section="status", headline="System Status", sub="C1 works on dev examples."),
            ],
        )))
        nav = slides.latest_navigation(self.repo)
        self.assertEqual(nav["summaries"]["main_point"], "Agents test switches across two tasks.")
        self.assertEqual(nav["summaries"]["parts"]["C1"][0]["sub"], "Screens heads for switches.")
        self.assertEqual(nav["summaries"]["status"][0]["sub"], "C1 works on dev examples.")

        (self.p.root / "plain.json").write_text(json.dumps({"items": {
            "story:" + ref: {
                "refs": [ref], "t": 100, "review": {"pass": True},
                "plain": {"chapters": [{"start": 1, "title": "Agents test switches", "story": "Clean story about switches.", "arc": "", "overview": ""}]},
            }
        }}))
        tl = narrative.view(self.repo)
        ev = tl["arcs"][0]["chapters"][0]["events"][0]
        self.assertEqual(tl["main_point"], "Agents test switches across two tasks.")
        self.assertEqual(len(ev.get("comparison_labels") or {}), 2)
        self.assertIn("Alpha check", ev["comparison_labels"].values())

        hits = record.search_project(self.repo, "switches", include_private=True)["hits"]
        self.assertTrue(any(h["kind"] == "story" and h["target"] == "story:" + ref for h in hits))
        self.assertIn(hits[0]["kind"], ("story", "slide", "capability", "question"))
        cl_hit = next(h for h in hits if h["kind"] == "claim")
        self.assertNotEqual(cl_hit["title"], "m12-ioi-raw-slug")
        # Public agent search stays untouched (no story items, raw claim ID preserved)
        pub = record.search_project(self.repo, "switches", include_private=False)["hits"]
        self.assertFalse(any(h["kind"] == "story" for h in pub))
