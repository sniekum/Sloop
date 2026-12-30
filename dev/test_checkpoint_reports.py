"""Rotation and historical readers share the run, team, checkpoint and exact public report."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import advisor_context, briefing, config as cfg, history
from test_workflow import _make_loop
from test_memory import pack


class CheckpointReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.loop = _make_loop(Path(temp.name).resolve() / "project")
        self.addCleanup(self.loop.pool.shutdown)
        self.p = self.loop.p
        self.run = self.loop.st["run_id"]
        self.loop.st["checkpoints"].append({"id": 209, "teams": {"t1": "ws1"}})
        self.loop.save()
        self.files = {f"checkpoints/c209/{role}.md": f"## For the human\nPublic {role}\n## Record\nPRIVATE"
                      for role in ("review-bugs", "review-science", "planner")}
        self.files["checkpoints/c209/skills-proposal.json"] = "PRIVATE"
        self.files["checkpoints/c209/review-bugs.task.md"] = "PRIVATE"
        self.files["checkpoints/c209/draft/planner.md"] = "PRIVATE"
        self.archive = self.p.archive / "checkpoints-c209-c209.tar.gz"

    def test_rotation_protects_numeric_latest_and_current(self):
        with patch.object(cfg, "KEEP_CHECKPOINTS_LIVE", 3):
            for boundary in (100, 1000):
                for k in range(boundary - 4, boundary + 3):
                    self.p.cp(k).mkdir(parents=True)
                other = self.p.cps / "notes"
                other.mkdir(exist_ok=True)
                link = self.p.cps / "c02"
                if not link.is_symlink():
                    link.symlink_to(other)
                self.loop.st["checkpoint"] = {"id": boundary - 3}
                self.loop.archive_old()
                self.assertTrue(link.is_symlink())
                self.assertTrue(other.is_dir())
                self.assertTrue(self.p.cp(boundary - 3).exists())
                self.assertFalse(self.p.cp(boundary - 2).exists())
                self.assertTrue(all(self.p.cp(k).is_dir() for k in range(boundary, boundary + 3)))

    def test_archive_restores_completed_reports_only(self):
        pack(self.archive, self.files)
        context, sources = briefing._grounding(self.loop.repo)
        advisor = advisor_context.activity_prompt(self.loop.repo, self.loop.st)
        for text in (context, sources, advisor):
            for role in ("review-bugs", "review-science"):
                self.assertIn("Public " + role, text)
            self.assertNotIn("PRIVATE", text)
            self.assertNotIn(".herdr-loop/checkpoints/c209/", text)
        self.assertIn("Public planner", advisor)
        self.assertIn("Public planner", self.loop.brief())
        self.assertIn("archiv", self.loop.brief().lower())
        self.assertFalse(self.p.cp(209).exists())

    def test_rotation_preserves_long_job_reports(self):
        self.loop.team("t1").update(step=2, wait_result={"step": 1})
        for i in range(1, 16):
            self.loop.step_dir("t1", i).mkdir(parents=True)
        with patch.object(cfg, "KEEP_STEPS_LIVE", 3):
            self.loop.archive_old()
        self.assertTrue(self.loop.step_dir("t1", 1).exists())
        self.assertTrue(self.loop.step_dir("t1", 2).exists())
        self.assertFalse(self.loop.step_dir("t1", 3).exists())

    def test_unknown_or_ambiguous_run_and_member(self):
        pack(self.archive, self.files)
        pack(self.p.archive / "checkpoints-c208-c210.tar.gz", {"checkpoints/c209/planner.md":"## For the human\nWrong"})
        self.assertNotIn("Public planner", self.loop.brief())
        self.assertIn("unavailable", self.loop.brief().lower())
        self.p.feed.write_text(json.dumps({"kind":"checkpoint", "run":"old", "id":209}) + "\n")
        self.assertNotIn("Public review", briefing._grounding(self.loop.repo)[0])

    def test_reject_links_wrong_range_and_large_members(self):
        pack(self.archive, {"checkpoints/c209/planner.md":"SYMLINK",
                            "../checkpoints/c209/review-bugs.md":"PRIVATE",
                            "checkpoints/c209/review-science.md":"PRIVATE" * 500})
        pack(self.p.archive / "checkpoints-c205-c206.tar.gz", self.files)
        with patch.object(history, "_MAX_REPORT", 80):
            context = briefing._grounding(self.loop.repo)[0]
            self.assertNotIn("PRIVATE", context)
            self.assertNotIn("Public", context)
            self.assertIn("unavailable", context.lower())

    def test_retired_and_isolated_teams(self):
        self.loop.add_team("t2")
        self.loop.team("t2").update(active=False)
        self.loop.st["checkpoints"][0]["teams"]["t2"] = "ws2"
        self.loop.save()
        pack(self.p.archive / f"team-t2-111--{self.run}.tar.gz",
             {"t2/checkpoints/c209/review-science.md":"## For the human\nTeam 2 result",
              "t3/checkpoints/c209/review-science.md":"PRIVATE"})
        pack(self.p.archive / "team-t2-222--other.tar.gz",
             {"t2/checkpoints/c209/review-science.md":"PRIVATE"})
        pack(self.p.archive / f"team-t2-111--{self.run}/checkpoints-c209-c209.tar.gz",
             {"checkpoints/c209/review-bugs.md":"## For the human\nTeam 2 tests"})
        text = briefing._grounding(self.loop.repo)[0]
        self.assertIn("Team 2 result", text)
        self.assertIn("Team 2 tests", text)
        self.assertNotIn("PRIVATE", text)

    def test_scoped_live_reports_win_and_inflight_stays_private(self):
        pack(self.archive, self.files)
        self.p.cp(209).mkdir(parents=True)
        (self.p.cp(209)/"review-bugs.md").write_text("## For the human\nLive bugs")
        (self.p.cp(209)/"planner.md").write_text("## For the human\nLive planner")
        self.assertIn("Live planner", self.loop.brief())
        context, sources = briefing._grounding(self.loop.repo)
        self.assertIn("checkpoints/c209/review-bugs.md", context)
        self.assertIn("Live bugs", sources)
        self.assertNotIn("Public review-bugs", context)
        self.loop.st["checkpoints"].clear()
        self.loop.st["checkpoint"] = {"id": 209, "stage": "reviews"}
        self.loop.save()
        self.assertNotIn("Public", briefing._grounding(self.loop.repo)[0])
