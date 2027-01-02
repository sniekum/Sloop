"""Offline strategic decision tests with synthetic, time-bounded evidence and stand-in writers."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_workflow import _make_loop
from sloop import briefing, plan_critic, slides_story, strategy
from sloop.prompts import load_rules
from sloop.util import save_json

MODEL = dict(name="independent", kind="codex", ok=True)
ADVICE = """### Strategic assessment
Test the search itself on a [known case](#M1).

A hand-built model failed. If the control fails, fix the test first.
PLANNER: Try the control on exposed examples.
"""
FULL = "The control failed.\n\n### Big picture\nWe want to automate discovery.\n\n" + ADVICE


class StrategyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.loop = loop = _make_loop(Path(tmp.name) / "project")
        self.addCleanup(loop.pool.shutdown)
        self.p = p = loop.p
        p.record.mkdir(exist_ok=True)
        p.objective.write_text("# Goal\n## The question\nCan a search agent discover how an answer changes?\n"
                               "## Background\n" + "Old method. " * 600 +
                               "\n## What success looks like\nPredict the intermediate cause under interventions.\n"
                               "See [decision](../docs/decisions/0054.md).\n## Out of scope\nNo untouched examples.")
        (p.repo / "docs/decisions").mkdir(parents=True)
        (p.repo / "docs/decisions/0054.md").write_text("## Decision\nRequire a broken-link comparison.")
        p.milestones.write_text("## M1: Autonomous discovery\n- Status: active\n"
                                "- Done when:\n  - Apparatus ready\n  - Search tested\n")
        p.capabilities.write_text("## C1: Discovery\n- Status: active\n- Success bar: Search tested\n")
        save_json(p.progress, {"M1": {"checks": {"Apparatus ready": {"state": "met"}}}})
        p.notebook.write_text("## Human constraints\nRespect the compute budget.\n")
        p.steering.write_text('{"prompt":"private direction"}\n')
        p.decisions.write_text('{"category":"ops","answer":"internal request"}\n')
        self.run_id = loop.st["run_id"]
        self.emit(kind="step", step=660, team="t1", directive="D206", status="DIRECTIVE_DONE",
                  summary="Three guided models failed. No autonomous search yet.", finalized=True,
                  verdicts={"science": "OK", "bugs": "OK"})
        self.emit(kind="checkpoint", id=206, plan="CHECK_IN", digest="We could try another manual fit.",
                  assessments={"t1.science": "STUCK", "t1.bugs": "ON_TRACK"})
        self._resolve_model = briefing.resolve_briefing_model
        chosen = patch.object(briefing, "resolve_briefing_model", return_value=(MODEL, "", "independent", []))
        chosen.start()
        self.addCleanup(chosen.stop)

    def emit(self, **e):
        with self.p.feed.open("a") as f:
            f.write(json.dumps(dict(run=self.run_id, t=10, **e)) + "\n")

    def write(self, text=FULL, focused=False):
        with patch.object(briefing, "run_readonly", return_value=(text, "")) as call:
            briefing.generate_briefing(self.p.repo, focused=focused)
        return next(a for a in call.call_args.args[1] if "# Project Brief" in a)

    def decision_case(self, candidate, control, caveat, action, reverse):
        """Give both readers exactly the facts available at the decision, and neither the other's advice."""
        from sloop import app_advisor
        self.p.feed.write_text("")
        for step, (rid, score, note) in enumerate([
            ("control", control, "Order only"), ("candidate", candidate, caveat),
            ("challenge", .98, "Different version under review")], 1):
            with self.p.results.open("a") as f:
                f.write(json.dumps(dict(id=rid, comparison_group="intervention", primary_metric="score",
                        metric_direction="max", metrics={"score": score}, is_baseline=rid=="control",
                        notes=note, mode="exploration", arm=rid, step=step, run=self.run_id, team="t1",
                        unit="fraction", denominator=100, split="dev")) + "\n")
            disputed = rid == "challenge"
            self.emit(kind="step", step=step, team="t1", status="STEP_DONE", finalized=True,
                      results=[rid], summary=note, verdicts={"bugs":"OK", "science":"CHANGES" if disputed else "OK"},
                      objections={"science":["Answer key visible"]} if disputed else {})
        self.emit(kind="checkpoint", id=12, plan="CHECK_IN", digest="Decide whether to keep going.")
        response = (f"The [candidate](#exp-candidate) scored {candidate} against {control} for the "
                    f"[control](#exp-control). {caveat} The [higher score](#exp-challenge) leaked the answer.\n\n"
                    f"**{action}** {reverse}")
        out = self.write("### Strategic assessment\n" + response, focused=True)
        advisor = app_advisor.chat_prompt({"msgs":[{"text":"What next?"}, {}]}, True, self.p.repo)
        for prompt in (out, advisor):
            for wanted in (str(candidate), str(control), "#exp-candidate", "#exp-control", "#exp-challenge",
                           caveat, "Answer key visible", "denominator", "fraction", "what would reverse"):
                self.assertIn(wanted, prompt)
        self.assertNotIn(action, advisor)
        self.assertNotIn("private direction", out)
        rendered = briefing.briefing_view(self.p.repo)["assessment"]["text"]
        self.assertEqual(rendered, response)
        self.assertLess(len(rendered.split()), 120)

    def test_manual_failure_does_not_establish_search_failure(self):
        self.decision_case(.13, .64, "Only hand-built rules were tried.",
            "Check the test with a known rule, then let the agents search.",
            "Repair the test first if it cannot reject a broken rule.")

    def test_reason_to_stop(self):
        self.decision_case(.31, .75, "Independent repeats failed on every exposed set.",
            "Stop spending fresh examples on this rule.",
            "Reopen it only if correcting a measurement error reverses the comparison.")

    def test_reason_to_continue(self):
        self.decision_case(.83, .42, "Only the easiest cases were tested.",
            "Try harder development cases.",
            "Switch approaches if the order-only control catches up.")

    def test_big_picture_uses_active_assignments_and_never_promotes_planned_work(self):
        p = self.p
        p.milestones.write_text("## M1: First\n- Status: active\n## M2: Second\n- Status: active\n"
                                "## M3: Later\n- Status: planned\n## M4: Blocked\n- Status: blocked\n")

        def focus(*ids):
            save_json(p.state, {"teams": {mid: dict(active=True, milestone=mid) for mid in ids}})
            return [m["id"] for m in briefing._briefing_context(p.repo)["milestones"]]

        self.assertEqual(focus("M2"), ["M2"])
        self.assertEqual(focus("M1", "M2", "M3"), ["M1", "M2"])
        self.assertEqual(focus(), ["M1", "M2"])
        save_json(p.state, {"waiting_checkin": True, "teams": {"t1":dict(active=False, milestone="M1")}})
        ctx = briefing._briefing_context(p.repo)
        self.assertEqual(ctx["milestones"], [])
        self.assertIn("next task", ctx["focus"])
        p.milestones.write_text(p.milestones.read_text().replace("active", "done"))
        self.assertEqual(focus("M3", "M4"), [])

    def test_context_before_and_after_decision(self):
        p, loop = self.p, self.loop
        cp = loop.st["checkpoint"] = dict(id=207, reason="review", plan_critique={"trigger_reasons": []},
                                          validated_plan=p.plan.read_text())
        loop.st["convo"] = [{"who": "you", "text": "private direction"}]
        for card in (loop.planner_card(207, True), loop.local_replan_card("t1", p.plan, p.plan, False),
                     plan_critic.packet(loop, cp), plan_critic._revision_card(loop, 207, 1),
                     loop.message_card(loop.agents["planner"], "m1", "Where next?", p.plan, p.plan, True),
                     self.write()):
            for expected in ("intermediate cause", "broken-link comparison", "Search tested",
                             "No autonomous search yet", "STUCK"):
                self.assertIn(expected, card)
            for excluded in ("private direction", "internal request"):
                self.assertNotIn(excluded, card)
        self.assertIn("promised test", load_rules()["planner"])
        self.assertEqual(briefing._briefing_context(p.repo)["milestones"][0]["met"], 1)
        self.assertIn("Respect the compute budget", plan_critic.packet(loop, cp))
        self.assertIn("intermediate cause", loop.cp_review_card("t1", "science", 207, False))
        self.assertNotIn("STUCK", strategy.context(p, audience="reviewer"))
        self.assertEqual(plan_critic.triggers(loop, dict(cp, plan_value="CHECK_IN")), [])

    def test_independent_advice_without_waiting_for_an_alert(self):
        prompt = self.write()
        self.assertIn(strategy.JUDGMENT, prompt)
        view = briefing.briefing_view(self.p.repo)
        self.assertTrue(view["assessment"]["coverage"]["checkin"])
        self.assertIn("Try the control", view["assessment"]["draft"])
        self.assertNotIn("PLANNER:", view["brief"]["text"])
        self.assertNotIn("assessment", view["brief"])
        self.assertIn("known case", slides_story._brief(self.p.repo)[2])
        self.assertNotIn("Try the control", slides_story._brief(self.p.repo)[2])
        self.emit(kind="rollback", to=205)
        self.assertFalse(briefing.briefing_view(self.p.repo)["assessment"])
        self.assertEqual(slides_story._brief(self.p.repo), ("", "", ""))

    def test_focused_reassessment_preserves_narrative_and_timer(self):
        self.write()
        repo = self.p.repo
        old = briefing.briefing_view(repo)["brief"]
        self.emit(kind="step", step=661, team="t1", finalized=True, verdicts={"science": "OK"})
        self.assertTrue(briefing.briefing_view(repo)["assessment"])
        self.emit(kind="step", step=662, team="t1", finalized=True, science_note="Change course.",
                  verdicts={"science": "OK"})
        view = briefing.briefing_view(repo)
        self.assertEqual(view["review_note"]["text"], "Change course.")
        self.assertFalse(view["assessment"])
        self.write(ADVICE, focused=True)
        view = briefing.briefing_view(repo)
        self.assertEqual(view["brief"]["text"], old["text"])
        self.assertEqual(view["brief"]["t"], old["t"])
        self.assertEqual(view["assessment"]["coverage"]["step"], 662)
        self.assertFalse(view["review_note"])
        self.p.decisions.write_text('{"kind":"answer","answer":"Change the scope"}\n')
        self.assertFalse(briefing.briefing_view(repo)["assessment"])

    def test_new_objection_dates_the_comparison_without_reauthorizing_it(self):
        repo = self.p.repo
        plan = "### Coming next\nThe Planner favors repeating the control."
        test = "#### What would change our mind\nStop if the control fails."
        answer = "Early results.\n\n" + plan + "\n\n" + ADVICE.replace("PLANNER:", test + "\nPLANNER:")
        for kind, raw in (("claude", json.dumps({"result": answer})),
                          ("codex", json.dumps({"type": "item.completed", "item": {
                              "type": "agent_message", "phase": "final_answer", "text": answer}}))):
            text, error = briefing._parse_cli_output(kind, raw)
            self.assertFalse(error)
            with patch.dict(MODEL, kind=kind):
                self.write(text)
            view = briefing.briefing_view(repo)
            self.assertIn(plan, view["brief"]["text"])
            self.assertIn(test, view["assessment"]["text"])
        token = view["assessment"]["token"]
        self.emit(kind="step", step=661, team="t1", finalized=True, verdicts={"science": "CHANGES"},
                  objections={"science": ["The control failed."]})
        view = briefing.briefing_view(repo)
        self.assertFalse(view["assessment"])
        prior = view["review_note"]["previous"]
        self.assertIn("control failed", view["review_note"]["text"])
        self.assertIn(test, prior["text"])
        self.assertIn("repeating the control", prior["plan"])
        self.assertFalse({"token", "draft", "coverage"} & prior.keys())
        self.assertNotIn("Try the control", str(prior))
        with self.assertRaises(ValueError):
            briefing.require_current_draft(repo, token)
        self.assertNotIn("known case", slides_story._brief(repo)[2])
        self.p.notebook.write_text("## Human constraints\nDo not run the control again.")
        self.assertNotIn("previous", briefing.briefing_view(repo)["review_note"])

    def test_corrections_do_not_show_an_earlier_recommendation(self):
        self.write()
        self.emit(kind="step", step=661, team="t1", finalized=True, invalidates_evidence=True,
                  verdicts={"science": "CHANGES", "bugs": "OK"})
        view = briefing.briefing_view(self.p.repo)
        self.assertFalse(view["assessment"])
        self.assertNotIn("previous", view["review_note"])

    def test_focused_update_has_its_own_planner_comparison(self):
        self.write(FULL)
        before = briefing.briefing_view(self.p.repo)["brief"]
        prompt = self.write("### Coming next\nTest the baseline.\n\n" + ADVICE, focused=True)
        self.assertIn("### Coming next", prompt)
        view = briefing.briefing_view(self.p.repo)
        self.assertEqual(view["assessment"]["plan"], "Test the baseline.")
        self.assertNotIn("Test the baseline", view["assessment"]["text"])
        self.assertEqual(before["text"], view["brief"]["text"])
        self.assertEqual(before["t"], view["brief"]["t"])

    def test_failed_control_and_refresh_race(self):
        p, loop = self.p, self.loop
        d = loop.step_dir("t1", 661)
        d.mkdir(parents=True, exist_ok=True)
        (d / "review-science.md").write_text("## For the human\nThe control failed.\nVERDICT: OK")
        verdicts = {"science": "OK", "bugs": "OK"}
        event = loop.step_feed("t1", 661, verdicts)
        self.assertEqual(event["science_note"], "The control failed.")
        loop.team("t1")["coder_status"] = "WAITING"
        self.assertNotIn("science_note", loop.step_feed("t1", 661, verdicts))
        def delayed(*args):
            loop.st["unpublished_steps"] = [event]
            loop.flush_steps()
            return FULL, ""
        with patch.object(briefing, "run_readonly", side_effect=delayed):
            self.assertTrue(briefing.generate_briefing(p.repo)["superseded"])
        self.assertTrue(loop.advice_trigger)
        self.assertFalse(briefing.is_briefing_busy(p.repo))
        self.assertFalse(briefing.briefing_file(p.repo).exists())

    def test_decision_uses_separate_plan_and_validated_advice(self):
        plan = "### Coming next\nThe Planner recommends a larger run."
        test = "#### What would change our mind\nIf the gain holds on fresh examples, expand the run."
        advice = "### Strategic assessment\n**Check for memorization first.**\n\n" + test
        prompt = self.write("Results are in.\n\n" + plan + "\n\n" + advice)
        self.assertIn("#### What would change our mind", prompt)
        view = briefing.briefing_view(self.p.repo)
        self.assertIn(plan, view["brief"]["text"])
        self.assertNotIn(test, view["brief"]["text"])
        self.assertIn(test, view["assessment"]["text"])
        self.assertNotIn(plan, view["assessment"]["text"])
        self.write("### Strategic assessment\nI agree because the controls held.", focused=True)
        updated = briefing.briefing_view(self.p.repo)
        self.assertEqual(updated["brief"]["text"], view["brief"]["text"])
        self.assertEqual(updated["assessment"]["text"], "I agree because the controls held.")
        for heading in ("####", "###"):
            bad = advice.replace("####", heading).replace("holds", "reaches 97.8%")
            narrative, assessment, error = strategy.parse(bad, "")
            self.assertFalse(assessment)
            self.assertNotIn("97.8%", narrative)
            self.assertIn("verification", error)

    def test_correction_and_untraceable_numbers(self):
        self.write(FULL.replace("A hand-built", "At 97.8% a hand-built"))
        view = briefing.briefing_view(self.p.repo)
        self.assertIn("verification", view["advice_error"])
        self.assertFalse(view["assessment"])
        self.write()
        self.p.results.write_text('{"id":"redo","corrects_id":"failed"}\n')
        self.assertFalse(briefing.validated(self.p.repo)[1])

    def test_safety_of_focused_work(self):
        from sloop import loop_slides
        with patch.object(loop_slides, "read_live_briefing_settings", return_value=(False, "")), \
             patch.object(loop_slides, "generate_plain") as plain, patch.object(loop_slides, "generate_briefing") as brief:
            self.loop.briefing_round("new review", focused=True)
            brief.assert_not_called()
            plain.assert_not_called()

    def test_repeated_promises_are_questions_for_the_critic(self):
        p = self.p
        h = {"id": "H1", "scope": "M1", "status": "active", "next_test": "Try weaker swaps"}
        p.hypotheses.write_text(json.dumps(h))
        state = dict(run_id=self.run_id, teams={"t1": dict(milestone="M1")})
        for cp in (207, 208):
            self.emit(kind="checkpoint", id=cp, strategy_progress=strategy.progress_key(p))
            self.emit(kind="step", step=cp+455, team="t1", milestone="M1", directive="D207",
                      verdicts={"science": "OK"}, summary="A setup check.", finalized=True)
        self.assertIn("Try weaker swaps", " ".join(strategy.signals(p, state)))
        self.assertFalse(strategy.signals(p, dict(state, assignment_start=208)))
        team = state["teams"]["t1"]
        team["wait"] = {"job": "running"}
        self.assertFalse(strategy.signals(p, state))
        team.pop("wait")
        h["transitions"] = [{"observation": "A weaker swap eliminated a rival."}]
        p.hypotheses.write_text(json.dumps(h))
        self.assertFalse(strategy.signals(p, state))
        self.assertFalse(strategy.material(dict(kind="step", corrected={"science": [], "bugs": []})))

    def test_default_and_explicit_model_choices(self):
        default = ({"ok": True}, "", "first available", [])
        explicit = (MODEL, "chosen", "independent", [])
        resolve = self._resolve_model
        with patch.object(briefing.cfg, "resolve_model_setting", side_effect=[default, explicit]):
            self.assertEqual(resolve(), (MODEL, "", "independent", []))
        with patch.object(briefing.cfg, "resolve_model_setting", return_value=explicit) as lookup:
            self.assertEqual(resolve(), explicit)
            lookup.assert_called_once_with("BRIEFING_MODEL", "")

    def test_advice_survives_unusable_draft_or_bad_refresh(self):
        self.write(FULL.replace("Try the control", "Use 98.35% as the threshold"))
        a = briefing.validated(self.p.repo)[1]
        self.assertIn("known case", a["text"])
        self.assertFalse(a["draft"])
        self.write("The result was mixed.")
        _, current, _, _, error = briefing.validated(self.p.repo)
        self.assertEqual(current, a)
        self.assertIn("omitted", error)

    def test_open_choice_and_human_resolution(self):
        self.assertTrue(strategy.scientific_request("planner", "Which baseline should the experiment use?"))
        self.assertFalse(strategy.scientific_request("science", "Sign in to run this experiment."))
        self.loop.st["pending"] = [{"id": "q1", "question": "Can the search itself proceed?", "scientific": True}]
        self.loop.st["proposals"] = [{"id": "mp2", "why": "Study transfer", "status": "pending"}]
        self.loop.save()
        prompt = self.write()
        self.assertIn("Can the search itself proceed?", prompt)
        self.assertIn("Study transfer", prompt)
        advice = briefing.validated(self.p.repo)[1]
        self.assertEqual(advice["coverage"]["requests"], ["q1", "mp2"])
        self.loop.st["pending"][0]["answered"] = True
        self.loop.save()
        self.assertFalse(briefing.validated(self.p.repo)[1])

    def test_coalescing_and_superseded_checkpoint(self):
        from sloop import loop_slides
        loop = self.loop
        loop.request_advice("Team 1 finished")
        loop.request_advice("Team 2 finished")
        with patch.object(loop_slides, "read_live_briefing_settings", return_value=(True, "")), \
             patch.object(loop_slides, "is_briefing_busy", return_value=False), \
             patch.object(loop_slides, "generate_briefing", return_value={"superseded": True}) as generate, \
             patch.object(loop.exiting, "is_set", side_effect=[False, True]), \
             patch.object(loop.exiting, "wait", return_value=False):
            loop.request_briefing("new checkpoint")
            loop.briefing_worker()
        generate.assert_called_once()
        self.assertFalse(generate.call_args.kwargs["focused"])
        self.assertEqual(loop.brief_trigger, "new checkpoint")
        self.assertFalse(loop.advice_trigger)

    def test_changed_record_restarts_review(self):
        cp = self.loop.st["checkpoint"] = {"id": 207, "record_revision": strategy.record_revision(self.p)}
        self.assertFalse(plan_critic.stale(self.loop, cp))
        self.p.claims.write_text('{"id":"new"}\n')
        self.assertTrue(plan_critic.stale(self.loop, cp))
        self.assertEqual(cp["stage"], "planner")
        self.assertNotIn("record_revision", cp)

    def test_material_inputs_not_every_notebook_edit(self):
        self.p.capabilities.write_text("## C1: Search\n- Approach: baseline\n- Status: active\n")
        self.p.notebook.write_text("## Human constraints\nWork only on dev.\n## Current assignment\nChoose a control.\n"
                                   "## Notes\nPrivate notebook scratch.")
        prompt = self.write()
        self.assertIn("Work only on dev.", prompt)
        self.assertIn("Choose a control.", prompt)
        self.assertNotIn("Private notebook scratch.", prompt)
        with self.p.notebook.open("a") as f:
            f.write("\nRoutine change.")
        with self.p.decisions.open("a") as f:
            f.write('{"kind":"capability_approach","why":"routine"}\n')
        self.p.capabilities.write_text(self.p.capabilities.read_text().replace("baseline", "simple baseline"))
        current = lambda: briefing.validated(self.p.repo)[1]
        self.assertTrue(current())
        self.p.notebook.write_text(self.p.notebook.read_text().replace("only on dev", "within one hour"))
        self.assertFalse(current())
        self.write()
        self.p.notebook.write_text(self.p.notebook.read_text().replace("Choose a control", "Stop and review"))
        self.assertFalse(current())
        self.write()
        (self.p.repo / "docs/decisions/0054.md").write_text("## Decision\nWait for the user.")
        self.assertFalse(current())
        self.write()
        self.emit(kind="step", step=661, team="t1", status="STEP_DONE", finalized=True,
                  verdicts=dict(bugs="CHANGES", science="OK"), objections=dict(bugs=["Leaked data"]))
        self.assertFalse(current())
        self.assertIn("Leaked data", briefing.briefing_view(self.p.repo)["review_note"]["text"])

    def test_new_constraints_during_generation_and_after_edit(self):
        self.write()
        assessment = briefing.validated(self.p.repo)[1]
        with patch.object(self.loop, "converse", return_value=[{"ok": True}]) as send:
            self.assertTrue(list(self.loop.handle("steer", ["trial", "My edit", assessment["token"]]))[-1]["ok"])
            send.assert_called_once_with(self.loop.agents["planner"], "My edit", client_id="trial")
        def steer(*args):
            self.p.notebook.write_text("## Human constraints\nStop for now.\n")
            return FULL, ""
        with patch.object(briefing, "run_readonly", side_effect=steer):
            self.assertTrue(briefing.generate_briefing(self.p.repo)["superseded"])
        self.assertFalse(briefing.validated(self.p.repo)[1])
        with patch.object(self.loop, "converse", side_effect=AssertionError("sent stale draft")):
            resp = list(self.loop.handle("steer", ["trial", "My edited instruction", assessment["token"]]))[-1]
        self.assertFalse(resp["ok"])
        self.assertIn("constraints", resp["msg"].lower())

    def test_only_supplied_requests_and_explicit_links(self):
        self.loop.st["pending"] = [dict(id="q"+str(n), question=f"Choice number {n}", scientific=True)
                                   for n in range(1, 6)]
        self.loop.save()
        prompt = self.write()
        self.assertNotIn("Choice number 4", prompt)
        coverage = briefing.validated(self.p.repo)[1]["coverage"]
        self.assertEqual(coverage["requests"], ["q1", "q2", "q3"])
        self.assertFalse(coverage["addressed"])
        self.write(FULL.replace("PLANNER:", "ADDRESSES: q2, q5, q99\nPLANNER:"))
        assessment = briefing.validated(self.p.repo)[1]
        self.assertEqual(assessment["coverage"]["addressed"], ["q2"])
        self.assertNotIn("ADDRESSES", assessment["text"])

    def test_review_state_and_uncited_material_comparison(self):
        self.p.results.write_text('{"id":"score","metrics":{"score":0.65}}\n')
        self.emit(kind="step", step=661, team="t1", directive="D206", status="STEP_DONE", finalized=True,
                  verdicts=dict(science="OK", bugs="OK"), results=["score"])
        self.assertIn("#exp-score", self.write())
        self.p.results.write_text('{"id":"score","metrics":{"score":0.25}}\n')
        self.assertFalse(briefing.validated(self.p.repo)[1])
        self.write()
        events = [json.loads(line) for line in self.p.feed.read_text().splitlines()]
        events[-1]["verdicts"]["bugs"] = "MISSING"
        self.p.feed.write_text("".join(json.dumps(e) + "\n" for e in events))
        self.assertFalse(briefing.validated(self.p.repo)[1])


if __name__ == "__main__":
    unittest.main()
