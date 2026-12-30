"""Offline upgrade coverage. The historical model never runs in these tests."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_memory as memory
from sloop import backfill as b, knowledge, record
from sloop.gitops import git
from sloop.util import jsonl_dicts


class Backfill(unittest.TestCase):
    def setUp(self):
        self.fx = memory.SkillTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.p = p = self.fx.p
        p.record.mkdir(exist_ok=True)
        p.milestones.write_text("## M1: Test\n")
        p.notebook.write_text("## Working hypotheses\n| H-CA2n | Another idea | active | r2 |\n"
                              "## Human constraints\nprivate order\n")
        p.hypotheses.write_text(json.dumps(dict(id="H2a", statement="Another idea", status="active",
                                                transitions=[dict(evidence_ids=["r2"])])) + "\n")
        p.claims.write_text("".join(json.dumps(dict(id=cid, milestone="", status="supported", statement=cid,
                                                   evidence=[dict(kind="result", ref=ref)])) + "\n"
                                   for cid, ref in [("first", "r2"), ("second", "r3"), ("same", "r2")]))
        with p.results.open("a") as f:
            f.write('{"id":"r3"}\n')
        with p.feed.open("a") as f:
            f.write(json.dumps(memory.event(4, verdict="OK", finalized=True, results=["r3"])) + "\n")
        git(p.repo, "add", "research")
        git(p.repo, "commit", "-qm", "initial findings")
        self.proposal = dict(aliases=[dict(alias="H-CA2n", id="H2a")],
                             hypotheses=[dict(id="H-R1", status="falsified", statement="The old idea",
                                              interpretation="The control tied", claims=["first"],
                                              prediction="Do not import this", evidence_ids=["r2"])],
                             topics=[dict(id="pair", topic="Earlier findings", explanation="Both used the same data",
                                          takeaway="Control mattered", limits="Development only",
                                          claims=["first", "second"])])
        self.data = dict(proposal=self.proposal, model="offline", base=b._digest(b._context(p)[0]))

    def test_no_model_without_opt_in_and_draft_does_not_publish(self):
        args = SimpleNamespace(repo=self.p.repo, model="", apply=False)
        with patch("builtins.print"), patch.object(b.learning.HistoryPass, "_call") as ask:
            self.assertEqual(b.main(args), 0)
            ask.assert_not_called()
            args.model = "claude:opus@high"
            ask.return_value = json.dumps(self.proposal), ""
            with patch.object(b.learning, "memory_model", return_value=(
                    dict(ok=True, kind="claude", spec="offline", name="test"), "")):
                self.assertEqual(b.main(args), 0)
            self.assertNotIn("private order", ask.call_args.args[0])
            self.assertFalse(self.p.knowledge.exists())
            with self.assertRaisesRegex(ValueError, "existing"):
                b.main(args)
            self.assertEqual(ask.call_count, 1)

    def test_publish_additions_only(self):
        p = self.p
        original = jsonl_dicts(p.hypotheses)[0]
        self.proposal["hypotheses"][0]["status"] = "favored"
        (p.repo / "unrelated").write_text("mine")
        git(p.repo, "add", "unrelated")
        b.apply(p, self.data)
        self.assertEqual(git(p.repo, "diff", "--cached", "--name-only"), "unrelated")
        self.assertEqual(jsonl_dicts(p.hypotheses)[0], dict(original, aliases=["H-CA2n"]))
        self.assertFalse(record.working_hypotheses(p)[1])
        tr = jsonl_dicts(p.hypotheses)[1]["transitions"][0]
        self.assertTrue(tr["retrospective"])
        self.assertEqual(tr["claims"], ["first"])
        self.assertEqual(jsonl_dicts(p.hypotheses)[1]["scope"], "project")
        self.assertFalse(p.findings.exists())
        self.assertEqual([tr["prediction"], tr["observation"], tr["evidence_ids"]], ["", "", ["r2"]])
        summary = self.fx.loop.record_summary()["hypotheses"]
        self.assertIsNone(summary["latest"])
        self.assertEqual(summary["active_count"], 1)
        self.assertEqual(summary["historical"], 1)
        self.assertEqual(summary["counts"], {"active": 1})
        text = record.working_hypotheses(p)[0]
        self.assertIn("1 historical hypothesis", text)
        self.assertNotIn("The old idea", text)
        cited = next(e for e in record.experiments_view(p.repo) if e["id"] == "r2")
        self.assertEqual({x["id"]: x["retrospective"] for x in cited["planner_citations"]},
                         {"H2a": False, "H-R1": True})
        topic = knowledge.knowledge_view(p.repo)[0]
        self.assertEqual((topic["state"], topic["retrospective"]), ("current", True))
        with self.assertRaises(ValueError):
            b.apply(p, self.data)
        self.assertEqual(len(jsonl_dicts(p.hypotheses)), 2)

    def test_once_at_full_checkpoint(self):
        loop, p = self.fx.loop, self.p
        loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "plan_value": "CONTINUE"}
        message = "One-time review of earlier work"
        self.assertIn(message, loop.planner_card(1, False))
        self.assertNotIn("history_reconciled", loop.st)
        p.cp(1).mkdir(exist_ok=True, parents=True)
        loop.cp_apply(1)
        self.assertTrue(loop.st["history_reconciled"])
        loop.st["checkpoint"] = {"id": 2, "reason": "scheduled"}
        self.assertNotIn(message, loop.planner_card(2, False))

    def test_stale_ineligible_and_missing(self):
        p = self.p
        p.results.write_text('{"id":"r2","notes":"changed after review"}\n')
        with self.assertRaisesRegex(ValueError, "changed"):
            b.prepare(p, self.data)
        for bad in ['{"id":"r2"}', '{"id":"next","corrects_id":"r2"}']:
            p.results.write_text('{"id":"r2"}\n' + bad + '\n')
            self.assertFalse(b._context(p)[0]["claims"])
        p.results.write_text('{"id":"r2"}\n')
        for step in [memory.event(2, finalized=True, results=["r2"]),
                     memory.event(2, verdict="OK", finalized=False, results=["r2"])]:
            p.feed.write_text(json.dumps(step) + "\n")
            with self.assertRaisesRegex(ValueError, "changed"):
                b.prepare(p, self.data)

    def test_reject_shared_and_legacy_drafts(self):
        with patch.dict(self.proposal["topics"][0], claims=["first", "same"]):
            with self.assertRaisesRegex(ValueError, "distinct comparisons"):
                b.prepare(self.p, self.data)
        with patch.dict(self.data, base="old-finding-fingerprint"):
            with self.assertRaisesRegex(ValueError, "fresh draft"):
                b.prepare(self.p, self.data)

    def test_reject_conflict_false_alias_and_unrelated_result(self):
        for kind, update in (("aliases", dict(alias="H9")), ("hypotheses", dict(id="H2a")),
                             ("hypotheses", dict(evidence_ids=["bad"])), ("topics", dict(claims=["first"]))):
            with patch.dict(self.proposal[kind][0], update), self.assertRaises(ValueError):
                b.prepare(self.p, self.data)
        self.assertFalse(self.p.knowledge.exists())

    def test_busy_dirty_or_linked(self):
        p = self.p
        with patch.object(b, "sock_path", return_value=p.root), patch("sloop.cli.request",
                return_value={"status": {"paused": False}}), self.assertRaisesRegex(ValueError, "Pause"):
            b.apply(p, self.data)
        with patch.object(b, "load_json", return_value={"branch":"another-run"}), self.assertRaisesRegex(
                ValueError, "branch"):
            b.apply(p, self.data)
        p.knowledge.symlink_to(p.claims)
        with self.assertRaisesRegex(ValueError, "linked"):
            b.apply(p, self.data)
        p.knowledge.unlink()
        p.hypotheses.write_text("{}\n")
        with self.assertRaisesRegex(ValueError, "uncommitted"):
            b.apply(p, self.data)

    def test_failed_commit_preserves_worktree(self):
        p = self.p
        orig = p.hypotheses.read_bytes()
        with patch.object(b, "commit_paths", side_effect=RuntimeError("hook")), self.assertRaises(RuntimeError):
            b.apply(p, self.data)
        self.assertEqual(p.hypotheses.read_bytes(), orig)
        self.assertFalse(p.knowledge.exists())
        self.assertFalse(git(p.repo, "status", "--porcelain", "--", "research"))
