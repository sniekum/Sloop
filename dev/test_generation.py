"""Generation ownership, cancellation and clean shutdown. No real agent sessions or model calls."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import herdr_app as app
from sloop import briefing, loop, slides_feed as slides, viz
from sloop.util import Agent, Paths, communicate_generation, save_json

MODEL = {"name": "stand-in", "ok": True, "kind": "codex"}
SLIDE = '<section class="slide"><h2>Published</h2></section>'


class GenerationTests(unittest.TestCase):
    def test_review_decisions_require_json_booleans(self):
        from sloop import plain, slides as deck
        valid = dict(clarity=5, narrative=5, answerable=5, accuracy=5, comparability=5, accurate=True)
        for check in (plain._passes, deck._slides_review_passes, viz._viz_review_passes):
            with self.subTest(check=check):
                self.assertTrue(check({**valid, "pass": True}))
                for value in ("false", "true", "no", 1, 0, [True], None, False):
                    self.assertFalse(check({**valid, "pass": value}))
                if check != viz._viz_review_passes:
                    self.assertFalse(check({**valid, "pass": True, "accurate": "false"}))
                    self.assertFalse(check({k: v for k, v in {**valid, "pass": True}.items() if k != "accurate"}))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        state = patch.dict(os.environ, XDG_STATE_HOME=str(self.repo / "state"))
        state.start()
        self.addCleanup(state.stop)
        self.paths = Paths(self.repo)
        self.paths.slides.mkdir(parents=True)
        self.paths.record.mkdir(exist_ok=True)
        self.paths.milestones.write_text("# Milestones\n\n## M1: Example\n- Status: active\n")
        self.paths.deck.write_text(SLIDE)
        self.loop = loop.Loop(self.paths, app.H.base_state("test", self.repo, "test", None, [], [], 5), None)
        self.addCleanup(self.loop.pool.shutdown)
        shutdown = patch.object(app, "APP_SHUTTING_DOWN", threading.Event())
        shutdown.start()
        self.addCleanup(shutdown.stop)

    def test_status_timer_uses_live_interval_and_keeps_full_brief_unchanged(self):
        bf = briefing.briefing_file(self.repo)
        save_json(bf, {"text": "Old.\n\n### Big picture\nGoal.", "t": 100})
        before = bf.read_bytes()
        live = {"BRIEFING_STATUS_MIN": 15}
        with patch.object(briefing, "read_live_config_values", return_value=live), \
                patch.object(briefing, "resolve_briefing_model", return_value=(MODEL, "", "", [])), \
                patch.object(briefing, "run_readonly_turn", return_value=("Updated.", "", "")) as run, \
                patch.object(briefing.time, "time", return_value=999) as clock:
            self.assertFalse(briefing.status_due(self.repo, 1))
            clock.return_value = 1000
            self.assertTrue(briefing.status_due(self.repo, 1))
            briefing.generate_status(self.repo, trigger="timer", loop_started=1)
            self.assertEqual(bf.read_bytes(), before)
            self.assertIn("# Current status", run.call_args.args[1])
            self.assertNotIn("### Big picture", run.call_args.args[1])
            self.assertFalse(briefing.status_busy(self.repo))
            clock.return_value = 1060
            self.assertFalse(briefing.status_due(self.repo, 1))
            live["BRIEFING_STATUS_MIN"] = 1
            self.assertTrue(briefing.status_due(self.repo, 1))
            live["BRIEFING_STATUS_MIN"] = 0
            self.assertFalse(briefing.status_due(self.repo, 1))
            self.assertEqual(briefing.generate_status(self.repo, trigger="timer", loop_started=1), {})
            run.assert_called_once()
            run.return_value = ("", "", "offline")
            briefing.generate_status(self.repo)
            status = briefing._current_status(self.repo, {"t": 100, "text": "Old."})
            self.assertEqual((status["text"], status["error"]), ("Updated.", "offline"))
            live["BRIEFING_STATUS_MIN"] = 1
            self.assertFalse(briefing.status_due(self.repo, 1))
            self.assertEqual(bf.read_bytes(), before)

    def test_status_before_first_brief_and_late_status(self):
        def writer(*args, **kw):
            self.assertTrue(briefing.status_busy(self.repo))
            self.assertEqual(briefing.generate_status(self.repo), {})  # a concurrent manual refresh
            save_json(briefing.briefing_file(self.repo), {"text": "Full.", "t": time.time() + 1})
            return "Late status.", "", ""

        with patch.object(briefing, "resolve_briefing_model", return_value=(MODEL, "", "", [])), \
                patch.object(briefing, "run_readonly_turn", side_effect=writer) as run:
            briefing.generate_status(self.repo)
            run.assert_called_once()
            self.assertFalse(briefing.status_busy(self.repo))
            self.assertEqual(briefing._current_status(self.repo, None)["text"], "Late status.")
            view = briefing.briefing_view(self.repo)
            self.assertEqual(view["status"], {})
            self.assertEqual(view["brief"]["text"], "Full.")

    def test_status_worker_skips_paused_and_stopping_runs(self):
        with patch.object(self.loop.exiting, "wait", side_effect=[False, False, False, True]), \
                patch.object(self.loop.stop_req, "is_set", side_effect=[True, False, False]), \
                patch.object(self.loop, "st") as state, \
                patch("sloop.loop_slides.status_due", return_value=True), \
                patch("sloop.loop_slides.generate_status") as generate:
            state.get.side_effect = [True, False]
            self.loop.status_worker()
            generate.assert_called_once()
            self.assertEqual(generate.call_args.kwargs["trigger"], "timer")

    def test_standalone_quit_resume_then_cancel(self):
        writing = threading.Event()

        def writer(*args, **kwargs):
            writing.set()
            for _ in range(400):
                if kwargs["is_stopped"]():
                    break
                time.sleep(.01)
            return "", "", "Stopped."

        key = app.H.loop_key(self.repo)
        app.save_projects([{"path": str(self.repo), "added": time.time()}])
        with patch.object(app, "live_info", return_value=None), \
                patch.object(app.H, "resolve_reporter_model", return_value=(MODEL, "", "", [])), \
                patch.object(app.H, "slides_reviewer_model", return_value=(None, "", "")), \
                patch.object(slides, "resolve_reporter_model", return_value=(MODEL, "", "", [])), \
                patch.object(slides, "slides_reviewer_model", return_value=(None, "", "")), \
                patch.object(slides.cfg, "SLIDES_STORY", False), \
                patch.object(briefing, "run_readonly_turn", side_effect=writer):
            self.assertTrue(app.slides_post(self.repo, {"op": "update"})["busy"])
            self.assertTrue(writing.wait(3))
            app.shutdown_background_jobs()
            self.assertNotIn(key, app.SLIDES_RUNS)
            self.assertEqual(slides.resumable_slides_job(self.repo)["stage_done"], "init")
            app.APP_SHUTTING_DOWN.clear()
            writing.clear()
            self.assertEqual(app.resume_interrupted_jobs()["slides"], [str(self.repo)])
            self.assertTrue(writing.wait(3))
            self.assertTrue(app.slides_post(self.repo, {"op": "stop"})["ok"])
            app.shutdown_background_jobs()
            self.assertNotIn(key, app.SLIDES_RUNS)
            self.assertFalse(slides.slides_job_file(self.repo).exists())
            self.assertEqual(self.paths.deck.read_text(), SLIDE)

    def test_loop_reporter_interrupt_does_not_publish_or_retry(self):
        active, interrupted = threading.Event(), threading.Event()
        prompts, keys = [], []
        a = Agent("reporter", "codex", "reporter", None, "test-reporter", self.repo)
        self.loop.st["agents"]["reporter"] = {"name": a.name, "role": "reporter", "kind": a.kind}

        def herdr(group, cmd, name, *args):
            if cmd == "prompt":
                prompts.append(args[0])
                (self.paths.slides / "u001.draft.html").write_text("Unfinished")
                active.set()
                interrupted.wait(4)
            elif cmd == "send-keys":
                keys.append((name, args))
                interrupted.set()
            return {"result": {"agent": {"status": "idle"}}}

        def ask(sock, cmd, args):
            return next(self.loop.handle(cmd, args))

        with patch.object(loop, "herdr", side_effect=herdr), \
                patch.object(self.loop, "ensure_reporter", return_value=a), \
                patch.object(self.loop, "record_on", return_value=True), \
                patch.object(slides.cfg, "SLIDES_STORY", False), \
                patch.object(loop, "slides_reviewer_model", return_value=(None, "", "")), \
                patch.object(app, "live_info", return_value={"sock": "fake"}), patch.object(app, "ask", side_effect=ask):
            self.loop.request_slides("first")
            worker = threading.Thread(target=self.loop.deck_worker, daemon=True)
            worker.start()
            try:
                self.assertTrue(active.wait(3), list(self.loop.events))
                self.loop.request_slides("second")
                self.assertTrue(app.slides_post(self.repo, {"op": "stop"})["ok"])
                for _ in range(200):
                    if not self.loop.deck_busy:
                        break
                    time.sleep(.01)
                self.assertFalse(self.loop.deck_busy)
                self.assertFalse(self.loop.exiting.is_set())
            finally:
                self.loop.exiting.set()
                self.loop.deck_wake.set()
                interrupted.set()
                worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertFalse(self.loop.stop_req.is_set())
        self.assertEqual(keys, [(a.name, ("esc",))])
        self.assertEqual(len(prompts), 1)
        self.assertFalse(self.loop.st["deck_requests"])
        self.assertFalse(self.loop.deck_busy)
        self.assertFalse(self.paths.deck_versions.exists())
        self.assertEqual(self.paths.deck.read_text(), SLIDE)
        self.assertFalse((self.paths.slides / "u001.draft.html").exists())

    def test_cancel_queued_slides_then_publish_new_request(self):
        self.loop.request_slides("waiting for summaries")
        with patch.object(loop, "herdr") as herdr:
            self.loop.cancel_generation("slides")
            herdr.assert_not_called()
        self.assertFalse(self.loop.st["deck_requests"])
        a = Agent("reporter", "codex", "reporter", None, "test-reporter", self.repo)
        self.loop.st["agents"]["reporter"] = {"name": a.name, "role": "reporter", "kind": a.kind}
        updated = SLIDE.replace("Published", "Second version")

        def write_draft(agent, card, make_card, out, *args):
            self.assertIn("u001.draft.html", make_card(False))
            self.assertEqual(self.paths.deck.read_text(), SLIDE)
            (self.paths.slides / "u001.draft.html").write_text(updated)

        with patch.object(self.loop, "ensure_reporter", return_value=a), \
                patch.object(self.loop, "marker_turn", side_effect=write_draft), \
                patch.object(slides.cfg, "SLIDES_STORY", False), \
                patch.object(slides, "lint_repo_deck", return_value={}), \
                patch.object(loop, "slides_reviewer_model", return_value=(None, "", "")):
            self.loop.update_slides([{"reason": "new request"}])
        self.assertEqual(self.paths.deck.read_text().strip(), updated)
        self.assertTrue(self.paths.deck_versions.exists())

    def test_loop_milestones_cancel_silent_workers(self):
        def ask(sock, cmd, args):
            return next(self.loop.handle(cmd, args))

        procs = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"],
                                  start_new_session=True, stdout=subprocess.PIPE) for _ in range(2)]
        try:
            with patch.object(app, "live_info", return_value={"sock": "fake"}), \
                    patch.object(app, "ask", side_effect=ask):
                self.assertTrue(app.plain_post(self.repo, {"op": "stop"})["ok"])
            for proc in procs:
                communicate_generation(proc, 2, self.loop.plain_cancel.is_set)
                self.assertLess(proc.returncode, 0)
            self.assertFalse(self.loop.deck_cancel.is_set())
            self.assertFalse(self.loop.stop_req.is_set())
        finally:
            for proc in procs:
                if proc.poll() is None:
                    proc.kill()
                proc.communicate()

    def test_dataviz_canceled_during_review_keeps_previous_version(self):
        stop = threading.Event()

        def review(*args, **kwargs):
            stop.set()
            return None, "Stopped."

        viz._save_index(self.repo, {"items": [{"id": "fig", "version": 1, "versions": 1, "busy": True}]})
        text = "```viz-html\n<p>Unpublished</p>\n```"
        with patch.object(viz, "viz_reviewer_model", return_value=(MODEL, "", "")), \
                patch.object(viz, "_run_model", return_value=(text, "session", "")), \
                patch.object(viz, "review_viz", side_effect=review):
            result = viz.run_viz_job(self.repo, "fig", "Explain this", MODEL, is_stopped=stop.is_set)
        self.assertTrue(result["stopped"])
        item = viz._load_index(self.repo)["items"][0]
        self.assertFalse(item["busy"])
        self.assertEqual(item["version"], 1)
        self.assertFalse(viz._ver_dir(self.repo, "fig", 2).exists())
