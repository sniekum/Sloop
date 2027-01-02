"""The history updater is opt-in and pinned to published evidence, never live models."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_narrative import step, passage
from sloop import comparisons, narrative, plain, questions, reading, record, slides_story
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

    def test_revision_deterministic_slip_gets_targeted_repair_before_review(self):
        one, two = self.feed(step(1, summary="Trial 1 scored 4 of 10."), step(2, summary="Trial 2 improved."))
        prep = reading.prepare(self.repo, one, two, "story")
        state = {"w": 0, "r": 0}
        def scripted(model, prompt, *args):
            pieces = json.loads(prompt.split("## Pieces\n```json\n")[-1].split("\n```")[0])
            k = pieces[0]["key"]
            if model["name"] == "Reviewer":
                state["r"] += 1
                if state["r"] == 1:
                    return {"items": {k: {"pass": False, "answerable": 4, "clarity": 3, "accurate": True,
                                          "notes": "Mention the second trial too."}}}, ""
                return {"items": {k: {"pass": True, "answerable": 5, "clarity": 5, "accurate": True}}}, ""
            state["w"] += 1
            if state["w"] == 1:
                return {"items": {k: {"chapters": [passage(story="First trial scored 4 of 10.")]}} }, ""
            if state["w"] == 2:
                # Deterministic slip on Round 1 revision: unsupported number 999
                return {"items": {k: {"chapters": [passage(story="First trial scored 999 of 10.")]}} }, ""
            # Targeted repair receives its own draft + exact error and fixes it cleanly
            self.assertIn("999", json.dumps(pieces[0].get("earlier")))
            self.assertIn("unsupported numbers", pieces[0].get("notes", ""))
            return {"items": {k: {"chapters": [passage(story="First trial scored 4 of 10, and trial 2 improved.")]}} }, ""
        res = plain.generate_plain(self.repo, milestone=prep["scope"], call=scripted)
        self.assertEqual(res["written"], 1)
        self.assertEqual(state, {"w": 3, "r": 2})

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
            cache = json.loads(plain.plain_file(self.repo).read_text())
            raw = record.record_view(self.repo)
            view = reading.with_links(self.repo, raw, cache)
            self.assertNotIn("reading_links", raw)
            source = next(src for k, _, src, _ in questions.sources(view) if k == "part:C1")
            arc = source["curated_arc"]
            self.assertEqual([(x["id"], x["role"]) for x in arc], [("trial", "evidence")])
            cache["items"] = {"part:C1": dict(src=plain._hash(source), review={"pass": True},
                                              plain={"short_answer": "Reviewed comparison with chance."})}
            plain.plain_file(self.repo).write_text(json.dumps(cache))
            self.assertEqual(plain.plain_view(self.repo, raw)["items"]["part:C1"]["state"], "current")
            self.assertIn("Reviewed comparison with chance.", slides_story._build(self.repo, 0).read_text())
            reading.review_links(self.repo, ref, ref, {choices[0]["pin"]: False})
            self.assertNotIn("Reviewed comparison with chance.", slides_story._build(self.repo, 0).read_text())
            self.assertNotIn("reading_links", reading.with_links(
                self.repo, raw, json.loads(plain.plain_file(self.repo).read_text())))
            reading.review_links(self.repo, ref, ref, chosen)
            self.p.results.write_text(self.p.results.read_text().replace('"n": 2', '"n": 3'))
            self.assertNotIn("reading_links", reading.with_links(self.repo, record.record_view(self.repo), cache))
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

    def test_story_lint_compounds_ratios_and_derived_percentages(self):
        # Ordinary hyphenated English compounds and step/ratio numbers should warn rather than block Story batches.
        story_piece = {"chapters": [{
            "start": 1, "title": "Testing wider-training choices", "arc": "", "overview": "",
            "story": "A word-for-word sign-in check stayed no-cost while medium-sized runs caught 22 of 38 switches versus 15 of 38 on 192 prompts.",
        }]}
        res = plain.lint_plain_piece("story", story_piece, rules={}, known_ac=set(), known_hy=set())
        self.assertEqual(res["failures"], [])
        self.assertTrue(res["warnings"])

        # Undefined acronyms and internal IDs still hard-fail.
        bad_piece = {"chapters": [{
            "start": 1, "title": "Bad", "arc": "", "overview": "",
            "story": "Directive D036 ran XYZZY checks on OS-custody.",
        }]}
        bad = plain.lint_plain_piece("story", bad_piece, rules={}, known_ac=set(), known_hy=set())
        self.assertTrue(bad["failures"])

        # Derived percentages from supplied decimals and ratios pass _unsupported(), while invented percentages fail.
        group = [{"step": 10, "summary": "2 of 7 explanations passed; baseline kept 15/38.",
                  "measurements": [{"metrics": {"rate": 0.286, "hits": 15}, "denominator": 38}]}]
        self.assertEqual(narrative._unsupported("Roughly 29% passed while baseline reached 39%.", group, ""), [])
        self.assertIn("47%", narrative._unsupported("Actually 47% passed.", group, ""))

    def test_capability_split_broadcast_dedup_result_kind_and_claim_trap(self):
        from types import SimpleNamespace
        from sloop import collection, knowledge, questions
        self.assertEqual(record.plan_capability_split("### Capabilities\nC4\nUses: C2, C3"), (["C4"], ["C2", "C3"]))
        self.assertEqual(record.plan_capability_split("### Capabilities\nC4 (uses C2, C3, C4)"), (["C4"], ["C2", "C3"]))
        with self.assertRaises(ValueError):
            record.plan_capability_split("### Capabilities\nC4\nUses: C9", {"C2", "C3", "C4"})

        # collection._stamp preserves capabilities_uses and normalizes result_kind
        t = dict(step_capabilities=["C4"], step_capabilities_uses=["C2", "C3"], step_mode="exploration")
        row = dict(id="r-chk", result_kind="CHECK")
        collection._stamp(SimpleNamespace(team=lambda tid: t, st={"run_id": "run1"}), "t1", row, True, [])
        self.assertEqual((row["capabilities"], row["capabilities_uses"], row["result_kind"]),
                         (["C4"], ["C2", "C3"], "check"))

        # Broadcast-tagged runs (3+ capabilities) route to integration_results instead of duplicating onto C2/C3/C4.
        self.p.capabilities.write_text("## C1: Sites\n## C2: Routes\n## C3: Variables\n## C4: Equations\n")
        (self.p.record / "CLAIMS.md").write_text("")
        self.p.claims.write_text(json.dumps({"id": "c-one", "status": "supported", "statement": "A supported claim.",
                                             "evidence": [{"kind": "result", "ref": "r-narrow", "shows": "works"}]}) + "\n")
        self.p.results.write_text(
            json.dumps({"id": "r-narrow", "team": "t1", "step": 1, "mode": "exploration", "capabilities": ["C4"],
                        "metrics": {"score": 0.8}, "result_kind": "measurement"}) + "\n"
            + json.dumps({"id": "r-broad", "team": "t1", "step": 2, "mode": "exploration",
                          "capabilities": ["C2", "C3", "C4"], "metrics": {"score": 0.9}}) + "\n"
            + json.dumps({"id": "r-broad-new", "team": "t1", "step": 3, "mode": "exploration",
                          "capabilities": ["C2", "C3", "C4"], "metrics": {"score": 0.95}}) + "\n"
        )
        self.p.feed.write_text(
            json.dumps(step(1, run="run1", results=["r-narrow"], summary="Narrow C4 test.")) + "\n"
            + json.dumps(step(2, run="run1", results=["r-broad"], summary="Earlier integration test.")) + "\n"
            + json.dumps(step(3, run="run1", results=["r-broad-new"], summary="Newer integration test.")) + "\n"
        )
        rv = record.record_view(self.repo)
        by_cap = {c["id"]: c for c in rv["capabilities"]}
        self.assertEqual(by_cap["C4"]["results"], ["r-narrow"])
        self.assertEqual(by_cap["C4"]["shared_results"], ["r-broad-new", "r-broad"])
        self.assertEqual(by_cap["C2"]["results"], [])
        self.assertEqual(by_cap["C3"]["results"], [])
        self.assertEqual(rv["integration_results"], ["r-broad-new", "r-broad"])

        # Retiring questions must NEVER reactivate routine cl:* rewrites on capability-led projects.
        self.assertEqual(questions.planner_notes(self.p, None, False), [])
        self.assertEqual(rv["questions"], [])
        todo = plain._plain_todo(rv, plain.plain_sources(rv), {}, "", False)
        self.assertFalse(any(kind == "claim" for _, kind, *_ in todo))
        self.assertNotIn("Keep new question titles", "\n".join(knowledge.planner_lines(
            SimpleNamespace(record_on=lambda: True, p=self.p, repo=self.repo, st={"teams": {}}, agents={"planner": "p"}, R=lambda a, x: str(x)),
            proposal=self.p.root / "k.json",
        )))

    def test_three_layer_capability_lifecycle_and_conservative_legacy_recovery(self):
        self.p.capabilities.write_text("## C1: Find sites\n- Status: partial\n- Idea: Screen attention heads.\n- Approach: Gradient score.\n")
        self.p.claims.write_text(json.dumps({
            "id": "cl-1", "status": "supported", "statement": "Screening finds active heads.",
            "evidence": [{"kind": "result", "ref": "r1", "shows": "found 7 heads"}],
        }) + "\n")
        self.p.results.write_text(
            json.dumps({"id": "r1", "team": "t1", "step": 1, "mode": "exploration", "capabilities": ["C1"],
                        "metrics": {"score": 0.8}, "t": 100}) + "\n"
        )
        self.p.feed.write_text(json.dumps(step(1, run="run1", results=["r1"], summary="Initial screen.")) + "\n")
        rv = record.record_view(self.repo)
        c1_src = next(src for k, _, src, _ in plain.plain_sources(rv) if k == "part:C1")
        from sloop import questions
        dhash = questions.research_evidence_meta(rv, "part:C1")["design_hash"]

        # 1. Modern approved summary with cited_evidence stays visible (stale_evidence) when routine new current run arrives.
        (self.p.root / "plain.json").write_text(json.dumps({"items": {
            "part:C1": {
                "src": plain._hash(c1_src), "design_hash": dhash, "as_of": 100.0, "t": 100.0,
                "cited_evidence": ["r1"], "review": {"pass": True},
                "plain": {"title": "Find sites", "how_it_works": "Scores heads by gradient.",
                          "short_answer": "Works on dev.", "what_we_know": "Found 7 heads.",
                          "why_uncertain": "Dev only.", "whats_next": ""},
            }
        }}))
        with self.p.results.open("a") as f:
            f.write(json.dumps({"id": "r2", "team": "t1", "step": 2, "mode": "exploration", "capabilities": ["C1"],
                                "metrics": {"score": 0.85}, "t": 200}) + "\n")
        with self.p.feed.open("a") as f:
            f.write(json.dumps(step(2, run="run1", results=["r2"], summary="Second screen.")) + "\n")
        rv2 = record.record_view(self.repo)
        pv2 = plain.plain_view(self.repo, rv2)
        self.assertEqual(pv2["items"]["part:C1"]["state"], "stale_evidence")
        self.assertEqual(pv2["items"]["part:C1"]["plain"]["short_answer"], "Works on dev.")

        # 2. Failed confirmation run after as_of surfaces as contrary_since without erasing valid conceptual prose.
        with self.p.results.open("a") as f:
            f.write(json.dumps({"id": "r3", "team": "t1", "step": 3, "mode": "confirmation", "capabilities": ["C1"],
                                "feasible": False, "metrics": {"score": 0.2}, "t": 300}) + "\n")
        with self.p.feed.open("a") as f:
            f.write(json.dumps(step(3, run="run1", results=["r3"], summary="Confirmation failed.")) + "\n")
        rv3 = record.record_view(self.repo)
        pv3 = plain.plain_view(self.repo, rv3)
        self.assertEqual(pv3["items"]["part:C1"]["state"], "stale_evidence")
        self.assertTrue(any(c["id"] == "r3" for c in pv3["items"]["part:C1"].get("contrary_since") or []))

        # 3. Disputing cited evidence r1 invalidates What we've learned while preserving how_it_works (design_hash unchanged).
        with self.p.feed.open("a") as f:
            f.write(json.dumps(step(1, run="run1", results=["r1"], summary="Initial screen.",
                                    verdicts={"bugs": "OK", "science": "CHANGES"})) + "\n")
        rv4 = record.record_view(self.repo)
        pv4 = plain.plain_view(self.repo, rv4)
        self.assertEqual(pv4["items"]["part:C1"]["state"], "invalidated")
        self.assertIn("r1", pv4["items"]["part:C1"]["invalidated"])
        self.assertEqual(pv4["items"]["part:C1"]["plain"], {"how_it_works": "Scores heads by gradient."})

        # 4. Legacy summary without cited_evidence is conservatively suppressed when any linked run is disputed,
        #    and recovers as state="legacy" when linked evidence is clean.
        (self.p.root / "plain.json").write_text(json.dumps({"items": {
            "part:C1": {"src": "old-hash", "t": 90.0, "review": {"pass": True},
                        "plain": {"title": "Find sites", "short_answer": "Legacy.", "what_we_know": "Old.",
                                  "why_uncertain": "Old.", "whats_next": ""}}
        }}))
        self.assertNotIn("part:C1", plain.plain_view(self.repo, rv4)["items"])
        self.assertEqual(plain.plain_view(self.repo, rv2)["items"]["part:C1"]["state"], "legacy")

    def test_decoupled_stage1_outline_eras_pivots_and_deck_freshness(self):
        from sloop import slides, slides_story
        self.p.capabilities.write_text("## C1: Find sites\n- Status: partial\n- Idea: Screen heads.\n")
        self.p.results.write_text(json.dumps({"id": "r1", "team": "t1", "step": 1, "mode": "exploration", "metrics": {"score": 0.7}}) + "\n")
        self.p.feed.write_text(
            json.dumps(step(1, run="run1", results=["r1"], summary="Initial screen.", t=100)) + "\n"
            + json.dumps({"kind": "answer", "id": "q99", "agent": "planner", "t": 150,
                          "answer": "Pivot to 192 training sentences and defer fresh confirmation."}) + "\n"
            + json.dumps({"kind": "answer", "id": "q98", "agent": "t1-coder", "t": 160,
                          "answer": "Option 1: Sign in inside Docker"}) + "\n"
            + json.dumps(step(2, run="run1", results=[], summary="Launched expanded training study.", t=200)) + "\n"
            + json.dumps({"kind": "checkpoint", "id": 1, "run": "run1", "t": 250, "plan": "CONTINUE", "digest": "Pivoted."}) + "\n"
        )

        # 1. Stage 1 generate_outline writes story.md + storyline.json + outline-state.json WITHOUT creating deck.html
        fake_story = "\n".join([
            "```story",
            "## Readers\nOperators.", "## The audience question\nCan we find circuits?",
            "## The main point\nEarly screen works; expanded search is underway.",
            "## Key findings\n- Initial screen works.", "## The spine\n- Objective\n- System\n- Status",
            "## Running examples\nNames.", "## Terms\n- **head** (teach): attention unit.",
            "## Keep out of the main story\nPlumbing.", "## Slide budget\n6 slides.",
            "```",
            "```storyline",
            json.dumps({
                "main_point": "Early screen works; expanded search is underway.",
                "pieces": [{"id": "c1", "name": "Find sites", "role": "Screen heads", "milestones": [], "status": "partial"}],
                "concepts": [],
                "eras": [{"id": "era-screen", "title": "Initial screening phase", "date_range": "Jan 1",
                          "motivation": "We needed a cheap way to locate the relevant parts first.",
                          "question": "Can we screen heads?", "takeaway": "Yes, reached 0.7.", "status": "completed",
                          "evidence": ["result:r1"]}],
                "slides": [
                    {"id": "cover", "section": "system", "kind": "cover", "headline": "Finding Circuits", "sub": "Goal.", "beat": "system:cover", "teaches": [], "uses": [], "evidence": [], "numbers": [], "layout": "cover"},
                    {"id": "obj", "section": "system", "kind": "content", "headline": "Scientific Objective", "sub": "Test swaps.", "beat": "system:objective", "teaches": [], "uses": [], "evidence": [], "numbers": [], "layout": "cards"},
                    {"id": "c1-idea", "section": "system", "kind": "content", "headline": "C1 (Idea): Find Sites", "sub": "Screen heads.", "beat": "piece:c1:idea", "teaches": [], "uses": [], "evidence": [], "numbers": [], "layout": "cards"},
                    {"id": "c1-method", "section": "system", "kind": "content", "headline": "C1 (Method): Find Sites", "sub": "Score gradients.", "beat": "piece:c1:method", "teaches": [], "uses": [], "evidence": ["result:r1"], "numbers": [], "layout": "cards"},
                ],
            }),
            "```",
        ])
        model = {"kind": "claude", "name": "fake-writer", "ok": True}
        with patch.object(slides, "resolve_reporter_model", return_value=(model, "", "fake-writer", [])), \
                patch.object(slides, "slides_reviewer_model", return_value=(None, "", "")):
            res = slides.generate_outline(self.repo, call=lambda *a, **kw: (fake_story, ""), reason="manual")
        self.assertTrue(res["ok"])
        self.assertEqual(res["eras"], 1)
        self.assertFalse((self.p.slides / "deck.html").exists())
        self.assertTrue(slides_story.outline_state_file(self.repo).exists())

        # 2. Milestone-free outline_needs_refresh triggers on strategy_changed / design_changed / era_completed
        self.assertEqual(slides_story.outline_needs_refresh(self.repo, strategy_changed=False), (False, ""))
        self.assertEqual(slides_story.outline_needs_refresh(self.repo, strategy_changed=True), (True, "strategy_changed"))
        self.p.capabilities.write_text("## C1: Find sites\n- Status: partial\n- Idea: Updated gradient screen.\n")
        self.assertEqual(slides_story.outline_needs_refresh(self.repo), (True, "design_changed"))

        # 3. Deterministic era derivation from implementation slides skips dividers, roadmaps and planned slides
        derived = slides_story.storyline_eras({"slides": [
            {"id": "div", "section": "implementation", "kind": "divider", "beat": "impl:divider", "headline": "History"},
            {"id": "map", "section": "implementation", "kind": "content", "beat": "impl:roadmap", "headline": "Map"},
            {"id": "s1", "section": "implementation", "kind": "content", "beat": "impl:M1", "headline": "M1: Planted solved", "sub": "Solved planted."},
            {"id": "s2", "section": "implementation", "kind": "content", "beat": "impl:M2", "headline": "M2: Live failed", "sub": "Failed live."},
            {"id": "s3", "section": "implementation", "kind": "content", "beat": "impl:M3", "headline": "M3 (Planned): Future", "sub": "Planned, not yet run."},
        ]})
        self.assertEqual(len(derived), 1)
        self.assertEqual(len(derived[0]["beats"]), 2)
        self.assertTrue(derived[0]["derived"])

        # 4. Human planner pivots attach to Story chapters in live view and stay private in offline snapshots
        tl_live = narrative.view(self.repo)
        pivots = [d for a in tl_live["arcs"] for c in a["chapters"] for d in (c.get("decisions") or [])]
        self.assertEqual([d["id"] for d in pivots], ["q99"])
        self.assertEqual(len(tl_live["eras"]), 1)
        self.assertIn("a cheap way", tl_live["eras"][0]["motivation"])
        all_refs = {e["ref"] for a in tl_live["arcs"] for c in a["chapters"] for e in c["events"]}
        tl_snap = narrative.view(self.repo, included=all_refs)
        snap_pivots = [d for a in tl_snap["arcs"] for c in a["chapters"] for d in (c.get("decisions") or [])]
        self.assertEqual(snap_pivots, [])

        # 5. slides_view reports checkpoints_behind and outline_t
        (self.p.slides / "deck.html").write_text('<section class="slide" data-section="system" data-slide-id="cover"><h1>Hi</h1></section>')
        (self.p.slides / "versions.jsonl").write_text(json.dumps({"v": 1, "t": 120.0}) + "\n")
        sv = slides.slides_view(self.repo)
        self.assertEqual(sv["checkpoints_behind"], 1)
        self.assertGreater(sv["outline_t"], 0)

    def test_experiment_history_uses_published_result_ownership_before_paging(self):
        def chapter(ref, ids):
            event = dict(ref=ref, results=ids, step=7, t=3)
            return dict(ref=ref, title=ref.title(), events=[event])

        chapters = [chapter("a", ["a1", "a2"]), chapter("empty", []), chapter("b", ["b"])]
        timeline = dict(arcs=[dict(title="Whole", ref="a", chapters=chapters)],
                        eras=[dict(id="early", title="Early", chapter_refs=["a", "empty"])])
        sections, locations = index = narrative.experiment_index(timeline)
        self.assertEqual([s["key"] for s in sections], ["era:early", "other"])
        self.assertEqual([c["key"] for c in sections[0]["chapters"]], ["a"])
        self.assertEqual(locations["b"]["ref"], "b")
        self.assertEqual(narrative.experiment_index(dict(arcs=timeline["arcs"]))[0][0]["title"], "Whole")
        data = dict(on=True, experiments=[dict(id=k, step=7, group_key="cg:X" if k in ("a1", "b") else k)
                                         for k in ("b", "outside", "a1", "a2")])

        def page(scope, **kw):
            return record.slice_experiments(data, dict(scope=scope, **kw), index=index)

        first = page("era:early", limit=1)
        self.assertEqual(first["facets"]["total_all"], 2)
        self.assertEqual(first["experiments"][0]["story"]["ref"], "a")
        self.assertEqual(first["groups"][0]["total"], 2)  # comparison spans chapters
        self.assertEqual(page("a", offset=1)["experiments"][0]["id"], "a2")
        self.assertEqual(page("a", q="a1")["matching"], 1)
        self.assertEqual(page("a", q="outside")["matching"], 0)
        self.assertEqual(page("unassigned")["experiments"][0]["id"], "outside")
        self.assertEqual(page("stale")["experiments"], [])
        self.assertEqual(page("")["matching"], 4)
        self.assertNotIn("story", data["experiments"][0])

    def test_split_record_slices_step_grouping_and_objective_amendment(self):
        self.p.objective.write_text(
            "# Scientific objective\n\n## Question\nRecover circuits.\n\n"
            "## Rules\nEvery experiment is registered before it runs.\n\n"
            "## Out of scope, for now\n- Indirect-object identification (IOI) circuits.\n- Multi-modal vision models.\n"
        )
        self.p.capabilities.write_text("## C1: Find sites\n- Status: partial\n- Idea: Screen heads.\n")
        self.p.claims.write_text(json.dumps({
            "id": "cl-ioi", "status": "supported", "statement": "IOI sender heads transfer name choices.",
            "evidence": [{"kind": "result", "ref": "s10-c20-intact", "shows": "15 of 38"}],
        }) + "\n")
        # 2 distinct comparison groups on Step 10 + 10 exploratory unregistered runs + 1 clean ops check + 1 disputed ops check
        rows = [
            {"id": "s10-c20-base", "team": "t1", "step": 10, "run": "r1", "milestone": "", "mode": "exploration",
             "comparison_group": "d10-10-c20", "arm": "baseline", "is_baseline": True, "primary_metric": "switches", "metrics": {"switches": 13}},
            {"id": "s10-c20-intact", "team": "t1", "step": 10, "run": "r1", "milestone": "", "mode": "exploration",
             "comparison_group": "d10-10-c20", "arm": "intact", "primary_metric": "switches", "metrics": {"switches": 15}},
            {"id": "s10-c40-base", "team": "t1", "step": 10, "run": "r1", "milestone": "", "mode": "exploration",
             "comparison_group": "d10-10-c40", "arm": "baseline", "is_baseline": True, "primary_metric": "switches", "metrics": {"switches": 12}},
            {"id": "s10-c40-intact", "team": "t1", "step": 10, "run": "r1", "milestone": "", "mode": "exploration",
             "comparison_group": "d10-10-c40", "arm": "intact", "primary_metric": "switches", "metrics": {"switches": 14}},
            {"id": "d10-cleanup", "team": "t1", "step": 10, "run": "r1", "mode": "exploration", "result_kind": "check", "metrics": {"usd": 0, "exit": 0}},
            {"id": "d10-custody", "team": "t1", "step": 11, "run": "r1", "mode": "exploration", "result_kind": "check", "metrics": {"usd": 0, "exit": 1}},
        ] + [
            {"id": f"expl-{i}", "team": "t1", "step": i, "run": "r1", "mode": "exploration", "metrics": {"acc": 0.5}}
            for i in range(1, 10)
        ]
        self.p.results.write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.p.feed.write_text(
            json.dumps(step(10, run="r1", results=["s10-c20-base", "s10-c20-intact", "s10-c40-base", "s10-c40-intact", "d10-cleanup"],
                            summary="Tested sender replacement on C20 and C40.")) + "\n"
            + json.dumps(step(11, run="r1", results=["d10-custody"], summary="Custody check failed.",
                              verdicts={"bugs": "OK", "science": "CHANGES"})) + "\n"
        )

        # 1. Fast summary endpoint payload omits raw experiments list and detects both drift kinds
        summary = record.record_summary_view(self.repo)
        self.assertTrue(summary["summary_only"])
        self.assertNotIn("experiments", summary)
        self.assertEqual(summary["counts"]["experiments"], len(rows))
        drift_kinds = {d["kind"] for d in summary["objective_drift"]}
        self.assertEqual(drift_kinds, {"out_of_scope", "registration_policy"})

        # 2. draft_objective_amendment never mutates OBJECTIVE.md on disk
        before = self.p.objective.read_text()
        draft = record.draft_objective_amendment(self.repo)
        self.assertTrue(draft["ok"] and draft["changed"])
        self.assertEqual(self.p.objective.read_text(), before)
        self.assertIn("Scope update", draft["proposed"])
        self.assertIn("two-speed", draft["why"])

        # 3. slice_experiments clusters Step 10's 2 distinct cg: groups into step_groups while keeping separate groups,
        #    hides uneventful d10-cleanup, and keeps failing/disputed d10-custody visible.
        full = record.record_view(self.repo)
        sl = record.slice_experiments(full, {"limit": 50})
        self.assertEqual(sl["hidden_ops"], 1)
        returned_ids = {e["id"] for e in sl["experiments"]}
        self.assertNotIn("d10-cleanup", returned_ids)
        self.assertIn("d10-custody", returned_ids)
        self.assertEqual(len(sl["step_groups"]), 1)
        self.assertEqual(sl["step_groups"][0]["count"], 2)

        # 4. slice_experiment_detail & slice_records return clean scoped slices
        det = record.slice_experiment_detail(full, "s10-c20-intact")
        self.assertTrue(det["ok"])
        self.assertEqual({r["id"] for r in det["group_rows"]}, {"s10-c20-base", "s10-c20-intact"})
        recs = record.slice_records(full)
        self.assertIn("cl-ioi", recs["claims"])
        self.assertNotIn("experiments", recs)

    def test_scientific_record_protections_regression(self):
        """Regression checks for Bugs #1, #2, #3, #4, #9 from adversarial review."""
        from sloop import app_snapshot, slides, slides_story

        # Bug #1: Rejected replacement for an approved capability summary must NOT destroy the prior approved summary
        self.p.capabilities.write_text("## C1: Find sites\n- Status: partial\n- Idea: Screen attention heads.\n")
        self.p.results.write_text(json.dumps({"id": "r1", "run": "first", "team": "t1", "step": 1, "mode": "exploration",
                                              "capabilities": ["C1"], "metrics": {"score": 0.8}, "t": 100.0}) + "\n")
        self.p.feed.write_text(json.dumps(step(1, results=["r1"], summary="Screened heads.", t=100.0)) + "\n")
        rv1 = record.record_view(self.repo)
        dhash1 = questions.research_evidence_meta(rv1, "part:C1")["design_hash"]
        (self.p.root / "plain.json").write_text(json.dumps({"items": {
            "part:C1": {
                "src": "old-src-hash", "design_hash": dhash1, "as_of": 200.0, "cited_evidence": ["r1"],
                "review": {"pass": True, "answerable": 5, "clarity": 5, "accurate": True},
                "plain": {"title": "Find sites", "how_it_works": "Screens heads.", "short_answer": "Approved v1.",
                          "what_we_know": "Found active heads on r1.", "why_uncertain": "Dev only.", "whats_next": ""},
            }
        }}))
        def reject_replacement(model, prompt, *args):
            pieces = json.loads(prompt.split("## Pieces\n```json\n")[-1].split("\n```")[0])
            if model["name"] == "Reviewer":
                return {"items": {p["key"]: {"pass": False, "answerable": 2, "clarity": 2, "accurate": False,
                                             "notes": "Inaccurate replacement."} for p in pieces}}, ""
            return {"items": {p["key"]: {"title": "Find sites", "how_it_works": "Bad.", "short_answer": "Bad v2.",
                                         "what_we_know": "Bad v2.", "why_uncertain": "Bad.", "whats_next": ""} for p in pieces}}, ""
        plain.generate_plain(self.repo, milestone="chapters", call=reject_replacement)
        pv_after = plain.plain_view(self.repo, record.record_view(self.repo))
        self.assertIn("part:C1", pv_after["items"])
        self.assertEqual(pv_after["items"]["part:C1"]["plain"]["short_answer"], "Approved v1.")

        # Bug #2a: Deleting a cited experiment invalidates the conclusion even when no longer linked to the capability
        self.p.results.write_text(json.dumps({"id": "r2", "team": "t1", "step": 2, "mode": "exploration",
                                              "capabilities": ["C1"], "metrics": {"score": 0.9}, "t": 300.0}) + "\n")
        pv_del = plain.plain_view(self.repo, record.record_view(self.repo))
        self.assertEqual(pv_del["items"]["part:C1"]["state"], "invalidated")
        self.assertIn("r1", pv_del["items"]["part:C1"]["invalidated"])
        self.assertNotIn("what_we_know", pv_del["items"]["part:C1"]["plain"])

        # Bug #2b: Replacing capability method (design_ok=False) hides old how_it_works
        self.p.results.write_text(json.dumps({"id": "r1", "run": "first", "team": "t1", "step": 1, "mode": "exploration",
                                              "capabilities": ["C1"], "metrics": {"score": 0.8}, "t": 100.0}) + "\n")
        self.p.capabilities.write_text("## C1: Find sites\n- Status: partial\n- Idea: Completely new sparse probe method.\n")
        pv_method = plain.plain_view(self.repo, record.record_view(self.repo))
        self.assertIs(pv_method["items"]["part:C1"]["design_ok"], False)
        self.assertNotIn("how_it_works", pv_method["items"]["part:C1"]["plain"])

        # Bug #2c: Introducing a dispute on an older experiment (t=100 < legacy as_of=500) still invalidates legacy summary
        self.p.feed.write_text(json.dumps(step(1, results=["r1"], summary="Screened heads.", t=100.0,
                                               verdicts={"bugs": "OK", "science": "CHANGES"},
                                               objections={"science": ["Data leak."]})) + "\n")
        (self.p.root / "plain.json").write_text(json.dumps({"items": {
            "part:C1": {"src": "old-legacy", "t": 500.0, "as_of": 500.0, "review": {"pass": True},
                        "plain": {"title": "Find sites", "short_answer": "Legacy.", "what_we_know": "Old.",
                                  "why_uncertain": "Old.", "whats_next": ""}}
        }}))
        pv_leg = plain.plain_view(self.repo, record.record_view(self.repo))
        self.assertNotIn("part:C1", pv_leg["items"])

        # Bug #3: Rejected outline (validation errors or critic rejection) is NOT published, and concurrent human story.md edit is never overwritten
        self.p.slides.mkdir(parents=True, exist_ok=True)
        (self.p.slides / "story.md").write_text("## Readers\nHuman original.\n")
        bad_outline = "```story\n## Readers\nOverwritten.\n```\n```storyline\n" + json.dumps({
            "main_point": "Bad outline.",
            "pieces": [],
            "concepts": [],
            "slides": [
                {"id": "dup", "section": "system", "kind": "content", "headline": "One", "sub": "S", "evidence": ["claim:nonexistent"]},
                {"id": "dup", "section": "system", "kind": "content", "headline": "Two", "sub": "S", "evidence": []},
            ],
        }) + "\n```"
        model = {"kind": "claude", "name": "fake-writer", "ok": True}
        rev_model = {"kind": "agy", "name": "fake-critic", "ok": True}
        with patch.object(slides, "resolve_reporter_model", return_value=(model, "", "fake-writer", [])), \
                patch.object(slides, "slides_reviewer_model", return_value=(rev_model, "", "fake-critic")):
            res_bad = slides.generate_outline(
                self.repo,
                call=lambda m, *a, **kw: (bad_outline if m["name"] == "fake-writer" else '{"pass": false, "summary": "Needs work"}', ""),
                reason="manual",
            )
        self.assertFalse(res_bad["ok"])
        self.assertEqual((self.p.slides / "story.md").read_text(), "## Readers\nHuman original.\n")
        self.assertFalse((self.p.slides / "storyline.json").exists())
        self.assertFalse(slides_story.outline_state_file(self.repo).exists())

        # Concurrent human edit during outline generation is preserved
        good_outline = "```story\n## Readers\nModel draft.\n```\n```storyline\n" + json.dumps({
            "main_point": "Clean outline.",
            "pieces": [{"id": "c1", "name": "Find sites", "role": "Screen", "milestones": [], "status": "partial"}],
            "concepts": [],
            "slides": [
                {"id": "cover", "section": "system", "kind": "cover", "headline": "Clean Title", "sub": "Sub", "beat": "system:cover", "evidence": []},
                {"id": "c1-idea", "section": "system", "kind": "content", "headline": "C1 (Idea): Find Sites", "sub": "Sub", "beat": "piece:c1:idea", "evidence": []},
                {"id": "c1-method", "section": "system", "kind": "content", "headline": "C1 (Method): Find Sites", "sub": "Sub", "beat": "piece:c1:method", "evidence": []},
            ],
        }) + "\n```"
        def edit_during_call(m, *a, **kw):
            (self.p.slides / "story.md").write_text("## Readers\nHuman concurrent edit!\n")
            return good_outline, ""
        with patch.object(slides, "resolve_reporter_model", return_value=(model, "", "fake-writer", [])), \
                patch.object(slides, "slides_reviewer_model", return_value=(None, "", "")):
            res_race = slides.generate_outline(self.repo, call=edit_during_call, reason="manual")
        self.assertFalse(res_race["ok"])
        self.assertEqual((self.p.slides / "story.md").read_text(), "## Readers\nHuman concurrent edit!\n")

        # Bug #4: Unapplied proposal_decided awaiting checkpoint must NEVER leak into exported Story snapshots
        self.p.feed.write_text(
            json.dumps(step(1, run="r1", results=["r1"], summary="Initial screen.", t=100.0)) + "\n"
            + json.dumps({"kind": "proposal_decided", "id": "mp9", "approved": True, "t": 150.0,
                          "why": "SECRET_PENDING_RATIONALE", "receipts": [{"outcome": "pending"}]}) + "\n"
        )
        pub_feed = app_snapshot._published_feed(self.repo)
        self.assertNotIn("SECRET_PENDING_RATIONALE", json.dumps(pub_feed))
        snap_tl = narrative.view(self.repo, included={e["event_ref"] for e in pub_feed["entries"]},
                                 published_events=pub_feed["entries"])
        self.assertNotIn("SECRET_PENDING_RATIONALE", json.dumps(snap_tl))

        # Bug #9: Negated claim ("have not tried IOI") does not trigger drift, and mixed Out-of-scope bullets preserve unrelated restrictions verbatim
        self.p.objective.write_text(
            "# Objective\n\n## Out of scope, for now\n- IOI and proprietary data must wait for approval.\n"
        )
        self.p.claims.write_text(json.dumps({"id": "c-neg", "status": "supported", "statement": "We have not tried IOI."}) + "\n")
        self.assertEqual(record.objective_drift(self.repo), [])
        self.p.claims.write_text(json.dumps({"id": "c-pos", "status": "supported", "statement": "IOI sender circuits recovered."}) + "\n")
        draft = record.draft_objective_amendment(self.repo)
        self.assertTrue(draft["ok"] and draft["changed"])
        self.assertIn("proprietary data must wait for approval", draft["proposed"])
        self.assertTrue(draft["preserved_mixed"])
        self.assertTrue(draft["diff"])

    def test_outline_fail_closed_review_era_validation_and_pagination_beyond_200(self):
        """Regression checks for review Issues #2 (all 5 critic outcomes + era validation) and #4 (offset pagination >200)."""
        from sloop import slides, slides_story

        self.p.capabilities.write_text(
            "## C1: Find sites\n- Status: partial\n- Idea: Screen heads.\n"
            "- Approach: Validated via [key claim](#claim-c-real) and [direct run](#exp-r-direct).\n"
        )
        self.p.claims.write_text(json.dumps({
            "id": "c-real", "status": "supported", "statement": "Screening finds active heads.",
            "evidence": [{"kind": "result", "ref": "r-claim", "shows": "works"}],
        }) + "\n")
        self.p.results.write_text(
            "".join(json.dumps({
                "id": rid, "team": "t1", "step": i, "run": "r1", "mode": "exploration",
                "metrics": {"score": 0.5},
            }) + "\n" for i, rid in enumerate(["r-direct", "r-claim"] + [f"g-{n:03d}" for n in range(250)], 1))
        )
        self.p.feed.write_text(json.dumps(step(1, run="r1", results=["r-direct", "r-claim"], summary="Screen.")) + "\n")

        # Recorded CAPABILITIES.md #exp- and #claim- references attribute directly to C1
        rv = record.record_view(self.repo)
        c1 = next(c for c in rv["capabilities"] if c["id"] == "C1")
        self.assertTrue({"r-direct", "r-claim"} <= set(c1["results"]))

        # Issue #4: slice_experiments offset pagination reaches all 252 groups past the 200-group limit
        seen_keys = []
        offset = 0
        while True:
            page = record.slice_experiments(rv, {"offset": offset, "limit": 200})
            seen_keys.extend(g["key"] for g in page["groups"])
            if not page["has_more"]:
                break
            self.assertGreater(page["next_offset"], offset)
            offset = page["next_offset"]
        self.assertEqual(len(seen_keys), 252)
        self.assertEqual(len(set(seen_keys)), 252)

        # Issue #2: Era citing nonexistent claim fails check_storyline, and critic prompt sees era content
        valid_sl = {
            "main_point": "Screening finds heads cleanly.",
            "pieces": [{"id": "c1", "capability": "C1", "name": "Find sites", "role": "Screen", "milestones": [], "status": "partial"}],
            "concepts": [],
            "eras": [{
                "id": "era-1", "title": "Initial screening", "date_range": "Dec 2026",
                "question": "Which heads matter?", "takeaway": "Early screening found active heads.",
                "status": "completed", "evidence": ["claim:c-real"],
            }],
            "slides": [
                {"id": "cover", "section": "system", "kind": "cover", "headline": "Finding Active Heads", "sub": "Sub", "beat": "system:cover", "evidence": []},
                {"id": "objective", "section": "system", "kind": "content", "headline": "Scientific Objectives: Find Active Heads", "sub": "Sub", "beat": "system:objective", "evidence": []},
                {"id": "c1-idea", "section": "system", "kind": "content", "headline": "C1 (Idea): Find Sites", "sub": "Sub", "beat": "piece:c1:idea", "evidence": ["claim:c-real"]},
                {"id": "c1-method", "section": "system", "kind": "content", "headline": "C1 (Method): Find Sites", "sub": "Sub", "beat": "piece:c1:method", "evidence": ["result:r-direct"]},
            ],
        }
        summary_txt = slides_story.storyline_summary_text(valid_sl)
        self.assertIn("Eras:", summary_txt)
        self.assertIn("Early screening found active heads.", summary_txt)
        self.assertIn("claim:c-real", summary_txt)

        bad_era_sl = json.loads(json.dumps(valid_sl))
        bad_era_sl["eras"][0]["evidence"] = ["claim:does-not-exist"]
        chk_bad = slides_story.check_storyline(bad_era_sl, rv=rv, results=rv["experiments"], story_text="")
        self.assertFalse(chk_bad["ok"])
        self.assertTrue(any("does-not-exist" in e for e in chk_bad["errors"]))

        good_reply = "```story\n## Readers\nResearchers.\n```\n```storyline\n" + json.dumps(valid_sl) + "\n```"
        model = {"kind": "claude", "name": "fake-writer", "ok": True}
        rev_model = {"kind": "agy", "name": "fake-critic", "ok": True}
        self.p.slides.mkdir(parents=True, exist_ok=True)
        # Test all 5 critic outcomes: revise, pass:false, interrupted error, malformed response, explicit pass
        critic_cases = [
            ("explicit_revise", ({"decision": "revise", "summary": "Needs work"}, ""), False),
            ("explicit_pass_false", ({"pass": False, "summary": "Not ready"}, ""), False),
            ("interrupted", ("", "Reviewer timed out"), False),
            ("malformed_text", ("not valid json at all", ""), False),
            ("malformed_dict", ({"summary": "Forgot verdict"}, ""), False),
            ("explicit_approval", ({"decision": "pass", "pass": True, "summary": "Looks good"}, ""), True),
        ]
        for label, critic_resp, expect_ok in critic_cases:
            for f in (self.p.slides / "story.md", self.p.slides / "storyline.json", slides_story.outline_state_file(self.repo)):
                if f.exists():
                    f.unlink()
            seen_prompts = []
            def fake_call(m, prompt, *a, **kw):
                seen_prompts.append((m["name"], prompt))
                if m["name"] == "fake-writer":
                    return good_reply, ""
                return critic_resp
            with patch.object(slides, "resolve_reporter_model", return_value=(model, "", "fake-writer", [])), \
                    patch.object(slides, "slides_reviewer_model", return_value=(rev_model, "agy", "fake-critic")):
                res = slides.generate_outline(self.repo, call=fake_call, reason="manual")
            self.assertEqual(res["ok"], expect_ok, f"{label}: {res}")
            self.assertEqual((self.p.slides / "storyline.json").exists(), expect_ok, label)
            critic_prompt = next(p for nm, p in seen_prompts if nm == "fake-critic")
            self.assertIn("Early screening found active heads.", critic_prompt, label)

        # Project-wide curated capability attribution (bounded, storyline-backed)
        curated = reading.review_links(self.repo)
        self.assertTrue(any(lk["part"] == "C1" and lk["result"] in ("r-direct", "r-claim") for lk in curated["links"]))

        # Explicit save_curated_links validates live results & surfaces live review/evidence status
        saved = reading.save_curated_links(self.repo, [{
            "part": "C1", "result": "r-direct", "role": "win",
            "test": "Direct head screen recovers active sites",
            "why": "Demonstrates screening precision on the target benchmark.",
            "claim": "c-real",
        }])
        self.assertEqual(saved["saved"], 1)
        rv_cur = record.record_view(self.repo)
        reading.attach_links(rv_cur, json.loads(plain.plain_file(self.repo).read_text()), repo=self.repo)
        self.assertEqual(len(rv_cur.get("reading_links") or []), 1)
        self.assertTrue(rv_cur["reading_links"][0]["curated"])
        self.assertEqual(rv_cur["reading_links"][0]["evidence_status"], "current")
        self.assertEqual(rv_cur["reading_links"][0]["step"], 1)

    def test_curated_arc_informs_writer_shared_citations_retraction_and_search_groups(self):
        """Regression tests for review items #1 (curated_arc in writer), #3 (complete cg: search), and #4 (retraction + shared_context citations)."""
        self.p.capabilities.write_text(
            "## C1: Find sites\n- Status: partial\n- Idea: Screen heads.\n"
            "## C2: Trace routes\n- Status: partial\n- Idea: Separate direct and mediated routes.\n"
            "## C3: Align variables\n- Status: partial\n- Idea: Find compact directions.\n"
        )
        self.p.claims.write_text(
            json.dumps({"id": "cl-win", "status": "supported", "statement": "Joint screen found all sites.",
                        "evidence": [{"kind": "result", "ref": "r-early", "shows": "100%"}]}) + "\n"
            + json.dumps({"id": "cl-lim", "status": "supported", "statement": "Single screen missed interactions.",
                          "evidence": [{"kind": "result", "ref": "r-late", "shows": "0%"}]}) + "\n"
        )
        self.p.results.write_text(
            json.dumps({"id": "r-early", "team": "t1", "step": 2, "t": 200.0, "run": "r1", "mode": "exploration",
                        "metrics": {"score": 0.9}}) + "\n"
            + json.dumps({"id": "r-late", "team": "t1", "step": 5, "t": 500.0, "run": "r1", "mode": "exploration",
                          "metrics": {"score": 0.4}}) + "\n"
            + json.dumps({"id": "r-shared-1", "team": "t1", "step": 6, "t": 600.0, "run": "r1", "mode": "exploration",
                          "capabilities": ["C1", "C2", "C3"], "metrics": {"score": 0.7}}) + "\n"
            + json.dumps({"id": "cmp-base", "team": "t1", "step": 7, "t": 700.0, "run": "r1", "mode": "exploration",
                          "comparison_group": "g-switches", "arm": "baseline", "is_baseline": True,
                          "primary_metric": "switches", "metric_direction": "max", "metrics": {"switches": 10}}) + "\n"
            + json.dumps({"id": "cmp-special", "team": "t1", "step": 7, "t": 701.0, "run": "r1", "mode": "exploration",
                          "comparison_group": "g-switches", "arm": "unique_special_arm",
                          "primary_metric": "switches", "metric_direction": "max", "metrics": {"switches": 15}}) + "\n"
        )
        self.p.feed.write_text(
            json.dumps(step(2, run="r1", results=["r-early"], summary="Early test.", t=200.0)) + "\n"
            + json.dumps(step(5, run="r1", results=["r-late"], summary="Late limit.", t=500.0)) + "\n"
            + json.dumps(step(6, run="r1", results=["r-shared-1"], summary="Shared test.", t=600.0)) + "\n"
            + json.dumps(step(7, run="r1", results=["cmp-base", "cmp-special"], summary="Comparison.", t=700.0)) + "\n"
        )

        # Item #3: Searching for one arm of a cg: comparison returns the COMPLETE comparison group (including baseline)
        rv0 = record.record_view(self.repo)
        sl = record.slice_experiments(rv0, {"q": "unique_special_arm"})
        ret_ids = {e["id"] for e in sl["experiments"]}
        self.assertEqual(ret_ids, {"cmp-base", "cmp-special"})
        self.assertEqual(sl["matched_ids"], ["cmp-special"])
        self.assertEqual(sl["groups"][0]["total"], 2)

        # Item #1 & #4b: Curated links feed chronologically into writer prompt, and BOTH curated_arc & shared_context IDs survive _supplied_evidence_ids
        reading.save_curated_links(self.repo, [
            {"part": "C1", "result": "r-late", "role": "limit", "claim": "cl-lim",
             "test": "Later limit test", "why": "Showed boundary limit."},
            {"part": "C1", "result": "r-early", "role": "win", "claim": "cl-win",
             "test": "Early win test", "why": "Established joint screening."},
        ])
        seen_records = {}
        def fake_writer(model, prompt, *a, **kw):
            pieces = json.loads(prompt.split("## Pieces\n```json\n")[-1].split("\n```")[0])
            if model["name"] == "Reviewer":
                return {"items": {p["key"]: {"pass": True, "answerable": 5, "clarity": 5, "accurate": True} for p in pieces}}, ""
            out = {}
            for p in pieces:
                seen_records[p["key"]] = p["record"]
                cites = ["r-early", "cl-win"] if p["key"] == "part:C1" else (["r-shared-1"] if p["key"] == "part:C2" else [])
                out[p["key"]] = {
                    "title": p["record"].get("part", {}).get("name") or "Overview",
                    "how_it_works": "Screens sites cleanly.",
                    "short_answer": "Works on tests with clear limits.",
                    "what_we_know": ("Joint screening worked first, then revealed a later limit."
                                     if p["key"] == "part:C1" else "The shared test was inconclusive."),
                    "why_uncertain": "Development data only.",
                    "whats_next": "",
                    "cited_evidence": cites,
                }
            return {"items": out}, ""
        plain.generate_plain(self.repo, milestone="chapters", call=fake_writer)
        # Curated arc arrived in chronological order (step 2 before step 5)
        self.assertIn("curated_arc", seen_records["part:C1"])
        self.assertEqual([b["id"] for b in seen_records["part:C1"]["curated_arc"]], ["r-early", "r-late"])
        saved_items = json.loads(plain.plain_file(self.repo).read_text())["items"]
        self.assertEqual(saved_items["part:C1"]["cited_evidence"], ["r-early", "cl-win"])
        # Shared context ID on C2 was NOT silently discarded by _supplied_evidence_ids!
        self.assertEqual(saved_items["part:C2"]["cited_evidence"], ["r-shared-1"])
        self.assertIn("part:C1", questions.reviewed(self.repo, record.record_view(self.repo)))
        self.assertIn("Joint screening worked first", slides_story._build(self.repo, 0).read_text())

        # Item #4a: Retracting supporting claim cl-win marks the curated link stale AND invalidates part:C1 summary
        self.p.claims.write_text(
            json.dumps({"id": "cl-win", "status": "retracted", "statement": "Joint screen found all sites.",
                        "evidence": [{"kind": "result", "ref": "r-early", "shows": "100%"}]}) + "\n"
            + json.dumps({"id": "cl-lim", "status": "supported", "statement": "Single screen missed interactions.",
                          "evidence": [{"kind": "result", "ref": "r-late", "shows": "0%"}]}) + "\n"
        )
        rv_ret = record.record_view(self.repo)
        cache_now = json.loads(plain.plain_file(self.repo).read_text())
        reading.attach_links(rv_ret, cache_now, repo=self.repo)
        early_lk = next(lk for lk in rv_ret["reading_links"] if lk["result"] == "r-early")
        self.assertTrue(early_lk["interpretation_stale"])
        self.assertEqual(early_lk["claim_status"], "retracted")
        pv_ret = plain.plain_view(self.repo, rv_ret)
        self.assertEqual(pv_ret["items"]["part:C1"]["state"], "invalidated")
        self.assertIn("cl-win", pv_ret["items"]["part:C1"]["invalidated"])
        self.assertNotIn("part:C1", questions.reviewed(self.repo, record.record_view(self.repo)))
        self.assertNotIn("Joint screening worked first", slides_story._build(self.repo, 0).read_text())
