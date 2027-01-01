"""Timeline checks with public reports, synthetic results and a local writer stub."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from sloop import narrative, plain, questions
from sloop.evidence import EvidenceSnapshot
from sloop.summary_util import stable_hash


def step(n, **overrides):
    return dict(dict(kind="step", run="first", team="t1", step=n, finalized=True, t=n,
                     summary=f"Trial {n} was inconclusive.", verdicts=dict(bugs="OK", science="OK")), **overrides)


def passage(n=1, title="A promising shortcut failed", story="The shortcut failed on longer examples.", **extras):
    return dict(start=n, title=title, story=story, **extras)


class NarrativeTests(unittest.TestCase):
    def test_chapter_context_uses_objective_and_keeps_fingerprints_local(self):
        cap = dict(id="C1", name="A faster search", status="done", verified=False)
        record = dict(goals="Cut costs.", capabilities=[cap])
        def source():
            return next(questions._part_sources(record, {}))[2]
        src = source()
        self.assertIn("verification outstanding", src["part"]["status"])
        cap["verified"] = True
        self.assertEqual(source()["part"]["status"], "done")
        record["goals"] = "Cut latency."
        self.assertNotEqual(src["source_hash"], source()["source_hash"])
        story = dict(events=[dict(summary="Tried a shortcut.", source="opaque")])
        prompt = plain._prompt_pieces([dict(kind="story", record=story), dict(kind="research", record=src)])
        self.assertIn("Tried a shortcut.", prompt)
        self.assertNotIn("opaque", prompt)
        self.assertNotIn("source_hash", prompt)
        self.assertEqual(story["events"][0]["source"], "opaque")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.p = EvidenceSnapshot(self.repo).p
        self.p.root.mkdir()
        (self.repo / 'research/OBJECTIVE.md').parent.mkdir(exist_ok=True)
        (self.repo / 'research/OBJECTIVE.md').write_text("# Question\nCan a shorter rule do as well?\n")

    def snapshot(self, feed, rows=None):
        return EvidenceSnapshot(self.p, feed=feed, rows=rows or [], state={})

    def publish(self, snapshot, *parts):
        key, _, src, _ = narrative.sources(snapshot)[0]
        item = dict(src=stable_hash(src), event_count=len(src["events"]), review={"pass": True},
                    plain={"chapters": list(parts)})
        plain.plain_file(self.repo).write_text(json.dumps({"items": {key: item}}))

    def test_citations_are_local_to_a_passage_and_require_exact_units(self):
        row = dict(id="x", run="first", team="t1", step=1, primary_metric="right", unit="cases", metrics={"right":4})
        snap = self.snapshot([step(1, results=["x"], assignment=dict(kind="expected", excerpt="Five")),
                              step(2)], [row])
        src = narrative.sources(snap)[0][2]
        self.assertIn("predicted_before_launch", src["events"][0])
        cite = dict(position=1, result="x", metric="right", unit="cases", value=4)
        def check(c):
            return narrative.clean(src, {"chapters":[passage(citations=[c]),passage(2)]})
        self.assertTrue(check(cite))
        for change in (dict(position=2),dict(result="y"),dict(metric="wrong"),dict(unit="percent"),dict(value=5)):
            self.assertFalse(check(dict(cite, **change)))
        # Actionable diagnostic reports the exact expected value & unit, and normalizes unrecorded units / close floats / GPT-2
        errs = []
        self.assertIsNone(narrative.clean(src, {"chapters": [
            passage(citations=[dict(cite, unit="percent")]), passage(2),
        ]}, errs))
        self.assertTrue(errs and "x" in errs[0] and "unit='cases'" in errs[0])
        row_f = dict(id="xf", run="first", team="t1", step=1, arm="C40", denominator=32, primary_metric="wins", metrics={"wins": 1})
        snap_f = self.snapshot([step(1, results=["xf"], summary="Scored 1885 of 3195."), step(2)], [row_f])
        src_f = narrative.sources(snap_f)[0][2]
        # 1/32 = 3.125% -> 3% accepted; 100% from count=1 rejected; 40 from arm="C40" rejected
        ok_f = narrative.clean(src_f, {"chapters": [
            passage(story="GPT-2 scored 1,885 of 3,195 and had 3% accuracy.",
                    citations=[dict(position=1, result="xf", metric="wins", unit="cases", value=1)]),
            passage(2),
        ]})
        self.assertIsNotNone(ok_f)
        self.assertEqual(ok_f["chapters"][0]["citations"][0]["unit"], "")
        self.assertIsNone(narrative.clean(src_f, {"chapters": [passage(story="It had 100% accuracy."), passage(2)]}))
        self.assertIsNone(narrative.clean(src_f, {"chapters": [passage(story="The model succeeded in 40 cases."), passage(2)]}))

    def test_correction_withdraws_one_passage_and_retains_neighbors(self):
        snap = self.snapshot([step(1), step(2)])
        batch, src, _ = next(narrative._windows(snap))
        parts = narrative.clean(src, dict(chapters=[passage(),passage(2, story="Another check.")]))
        item = dict(review={"pass":True}, plain=parts, refs=[e["ref"] for e in batch], src=stable_hash(src), pins=narrative.pins(src, parts))
        src["events"][0]["summary"] = "Correction."
        kept = list(narrative._passages(batch, src, item))
        self.assertEqual(kept[0][0]["story"], "")
        self.assertIn("earlier", kept[0][1][0])
        self.assertEqual(kept[1][0]["story"], "Another check.")

    def test_reviewed_restart_keeps_arc_and_marks_boundary(self):
        snap = self.snapshot([step(1),step(1,run="new")])
        items = {key:dict(src=stable_hash(src),review={"pass":True},plain=dict(chapters=[passage(continue_run=True)]))
                 for key,_,src,_ in narrative.sources(snap)}
        plain.plain_file(self.repo).write_text(json.dumps({"items":items}))
        page = narrative.view(self.repo,snapshot=snap)
        self.assertEqual(len(page["arcs"]),1)
        self.assertTrue(page["arcs"][0]["chapters"][-1]["events"][0]["restart"])

    def test_intent_and_predecessor_are_scoped_to_published_work(self):
        import hashlib
        self.p.directives.mkdir()
        path = self.p.directives / "D7-t1.md"
        text = ("### In plain words\nWhy did the shortcut fail?\n"
                "We need to know whether order matters.\n### Instructions\nPRIVATE\n")
        assignment = dict(file=path.name, sha256=hashlib.sha256(text.encode()).hexdigest())
        events = [step(1, directive="D7", assignment=assignment),
                  step(2, team="t2", directive="D7"), step(3, directive="D7", assignment=assignment)]
        snap = self.snapshot(events)
        src0 = narrative.sources(snap)[0][2]
        path.write_text(text)
        src = narrative.sources(snap)[0][2]
        self.assertEqual(src["events"][0]["purpose"]["summary"], "We need to know whether order matters.")
        self.assertEqual(src["events"][2]["purpose_at"], 1)
        self.assertEqual(src["events"][2]["follows_position"], 1)
        self.assertNotIn("follows_position", src["events"][1])
        self.assertNotIn("PRIVATE", json.dumps(src))
        self.assertTrue(narrative.matches(src, stable_hash(narrative._without_purpose(src0))))
        page = narrative.view(self.repo, snapshot=snap)
        c = page["arcs"][0]["chapters"][0]
        self.assertEqual(c["title"], "Why did the shortcut fail?")
        first, other, last = c["events"]
        self.assertNotIn("prior_ref", other)
        self.assertEqual(last["prior_ref"], first["ref"])
        limited = narrative.view(self.repo, snapshot=snap, included={last["ref"]})
        self.assertNotIn(first["ref"], json.dumps(limited))
        path.write_text(text.replace("shortcut", "other method"))
        self.assertNotIn("purpose", narrative.sources(snap)[0][2]["events"][0])

    def test_dates_are_from_published_steps_not_the_last_rewrite_or_run_log(self):
        from sloop import record
        self.p.capabilities.write_text("## C1: Generalize\n- Idea: Test unseen examples.\n")
        data = [step(1, results=["r"]), step(2, capabilities=["C1"]),
                step(3, capabilities=["C1"], finalized=False)]
        row = dict(id="r", run="first", step=1, team="t1", capabilities=["C1"], t=90)
        rv = record.record_view(self.repo, snapshot=self.snapshot(data, [row]))
        self.assertEqual(rv["capabilities"][0]["last_progress_t"], 2)
        self.assertEqual(rv["experiments"][0]["progress_t"], 1)
        self.assertEqual(rv["experiments"][0]["t"], 90)

    def test_full_chapter_heading(self):
        long = "The simpler rule " + "only matched the main method on short sentences " * 3 + "with two names."
        snap = self.snapshot([step(1, summary=long + " A separate sentence.")])
        chapter = narrative.view(self.repo, snapshot=snap)["arcs"][0]["chapters"][0]
        self.assertEqual(chapter["title"], long)
        self.assertFalse(narrative.clean(narrative.sources(snap)[0][2], {"chapters":[passage(title="The simpler rule…")]}))

    def test_closed_boundary_survives_new_events(self):
        early = self.snapshot([step(1), step(2)])
        self.publish(early, passage(), passage(2, "A new lead"))
        late = self.snapshot([step(i) for i in range(1, 4)])
        key, _, src, _ = narrative.sources(late)[0]
        item = json.loads(plain.plain_file(self.repo).read_text())["items"][key]
        prior = narrative.prior_chapters(src, item)
        self.assertEqual(len(prior), 2)
        self.assertIsNone(narrative.revise(src, {"chapters":[passage(), passage(3)]}, prior))
        fresh = narrative.revise(src, {"chapters":[passage(title="Rewritten"), passage(2, "A different lead")]}, prior)
        self.assertEqual(fresh["chapters"][0], prior[0])
        self.assertEqual(fresh["chapters"][1]["title"], "A different lead")
        src["events"][0]["summary"] = "Corrected."
        self.assertFalse(narrative.prior_chapters(src, item))

    def test_finalized_only_and_rollback(self):
        feed = [step(1, record=["SECRET"]), dict(kind="checkpoint", run="first", id=2, digest="Try again."),
                step(2), dict(kind="rollback", run="first", to=2), step(2, summary="Later trial."),
                step(3, finalized=False), dict(kind="ask", question="SECRET")]
        snap = self.snapshot(feed)
        page = narrative.view(self.repo, snapshot=snap)
        chapters = page["arcs"][0]["chapters"]
        self.assertEqual([e["ref"] for c in chapters for e in c["events"]],
                         [snap.timeline.refs[i] for i in (0, 1, 4)])
        self.assertNotIn("SECRET", str(page) + str(narrative.sources(snap)))
        damaged = self.snapshot(feed + [dict(kind="rollback", run="first", to=77)])
        self.assertTrue(narrative.view(self.repo, snapshot=damaged)["warning"])

    def test_partition_numbers_and_disagreement(self):
        snap = self.snapshot([step(1, summary="It switched 2 of 14 answers."),
                              step(2, team="t2", verdicts=dict(science="CHANGES", bugs="OK"),
                                   objections={"science":["The comparison mixed two groups."]})])
        source = narrative.sources(snap)[0][2]
        self.assertIn("mixed two groups", str(source))
        for parts in ([], [passage(2)], [passage(), passage()], [passage(True)], [passage(1, title="")],
                      [passage(1, arc="A new direction")], [passage(1), passage(2, title="", arc="New arc", overview="Overview.")],
                      [passage(1, story="It switched 999 answers.")],
                      [passage(1), passage(2, story="It switched 14 answers.")]):
            self.assertIsNone(narrative.clean(source, {"chapters":parts}))
        # Continuing the same chapter with an untitled follow-up passage inside a batch works cleanly
        cont = narrative.clean(source, {"chapters": [passage(1, story="It switched 2 of 14 answers."),
                                                     passage(2, title="", story="The comparison mixed two groups.")]})
        self.assertIsNotNone(cont)
        self.publish(snap, *cont["chapters"])
        cont_ch = narrative.view(self.repo, snapshot=snap)["arcs"][0]["chapters"]
        self.assertEqual(len(cont_ch), 1)
        self.assertEqual(len(cont_ch[0]["paragraphs"]), 2)
        self.publish(snap, passage(1, story="It switched 2 of 14 answers.", arc="First tests", overview="A trial."),
                     passage(2, arc="A new test", overview="We tried a different test."))
        arcs = narrative.view(self.repo, snapshot=snap)["arcs"]
        self.assertEqual([a["title"] for a in arcs], ["First tests", "A new test"])
        self.assertEqual(arcs[-1]["chapters"][0]["events"][0]["objections"], ["science"])
        export = narrative.view(self.repo, snapshot=snap, included={snap.events[1]["event_ref"]})
        self.assertNotIn("switched", str(export))
        self.assertNotIn("A new test", str(export))

    def test_corrections_and_late_arrivals(self):
        first = step(1, results=["r"])
        row = dict(id="r", run="first", team="t1", step=1, metrics={"score":0.5})
        self.publish(self.snapshot([first], [row]), passage())
        def read(rows):
            snap = self.snapshot([first, step(2, team="t2")], rows)
            return narrative.view(self.repo, snapshot=snap)["arcs"][0]["chapters"]
        chapters = read([row])
        self.assertEqual(chapters[0]["paragraphs"], [passage()["story"]])
        self.assertEqual(chapters[1]["events"][0]["step"], 2)
        self.assertFalse(read([dict(row, metrics={"score":0.8})])[0]["paragraphs"])
        self.assertTrue(read([])[0]["events"][0]["changed"])
        self.assertFalse(read([row, row])[0]["events"][0]["results"])

    def test_recent_budget_and_run_boundary(self):
        snap = self.snapshot([step(n) for n in range(1, 42)] + [step(1, run="next")])
        sources = narrative.sources(snap)
        self.assertEqual(len(sources), 6)
        self.assertEqual(sources[-1][2]["preceding"], "")
        self.assertEqual(plain._plain_todo({}, sources, {}, "", False), sources[-2:])
        self.assertEqual(plain._plain_todo({}, sources, {}, "research", True), [])
        self.assertEqual(len(narrative.view(self.repo, snapshot=snap)["arcs"]), 2)

    def test_story_includes_extremes_and_caveats_from_the_comparison(self):
        rows = [dict(step=1, team="t1", run="first", id=str(i), split="dev", is_baseline=i == 0,
                     mode="exploration", comparison_group="tests", primary_metric="switches",
                     metric_direction="max", metrics=dict(switches=14 if i in (6, 7) else i, stable=0))
                for i in range(14)]
        snap = self.snapshot([step(1, results=[r["id"] for r in rows])], rows)
        event = narrative.sources(snap)[0][2]["events"][0]
        shown = {r["result"] for r in event["measurements"]}
        self.assertTrue({"0", "6", "7"}.issubset(shown))
        self.assertEqual(len(shown) + event["results_not_shown"], len(rows))
        self.assertTrue(any(r.get("ranking_unknown") for r in event["measurements"]))

    def test_a_failed_comparison_and_a_second_launch(self):
        feed = [step(1, summary="Test whether a rule beats a shortcut.", results=["rule", "shortcut"]),
                dict(kind="checkpoint", run="first", id=1, digest="Check the test setup."),
                step(2, team="t2", summary="We found a leak in the test setup.",
                     verdicts=dict(science="CHANGES", bugs="OK"), objections={"science":["The answer leaked."]}),
                dict(kind="checkpoint", run="first", id=2, digest="Start again after repairing the test."),
                step(3, status="WAITING", summary="Started a second search. No outcome yet.")]
        same = dict(step=1, team="t1", run="first", split="practice", mode="exploration",
                    primary_metric="flips", metric_direction="max", comparison_group="names")
        rows = [dict(same, id="rule", metrics={"flips":2}), dict(same, id="shortcut", is_baseline=True,
                metrics={"flips":4}), dict(same, id="uncited", metrics={"flips":99})]
        snap = self.snapshot(feed, rows)
        source = narrative.sources(snap)[0][2]
        metrics = source["events"][0]["measurements"]
        self.assertEqual(len(metrics), 2)
        self.assertEqual(metrics[0]["basis"], metrics[1]["basis"])
        self.assertNotIn(99, [arm["metrics"]["flips"] for arm in metrics])
        self.assertEqual(source["events"][-1]["status"], "WAITING")
        self.publish(snap, passage(1, "Why we tried again",
                     "The rule predicted 2 changes and the shortcut predicted 4. A leak undermined that test. "
                     "The second search has started. We have no answer yet."))
        chapters = narrative.view(self.repo, snapshot=snap)["arcs"][0]["chapters"]
        self.assertEqual(len(chapters), 1)
        self.assertIn("no answer yet", chapters[0]["paragraphs"][0])
        self.assertEqual(chapters[0]["events"][2]["objections"], ["science"])

    def test_continuation_across_windows_and_export_boundary(self):
        snap = self.snapshot([step(n) for n in range(1, 12)])
        items = {}
        for i, (key, _, src, _) in enumerate(narrative.sources(snap)):
            title = "" if i else "An unresolved experiment"
            items[key] = dict(src=stable_hash(src), review={"pass":True}, plain={
                "chapters":[passage(title=title, story="The result was inconclusive.")]})
        plain.plain_file(self.repo).write_text(json.dumps({"items":items}))
        chapter, = narrative.view(self.repo, snapshot=snap)["arcs"][0]["chapters"]
        self.assertEqual(len(chapter["paragraphs"]), 2)
        self.assertEqual(len(chapter["events"]), 11)
        subset = narrative.view(self.repo, snapshot=snap, included={snap.events[-1]["event_ref"]})
        self.assertNotIn("The result was inconclusive.", str(subset))

    def test_writer_requires_review_and_does_not_repeat_failed_work(self):
        self.p.feed.write_text(json.dumps(step(1, summary="The shortcut failed on longer examples."))+"\n")
        calls = []
        def fake(model, prompt, *args):
            calls.append(model["name"])
            pieces = json.loads(prompt.split("## Pieces\n```json\n")[-1].split("\n```")[0])
            text = {"chapters":[passage()]} if model["name"] == "W" else {
                "pass": allow, "answerable":5, "clarity":5, "accurate":True}
            return {"items":{x["key"]:text for x in pieces}}, ""
        writer, reviewer = dict(name="W", kind="claude"), dict(name="R", kind="codex")
        def chapters():
            return narrative.view(self.repo)["arcs"][0]["chapters"]
        with patch.object(plain, "plain_models", return_value=(writer,None)):
            plain.generate_plain(self.repo, milestone="timeline", call=fake)
        self.assertEqual(calls, [])
        with patch.object(plain, "plain_models", return_value=(writer, reviewer)), \
             patch.object(plain.cfg, "PLAIN_COLD_READ", False):
            allow = True
            written = plain.generate_plain(self.repo, milestone="timeline", call=fake)
            self.assertEqual(written["written"], 1, written)
            self.assertEqual(calls, ["W", "R"])
            self.assertEqual(chapters()[0]["paragraphs"], [passage()["story"]])
            with self.p.feed.open("a") as f:
                f.write(json.dumps(step(2)) + "\n")
            allow = False
            plain.generate_plain(self.repo, milestone="timeline", call=fake)
            self.assertEqual(chapters()[0]["paragraphs"], [passage()["story"]])
            self.assertEqual(chapters()[1]["events"][0]["step"], 2)
            before = len(calls)
            plain.generate_plain(self.repo, call=fake)
            self.assertEqual(len(calls), before)

    def test_percentage_validation_respects_metric_semantics_and_denominator(self):
        # accuracy=0.75 with denominator=100 and elapsed_seconds=14:
        # 75% is valid; 0.8% (0.75/100) and 14% (elapsed_seconds/100) must be rejected.
        group = [{
            "step": 5, "summary": "Evaluated model on 100 examples.",
            "measurements": [{
                "arm": "C40", "primary_metric": "accuracy", "denominator": 100,
                "metrics": {"accuracy": 0.75, "elapsed_seconds": 14},
            }],
        }]
        self.assertEqual(narrative._unsupported("The model reached 75% accuracy.", group, ""), [])
        self.assertIn("0.8%", narrative._unsupported("The model reached 0.8% accuracy.", group, ""))
        self.assertIn("14%", narrative._unsupported("The model reached 14% accuracy.", group, ""))
        self.assertIn("40", narrative._unsupported("The model succeeded in 40 cases.", group, ""))

        # Integer count 1 with denominator=32: 3% valid; 100% and 40 rejected.
        group2 = [{
            "step": 6, "summary": "Measured count out of 32.",
            "measurements": [{
                "arm": "C40", "primary_metric": "score", "denominator": 32,
                "metrics": {"score": 1},
            }],
        }]
        self.assertEqual(narrative._unsupported("It had 3% accuracy.", group2, ""), [])
        self.assertIn("100%", narrative._unsupported("It had 100% accuracy.", group2, ""))
        self.assertIn("40", narrative._unsupported("The model succeeded in 40 cases.", group2, ""))

    def test_overlapping_historical_eras_do_not_crash(self):
        from types import SimpleNamespace
        snap = self.snapshot([step(n, t=1000.0 + n * 86400) for n in range(1, 5)])
        refs = [e["event_ref"] for e in snap.events]
        arcs = [{"chapters": [{"ref": r, "events": [{"ref": r, "t": 1000.0 + (i + 1) * 86400, "results": []}], "decisions": []}
                              for i, r in enumerate(refs)]}]
        # Overlapping, identical, inverted, and nested era spans that previously triggered None-unpack crash
        eras = [
            {"id": "e1", "title": "Era 1", "first_ref": refs[0], "last_ref": refs[0], "status": "completed"},
            {"id": "e2", "title": "Era 2 dup", "first_ref": refs[0], "last_ref": refs[0], "status": "completed"},
            {"id": "e3", "title": "Era 3 dup again", "first_ref": refs[0], "last_ref": refs[0], "status": "completed"},
            {"id": "e4", "title": "Era 4 later", "first_ref": refs[0], "last_ref": refs[3], "status": "active"},
        ]
        bound = narrative._bind_eras_to_chapters(eras, arcs, snap)
        self.assertEqual(len(bound), 4)
        owned_all = [r for e in bound for r in e["chapter_refs"]]
        self.assertEqual(len(owned_all), len(set(owned_all)))  # disjoint
        self.assertEqual(set(owned_all), set(refs))  # full coverage without crash
