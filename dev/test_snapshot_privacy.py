"""Public snapshots include only applied edits, even in derived milestone and question data."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import herdr_app
from sloop import app_snapshot
from sloop.util import save_json
from test_workflow import _make_loop


class SnapshotPrivacyTests(unittest.TestCase):
    def test_only_published_material(self):
        with tempfile.TemporaryDirectory() as d:
            loop = _make_loop(Path(d).resolve() / "project")
            self.addCleanup(loop.pool.shutdown)
            p = loop.p
            p.record.mkdir()
            p.objective.write_text("# Objective\nA public objective\n")
            p.milestones.write_text("## M1: Test\n- Status: active\n")
            p.capabilities.write_text("## C1: Test transfer\n")
            p.claims.write_text(json.dumps(dict(id="real", milestone="M1", statement="Published", status="contested")))
            loop.st["proposals"] = [dict(id="mp1", status="pending", why="DRAFT proposal", text="DRAFT move")]
            loop.save()
            save_json(p.pending, {"events": [
                dict(do="claim_new", line="DRAFT", claim="new" + mid, text="DRAFT new", milestone=mid)
                for mid in ("M1", "")] + [
                dict(do="claim_evidence", line="DRAFT evidence", claim="real", kind="file", ref="scratch.md"),
                dict(do="milestone_status", line="DRAFT status", milestone="M1", status="done"),
                dict(do="claim_status", line="DRAFT opinion", claim="real", status="supported")]})
            (loop.repo / "scratch.md").write_text("PRIVATE FILE")
            p.steering.write_text(json.dumps(dict(id="m1", prompt="PRIVATE steering")))
            events = [dict(kind="step", run=loop.st["run_id"], team="t1", step=n, t=n, finalized=True,
                           summary="Published update", verdicts=dict(bugs="OK", science="OK"))
                      for n in range(1, 651)]
            events[-1].update(record=["DRAFT private"], objections={"science":["PRIVATE objection"]})
            events[-1].update(verdicts={"bugs":"OK","science":"CHANGES"}, results=["flagged"])
            p.results.write_text(json.dumps(dict(id="flagged", team="t1", step=650, run=loop.st["run_id"],
                                               capabilities=["C1"], metrics={"value":.8})))
            events.insert(-1, dict(kind="rollback", t=649, retained={"observations":["PRIVATE rollback"]}))
            events += [dict(kind="proposal", id="mp1", t=651, why="DRAFT pending"),
                       dict(kind="human_change", eid="unapplied", line="DRAFT instruction", t=652)]
            p.feed.write_text("".join(json.dumps(e) + "\n" for e in events))
            live = herdr_app.record_payload(loop.repo)
            self.assertIn("DRAFT", json.dumps(live))
            self.assertIn("PRIVATE objection", json.dumps(live["capabilities"]))
            with patch.object(app_snapshot, "project_text_preview", side_effect=AssertionError("read a pending file")):
                data, summary = app_snapshot.snapshot_data(loop.repo)
            encoded = json.dumps(data)
            self.assertNotIn("DRAFT", encoded)
            self.assertNotIn("PRIVATE", encoded)
            self.assertIn("contested", encoded)
            self.assertTrue(summary["feed_truncated"])
            self.assertTrue(data["feed"]["truncated"])
            self.assertLessEqual(summary["feed"], 500)
            self.assertEqual(data["feed"]["entries"][0]["step"], 650)
            self.assertTrue(data["feed"]["entries"][0]["event_ref"])
            self.assertEqual(data["record"]["experiments"][0]["review_status"], "disputed")
            self.assertEqual(data["feed"]["history_size"], len(events))
            self.assertNotIn("event_ref", p.feed.read_text())
            self.assertIn("DRAFT", json.dumps(herdr_app.record_payload(loop.repo)))
            self.assertIn("DRAFT", json.dumps(herdr_app.H.feed_view(loop.repo)))

    def test_shared_capability_concerns_and_unexpected_private_fields_stripped(self):
        with tempfile.TemporaryDirectory() as d:
            loop = _make_loop(Path(d).resolve() / "project")
            self.addCleanup(loop.pool.shutdown)
            p = loop.p
            p.record.mkdir()
            p.objective.write_text("# Objective\nPublic objective.\n")
            p.capabilities.write_text("## C1: Sites\n## C2: Routes\n## C3: Equations\n")
            p.results.write_text(json.dumps({
                "id": "shared-disputed", "team": "t1", "step": 1, "run": loop.st["run_id"],
                "capabilities": ["C1", "C2", "C3"], "metrics": {"score": 0.5},
            }) + "\n")
            p.feed.write_text(json.dumps({
                "kind": "step", "run": loop.st["run_id"], "team": "t1", "step": 1, "t": 100.0,
                "finalized": True, "summary": "Multi-capability run.",
                "verdicts": {"bugs": "OK", "science": "CHANGES"},
                "objections": {"science": ["PRIVATE_SHARED_OBJECTION_TEXT"]},
                "results": ["shared-disputed"],
            }) + "\n")
            live = herdr_app.record_payload(loop.repo)
            self.assertIn("PRIVATE_SHARED_OBJECTION_TEXT", json.dumps(live["capabilities"]))
            orig_payload = app_snapshot.record_payload
            def with_extra_private(repo, **kw):
                rec = orig_payload(repo, **kw)
                for cap in rec.get("capabilities") or []:
                    cap["unexpected_private_blob"] = "PRIVATE_UNEXPECTED_FIELD"
                return rec
            with patch.object(app_snapshot, "record_payload", side_effect=with_extra_private):
                data, _ = app_snapshot.snapshot_data(loop.repo)
            encoded = json.dumps(data)
            self.assertNotIn("PRIVATE_SHARED_OBJECTION_TEXT", encoded)
            self.assertNotIn("PRIVATE_UNEXPECTED_FIELD", encoded)
            for cap in data["record"]["capabilities"]:
                self.assertNotIn("concerns", cap)
                self.assertNotIn("shared_concerns", cap)
                self.assertNotIn("unexpected_private_blob", cap)
