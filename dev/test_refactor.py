"""Temporary Git projects and fake herdr only. Run with python3 dev/test_refactor.py."""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_record import Run, setup_code, jsonl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop.refactor import parse_waves, check_scope, checked_head, tests_passed, tests_verdict, retire_worktree
from sloop.refactor import BASELINE_ERROR, baseline_budget_guidance, enrich_refactor_progress, refactor_agent_name, test_progress as read_progress
from sloop.cli import base_state
from sloop.loop import Loop
from sloop.util import Paths, save_json


class ProgressTests(unittest.TestCase):
    def test_paused_baseline_links_to_the_actual_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            reports = Paths(repo).cp(68) / "refactor"
            reports.mkdir(parents=True)
            cl = dict(mode="refactor", stage="inspect", error=BASELINE_ERROR, baseline_retry=1)
            state = dict(cleanup={"now": cl}, checkpoint={"id": 68})
            first = reports / "inspect-t1.md"
            first.touch()
            enrich_refactor_progress(repo, state)
            self.assertEqual(repo / cl.pop("baseline_report"), first)
            cl["baseline_retry"] = 2
            enrich_refactor_progress(repo, state)
            self.assertNotIn("baseline_report", cl)
            (reports / "inspect-t1-retry1.md").touch()
            result = reports / "inspect-t1-retry1-result.md"
            result.touch()
            enrich_refactor_progress(repo, state)
            self.assertEqual(repo / cl.pop("baseline_report"), result)
            cl["error"] = "branch moved"
            enrich_refactor_progress(repo, state)
            self.assertNotIn("baseline_report", cl)

    def test_link_report_requires_a_matching_failure_and_safe_job_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            job = repo / "job"
            job.mkdir(parents=True)
            log = dict(path="job/progress.log", tail="links exit 1\nlint exit 2")
            report = job / "links.log"
            report.write_text("checker crashed")
            self.assertNotIn("link_report", read_progress(repo, log))
            report.write_text("807 files, 4342 links: 12 broken; not checked: 180 external\n")
            info = read_progress(repo, log)
            self.assertEqual(info["link_report"], {"path": "job/links.log", "broken": 12})
            self.assertEqual(info["failures"], ["links (exit 1)", "lint (exit 2)"])
            self.assertNotIn("link_report", read_progress(repo, dict(log, tail="links exit 0")))
            report.rename(root / "links.log")
            report.symlink_to(root / "links.log")
            self.assertNotIn("link_report", read_progress(repo, log))
            self.assertNotIn("link_report", read_progress(repo, dict(log, path="../progress.log")))

    def test_progress_tracks_current_suite_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            suite = repo / "job/full"
            suite.mkdir(parents=True)
            log = dict(path="job/progress.log", tail=(
                "old ['python', '--record', 'job/old']\nold exit 0\nlinks exit 1\n"
                "full ['python', '--record', 'job/full']"))
            (repo / "job/old").mkdir()
            (repo / "job/old/pytest.log").write_text(".... [100%]")
            self.assertNotIn("percent", read_progress(repo, log))
            (suite / "pytest.log").write_text("... [  0%]\n.... [ 11%]\n..")
            result = read_progress(repo, log)
            self.assertEqual(result["percent"], 11)
            self.assertNotIn("failed_so_far", result)
            self.assertEqual(result["suite"], "full")
            self.assertEqual(result["failures"], ["links (exit 1)"])
            self.assertEqual(result["path"], "job/full/pytest.log")
            (suite / "pytest.log").write_text("... [ 12%]")
            self.assertEqual(read_progress(repo, log)["percent"], 12)
            (suite / "outcome.json").touch()
            self.assertNotIn("percent", read_progress(repo, log))

    def test_log_shown_only_with_news(self):
        def useful(text):
            return read_progress(Path("/nonexistent"), dict(path="pytest.log", tail=text))["log_useful"]
        self.assertFalse(useful("== test session starts ==\ncollected 586 items\n\ntests/a.py ........ [ 11%]\n.... [ 12%]"))
        self.assertTrue(useful("tests/a.py ...F.... [ 11%]"))
        self.assertTrue(useful(".....E.. [ 40%]"))
        self.assertTrue(useful("FAILED tests/a.py::test_x - AssertionError"))
        self.assertTrue(useful("Traceback (most recent call last):\n  File \"x.py\""))
        self.assertFalse(useful("tests/test_E2E.py ........ [ 50%]"))
        info = read_progress(Path("/nonexistent"), dict(path="pytest.log", tail="..F.... [ 10%]\ntests/b.py .E..F [ 20%]\n.... [ 21%]"))
        self.assertEqual(info["failed_so_far"], 3)

    def test_no_speculative_percent_or_external_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            repo.mkdir()
            (root / "pytest.log").write_text("... [ 80%]")
            (repo / "suite").symlink_to(root)
            self.assertFalse(read_progress(repo, dict(path="progress.log", tail="job ['--record', 'suite']")))
            self.assertFalse(read_progress(repo, dict(path="train.log", tail="data split [70%]")))
            self.assertEqual(read_progress(repo, dict(path="pytest.log", tail="... [  0%]"))["percent"], 0)


class RefactorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        code = setup_code(root)
        with (code / "herdr_loop_config.py").open("a") as f:
            f.write("MAX_TEAMS = 2\nBRIEFING_AFTER_CHECKPOINT = False\nSLIDES_AFTER_CHECKPOINT = False\n")
        self.r = Run(root, code, "r", sys.executable, {
            "planner:c1": "PLAN:research", "refactor:wave-1-t2-1-science": "CHANGES",
            "refactor:integrated-1-bugs": "CHANGES"}, record=False)
        self.r.env.update(SLOOP_AGY_SETTINGS=str(root / "agy.json"), HOME=str(root))
        self.repo = self.r.proj
        self.paths = Paths(self.repo)
        self.paths.root.mkdir()
        self.r.git("config", "user.name", "test")
        self.r.git("config", "user.email", "test@example.com")
        self.r.git("config", "commit.gpgsign", "false")
        self.base = self.r.git("rev-parse", "HEAD")

    def seed(self, legacy=True):
        st = base_state("run", self.repo, "fake", "main", [], [], 5)
        with patch("sloop.config.resolve_role_spec", return_value={"kind": "codex"}):
            loop = Loop(self.paths, st, None)
            loop.add_team("t1")
        self.addCleanup(loop.pool.shutdown)
        st["checkpoints"] = [{"id": 0, "tag": "before", "teams": {"t1": "main"}}]
        st["plan_no"] = 1
        t = loop.team("t1")
        t.update(active=True, workstream="research")
        if legacy:
            st["code_cleanup"] = dict(status="running", size="thorough", cp=0, team="t1", steps=4,
                                      others="pause", note="Keep plotting", repause=True, started=time.time())
            st["next_step"] = 266
            t.update(workstream="cleanup", phase="wait", steps_since_cp=1, last_step=265,
                     wait=dict(kind="file", target=".herdr-loop/DONE", since=time.time(), step=265))
            (self.paths.root / "DIRECTIVE.md").write_text("Keep the original contract.\n## How to do this cleanup\nOld mechanics")
            prev = loop.step_dir("t1", 265)
            prev.mkdir(parents=True)
            (prev / "coder.md").write_text("Don't repeat this.\nWAIT_FOR: file .herdr-loop/DONE\nSTATUS: WAITING\n")
        save_json(self.paths.state, st)
        return loop

    def state(self):
        return json.loads(self.paths.state.read_text())

    def until(self, predicate, timeout=65):
        end = time.time() + timeout
        while time.time() < end:
            st = self.state()
            if predicate(st):
                return st
            if self.r.proc.poll() is not None or st.get("paused"):
                break
            time.sleep(.1)
        self.fail((self.r.dir / "run.out").read_text()[-3000:])

    def test_legacy_wait_and_restart(self):
        loop = self.seed()
        old = loop.st["agents"]["t1.coder"]["name"]
        self.r.start()
        self.addCleanup(lambda: self.r.stop() if not self.r.out.closed else None)
        self.until(lambda s: s["code_cleanup"].get("stage") == "drain")
        self.assertFalse((self.paths.root / "refactors").exists())
        self.assertEqual(self.state()["teams"]["t1"]["wait"]["step"], 265)
        (self.paths.root / "DONE").touch()
        st = self.until(lambda s: s["code_cleanup"].get("stage") == "implement")
        self.assertNotEqual(st["agents"]["t1.coder"]["name"], old)
        self.assertEqual(st["research_sessions"]["agents"]["t1.coder"]["name"], old)
        self.assertEqual(self.r.git("rev-parse", "HEAD"), self.base)
        local = self.repo / st["teams"]["t1"]["workdir"] / ".herdr-loop/refactor"
        self.assertIn("handoff.md", (local / "inspect-t1.task.md").read_text())
        handoff = (local / "handoff.md").read_text()
        self.assertIn("Don't repeat this", handoff)
        self.assertIn("Keep the original contract", handoff)
        self.assertNotIn("Old mechanics", handoff)
        self.assertEqual(self.r.state()["cleanup"]["now"]["mode"], "refactor")
        self.r.stop()
        self.r.start()
        st = self.until(lambda s: not s.get("code_cleanup") and s.get("paused"))
        self.assertEqual(st["agents"]["t1.coder"]["name"], old)
        self.assertNotIn("research_sessions", st)
        self.assertEqual(st["teams"]["t1"]["workstream"], "research")
        self.assertIsNone(st["teams"]["t1"]["wait"])
        self.assertEqual(st["next_step"], 266)
        self.assertIn("Refactor published", self.r.log.read_text())
        self.assertEqual(self.r.git("worktree", "list").count("\n"), 0)
        self.assertTrue(st["cleanups"][-1]["upgrading"])
        self.assertEqual((self.repo / "a.py").read_text(), "# wave-2-t2-1\n")
        self.assertEqual((self.repo / "b.py").read_text(), "# wave-1-t2-2\n")
        calls = [e["label"] for e in jsonl(self.r.dir / "f/calls.jsonl") if e.get("event") == "refactor"]
        for label in ("inspect-t1", "inspect-t2", "plan-1", "wave-1-t1-1", "wave-1-t2-1",
                      "wave-1-t2-2", "integrated-1", "integrated-2", "integrated-2-bugs", "integrated-2-science"):
            self.assertEqual(calls.count(label), 1, calls)
        self.assertNotIn("wave-1-t1-2", calls)
        self.assertIn("integrated result passed", (self.paths.cp(1) / "planner.task.md").read_text())

    def test_new_cleanup_blocks_changed_base_and_recovers(self):
        self.seed(False)
        rules = {"planner:c1": "PLAN:research", "refactor:integrated-1-bugs": "MALFORMED"}
        self.r.env["FAKE_RULES"] = json.dumps(rules)
        self.r.start(extra=("--cleanup", json.dumps(dict(size="thorough", after="pause"))))
        self.addCleanup(lambda: self.r.stop() if not self.r.out.closed else None)
        st = self.until(lambda s: s["review_errors"])
        self.assertEqual(st["code_cleanup"]["stage"], "validate")
        self.assertFalse(st["code_cleanup"]["upgrading"])
        err = st["review_errors"][0]
        self.assertFalse(self.r.send("review_skip", err["id"])["ok"])
        self.assertEqual(self.r.git("rev-parse", "HEAD"), self.base)
        (self.repo / "user.txt").write_text("preserve this")
        report = self.repo / err["file"]
        report.write_text("VERDICT: OK\n")
        self.assertTrue(self.r.send("review_retry", err["id"])["ok"])
        st = self.until(lambda s: s["paused"])
        self.assertEqual(st["code_cleanup"]["stage"], "publish")
        self.assertEqual(self.r.git("rev-parse", "HEAD"), self.base)
        self.assertEqual((self.repo / "user.txt").read_text(), "preserve this")
        (self.repo / "user.txt").rename(self.r.dir / "user.txt")
        self.assertTrue(self.r.send("resume")["ok"])
        self.until(lambda s: not s["code_cleanup"] and s["paused"])
        self.assertEqual((self.repo / "a.py").read_text(), "# wave-2-t2-1\n")

    def test_ignored_files_survive(self):
        self.r.git("config", "core.excludesFile", str(self.r.dir / "ignore"))
        (self.r.dir / "ignore").write_text("*.log\n")
        wd = self.r.dir / "work"
        self.r.git("worktree", "add", "-b", "rf", str(wd))
        (wd / "evidence.log").write_text("preserve this")
        self.assertFalse(retire_worktree(self.repo, wd, "rf", self.base, self.paths.root))
        self.assertEqual((wd / "evidence.log").read_text(), "preserve this")

    def test_review_is_bound_to_commit(self):
        loop = self.seed(False)
        cl = {"reviewed_heads": {"wave-1": self.base}}
        with self.assertRaisesRegex(ValueError, "changed during review"):
            loop.refactor_reviews(cl, "t1", "wave-1", self.base, "new", "report")
        self.assertTrue(tests_passed("TESTS: PASS " + self.base, self.base))
        for report in ("TESTS: PASS", "TESTS: PASS new", "TESTS: FAIL\nTESTS: PASS " + self.base):
            self.assertFalse(tests_passed(report, self.base))

    def test_conflicting_or_unsafe_plan(self):
        for a, b in (("src", "src/a.py"), ("A.py", "a.py"), ("a.py", "a.py"), ("src/../a", "b"),
                     ("research", "b"), ("results", "b"), ("*.py", "b"), ("/tmp", "b")):
            wave = {t: {"task": "do", "paths": [p]} for t, p in (("t1", a), ("t2", b))}
            with self.subTest(a=a, b=b), self.assertRaises(ValueError):
                parse_waves("```json\n" + json.dumps({"waves": [wave]}) + "\n```",
                            ["t1", "t2"], 2, ["research", "results/data.csv"])

    def test_refuses_dirty_tree_out_of_scope_and_moved_branch(self):
        loop = self.seed(False)
        loop.prepare_files()
        loop.ask_cleanup(dict(size="thorough"))
        cl = loop.st["code_cleanup"]
        self.assertEqual(cl["stage"], "drain")
        (self.repo / "edit").write_text("mine")
        with self.assertRaises(ValueError):
            checked_head(self.repo, "main")
        self.r.git("add", "edit")
        self.r.git("commit", "-qm", "unrelated edit")
        head = self.r.git("rev-parse", "HEAD")
        with self.assertRaises(ValueError):
            check_scope(self.repo, self.base, head, ["a.py"])
        with self.assertRaisesRegex(ValueError, "branch moved"):
            loop.refactor_publish(dict(base=self.base, tip=self.base))
        self.assertEqual(self.r.git("rev-parse", "HEAD"), head)

    def test_baseline_budget_guidance_bounds_heavy_suites(self):
        bounded = baseline_budget_guidance(20)
        self.assertIn("~20 minutes", bounded)
        self.assertIn("NEEDS_HUMAN", bounded)
        self.assertIn("TESTS: PASS <full Git HEAD>", bounded)
        self.assertNotIn("including slow and golden checks", bounded)
        unlimited = baseline_budget_guidance(0)
        self.assertNotIn("Target at most", unlimited)
        self.assertIn("bounded behavioral verification baseline", unlimited)
        # Verify inspect prompt passes bounded guidance to lead team only
        loop = self.seed(False)
        loop.prepare_files()
        cl = dict(base=self.base, teams=["t1", "t2"])
        seen = {}
        def fake_task(aid, name, task, key="STATUS"):
            seen[aid] = task
            return "STEP_DONE", f"TESTS: PASS {self.base}\n"
        with patch.object(loop, "refactor_task", side_effect=fake_task), \
             patch.object(loop, "parallel", side_effect=lambda jobs: [fn(*a) for fn, *a in jobs]), \
             patch.object(loop, "team_dir", return_value=self.repo), \
             patch.object(loop, "team", return_value={"branch": "main"}), \
             patch.object(loop, "refactor_advance"):
            loop.refactor_inspect(cl)
        self.assertIn("bounded behavioral verification baseline", seen["t1.coder"])
        self.assertIn("NEEDS_HUMAN", seen["t1.coder"])
        self.assertNotIn("TESTS: PASS", seen["t2.coder"])

    def test_refactor_agent_name_fits_herdr_32_char_limit(self):
        import re
        pat = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
        names = set()
        for prefix in ("circuit-hyp", "very-long-project-name-20", "123numeric", ""):
            for tok in ("rf68-20261212-0939", "rf999-20261231-2359"):
                for aid in ("planner", "t1.coder", "t1.bugs", "t8.science"):
                    nm = refactor_agent_name(prefix, tok, aid)
                    self.assertRegex(nm, pat, f"invalid herdr agent name: {nm!r}")
                    names.add((prefix, tok, aid, nm))
        self.assertNotEqual(
            refactor_agent_name("circuit-hyp", "rf68-20261212-0939", "t1.science"),
            refactor_agent_name("circuit-hyp", "rf68-20261212-1000", "t1.science"),
        )

    def test_accept_refactor_baseline_advances_to_plan_and_enforces_no_new_failures(self):
        # tests_passed accepts NO_NEW_FAILURES only when allow_baseline=True
        self.assertFalse(tests_passed(f"TESTS: NO_NEW_FAILURES {self.base}", self.base))
        self.assertTrue(tests_passed(f"TESTS: NO_NEW_FAILURES {self.base}", self.base, allow_baseline=True))
        self.assertTrue(tests_passed(f"TESTS: PASS {self.base}", self.base, allow_baseline=True))
        self.assertFalse(tests_passed(f"TESTS: FAIL\nTESTS: NO_NEW_FAILURES {self.base}", self.base, allow_baseline=True))
        self.assertFalse(tests_passed("TESTS: NO_NEW_FAILURES wrongsha", self.base, allow_baseline=True))

        # accept_refactor_baseline loads saved reports from disk (even if pending_inspections wasn't cached)
        loop = self.seed(False)
        loop.prepare_files()
        loop.st["checkpoint"] = {"id": 68, "stage": "refactor"}
        loop.st["paused"] = True
        loop.st["code_cleanup"] = {
            "mode": "refactor", "stage": "inspect", "base": self.base, "tip": self.base,
            "teams": ["t1", "t2"], "baseline_retry": 1, "error": BASELINE_ERROR,
        }
        rdir = loop.refactor_dir()
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "inspect-t1.md").write_text("Pre-existing failures documented.\nSTATUS: STEP_DONE\n")
        (rdir / "inspect-t2.md").write_text("Slice 2 audit complete.\nSTATUS: STEP_DONE\n")
        with patch.object(loop, "team_dir", return_value=self.repo), \
             patch.object(loop, "team", return_value={"branch": "main"}):
            msg = loop.accept_refactor_baseline()
        self.assertIn("Accepted baseline", msg)
        cl = loop.st["code_cleanup"]
        self.assertEqual(cl["stage"], "plan")
        self.assertTrue(cl["baseline_accepted"])
        self.assertNotIn("error", cl)
        self.assertFalse(loop.st["paused"])
        self.assertEqual(len(cl["inspections"]), 2)
        self.assertIn("Pre-existing failures documented", cl["inspections"][0])

        # Verify refactor_validate asks for NO_NEW_FAILURES and accepts it when baseline_accepted=True
        cl.update(stage="validate", plan="Plan text", waves=[{"t1": {"paths": ["a.py"], "task": "clean"}}], attempt=1)
        seen_validate = {}
        def fake_val_task(aid, name, task, key="STATUS"):
            seen_validate["task"] = task
            return "DIRECTIVE_DONE", f"Verified zero new failures.\nTESTS: NO_NEW_FAILURES {self.base}\nSTATUS: DIRECTIVE_DONE\n"
        with patch.object(loop, "refactor_task", side_effect=fake_val_task), \
             patch.object(loop, "team_dir", return_value=self.repo), \
             patch.object(loop, "team", return_value={"branch": "main"}), \
             patch.object(loop, "refactor_reviews", return_value=""):
            loop.refactor_validate(cl)
        self.assertIn("TESTS: NO_NEW_FAILURES", seen_validate["task"])
        self.assertEqual(cl["stage"], "publish")

    def test_baseline_with_failures_auto_proceeds_with_warning_while_missing_marker_pauses(self):
        self.assertEqual(tests_verdict(f"TESTS: PASS {self.base}", self.base), "PASS")
        self.assertEqual(tests_verdict(f"TESTS: BASELINE_WITH_FAILURES {self.base}", self.base), "BASELINE_WITH_FAILURES")
        self.assertEqual(tests_verdict(f"TESTS: NO_NEW_FAILURES {self.base}", self.base), "NO_NEW_FAILURES")
        self.assertEqual(tests_verdict(f"TESTS: PASS {self.base}\nTESTS: FAIL", self.base), "")

        # 1) BASELINE_WITH_FAILURES auto-advances to plan with baseline_accepted=True
        loop = self.seed(False)
        loop.prepare_files()
        loop.st["checkpoint"] = {"id": 68, "stage": "refactor"}
        cl = dict(mode="refactor", stage="inspect", base=self.base, tip=self.base, teams=["t1", "t2"])
        loop.st["code_cleanup"] = cl
        def fake_known(aid, name, task, key="STATUS"):
            if aid == "t1.coder":
                return "STEP_DONE", f"3 pre-existing failures documented.\nTESTS: BASELINE_WITH_FAILURES {self.base}\nSTATUS: STEP_DONE\n"
            return "STEP_DONE", "Slice 2 done.\nSTATUS: STEP_DONE\n"
        with patch.object(loop, "refactor_task", side_effect=fake_known), \
             patch.object(loop, "parallel", side_effect=lambda jobs: [fn(*a) for fn, *a in jobs]), \
             patch.object(loop, "team_dir", return_value=self.repo), \
             patch.object(loop, "team", return_value={"branch": "main"}):
            loop.refactor_inspect(cl)
        self.assertEqual(cl["stage"], "plan")
        self.assertTrue(cl["baseline_accepted"])
        self.assertNotIn("error", cl)

        # enrich_refactor_progress attaches baseline_report for auto-proceeded baseline_accepted too
        rdir = loop.refactor_dir()
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "inspect-t1.md").write_text("known failures\n")
        state = dict(cleanup={"now": dict(cl)}, checkpoint={"id": 68})
        enrich_refactor_progress(self.repo, state)
        self.assertEqual(state["cleanup"]["now"].get("baseline_report"), ".herdr-loop/checkpoints/c68/refactor/inspect-t1.md")

        # 2) Omitting TESTS: (broken/unrunnable suite) still pauses with BASELINE_ERROR
        cl2 = dict(mode="refactor", stage="inspect", base=self.base, tip=self.base, teams=["t1"])
        loop.st["code_cleanup"] = cl2
        with patch.object(loop, "refactor_task", return_value=("STEP_DONE", "pytest crashed on collection\nSTATUS: STEP_DONE\n")), \
             patch.object(loop, "parallel", side_effect=lambda jobs: [fn(*a) for fn, *a in jobs]), \
             patch.object(loop, "team_dir", return_value=self.repo), \
             patch.object(loop, "team", return_value={"branch": "main"}):
            with self.assertRaisesRegex(ValueError, "baseline tests are unverified"):
                loop.refactor_inspect(cl2)
        self.assertEqual(cl2["stage"], "inspect")
        self.assertEqual(cl2["baseline_retry"], 1)

    def test_refactor_plan_grounds_architecture_in_capabilities_and_milestones(self):
        loop = self.seed(False)
        loop.prepare_files()
        cl = dict(mode="refactor", stage="plan", base=self.base, tip=self.base,
                  teams=["t1", "t2"], limit=4, protected=["research"], inspections=["inspect 1", "inspect 2"])
        loop.st["code_cleanup"] = cl
        seen = {}
        def fake_plan(aid, name, task, key="STATUS"):
            seen["task"] = task
            return "CONTINUE", '```json\n{"waves": []}\n```\nPLAN: CONTINUE\n'
        with patch.object(loop, "refactor_task", side_effect=fake_plan), \
             patch.object(loop, "team_dir", return_value=self.repo), \
             patch.object(loop, "team", return_value={"branch": "main"}), \
             patch.object(loop, "refactor_advance"):
            loop.refactor_plan(cl)
        self.assertIn("research/CAPABILITIES.md", seen["task"])
        self.assertIn("research/MILESTONES.md", seen["task"])
        self.assertIn("unify divergent copies", seen["task"])
        self.assertIn("Avoid speculative over-abstraction", seen["task"])

    def test_cancel_cleanup_queued_running_and_paused_refactor(self):
        # 1) Queued cleanup cancels immediately and clears cleanup-only checkpoint
        loop = self.seed(False)
        loop.prepare_files()
        loop.ask_cleanup({"size": "light", "others": "pause"})
        self.assertIsNotNone(loop.st["code_cleanup"])
        msg = loop.cancel_cleanup()
        self.assertIn("Cancelled the queued code cleanup", msg)
        self.assertIsNone(loop.st["code_cleanup"])
        self.assertIsNone(loop.st.get("checkpoint"))

        # 2) Running single-team cleanup marks cancelled=True, steps=0, and requests checkpoint
        loop.st["code_cleanup"] = {"status": "running", "size": "light", "others": "pause", "cp": 1, "team": "t1", "steps": 2}
        msg2 = loop.cancel_cleanup()
        self.assertIn("Cancelling the code cleanup", msg2)
        self.assertTrue(loop.st["code_cleanup"]["cancelled"])
        self.assertEqual(loop.st["code_cleanup"]["steps"], 0)
        self.assertIn("code cleanup cancelled", loop.st["checkpoint"]["reason"])

        # 3) Paused parallel refactor aborts immediately, restoring research sessions and leaving branch untouched
        loop.st["checkpoint"] = {"id": 68, "stage": "refactor"}
        loop.st["paused"] = True
        loop.st["research_sessions"] = {
            "teams": {"t1": dict(loop.st["teams"]["t1"], workstream="research")},
            "agents": dict(loop.st["agents"]),
            "planner_health": loop.st["planner_health"],
        }
        loop.st["code_cleanup"] = {
            "mode": "refactor", "stage": "inspect", "base": self.base, "tip": self.base,
            "teams": ["t1"], "error": BASELINE_ERROR,
        }
        with patch.object(loop, "ensure_all_agents"):
            msg3 = loop.cancel_cleanup()
        self.assertIn("Refactor cancelled", msg3)
        self.assertIsNone(loop.st["code_cleanup"])
        self.assertIsNone(loop.st["checkpoint"])
        self.assertFalse(loop.st["paused"])
        self.assertEqual(loop.st["teams"]["t1"]["workstream"], "research")
        self.assertEqual(loop.st["cleanups"][-1]["status"], "cancelled")
        self.assertEqual(self.r.git("rev-parse", "HEAD"), self.base)


if __name__ == "__main__":
    unittest.main()
