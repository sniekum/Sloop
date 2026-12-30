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
from sloop import knowledge, plain, questions, record, skills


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

    def test_research_links_are_explicit_and_staged(self):
        p = self.p
        p.capabilities.write_text("".join(f"## C{i}: Part {i}\n- Milestones: M2\n" for i in range(1, 7)))
        entries, _ = questions.revise(p, {}, [dict(id="swap", question="What works?", milestones=["M2"],
                              claims=["c-crossed"], experiments=["r-legacy", "r-confirm"])], 1)
        _write_jsonl(p.knowledge, list(entries.values()))
        rv = record.record_view(self.repo)
        self.assertEqual([c["questions"] for c in rv["capabilities"]], [[]] * 6)
        for bad in [dict(capabilities=["C8"]), dict(capabilities=["C1", "C1"]),
                    dict(key_results=["r-legacy"]), dict(key_results=["r-nomode"]),
                    dict(key_results=["r-single", "r-single"])]:
            with self.assertRaises(ValueError):
                questions.revise(p, entries, [dict(id="swap", **bad)], 2)
        rows, _ = questions.revise(p, entries, [dict(id="swap", capabilities=["C4"], key_results=["r-single"])], 2)
        newer, _ = questions.revise(p, rows, [dict(id="swap", order=5)], 3)
        _write_jsonl(p.knowledge, list(newer.values()))
        rv = record.record_view(self.repo)
        self.assertEqual(rv["capabilities"][3]["questions"], ["swap"])
        self.assertEqual(rv["questions"][0]["direct"], ["r-legacy", "r-confirm"])
        self.assertEqual(rv["questions"][0]["key_results"], ["r-single"])
        self.assertEqual(questions.sources(rv)[0][2]["runs"][0]["id"], "r-single")
        cleared, _ = questions.revise(p, newer, [dict(id="swap", capabilities=[], key_results=[])], 4)
        self.assertEqual(cleared["swap"]["capabilities"], [])
        self.assertEqual(cleared["swap"]["history"][-1]["key_results"], ["r-single"])
        with p.results.open("a") as f:
            f.write('{"id":"replacement","corrects_id":"r-single"}\n')
        q = record.record_view(self.repo)["questions"][0]
        self.assertFalse(q["key_results"])
        self.assertTrue(q["alerts"])

    def test_search_prioritizes_research_and_keeps_exact_file_paths(self):
        path = self.repo / "docs" / "swap-table.md"
        path.parent.mkdir()
        path.write_text("# Swap notes")
        _git(self.repo, "add", "docs")
        _git(self.repo, "commit", "-qm", "doc")
        rows, _ = questions.revise(self.p, {}, [dict(id="limits", question="When does a swap work?")], 1)
        _write_jsonl(self.p.knowledge, list(rows.values()))
        hits = record.search_project(self.repo, "swap", limit=2, include_private=True)["hits"]
        self.assertIn("limits", [h["id"] for h in hits])
        self.assertNotIn("code", [h["kind"] for h in hits])
        path_hits = record.search_project(self.repo, "docs/swap-table.md", limit=1, include_private=True)["hits"]
        self.assertEqual(path_hits[0]["id"], "docs/swap-table.md")

    def test_navigation_edits_preserve_reviewed_answer_fingerprints(self):
        p = self.p
        p.capabilities.write_text("## C1: Compare models\n")
        rows, _ = questions.revise(p, {}, [dict(id="compare", question="Which approach worked?",
                       experiments=["r-single", "r-confirm"])], 1)
        _write_jsonl(p.knowledge, list(rows.values()))
        rv = record.record_view(self.repo)
        rv["questions"][0]["objections"] = {"r-confirm": {"science": ["Earlier issue"]}}
        before = questions.sources(rv)[0][2]
        # A past objection is visible in the reviewer context without changing the default run order.
        self.assertEqual(before["runs"][0]["id"], "r-single")
        self.assertTrue(before["review_concerns"])
        rv["questions"][0]["capabilities"] = ["C1"]
        self.assertEqual(questions.sources(rv)[0][2], before)
        rv["questions"][0]["key_results"] = ["r-confirm"]
        self.assertEqual(questions.sources(rv)[0][2]["runs"][0]["id"], "r-confirm")

    def test_highlights_require_distinct_groups(self):
        base = dict(team="t1", step=5, run="r", comparison_group="paired", mode="exploration")
        _write_jsonl(self.p.results, [dict(base, id="candidate"), dict(base, id="baseline")])
        row = dict(id="swap", question="What works?", experiments=["candidate", "baseline"])
        with self.assertRaisesRegex(ValueError, "distinct"):
            questions.revise(self.p, {}, [dict(row, key_results=row["experiments"])], 1)

    def test_relink_preview_cannot_change_science(self):
        p = self.p
        p.capabilities.write_text("## C1: Compare models\n")
        rows, _ = questions.revise(p, {}, [dict(id="swap", question="What works?", claims=["c-crossed"])], 1)
        _write_jsonl(p.knowledge, list(rows.values()))
        _git(self.repo, "add", "research")
        _git(self.repo, "commit", "-qm", "outline")
        data = {"questions": [dict(id="swap", capabilities=["C1"], key_results=["r-single"])]}
        with patch.object(plain, "plain_models", return_value=({"name":"test"}, None)), \
                patch.object(plain, "_call_with_session", return_value=(data, "", "")):
            draft = questions.organize(self.repo, {"op": "preview", "relink": True})
        self.assertEqual(knowledge.load_entries(p), rows)
        action = dict(draft, op="apply")
        with self.assertRaisesRegex(ValueError, "Only links"):
            questions.organize(self.repo, dict(action, questions=[dict(id="swap", question="Changed?")]))
        old = p.capabilities.read_text()
        p.capabilities.write_text(old + "## C2: Another part\n")
        with self.assertRaisesRegex(ValueError, "uncommitted"):
            questions.organize(self.repo, action)
        _git(self.repo, "commit", "-qam", "new part")
        with self.assertRaisesRegex(ValueError, "changed"):
            questions.organize(self.repo, action)
        p.capabilities.write_text(old)
        _git(self.repo, "commit", "-qam", "restore part")
        questions.organize(self.repo, action)
        with self.assertRaisesRegex(ValueError, "changed"):
            questions.organize(self.repo, action)
        q = knowledge.load_entries(p)["swap"]
        self.assertEqual((q["question"], q["claims"], q["capabilities"]), ("What works?", ["c-crossed"], ["C1"]))

    def test_planner_reads_live_claims_without_summaries(self):
        p, loop = self.p, self._loop()
        qs, _ = questions.revise(p, {}, [dict(id="swap", question="What works?", claims=["c-crossed", "c-head"])], 1)
        _write_jsonl(p.knowledge, list(qs.values()))
        for local in [True, False]:
            text = "\n".join(knowledge.planner_lines(loop, local=local, tid="t1" if local else None))
            self.assertIn("Single-direction swap won", text)
            self.assertIn("r-single", text)
            self.assertIn("exploration", text)
            self.assertNotIn('"claim": "c-head"', text)
        p.pending.write_text(json.dumps({"events":[{"claim":"c-crossed","status":"contested"}]}))
        self.assertNotIn("Single-direction swap won", "\n".join(knowledge.planner_lines(loop)))
        p.pending.unlink()
        with patch.object(knowledge, "_INDEX_BYTES", 10):
            self.assertNotIn("Single-direction swap won", "\n".join(knowledge.planner_lines(loop)))
        with patch.object(knowledge, "suspended_ids", return_value={"swap"}):
            self.assertNotIn("Single-direction swap won", "\n".join(knowledge.planner_lines(loop)))

    def test_question_outline_is_navigation_only(self):
        prop = self.p.cp(1) / "knowledge-proposal.json"
        prop.parent.mkdir(parents=True, exist_ok=True)
        rows = [dict(id="small", question="Does just one part work?", parent="agreement",
                     claims=["c-crossed"], milestones=["M1","M2"]),
                dict(id="agreement", question="How does agreement work?")]
        prop.write_text(json.dumps({"questions": rows}))
        loop = self._loop()
        self.assertEqual(set(knowledge.apply_proposal(loop, prop, 1)["applied"]), {"small", "agreement"})
        self.assertFalse(knowledge.apply_proposal(loop, prop, 1).get("applied"))
        self.assertFalse(knowledge.knowledge_view(self.repo))
        entries = knowledge.load_entries(self.p)
        for bad in ([dict(id="agreement", parent="small")],
                    [dict(id="third", question="What?", parent="small")],
                    [dict(id="small", claims=["unknown"])],
                    [dict(id="small", experiments=["r-dup"])],
                    [dict(id="small"), dict(id="small", parent="")]):
            with self.assertRaises(ValueError):
                questions.revise(self.p, entries, bad, 2)
        self.assertEqual(entries, knowledge.load_entries(self.p))
        self.assertIn("agreement", "\n".join(knowledge.planner_lines(loop, prop)))
        self.assertIn("agreement", str(record.search_project(self.repo, "agreement work", include_private=True)))
        self.assertNotIn("How does agreement work?", str(record.search_project(self.repo, "agreement work")))

    def test_summary_length_targets_allow_clear_short_overruns(self):
        for kind, field, limit in [("research", "what_we_know", 85), ("research", "why_uncertain", 55),
                                   ("experiment", "takeaway", 55)]:
            piece = dict.fromkeys(plain.FIELDS[kind], "A clear answer.")
            def check(n):
                piece[field] = "word " * n
                return plain.lint_plain_piece(kind, piece, rules={}, known_ac=set(), known_hy=set())
            self.assertEqual(check(limit + 2)["failures"], [])
            self.assertTrue(check(limit + 2)["warnings"])
            self.assertTrue(check(limit * 2)["failures"])
            self.assertTrue(check(0)["failures"])
        self.assertFalse(plain._passes({"pass": True, "accurate": False, "answerable": 5, "clarity": 5}))

    def test_retries_carry_review_advice_only_for_matching_evidence(self):
        src = {"question": "Will it transfer?"}
        draft = dict(src=plain._hash(src), plain={"short_answer": "Sometimes."},
                     review={"pass": False, "notes": "Explain why."})
        self.assertEqual(plain._previous_feedback(draft, src), {"earlier": draft["plain"], "notes": "Explain why."})
        self.assertEqual(plain._previous_feedback(draft, {"question": "Anything new?"}), {})
        self.assertEqual(plain._previous_feedback({}, src), {})

    def test_overview_keeps_next_test_from_supplied_branches_only(self):
        text = dict.fromkeys(plain.FIELDS["research"], "Explain the comparison.")
        text["whats_next"] = "Test the harder sentences."
        planned = {"planned": [{"objective": text["whats_next"]}]}
        for source in (planned, {"children": [planned]}, {"branches": [planned]},
                       {"branches": [{"subquestions": [planned]}]}):
            self.assertEqual(plain._clean("research", source, text)["whats_next"], text["whats_next"])
        for source in ({}, {"branches": [{"planned": []}]}, {"claims": [{"planned": ["no"]}]}):
            self.assertEqual(plain._clean("research", source, text)["whats_next"], "")

    def test_question_review_and_corrections(self):
        entries, _ = questions.revise(self.p, {}, [
            dict(id="main", question="What changes the answer?"),
            dict(id="swap", question="Does swapping work?", parent="main", claims=["c-crossed"]),
            dict(id="other", question="What about the last layer?", claims=["c-conf"])], 1)
        knowledge.save_entries(self.p, entries)
        rv = record.record_view(self.repo)
        self.assertEqual(next(e for e in rv["experiments"] if e["id"] == "r-single")["questions"], ["swap"])
        self.assertFalse(any(k == "claim" for _, k, *_ in plain._plain_todo(rv, plain.plain_sources(rv), {}, "", False)))
        answer = dict(title="Does swapping work?", short_answer="It helps in early tests.",
                      what_we_know="It won 19 of 20 comparisons.", why_uncertain="Only early tests ran.",
                      whats_next="A test no one planned.")
        def fake(model, prompt, repo, env, on_proc, stopped, what):
            pieces = json.loads(prompt.rsplit("## Pieces\n```json\n", 1)[-1].split("```")[0])
            if what.startswith("Writing"):
                return {"items": {p["key"]: answer for p in pieces}}, ""
            return {"items": {p["key"]: {"pass": True, "accurate": True, "answerable": 5, "clarity": 5}
                               for p in pieces}}, ""
        model = {"kind": "test", "name": "fake"}
        with patch.object(plain, "plain_models", return_value=(model, model)), patch.object(plain, "_cold_read_plain_chunk", return_value={}):
            plain.generate_plain(self.repo, milestone="research", call=fake)
        published = questions.reviewed(self.repo, rv)
        self.assertEqual(set(published), {"q:main", "q:swap", "q:other", "research"})
        self.assertEqual(published["q:swap"]["whats_next"], "")
        from sloop import brief_evidence, briefing, slides_story
        def swap_answer():
            prompt, anchors, _ = brief_evidence.shortlist(self.repo)
            self.assertIn("#q-swap", anchors)
            candidates = json.loads(prompt.splitlines()[-1])
            return next(q["answer"] for q in candidates["questions"] if q["ref"] == "#q-swap")
        self.assertEqual(swap_answer(), published["q:swap"]["short_answer"])
        self.assertNotIn("research", briefing.briefing_view(self.repo))
        fingerprint = slides_story.story_record_fingerprint(self.repo)
        with self.p.results.open("a") as f:
            f.write(json.dumps({"id": "unrelated", "mode": "confirmation"}) + "\n")
        self.assertEqual(questions.reviewed(self.repo, record.record_view(self.repo)), published)
        with self.p.results.open("a") as f:
            f.write(json.dumps({"id":"fix", "corrects_id":"r-single"}) + "\n")
        rv = record.record_view(self.repo)
        self.assertTrue(rv["questions"][0]["issues"])
        self.assertFalse(any(q["alerts"] for q in rv["questions"]))
        self.assertEqual(rv["claims"]["c-crossed"]["corrections"], {"r-single": "fix"})
        self.assertIsNone(swap_answer())
        self.assertNotEqual(fingerprint, slides_story.story_record_fingerprint(self.repo))
        self.assertEqual(set(questions.reviewed(self.repo, rv)), {"q:other"})
        self.assertEqual(set(plain.plain_view(self.repo, rv)["outdated"]), {"q:main", "q:swap", "research"})

    def test_corrections_resolve_only_after_science_review(self):
        q = dict(id="heads", question="What did the heads contribute?", claims=["c-head"])
        knowledge.save_entries(self.p, questions.revise(self.p, {}, [q], 1)[0])
        claims = record.jsonl_dicts(self.p.claims)
        head = next(c for c in claims if c["id"] == "c-head")
        head["evidence"].append(dict(kind="result", ref="r-legacy_correction", t=4))
        _write_jsonl(self.p.claims, claims)
        rv = record.record_view(self.repo)
        self.assertTrue(rv["claims"]["c-head"]["corrections"])
        self.assertFalse(rv["questions"][0]["alerts"])
        head["history"].append(dict(status="supported", by="t2-science", role="science", t=5))
        _write_jsonl(self.p.claims, claims)
        rv = record.record_view(self.repo)
        self.assertFalse(rv["claims"]["c-head"]["corrections"])
        self.assertFalse(rv["questions"][0]["alerts"])
        rows = record.jsonl_dicts(self.p.results)
        next(r for r in rows if r["id"] == "r-legacy_correction")["retracted"] = True
        _write_jsonl(self.p.results, rows)
        rv = record.record_view(self.repo)
        self.assertIn("A cited measurement was withdrawn.", rv["questions"][0]["alerts"])
        self.assertFalse(rv["claims"]["c-head"]["corrections"])
        self.assertTrue(rv["claims"]["c-head"]["evidence_problems"])

    def test_more_evidence_does_not_imply_conflict(self):
        claims = {c["id"]: c for c in record.jsonl_dicts(self.p.claims)}
        entry = dict(id="topic", topic="test", claims=["c-crossed"])
        rows = record.jsonl_dicts(self.p.results)
        results = {e["id"]: e for e in rows}
        sup = record.result_supersession(rows)
        entry["pins"] = knowledge.compute_pins(entry, claims, {}, results, sup, set())
        q = dict(id="probe", question="Which direction?", topics=["topic"])
        knowledge.save_entries(self.p, questions.revise(self.p, {"topic": entry}, [q], 1)[0])
        links = claims["c-crossed"]["evidence"]
        links.append(dict(kind="result", ref="r-confirm"))
        _write_jsonl(self.p.claims, list(claims.values()))
        rv = record.record_view(self.repo)
        self.assertTrue(rv["knowledge"][0]["refresh_only"])
        self.assertFalse(rv["knowledge"][0]["eligible_for_planner"])
        self.assertFalse(rv["questions"][0]["alerts"])
        links.pop(0)
        _write_jsonl(self.p.claims, list(claims.values()))
        rv = record.record_view(self.repo)
        self.assertFalse(rv["knowledge"][0]["refresh_only"])
        self.assertTrue(rv["questions"][0]["alerts"])
        links.append(dict(kind="result", ref="absent"))
        _write_jsonl(self.p.claims, list(claims.values()))
        self.assertIn("A cited measurement is missing.", record.record_view(self.repo)["questions"][0]["alerts"])

    def test_question_objections_and_active_work(self):
        rows = [dict(id="direction", question="Does direction matter?", claims=["c-crossed"])]
        knowledge.save_entries(self.p, questions.revise(self.p, {}, rows, 1)[0])
        self.p.directives.mkdir(exist_ok=True, parents=True)
        (self.p.directives / "D001-t1.md").write_text("### Question\ndirection\n### Objective\nTest a second direction.")
        self.p.state.write_text(json.dumps(self._loop().st))
        event = dict(kind="step", run="run1", team="t1", step=1, directive="D001", finalized=True,
                     verdicts=dict(bugs="OK", science="CHANGES"), results=["r-single"],
                     objections={"science": ["Split overlaps with training."]})
        _write_jsonl(self.p.feed, [event])
        rv = record.record_view(self.repo)
        src = questions.sources(rv)[0][2]
        self.assertIn("overlaps with training", str(src["review_concerns"]))
        self.assertTrue(src["dev_only"])
        self.assertIn("second direction", str(src["planned"]))
        _write_jsonl(self.p.feed, [event, dict(kind="rollback", run="run1", to=0)])
        newer = questions.sources(record.record_view(self.repo))[0][2]
        self.assertFalse(newer["review_concerns"])
        self.assertNotEqual(newer["source_hash"], src["source_hash"])

    def test_preview_is_read_only_and_apply_checks_sources(self):
        self.p.milestones.unlink()
        _git(self.repo, "add", "research")
        _git(self.repo, "commit", "-qm", "record")
        head = _git(self.repo, "rev-parse", "HEAD")
        data = {"questions": [dict(id="swap", question="What works?", claims=["c-crossed"])]}
        with patch.object(plain, "plain_models", return_value=({"name":"test"}, None)), \
                patch.object(plain, "_call_with_session", return_value=(data, "", "")):
            draft = questions.organize(self.repo, {"op": "preview"})
        self.assertFalse(self.p.knowledge.exists())
        action = dict(draft, op="apply")
        with self.assertRaisesRegex(ValueError, "changed"):
            questions.organize(self.repo, dict(action, stamp="old"))
        questions.organize(self.repo, action)
        self.assertEqual(_git(self.repo, "diff", "--name-only", head), "research/knowledge.jsonl")
        self.assertTrue(record.record_view(self.repo)["has_outline"])
        with self.assertRaisesRegex(ValueError, "already"):
            questions.organize(self.repo, action)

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
