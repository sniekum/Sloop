"""Conversion is explicit, portable and recoverable without an agent or network."""
from pathlib import Path
from unittest import TestCase, mock
import tempfile
import json

from sloop import conversion, research_plan
from sloop.util import Paths


class Conversion(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        p = self.p = Paths(self.repo)
        p.record.mkdir()
        p.root.mkdir()
        p.objective.write_text("# Objective\nTest\n## Success criteria\n- Reproduce\n## Terms\nOne")
        p.milestones.write_text("## M1: Measure\n- Status: active\n- Done when:\n  - [confirmation] Beat chance\n"
                                "## M2: Previous\n- Status: done\n- Done when: Old test\n")
        p.notebook.write_text("## Human constraints\nDo not spend\n## Research plan\nEarlier\n")
        p.state.write_text(json.dumps(dict(teams={}, checkpoints=[], orders=[
            dict(id="O1", active=True, event="milestone_done", then="pause", milestone="M1")])))
        self.before = conversion._inputs(p)
        self.preview = conversion.preview(self.repo)

    def approve(self):
        self.preview["review"].update(approved=True, strategy="Find a counterexample.",
                                       replace_orders=dict(O1="After a reviewed repeat of the measurement."))

    def test_review(self):
        self.assertTrue(conversion.required(self.p))
        self.assertEqual(conversion._inputs(self.p), self.before)
        with self.assertRaises(ValueError):
            conversion.convert(self.repo, self.preview)
        self.preview["review"]["approved"] = True
        with self.assertRaises(ValueError):
            conversion.convert(self.repo, self.preview)
        self.approve()
        self.p.notebook.write_text("## Human constraints\nNew\n")
        with self.assertRaisesRegex(ValueError, "Stale"):
            conversion.convert(self.repo, self.preview)

    def test_explicit_confirmation_for_an_untagged_held_out_requirement(self):
        self.p.objective.write_text("# Objective\nTest\n")
        self.p.milestones.write_text(self.p.milestones.read_text().replace(
            "  - [confirmation] Beat chance", "  - Check setup\n  - [confirmation] Beat chance\n  - Test once on locked cases"))
        self.preview = conversion.preview(self.repo)
        self.approve()
        self.preview["review"]["criteria"]["M1"] = ["objective", "objective:confirmation", "objective:confirmation"]
        conversion.convert(self.repo, self.preview)
        self.assertEqual(self.p.objective.read_text(),
                         "# Objective\nTest\n\n## Success criteria\n- Check setup (from M1)\n"
                         "- [confirmation] Beat chance (from M1)\n- [confirmation] Test once on locked cases (from M1)\n")
        conversion.convert(self.repo, restore=True)
        self.assertEqual(self.p.objective.read_text(), "# Objective\nTest\n")

    def test_interruption(self):
        self.approve()
        original = conversion.files._publish
        def crash(path, *args):
            if path == self.p.state:
                raise RuntimeError("simulated crash")
            original(path, *args)
        with mock.patch.object(conversion.files, "_publish", side_effect=crash):
            with self.assertRaises(RuntimeError):
                conversion.convert(self.repo, self.preview)
        self.assertTrue(conversion.required(self.p))
        conversion.convert(self.repo, self.preview)
        conversion.convert(self.repo, self.preview)
        self.assertFalse(conversion.required(self.p))
        self.assertEqual(len(self.p.decisions.read_text().splitlines()), 1)
        self.assertIn("[confirmation] Beat chance (from M1)", self.p.objective.read_text())
        self.assertNotIn("Old test", self.p.objective.read_text())
        self.assertEqual(self.before["milestones"], self.p.milestones.read_text())
        self.assertTrue(json.loads(self.p.state.read_text())["paused"])
        self.assertIn("Do not spend", self.p.instructions.read_text())
        self.assertNotIn("## Human constraints", self.p.notebook.read_text())
        conversion.convert(self.repo, restore=True)
        self.assertEqual(conversion._inputs(self.p), self.before)

    def test_changed_dependency_is_not_accounted_for_by_an_unrelated_instruction(self):
        self.p.milestones.write_text(self.p.milestones.read_text().replace(
            "- Status: active", "- Status: active\n- Depends on: M2"))
        self.preview = conversion.preview(self.repo)
        self.approve()
        self.assertTrue(self.preview["review"]["instructions"])
        self.preview["review"]["instructions"] = ["Something else"]
        with self.assertRaisesRegex(ValueError, "dependency"):
            conversion.convert(self.repo, self.preview)

    def test_event_replacement_does_not_also_accept_a_planner_marker(self):
        self.approve()
        self.preview["review"]["replace_orders"]["O1"] = "directive_done"
        conversion.convert(self.repo, self.preview)
        state = json.loads(self.p.state.read_text())
        order = state["orders"][0]
        self.assertEqual(order["event"], "directive_done")
        self.assertFalse(order.get("when"))
        self.assertFalse(conversion.hold(self.p))
        order["event"] = "step_done"
        self.p.state.write_text(json.dumps(state))
        self.assertIn("order-O1", conversion.inventory(self.p)["blocking"])

    def test_private_conversion_review_and_restore(self):
        self.approve()
        conversion.convert(self.repo, self.preview)
        report = conversion.inventory(self.p)
        self.assertIn("order-O1", report["blocking"])
        self.assertNotIn("Do not spend", self.p.decisions.read_text())
        with self.assertRaises(ValueError):
            conversion.reconcile(self.p, report)
        report["resolutions"]["order-O1"] = "Reviewed and replaced with the explicit condition."
        conversion.reconcile(self.p, report)
        self.assertFalse(conversion.hold(self.p))
        (self.p.root / conversion.JOURNAL).rename(self.repo / "backup")
        self.assertTrue(conversion.hold(self.p))
        self.assertIn("local", conversion.inventory(self.p)["blocking"])
        with self.assertRaises(ValueError):
            conversion.reconcile(self.p, report)

    def test_archived_stages_stay_archived_without_a_local_recovery_copy(self):
        from sloop import briefing
        self.approve()
        conversion.convert(self.repo, self.preview)
        self.assertFalse(briefing._briefing_context(self.repo)["milestones"])
        # A different checkout has the versioned decision but no local journal.
        (self.p.root / conversion.JOURNAL).rename(self.repo / "saved-recovery-copy")
        self.assertFalse(conversion.required(self.p))
        self.assertIn("already been converted", " ".join(conversion.preview(self.repo)["blockers"]))

    def test_restore_refuses_later_edits(self):
        self.approve()
        conversion.convert(self.repo, self.preview)
        self.p.objective.write_text("New obligation")
        with self.assertRaises(RuntimeError):
            conversion.convert(self.repo, restore=True)
        self.assertEqual(self.p.objective.read_text(), "New obligation")

    def test_discard_preserves_new_human_text(self):
        research_plan.restore(self.p, "A draft")
        self.p.notebook.write_text(self.p.notebook.read_text().replace("Do not spend", "Stay offline"))
        research_plan.discard(self, dict(previous_strategy="Earlier"))
        self.assertEqual(research_plan.excerpt(self.p), "Earlier")
        self.assertIn("Stay offline", self.p.notebook.read_text())
