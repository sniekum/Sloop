"""Durable checkpoint reporting. All writes use local stand-ins."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_workflow import _make_loop
from sloop import loop_slides
from sloop.loop import Loop, StopLoop


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = l = _make_loop(Path(tmp.name) / "example")
        self.addCleanup(l.pool.shutdown)
        l.p.record.mkdir(exist_ok=True)
        l.p.objective.write_text("# Objective\nWhich arm wins?\n")
        self.patch("read_live_plain_settings", True)
        self.patch("read_live_briefing_settings", (True, ""))
        self.busy = self.patch("is_plain_busy", False)
        self.busy_brief = self.patch("is_briefing_busy", False)
        self.brief = self.patch("generate_briefing", {"text": "reviewed"})
        self.plain = self.patch("generate_plain", {"ok": True, "written": 1, "sent_back": 0})

    def patch(self, attr, result):
        ctx = patch.object(loop_slides, attr, return_value=result)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def restore(self):
        saved = json.loads(self.loop.p.state.read_text())
        self.loop = Loop(self.loop.p, saved, self.loop.args)
        self.addCleanup(self.loop.pool.shutdown)
        return self.loop

    def queue(self, name="c01"):
        self.loop.request_briefing(name, slides=True)
        return self.loop.st["deck_requests"][-1]

    def test_deferred_or_superseded_round_cannot_release_slides(self):
        l = self.loop
        request = self.queue()
        self.brief.side_effect = [dict(deferred=True), dict(superseded=True), dict(text="ok")]
        for _ in range(2):
            l.refresh_reports()
            self.assertTrue(l.brief_trigger)
            self.assertFalse(l.deck_ready(request))
            self.plain.assert_not_called()
        l.refresh_reports()
        self.assertTrue(l.deck_ready(request))
        self.plain.assert_called_once()
        self.assertTrue(l.reports_pending())
        self.assertEqual(l.take_ready_slides(), [request])
        self.assertFalse(l.reports_pending())

    def test_busy_resume_only_unfinished_plain_stage(self):
        request = self.queue()
        self.busy.return_value = True
        self.loop.refresh_reports()
        self.assertFalse(self.loop.deck_ready(request))
        l = self.restore()
        self.assertFalse(l.deck_ready(request))
        self.assertTrue(l.brief_wake.is_set())
        self.busy.return_value = False
        l.refresh_reports()
        self.brief.assert_called_once()
        self.plain.assert_called_once()
        self.assertTrue(l.deck_ready(request))

    def test_review_advice_can_refresh_during_long_summary_pass(self):
        l = self.loop
        started, finish = threading.Event(), threading.Event()
        req = self.queue()
        def long_pass(*args, **kwargs):
            started.set()
            finish.wait(10)
            return {"ok": True}
        self.plain.side_effect = long_pass
        l.refresh_reports(background=True)
        try:
            self.assertTrue(started.wait(3))
            l.request_advice("new review evidence")
            l.refresh_reports(background=True)
            self.assertTrue(self.brief.call_args.kwargs["focused"])
            self.assertFalse(l.advice_trigger)
            self.assertFalse(l.deck_ready(req))
            l.refresh_reports(background=True)
            self.plain.assert_called_once()
            self.assertEqual(self.brief.call_count, 2)
        finally:
            finish.set()
            l.plain_thread.join(3)
        self.assertTrue(l.deck_ready(req))

    def test_overlapping_checkpoints_wait_for_the_latest(self):
        l = self.loop
        self.queue()
        def overlap(*args, **kwargs):
            self.queue("c02")
            return {"ok": True}
        self.plain.side_effect = overlap
        l.refresh_reports()
        reqs = l.st["deck_requests"]
        self.assertEqual([r["reason"] for r in reqs], ["c02"])
        self.assertFalse(l.deck_ready(reqs[0]))
        l.request_slides("manual", human=True)
        self.assertEqual([r["reason"] for r in l.take_ready_slides()], ["manual"])
        self.assertEqual(len(l.st["deck_requests"]), 1)
        self.plain.side_effect = None
        l.refresh_reports()
        self.assertEqual(self.plain.call_args.kwargs["trigger"], "c02")
        self.assertEqual([r["reason"] for r in l.take_ready_slides()], ["c02"])

    def test_prior_process_and_interrupted_manual_request(self):
        self.loop.st["deck_requests"] = [dict(reason="c1", pid=-1, wait_brief=17)]
        self.loop.st["deck_in_progress"] = [dict(reason="my slides", human=True, request="Add results")]
        self.loop.save()
        l = self.restore()
        self.assertEqual([r["reason"] for r in l.take_ready_slides()], ["my slides"])
        self.assertFalse(l.deck_ready(l.st["deck_requests"][0]))
        l.refresh_reports()
        self.assertEqual([r["reason"] for r in l.take_ready_slides()], ["c1"])
        self.plain.assert_called_once()
        self.brief.assert_not_called()

    def test_cancel_and_failure_release_with_reason_only(self):
        l = self.loop
        for reason in ("canceled", "unavailable"):
            req = self.queue()
            if reason == "canceled":
                l.cancel_generation("plain")
            else:
                self.plain.side_effect = RuntimeError("model unavailable")
            l.refresh_reports()
            self.assertTrue(l.deck_ready(req))
            self.assertIn(reason, l.st["plain_fallback"]["reason"].lower())
            self.assertEqual(l.brief_done_n, 0)
        self.plain.assert_called_once()

    def test_stop_during_plain_preserves_revision(self):
        req = self.queue()
        def interrupt(*args, **kwargs):
            self.loop.exiting.set()
            return {"ok": False, "error": "Stopped."}
        self.plain.side_effect = interrupt
        self.loop.refresh_reports()
        l = self.restore()
        self.assertFalse(l.deck_ready(req))
        self.plain.side_effect = None
        l.refresh_reports()
        self.assertTrue(l.deck_ready(req))
        self.brief.assert_called_once()

    def test_final_checkpoint_drains_before_normal_exit_but_can_stop(self):
        l = self.loop
        l.st.update(phase="done")
        l.request_briefing("final")
        with patch.object(l, "queue_refactor"), patch.object(l, "sync_threads"), \
                patch("sloop.loop.time.sleep", side_effect=[None]) as asleep:
            l.stop_req.set()
            with self.assertRaises(StopLoop):
                l.main_loop()
            self.assertTrue(l.reports_pending())
            l.stop_req.clear()
            asleep.side_effect = lambda delay: l.refresh_reports()
            l.main_loop()
            asleep.assert_called_once()
            self.assertFalse(l.reports_pending())
            self.plain.assert_called_once()

    def test_busy_writer_has_a_bounded_visible_fallback(self):
        l = self.loop
        self.busy_brief.return_value = True
        req = self.queue()
        self.assertFalse(l.deck_ready(req))
        with patch.object(loop_slides.cfg, "SLIDES_PLAIN_WAIT_SEC", 0):
            l.refresh_reports()
            self.assertTrue(l.deck_ready(req))
            self.assertIn("timed out", l.st["plain_fallback"]["reason"])
            self.assertEqual(l.take_ready_slides(), [req])
            self.assertFalse(l.reports_pending())
            self.assertEqual(l.brief_done_n, 0)
