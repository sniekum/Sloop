"""Tests for mechanical finding provenance (Stage A1) and independent project knowledge syntheses (Stages A2 & B)."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import herdr_loop as H
from sloop import knowledge, record, skills


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


def _make_project(tmp: Path) -> Path:
    repo = tmp / "proj"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "README.md").write_text("# proj\n")
    rec = repo / "research"
    rec.mkdir()
    (rec / "OBJECTIVE.md").write_text("# Objective\nExplain subject-verb agreement.\n")
    (rec / "MILESTONES.md").write_text(
        "# Milestones\n\n"
        "## M1: Early probes\n- Status: done\n- Objective: Initial head probes.\n\n"
        "## M2: Minimal pairs\n- Status: active\n- Objective: Compare single-direction vs whole-layer swaps.\n"
    )
    (repo / ".herdr-loop").mkdir()
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _write_jsonl(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))


class KnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = _make_project(Path(self.tmp.name))
        self.p = H.Paths(self.repo)
        # Seed realistic multi-milestone findings/claims/results matching the Section 5 audit cases
        _write_jsonl(self.p.results, [
            {"id": "r-single", "mode": "exploration", "metrics": {"wins": 19}},
            {"id": "r-confirm", "mode": "confirmation", "metrics": {"wins": 20}},
            {"id": "r-nomode", "metrics": {"wins": 10}},
            {"id": "r-legacy", "mode": "exploration", "metrics": {"wins": 8}},
            {"id": "r-legacy_correction", "mode": "exploration", "corrects_id": "r-legacy", "metrics": {"wins": 6}},
            {"id": "r-dup", "mode": "exploration", "metrics": {"wins": 1}},
            {"id": "r-dup", "mode": "confirmation", "metrics": {"wins": 2}},
        ])
        _write_jsonl(self.p.claims, [
            {"id": "c-crossed", "milestone": "M2", "status": "supported",
             "statement": "Single-direction swap won 19/20 disagreements.",
             "evidence": [{"kind": "result", "ref": "r-single", "shows": "19/20 wins"}],
             "history": [{"status": "supported", "by": "t1-science", "t": 1}]},
            {"id": "c-span", "milestone": "M2", "status": "supported",
             "statement": "Whole-layer swap won 15/20 disagreements.",
             "evidence": [{"kind": "result", "ref": "r-single", "shows": "15/20 wins in same table"}],
             "history": [{"status": "supported", "by": "t1-science", "t": 2}]},
            {"id": "c-head", "milestone": "M1", "status": "supported",
             "statement": "One direction per attention head suffices.",
             "evidence": [{"kind": "result", "ref": "r-legacy", "shows": "legacy result"}],
             "history": [{"status": "supported", "by": "t1-science", "t": 3}]},
            {"id": "c-conf", "milestone": "M2", "status": "supported",
             "statement": "Locked confirmation matched.",
             "evidence": [{"kind": "result", "ref": "r-confirm", "shows": "20/20"}],
             "history": [{"status": "supported", "by": "t1-science", "t": 4}]},
            {"id": "c-dup", "milestone": "M1", "status": "supported",
             "statement": "Ambiguous duplicate result id.",
             "evidence": [{"kind": "result", "ref": "r-dup", "shows": "dup"}],
             "history": [{"status": "supported", "by": "t1-science", "t": 5}]},
            {"id": "c-nores", "milestone": "M1", "status": "supported",
             "statement": "Document-only note.",
             "evidence": [{"kind": "file", "ref": "README.md", "shows": "readme"}],
             "history": [{"status": "supported", "by": "t1-science", "t": 6}]},
        ])
        _write_jsonl(self.p.findings, [
            {"id": "f-minimal-pair", "milestone": "M2",
             "statement": "Swap granularity changes agreement win rate.",
             "why": "Distinguishes subject-number direction from full layer.",
             "claims": ["c-crossed", "c-span"]},
            {"id": "f-per-head", "milestone": "M1",
             "statement": "Per-head direction probe.",
             "why": "Early exploration.",
             "claims": ["c-head"]},
            {"id": "f-confirmed", "milestone": "M2",
             "statement": "Confirmed late-layer result.",
             "why": "Final validation.",
             "claims": ["c-conf"]},
            {"id": "f-mixed", "milestone": "M2",
             "statement": "Combines dev and confirmation.",
             "why": "Bridge.",
             "claims": ["c-crossed", "c-conf"]},
            {"id": "f-dup-and-missing", "milestone": "M1",
             "statement": "Has duplicate result ID and unlinked claim.",
             "why": "Legacy check.",
             "claims": ["c-dup", "c-nores"]},
        ])

    def tearDown(self):
        self.tmp.cleanup()

    def _loop(self):
        st = {
            "run_id": "run1",
            "orders": [],
            "convo": [],
            "questions": {},
            "checkpoints": [],
            "agents": {"planner": {"kind": "claude", "role": "planner", "team": None, "name": "kb-planner"}},
            "teams": {
                "t1": {
                    "id": "t1", "active": True, "workstream": "sva-probe", "title": "SVA probe",
                    "milestone": "M2", "directive": "D001", "phase": "coding", "step": 1, "mode": "exploration",
                }
            },
        }
        loop = H.Loop(self.p, st, SimpleNamespace())
        return loop

    def test_project_claims_require_review(self):
        claim = dict(id="shared", milestone="", statement="Across samples", status="proposed",
                     evidence=[dict(kind="result", ref="r-single")])
        topic = dict(id="shared", topic="Shared", takeaway="Seen twice", limits="Exploration",
                     explanation="Both tasks show it", claims=["shared"], reason="Use in follow-up work")
        prop = self.p.cp(1) / "knowledge-proposal.json"
        prop.parent.mkdir(parents=True, exist_ok=True)
        prop.write_text(json.dumps({"changes": [topic]}))
        _write_jsonl(self.p.claims, [claim])
        self.assertFalse(knowledge.apply_proposal(self._loop(), prop, 1).get("applied"))
        _write_jsonl(self.p.claims, [dict(claim, status="supported")])
        self.assertIn("shared", knowledge.apply_proposal(self._loop(), prop, 1)["applied"])
        self.assertTrue(knowledge.knowledge_view(self.repo)[0]["eligible_for_planner"])
        _write_jsonl(self.p.claims, [claim])
        self.assertFalse(knowledge.knowledge_view(self.repo)[0]["eligible_for_planner"])

    def test_stage_a1_finding_provenance_audit(self):
        rv = record.record_view(self.repo)
        fs = rv["findings"]

        # Shared single result across two claims -> exploration + shared_results warning
        p_pair = fs["f-minimal-pair"]["provenance"]
        self.assertEqual(p_pair["mode_summary"], "exploration")
        self.assertEqual([s["id"] for s in p_pair["shared_results"]], ["r-single"])
        self.assertEqual(p_pair["superseded_results"], [])

        # Superseded legacy result -> resolved via result_supersession()
        p_head = fs["f-per-head"]["provenance"]
        self.assertEqual(p_head["mode_summary"], "exploration")
        self.assertEqual(p_head["superseded_results"], [{"id": "r-legacy", "by": "r-legacy_correction"}])

        # Pure confirmation vs mixed vs duplicate/unknown
        self.assertEqual(fs["f-confirmed"]["provenance"]["mode_summary"], "confirmation")
        self.assertEqual(fs["f-mixed"]["provenance"]["mode_summary"], "mixed")
        p_dup = fs["f-dup-and-missing"]["provenance"]
        self.assertEqual(p_dup["mode_summary"], "unknown")
        self.assertTrue(p_dup["has_unknown_mode"])
        self.assertEqual(p_dup["missing_result_claims"], ["c-nores"])

    def test_stage_a2_validation_pins_staleness_and_wording_vs_hard_change(self):
        loop = self._loop()
        # Skill Bank is explicitly OFF — knowledge must remain 100% independent!
        skills.configure(self.repo, {"op": "mode", "mode": "off", "team": "t1"})

        prop = self.p.cp(1) / "knowledge-proposal.json"
        prop.parent.mkdir(parents=True, exist_ok=True)
        prop.write_text(json.dumps({"changes": [
            {
                "id": "sva-direction-vs-layer",
                "topic": "Subject-verb agreement · GPT-2 Small",
                "takeaway": "The same prediction rule scored differently depending on what we swapped.",
                "explanation": "Swapping only the learned subject-number direction won 19/20 vs 15/20 for the whole layer.",
                "limits": "GPT-2 Small development examples only; leaves open cross-model transfer.",
                "findings": ["f-minimal-pair"],
                "claims": ["c-crossed", "c-span"],
                "contrasts_with": [{"id": "f-per-head", "note": "Per-attention-head direction with legacy corrected results, not a single late-layer direction."}],
                "reason": "Clarify swap granularity and avoid conflating M1 per-head with M2 late-layer.",
            },
            {
                "id": "per-head-note",
                "topic": "Per-head SVA legacy note",
                "takeaway": "Early M1 probe tested per-head directions with a corrected legacy result.",
                "explanation": "Records the acknowledged r-legacy_correction successor at publication.",
                "limits": "Legacy exploration only.",
                "findings": ["f-per-head"],
                "reason": "Track legacy correction head without false-positive churn.",
            },
            {
                "id": "bad-missing-source",
                "topic": "Should be skipped",
                "takeaway": "Cites a nonexistent finding.",
                "explanation": "Invalid.",
                "limits": "None.",
                "findings": ["f-does-not-exist"],
                "reason": "Test isolation.",
            },
            {
                "id": "bad-too-long",
                "topic": "Over word cap",
                "takeaway": "Word " * 70,
                "explanation": "Word " * 70,
                "limits": "Word " * 70,
                "findings": ["f-confirmed"],
                "reason": "Test word cap.",
            },
        ]}))
        res = knowledge.apply_proposal(loop, prop, 1)
        self.assertEqual(set(res["applied"]), {"sva-direction-vs-layer", "per-head-note"})
        self.assertEqual(set(res["skipped"]), {"bad-missing-source", "bad-too-long"})

        # Both valid entries start current; acknowledged pre-existing correction (r-legacy -> r-legacy_correction) does NOT churn!
        items = {x["id"]: x for x in knowledge.knowledge_view(self.repo)}
        self.assertEqual(items["sva-direction-vs-layer"]["state"], "current")
        self.assertEqual(items["per-head-note"]["state"], "current")
        self.assertEqual([s["id"] for s in items["sva-direction-vs-layer"]["provenance"]["shared_results"]], ["r-single"])

        # Pure wording edit on c-crossed -> light wording_changed note, NOT withheld!
        claims = [json.loads(ln) for ln in self.p.claims.read_text().splitlines() if ln.strip()]
        for c in claims:
            if c["id"] == "c-crossed":
                c["statement"] = "Single-direction swap won 19 of 20 disagreements."
        _write_jsonl(self.p.claims, claims)
        items = {x["id"]: x for x in knowledge.knowledge_view(self.repo)}
        self.assertEqual(items["sva-direction-vs-layer"]["state"], "current")
        self.assertTrue(items["sva-direction-vs-layer"]["eligible_for_planner"])
        self.assertEqual(items["sva-direction-vs-layer"]["wording_changed"], ["c-crossed"])

        # Adding a NEW correction successor to r-legacy_correction -> triggers hard Needs review!
        with self.p.results.open("a") as fh:
            fh.write(json.dumps({"id": "r-legacy_correction_v2", "mode": "exploration",
                                 "corrects_id": "r-legacy_correction", "metrics": {"wins": 5}}) + "\n")
        items = {x["id"]: x for x in knowledge.knowledge_view(self.repo)}
        self.assertEqual(items["per-head-note"]["state"], "needs_review")
        self.assertFalse(items["per-head-note"]["eligible_for_planner"])
        self.assertTrue(any("r-legacy_correction_v2" in r for r in items["per-head-note"]["needs_review_reasons"]))

        # Contesting c-crossed -> triggers hard Needs review on sva-direction-vs-layer!
        for c in claims:
            if c["id"] == "c-crossed":
                c["status"] = "contested"
        _write_jsonl(self.p.claims, claims)
        items = {x["id"]: x for x in knowledge.knowledge_view(self.repo)}
        self.assertEqual(items["sva-direction-vs-layer"]["state"], "needs_review")
        self.assertFalse(items["sva-direction-vs-layer"]["eligible_for_planner"])

    def test_stage_b_planner_lines_isolation_suspend_search_and_git_rollback(self):
        loop = self._loop()
        skills.configure(self.repo, {"op": "mode", "mode": "off", "team": "t1"})

        # Full checkpoint applies record + knowledge in one Git commit
        prop = self.p.cp(1) / "knowledge-proposal.json"
        prop.parent.mkdir(parents=True, exist_ok=True)
        prop.write_text(json.dumps({"changes": [{
            "id": "sva-granularity",
            "topic": "SVA granularity",
            "takeaway": "Single-direction and whole-layer swaps differ.",
            "explanation": "Swapping one direction won 19/20 vs 15/20 for the layer.",
            "limits": "GPT-2 Small development only.",
            "findings": ["f-minimal-pair"],
            "contrasts_with": [{"id": "f-per-head", "note": "Per-head probe, not late-layer."}],
            "reason": "Capture cross-milestone distinction.",
        }]}))
        before_sha = _git(self.repo, "rev-parse", "HEAD")
        loop.apply_record(1)
        after_sha = _git(self.repo, "rev-parse", "HEAD")
        self.assertNotEqual(before_sha, after_sha)
        self.assertTrue(self.p.knowledge.is_file())

        # Planner card includes compact topic index + open DIRECTIVE.md citation rule; local replan is read-only
        full_lines = "\n".join(knowledge.planner_lines(loop, self.p.cp(2) / "knowledge-proposal.json", local=False))
        local_lines = "\n".join(knowledge.planner_lines(loop, local=True))
        self.assertIn("sva-granularity", full_lines)
        self.assertIn("DIRECTIVE.md", full_lines)
        self.assertIn("knowledge-proposal.json", full_lines)
        self.assertIn("sva-granularity", local_lines)
        self.assertNotIn("knowledge-proposal.json", local_lines)

        # Coders & reviewers NEVER receive private knowledge-base injection via skills.advice()
        self.assertEqual(skills.advice(loop, "t1", 1), [])

        # Human search and agent search both find current topic; suspending hides it from planner & agent search without dirtying Git!
        self.assertTrue(any(h["kind"] == "topic" and h["id"] == "sva-granularity"
                            for h in record.search_project(self.repo, "granularity", include_private=False)["hits"]))
        knowledge.configure(self.repo, {"op": "suspend", "id": "sva-granularity"})
        self.assertEqual(_git(self.repo, "status", "--porcelain", "--", "research"), "")
        self.assertNotIn("sva-granularity", "\n".join(knowledge.planner_lines(loop, local=True)))
        self.assertFalse(any(h["kind"] == "topic" and h["id"] == "sva-granularity"
                             for h in record.search_project(self.repo, "granularity", include_private=False)["hits"]))
        self.assertTrue(any(h["kind"] == "topic" and h["id"] == "sva-granularity"
                            for h in record.search_project(self.repo, "granularity", include_private=True)["hits"]))
        knowledge.configure(self.repo, {"op": "restore", "id": "sva-granularity"})

        # Revision preserves history; retire hides from active view
        prop2 = self.p.cp(2) / "knowledge-proposal.json"
        prop2.parent.mkdir(parents=True, exist_ok=True)
        prop2.write_text(json.dumps({"changes": [{
            "id": "sva-granularity",
            "topic": "SVA granularity",
            "takeaway": "Updated takeaway after second check.",
            "explanation": "Swapping one direction won 19/20 vs 15/20 for the layer.",
            "limits": "GPT-2 Small development only.",
            "findings": ["f-minimal-pair"],
            "reason": "Tighten wording.",
        }]}))
        knowledge.apply_proposal(loop, prop2, 2)
        item = knowledge.knowledge_view(self.repo)[0]
        self.assertEqual(item["revision"], 2)
        self.assertEqual(len(item["history"]), 1)
        self.assertEqual(item["history"][0]["revision"], 1)

        # Git rollback to before_sha cleanly rolls back knowledge.jsonl!
        _git(self.repo, "reset", "--hard", before_sha)
        self.assertEqual(knowledge.knowledge_view(self.repo), [])


if __name__ == "__main__":
    unittest.main()
