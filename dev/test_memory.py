"""Research memory integration checks. All projects are disposable and offline."""
import fcntl
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import config as cfg, history, learning, memory_words, skill_recovery, skills, storage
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
        for args in (("init", "-q", "-b", "main"), ("-c", "user.name=Test", "-c", "user.email=t@example.org",
                     "commit", "-qm", "init", "--allow-empty"), ("worktree", "add", "-qb", "loop/r-t2", str(team))):
            subprocess.run(["git", *args], cwd=p.repo, check=True)
        save_json(p.state, dict(run_id="r", branch="main", teams={"t2": dict(
            active=False, workdir=f"{cfg.LOOP}/teams/t2", branch="loop/r-t2")}))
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
                event(2, verdict="OK", finalized=True, results=["r2"], milestone="M1"),
                event(3, verdict="OK", finalized=True)]
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in rows))
        self.p.results.write_text('{"id":"r2"}\n')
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

    def learn(self, callback):
        chosen = dict(name="Fake", kind="codex", spec="codex", args=[])
        job = learning.HistoryPass(self.p.repo, chosen, {})
        with patch.object(learning.briefing, "run_readonly", side_effect=callback):
            job.run()
        return learning.status(self.p.repo)

    def test_memory_default_is_independent_of_brief_and_respects_choices(self):
        models = [dict(name="Codex", kind="codex", args=[], ok=True),
                  dict(name="Claude Code", kind="claude", args=[], ok=True)]
        with patch.object(cfg, "available_chat_models", return_value=models), \
                patch.object(cfg, "config_file", return_value=self.p.repo / "config.py"), \
                patch.object(cfg, "model_catalog", return_value={"labels": {}}), \
                patch.object(cfg, "BRIEFING_MODEL", "Codex"):
            chosen, _ = learning.memory_model()
            self.assertEqual(chosen["spec"], "claude:opus@high")
            self.assertEqual(chosen["args"], ["--model", "opus", "--effort", "high"])
            self.assertEqual(learning.memory_model("Codex")[0]["kind"], "codex")
            models[1]["ok"] = False
            self.assertEqual(learning.memory_model()[0]["kind"], "codex")
            self.assertFalse(learning.memory_model("claude:opus")[0]["ok"])
            models.pop()
            self.assertEqual(learning.memory_model()[0]["kind"], "codex")

    def test_memory_model_preferences_are_independent(self):
        models = [dict(name="Codex", kind="codex", args=[], ok=True),
                  dict(name="Claude Code", kind="claude", args=[], ok=True)]
        path = self.p.repo / "config.py"
        path.write_text("MEMORY_MODEL = 'codex:example@medium'\nMEMORY_REVIEW_MODEL = ''\n"
                        "PLAIN_REVIEW_MODEL = 'Codex'\nHISTORY_MODEL = 'claude:opus@high'\n")
        with patch.object(cfg, "available_chat_models", return_value=models), \
                patch.object(cfg, "config_file", return_value=path), \
                patch.object(cfg, "model_catalog", return_value={"labels": {}}):
            writer, _ = learning.memory_model(setting="MEMORY_MODEL")
            reviewer, _, _ = memory_words.resolve_cross_provider_reviewer("MEMORY_REVIEW_MODEL", writer["kind"], reload=False)
            self.assertEqual(writer["spec"], "codex:example@medium")
            self.assertEqual(reviewer["kind"], "claude")
            self.assertEqual(learning.memory_model()[0]["spec"], "claude:opus@high")
            path.unlink()
            # The implicit Gemini reviewer falls back when CHAT_MODELS omits Antigravity.
            reviewer, _, _ = memory_words.resolve_cross_provider_reviewer("MEMORY_REVIEW_MODEL", "claude", reload=False)
            self.assertEqual(reviewer["kind"], "codex")
            path.write_text("MEMORY_REVIEW_MODEL = 'agy:gemini-4-neon@high'\n")
            self.assertIsNone(memory_words.resolve_cross_provider_reviewer("MEMORY_REVIEW_MODEL", "claude", reload=False)[0])

    def test_memory_words_check_cache_and_keep_agent_evidence_intact(self):
        self.mode("inspect")
        self.apply(1, [self.warning])
        self.p.notebook.write_text("## Human constraints\nDo not exceed $20.\n## Decisions\nTest again.")
        repo = self.p.repo
        calls = []
        simple = dict(action="Check the two groups.", trigger="Before you compare them.",
                      reason="They may differ.", exception="Skip if the groups are identical.")
        approved = {"accurate": True, "answerable": 5, "clarity": 5, "pass": True}

        def model(repo, model, task, context, items, env, stopped):
            calls.append(list(items))
            if task == memory_words._CHECK:
                return {key: approved for key in items}
            out = {}
            for k, v in items.items():
                if v["type"] == "instructions":
                    self.assertNotIn("Test again", v["text"])
                    out[k] = dict(rules=[dict(topic="Budget", text="Spend at most $20.")])
                else:
                    out[k] = simple
            return out

        def view():
            return memory_words.view(repo, skills.view(repo))

        def refresh(stamp):
            memory_words.refresh(repo, stamp, {}, lambda: False)

        with patch.object(memory_words, "state_dir", return_value=repo.parent), \
                patch.object(learning, "memory_model", return_value=({"ok": True, "kind": "claude"}, "Opus")), \
                patch.object(memory_words, "resolve_cross_provider_reviewer", return_value=({"kind": "codex"}, "", "")), \
                patch.object(memory_words, "_call", side_effect=model):
            first = view()
            self.assertEqual(first["missing"], 2)
            refresh(first["stamp"])
            self.assertEqual(view()["items"]["lesson/W1"], simple)
            self.assertNotIn("notebook", view()["items"])
            with patch.object(cfg, "MEMORY_MODEL", "Codex"), patch.object(cfg, "MEMORY_REVIEW_MODEL", ""):
                updated = view()
                self.assertNotEqual(updated["stamp"], first["stamp"])
                self.assertEqual(updated["missing"], 0)
                refresh(updated["stamp"])
            refresh(first["stamp"])
            self.assertEqual(len(calls), 2)
            self.assertEqual(skills.view(repo)["entries"]["W1"]["action"], self.warning["action"])
            self.assertIn("Do not exceed $20.", self.p.notebook.read_text())
            self.assertEqual(view()["items"]["instructions"]["rules"][0]["text"], "Spend at most $20.")
            self.p.notebook.write_text("## Human constraints\nDo not exceed $20.\n## Decisions\nWork stopped.")
            self.assertIn("instructions", view()["items"])
            self.assertNotIn("notebook", view()["items"])
            refresh(first["stamp"])
            self.assertEqual(len(calls), 2)
            approved["accurate"] = False
            self.p.notebook.write_text("## Human constraints\nDo not exceed $15.")
            refresh(view()["stamp"])
            self.assertEqual(calls[-2:], [["0"], ["0"]])
            self.assertEqual(view()["missing"], 1)
            self.mode("off")
            refresh(view()["stamp"])
            self.assertEqual(len(calls), 2 + 2 * (1 + memory_words._MAX_REVISIONS))
            self.p.notebook.write_text("## Human constraints\nDo not exceed $10.")
            self.assertNotIn("instructions", view()["items"])
            self.assertEqual(view()["missing"], 1)
            self.mode("inspect")
            refresh(view()["stamp"])
            self.assertNotIn("instructions", view()["items"])  # reviewer rejected a changed limit

    def test_memory_repeated_revisions_resume_with_feedback_and_publish_only_after_review(self):
        repo = self.p.repo
        self.mode("inspect")
        self.apply(1, [self.warning, self.strategy])
        data = skills.view(repo)
        requests = []
        accepted = {"accurate": True, "answerable": 5, "clarity": 5, "pass": True}
        approve = False

        def model(repo, model, task, context, items, env, stopped):
            if task == memory_words._WRITE:
                requests.append(items)
                return {k: dict(action=f"Check group {len(requests)}.", trigger="Before the test.",
                                reason="The groups may differ.", exception="Skip identical groups.") for k in items}
            return {k: accepted if approve or x["original"]["type"] == "strategy"
                    else {"pass": False, "notes": f"Check rule {len(requests)}."} for k, x in items.items()}

        with patch.object(memory_words, "state_dir", return_value=repo.parent), \
                patch.object(learning, "memory_model", return_value=({"ok": True, "kind": "claude"}, "Opus")), \
                patch.object(memory_words, "resolve_cross_provider_reviewer", return_value=({"kind": "codex"}, "", "")), \
                patch.object(memory_words, "_call", side_effect=model):
            stamp = memory_words.view(repo, data)["stamp"]
            memory_words.refresh(repo, stamp, {}, lambda: False)
            self.assertEqual(len(requests), 4)
            self.assertEqual(len(requests[0]), 2)
            for i, batch in enumerate(requests[1:], 1):
                self.assertEqual(len(batch), 1)
                request = next(iter(batch.values()))
                self.assertEqual(request["type"], "warning")
                self.assertEqual(request["notes"], f"Check rule {i}.")
                self.assertEqual(request["previous"]["action"], f"Check group {i}.")
            partial = memory_words.view(repo, data)
            self.assertEqual(list(partial["items"]), ["lesson/S1"])
            self.assertEqual(partial["revising"], 1)
            self.assertNotIn("Check rule", json.dumps(partial))
            approve = True
            memory_words.refresh(repo, stamp, {}, lambda: False)
            retry, = requests[-1].values()
            self.assertEqual(retry["notes"], "Check rule 4.")
            self.assertEqual(retry["previous"]["action"], "Check group 4.")
            final = memory_words.view(repo, data)
            self.assertEqual((final["missing"], final["revising"]), (0, 0))
            self.assertEqual(final["items"]["lesson/W1"]["action"], "Check group 5.")
            self.assertEqual(final["items"]["lesson/S1"], partial["items"]["lesson/S1"])
            self.assertNotIn("Check rule", memory_words.cache_file(repo).read_text())

    def test_memory_avoids_overlapping_summary_passes_in_separate_apps(self):
        repo = self.p.repo
        with patch.object(memory_words, "state_dir", return_value=repo.parent):
            path = memory_words.cache_file(repo)
            path.parent.mkdir(exist_ok=True)
            with path.with_suffix(".lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                self.assertFalse(memory_words.refresh(repo, "stale", {}, lambda: False)["ok"])
            self.assertTrue(memory_words.refresh(repo, "stale", {}, lambda: False)["ok"])

    def test_memory_summary_cancellation_is_not_a_model_error(self):
        model = {"kind": "claude", "args": []}
        with patch.object(memory_words.briefing, "run_readonly", return_value=("", "Stopped.")):
            self.assertEqual(memory_words._call(self.p.repo, model, "", "", {}, {}, lambda: True), {})
            with self.assertRaisesRegex(ValueError, "Stopped"):
                memory_words._call(self.p.repo, model, "", "", {}, {}, lambda: False)

    def test_memory_words_revise_only_the_rejected_instructions(self):
        repo = self.p.repo
        terms = memory_words.plain._repo_term_context(repo)
        inputs = {"0": dict(type="instructions", text="Do not spend over $20 across teams."),
                  "1": dict(type="instructions", text="Use the test set once.")}
        bad = dict(rules=[dict(topic="Budget", text="Spend up to $20 per team.")])
        good = dict(rules=[dict(topic="Budget", text="Spend at most $20 across all teams.")])
        second = dict(rules=[dict(topic="Testing", text="Use the test set once.")])
        ok = {"accurate": True, "answerable": 5, "clarity": 5, "pass": True}
        replies = [{"0": bad, "1": second}, {"0": {"notes": "Keep the shared limit."}, "1": ok},
                   {"0": good}, {"0": ok}]
        cache = {}
        with patch.object(memory_words, "state_dir", return_value=repo.parent), \
                patch.object(memory_words, "_call", side_effect=replies) as call:
            memory_words._summarize(repo, inputs, {}, {}, "", terms, {}, lambda: False, cache)
        retry = call.call_args_list[2].args[4]
        self.assertEqual(list(retry), ["0"])
        self.assertIn("shared limit", retry["0"]["notes"])
        self.assertEqual(retry["0"]["previous"], bad)
        self.assertEqual(cache[memory_words.plain._hash(inputs["0"])], good)
        self.assertEqual(cache[memory_words.plain._hash(inputs["1"])], second)

    def test_memory_words_let_the_reader_judge_compounds_and_retry_specific_problems(self):
        repo = self.p.repo
        terms = ({}, set(), set())
        item = dict(trigger="Before combining results.", action="Check the table row-by-row.",
                    reason="A mismatch can hide an error.", exception="Skip identical copies.")
        # Other plain-language surfaces retain their existing glossary policy.
        self.assertTrue(memory_words.plain.lint_plain_text(item["action"], set(), set(), {})[0])
        self.assertEqual(memory_words._clean(self.warning, item, terms), item)
        invalid = dict(item, reason="Check the XYZZY.")
        cache = {}
        with patch.object(memory_words, "state_dir", return_value=repo.parent), \
                patch.object(memory_words, "_MAX_REVISIONS", 1), \
                patch.object(memory_words, "_call", side_effect=[{"0": invalid}, {"0": item},
                                                                  {"0": {"pass": False}}]) as call:
            memory_words._summarize(repo, {"0": self.warning}, {}, {}, "", terms, {}, lambda: False, cache)
        retry = call.call_args_list[1].args[4]["0"]
        self.assertIn("reason", retry["notes"])
        self.assertIn("XYZZY", retry["notes"])
        self.assertEqual(retry["previous"], invalid)
        self.assertEqual(call.call_args_list[2].args[4]["0"]["explanation"], item)
        self.assertNotIn(memory_words.plain._hash(self.warning), cache)  # never publish a rejected draft

    def test_memory_words_discard_incomplete_or_jargon_filled_explanations(self):
        terms = memory_words.plain._repo_term_context(self.p.repo)
        sample = dict(trigger="Test the result.", action="Read .herdr-loop/steps/0001/report.md",
                      reason="A prior error.", exception="Only once.")
        self.assertIsNone(memory_words._clean(self.warning, sample, terms))
        self.assertIsNone(memory_words._clean(self.warning, dict(sample, action="Test it.", exception=""), terms))

        src = {"type": "instructions"}
        rule = dict(topic="Budget", text="Spend up to $10.")
        for invalid in ([], [None], [rule, dict(rule, text="")], "text", [dict(rule, text=sample["action"])],
                        [dict(rule, scope="sometimes")]):
            self.assertIsNone(memory_words._clean(src, {"rules": invalid}, terms))
        self.assertEqual(memory_words._clean(src, {"rules": [dict(rule, scope="confirmation-only")]}, terms),
                         {"rules": [dict(rule, scope="confirmation-only")]})
        self.assertEqual(memory_words._clean(src, {"rules": [dict(rule, scope="always")]}, terms),
                         {"rules": [dict(rule, scope="always")]})
        self.p.notebook.write_text("## Human constraints\n- [confirmation-only] Hold out split Z.\n## Notes\nDone.\n")
        with patch.object(memory_words, "state_dir", return_value=self.p.repo.parent):
            iv = memory_words.instructions_view(self.p.repo)
            self.assertEqual(iv["raw"], "- [confirmation-only] Hold out split Z.")
            self.assertEqual(iv["rules"], [])
        notes = dict(progress="This is too long. " * 12, decisions="", next="")
        self.assertIsNone(memory_words._clean({"type": "notebook"}, notes, terms))

    def test_first_open_and_upgrade(self):
        repo = self.p.repo
        state = repo.parent / "app-state"
        state.mkdir()
        with patch.object(learning, "state_dir", return_value=state), \
                patch.object(cfg, "resolve_model_setting", return_value=(None, "", "Brief", [])), \
                patch.object(learning.briefing, "run_readonly") as model:
            self.mode("inspect")
            offered = learning.invitation(repo)
            self.assertEqual((offered["reviewed"], offered["model"]), (3, "Brief"))
            learning.invitation(repo, "later")
            self.assertNotIn("offer", learning.invitation(repo))
            with patch.object(learning.time, "time", return_value=time.time() + 86401):
                self.assertTrue(learning.invitation(repo)["offer"])
            learning.invitation(repo, "skip")
            self.assertNotIn("offer", learning.invitation(repo))
            self.assertEqual(skills.settings(self.p)["mode"], "inspect")
            self.assertFalse(model.called)
            fresh = repo.parent / "fresh"
            fresh.mkdir()
            (fresh / "README.md").write_text("New project")
            self.assertTrue(learning.invitation(fresh)["fresh"])
            self.assertFalse((fresh / cfg.LOOP).exists())

    def test_invitation_preserves_choices_and_handles_model_failure(self):
        repo = self.p.repo
        with patch.object(cfg, "resolve_model_setting", return_value=(None, "", "absent", [])):
            with self.assertRaises(ValueError):
                learning.start(repo, "", {}, opt_in="auto")
        self.assertFalse(skills.settings(self.p))
        for mode in ("off", "pilot", "auto"):
            self.mode(mode)
            self.assertNotIn("offer", learning.invitation(repo))
            with self.assertRaises(ValueError):
                skills.configure(repo, {"op": "inspect"})
            self.assertEqual(skills.settings(self.p)["mode"], mode)
        self.mode("inspect")
        with self.assertRaises(ValueError):
            skills.configure(repo, {"op": "auto"})
        self.assertEqual(learning.invitation(repo)["opt_in"], "inspect")

    def test_import_without_sloop_candidate_only(self):
        repo = self.p.repo
        self.p.feed.unlink()
        docs = repo / "docs"
        docs.mkdir()
        (docs / "report.md").write_text("test methods first")
        (docs / "private-notes.md").write_text("never send")
        (docs / "unrelated.md").symlink_to(docs / "private-notes.md")
        (repo / "experiments").mkdir()
        (repo / "experiments" / "metrics.jsonl").write_text('{"paired": 1}')
        (repo / "experiments" / "terminal.log").write_text("never send")
        state = repo.parent / "app-state"
        state.mkdir()
        chosen = dict(name="Fake", kind="codex", spec="codex", args=[], ok=True)
        calls = []

        def model(chosen, cmd, cwd, **kw):
            calls.append(cmd[-1])
            lesson = dict(self.warning, scope="project", sources=["file:docs/report.md"])
            return json.dumps({"lessons": [lesson]}), ""

        with patch.object(learning, "state_dir", return_value=state), \
                patch.object(cfg, "resolve_model_setting", return_value=(chosen, "", "Fake", [])), \
                patch.object(learning.briefing, "run_readonly", side_effect=model):
            source = learning.invitation(repo)["sources"]
            self.assertFalse(calls)
            self.assertEqual(set(source["files"]), {"docs/report.md", "experiments/metrics.jsonl"})
            (docs / "review.md").write_text("late source")
            with self.assertRaises(ValueError):
                learning.start(repo, "", {}, opt_in="auto", digest=source["digest"])
            self.assertFalse(skills.settings(self.p))
            source = learning.invitation(repo)["sources"]
            option = learning.invitation(repo)["opt_in"]
            self.assertEqual(option, "auto")
            learning.start(repo, "", {}, opt_in=option, digest=source["digest"])
            end = time.monotonic() + 3
            while learning.status(repo)["busy"] and time.monotonic() < end:
                time.sleep(.01)
            self.assertEqual(learning.status(repo)["phase"], "complete")
            self.assertNotIn("offer", learning.invitation(repo))
        self.assertIn("paired", calls[0])
        self.assertIn("git:", calls[0])
        self.assertNotIn("never send", " ".join(calls))
        view = skills.view(repo)
        self.assertTrue(view["learned"]["repository"])
        self.assertEqual(view["mode"], "auto")
        self.assertFalse(view["entries"])
        self.loop.st["checkpoint"] = {"id": 1, "reason": "scheduled"}
        card = self.loop.planner_card(1, False)
        self.assertIn("Unverified repository leads", card)
        self.assertIn("Verify nuisance", card)
        self.apply(1, [dict(self.warning, sources=["file:docs/report.md"])])
        self.assertFalse(skills.view(repo)["entries"])
        (docs / "report.md").write_text("changed evidence")
        self.assertEqual(skills.view(repo)["learned"]["stale"], 1)

    def test_history_review_archive_to_planner(self):
        self.mode("inspect")
        loop = self.loop
        rows = [event(1, summary="Initial test", record=["private pending edit"]),
                event(2, verdict="OK", results=["r2"], summary="Successful control"),
                event(3, verdict="OK", summary="Informative negative"),
                dict(kind="checkpoint", run="r", id=1),
                event(4, verdict="OK", summary="rolled back case", finalized=True),
                dict(kind="rollback", run="r", to=1),
                event(5, verdict="OK", summary="still in flight")]
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in rows))
        self.p.results.write_text('{"id":"r2","metrics":{"win":2}}\n{"id":"unreviewed","notes":"hidden"}')
        self.p.notebook.write_text("Existing tactic")
        pack(self.p.archive / "steps-0001-0003.tar.gz", {
            "steps/0001/review-science.md": "MUST FIX: leaked label\nVERDICT: CHANGES",
            "steps/0002/review-science.md": "Step 1 MUST FIX: fixed\nVERDICT: OK",
            "steps/0003/inbox.md": "private message"})
        before = self.p.feed.read_bytes()
        prompts = []

        def model(chosen, cmd, cwd, **kw):
            self.assertNotEqual(cwd, self.p.repo)
            prompts.append(cmd[-1])
            return json.dumps({"lessons": [self.warning, self.strategy]}), ""

        self.assertEqual(self.learn(model)["phase"], "complete")
        self.assertEqual(len(prompts), 2)
        cases = json.loads(prompts[0].splitlines()[-1])["items"]
        self.assertEqual([c["source"] for c in cases], ["r/t1/1", "r/t1/2", "r/t1/3"])
        self.assertEqual(cases[0]["corrections"]["science"]["source"], "r/t1/2")
        self.assertIn("leaked label", prompts[0])
        self.assertIn("Informative negative", prompts[0])
        self.assertIn("win", prompts[0])
        self.assertIn("Existing tactic", prompts[1])
        self.assertIn(skills.LESSON_WRITING, prompts[1])
        self.assertNotIn(skills.LESSON_WRITING, prompts[0])  # retain saved history batches
        self.assertNotRegex(" ".join(prompts), "private pending|private message|in flight|rolled back|hidden")
        self.assertEqual(self.p.feed.read_bytes(), before)
        view = skills.view(self.p.repo)
        self.assertFalse(view["entries"])
        self.assertEqual(len(view["learned"]["drafts"]), 2)
        self.assertFalse(skills.view(self.p.repo, include_drafts=False)["learned"])
        self.assertFalse(any(key.startswith("draft/") for key in memory_words._sources(view)))
        self.assertFalse(view["seen"])
        loop.st["checkpoint"] = {"id": 1, "reason": "scheduled"}
        self.assertNotIn("Verify nuisance", "\n".join(skills.planner_lines(loop, self.p.plan, local=True)))
        self.assertIn("Verify nuisance", loop.planner_card(1, False))
        self.assertNotIn("Verify nuisance", loop.review_card("t1", "science", 2, True))
        self.assertNotIn("Verify nuisance", loop.coder_card("t1", 3, False))
        self.p.cp(1).mkdir(exist_ok=True, parents=True)
        self.p.plan.write_text("## Workstream: ws1\n### Milestone\nM1\n### Objective\nTest.\n")
        save_json(self.p.cp(1) / "skills-proposal.json", dict(base_version="", changes=[self.warning]))
        loop.cp_apply(1)
        self.assertIn("W1", skills.view(self.p.repo)["entries"])
        self.assertTrue(skills.view(self.p.repo)["seen"])
        loop.st["checkpoint"] = {"id": 2, "reason": "scheduled"}
        self.assertNotIn("Ranked drafts", loop.planner_card(2, False))
        self.assertNotIn("Probe paired controls", loop.planner_card(2, False))

    def test_history_review_has_separate_call_limit(self):
        brief = learning.briefing
        self.assertEqual(cfg.HISTORY_REVIEW_TIMEOUT_SEC, 7200)
        with patch.object(cfg, "CHAT_TIMEOUT_SEC", 900), patch.object(brief.subprocess, "Popen") as popen, \
                patch.object(brief, "_kill_group") as kill, patch.object(brief, "communicate_generation",
                    side_effect=subprocess.TimeoutExpired("model", 1)) as wait:
            for options, seconds, duration in [({}, 900, "15 minutes"),
                                               ({"timeout": cfg.HISTORY_REVIEW_TIMEOUT_SEC}, 7200, "2 hours")]:
                reply, error = brief.run_readonly({}, ["model"], self.p.repo, **options)
                self.assertFalse(reply)
                self.assertIn(duration, error)
                wait.assert_called_with(popen.return_value, seconds, None)
        self.assertEqual(kill.call_count, 2)
        self.assertEqual(popen.return_value.communicate.call_count, 2)

    def test_history_review_retries_in_halves_and_ranks_together(self):
        self.mode("inspect")
        calls = []

        def review(chosen, cmd, cwd, **kw):
            self.assertEqual(kw["timeout"], 7200)
            items = json.loads(cmd[-1].splitlines()[-1])["items"]
            if "sources" in items[0]:
                self.assertEqual([d["sources"] for d in items], [["r/t1/1"], ["r/t1/3"]])
                calls.append("rank")
                return json.dumps({"lessons": items}), ""
            calls.append([d["source"] for d in items])
            if len(calls) == 1:
                return "", "History review timed out after 2 hours."
            draft = self.warning if len(items) == 2 else dict(self.strategy, sources=[items[0]["source"]])
            return json.dumps({"lessons": [draft]}), ""

        result = self.learn(review)
        self.assertEqual((result["phase"], result["done"]), ("complete", 3), result)
        self.assertEqual(calls, [["r/t1/1", "r/t1/2", "r/t1/3"], ["r/t1/1", "r/t1/2"], ["r/t1/3"], "rank"])
        self.assertFalse(result["retry_part"])

    def test_history_review_failed_retry_resumes_at_missing_half(self):
        self.mode("inspect")
        calls = []

        def review(chosen, cmd, cwd, **kw):
            calls.append(len(json.loads(cmd[-1].splitlines()[-1])["items"]))
            if len(calls) in (1, 3):
                return "", "Connection lost."
            return '{"lessons":[]}', ""

        failed = self.learn(review)
        self.assertEqual(calls, [3, 2, 1])
        self.assertEqual((failed["phase"], failed["done"], failed["retry_part"]), ("error", 2, 2))
        self.assertNotIn("divided", failed)
        self.assertFalse(skills.view(self.p.repo)["learned"])
        resumed = self.learn(review)
        self.assertEqual((resumed["phase"], resumed["done"]), ("complete", 3))
        self.assertEqual(calls, [3, 2, 1, 1])

    def test_history_review_resumes_only_matching_batches(self):
        self.mode("inspect")
        calls = []

        def review(chosen, cmd, cwd, **kw):
            calls.append(cmd[-1])
            if len(calls) in (2, 3):  # both attempts at the joint ranking fail
                return "invalid reply", ""
            return json.dumps({"lessons": [self.warning]}), ""

        self.assertEqual(self.learn(review)["phase"], "error")
        self.assertFalse(skills.view(self.p.repo)["learned"])
        self.assertEqual(self.learn(review)["phase"], "complete")
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[1], calls[2])
        first = skills.view(self.p.repo)["learned"]
        self.assertEqual(len(first["drafts"]), 1)
        with patch.object(learning, "_BATCH_BYTES", 1):
            failed = self.learn(lambda *a, **kw: (json.dumps({"lessons": [self.warning]}), ""))
            self.assertEqual(failed["phase"], "error")  # source from a different batch
        self.assertEqual(first, skills.view(self.p.repo)["learned"])
        self.p.feed.write_text(self.p.feed.read_text().replace("trigger leak", "different evidence"))
        stale = skills.view(self.p.repo)["learned"]
        self.assertEqual((stale["drafts"], stale["stale"]), ([], 1))
        self.loop.st["checkpoint"] = {"id": 1, "reason": "scheduled"}
        self.assertNotIn("Verify nuisance", self.loop.planner_card(1, False))

    def test_history_review_rejects_corrected_comparisons_and_splits_trials(self):
        self.mode("inspect")
        keys = ["r2"] + [f"other-{i}" for i in range(24)] + ["missing", "replacement"]
        self.p.feed.write_text(json.dumps(event(2, verdict="OK", finalized=True, results=keys)) + "\n")
        self.p.results.write_text("".join(json.dumps(dict(id=k, metrics={"sample": 3})) + "\n" for k in keys[:-2])
                                  + '{"id":"replacement","corrects_id":"r2"}\n')
        actual = []

        def model(chosen, cmd, cwd, **kw):
            items = json.loads(cmd[-1].splitlines()[-1])["items"]
            if "source" in items[0]:
                trials = [t for i in items for t in i["results"]]
                actual.extend(trials)
                if not any(t["id"] == "r2" for t in trials):
                    return '{"lessons":[]}', ""
            return json.dumps({"lessons": [self.strategy]}), ""

        with patch.object(learning, "_BATCH_BYTES", 700):
            info = self.learn(model)
        self.assertEqual(info["phase"], "complete")
        self.assertGreater(info["batches"], 1)
        self.assertEqual(info["done"], 1)
        self.assertEqual([t["id"] for t in actual], keys)
        self.assertEqual(actual[0]["superseded_by"], "replacement")
        saved = skills.view(self.p.repo)["learned"]
        self.assertEqual((saved["missing_results"], saved["rejected"], saved["drafts"]), (1, 1, []))

    def test_history_review_full_coverage_and_invalid_evidence(self):
        self.mode("inspect")
        self.p.feed.write_text("".join(json.dumps(event(i, verdict="OK", finalized=True, summary="test " * 200))
                                       + "\n" for i in range(1, 163)))
        seen = []

        def model(chosen, cmd, cwd, **kw):
            items = json.loads(cmd[-1].splitlines()[-1])["items"]
            if "source" in items[0]:
                seen.extend(d["source"] for d in items)
                return json.dumps({"lessons": [dict(self.strategy, sources=[items[0]["source"]])]}), ""
            return json.dumps({"lessons": [items[0]]}), ""

        info = self.learn(model)
        self.assertEqual(seen, [f"r/t1/{i}" for i in range(1, 163)])
        self.assertEqual(info["done"], 162)
        self.assertGreater(info["batches"], 1)
        seed = skills.view(self.p.repo)["learned"]
        self.assertEqual((seed["drafts"], seed["rejected"]), ([], 1))

    def test_history_review_off_concurrency_stop_and_changed_history(self):
        repo = self.p.repo
        chosen = dict(name="Fake", kind="codex", spec="codex", args=[], ok=True)
        began = threading.Event()

        def blocked(chosen, cmd, cwd, **kw):
            began.set()
            for i in range(100):
                if kw["is_stopped"]():
                    break
                time.sleep(.01)
            return "", "stopped"

        with patch.object(cfg, "resolve_model_setting", return_value=(chosen, "", "", [])), \
                patch.object(learning.briefing, "run_readonly", side_effect=blocked) as model:
            self.mode("off")
            with self.assertRaises(ValueError):
                learning.start(repo, "", {})
            self.mode("inspect")
            learning.start(repo, "", {})
            self.assertTrue(began.wait(3))
            info = learning.status(repo)
            self.assertTrue(info["busy"])
            self.assertEqual((info["batch"], info["batches"], info["batch_size"], info["done"]), (1, 1, 3, 0))
            self.assertTrue(info["call_started"])
            with self.assertRaises(ValueError):
                learning.start(repo, "", {})
            for th in learning.stop(repo):
                th.join(3)
        model.assert_called_once()
        self.assertEqual(learning.status(repo)["phase"], "stopped")
        self.assertFalse(skills.view(repo)["learned"])

        def changed(*args, **kwargs):
            self.p.feed.write_text("")
            return '{"lessons":[]}', ""

        self.assertIn("changed", self.learn(changed)["error"])
        self.assertFalse(skills.view(repo)["learned"])

    def test_skills_with_changed_local_claims_are_withheld(self):
        self.mode("auto")
        self.p.record.mkdir(exist_ok=True)
        claim = dict(id="proof", status="supported", statement="The paired check worked.",
                     evidence=[dict(kind="result", ref="r2")])
        self.p.claims.write_text(json.dumps(claim) + "\n")
        self.apply(1, [dict(self.warning, claim_id="proof"), self.strategy])
        self.assertEqual(set(skills.view(self.p.repo)["eligible"]), {"W1", "S1"})
        with self.assertRaisesRegex(ValueError, "local research"):
            skills.preview_global_promotion(self.p.repo, "W1")
        self.p.claims.write_text(json.dumps(dict(claim, statement="Only in the first sample.")) + "\n")
        self.assertEqual(set(skills.view(self.p.repo)["eligible"]), {"S1"})
        self.p.claims.write_text(json.dumps(claim) + "\n")
        self.assertIn("W1", skills.view(self.p.repo)["eligible"])
        self.p.claims.unlink()
        self.assertNotIn("W1", skills.view(self.p.repo)["eligible"])

    def test_off_inspect_and_immediate_delivery(self):
        loop = self.loop
        initial = skills.view(self.p.repo)
        self.assertTrue(initial["learn"])
        self.assertEqual(initial["share"], "auto")
        self.mode("off")
        self.assertEqual(skills.view(self.p.repo)["mode"], "off")
        self.assertFalse(skills.view(self.p.repo)["learn"])
        self.assertEqual(skills.view(self.p.repo)["share"], "none")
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

    def test_decoupled_learning_and_sharing(self):
        loop = self.loop
        # Default for an unconfigured project: learn=True, share="auto"
        self.assertTrue(skills.learning_enabled(self.p))
        self.assertEqual(skills.share_mode(self.p), "auto")
        self.assertTrue(skills.candidate_prompt(self.p))
        proj_warn = dict(self.warning, id="P1", scope="project", scope_kind="project", audience="both")
        self.apply(1, [self.warning, proj_warn], ids=["W1", "P1"])
        self.assertEqual(set(skills.view(self.p.repo)["entries"]), {"W1", "P1"})

        # Frozen bank: learn=False, share="auto" keeps sharing with planner & coders while rejecting bank edits
        skills.configure(self.p.repo, {"op": "settings", "learn": False, "share": "auto", "team": "t1"})
        v = skills.view(self.p.repo)
        self.assertFalse(v["learn"])
        self.assertEqual(v["share"], "auto")
        self.assertFalse(skills.candidate_prompt(self.p))
        self.assertIn("Verify nuisance balance", "\n".join(skills.planner_guidance(loop)))
        loop.st["checkpoint"] = {"id": 2, "reason": "scheduled"}
        pcard = loop.planner_card(2, False)
        self.assertIn("frozen bank", pcard)
        # Attempted bank edit is rejected while nomination-only proposal works
        self.p.cp(2).mkdir(exist_ok=True, parents=True)
        save_json(self.p.cp(2) / "skills-proposal.json",
                  {"base_version": loop.st["skill_version"], "changes": [self.strategy], "nominations": {"ws1": ["W1"]}})
        self.assertIn("error", skills.prepare(loop, self.p.cp(2) / "skills-proposal.json", k=2))
        self.apply(2, [], ids=["W1"])
        t = loop.team("t1")
        t["step"] = 4
        self.assertIn("Verify nuisance balance", loop.coder_card("t1", 4, False))

        # Silent learning: learn=True, share="none" curates new skills without delivering to planner or coders
        skills.configure(self.p.repo, {"op": "settings", "learn": True, "share": "none", "team": "t1"})
        self.assertTrue(skills.candidate_prompt(self.p))
        self.assertEqual(skills.planner_guidance(loop), [])
        self.apply(3, [self.strategy], ids=["S1"])
        self.assertIn("S1", skills.view(self.p.repo)["entries"])
        t["step"] = 5
        self.assertNotIn("Probe paired controls", loop.coder_card("t1", 5, False))

        # Frozen planner-only: learn=False, share="inspect" gives planner_guidance only, no planner_lines or coder advice
        skills.configure(self.p.repo, {"op": "settings", "learn": False, "share": "inspect", "team": "t1"})
        self.assertIn("Verify nuisance balance", "\n".join(skills.planner_guidance(loop)))
        self.assertEqual(skills.planner_lines(loop, self.p.cp(4) / "skills-proposal.json"), [])

        # Both off: learn=False, share="none" disables everything
        skills.configure(self.p.repo, {"op": "settings", "learn": False, "share": "none", "team": "t1"})
        self.assertEqual(skills.published_lessons(self.p, loop.st["skill_version"], skills.evidence(self.p)), {})
        self.assertEqual(skills.planner_guidance(loop), [])
        self.assertEqual(skills.planner_lines(loop, self.p.cp(4) / "skills-proposal.json"), [])

    def test_rejected_new_skill_preserves_prior_nominations_and_assessments(self):
        self.mode("auto")
        self.apply(1, [self.warning, self.strategy])
        loop, t = self.loop, self.loop.team("t1")
        old = loop.st["skill_version"]
        t.update(step=667)
        loop.coder_card("t1", 667, False)
        skills.card_written(loop, loop.agent_of("t1", "coder"))
        with self.p.feed.open("a") as f:
            f.write(json.dumps(event(667, run=loop.st["run_id"], verdict="OK", finalized=True)) + "\n")
        loop.st["checkpoint"] = {"id": 209, "reason": "scheduled", "plan_value": "CONTINUE"}
        self.p.cp(209).mkdir()
        proposal = dict(base_version=old, changes=[dict(self.strategy, id="SK-31", comparison="")],
                        nominations={"ws1": ["W1", "S1", "SK-31"], "former-name": ["S1"]},
                        assessments=[dict(source=loop.st["run_id"] + "/t1/667", skill_id="W1",
                                          status="helped", note="Found an error")])
        save_json(self.p.cp(209) / "skills-proposal.json", proposal)
        loop.cp_apply(209)
        self.assertEqual(loop.st["skill_version"], old)
        self.assertEqual(t["skill_selection"]["ids"], ["W1", "S1"])
        self.assertEqual(set(loop.st["checkpoints"][-1]["skill_skipped"]), {"SK-31", "former-name"})
        self.assertEqual(skills.view(self.p.repo)["skill_stats"]["W1"]["helped"], 1)
        self.assertNotIn("SK-31", loop.coder_card("t1", 668, False))

    def test_publication_failure_preserves_independent_advice_and_history_retry(self):
        self.mode("auto")
        self.apply(1, [self.warning, self.strategy])
        loop = self.loop
        old = loop.st["skill_version"]
        loop.st["checkpoint"] = dict(id=2, reason="scheduled", plan_value="CONTINUE", history_offered="batch")
        self.p.cp(2).mkdir()
        save_json(self.p.cp(2) / "skills-proposal.json", dict(
            base_version=old, changes=[dict(self.warning, action="Changed")], nominations={"ws1": ["W1", "S1"]}))
        with patch.object(skills, "save_json", side_effect=OSError("unavailable")):
            loop.cp_apply(2)
        self.assertEqual(loop.st["skill_version"], old)
        self.assertEqual(loop.team("t1")["skill_selection"]["ids"], ["S1"])
        self.assertIn("unavailable", loop.st["checkpoints"][-1]["skill_error"])
        self.assertNotEqual(loop.st.get("history_seen"), "batch")

    def test_exploration_trial_is_explicit_local_to_one_assignment_and_rechecked(self):
        self.mode("auto")
        original = dict(self.strategy, scope="M1")
        self.apply(1, [original])
        loop, t = self.loop, self.loop.team("t1")
        bad = dict(original, id="copy", scope="M2")
        self.apply(2, [bad])
        self.assertNotIn("copy", skills.view(self.p.repo)["entries"])
        t.update(milestone="M2", mode="exploration", step=4, step_mode="exploration")
        proposal = dict(base_version=loop.st["skill_version"], nominations={"ws1":["S1"]},
                        trials={"ws1":{"S1":"Check that the baseline remains valid."}})
        path = self.p.root / "test.skills-proposal.json"
        save_json(path, proposal)
        skills.assign(t, skills.prepare(loop, path, tid="t1"))
        self.assertFalse(t["skill_selection"]["ids"])
        plan = skills.prepare(loop, path, k=3)
        skills.assign(t, plan)
        card = "\n".join(skills.advice(loop, "t1", 4))
        self.assertIn("Trial from M1", card)
        self.assertIn("baseline remains valid", card)
        self.assertNotIn("Trial from M1", loop.review_card("t1", "science", 4, True))
        skills.card_written(loop, loop.agent_of("t1", "coder"))
        offer = skills.view(self.p.repo)["offers"][0]
        self.assertTrue(offer["cross_milestone_trial"])
        self.assertEqual(offer["messages"]["S1"]["action"], original["action"])
        t["step_mode"] = "confirmation"
        self.assertFalse(skills.advice(loop, "t1", 4, resume=True))
        t.update(mode="confirmation", step_mode=None)
        skills.assign(t, plan)
        self.assertFalse(t["skill_selection"]["ids"])
        t.update(mode="exploration", directive="D003")
        skills.assign(t, dict(plan, trials={}))
        self.assertFalse(t["skill_selection"]["ids"])
        with self.p.feed.open("a") as f:
            f.write(json.dumps(event(5, verdict="OK", milestone="M2", finalized=True)) + "\n")
        rows = skills.evidence(self.p)
        self.assertTrue(skills._valid(dict(bad, sources=["r/t1/2", "r/t1/5"], comparison=""), rows))
        self.assertFalse(skills._valid(dict(bad, sources=["r/t1/2", "r/t1/5"]), rows))
        self.assertTrue(skills._valid(dict(original, scope="project", sources=["r/t1/2", "r/t1/5"]), rows))

    def test_reading_budget_preserves_complete_entries(self):
        self.mode("auto")
        loop, t = self.loop, self.loop.team("t1")
        methods = [dict(self.strategy, id=f"S{i}") for i in range(4)]
        checks = [dict(self.warning, id=f"W{i}") for i in range(4)]
        self.apply(1, methods + checks, ids=[e["id"] for e in methods + checks])
        t.update(directive_kind="test")
        text = "\n".join(skills.advice(loop, "t1", 9))
        self.assertEqual(text.count("Exception:"), 8)
        self.assertEqual(text.count("Optional method"), 4)
        self.assertLessEqual(len(text.split()), 450)
        self.assertEqual(len(text.split()), t["skill_selection"]["words"])
        self.assertEqual(skills._advice_budget(dict(mode="exploration", directive_kind="scout")), (200, 300))
        self.assertEqual(skills._advice_budget(dict(mode="confirmation", directive_kind="build")), (350, 450))
        self.apply(2, [dict(e, trigger="example " * 75) for e in checks], [e["id"] for e in checks])
        t.update(directive_kind="build")
        text = "\n".join(skills.advice(loop, "t1", 10))
        self.assertLessEqual(len(text.split()), 300)
        self.assertTrue(t["skill_selection"]["omitted"])
        self.assertEqual(text.count("Exception:"), text.count(self.warning["exception"]))

    def test_backup_warning_needs_specific_objection_and_cannot_recur(self):
        self.mode("auto")
        self.apply(1, [dict(self.warning, trigger="Subgroup imbalance across shuffles")])
        loop, t = self.loop, self.loop.team("t1")
        path = self.p.root / "test.skills-proposal.json"
        save_json(path, dict(base_version=loop.st["skill_version"], backup_warnings={"ws1":["W1"]}))
        skills.assign(t, skills.prepare(loop, path, k=2))
        self.assertFalse(skills.advice(loop, "t1", 1))
        for n, issue in enumerate(("Unrelated problem", "Subgroup imbalance", "Subgroup imbalance"), 2):
            t["last_step"] = n
            row = event(n, run=loop.st["run_id"], finalized=True, objections={"science":[issue]})
            row["directive"] = t["directive"]
            with self.p.feed.open("a") as f:
                f.write(json.dumps(row) + "\n")
            if n == 3:
                t["wait_result"] = {"step": n}
                self.assertFalse(skills.after_objection(loop, "t1", n+1))
                t["wait_result"] = None
            self.assertEqual(bool(skills.after_objection(loop, "t1", n+1)), n == 3)

    def test_absent_proposal_records_empty_selection_without_reading_history(self):
        self.mode("auto")
        self.apply(1, [self.warning])
        loop = self.loop
        t = loop.team("t1")
        t.update(step=4)
        with patch.object(skills, "evidence", side_effect=AssertionError("unexpected history scan")):
            skills.assign(t, skills.prepare(loop, self.p.cp(2) / "skills-proposal.json", k=2))
            self.assertFalse(skills.advice(loop, "t1", 4))
            skills.card_written(loop, loop.agent_of("t1", "coder"))
        offer = skills.view(self.p.repo)["offers"][0]
        self.assertEqual((offer["offered"], offer["words"]), ([], 0))

    def test_recovery_checks_base_and_stages_only_drafts(self):
        self.mode("auto")
        self.apply(1, [self.warning])
        version = self.loop.st["skill_version"]
        state = json.loads(self.p.state.read_text())
        for k in range(2, 6):
            state["checkpoints"].append(dict(id=k, skill_version=version, skill_error="skill bank full"))
        save_json(self.p.state, state)
        self.p.cp(2).mkdir()
        proposal = dict(base_version=version, changes=[self.strategy], nominations={"ws1":["S1"]})
        save_json(self.p.cp(2) / "skills-proposal.json", proposal)
        pack(self.p.root / "archive/checkpoints-c03-c05.tar.gz", {
            "checkpoints/c03/skills-proposal.json": json.dumps(dict(proposal, changes=[
                self.strategy, dict(self.warning, id="W2", trigger="New check"), dict(self.strategy, id="S2", sources=[])])),
            "checkpoints/c04/skills-proposal.json": "SYMLINK",
            "checkpoints/c05/skills-proposal.json": json.dumps(dict(proposal, base_version="stale")),
            "../checkpoints/c04/skills-proposal.json": json.dumps(proposal)})
        before = self.p.state.read_bytes()
        result = skill_recovery.recover(self.p.repo)
        self.assertEqual((result["available"], result["duplicate"], result["unsupported"], result["unresolved"]),
                         (2, 1, 1, 2))
        path = self.p.root / "skills/recovered.json"
        self.assertFalse(path.exists())
        with self.assertRaises(ValueError):
            skill_recovery.recover(self.p.repo, "stale-token")
        self.assertEqual(skill_recovery.recover(self.p.repo, result["token"])["count"], 2)
        self.assertEqual(self.p.state.read_bytes(), before)
        self.assertNotIn("nominations", path.read_text())
        self.assertEqual(len(skills.view(self.p.repo)["learned"]["drafts"]), 2)
        self.assertEqual(set(skills.view(self.p.repo)["entries"]), {"W1"})
        self.assertTrue(skill_recovery.recover(self.p.repo)["pending"])
        state["history_seen"] = json.loads(path.read_text())["id"]
        save_json(self.p.state, state)
        self.assertEqual(skill_recovery.recover(self.p.repo)["available"], 0)
        proposal["changes"].append(dict(self.strategy, id="S2", exception="Avoid this with colliding labels"))
        save_json(self.p.cp(2) / "skills-proposal.json", proposal)
        self.assertEqual(skill_recovery.recover(self.p.repo)["available"], 1)

    def test_mixed_proposal_skips_only_invalid_ids(self):
        self.mode("auto")
        loop = self.loop
        self.apply(1, [self.warning])
        self.apply(2, [dict(self.warning, sources=["r/t1/2"]), self.strategy,
                       {"id": "missing"}, dict(self.warning, id="dup"),
                       dict(self.warning, id="dup", action="conflict")], ["W1", "S1", "dup"])
        data = skills.view(self.p.repo)
        self.assertEqual(set(data["entries"]), {"W1", "S1"})
        self.assertEqual(set(data["history"][0]["changes"]), {"S1"})
        issues = data["skipped"][-1]["lessons"]
        self.assertEqual(set(issues), {"W1", "missing", "dup"})
        self.assertIn("objection", issues["W1"])
        card = loop.coder_card("t1", 5, False)
        self.assertIn("Probe paired controls", card)
        self.assertNotIn("Verify nuisance", card)  # no fallback to the old W1
        loop.st["checkpoint"] = {"id": 3, "reason": "scheduled"}
        self.assertIn("warning needs a reviewed source", loop.planner_card(3, False))

    def test_auto_delivery_targets_matching_teams_only(self):
        skills.configure(self.p.repo, {"op": "auto"})
        loop = self.loop
        for n in (2, 3):
            loop.add_team(f"t{n}")
            loop.team(f"t{n}").update(active=True, workstream=f"ws{n}", directive="D001", milestone="M1")
        loop.st["checkpoint"] = {"id": 1, "reason": "scheduled", "plan_value": "CONTINUE"}
        self.p.cp(1).mkdir(exist_ok=True, parents=True)
        self.p.plan.write_text("".join(f"## Workstream: ws{n}\n### Milestone\nM1\n### Objective\nTest.\n"
                                       for n in (1, 2, 3)))
        save_json(self.p.cp(1) / "skills-proposal.json",
                  dict(base_version="", changes=[self.warning, dict(self.strategy, scope="M1")],
                       nominations={"ws1": ["W1", "S1"], "ws2": ["W1", "S1"], "ws3": ["S1"]}))
        with patch.object(loop, "ensure_clone"), patch.object(cfg, "MAX_TEAMS", 3):
            loop.cp_apply(1)
        cards = [loop.coder_card(f"t{n}", 3+n, False) for n in (1, 2, 3)]
        for card in cards:
            self.assertIn("Probe paired controls", card)
        self.assertEqual(["Verify nuisance" in s for s in cards], [True, False, False])
        self.assertNotIn("Probe paired controls", loop.review_card("t2", "bugs", 5, False))
        self.assertNotIn("Probe paired controls", loop.coder_card("t2", 8, False))
        skills.configure(self.p.repo, dict(op="mode", mode="pilot", team="t2"))
        self.assertFalse(skills.advice(loop, "t1", 4))
        self.assertTrue(skills.advice(loop, "t2", 5))
        self.assertFalse(skills.advice(loop, "t3", 6))
        self.mode("auto")
        skills.configure(self.p.repo, {"op": "suspend", "id": "S1"})
        self.assertFalse(skills.advice(loop, "t3", 6))

    def test_history_reoffered_if_all_proposals_fail(self):
        self.mode("auto")
        self.learn(lambda *a, **kw: (json.dumps({"lessons": [self.warning]}), ""))
        loop = self.loop
        for k in (1, 2):
            loop.st["checkpoint"] = {"id": k, "reason": "scheduled", "plan_value": "CONTINUE"}
            self.assertIn("Ranked drafts", loop.planner_card(k, False))
            self.p.cp(k).mkdir(exist_ok=True, parents=True)
            edits = [dict(self.warning, sources=["r/t1/2"])] + ([self.strategy] if k == 2 else [])
            save_json(self.p.cp(k) / "skills-proposal.json", dict(base_version="", changes=edits,
                                                                  nominations={"ws1": ["W1", "S1"]}))
            loop.cp_apply(k)
            self.assertEqual(skills.view(self.p.repo)["seen"], k == 2)
        self.assertIn("Probe paired controls", loop.coder_card("t1", 6, False))

    def test_failed_revision_stale_base_and_malformed(self):
        self.mode("pilot")
        self.apply(1, [self.warning])
        ver = self.loop.st["skill_version"]
        self.apply(2, [dict(self.warning, sources=["r/t1/2"])])
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 5, False))
        self.apply(3, [], base="stale")
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 6, False))
        self.apply(4, [self.strategy, {"id": None}])
        self.assertIn("invalid or missing lesson ID", self.loop.st["checkpoints"][-1]["skill_error"])
        self.assertEqual(self.loop.st["skill_version"], ver)
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 7, False))

    def test_scope_limits_retirement_and_suspension(self):
        self.mode("pilot")
        self.apply(1, [self.warning, dict(self.warning, id="W2", scope="M1"),
                       dict(self.warning, id="W3", scope="other")], ["W3", "W2", "W1"])
        card = self.loop.coder_card("t1", 4, False)
        self.assertIn("W2", card)
        self.assertNotIn("W3", card)
        self.assertIn("W1", card)
        self.assertLess(card.index("W2"), card.index("W1"))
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
        self.apply(3, [dict(self.warning, id=f"W{i}") for i in range(32)])
        self.apply(4, [dict(self.warning, id=f"W{i}") for i in range(32, 47)])
        data = skills.view(self.p.repo)
        self.assertEqual(len(data["entries"]), 48)
        self.apply(5, [dict(self.warning, id="overflow")])
        self.assertNotEqual(data["version"], self.loop.st["skill_version"])
        self.assertEqual(len(skills.view(self.p.repo)["entries"]), 49)
        path_data = dict(base_version=self.loop.st["skill_version"], nominations={"ws1": ["S1"]})
        self.p.feed.write_text("")
        save_json(path, path_data)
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
        wide = dict(self.warning, trigger="a " * 220, action="probe " * 120, exception="limit " * 120)
        self.apply(1, [wide, self.strategy])
        card = self.loop.coder_card("t1", 4, False)
        self.assertNotIn("Check W1", card)
        self.assertNotIn("probe probe", card)
        self.assertIn("Probe paired controls", card)
        self.apply(2, [dict(wide, trigger="a " * 60, exception="limit " * 40)])
        self.assertIn("probe probe", self.loop.coder_card("t1", 5, False))
        self.apply(3, [self.warning])
        self.loop.team("t1")["swarm"] = {"status": "exploring"}
        self.assertNotIn("Verify nuisance", self.loop.coder_card("t1", 6, False))

    def test_project_gates_and_literal_legacy_project_slug(self):
        self.mode("auto")
        rows = skills.evidence(self.p)
        project = dict(self.strategy, scope="project", sources=["r/t1/2", "r/t1/3"])
        self.assertFalse(skills._valid(project, rows))  # comparison cannot bypass transfer
        other = rows["r/t1/3"]
        other.update(workstream=None, milestone="M2")
        rows["r/t1/2"].pop("milestone", None)
        self.assertFalse(skills._valid(project, rows))
        rows["r/t1/2"]["milestone"] = "M1"
        self.assertTrue(skills._valid(project, rows))
        other.update(workstream="ws2", milestone="M1")
        self.assertTrue(skills._valid(project, rows))
        for bad in (dict(status="WAITING"), dict(status=None), dict(verdicts={"science": "OK"})):
            self.assertFalse(skills._valid(project, dict(rows, **{"r/t1/3": dict(other, **bad)})))
        self.assertFalse(skills._valid(dict(project, comparison="bad"), rows))
        self.assertTrue(skills._valid(dict(self.warning, scope="project"), rows))
        self.assertFalse(skills._valid(dict(self.warning, scope="project", sources=["r/t1/2"]), rows))
        legacy = dict(self.strategy, scope="project")
        dest = self.p.root / "skills/old/c01.json"
        dest.parent.mkdir()
        save_json(dest, dict(version="old/c01", changes={}, entries={"S1": legacy}))
        self.loop.st["skill_version"] = "old/c01"
        self.apply(1, [dict(self.warning, scope="project")])
        data = skills.view(self.p.repo)
        self.assertEqual(skills.tier(data["entries"]["S1"]), "workstream")
        self.assertEqual(skills.tier(data["entries"]["W1"]), "project")
        self.assertNotIn("S1", data["eligible"])  # The original evidence is from ws1.
        rows = skills.evidence(self.p)
        rows["r/t1/2"]["workstream"] = "project"
        self.assertTrue(skills._valid(data["entries"]["S1"], rows))
        self.assertEqual(self.loop.team("t1")["skill_selection"]["ids"], ["W1"])
        self.assertNotIn("scope_kind", json.loads(dest.read_text())["entries"]["S1"])

    def test_mode_role_guidance_and_resume(self):
        self.mode("auto")
        loop, t = self.loop, self.loop.team("t1")
        self.apply(1, [dict(self.warning, scope="project", mode="confirmation", audience="planner"),
                       dict(self.strategy, mode="exploration"),
                       dict(self.strategy, id="M", audience="planner", scope="M1", action="Plan the budget."),
                       dict(self.strategy, id="wrong", mode="fast"),
                       dict(self.strategy, id="bad", audience="reviewer")], ["W1", "S1", "M", "bad", "wrong"])
        self.assertEqual(t["skill_selection"]["ids"], ["S1"])
        self.assertEqual(set(skills.view(self.p.repo)["skipped"][-1]["lessons"]), {"bad", "wrong"})
        loop.st["checkpoint"] = {"id": 2, "reason": "test"}
        for card, heading in ((loop.planner_card(2, False), "## Do, in order"),
                              (loop.local_replan_card("t1", self.p.plan, self.p.plan, False), "## Do\n")):
            self.assertLess(card.index("## Private planning guidance"), card.index(heading))
            guidance = card.split("## Private planning guidance")[1].split(heading)[0]
            self.assertNotIn("confirmation mode", guidance)
            self.assertIn("Plan the budget.", guidance)
            self.assertNotIn("Verify nuisance", guidance)
            self.assertNotIn("Probe paired controls", guidance)
        self.assertNotIn("Verify nuisance", loop.review_card("t1", "bugs", 2, False))
        t.update(step=5, step_mode="exploration", mode="confirmation")
        card = self.p.root / "resume.md"
        card.write_text(loop.coder_card("t1", 5, False))
        self.assertIn("Probe paired controls", card.read_text())
        self.assertNotIn("Verify nuisance", card.read_text())
        for mode in ("confirmation", "unknown"):
            t["step_mode"] = mode
            self.assertFalse(skills.advice(loop, "t1", 5, resume=True))
        skills.check_resume(loop, "t1", 5, card)
        self.assertNotIn("Probe paired controls", card.read_text())
        self.assertEqual(t["skill_selection"]["offered"], ["S1"])
        t["swarm"] = {"status": "starting"}
        self.assertFalse(skills.planner_guidance(loop))
        loop.add_team("t2")
        loop.team("t2").update(active=True, workstream="ws2", milestone="M1")
        self.assertTrue(skills.planner_guidance(loop, tid="t2"))
        self.assertFalse(skills.planner_guidance(loop, tid="t1"))
        loop.team("t2")["active"] = False
        t.pop("swarm")
        self.mode("off")
        self.assertFalse(skills.planner_guidance(loop))

    def test_dependency_lifecycle_and_rollback(self):
        self.mode("auto")
        loop = self.loop
        child = dict(self.warning, audience="both")
        mid = dict(self.warning, id="M", scope="M1", builds_on=["W1"], audience="both")
        parent = dict(self.warning, id="P", scope="project", builds_on=["M"], action="Combined check.")
        self.apply(1, [parent, mid, child], ["P"])
        self.assertIn("Combined check.", loop.coder_card("t1", 4, False))
        skills.configure(self.p.repo, dict(op="suspend", id="W1"))
        data = skills.view(self.p.repo)
        self.assertFalse(data["eligible"])
        self.assertEqual(data["broken_deps"], {"P": ["M"], "M": ["W1"]})
        self.assertFalse(skills.planner_guidance(loop))
        self.assertNotIn("Combined check.", skills._planner_bank(skills.planner_context(loop)))
        self.assertFalse(skills.advice(loop, "t1", 4))
        skills.configure(self.p.repo, dict(op="restore", id="W1"))
        self.assertIn("P", skills.view(self.p.repo)["eligible"])
        self.apply(2, [dict(child, sources=["r/t1/2"]), self.strategy], ["P", "S1"])
        self.assertEqual(loop.team("t1")["skill_selection"]["ids"], ["S1"])
        self.apply(3, [dict(child, action="Revised check.")], ["P"])
        self.assertNotIn("P", skills.view(self.p.repo)["eligible"])
        self.apply(4, [mid, parent], ["P"])
        self.assertIn("P", skills.view(self.p.repo)["eligible"])
        self.apply(5, [dict(id="W1", retire=True, reason="obsolete")], ["P"])
        data = skills.view(self.p.repo)
        self.assertEqual(data["eligible"], ["S1"])
        self.assertEqual(data["needs_review"]["P"], ["broken_deps"])
        repair = json.loads(skills._planner_bank(skills.planner_context(loop)))["review_only"]
        self.assertEqual({e["id"] for e in repair}, {"M", "P"})
        self.assertIn("broken_deps", "\n".join(skills.planner_lines(loop, self.p.plan)))
        with patch.object(loop, "alert"):
            loop.do_rollback({"rollback_to": 1})
        ctx = skills.planner_context(loop)
        self.assertEqual(set(ctx["eligible"]), {"P", "M", "W1"})
        self.p.feed.write_text("")
        self.assertFalse(skills.planner_context(loop)["eligible"])
        self.assertIn("P", skills.planner_context(loop)["broken_deps"])

    def test_composition_rejects_cycles_missing_children_and_wider_routes(self):
        rows = skills.evidence(self.p)
        parent = dict(self.warning, id="P", scope="project", builds_on=["W1"])
        for child in (self.warning, dict(self.warning, audience="both", mode="exploration"),
                      dict(self.warning, builds_on=["P"]), dict(self.warning, builds_on=["W1"]),
                      dict(self.warning, audience="both", builds_on=["absent"])):
            entries, _, skipped = skills._revise({"entries": {}}, [parent, child], rows)
            self.assertIn("P", skipped)
            self.assertNotIn("P", entries)
        for fields in (dict(sources=["r/t1/2"]), dict(builds_on=["W1"] * 2), dict(builds_on=[[]]),
                       dict(builds_on=["A", "B", "C", "D", "E"])):
            _, _, skipped = skills._revise({"entries": {}}, [dict(parent, audience="coder", **fields),
                                                             self.warning], rows)
            self.assertEqual(list(skipped), ["P"])

    def test_large_bank_and_bounded_planner_view(self):
        self.mode("auto")
        for k in range(1, 4):
            self.apply(k, [dict(self.warning, id=f"P{i}", scope="project" if k == 1 else "M1",
                                trigger=f"When measuring feature {i}") for i in range(k * 30, k * 30 + 30)])
        view = skills.view(self.p.repo)
        self.assertEqual(len(view["entries"]), 90)
        self.assertNotIn("cap", view)
        ctx = skills.planner_context(self.loop)
        bank = json.loads(skills._planner_bank(ctx))
        self.assertLessEqual(len(ctx["shortlist"]), 20)
        self.assertIn("sources", bank["active_bank"][0])
        self.assertIn("c03.json", "\n".join(skills.planner_lines(self.loop, self.p.plan)))
        self.assertEqual(len((self.p.root / "skills/catalog-planner.jsonl").read_text().splitlines()), 90)
        for e in ctx["entries"].values():
            e.update(trigger="測" * 800, action="α" * 800, reason="\\ " * 400)
        for compact, budget in ((True, 2600), (False, 16000)):
            encoded = skills._planner_bank(ctx, compact)
            self.assertEqual(encoded, skills._planner_bank(ctx, compact))
            self.assertLessEqual(len(encoded.encode()), budget)
            for entry in json.loads(encoded)["active_bank"]:
                self.assertEqual(entry["exception"], self.warning["exception"])

    def prior_scopes(self):
        # Imported lessons retain their old scope after the move to objective-led assignments.
        with self.p.feed.open("a") as feed:
            for i in (2, 3, 5):
                feed.write(json.dumps(event(30 + i, finalized=True, milestone=f"M{i}")) + "\n")

    def test_role_budgets_assignment_changes_and_blind_swarm(self):
        self.prior_scopes()
        self.mode("auto")
        many = [dict(self.warning, id=f"C{i}", trigger=f"Built-in shuffle {i}", audience="coder") for i in range(16)]
        guidance = dict(self.warning, scope="project", id="Guide", audience="planner", action="Choose the right sample.")
        self.apply(1, [*many, guidance, dict(guidance, id="Wrong", mode="confirmation"),
                       dict(self.warning, id="Pivot", scope="M2", trigger="Coldroom calibration")])
        loop = self.loop
        loop.team("t1")["title"] = "Built-in shuffle"
        self.p.notebook.write_text("## Human constraints\nDo not open reserve.\n## Current assignment\n"
                                   "Study coldroom calibration.\n## Notes\n" + "history " * 1400)
        ctx = skills.planner_context(loop)
        self.assertIn("Choose the right sample.", "\n".join(skills.planner_guidance(loop, ctx)))
        self.assertNotIn("Guide", ctx["shortlist"])
        self.assertNotIn("Wrong", ctx["planner_shortlist"])
        self.assertIn("Pivot", ctx["shortlist"])
        self.assertNotIn("Pivot", skills.planner_context(loop, tid="t1")["shortlist"])
        self.p.notebook.write_text("## Current assignment\nInspect the models.\n## Notes\nColdroom calibration.")
        self.assertNotIn("Pivot", skills.planner_context(loop)["shortlist"])

    def test_idea_packet_keeps_human_limits_outside_clipped_history(self):
        self.p.notebook.write_text("## Human constraints\nDo not open reserve.\n## Notes\n" + "history " * 1400)
        sw = dict(id="sw-a", round=1, goal="Compare", dev_eval="Checks", held_out="No sealed access")
        brief = self.loop.swarm_idea_brief("t1", sw)
        self.assertEqual(brief.count("Do not open reserve."), 1)
        self.assertIn("No sealed access", brief)
        self.assertNotIn("Verify nuisance", brief)
        self.assertLess(len(brief), 6000)

    def test_shortlist_accounts_for_peers_and_clears_revoked_catalog(self):
        self.prior_scopes()
        self.mode("auto")
        many = [dict(self.warning, id=f"SK-{i:02d}", trigger=f"shuffled permutations {i}") for i in range(18)]
        rare = dict(self.warning, id="Rare", scope="M3", trigger="Antithetic sampling")
        transfer = dict(rare, id="Elsewhere", scope="M5")
        self.apply(1, [*many, rare, transfer])
        loop = self.loop
        loop.team("t1")["title"] = "shuffled permutations"
        loop.add_team("t2")
        loop.team("t2").update(active=True, milestone="M3", title="antithetic sampling", workstream="ws2")
        ctx = skills.planner_context(loop)
        self.assertEqual(ctx["shortlist"][:2], ["SK-00", "Rare"])
        self.assertIn("Elsewhere", ctx["shortlist"])
        self.assertNotIn("Rare", skills.planner_context(loop, tid="t1")["shortlist"])
        path = skills._catalog(self.p, ctx, None)
        self.assertIn("Rare", path.read_text())
        skills.configure(self.p.repo, dict(op="suspend", id="Rare"))
        self.assertFalse(path.exists())
        self.assertIsNone(skills._catalog(self.p, ctx, None))
        self.assertNotIn("Rare", skills._catalog(self.p, skills.planner_context(loop), None).read_text())
        self.apply(2, [dict(id="SK-17", retire=True, reason="Redundant check")])
        self.assertEqual(skills._unused_ids(skills.planner_context(loop))[0], "SK-18")

    def test_tool_validation_checkout_resume_and_refactor(self):
        self.mode("auto")
        repo, loop = self.p.repo, self.loop
        def git(*args):
            subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)

        def helper(path, usage="python app.py --check"):
            return dict(path=path, usage=usage)

        (repo / "scratch.py").write_text("pass\n")
        (repo / "stage.py").write_text("pass\n")
        git("add", "stage.py")
        (repo / "alias.py").symlink_to(repo / "app.py")
        (repo / "alias").symlink_to(repo)
        bad = [helper(n) for n in ("alias.py", "alias/app.py", ".git/config", ".herdr-loop/PLAN.md",
                                    "tools/../app.py", "../app.py", "/app.py", "stage.py", "scratch.py", "missing",
                                    "app.py\0", "app.*", "app.py/")]
        bad += [helper("app.py", text) for text in ("", "x" * 241, "two\nlines")] + ["app.py", None]
        self.apply(1, [dict(self.warning, tool=helper("app.py"))] +
                   [dict(self.warning, id=f"T{n}", tool=tool) for n, tool in enumerate(bad)])
        data = skills.view(repo)
        self.assertEqual(list(data["entries"]), ["W1"])
        self.assertEqual(len(data["skipped"][-1]["lessons"]), len(bad))
        self.assertFalse(data["stale_tools"])
        self.assertIn("tool", memory_words._sources(data)["lesson/W1"])
        card = self.p.root / "resume.md"
        card.write_text(loop.coder_card("t1", 1, False))
        self.assertIn("python app.py --check", card.read_text())
        other = repo.parent / "other"
        git("clone", "-q", str(repo), str(other))
        (other / "app.py").write_text("def changed(): pass\n")
        with patch.object(loop, "team_dir", return_value=other):
            skills.check_resume(loop, "t1", 1, card)
            self.assertNotIn("app.py", card.read_text())
            self.assertIn("Verify nuisance balance", card.read_text())
            (other / "app.py").unlink()
            self.assertNotIn("app.py", "\n".join(skills.advice(loop, "t1", 1)))
        self.assertFalse(skills.view(repo)["needs_review"])
        (repo / "app.py").write_text("# updated helper\n")
        self.assertEqual(skills.view(repo)["stale_tools"], ["W1"])
        git("commit", "-q", "-m", "change helper", "--", "app.py")
        self.assertEqual(skills.view(repo)["needs_review"], {"W1": ["stale_tool"]})
        prompt = "\n".join(skills.planner_lines(loop, self.p.plan))
        self.assertIn("stale_tool", prompt)
        self.assertNotIn("python app.py --check", prompt)
        self.assertNotIn("app.py", "\n".join(skills.advice(loop, "t1", 1)))
        self.assertEqual(skills.view(repo)["eligible"], ["W1"])
        save_json(self.p.root / "guards.json", dict(sealed_paths=["app.py"]))
        self.assertFalse(skills.skill_tools.committed(repo, repo, [dict(tool=helper("app.py"))]))

    def test_history_twenty_four_drafts_reach_planner_with_sources(self):
        self.mode("inspect")
        # Four or more reading batches, with 24 older sources distinct from the eight recent steps.
        rows = [dict(event(i, finalized=True, objections={"science": ["missing control"]},
                           summary="observed " * 360), mode="exploration", milestone="M1") for i in range(1, 98)]
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in rows))
        selected = []
        def review(chosen, cmd, cwd, **kw):
            group = json.loads(cmd[-1].splitlines()[-1])["items"]
            if "source" in group[0]:
                self.assertEqual(group[0]["mode"], "exploration")
                group = [dict(self.warning, scope="project", mode="exploration", audience="planner",
                              trigger="Draft " + e["source"], sources=[e["source"]], tool={"path": "fake.py"})
                         for e in group[:6]]
                selected.extend(d["sources"][0] for d in group)
            return json.dumps({"lessons": group}), ""

        self.assertEqual(self.learn(review)["phase"], "complete")
        seed = skills.view(self.p.repo)["learned"]
        self.assertEqual((len(seed["drafts"]), seed["stale"]), (24, 0))
        self.assertEqual(seed["drafts"][-1]["audience"], "planner")
        self.assertNotIn("tool", seed["drafts"][0])
        self.loop.st["checkpoint"] = {"id": 1, "reason": "scheduled"}
        lines = skills.planner_lines(self.loop, self.p.plan)
        facts = [json.loads(line) for line in lines if line.startswith('{"source":')]
        self.assertTrue(set(selected[:24]) <= {f["source"] for f in facts})
        self.assertEqual((facts[0]["mode"], facts[0]["milestone"]), ("exploration", "M1"))
        self.assertIn("Draft " + selected[23], "\n".join(lines))
        rows[0]["mode"] = "confirmation"
        rows[1]["milestone"] = "M2"
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in rows))
        self.assertEqual(skills.view(self.p.repo)["learned"]["stale"], 2)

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

    def test_reject_draft_and_notebook_view(self):
        self.mode("auto")
        self.learn(lambda *a, **kw: (json.dumps({"lessons": [self.warning]}), ""))
        v0 = skills.view(self.p.repo)
        self.assertEqual(len(v0["learned"]["drafts"]), 1)
        dk = v0["learned"]["drafts"][0]["draft_key"]
        # Rejecting a draft hides it from planner_card while keeping it restorable in view()
        skills.configure(self.p.repo, {"op": "reject_draft", "key": dk})
        self.loop.st["checkpoint"] = {"id": 1, "reason": "scheduled"}
        self.assertNotIn("Ranked drafts", self.loop.planner_card(1, False))
        v1 = skills.view(self.p.repo)
        self.assertTrue(v1["learned"]["drafts"][0]["rejected"])
        # Restoring makes it visible to the planner again (without leaking internal keys)
        skills.configure(self.p.repo, {"op": "restore_draft", "key": dk})
        pcard = self.loop.planner_card(1, False)
        self.assertIn("Ranked drafts", pcard)
        self.assertNotIn("draft_key", pcard)
        # Notebook and Human constraints are exposed cleanly in view()
        self.p.notebook.write_text("# Notebook\n\n## Human constraints\n- Never touch split B.\n\n## Summary\nGood.\n")
        v2 = skills.view(self.p.repo)
        self.assertIn("Never touch split B.", v2["human_constraints"])
        self.assertIn("Good.", v2["notebook"])

    def test_mid_directive_coder_reset_reinjects_skills(self):
        self.mode("auto")
        self.apply(1, [self.warning], ids=["W1"])
        loop = self.loop
        t = loop.team("t1")
        # Step 1 (new_directive=True): injects skill advice once and clears new_directive
        c1 = loop.coder_card("t1", 1, fresh=False)
        self.assertIn("Verify nuisance", c1)
        self.assertFalse(t["new_directive"])
        # Step 2 (not fresh, mid-directive): does NOT repeat advice
        c2 = loop.coder_card("t1", 2, fresh=False)
        self.assertNotIn("Verify nuisance", c2)
        # Step 3 (fresh=True after mid-directive coder context reset): re-injects active skill
        c3 = loop.coder_card("t1", 3, fresh=True)
        self.assertIn("Verify nuisance", c3)
        # Suspending W1 + check_resume strips revoked advice from a resumed step card
        card_path = loop.step_dir("t1", 3) / "coder.task.md"
        card_path.parent.mkdir(parents=True, exist_ok=True)
        card_path.write_text(c3)
        skills.configure(self.p.repo, {"op": "suspend", "id": "W1"})
        skills.check_resume(loop, "t1", 3, card_path)
        self.assertNotIn("Verify nuisance", card_path.read_text())

    def test_search_privacy_boundary_steering_and_best_feasible(self):
        from sloop import app_snapshot, record as rec_mod
        self.mode("auto")
        self.apply(1, [self.warning], ids=["W1"])
        self.p.notebook.write_text("# Notebook\n\n## Human constraints\n- Never use zebra-split for dev.\n\n## Notes\nCobalt probe.\n")
        self.p.steering.write_text(json.dumps({
            "t": 100.0, "id": "m0001", "to": "planner", "run": "r",
            "prompt": "Secret steering flamingo directive", "reply": "Acknowledged flamingo.", "done": ["queued"],
        }) + "\n")
        # Agent/default recall (include_private=False) must NOT leak skills, notebook, or steering
        for q in ("Verify nuisance", "zebra-split", "flamingo"):
            self.assertEqual(rec_mod.search_project(self.p.repo, q)["hits"], [], f"leaked private hit for {q}")
        # Human Cmd-K search (include_private=True) finds Skill Bank, Human constraints, Notebook, and Steering
        sh_skill = rec_mod.search_project(self.p.repo, "Verify nuisance", include_private=True)["hits"]
        self.assertTrue(any(h["kind"] == "skill" and h["target"] == "skill:W1" for h in sh_skill), sh_skill)
        sh_hc = rec_mod.search_project(self.p.repo, "zebra-split", include_private=True)["hits"]
        self.assertTrue(any(h["kind"] == "constraint" and h["tab"] == "memory" for h in sh_hc), sh_hc)
        sh_st = rec_mod.search_project(self.p.repo, "flamingo", include_private=True)["hits"]
        self.assertTrue(any(h["kind"] == "steering" and "flamingo" in h.get("detail", "") for h in sh_st), sh_st)
        # HTML snapshot must NEVER export private steering.jsonl content
        with patch.object(app_snapshot, "record_payload", side_effect=rec_mod.record_view):
            snap_data, _ = app_snapshot.snapshot_data(self.p.repo)
            _, snap_html, _ = app_snapshot.snapshot_html(self.p.repo)
        self.assertNotIn("flamingo", json.dumps(snap_data))
        self.assertNotIn("flamingo", snap_html)
        # Experiment comparison: NO blind best_feasible without explicit comparison_group; honors constraints when declared
        self.p.results.write_text(
            json.dumps({"id": "untyped-1", "metrics": {"acc": 0.99}}) + "\n"
            + json.dumps({"id": "untyped-2", "metrics": {"acc": 0.50}}) + "\n"
            + json.dumps({"id": "base", "comparison_group": "lat-opt", "primary_metric": "acc",
                          "metric_direction": "max", "is_baseline": True,
                          "constraints": {"latency_ms": {"max": 20}, "acc": {"min": 0.93}},
                          "metrics": {"acc": 0.940, "latency_ms": 34}}) + "\n"
            + json.dumps({"id": "cand-A", "comparison_group": "lat-opt", "primary_metric": "acc",
                          "metric_direction": "max", "metrics": {"acc": 0.912, "latency_ms": 14}}) + "\n"
            + json.dumps({"id": "cand-B", "comparison_group": "lat-opt", "primary_metric": "acc",
                          "metric_direction": "max", "metrics": {"acc": 0.934, "latency_ms": 18}}) + "\n"
            + json.dumps({"id": "cand-C", "comparison_group": "lat-opt", "primary_metric": "acc",
                          "metric_direction": "max", "metrics": {"acc": 0.941, "latency_ms": 25}}) + "\n"
            + json.dumps({"id": "cand-B-sup", "comparison_group": "lat-opt", "primary_metric": "acc",
                          "metric_direction": "max", "metrics": {"acc": 0.939, "latency_ms": 17}}) + "\n"
            + json.dumps({"id": "cand-B-fix", "corrects_id": "cand-B-sup", "comparison_group": "lat-opt",
                          "primary_metric": "acc", "metric_direction": "max",
                          "metrics": {"acc": 0.931, "latency_ms": 19}}) + "\n"
        )
        # A feasible score earns a recommendation only after both independent reviews.
        self.p.feed.write_text(json.dumps(event(123, verdict="OK", finalized=True, results=[
            "base", "cand-A", "cand-B", "cand-C", "cand-B-sup", "cand-B-fix"])) + "\n")
        exps = {e["id"]: e for e in rec_mod.experiments_view(self.p.repo)}
        self.assertFalse(exps["untyped-1"]["best_feasible"])
        self.assertFalse(exps["untyped-2"]["best_feasible"])
        self.assertEqual(exps["base"]["eligible"], "baseline")
        self.assertFalse(exps["base"]["best_feasible"])
        self.assertIs(exps["cand-A"]["eligible"], False)
        self.assertIs(exps["cand-C"]["eligible"], False)
        self.assertIs(exps["cand-B-sup"]["eligible"], False)
        self.assertEqual(exps["cand-B-sup"]["superseded_by"], "cand-B-fix")
        self.assertTrue(exps["cand-B-fix"]["is_correction"])
        self.assertTrue(exps["cand-B"]["best_feasible"])
        self.assertFalse(exps["cand-B-fix"]["best_feasible"])

    def test_unconfounded_skill_assessments_and_facts_enrichment(self):
        self.mode("auto")
        self.apply(1, [self.warning], ids=["W1"])
        loop = self.loop
        # Offer W1 on a hard step that still gets CHANGES — must NOT auto-suspend or penalize W1!
        t = loop.team("t1")
        t.update(step=4)
        c_card = loop.coder_card("t1", 4, fresh=False)
        self.assertIn("Verify nuisance", c_card)
        skills.card_written(loop, loop.agent_of("t1", "coder"))
        ev4 = event(4, run=loop.st["run_id"], finalized=True, verdict="CHANGES",
                    objections={"science": ["nuisance still unbalanced on subgroup"]}, results=["r4"])
        ev4["exploration_progress"] = "measurement"
        with self.p.feed.open("a") as f:
            f.write(json.dumps(ev4) + "\n")
        self.p.results.write_text(json.dumps({
            "id": "r4", "hypothesis": "balanced nuisance", "expected": "gap < 0.02",
            "metrics": {"gap": 0.04}, "notes": "caught residual leak early",
        }) + "\n")
        # _facts() shares trial extractor (hypothesis/expected/notes) + offered_skills + exploration_progress
        facts = list(skills._facts(self.p, skills.evidence(self.p)))
        f4 = next(x for x in facts if x["source"].endswith("/t1/4"))
        self.assertEqual(f4["offered_skills"], ["W1"])
        self.assertEqual(f4["exploration_progress"], "measurement")
        self.assertIn("balanced nuisance", f4["results"])
        self.assertIn("caught residual leak early", f4["results"])
        # Planner records private assessment without modifying the skill bank or penalizing W1
        loop.st["checkpoint"] = {"id": 2, "reason": "scheduled", "plan_value": "CONTINUE"}
        self.p.cp(2).mkdir(parents=True, exist_ok=True)
        self.p.plan.write_text("## Workstream: ws1\n### Milestone\nM1\n### Objective\nTest.\n")
        save_json(self.p.cp(2) / "skills-proposal.json", {
            "base_version": loop.st["skill_version"], "changes": [], "nominations": {"ws1": ["W1"]},
            "assessments": [{"source": f"{loop.st['run_id']}/t1/4", "skill_id": "W1",
                             "status": "helped", "note": "Warning caught a real subgroup leak on a hard step"}],
        })
        loop.cp_apply(2)
        v = skills.view(self.p.repo)
        self.assertNotIn("W1", v["suspended"])
        self.assertIn("W1", v["eligible"])
        self.assertEqual(v["skill_stats"]["W1"]["offered"], 1)
        self.assertEqual(v["skill_stats"]["W1"]["helped"], 1)
        # Private assessments never leak to reviewers, coders, or agent recall search
        from sloop import record as rec_mod
        self.assertNotIn("caught a real subgroup leak", loop.review_card("t1", "science", 5, False))
        self.assertNotIn("caught a real subgroup leak", loop.coder_card("t1", 5, False))
        self.assertEqual(rec_mod.search_project(self.p.repo, "subgroup leak")["hits"], [])

    def test_swarm_learning_boundaries_and_early_branching(self):
        from sloop import record as rec_mod
        self.mode("auto")
        self.apply(1, [dict(self.warning, audience="planner")], ids=[])
        loop = self.loop
        run = loop.st["run_id"]
        # Emit: (1) unreviewed raw dev swarm win, (2) NO_WINNER swarm with bug disqualification, (3) reviewed PROMOTE swarm
        sw_unrev = {
            "kind": "swarm", "run": run, "swarm_id": "sw001", "team": "t1", "workstream": "ws1", "milestone": "M1",
            "goal": "Compare spectral vs ridge", "round": 1, "decision": "PROMOTE", "winner": "s1",
            "reviewed": False, "finalized": True, "results": ["sw-r1-s1"],
            "candidates": [{"slot": "s1", "approach": "Spectral", "status": "ready", "metrics": "acc=0.9", "chosen": True}],
            "summary": "Unreviewed dev win",
        }
        sw_nowin = {
            "kind": "swarm", "run": run, "swarm_id": "sw002", "team": "t1", "workstream": "ws1", "milestone": "M1",
            "goal": "Test leaky augmentation", "round": 1, "decision": "NO_WINNER", "winner": None,
            "reviewed": True, "disqualified": ["s1"], "finalized": True, "results": ["sw-r2-s1"],
            "candidates": [{"slot": "s1", "approach": "Leaky mixup", "status": "ready",
                            "bug_note": "DISQUALIFIED — leaked test labels into scaling", "science_note": "invalid"}],
            "summary": "All candidates disqualified for leakage",
        }
        sw_rev = {
            "kind": "swarm", "run": run, "swarm_id": "sw003", "team": "t1", "workstream": "ws1", "milestone": "M1",
            "goal": "Compare calibration methods", "round": 1, "decision": "PROMOTE", "winner": "s2",
            "reviewed": True, "finalized": True, "results": ["sw-r3-s2"], "promoted_commit": "abc1234",
            "candidates": [{"slot": "s2", "approach": "Platt scaling", "status": "ready",
                            "bug_note": "VALID — clean", "science_note": "#1 — lower ECE", "chosen": True}],
            "summary": "Platt scaling won comparative dual review",
        }
        for e in (sw_nowin, sw_rev):
            e["review_outcomes"] = {"bugs": "REVIEWED", "science": "REVIEWED"}
        with self.p.feed.open("a") as f:
            for e in (sw_unrev, sw_nowin, sw_rev):
                f.write(json.dumps(e) + "\n")
        self.p.results.write_text(
            json.dumps({"id": "sw-r1-s1", "swarm": "sw001", "metrics": {"acc": 0.9}}) + "\n"
            + json.dumps({"id": "sw-r2-s1", "swarm": "sw002", "metrics": {"acc": 0.99}}) + "\n"
            + json.dumps({"id": "sw-r3-s2", "swarm": "sw003", "run": run, "team": "t1",
                          "swarm_slot": "s2", "swarm_round": 1, "metrics": {"ece": 0.02}}) + "\n"
        )
        # Indexed in history.published(), skills.evidence(), learning._cases(), and search_project()
        pub_swarms = [e for e in history.published(self.p) if e["kind"] == "swarm"]
        self.assertEqual({e["swarm_id"] for e in pub_swarms}, {"sw001", "sw002", "sw003"})
        ev = skills.evidence(self.p)
        self.assertIn(f"{run}/t1/sw002-r1", ev)
        eligible_trials = learning._results(self.p, ev)
        self.assertEqual({k for k in eligible_trials if k.startswith("sw-")}, {"sw-r3-s2"})
        cases = list(learning._cases(ev, eligible_trials))
        skipped = next(c for c in cases if c.get("swarm_id") == "sw001")
        self.assertFalse(skipped["reviewed"] or skipped["verdicts"] or skipped["results"])
        self.assertTrue(any(c.get("kind") == "swarm" and c.get("swarm_id") == "sw002" for c in cases))
        hits = rec_mod.search_project(self.p.repo, "Platt scaling")["hits"]
        self.assertTrue(any(h["kind"] == "swarm" for h in hits), hits)
        hits_res = rec_mod.search_project(self.p.repo, "sw-r3-s2")["hits"]
        self.assertTrue(any(h["kind"] == "experiment" and h["id"] == "sw-r3-s2" for h in hits_res), hits_res)
        # Raw unreviewed dev swarm win CANNOT publish as a strategy
        bad_strat = dict(self.strategy, id="S2", sources=[f"{run}/t1/sw001-r1"], comparison="sw-r1-s1")
        self.assertFalse(skills._valid(bad_strat, ev))
        # Dual-reviewed swarm win WITH explicit comparison CAN publish as workstream strategy (not project strategy!)
        good_strat = dict(self.strategy, id="S3", sources=[f"{run}/t1/sw003-r1"], comparison="sw-r3-s2")
        self.assertTrue(skills._valid(good_strat, ev))
        for slot, rnd, verdict in [("s1", 1, "REVIEWED"), ("s2", 2, "REVIEWED"), ("s2", 1, "SKIPPED")]:
            changed = dict(sw_rev, review_outcomes={"bugs": verdict, "science": "REVIEWED"})
            case = skills._normalize_swarm_event(changed, {(run, "t1", "sw003", rnd, slot): ["sw-r3-s2"]})
            self.assertFalse(skills._valid(good_strat, {good_strat["sources"][0]: case}))
        proj_strat = dict(good_strat, id="S4", scope="project", scope_kind="project")
        self.assertFalse(skills._valid(proj_strat, ev))
        # NO_WINNER with explicit bug disqualification CAN validly seed a warning
        sw_warn = dict(self.warning, id="W2", sources=[f"{run}/t1/sw002-r1"])
        self.assertTrue(skills._valid(sw_warn, ev))
        # Planner receives planner_guidance in swarm_charter_card & swarm_decide_card; blind explorer stays isolated
        t = loop.team("t1")
        sw = {
            "id": "sw004", "goal": "Test branching", "round": 1, "max_rounds": 2, "max_explorers": 2,
            "contract_file": ".herdr-loop/SWARM.md", "compare_file": ".herdr-loop/compare.md",
            "explorers": {"s1": {"agent_id": "t1.coder", "branch": "sw-s1", "approach": "Method A", "charter": "Try A"}},
            "reviews": {},
        }
        t["swarm"] = sw
        ideas = self.p.root / "ideas.md"
        ideas.write_text("P1: A\n")
        charter = loop.swarm_charter_card("t1", sw, ideas, self.p.root / "ch.md", False)
        decide = loop.swarm_decide_card("t1", sw, self.p.root / "dec.md", self.p.root / "next.md", False)
        explorer = loop.swarm_explorer_card("t1", sw, "s1", self.p.root / "exp.md", False)
        self.assertIn("Private planning guidance", charter)
        self.assertIn("Verify nuisance", charter)
        self.assertIn("Private planning guidance", decide)
        self.assertNotIn("Private planning guidance", explorer)
        self.assertNotIn("Verify nuisance", explorer)
        t["swarm"] = None
        # Early hypothesis branching setting is opt-in (False default)
        self.assertFalse(cfg.SWARM_ALLOW_EARLY_BRANCHING)
        loop.st["checkpoint"] = {"id": 3, "reason": "scheduled"}
        with patch.object(loop, "can_parallel", return_value=True):
            self.assertNotIn("early hypothesis branching enabled", loop.planner_card(3, False))
            with patch.object(cfg, "SWARM_ALLOW_EARLY_BRANCHING", True):
                self.assertIn("early hypothesis branching enabled", loop.planner_card(3, False))

    def test_global_skill_library_sanitization_and_unverified_draft_seeding(self):
        from sloop import summary_util
        self.mode("auto")
        # Create a vetted project-scoped warning containing repo-local paths & sources
        proj_warn = dict(
            self.warning, id="PW1", scope="project", scope_kind="project",
            trigger="When reading /Users/alice/secret-repo/data/raw.csv via .herdr-loop/steps/0001/coder.md",
            action="Check label leakage before fitting scalers",
            reason="Caught leakage in file:scripts/prep.py",
        )
        self.apply(1, [self.warning, proj_warn], ids=["W1", "PW1"])
        state = self.p.repo.parent / "global-state"
        state.mkdir()
        with patch.object(skills, "state_dir", return_value=state):
            # Workstream-scoped W1 cannot be promoted globally
            with self.assertRaises(ValueError):
                skills.preview_global_promotion(self.p.repo, "W1")
            # Preview strips repo paths, sources, id without writing global-skills.json
            prev = skills.preview_global_promotion(self.p.repo, "PW1")
            self.assertFalse((state / "global-skills.json").exists())
            san = prev["sanitized"]
            self.assertNotIn("sources", san)
            self.assertNotIn("tool", san)
            self.assertNotIn("/Users/alice", san["trigger"])
            self.assertNotIn(".herdr-loop/", san["trigger"])
            self.assertNotIn("file:scripts/prep.py", san["reason"])
            self.assertIn("sources", prev["stripped_fields"])
            # Promote writes global-skills.json cleanly
            prom = skills.promote_to_global(self.p.repo, "PW1")
            self.assertEqual(prom["count"], 1)
            self.assertTrue((state / "global-skills.json").is_file())
            # Seed a brand-new project strictly as UNVERIFIED drafts (never live entries!)
            fresh_repo = self.p.repo.parent / "fresh-proj"
            fresh_repo.mkdir()
            fresh_loop = _make_loop(fresh_repo)
            skills.configure(fresh_repo, {"op": "mode", "mode": "auto", "team": "t1"})
            res = skills.seed_global_priors(fresh_repo)
            self.assertEqual(res["staged"], 1)
            fv = skills.view(fresh_repo)
            self.assertEqual(fv["entries"], {})  # NEVER auto-published!
            self.assertEqual(len(fv["learned"]["drafts"]), 1)
            self.assertTrue(fv["learned"]["global_priors"])
            fresh_loop.st["checkpoint"] = {"id": 1, "reason": "scheduled"}
            pcard = fresh_loop.planner_card(1, False)
            self.assertIn("Unverified global priors", pcard)
            self.assertIn("Check label leakage", pcard)
            # Attempting to publish using only "global:..." source without local reviewed evidence is rejected!
            g_src = fv["learned"]["drafts"][0]["sources"][0]
            self.assertFalse(skills._valid(dict(proj_warn, sources=[g_src]), skills.evidence(fresh_loop.p)))
        # Shared summary_util preserves hash compatibility with plain._hash & prunes revisions cleanly
        self.assertEqual(summary_util.stable_hash({"a": 1}), memory_words.plain._hash({"a": 1}))
        self.assertEqual(summary_util.prune_revisions({"h1": {"n": 1}, "h2": {"n": 2}}, ["h1", "h2"], {"h1": {}}), {"h2": {"n": 2}})


if __name__ == "__main__":
    unittest.main()
