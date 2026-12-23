"""Research memory integration checks. All projects are disposable and offline."""
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import config as cfg, history, skills, storage
from sloop.cards import review_objection_keys
from sloop.record import search_project
from sloop.util import Paths, jsonl_dicts, save_json
from test_workflow import _make_loop


def pack(path, reports):
    path.parent.mkdir(exist_ok=True, parents=True)
    with tarfile.open(path, "w:gz") as tf:
        for name, body in reports.items():
            info = tarfile.TarInfo(name)
            data = body.encode()
            info.size = len(data)
            if body == "SYMLINK":
                info.type = tarfile.SYMTYPE
                info.linkname = "/dev/null"
            tf.addfile(info, io.BytesIO(data))


def event(n, run="r", team="t1", verdict="CHANGES", **kw):
    return dict(kind="step", run=run, team=team, step=n, workstream="ws1", directive=f"D{n}",
                verdicts={"science": verdict, "bugs": "OK"}, status="STEP_DONE", **kw)


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Paths(Path(tmp.name))
        self.p.root.mkdir()

    def hits(self, q):
        return search_project(self.p.repo, q)["hits"]

    def feed(self, *rows):
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in rows))

    def test_archive_and_cleanup_fail_closed(self):
        p = self.p
        team = p.root / "teams" / "t2"
        root = team / cfg.LOOP
        save_json(p.state, {"run_id": "r"})
        (root / "steps/0003").mkdir(parents=True)
        (root / "steps/0003/review-science.md").write_text("MUST FIX: new issue\nVERDICT: CHANGES")
        pack(root / "archive/steps-0001-0001.tar.gz",
             {"steps/0001/review-science.md": "MUST FIX: older issue\nVERDICT: CHANGES"})
        for op in ("tarfile.open", "shutil.copyfile"):
            with patch("sloop.storage." + op, side_effect=OSError("full")):
                res = storage.cleanup_retired_teams(p.repo, set(), force_dirty=True)
                self.assertTrue(team.exists())
                self.assertIn("full", res["skipped"][0]["reason"])
        self.assertEqual(storage.cleanup_retired_teams(p.repo, set())["removed"], ["t2"])
        self.feed(event(1, team="t2"), event(3, team="t2"), dict(kind="checkpoint", run="r", id=1))
        history.import_reviews(p.repo)
        self.assertEqual(len(self.hits("issue")), 2)

    def test_wrapped_private_and_resolved(self):
        report = ("## MUST FIX\n- A real issue\n  continued\n- Another issue\n"
                  "CLAIM_NEW: withheld\nLESSON_CANDIDATE: private\n## Record\nsecret\nVERDICT: CHANGES")
        self.assertEqual(history.must_fix_items(report), ["A real issue continued", "Another issue"])
        self.assertEqual(review_objection_keys("science", report),
                         review_objection_keys("science", report.replace("\n  continued", " continued")))
        self.assertFalse(history.must_fix_items("## MUST FIX\nNone. Old issue resolved.\nVERDICT: OK"))

    def test_full_search_and_rollback(self):
        p = self.p
        self.feed(event(1, summary="ancient forecast", record=["neverpublish"], results=["public"]),
                  dict(kind="checkpoint", run="r", id=1),
                  event(2, summary="abandoned data"), dict(kind="rollback", run="r", to=1),
                  *[dict(kind="question", id=str(i)) for i in range(305)],
                  event(1, run="second", summary="recent forecast", finalized=True),
                  event(2, run="second", summary="neverpublish"))
        p.decisions.parent.mkdir()
        p.decisions.write_text('{"qid":"q1","answer":"early decision"}\n' + '{"answer":"more"}\n'*205)
        p.results.write_text('{"id":"public","notes":"searchable"}\n{"id":"pending","notes":"neverpublish"}')
        self.assertEqual({h["run"] for h in self.hits("forecast")}, {"r", "second"})
        self.assertEqual(len({h["target"] for h in self.hits("forecast")}), 2)
        self.assertEqual(len(self.hits("early decision")), 1)
        self.assertEqual(len(self.hits("searchable")), 1)
        self.assertFalse(self.hits("neverpublish"))
        self.assertFalse(self.hits("abandoned"))

    def test_legacy_backfill_scope_staleness_and_collisions(self):
        p = self.p
        self.feed(event(213, summary="registration"), event(222, verdict="OK"),
                  dict(kind="checkpoint", run="r", id=82))
        path = p.archive / "steps-0212-0222.tar.gz"
        pack(path, {"steps/0213/review-science.md": "## MUST FIX\n- Reproduction checks\n  before forecasts\nVERDICT: CHANGES",
                    "steps/0213/coder.md": "private",
                    "steps/0213/review-bugs.md": "MUST FIX: private\nVERDICT: CHANGES",
                    "../steps/0213/review-science.md": "MUST FIX: private\nVERDICT: CHANGES",
                    "steps/0222/review-science.md": "MUST FIX: private\nVERDICT: CHANGES",
                    "steps/0213/review-science.task.md": "SYMLINK"})
        original = p.feed.read_bytes()
        self.assertFalse(self.hits("reproduction"))
        for _ in range(2):
            history.import_reviews(p.repo)
        self.assertEqual(p.feed.read_bytes(), original)
        self.assertEqual(len(self.hits("reproduction forecast")), 1)
        self.assertFalse(self.hits("private"))
        with p.feed.open("a") as f:
            f.write(json.dumps(event(213, run="other", finalized=True)) + "\n")
        self.assertFalse(self.hits("reproduction"))
        p.feed.write_bytes(original)
        path.unlink()
        self.assertFalse(self.hits("reproduction"))

    def test_verified_correction_and_import_batches(self):
        p = self.p
        self.feed(event(1), event(2, verdict="OK"), event(3, verdict="OK"),
                  dict(kind="checkpoint", run="r", id=1))
        pack(p.archive / "run-r/files.tar.gz", {
            "steps/0001/review-science.md": "MUST FIX: reviewtarget\nVERDICT: CHANGES",
            "steps/0002/review-science.md": "MUST FIX: None. Resolved.\nVERDICT: OK",
            "steps/0003/review-science.md": "## Step 1 MUST FIX: handled\nVERDICT: OK",
            "steps/0001/review-bugs.md": "SYMLINK"})
        for i in range(26):
            pack(p.archive / f"steps-{i}.tar.gz", {"nested.tar.gz": "do not read"})
        self.assertTrue(history.import_reviews(p.repo)["more"])
        self.assertFalse(history.import_reviews(p.repo)["more"])
        detail = self.hits("reviewtarget")[0]["detail"]
        self.assertIn("handled at step 3", detail)
        self.assertNotIn("step 2", detail)
        self.assertFalse(self.hits("nested"))

    def test_final_review_transition_precedes_publication(self):
        loop = _make_loop(self.p.repo / "proj")
        t = loop.team("t1")
        t.update(step=1, phase="review", coder_status="STEP_DONE")
        d = loop.step_dir("t1", 1)
        d.mkdir(parents=True)
        (d / "coder.md").write_text("## For the human\nNegative finding.\nLESSON_CANDIDATE: secret")
        (d / "review-science.md").write_text(
            "## MUST FIX\n- This problem is real.\n## Record\nCLAIM_NEW: secret\nVERDICT: CHANGES")
        (d / "review-bugs.md").write_text("MUST FIX: None. secret\nVERDICT: OK")
        verdicts = [("CHANGES" if r == "science" else "OK", "", False) for r in cfg.REVIEW_ROLES]
        with patch.object(loop, "parallel", return_value=verdicts), patch.object(loop, "scan_record"), \
                patch.object(loop, "fire_event"), patch.object(loop, "flush_steps"):
            loop.phase_review("t1")
        saved = json.loads(loop.p.state.read_text())
        self.assertEqual(saved["teams"]["t1"]["last_step"], 1)
        self.assertFalse(loop.p.feed.exists())
        self.assertEqual(saved["unpublished_steps"][0]["objections"], {"science": ["This problem is real."]})
        loop.flush_steps(recover=True)
        self.assertEqual(len(search_project(loop.repo, "problem")["hits"]), 1)
        self.assertFalse(search_project(loop.repo, "secret")["hits"])

    def test_recovery_and_idempotence(self):
        loop = _make_loop(self.p.repo / "proj")
        p = loop.p
        entry = event(4, finalized=True)
        loop.st["unpublished_steps"] = [entry]
        loop.save()
        p.feed.write_text('{"partial"')
        loop.flush_steps(recover=True)
        loop.st["unpublished_steps"] = [entry]
        loop.flush_steps(recover=True)
        self.assertEqual(jsonl_dicts(p.feed), [entry])
        self.assertNotIn("unpublished_steps", loop.st)

    def test_compressed_run_and_limits(self):
        p = self.p
        self.feed(event(1), dict(kind="checkpoint", run="r", id=1))
        pack(p.archive / "run-r/files.tar.gz",
             {"steps/0001/review-science.md": "MUST FIX: sentinel\nVERDICT: CHANGES"})
        with patch.object(history, "_MAX_BYTES", 8):
            self.assertEqual(history.import_reviews(p.repo)["skipped"], 1)
        self.assertFalse(self.hits("sentinel"))


class SkillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "proj")
        self.p = loop.p
        for ctx in (patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False),
                    patch.object(loop, "request_briefing"), patch.object(loop, "ensure_team_agents"),
                    patch.object(loop, "archive_old"), patch.object(loop, "storage_hygiene")):
            ctx.start()
            self.addCleanup(ctx.stop)
        rows = [event(1, finalized=True, objections={"science": ["trigger leak"]}),
                event(2, verdict="OK", finalized=True, results=["r2"]),
                event(3, verdict="OK", finalized=True)]
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in rows))
        self.warning = dict(id="W1", type="warning", scope="ws1", trigger="When testing a shuffle",
                            action="Verify nuisance balance", exception="Paired designs need separate treatment",
                            reason="Observed a mismatch", sources=["r/t1/1"])
        self.strategy = dict(self.warning, id="S1", type="strategy", action="Probe paired controls",
                             sources=["r/t1/2"], comparison="r2")

    def mode(self, mode):
        skills.configure(self.p.repo, dict(op="mode", mode=mode, team="t1"))

    def apply(self, k, changes, ids=None, base=None):
        loop = self.loop
        loop.st["checkpoint"] = {"id": k, "reason": "scheduled", "plan_value": "CONTINUE"}
        self.p.cp(k).mkdir(exist_ok=True, parents=True)
        self.p.plan.write_text("## Workstream: ws1\n### Milestone\nM1\n### Objective\nTest.\n")
        save_json(self.p.cp(k) / "skills-proposal.json",
                  {"base_version": loop.st.get("skill_version", "") if base is None else base,
                   "changes": changes, "nominations": {"ws1": ids or ["W1", "S1"]}})
        loop.cp_apply(k)

    def test_off_inspect_and_immediate_delivery(self):
        loop = self.loop
        self.assertEqual(skills.view(self.p.repo)["mode"], "off")
        self.apply(1, [self.warning])
        self.assertNotIn("W1", loop.coder_card("t1", 4, False))
        self.mode("inspect")
        self.apply(2, [self.warning])
        self.assertNotIn("Verify nuisance", loop.coder_card("t1", 5, False))
        loop.st["checkpoint"] = {"id": 3, "reason": "scheduled"}
        self.assertIn("W1", loop.planner_card(3, False))
        self.mode("pilot")
        self.apply(3, [dict(self.warning, action="Updated warning"), self.strategy])
        t = loop.team("t1")
        t["step"] = 6
        card = loop.coder_card("t1", 6, False)
        self.assertIn("Updated warning", card)
        self.assertNotIn("Verify nuisance", card)
        self.assertIn("Probe paired controls", card)
        self.assertNotIn("Updated warning", loop.coder_card("t1", 7, False))
        self.assertNotIn("Updated warning", loop.review_card("t1", "science", 6, True))
        self.assertNotIn("Updated warning", (self.p.root / "DIRECTIVE.md").read_text())
        skills.card_written(loop, loop.agent_of("t1", "coder"))
        data = skills.view(self.p.repo)
        self.assertEqual(data["offers"][0]["offered"], ["W1", "S1"])
        self.assertEqual(len(data["history"]), 2)
        self.assertFalse(search_project(self.p.repo, "Updated warning")["hits"])
        path = self.p.root / "resume.md"
        path.write_text(card)
        self.mode("off")
        skills.check_resume(loop, "t1", 6, path)
        self.assertNotIn("Updated warning", path.read_text())
        self.assertIn("Task card", path.read_text())

    def test_failed_revision_stale_base_and_malformed(self):
        self.mode("pilot")
        self.apply(1, [self.warning])
        ver = self.loop.st["skill_version"]
        self.apply(2, [dict(self.warning, sources=["r/t1/2"])])
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 5, False))
        self.apply(3, [], base="stale")
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 6, False))
        self.apply(4, [{"id": None}])
        self.assertEqual(self.loop.st["skill_version"], ver)
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 7, False))

    def test_scope_limits_retirement_and_suspension(self):
        self.mode("pilot")
        self.apply(1, [self.warning, dict(self.warning, id="W2", scope="M1"),
                       dict(self.warning, id="W3", scope="other")], ["W3", "W2", "W1"])
        card = self.loop.coder_card("t1", 4, False)
        self.assertIn("W2", card)
        self.assertNotIn("W3", card)
        self.assertNotIn("W1", card)
        self.apply(2, [])
        skills.configure(self.p.repo, {"op": "suspend", "id": "W1"})
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 5, False))
        self.apply(3, [dict(self.warning, reason="new reason")])
        self.assertNotIn("W1", self.loop.coder_card("t1", 6, False))
        skills.configure(self.p.repo, {"op": "restore", "id": "W1"})
        self.apply(4, [dict(id="W1", retire=True, reason="counterexample")])
        self.assertNotIn("W1", skills.view(self.p.repo)["entries"])

    def test_local_selection_evidence_and_capacity(self):
        self.mode("pilot")
        invalid = dict(self.strategy)
        del invalid["comparison"]
        self.apply(1, [invalid])
        self.assertFalse(skills.view(self.p.repo)["entries"])
        self.apply(2, [dict(invalid, sources=["r/t1/2", "r/t1/3"])])
        v = self.loop.st["skill_version"]
        path = self.p.root / "lr.skills-proposal.json"
        save_json(path, dict(base_version=v, changes=[self.warning]))
        self.assertFalse(skills.prepare(self.loop, path))
        save_json(path, dict(base_version=v, nominations={"ws1": ["S1"]}))
        self.assertIn("S1", skills.prepare(self.loop, path)["eligible"])
        self.apply(3, [dict(self.warning, id=f"W{i}") for i in range(12)])
        self.assertEqual(v, self.loop.st["skill_version"])
        self.p.feed.write_text("")
        self.assertFalse(skills.prepare(self.loop, path)["eligible"])

    def test_snapshot_retry_and_real_rollback(self):
        self.mode("pilot")
        loop = self.loop
        self.apply(1, [self.warning])
        old = loop.st["skill_version"]
        self.apply(2, [dict(self.warning, action="Wrong assumption")])
        new = loop.st["skill_version"]
        self.assertNotEqual(old, new)
        with patch.object(loop, "alert"):
            loop.do_rollback({"rollback_to": 1})
        self.assertEqual(loop.st["skill_version"], old)
        self.assertNotIn("skill_selection", loop.team("t1"))
        path = self.p.cp(2) / "skills-proposal.json"
        with patch.object(loop, "ev"):
            retry = skills.prepare(loop, path, 2)
            self.assertEqual(retry["version"], new)
            self.assertEqual(loop.st["skill_version"], old)

    def test_selection_guards_and_word_limit(self):
        self.mode("pilot")
        wide = dict(self.warning, trigger="a " * 120, action="probe " * 120, exception="limit " * 40)
        self.apply(1, [wide, self.strategy])
        card = self.loop.coder_card("t1", 4, False)
        self.assertNotIn("warning w1", card.lower())
        self.assertNotIn("probe probe", card)
        self.assertIn("Probe paired controls", card)
        self.apply(2, [self.warning])
        self.loop.team("t1")["swarm"] = {"status": "exploring"}
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 5, False))

    def test_pending_results_and_candidate_notes(self):
        self.mode("inspect")
        loop = self.loop
        key = loop.st["run_id"]
        loop.st["checkpoint"] = {"id": 4, "reason": "scheduled"}
        event4 = event(4, run=key, finalized=True, verdict="OK", results=["r4"])
        event4["status"] = "WAITING"
        with self.p.feed.open("a") as f:
            f.write(json.dumps(event4) + "\n")
        self.p.results.write_text('{"id":"r4","metrics":{"correct":7}}')
        loop.team("t1")["cp_steps"] = [4]
        d = loop.step_dir("t1", 4)
        d.mkdir(parents=True)
        (d / "coder.md").write_text("LESSON_CANDIDATE: compare matched rivals\nSTATUS: WAITING")
        card = loop.planner_card(4, False)
        self.assertIn("compare matched rivals", card)
        self.assertIn("skills-proposal.json", card)
        self.assertIn("WAITING", card)
        self.apply(4, [dict(self.strategy, sources=[key + "/t1/4"], comparison="r4")])
        self.assertFalse(skills.view(self.p.repo)["entries"])


if __name__ == "__main__":
    unittest.main()
