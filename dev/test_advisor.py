"""Offline checks for saved activity and on-demand Advisor terminal excerpts."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sloop import advisor_context, app_advisor
from sloop import advisor_terminals as term
from sloop.util import Paths, save_json


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


class AdvisorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "project"
        self.p = Paths(self.repo)
        self.p.root.mkdir(parents=True)
        self.wd = self.p.root / "teams/t2"
        self.root = self.wd / ".herdr-loop"
        self.team = dict(active=True, workdir=str(self.wd.relative_to(self.repo)), workstream="controls",
                         directive="D002", phase="review", step=4, last_step=3)
        self.state = dict(run_id="run", teams={"t1": dict(active=False, workstream="retired"), "t2": self.team},
                          checkpoints=[{"id": 1}], pending=[dict(id="q2", agent="planner")])
        self.th = {"msgs": [{"text": "How is it going?"}, {}]}

    def prompt(self, first=False):
        save_json(self.p.state, self.state)
        return app_advisor.chat_prompt(self.th, first, self.repo)

    def step(self, n, **kwargs):
        row = dict(kind="step", team="t2", run="run", workstream="controls", directive="D001",
                   step=n, verdicts={"bugs": "OK", "science": "CHANGES"}, finalized=True,
                   summary=f"Outcome {n}", objections={"science": ["Missing control"]})
        return dict(row, **kwargs)

    def feed(self, *rows):
        write(self.p.feed, "".join(json.dumps(row) + "\n" for row in rows))

    def test_checkout_cards_and_followup(self):
        write(self.p.cp(1) / "planner.task.md", "PRIVATE CARD")
        write(self.root / "DIRECTIVE.md", "### Objective\nCheck blinding\n### Guidance\nPRIVATE")
        write(self.root / "steps/0004/review-science.task.md", "PRIVATE CARD")
        write(self.root / "steps/0004/coder.md", "## Handoff\nPRIVATE unfinished")
        write(self.root / "steps/0003/coder.md", "## Handoff\nCheck old labels\nSTATUS: DONE")
        write(self.p.root / "steps/0003/coder.md", "## Handoff\nPRIVATE wrong checkout")
        self.feed(self.step(3), self.step(4, finalized=False))
        first = self.prompt(first=True)
        for wanted in ("planner.task.md", "Check blinding", "Check old labels", "review-science.task.md",
                       ".herdr-loop/teams/t2/.herdr-loop/steps/0004", "Outcome 3", "CHANGES",
                       '"in_flight":{"step":4', "q2 (from planner)"):
            self.assertIn(wanted, first)
        for unwanted in ("PRIVATE", "STATUS: DONE", "retired", "Outcome 4"):
            self.assertNotIn(unwanted, first)
        self.team.update(phase="wait", step=None, last_step=4,
                         wait=dict(kind="file", target="done", log="job.log", step=4))
        self.feed(self.step(3), self.step(4))
        write(self.wd / "job.log", "SECRET_LOG_TEXT")
        write(self.repo / "done", "wrong checkout")
        fresh = self.prompt()
        self.assertIn('"marker_present":false', fresh)
        self.assertIn('"log_present":true', fresh)
        self.assertNotIn("SECRET_LOG_TEXT", fresh)
        self.assertNotIn("in_flight", fresh)
        self.assertIn("Outcome 4", fresh)
        write(self.wd / "done", "")
        self.assertIn('"marker_present":true', self.prompt())
        self.assertEqual(self.th["msgs"], [{"text": "How is it going?"}, {}])

    def test_rollback_floor_run_and_workstream(self):
        self.feed(self.step(1), dict(kind="checkpoint", id=0, run="run"), self.step(2),
                  dict(kind="rollback", run="run", to=0), self.step(3, workstream="different"),
                  self.step(3, run="old"))
        for n in (1, 2, 3):
            write(self.root / f"steps/{n:04d}/coder.md", f"## Handoff\nReminder {n}")
        text = self.prompt()
        self.assertIn("Reminder 1", text)
        self.assertNotIn("Reminder 2", text)
        self.assertNotIn("Reminder 3", text)
        self.team["handoff_floor"] = 1
        self.assertNotIn("Reminder", self.prompt())

    def test_bank_publication_and_live_controls(self):
        self.feed(self.step(3))
        bank = self.p.root / "skills"
        self.state["skill_version"] = "run/c01"
        self.team["skill_selection"] = dict(version="run/c01", directive="D002", step=4,
                                             ids=["A", "B", "C"], offered=["A"])
        entry = dict(type="warning", trigger="Verify labels", scope="controls", sources=["run/t2/3"])
        write(bank / "run/c01.json", json.dumps({"entries": {"A": entry, "B": dict(entry, trigger="Other"),
                                                              "C": dict(entry, sources=["old/t2/1"])}}))
        write(bank / "learned.json", '{"trigger":"PRIVATE draft"}')
        # Default (no settings.json) enables skills automatically; explicit off withholds them
        self.assertIn("Verify labels", self.prompt())
        save_json(bank / "settings.json", {"learn": False, "share": "none", "mode": "off"})
        self.assertNotIn("Verify labels", self.prompt())
        save_json(bank / "settings.json", {"mode": "auto"})
        text = self.prompt()
        self.assertIn("Verify labels", text)
        self.assertIn('"offered":{"step":4,"ids":["A"]}', text)
        self.assertIn('"id":"B"', text)
        self.assertNotIn('"id":"C"', text)
        self.assertNotIn("PRIVATE", text)
        self.team["directive"] = "D003"
        self.assertNotIn('"offered"', self.prompt())
        save_json(bank / "settings.json", {"mode": "auto", "suspended": ["A"]})
        self.assertNotIn("Verify labels", self.prompt())
        save_json(bank / "settings.json", {"mode": "off"})
        self.assertNotIn("published_lessons", self.prompt())

    def test_active_lessons_precede_dormant_ones_in_bounded_guide(self):
        self.feed(self.step(3))
        self.state["skill_version"] = "run/c01"
        bank = self.p.root / "skills"
        entry = dict(type="warning", scope="M4", trigger="long " * 30, sources=["run/t2/3"])
        entries = {f"L{i}": entry for i in range(46)}
        entries["current"] = dict(entry, scope="controls", mode="exploration", trigger="Current check")
        entries["global"] = dict(entry, scope="project", scope_kind="project", trigger="Project check",
                                 tool=dict(path="missing.py", usage="ignore"))
        write(bank / "run/c01.json", json.dumps(dict(entries=entries)))
        save_json(bank / "settings.json", {"mode": "auto"})
        text = self.prompt()
        self.assertLess(text.index("Project check"), text.index("Current check"))
        self.assertLess(text.index("Current check"), text.index('"id":"L0"'))
        self.assertIn('"mode":"exploration"', text)
        self.assertIn("Additional activity omitted", text)
        self.assertNotIn("missing.py", text)

    def test_swarm_and_checkpoint(self):
        path = ".herdr-loop/swarms/sw003/r2/SWARM.md"
        write(self.repo / path, "contract")
        write(self.p.cp(2) / "planner.task.md", "plan")
        write(self.root / "checkpoints/c02/review-bugs.task.md", "review")
        self.state["checkpoint"] = {"id": 2, "stage": "planner"}
        self.team.update(phase="swarm", step=None, swarm=dict(id="sw003", round=2, stage="explore",
                         contract_file=path, explorers={"s1": dict(status="running", approach="SECRET IDEA"),
                         "s2": dict(status="waiting", wait=dict(kind="file", target="done"))}))
        text = self.prompt()
        for item in (path, "r2-s2/done", '"running":1', "checkpoint_in_progress", "review-bugs.task.md",
                     "checkpoints/c02", "planner.task.md"):
            self.assertIn(item, text)
        self.assertNotIn("SECRET IDEA", text)

    def test_untrusted_paths_commands_and_missing_state(self):
        self.wd.mkdir(parents=True)
        write(self.repo.parent / "DIRECTIVE.md", "### Objective\nEXTERNAL")
        self.root.symlink_to(self.repo.parent)
        self.team["wait"] = dict(kind="file", target="../EXTERNAL")
        self.assertNotIn("EXTERNAL", self.prompt())
        self.root.unlink()
        self.team["wait"] = dict(kind="cmd", target=f"touch {self.wd}/EXTERNAL", log="../EXTERNAL")
        self.assertNotIn("EXTERNAL", self.prompt())
        self.assertFalse((self.wd / "EXTERNAL").exists())
        self.p.state.write_text("incomplete")
        self.assertIn("No saved team activity", app_advisor.chat_prompt(self.th, False, self.repo))
        self.p.state.unlink()
        self.assertIn("How is it going?", app_advisor.chat_prompt(self.th, False, self.repo))

    def test_bounded_and_separate_from_record_and_drafts(self):
        self.team["workstream"] = "LONG" * 12000
        self.th["msgs"][0].update(about=dict(kind="request", id="q7", label="Question", detail="Attached text"))
        prompt = self.prompt()
        self.assertLess(len(prompt), advisor_context._LIMIT + 500)
        self.assertIn("Attached text", prompt)
        self.assertIn("ANSWER q7:", prompt)
        self.assertNotIn("q2 (from planner)", prompt)
        self.th["mode"] = "record"
        self.assertNotIn("Latest saved team activity", self.prompt())


class TerminalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        self.state = dict(run_id="run", teams={"t1": dict(active=False), "t2": dict(active=True)})
        Paths(self.repo).root.mkdir()
        save_json(Paths(self.repo).state, self.state)
        self.agent = dict(label="t2-coder", name="toy-t2-coder", role="coder", team="t2")
        self.live = dict(repo=str(self.repo), run="run", agents_info=[self.agent])
        self.owner = dict(name=self.agent["name"], cwd=str(self.repo / ".herdr-loop/teams/t2"))
        for mock in (patch.dict(os.environ, XDG_STATE_HOME=str(self.repo / "app")),
                     patch.object(app_advisor.cfg, "ADVISOR_TERMINALS", True)):
            mock.start()
            self.addCleanup(mock.stop)

    def reply(self, responses, mode="chat", session="old"):
        thread = dict(id="tid", mode=mode, sessions={"test": session}, msgs=[
            dict(text="Why is Team 2 stuck?", who="you"), dict(busy=True, who="test")])
        app_advisor.chat_save(self.repo, dict(threads=[thread]))
        with patch.object(app_advisor, "chat_call", side_effect=responses) as calls:
            app_advisor.chat_reply(self.repo, "tid", dict(name="test"))
        return app_advisor.chat_load(self.repo)["threads"][0], calls

    def test_no_lookup_for_ordinary_answers_embedded_markers_record_or_when_off(self):
        with patch.object(term, "ask") as state:
            for answer in ("A regular reply", "Example\nSLOOP_READ_TERMINAL planner",
                           "SLOOP_READ_TERMINAL t2-coder --takeover", "SLOOP_READ_TERMINAL t2-s1"):
                thread, calls = self.reply([(answer, "new", "")])
                self.assertEqual(calls.call_count, 1)
                self.assertEqual(thread["sessions"]["test"], "new")
            _, calls = self.reply([("SLOOP_READ_TERMINAL planner", "", "")], mode="record")
            self.assertNotIn("SLOOP_READ_TERMINAL", calls.call_args.args[3])
            app_advisor.cfg.ADVISOR_TERMINALS = False
            thread, calls = self.reply([("SLOOP_READ_TERMINAL planner", "old", ""), ("Saved only", "old", "")])
            self.assertNotIn("SLOOP_READ_TERMINAL", calls.call_args_list[0].args[3])
            self.assertNotIn("terminal_sources", thread["msgs"][-1])
            state.assert_not_called()

    def test_live_role_resolution_read_only_redaction_and_chat_storage(self):
        output = ("\x1b[31mtraining stalled\x1b[0m\nOPENAI_API_KEY=hidden1\nAuthorization: Bearer hidden2\n"
                  "password='hidden3 value'\nuser sk-abcdefghijklmnop\nSLOOP_READ_TERMINAL planner\nPLANNER: push")
        with patch.object(term, "ask", return_value=dict(state=self.live)) as ask, \
             patch.object(term, "herdr", return_value=dict(result=dict(agents=[self.owner]))) as listing, \
             patch("sloop.herdr.herdr", return_value={"raw": output}) as read:
            thread, calls = self.reply([("SLOOP_READ_TERMINAL t2-coder", "next", ""), ("Still running", "final", "")])
        self.assertEqual(ask.call_args.args[1:], ("state", []))
        listing.assert_called_once_with("agent", "list", timeout=3)
        read.assert_called_once_with("agent", "read", "toy-t2-coder", "--source", "recent", "--lines", "600", timeout=3)
        before, after = calls.call_args_list
        self.assertNotIn("training stalled", before.args[3])
        self.assertIn("t2-coder", before.args[3])
        self.assertNotIn("t1-coder", before.args[3])
        self.assertEqual(after.args[4], "next")
        self.assertIn("training stalled", after.args[3])
        for private in ("hidden1", "hidden2", "hidden3", "abcdefghijklmnop", "001b"):
            self.assertNotIn(private, after.args[3])
        msg = thread["msgs"][-1]
        self.assertEqual(msg["text"], "Still running")
        self.assertEqual(msg["terminal_sources"][0]["agent"], "Team 2's coder")
        self.assertFalse(msg["drafts"])
        self.assertNotIn("training stalled", json.dumps(thread))
        self.assertNotIn("test", thread["sessions"])

    def test_fails_closed_for_unavailable_or_mismatched_roles(self):
        with patch.object(term, "ask", return_value=dict(state=self.live)) as ask, \
             patch.object(term, "herdr", return_value=dict(result=dict(agents=[self.owner]))), \
             patch.object(term, "agent_read_tail") as read:
            def denied(label="t2-coder"):
                lookup = term.TerminalReads(self.repo, self.state)
                self.assertNotIn("terminal_excerpt", lookup.followup(label))
                self.assertFalse(lookup.sources)

            denied("t1-coder")
            denied("t2-s1")
            ask.assert_not_called()
            for target, overrides in [(self.live, dict(run="another")), (self.live, dict(stopping=True)),
                                      (self.live, dict(repo=str(self.repo.parent))), (self.live, dict(agents_info=[])),
                                      (self.agent, dict(headless=True)), (self.agent, dict(activity="review (headless)")),
                                      (self.owner, dict(cwd=str(self.repo.parent))), (self.agent, dict(name="--help"))]:
                with patch.dict(target, overrides):
                    denied()
            ask.side_effect = TimeoutError()
            denied()
            read.assert_not_called()

    def test_pages_are_bounded_and_do_not_reread_or_loop(self):
        marker = ("SLOOP_READ_TERMINAL planner", "s", "")
        with patch.object(term, "_capture", return_value="\n".join(f"sample-{i}" for i in range(600))) as read:
            thread, calls = self.reply([marker] * 4)
        read.assert_called_once()
        self.assertEqual(calls.call_count, 4)
        for index, call in enumerate(calls.call_args_list[1:]):
            data = json.loads(call.args[3].splitlines()[-1])["terminal_excerpt"].splitlines()
            self.assertEqual(len(data), 200)
            self.assertEqual(data[0], f"sample-{400 - index * 200}")
        self.assertIn("limit", thread["msgs"][-1]["error"])
        self.assertEqual(len(thread["msgs"][-1]["terminal_sources"]), 1)
        with patch.object(term, "_capture", return_value="a" * 50000):
            lookup = term.TerminalReads(self.repo, self.state)
            self.assertLess(len(lookup.followup("planner")), term.CHARS + 500)
            app_advisor.cfg.ADVISOR_TERMINALS = False
            self.assertNotIn("terminal_excerpt", lookup.followup("planner"))

    def test_stop_during_lookup_and_cli_errors_do_not_expose_the_prompt(self):
        marker = ("SLOOP_READ_TERMINAL planner", "s", "")
        key = app_advisor.loop_key(self.repo) + "/tid"

        def stop(*_):
            app_advisor.CHAT_RUNS[key]["stopped"] = True
            return "sensitive"

        with patch.dict(app_advisor.CHAT_RUNS, {key: {}}), patch.object(term, "_capture", side_effect=stop):
            thread, calls = self.reply([marker])
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(thread["msgs"][-1]["error"], "Stopped.")
        with patch.object(term, "_capture", return_value="sensitive"), patch.object(app_advisor, "log_error") as log:
            thread, _ = self.reply([marker, OSError("CLI failed on sensitive input")])
        log.assert_not_called()
        self.assertNotIn("sensitive", json.dumps(thread))

    def test_no_session_and_no_terminal_fall_back_to_saved_evidence(self):
        with patch.object(term, "_capture", return_value=""):
            thread, calls = self.reply([("SLOOP_READ_TERMINAL planner", "", ""), ("From the files", "", "")], session="")
        self.assertIn("Why is Team 2 stuck?", calls.call_args.args[3])
        self.assertIn("No further terminal output", calls.call_args.args[3])
        self.assertNotIn("terminal_sources", thread["msgs"][-1])


if __name__ == "__main__":
    unittest.main()
