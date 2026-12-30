"""Checkpoint interruption tests. All inputs live in a disposable project."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import loop_record
from sloop.util import jsonl_dicts, load_json, save_json
from test_workflow import _make_loop


class RecordRecoveryTests(unittest.TestCase):
    def fixture(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        loop = _make_loop(Path(tmp.name).resolve() / "project")
        self.addCleanup(loop.pool.shutdown)
        p = loop.p
        p.record.mkdir()
        p.objective.write_text("# Goal\nFirst question\n")
        p.milestones.write_text("## M1: First\n- Status: active\n- Done when: explained\n")
        changes = [
            dict(do="claim_new", claim="a", text="A wins", milestone="M1", eid="new"),
            dict(do="claim_status", claim="a", status="contested", why="check", eid="contest", role="science"),
            dict(do="claim_new", claim="a", text="Duplicate", milestone="M1", eid="skip"),
            dict(do="milestone_check", milestone="M1", n=1, state="met", why="done", eid="check"),
            dict(do="hypothesis_set", hypothesis="H1", statement="A explains it", eid="hyp"),
            dict(do="goals_replace", text="# Goal\nRevised question\n", eid="goal"),
        ]
        loop.hold_record("", changes)
        p.cp(3).mkdir(parents=True)
        (p.cp(3)/"knowledge-proposal.json").write_text(json.dumps(
            dict(questions=[dict(id="study", question="How does it work?", claims=["a"])])))
        return loop

    def check_finished(self, loop):
        p = loop.p
        self.assertEqual([r["eid"] for r in loop.load_claims()["a"]["history"]], ["new", "contest"])
        self.assertEqual([e["eid"] for e in jsonl_dicts(p.decisions)], ["goal"])
        self.assertEqual(p.objective.read_text(), "# Goal\nRevised question\n")
        self.assertEqual(load_json(p.progress, {})["M1"]["checks"]["explained"]["eid"], "check")
        self.assertEqual(len(loop.load_hypotheses()["H1"]["transitions"]), 1)
        self.assertEqual(len(jsonl_dicts(p.knowledge)), 1)
        rec = load_json(p.cp(3)/"record-applied.json", {})
        self.assertEqual([(r["eid"],r["outcome"]) for r in rec["outcomes"]],
                         [(key, "skipped" if key == "skip" else "applied")
                          for key in ("new", "contest", "skip", "check", "hyp", "goal")])
        self.assertFalse(loop.pending_record())
        self.assertFalse((p.cp(3)/"record-staged.json").exists())

    def test_interrupted_before_receipt_does_not_reinterpret_edits(self):
        loop = self.fixture()
        def fail(path, value):
            if path.name == "record-applied.json":
                raise OSError("before receipt")
            save_json(path, value)
        with patch.object(loop_record, "save_json", side_effect=fail), self.assertRaises(OSError):
            loop.apply_record(3)
        for _ in range(2):
            loop.apply_record(3)
            self.check_finished(loop)

    def test_damaged_record_cannot_be_replaced_with_a_partial_projection(self):
        for field, text in (("claims", '{"id":"incomplete"'), ("hypotheses", '{"id":"H3"}\n{"id":"H3"}\n'),
                            ("knowledge", '{"title":"missing ID"}'), ("progress", "invalid JSON")):
            with self.subTest(field=field):
                loop = self.fixture()
                original = loop.p.pending.read_bytes()
                path = getattr(loop.p, field)
                path.write_text(text)
                with self.assertRaisesRegex(RuntimeError, path.name):
                    loop.apply_record(3)
                self.assertEqual(path.read_text(), text)
                self.assertEqual(loop.p.pending.read_bytes(), original)
                self.assertNotIn("Revised", loop.p.objective.read_text())
                path.unlink()
                loop.apply_record(3)
                self.check_finished(loop)

    def test_damaged_pending_edits_are_not_overwritten(self):
        loop = self.fixture()
        for text in ('{"events":[', '{"broken":[]}', '{"events":"not an array"}'):
            loop.p.pending.write_text(text)
            with self.assertRaises(RuntimeError):
                loop.hold_record("later", [{"eid":"extra", "do":"claim_new"}])
            with self.assertRaises(RuntimeError):
                loop.apply_record(3)
            self.assertEqual(loop.p.pending.read_text(), text)

    def test_git_refusal_keeps_the_prepared_decisions_for_resume(self):
        loop = self.fixture()
        real = loop_record.git
        def fail(repo, action, *args):
            if action == "commit":
                raise RuntimeError("not signed")
            return real(repo, action, *args)
        with patch.object(loop_record, "git", side_effect=fail), self.assertRaisesRegex(RuntimeError, "not signed"):
            loop.apply_record(3)
        self.assertTrue((loop.p.cp(3)/"record-staged.json").exists())
        loop.apply_record(3)
        self.check_finished(loop)
        self.assertFalse(real(loop.repo, "status", "--porcelain", "--", "research"))

    def test_retry_each_write_and_check_original_intent(self):
        replace = Path.replace
        paths = []
        loop = self.fixture()
        def destinations(source, dest):
            paths.append(str(dest.relative_to(loop.repo)))
            return replace(source, dest)
        with patch.object(Path, "replace", destinations):
            loop.apply_record(3)
        self.assertIn("research/claims.jsonl", paths)
        self.assertIn("research/decisions.jsonl", paths)
        for index, name in enumerate(paths):
            with self.subTest(path=name):
                loop, count = self.fixture(), 0
                def interrupt(source, dest):
                    nonlocal count
                    replace(source, dest)
                    count += 1
                    if count == index + 1:
                        raise OSError("write interrupted")
                with patch.object(Path, "replace", interrupt), self.assertRaises(OSError):
                    loop.apply_record(3)
                loop.apply_record(3)
                self.check_finished(loop)

    def test_external_edit_stops_recovery_and_preserves_other_held_edits(self):
        loop = self.fixture()
        original = Path.replace
        def interrupt(source, dest):
            if dest == loop.p.objective:
                raise OSError("stop")
            return original(source, dest)
        with patch.object(Path, "replace", interrupt), self.assertRaises(OSError):
            loop.apply_record(3)
        old = loop.p.objective.read_text()
        loop.p.objective.write_text("someone else's change")
        loop.hold_record("", [dict(eid="later", do="decision", kind="reply")])
        with self.assertRaisesRegex(RuntimeError, "OBJECTIVE.md"):
            loop.apply_record(3)
        self.assertEqual(loop.p.objective.read_text(), "someone else's change")
        loop.p.objective.write_text(old)
        loop.apply_record(3)
        self.assertEqual([x["eid"] for x in loop.pending_record()], ["later"])
        self.assertEqual([d["eid"] for d in jsonl_dicts(loop.p.decisions)], ["goal"])


    def test_feed_event_and_state_commit_together(self):
        from sloop import config as cfg
        from sloop.loop import Loop
        loop = self.fixture()
        p = loop.p
        loop.st["checkpoint"] = dict(id=3, stage="apply", reason="review", plan_value="CONTINUE")
        with patch.object(loop, "flush_steps"), patch.object(loop, "ensure_team_agents"), \
                patch.object(loop, "archive_old"), patch.object(loop, "storage_hygiene"), \
                patch.object(loop, "request_briefing"), patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False):
            loop.cp_apply(3)
        state = load_json(p.state, {})
        self.assertIsNone(state["checkpoint"])
        event, = state["unpublished_steps"]
        self.assertEqual(state["checkpoints"][-1]["event_id"], event["event_id"])
        self.assertEqual(event["kind"], "checkpoint")
        recovered = Loop(p, state, loop.args)
        self.addCleanup(recovered.pool.shutdown)
        with patch.object(recovered, "save", side_effect=OSError("power loss")), self.assertRaises(OSError):
            recovered.flush_steps(recover=True)
        recovered.st = load_json(p.state, {})
        recovered.flush_steps(recover=True)
        self.assertEqual(jsonl_dicts(p.feed), [event])
        cp = {"id":4, "rollback_to":3}
        recovered.st["checkpoint"] = cp
        with patch.object(recovered, "flush_steps"), patch.object(recovered, "alert"):
            recovered.do_rollback(cp)
        stored = load_json(p.state, {})
        rollback, = stored["unpublished_steps"]
        self.assertEqual(rollback["kind"], "rollback")
        recovered.flush_steps(recover=True)
        recovered.st = stored
        recovered.flush_steps(recover=True)
        self.assertEqual(jsonl_dicts(p.feed), [event, rollback])
