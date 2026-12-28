"""Focused controller and evidence regressions using offline, disposable projects."""
import json
import unittest
from unittest.mock import patch

import test_memory as memory
from sloop.util import read_marker


class Evolution(unittest.TestCase):
    def setUp(self):
        self.fx = memory.SkillTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.loop, self.p = self.fx.loop, self.fx.p

    def test_final_marker(self):
        out = self.p.root / "report"
        for body in ["They said VERDICT: OK", "VERDICT: OK?\n", "VERDICT: OK\nmore",
                     "VERDICT: CHANGES\nVERDICT: OK", "VERDICT: OK: VERDICT: CHANGES",
                     "## MUST FIX\n- Bad baseline\nVERDICT: OK"]:
            out.write_text(body)
            self.assertIsNone(read_marker(out, "VERDICT"), body)
        out.write_text("## MUST FIX\nNone. Resolved.\n1. Explained\n**VERDICT: OK**\n")
        self.assertEqual(read_marker(out, "VERDICT"), ("OK", ""))
        out.write_text("WAIT_FOR: file done\nWAIT_LOG: log\n`STATUS: WAITING`")
        self.assertEqual(read_marker(out, "STATUS"), ("WAITING", ""))

    def test_watchpoint(self):
        loop, out = self.loop, self.p.root / "report"
        oid = loop.add_order(when="loss below target", then="pause")
        with patch.object(loop, "alert") as alert:
            for why in ("not yet", "YES: not met", "YES: maybe", "YES: ready\ncomment", "YES: ready?"):
                out.write_text(f"ORDER_MET: {oid}: {why}\nSTATUS: STEP_DONE")
                loop.scan_orders(out, loop.agent_of("t1", "coder"))
            self.assertFalse(alert.called)
            out.write_text(f"ORDER_MET: {oid}: YES: loss 0.1\nSTATUS: STEP_DONE")
            for _ in range(2):
                loop.scan_orders(out, loop.agent_of("t1", "coder"))
            alert.assert_called_once()
            self.assertTrue(loop.st["paused"])

    def test_scheduled_stop_held_before_housekeeping(self):
        loop = self.loop
        loop.add_order(event="next_checkpoint", then="stop")
        def held(k):
            saved = json.loads(self.p.state.read_text())
            self.assertTrue(saved["paused"] and loop.stop_req.is_set())
            self.assertFalse(saved["orders"][-1]["active"])
            self.assertTrue(loop.hold_needed("t1"))
        loop.storage_hygiene.side_effect = held
        with patch.object(loop, "alert"):
            self.fx.apply(1, [])
        loop.storage_hygiene.assert_called_once()
