"""Check the same rollback target through history, Command Center and the live controller."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import feed, history
from sloop.gitops import git, git_head
from sloop.loop_record import _result_confirmations
from sloop.prompts import NoAskBlocked
from sloop.util import jsonl_dicts
from test_workflow import _make_loop


class RollbackTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = _make_loop(Path(tmp.name).resolve() / "project")
        self.addCleanup(self.loop.pool.shutdown)
        self.p, self.run = self.loop.p, self.loop.st["run_id"]

    def step(self, n, rid, **extra):
        row = dict(id=rid, step=n, team="t1", run=self.run, hypothesis="first", expected="no change",
                   registration=rid + "-external", mode="confirmation", **extra)
        with self.p.results.open("a") as f:
            f.write(json.dumps(row) + "\n")
        self.loop.team("t1").update(last_step=n)
        self.loop.feed_add(dict(kind="step", team="t1", step=n, results=[rid], finalized=True,
                                verdicts={"bugs":"OK", "science":"OK"}))

    def cp(self, k):
        tag = f"hl-{self.run}-c{k:02d}"
        git(self.loop.repo, "tag", tag)
        entry = dict(id=k, tag=tag, at=time.time(), commit=git_head(self.loop.repo), event_id=f"e{k}")
        self.loop.st["checkpoints"].append(entry)
        self.loop.feed_add(dict(kind="checkpoint", **entry))
        self.loop.save()
        return entry

    def targets(self):
        return feed.checkpoint_list_view(self.loop.repo, self.loop.st["checkpoints"], run_id=self.run)

    def test_cross_conversion_preserves_commitments_only(self):
        from sloop import conversion
        p = self.p
        p.record.mkdir(exist_ok=True)
        p.objective.write_text("Initial question")
        p.milestones.write_text("## M1: Earlier\n- Status: planned\n- Done when: Check names\n")
        git(p.repo, "add", "research")
        git(p.repo, "commit", "-qm", "Earlier work")
        old = self.cp(0)
        p.objective.write_text("Initial question\n## Success criteria\n- Check names")
        p.notebook.write_text("## Human constraints\nDo not spend\n")
        receipt = dict(kind="objective_conversion", by="human", t=time.time(),
                       original=conversion.stable_hash(p.milestones.read_text()))
        p.decisions.write_text(json.dumps(receipt) + "\n" + json.dumps(dict(
            kind="standard_met", t=time.time())) + "\n")
        git(p.repo, "add", "research")
        git(p.repo, "commit", "-qm", "Adopt criteria and later assessment")
        with patch.object(self.loop, "alert"):
            self.loop.do_rollback({"id":1, "rollback_to":0})
        self.assertEqual(git(p.repo, "rev-parse", "HEAD^"), old["commit"])
        self.assertFalse(conversion.required(p))
        self.assertIn("Check names", p.objective.read_text())
        self.assertIn("Do not spend", p.notebook.read_text())
        self.assertEqual(list(jsonl_dicts(p.decisions)), [receipt])

    def test_displaced_target_and_retained_exposures(self):
        self.step(1, "A")
        self.cp(0)
        (self.loop.repo/"app.py").write_text("x = 2\n")
        git(self.loop.repo, "commit", "-qam", "change")
        self.step(2, "B", corrects_id="A", dataset="names", split="sealed1")
        self.cp(1)
        with patch.object(self.loop, "alert"):
            self.loop.do_rollback({"id":2, "rollback_to":0})
        head = git_head(self.loop.repo)
        self.assertEqual(self.loop.team("t1")["last_step"], 1)
        self.assertFalse(self.targets()[1]["rollback_eligible"])
        self.assertFalse(list(self.loop.handle("rollback-preview", ["1", self.run]))[-1]["ok"])
        with self.assertRaisesRegex(NoAskBlocked, "displaced"):
            self.loop.do_rollback({"id":3, "rollback_to":1})
        self.assertEqual(head, git_head(self.loop.repo))
        self.step(3, "C", dataset="names", split="sealed1")
        self.step(4, "D", dataset="names", split="sealed2")
        self.assertEqual(_result_confirmations(self.p.results, self.loop.repo, ["A","B","C","D"]), {"D"})
        self.assertEqual([e["step"] for e in history.published(self.p) if e["kind"] == "step"], [1,3,4])

    def test_missing_marker_keeps_history_but_warns_and_disables_rollback(self):
        self.step(1, "A")
        self.cp(0)
        self.step(2, "B")
        self.loop.feed_add(dict(kind="rollback", to=9))
        self.assertEqual([e["step"] for e in history.published(self.p) if e["kind"] == "step"], [1,2])
        self.assertIn("missing", feed.feed_view(self.loop.repo)["timeline_warning"].lower())
        self.assertFalse(self.targets()[0]["rollback_eligible"])
        with self.assertRaisesRegex(ValueError, "missing"):
            self.loop.rollback_preview(0)

    def test_older_pages_mark_displaced_events_and_normalize_legacy_result_links(self):
        from sloop.evidence import EvidenceSnapshot
        self.step(1, "A")
        self.cp(0)
        self.step(2, "B")
        self.cp(1)
        rows = jsonl_dicts(self.p.feed)
        for n in (0, 2):
            rows[n]["results"] = [{"id": rows[n]["results"][0], "metrics": {"n": -1}}]
        self.p.feed.write_text("".join(json.dumps(row) + "\n" for row in rows))
        self.loop.feed_add(dict(kind="rollback", to=0, to_event="e0"))
        self.step(3, "C")
        snapshot = EvidenceSnapshot(self.p)
        self.assertEqual(snapshot.status("B"), "rolled_back")
        self.assertEqual(snapshot.reviews, {"A": "reviewed", "C": "reviewed"})
        page = feed.feed_view(self.loop.repo, limit=2, before=snapshot.timeline.refs[4])
        self.assertEqual([e["kind"] for e in page["entries"]], ["checkpoint", "step"])
        self.assertTrue(all(e.get("rolled_back") for e in page["entries"]))
        current = feed.feed_view(self.loop.repo, limit=2, before=snapshot.timeline.refs[2])
        self.assertFalse(any(e.get("rolled_back") for e in current["entries"]))
        self.assertIsInstance(current["entries"][1]["results"][0], dict)
        self.assertFalse(any("rolled_back" in e for e in jsonl_dicts(self.p.feed)))

    def test_recheck_after_preview_and_before_file_changes(self):
        self.step(1, "A")
        entry = self.cp(0)
        self.assertTrue(self.targets()[0]["rollback_eligible"])
        self.assertTrue(list(self.loop.handle("rollback-preview", ["0", self.run, "e0"]))[-1]["ok"])
        self.assertFalse(list(self.loop.handle("rollback", ["0", self.run, "other"]))[-1]["ok"])
        git(self.loop.repo, "tag", "-d", entry["tag"])
        self.assertFalse(self.targets()[0]["rollback_eligible"])
        with self.assertRaisesRegex(NoAskBlocked, "missing"):
            self.loop.do_rollback({"id":1, "rollback_to":0})
        git(self.loop.repo, "tag", entry["tag"])
        entries = jsonl_dicts(self.p.feed)
        entries[-1]["event_id"] = "unrelated"
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in entries))
        self.assertFalse(self.targets()[0]["rollback_eligible"])
        with self.assertRaisesRegex(ValueError, "match"):
            self.loop.rollback_preview(0)


    def test_resume_after_git_move_does_not_drop_pending_decisions(self):
        from sloop.loop import Loop
        from sloop.util import load_json
        self.step(1, "A")
        self.cp(0)
        (self.loop.repo / "app.py").write_text("x = 2\n")
        git(self.loop.repo, "commit", "-qam", "change")
        self.step(2, "B")
        self.loop.hold_record("", [dict(do="decision", eid="held", by="human", why="preserve")])
        cp = self.loop.st["checkpoint"] = dict(id=1, stage="rollback", rollback_to=0)
        def interrupt(path, data):
            if path == self.p.pending:
                raise OSError("interrupted")
            path.write_text(json.dumps(data))
        with patch("sloop.loop_checkpoints.save_json", side_effect=interrupt), self.assertRaises(OSError):
            self.loop.do_rollback(cp)
        recovery = self.p.cp(1) / "displaced.json"
        before = recovery.read_bytes()
        self.assertIn(b"preserve", before)
        resumed = Loop(self.p, load_json(self.p.state, {}), self.loop.args)
        self.addCleanup(resumed.pool.shutdown)
        with patch.object(resumed, "alert"):
            resumed.do_rollback(resumed.st["checkpoint"])
        self.assertEqual(before, recovery.read_bytes())
        self.assertFalse(resumed.pending_record())
        self.assertEqual(len([e for e in jsonl_dicts(self.p.feed) if e["kind"] == "rollback"]), 1)
