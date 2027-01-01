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
        self.assertEqual(preview["calls"], 4)
        first = plain.generate_plain(self.repo, milestone=preview["scope"], max_workers=1, call=self.fake,
                                     is_stopped=lambda: len(self.calls) >= 3, keep_job_on_stop=lambda: True)
        self.assertTrue(first["resumable"])
        self.assertEqual(first["written"], 2)
        resumed = plain.generate_plain(self.repo, resume=True, call=self.fake)
        self.assertEqual(resumed["written"], 1)
        self.assertEqual(len(self.calls), 5)
        self.assertIn('"continuity":', self.calls[3])
        self.assertNotIn('"continuity":', self.calls[2])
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
