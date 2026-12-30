"""Exercise retirement across the same app, checkpoint and CLI entry points as a real run."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_workflow import _make_loop
from sloop import cli, config as cfg, storage
from sloop.gitops import git


class RetirementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.loop = _make_loop(Path(temp.name).resolve() / "project", 2)
        self.addCleanup(self.loop.pool.shutdown)
        self.repo = self.loop.repo
        self.p = self.loop.p
        self.t = self.loop.team("t2")
        self.wd = self.loop.team_dir("t2")
        self.t["active"] = False
        self.loop.save()

    def retire(self, force=False):
        return storage.cleanup_retired_teams(self.repo, active_teams=set(), force_dirty=force)

    def make(self):
        self.loop.ensure_clone("t2")
        self.loop.save()

    def test_ignored_and_tiny_results_survive(self):
        (self.repo / ".gitignore").write_text("runs/\n")
        git(self.repo, "add", ".gitignore")
        git(self.repo, "commit", "-qm", "Ignore outputs")
        self.make()
        for name in ("tiny.csv", "runs/scores.csv", "runs/__pycache__/evidence.csv", cfg.LOOP+"/secret.txt"):
            artifact = self.wd / name
            artifact.parent.mkdir(exist_ok=True, parents=True)
            artifact.write_text("score\n0.7\n")
            self.assertFalse(self.retire()["removed"])
            self.assertTrue(artifact.exists())
            artifact.unlink()
        (self.wd / "runs/__pycache__/a.pyc").write_bytes(b"temp")
        (self.wd / ".DS_Store").touch()
        self.assertEqual(self.retire()["removed"], ["t2"])

    def test_live_state_overrides_stale_app_selection(self):
        self.make()
        for key in ("active", "wait", "step", "swarm", "wait_result"):
            self.t[key] = True
            self.loop.save()
            self.assertFalse(self.retire(True)["removed"], key)
            self.t[key] = None
        self.loop.st["research_sessions"] = {"parked": True}
        self.loop.save()
        self.assertFalse(self.retire(True)["removed"])

    def test_run_data_inside_a_report_folder_is_not_a_report(self):
        self.make()
        folder = self.wd / cfg.LOOP / "steps" / "0001"
        folder.mkdir(parents=True)
        (folder / "coder.md").write_text("See measurements.json")
        data = folder / "measurements.json"
        data.write_text('{"unique": 0.75}')
        self.assertFalse(self.retire()["removed"])
        self.assertTrue(data.exists())
        self.assertFalse(list(self.p.archive.glob("team-t2-*")))

    def test_only_the_reviewed_files_can_be_discarded(self):
        self.make()
        path = self.wd / "out.csv"
        path.write_text("first")
        def selection():
            item, = storage.inspect_retired_teams(self.repo)
            self.assertIn("out.csv", item["reason"])
            return [dict(action="retired_teams_all", approved={"t2": item["signature"]})]
        stale = selection()
        path.write_text("later")
        storage.storage_clean_many(self.repo, stale)
        self.assertTrue(path.is_file())
        current = selection()
        self.loop.team("t1")["integrate"] = ["t2"]
        self.loop.save()
        storage.storage_clean_many(self.repo, current, active_teams=set())
        self.assertTrue(path.is_file())
        self.loop.team("t1")["integrate"] = []
        self.loop.save()
        storage.storage_clean_many(self.repo, selection())
        self.assertFalse(self.wd.exists())

    def test_registry_must_be_verified_and_links_are_not_followed(self):
        with patch.object(cfg, "SHARE_INTO_TEAMS", ["models"]):
            (self.repo / "models").mkdir()
            original = self.repo / "models" / "only.bin"
            original.write_bytes(b"important")
            self.make()
            self.assertTrue((self.wd / "models").is_symlink())
            src = self.wd / cfg.RESULTS_FILE
            src.write_text(json.dumps(dict(id="R", metrics={"score": 1})) + "\n")
            self.p.results.write_text('{"id":"R","metrics":{"score":0}}\n')
            self.assertFalse(self.retire()["removed"])
            self.p.results.write_text('{"metrics":{"score":1},"id":"R"}\n')
            self.assertEqual(self.retire()["removed"], ["t2"])
            self.assertEqual(original.read_bytes(), b"important")

    def test_live_commit_arriving_between_checks_and_reassignment(self):
        self.make()
        orig = storage._archive_team_metadata
        def delayed(*args):
            orig(*args)
            self.t.update(active=True)
            self.loop.save()
        with patch.object(storage, "_archive_team_metadata", delayed):
            self.assertFalse(self.retire()["removed"])
        (self.wd/"app.py").write_text("stopped with changes")
        self.loop.ensure_clone("t2")  # ordinary stop and resume
        self.t.update(active=False)
        self.loop.save()
        with self.assertRaisesRegex(RuntimeError, "Uncommitted"):
            self.loop.ensure_clone("t2")
        self.assertEqual((self.wd/"app.py").read_text(), "stopped with changes")
        self.assertFalse(self.retire(True)["removed"])

    def test_plain_folders_and_symlinks_are_not_checkouts(self):
        self.wd.mkdir(parents=True)
        (self.wd / "results").write_text("unique")
        self.assertFalse(self.retire(True)["removed"])
        with self.assertRaises(RuntimeError):
            self.loop.ensure_clone("t2")
        original = self.wd.rename(self.wd.parent/"important")
        self.wd.symlink_to(original)
        self.assertFalse(self.retire(True)["removed"])
        self.assertTrue((original / "results").is_file())

    def test_registration_and_git_errors_veto_deletion(self):
        self.make()
        with patch("sloop.storage.git", side_effect=RuntimeError("Git refused removal")):
            self.assertFalse(self.retire()["removed"])
        self.assertTrue((self.wd/".git").is_file())
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("git", 2)):
            self.assertFalse(self.retire()["removed"])

    def test_changed_checkout_while_archiving_is_kept(self):
        self.make()
        orig = storage._archive_team_metadata
        def delayed(*args):
            orig(*args)
            (self.wd / "new.csv").write_text("late")
        with patch.object(storage, "_archive_team_metadata", delayed):
            self.assertEqual(self.retire()["removed"], [])
        self.assertEqual((self.wd/"new.csv").read_text(), "late")

    def test_clone_requires_integrated_head(self):
        git(self.repo, "clone", "--quiet", str(self.repo), str(self.wd))
        git(self.wd, "checkout", "-qb", self.t["branch"])
        git(self.wd, "config", "user.name", "test")
        git(self.wd, "config", "user.email", "t@example.invalid")
        (self.wd / "app.py").write_text("unique\n")
        git(self.wd, "commit", "-qam", "Local")
        self.assertFalse(self.retire()["removed"])
        git(self.repo, "fetch", "-q", str(self.wd), "HEAD")
        git(self.repo, "merge", "--ff-only", "FETCH_HEAD")
        self.assertEqual(self.retire()["removed"], ["t2"])

    def test_one_blocked_slot_does_not_overwrite_the_previous_run(self):
        self.make()
        artifact = self.wd / "results.csv"
        artifact.write_text("previous run")
        git(self.wd, "branch", "-m", "loop/previous-t2")
        self.loop.st["checkpoint"] = {"id": 1, "stage": "apply", "reason": "scheduled", "plan_value": "CONTINUE"}
        self.p.plan.write_text("## Workstream: one\n### Objective\nFirst\n## Workstream: two\n### Objective\nSecond\n")
        self.p.cp(1).mkdir(parents=True)
        with patch.multiple(self.loop, ensure_team_agents=lambda *a: None, max_teams=lambda: 2,
                            request_briefing=lambda *a, **kw: None), patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False):
            self.loop.cp_apply(1)
        self.assertEqual(self.loop.active_teams(), ["t1"])
        self.assertIn("t2", self.loop.st["checkout_blocks"])
        self.assertEqual(artifact.read_text(), "previous run")
        self.assertFalse((self.wd/cfg.LOOP/"DIRECTIVE.md").exists())

    def test_lock_survives_rotation(self):
        from sloop.team_checkout import checkout_lock
        with checkout_lock(self.repo) as lock:
            before = os.fstat(lock.fileno()).st_ino
            cli.archive_previous(self.p)
            self.assertEqual(before, os.stat(lock.name).st_ino)
            with open(lock.name, 'a') as peer:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(peer, fcntl.LOCK_EX | fcntl.LOCK_NB)
