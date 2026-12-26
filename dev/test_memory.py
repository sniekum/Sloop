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
from sloop import config as cfg, history, learning, memory_words, skills, storage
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
                if v["type"] == "notebook":
                    self.assertNotIn("Do not exceed", v["text"])
                    out[k] = dict(progress="Testing.", decisions="", next="Repeat.")
                elif v["type"] == "instructions":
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
            self.assertEqual(first["missing"], 3)
            refresh(first["stamp"])
            self.assertEqual(view()["items"]["lesson/W1"], simple)
            self.assertEqual(view()["items"]["notebook"]["next"], "Repeat.")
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
                  "1": dict(type="notebook", text="We finished testing.")}
        bad = dict(rules=[dict(topic="Budget", text="Spend up to $20 per team.")])
        good = dict(rules=[dict(topic="Budget", text="Spend at most $20 across all teams.")])
        notebook = dict(progress="We finished testing.", decisions="", next="")
        ok = {"accurate": True, "answerable": 5, "clarity": 5, "pass": True}
        replies = [{"0": bad, "1": notebook}, {"0": {"notes": "Keep the shared limit."}, "1": ok},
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
        self.assertEqual(cache[memory_words.plain._hash(inputs["1"])], notebook)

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
        for invalid in ([], [None], [rule, dict(rule, text="")], "text", [dict(rule, text=sample["action"])]):
            self.assertIsNone(memory_words._clean(src, {"rules": invalid}, terms))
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

    def test_mixed_proposal_skips_only_invalid_ids(self):
        self.mode("auto")
        loop = self.loop
        self.apply(1, [self.warning])
        self.apply(2, [dict(self.warning, sources=["r/t1/2"]), self.strategy,
                       {"id": "missing"}, {"id": []}, dict(self.warning, id="dup"),
                       dict(self.warning, id="dup", action="conflict")], ["W1", "S1", "dup"])
        data = skills.view(self.p.repo)
        self.assertEqual(set(data["entries"]), {"W1", "S1"})
        self.assertEqual(set(data["history"][0]["changes"]), {"S1"})
        issues = data["skipped"][-1]["lessons"]
        self.assertEqual(set(issues), {"W1", "missing", "#4", "dup"})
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


if __name__ == "__main__":
    unittest.main()
