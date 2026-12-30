"""The original observation, the central registry, the reviewers and Feed must agree."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import config as cfg, record, storage
from sloop.gitops import git
from sloop.util import jsonl_dicts
from test_workflow import _make_loop


def line(rid, step, team="t2", **kw):
    return json.dumps(dict(id=rid, team=team, step=step, **kw)) + "\n"


class CollectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.loop = loop = _make_loop(Path(temp.name).resolve() / "project", 2, every=20)
        self.addCleanup(loop.pool.shutdown)
        self.p, self.t = loop.p, loop.team("t2")
        self.src = loop.team_dir("t2") / cfg.RESULTS_FILE
        for item in (patch.object(loop, "check_disk_guard", return_value=False),
                     patch.object(loop, "parallel", return_value=[("OK", "", False)] * 2),
                     patch.object(loop, "ensure_team_agents"), patch.object(loop, "request_briefing"),
                     patch.object(loop, "request_advice"), patch.object(loop, "max_teams", return_value=2),
                     patch.object(cfg, "SLIDES_AFTER_CHECKPOINT", False)):
            item.start()
            self.addCleanup(item.stop)

    def checkpoint(self, n, two):
        self.p.cp(n).mkdir(parents=True, exist_ok=True)
        self.loop.st["checkpoint"] = dict(id=n, stage="apply", reason="scheduled", plan_value="CONTINUE")
        self.p.plan.write_text("## Workstream: ws1\n### Objective\nOne\n" +
                               ("## Workstream: ws2\n### Objective\nTwo\n" if two else ""))
        self.loop.cp_apply(n)

    def coder(self, fn, tid="t2"):
        def agent(a, card, make, out, *args, **kwargs):
            card.parent.mkdir(parents=True, exist_ok=True)
            card.write_text(make(False))
            fn(card, self.loop.team(tid)["step"])
            out.write_text("## For the human\nFinished\nSTATUS: STEP_DONE\n")
            return "STEP_DONE", "", False
        with patch.object(self.loop, "marker_turn", side_effect=agent):
            self.loop.phase_coder(tid)

    def results(self):
        return [r["id"] for r in jsonl_dicts(self.p.results)]

    def verified(self, tid="t2"):
        step = self.loop.team(tid)["step"]
        return self.loop.step_feed(tid, step, dict(bugs="OK", science="OK"))["results"]

    def test_return_twice(self):
        self.checkpoint(1, True)
        for n, names in enumerate(("AB", "C", "DE")):
            self.t["results_offset"] = 47
            self.coder(lambda card, step: self.src.write_text("".join(line(s, step) for s in names)))
            self.assertEqual(self.verified(), list(names))
            self.loop.phase_review("t2")
            self.assertEqual(jsonl_dicts(self.p.feed)[-1]["results"], list(names))
            self.checkpoint(n * 2 + 2, False)
            self.assertFalse(self.loop.team_dir("t2").exists())
            if n < 2:
                self.checkpoint(n * 2 + 3, True)
        self.assertEqual(self.results(), list("ABCDE"))

    def test_digest_detects_longer_replacement(self):
        self.loop.ensure_clone("t2")
        old = line("old", 100, run="other", mode="confirmation")
        self.src.write_text(old)
        self.p.results.write_text(old)
        self.coder(lambda card, step: self.src.write_text(line("new", step, notes="long" * 500) + old))
        self.assertEqual(self.results(), ["old", "new"])
        self.assertEqual(self.verified(), ["new"])
        self.assertEqual(jsonl_dicts(self.src)[1], json.loads(old))
        self.assertIn("new", self.loop.review_card("t2", "science", 1, False))

    def test_legacy_wait_no_digest_and_run_collision(self):
        self.loop.ensure_clone("t2")
        self.t.update(step=6, launch_step=4, step_mode="exploration", results_mark=12, results_offset=28)
        self.p.results.write_text(line("a", 4, run="other", metrics={"v": 1}))
        self.src.write_text(line("a", 4, metrics={"v": 2}) + line("b", 6))
        for _ in range(2):
            self.loop.collect_results("t2")
        self.assertEqual(self.results(), ["a", "a", "b"])
        self.assertEqual(self.verified(), ["b"])
        self.assertIn("a", self.t["result_batch"]["conflicts"])
        self.assertEqual(jsonl_dicts(self.p.results)[1]["mode"], "exploration")
        self.assertEqual(jsonl_dicts(self.p.results)[1]["run"], self.loop.st["run_id"])

    def test_legacy_wait_does_not_restamp_the_launch_report(self):
        self.loop.ensure_clone("t2")
        self.t.update(step=6, launch_step=4, step_mode="exploration", results_mark=1)
        old = line("launch", 4, run=self.loop.st["run_id"], mode="exploration", directive_kind="test")
        self.p.results.write_text(old)
        self.src.write_text(old + line("finished", 4))
        self.loop.feed_add(dict(kind="step", step=4, team="t2", finalized=True, results=["launch"],
                                verdicts=dict(bugs="OK", science="OK"), status="WAITING"))
        for _ in range(2):
            self.loop.collect_results("t2")
        self.assertEqual(self.results(), ["launch", "finished"])
        self.assertEqual(self.verified(), ["finished"])
        self.assertTrue(self.src.read_text().startswith(old))

    def test_appending_to_an_unterminated_line_respects_the_pinned_bytes(self):
        self.loop.ensure_clone("t2")
        old = line("first", 0).rstrip()
        self.src.write_text(old)
        self.p.results.write_text(old)
        def append(card, step):
            with self.src.open("a") as f:
                f.write(line("next", step))
        self.coder(append)
        self.assertTrue(self.src.read_text().startswith(old + "\n"))
        self.assertTrue(self.p.results.read_text().startswith(old + "\n"))
        self.assertEqual(self.results(), ["first", "next"])
        self.assertEqual(self.verified(), ["next"])

    def test_partial_old_line_cannot_swallow_a_new_result(self):
        self.loop.ensure_clone("t2")
        self.src.write_text('{"id":')
        def append(card, step):
            with self.src.open("a") as f:
                f.write(line("next", step))
        with self.assertRaisesRegex(RuntimeError, "line 1"):
            self.coder(append)
        self.assertTrue(self.src.read_text().startswith('{"id":{'))
        self.assertTrue(self.t["pending_collection"])
        self.assertEqual(self.results(), [])

    def test_same_id_different_observation_and_wrong_owner(self):
        self.loop.ensure_clone("t2")
        self.coder(lambda card, n: self.src.write_text(line("a", n, metrics={"v": 1}) +
                   line("a", n, metrics={"v": 2}) + line("wrong", n, "t1") + line("b", n) * 2))
        self.loop.collect_results("t2")
        self.assertEqual(self.verified(), ["b"])
        self.assertEqual(self.results(), ["a", "a", "wrong", "b"])
        self.assertEqual(jsonl_dicts(self.src)[2]["team"], "t1")
        for row in record.experiments_view(self.loop.repo):
            if row["id"] != "b":
                self.assertFalse(row["eligible"])
                self.assertEqual(row["evidence_status"], "ambiguous")
        event = self.loop.step_feed("t2", self.t["step"], {})
        self.assertEqual(set(event["result_conflicts"]), {"a", "wrong"})

    def test_resuming_partial_input_never_repeats_the_turn(self):
        self.loop.ensure_clone("t2")
        with self.assertRaisesRegex(RuntimeError, "line 2"):
            self.coder(lambda card, n: self.src.write_text(line("good", n) + '{"id":"partial"'))
        self.assertTrue(self.t["pending_collection"])
        self.assertEqual(self.verified(), [])
        self.t["active"] = False
        self.loop.save()
        self.assertFalse(storage.cleanup_retired_teams(self.loop.repo)["removed"])
        self.t["active"] = True
        self.src.write_text(line("good", 1) + line("partial", 1))
        with patch.object(self.loop, "marker_turn", side_effect=AssertionError("Reran the experiment")):
            self.loop.phase_coder("t2")
        self.assertEqual(self.verified(), ["good", "partial"])
        self.assertEqual(self.t["phase"], "review")

    def test_resume_after_appending_before_saving(self):
        self.loop.ensure_clone("t2")
        real = self.loop.save
        def interrupted():
            if self.p.results.exists() and self.p.results.stat().st_size > 0:
                raise OSError("interrupted")
            real()
        with patch.object(self.loop, "save", side_effect=interrupted), self.assertRaises(OSError):
            self.coder(lambda _, n: self.src.write_text(line("kept", n)))
        self.loop.st = json.loads(self.p.state.read_text())
        with patch.object(self.loop, "marker_turn", side_effect=AssertionError("Reran the experiment")):
            self.loop.phase_coder("t2")
        self.assertEqual(self.results(), ["kept"])
        self.assertEqual(self.verified(), ["kept"])

    def test_lead_stages_locally_while_peer_appends(self):
        self.p.results.write_text(line("earlier", 5, "t1", mode="confirmation"))
        path = self.loop.step_dir("t1", 1) / "results.jsonl"
        def produce(card, n):
            self.assertIn(str(path.relative_to(self.loop.repo)), card.read_text())
            path.write_text(line("lead", n, "t1"))
            with self.p.results.open("a") as f:
                f.write(line("peer", n, "t2"))
        inode = self.p.results.stat().st_ino
        self.coder(produce, "t1")
        self.assertEqual(self.p.results.stat().st_ino, inode)
        self.assertEqual(self.results(), ["earlier", "peer", "lead"])
        self.assertEqual(self.verified("t1"), ["lead"])

    def test_legacy_lead_does_not_drop_concurrent_append(self):
        self.loop.team("t1").update(step=1, step_mode="exploration", results_mark=0)
        self.p.results.write_text(line("first", 1, "t1"))
        replace = Path.replace
        def overlap(path, dest):
            if dest == self.p.results:
                with self.p.results.open("a") as f:
                    f.write(line("peer", 5, "t2"))
            return replace(path, dest)
        with patch.object(Path, "replace", overlap):
            self.loop.collect_results("t1")
        self.assertEqual(self.results(), ["first", "peer"])
        self.assertEqual(self.verified("t1"), ["first"])

    def test_explorer_retry_and_collision(self):
        wd = self.loop.repo / "sw"
        path = wd / cfg.RESULTS_FILE
        path.parent.mkdir(parents=True)
        path.write_text(line("X", 1))
        for slot in ("p", "p", "q"):
            self.loop._collect_explorer_results("t2", dict(id="sw1", round=2), slot, wd, 0)
        self.loop._collect_explorer_results("t1", dict(id="sw1", round=2), "p", wd, 0)
        self.loop._collect_explorer_results("t2", dict(id="sw1", round=3), "p", wd, 0)
        self.assertEqual(len(set(self.results())), 4)
        for r in record.experiments_view(self.loop.repo):
            self.assertRegex(r["id"], r"^[a-zA-Z0-9_-]+$")
            self.assertEqual((r["original_id"], r["evidence_status"]), ("X", "current"))
        path.write_text(json.dumps(dict(id="X", metrics=dict(score=2))) + "\n")
        self.loop._collect_explorer_results("t2", dict(id="sw1", round=2), "p", wd, 0)
        self.assertEqual(sum(r["evidence_status"] == "ambiguous" for r in record.experiments_view(self.loop.repo)), 2)

    def test_local_explorer_reference(self):
        wd = self.loop.repo / "sw"
        path = wd / cfg.RESULTS_FILE
        path.parent.mkdir(parents=True)
        path.write_text('{"id":"x?/1"}\n{"id":"revised", "corrects_id":"x?/1"}\n')
        rows = self.loop._collect_explorer_results("t2", dict(id="sw1", round=2), "p", wd, 0)
        self.assertEqual(rows[1]["corrects_id"], rows[0]["id"])
        self.assertRegex(rows[0]["id"], r"^[a-zA-Z0-9_-]+$")

    def test_fallback_clone_and_isolated_lead(self):
        for tid in ("t1", "t2"):
            team = self.loop.team(tid)
            team.update(workdir=f"{cfg.LOOP}/teams/{tid}", branch=f"loop/{self.loop.st['run_id']}-{tid}",
                        results_offset=400)
            if tid == "t2":
                wd = self.loop.team_dir(tid)
                git(self.loop.repo, "clone", "-q", str(self.loop.repo), str(wd))
                git(wd, "checkout", "-qb", team["branch"])
            self.loop.rebuild_agents()
            self.loop.ensure_clone(tid)
            path = self.loop.team_dir(tid) / cfg.RESULTS_FILE
            self.coder(lambda card, n: path.write_text(line(tid, n, tid)), tid)
            self.assertEqual(self.verified(tid), [tid])
            team.update(step=None, active=False)
        self.loop.save()
        self.assertEqual(self.results(), ["t1", "t2"])
        self.assertEqual(storage.cleanup_retired_teams(self.loop.repo)["removed"], ["t1", "t2"])

    def test_failed_write_cannot_disappear_into_an_empty_step(self):
        self.loop.ensure_clone("t2")
        with patch("sloop.collection.publish", side_effect=OSError("full")), self.assertRaises(OSError):
            self.coder(lambda card, n: self.src.write_text(line("x", n)))
        original = self.src.read_bytes()
        self.src.unlink()
        with patch.object(self.loop, "marker_turn", side_effect=AssertionError("Reran the experiment")):
            with self.assertRaisesRegex(RuntimeError, "changed during collection"):
                self.loop.phase_coder("t2")
            self.src.write_bytes(original)
            self.loop.phase_coder("t2")
        self.assertEqual(self.results(), ["x"])

    def test_review_resume_reconciles_old_cursor(self):
        self.loop.ensure_clone("t2")
        self.t.update(phase="review", step=2, results_mark=0, step_mode="exploration", results_offset=90)
        self.src.write_text(line("rescued", 2))
        self.loop.phase_review("t2")
        self.assertEqual(self.results(), ["rescued"])
        self.assertEqual(jsonl_dicts(self.p.feed)[-1]["results"], ["rescued"])

    def test_partial_central_line_and_empty_build(self):
        self.loop.ensure_clone("t2")
        self.p.results.write_bytes(b'{"id":')
        with self.assertRaisesRegex(RuntimeError, "line 1"):
            self.coder(lambda _, n: self.src.write_text(line("x", n)))
        self.assertEqual(self.p.results.read_bytes(), b'{"id":')
        self.p.results.write_text(line("other", 1, "t1"))
        self.loop.phase_coder("t2")
        self.assertEqual(self.results(), ["other", "x"])
        self.coder(lambda *_: None, "t1")
        self.assertEqual(self.verified("t1"), [])
        self.assertEqual(self.loop.team("t1")["phase"], "review")

    def test_read_only_inventory(self):
        from sloop.result_audit import audit
        self.p.feed.write_text(json.dumps(dict(team="t2", run="r", step=17, kind="step",
                                               results=["missing", "repeat", "late"], launch_step=15)) + "\n")
        self.p.results.write_text(line("repeat", 17)*2 + line("late", 15) + "incomplete")
        self.p.record.mkdir(exist_ok=True)
        self.p.claims.write_text(json.dumps(dict(id="claim", evidence=[dict(kind="result", ref="missing")])))
        self.p.archive.mkdir()
        (self.p.archive / "team-t2-123--r.tar.gz").touch()
        def files():
            return {p: p.stat().st_mtime_ns for p in self.p.root.rglob("*")}
        before = files()
        report = audit(self.loop.repo)
        self.assertEqual(files(), before)
        self.assertEqual([r["id"] for r in report["discrepancies"]], ["missing", "repeat"])
        self.assertEqual(report["discrepancies"][0]["claims"], ["claim"])
        self.assertEqual(report["unreadable"], ["results.jsonl line 4"])
        self.assertTrue(report["discrepancies"][0]["possible_sources"])

    def test_inventory_checks_explorer_origin_against_completed_swarm(self):
        from sloop.result_audit import audit
        self.p.feed.write_text(json.dumps(dict(kind="swarm", run="r", team="t2", swarm_id="s1", round=2,
            decision="PROMOTE", results=["verified", "missing", "other-round", "other-team", "ordinary"])))
        def explorer(rid, team="t2", rnd=2):
            return line(rid, 4, team, run="r", swarm="s1", swarm_round=rnd, swarm_slot="a")
        self.p.results.write_text(explorer("verified") + explorer("other-round", rnd=1)
                                  + explorer("other-team", "t1") + line("ordinary", 4))
        review = self.p.root / "swarms" / "s1" / "r2" / "compare.md"
        review.parent.mkdir(parents=True)
        review.write_text("The completed comparison")
        report = audit(self.loop.repo)
        self.assertEqual(report["feed_ids"], 5)
        self.assertEqual([r["id"] for r in report["discrepancies"]],
                         ["missing", "ordinary", "other-round", "other-team"])
        missing = report["discrepancies"][0]
        self.assertEqual(missing["possible_sources"], [str(review.relative_to(self.loop.repo))])
        self.assertEqual(missing["feed"][0]["swarm_id"], "s1")
