#!/usr/bin/env python3
"""Tests for the project record: unit checks, then runs with the stand-in herdr (dev/fake-herdr).

    python3 dev/test_record.py [--python /usr/bin/python3] [--keep]

Everything happens in a temporary folder with its own copy of the code, settings, state and herdr config, so it never
touches your loops, the app or herdr. --python picks the interpreter for the loop (use a 3.9 to check compatibility);
--keep leaves the folder behind for a look.
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path
from unittest.mock import Mock, patch

REPO = Path(__file__).resolve().parent.parent
FAILS = []


def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    if not cond:
        FAILS.append(what)


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def setup_code(tmp: Path) -> Path:
    code = tmp / "code"
    code.mkdir()
    for f in ("herdr_loop.py", "herdr_app.py", "herdr-tested.json"):
        shutil.copy2(REPO / f, code / f)
    shutil.copytree(REPO / "sloop", code / "sloop")
    shutil.copytree(REPO / "rules", code / "rules")
    shutil.copytree(REPO / "dev" / "fake-herdr", code / "fake-herdr")
    (code / "herdr_loop_config.py").write_text("NOTIFY_MACOS = False\nCLEAR_WAIT_SEC = 0\nAPP_PORT = 18799\n")
    return code


MILESTONES = """# Milestones

## M1: A trustworthy baseline
- Status: planned
- Objective: Measure the baseline on held-out data.
- Done when:
  - held-out accuracy is reported with three seeds
  - the split is checked for leakage

## M2: An ablation
- Status: planned
- Objective: Find which part of the model matters.
- Done when: the ablation is run
"""


# ─────────────────────────────── unit checks ───────────────────────────────
def unit(code: Path) -> None:
    print("unit checks", flush=True)
    H = load(code / "herdr_loop.py", "hl_new")
    interrupted_steps(H)
    codex_sandbox(H)
    cleanup_unit(H)
    terminal_prompts(H)
    blocked_agents(H)
    trust_questions(H)
    swarm_unit(H, code)
    ms = H.parse_milestones(MILESTONES + "\n## M3. Later\n- Status: Active (since May)\nSome note.\n")
    check([m["id"] for m in ms] == ["M1", "M2", "M3"], "milestones are read with their ids")
    check(ms[0]["done_when"] == ["held-out accuracy is reported with three seeds", "the split is checked for leakage"],
          "'done when' criteria are read from a nested list")
    check(ms[1]["done_when"] == ["the ablation is run"] and ms[1]["status"] == "planned", "inline 'done when'")
    check(ms[2]["status"] == "active" and ms[2]["notes"] == ["Some note."], "status words and notes")
    check(H.milestones_problem(MILESTONES) is None, "a good milestones file has no problem")
    check("twice" in (H.milestones_problem(MILESTONES + "## M1: again\n") or ""), "duplicate ids are a problem")
    check("unknown status" in (H.milestones_problem("## M1: x\n- Status: someday\n") or ""), "bad status")
    check("no `## M" in (H.milestones_problem("# nothing\n") or ""), "no milestones is a problem")
    deck = "## One\nfirst\n\n---\n\n## Two\n```\n---\n```\n\n---\n\n## Three\nthird\n"
    check([t for t, _ in H.split_slides(deck)] == ["One", "Two", "Three"], "a deck splits into slides, not inside code")
    check(H.slides_diff(deck, deck.replace("third", "3rd").replace("## One\nfirst\n\n---\n\n", "") + "\n---\n\n## Four\n")
          == {"changed": ["Three"], "added": ["Four"], "removed": ["One"]}, "what changed between two versions of a deck")
    hdeck = ('<!-- a note -->\n<section class="slide cover"><div class="band"><h1>The <em>big</em> question</h1></div></section>\n'
             '<section class="slide">\n  <h2>Costs &amp; benefits</h2><p class="sub">x</p>\n</section>\n'
             '<section class="slide"><p>no title</p></section>\n')
    check([t for t, _ in H.split_slides(hdeck)] == ["The big question", "Costs & benefits", "Slide 3"],
          "an HTML deck splits into its sections, titled by their first heading")
    check(H.slides_diff(hdeck, hdeck.replace("<p>no title</p>", "<p>still none</p>")) == {"changed": ["Slide 3"], "added": [],
          "removed": []} and H.slides_diff(deck, hdeck)["added"] == ["The big question", "Costs & benefits", "Slide 3"],
          "what changed in an HTML deck, and from a Markdown one")
    with tempfile.TemporaryDirectory() as td:
        sd = Path(td) / ".herdr-loop" / "slides"
        (sd / "versions").mkdir(parents=True)
        (Path(td) / "research").mkdir()
        (Path(td) / "research" / "MILESTONES.md").write_text(MILESTONES)
        (sd / "deck.md").write_text(deck)
        (sd / "versions" / "v001.md").write_text(deck)
        (sd / "versions.jsonl").write_text(json.dumps({"v": 1, "t": 1}) + "\n")
        v_md = H.slides_view(Path(td))
        (sd / "deck.html").write_text(hdeck)
        os.utime(sd / "deck.md", (1, 1))
        v_html, v_old = H.slides_view(Path(td)), H.slides_view(Path(td), 1)
        check(v_md["format"] == "md" and v_html["format"] == "html" and v_html["deck"] == hdeck and v_old["format"] == "md",
              "the Slides tab gets the newest deck, and says whether it's HTML or an older Markdown one")

    A = load(code / "herdr_app.py", "ha_new")  # the app's chat: each tool's output, drafts, the write guard
    body, drafts = A.chat_drafts("It rests on two runs.\n\n`SLIDES: Add the second run.`\n- **PLANNER: Run a third seed.**\n")
    check(body == "It rests on two runs." and [(d["kind"], d["text"]) for d in drafts]
          == [("slides", "Add the second run."), ("planner", "Run a third seed.")], "a chat reply's drafts are taken out of it")
    ab, ad = A.chat_drafts("Go with Option B.\n\nANSWER q6: Use Option B with three seeds.\nANSWER: Keep threshold at 80%.\nVIZ: Plot seed variance.",
                           default_qid="q6")
    check(ab == "Go with Option B." and [(d["kind"], d.get("qid"), d["text"]) for d in ad]
          == [("answer", "q6", "Use Option B with three seeds."), ("answer", "q6", "Keep threshold at 80%."),
              ("viz", None, "Plot seed variance.")],
          "chat_drafts extracts ANSWER <qid>, fallback ANSWER, and VIZ drafts cleanly")
    check(A.chat_parse("claude", json.dumps({"result": "Hi", "session_id": "s1", "is_error": False})) == ("Hi", "s1", "")
          and A.chat_parse("claude", json.dumps({"result": "No login", "is_error": True}))[2] == "No login",
          "Claude Code's reply, session and errors")
    codex = "\n".join(json.dumps(e) for e in ({"type": "thread.started", "thread_id": "t9"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Looking."}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Done.", "phase": "final_answer"}}))
    check(A.chat_parse("codex", "Reading additional input from stdin...\n" + codex) == ("Done.", "t9", ""),
          "Codex's final answer, not its progress messages")
    check(A.chat_parse("agy", json.dumps({"conversation_id": "a1", "status": "SUCCESS", "response": "Yes"})) == ("Yes", "a1", "")
          and A.chat_parse("agy", json.dumps({"status": "ERROR", "error": "quota"}))[2] == "quota", "Antigravity's reply and errors")
    cmd = A.chat_command("claude", ["--permission-mode", "auto"], "q", "s1", Path("/x"))
    check(cmd[-4:] == ["--permission-mode", "dontAsk", "--allowedTools", "Read,Grep,Glob"] and "--resume" in cmd,
          "Claude Code's read-only flags win over the user's")
    if A.chat_guard():
        g = A.guarded(["true"], Path('/tmp/a "b'))
        check(g[0] == A.SANDBOX_EXEC and '(subpath "/private/tmp/a \\"b")' in g[2], "the write guard names the real folder, quoted")
        agy_cmd = A.chat_command("agy", [], "q", "", Path("/x"))
        check("--mode=auto" in agy_cmd, "Antigravity headless command passes --mode=auto under macOS sandbox-exec to prevent approval hangs")
    t2 = H.set_milestone_status(MILESTONES, "M2", "active")
    check(H.parse_milestones(t2)[1]["status"] == "active" and H.parse_milestones(t2)[0]["status"] == "planned",
          "set_milestone_status changes only that milestone")
    check(t2.replace("- Status: active", "- Status: planned") == MILESTONES, "and leaves every other line as it was")
    t3 = H.set_milestone_status("## M1: x\n- Objective: y\n", "M1", "done")
    check(t3 == "## M1: x\n- Status: done\n- Objective: y\n", "set_milestone_status adds a missing Status line")
    try:
        H.set_milestone_status(MILESTONES, "M7", "done")
        check(False, "an unknown milestone raises")
    except ValueError:
        check(True, "an unknown milestone raises")
    check(H.plan_milestone("### Objective\nx\n### Milestone\nM2\n### Why\n") == "M2", "plan milestone on the next line")
    check(H.plan_milestone("### Milestone: m3 (the ablation)\n") == "M3", "plan milestone on the heading line")
    check(H.plan_milestone("### Why (the milestone it serves)\nM1\n") is None, "'Why (the milestone...)' isn't it")
    good = ("intro\n## Record\n- `CLAIM_NEW: M1: acc-90: Accuracy: 90% on held-out data`\n"
            "**CLAIM_EVIDENCE**: acc-90: runs/exp1/metrics.json: Three seeds average 90% held out\nCLAIM_STATUS: acc-90: supported: three seeds agree\n"
            "MILESTONE_STATUS: m2: active: starting\nSTATUS: STEP_DONE\n")
    ch, pr = H.parse_record_lines(good)
    check(not pr and [c["key"] for c in ch] == ["CLAIM_NEW", "CLAIM_EVIDENCE", "CLAIM_STATUS", "MILESTONE_STATUS"],
          "record lines in bullets, backticks and bold are read")
    check(ch[0]["text"] == "Accuracy: 90% on held-out data" and ch[3]["milestone"] == "M2", "colons in the claim; M2")
    check(ch[1]["ref"] == "runs/exp1/metrics.json" and ch[1]["shows"] == "Three seeds average 90% held out",
          "an evidence line says what its source shows")
    ch, pr = H.parse_record_lines("MILESTONE_NOTE: m1: 90% on one seed: two more to go\n"
                                  "MILESTONE_CHECK: M1: 2: met: no overlap found\nMILESTONE_CHECK: M1: two: met: x\n"
                                  "MILESTONE_CHECK: M1: 1: done: x\n")
    check([c["key"] for c in ch] == ["MILESTONE_NOTE", "MILESTONE_CHECK"] and ch[0]["milestone"] == "M1"
          and ch[0]["text"] == "90% on one seed: two more to go" and (ch[1]["n"], ch[1]["state"]) == ("2", "met")
          and len(pr) == 2, "milestone notes and progress marks are read; a criterion by name or a wrong mark isn't")
    ms2 = H.set_milestone_field(MILESTONES, "M1", "Where it stands", "one seed so far")
    ms3 = H.set_milestone_field(ms2, "M1", "Where it stands", "three seeds")
    m1 = H.parse_milestones(ms3)[0]
    check(m1["stands"] == "three seeds" and ms3.count("Where it stands") == 1 and not m1["notes"]
          and "- Where it stands: one seed so far\n\n## M2" in ms2 and H.parse_milestones(ms3)[1]["stands"] == "",
          "a milestone's note on where it stands is added at its end, then replaced")
    check(H.step_gist("### Context\n- **Where we are:** x\n- **What this step is for:** Check the **split**.\n") == "Check the split."
          and H.step_gist("### Context\n- where\n### What was done\n- **Built** it\n") == "Built it"
          and H.clip_words("one two three four", 12) == "one two…", "a step's one-line gist, and clipping at a word")
    bad = ("CLAIM_STATUS: acc-90: supported\nCLAIM_STATUS: acc-90: great: yes\nCLAIM_NEW: M1: Big Claim: x\n"
           "CLAIM_NEW: one: x-1: y\nMILESTONE_STATUS: M1: finished: yes\nCLAIM_EVIDENCE: acc-90:\n"
           "CLAIM_EVIDENCE: acc-90: runs/exp1/metrics.json\n")
    ch, pr = H.parse_record_lines(bad)
    check(not ch and len(pr) == 7, "seven malformed record lines are all problems (evidence needs what it shows)")
    md = H.render_claims_md([{"id": "acc-90", "milestone": "M1", "statement": "s", "status": "supported",
                              "evidence": [{"kind": "file", "ref": "a.txt"}],
                              "history": [{"status": "supported", "by": "t1-science", "why": "ok"}]},
                             {"id": "z", "milestone": "M8", "statement": "t", "status": "proposed", "evidence": [],
                              "history": []}], H.parse_milestones(MILESTONES))
    check("## M1: A trustworthy baseline" in md and "**acc-90** (supported)" in md and "file `a.txt`" in md
          and "## M8: (not in MILESTONES.md)" in md, "CLAIMS.md groups claims by milestone")
    # herdr: the version Sloop was tested with, and the note when it differs
    t = H.herdr_tested()
    plats = re.findall(r"\) PLAT=([a-z0-9_-]+)", (REPO / "install_herdr.sh").read_text())
    check(t.get("version") and isinstance(t.get("protocol"), int) and plats and set(plats) == set(t.get("files", {}))
          and all(v.startswith("sha256:") and len(v) == 71 for v in t["files"].values()),
          "herdr-tested.json has the tested version, its protocol, and a checksum for every platform the installer knows")
    same = {"client": {"version": t["version"], "protocol": t["protocol"]},
            "server": {"running": True, "version": t["version"]}}
    check(H.herdr_check(same, t) == "", "the tested herdr gets no note")
    w = H.herdr_check({"client": {"version": "9.9.9", "protocol": 99}}, t)
    check(w.startswith(f"Sloop was tested with herdr {t['version']}; you have 9.9.9.") and "dev/test_herdr.py" in w,
          "another herdr version gets a note saying which was tested, and how to check this one")
    w = H.herdr_check({"client": same["client"], "server": {"running": True, "version": "0.0.1", "restart_needed": True}},
                      t)
    check("needs a restart" in w and "between runs" in w and "Sloop was tested" not in w, "a stale herdr server gets its own note")
    check(H.herdr_check({}, t).startswith("Couldn't read herdr's version"), "an unreadable herdr status says so")
    check(H.herdr_attach_argv("a-t1-coder", True)[1:] == ["agent", "attach", "a-t1-coder", "--takeover"]
          and H.herdr_server_argv()[1:] == ["server"], "the app's herdr commands come from the loop's herdr section")

    # findings: the planner's ideas over the claims
    ch, pr = H.parse_record_lines("FINDING_SET: m1: base-works: The baseline works: on held-out data\n"
                                  "FINDING_WHY: base-works: It meets criterion 1.\n"
                                  "FINDING_CLAIMS: base-works: acc-90, Z;acc-91  acc-90\n"
                                  "FINDING_DROP: old-idea: folded into base-works\nFINDING_CLAIMS: Big Idea: acc-90\n"
                                  "FINDING_CLAIMS: x: not an id!\n")
    check([c["key"] for c in ch] == ["FINDING_SET", "FINDING_WHY", "FINDING_CLAIMS", "FINDING_DROP"]
          and (ch[0]["milestone"], ch[0]["finding"], ch[0]["text"]) == ("M1", "base-works", "The baseline works: on held-out data")
          and ch[2]["claims"] == ["acc-90", "z", "acc-91"] and ch[3]["why"] == "folded into base-works" and len(pr) == 2,
          "finding lines are read (a claim list by commas, semicolons or spaces); bad ids are problems")
    cl = {"a": {"status": "supported"}, "b": {"status": "proposed"}, "c": {"status": "contested"}, "d": {"status": "retracted"}}
    check([H.finding_status({"claims": x}, cl) for x in (["a"], ["a", "b"], ["a", "c"], ["d"], ["a", "d"], [])]
          == ["established", "emerging", "in_question", "unsupported", "established", "unsupported"]
          and H.finding_status({"claims": ["a"], "dropped": True}, cl) == "dropped", "a finding's status follows from its claims")
    claims = {"acc-90": {"id": "acc-90", "milestone": "M1", "statement": "s", "status": "supported", "evidence": [], "history": []},
              "loose": {"id": "loose", "milestone": "M1", "statement": "u", "status": "proposed", "evidence": [], "history": []}}
    fs = {}
    for line in ("FINDING_SET: M1: base-works: The baseline works.", "FINDING_WHY: base-works: It meets criterion 1.",
                 "FINDING_CLAIMS: base-works: acc-90"):
        H.Loop.apply_change(None, dict(H.parse_record_lines(line)[0][0], by="planner", checkpoint=1), claims, "", [], {}, fs)
    f = fs.get("base-works", {})
    check(f.get("statement") == "The baseline works." and f.get("why") == "It meets criterion 1." and f.get("claims") == ["acc-90"]
          and [h["what"] for h in f.get("history", [])] == ["set", "claims"] and f["history"][0]["checkpoint"] == 1,
          "applying finding lines builds the finding, with its history")
    try:
        H.Loop.apply_change(None, H.parse_record_lines("FINDING_CLAIMS: base-works: nope")[0][0], claims, "", [], {}, fs)
        bad = False
    except ValueError:
        bad = True
    check(bad and fs["base-works"]["claims"] == ["acc-90"], "a finding can't rest on a claim that doesn't exist")
    H.Loop.apply_change(None, H.parse_record_lines("FINDING_DROP: base-works: wrong")[0][0], claims, "", [], {}, fs)
    dropped = fs["base-works"].get("dropped") and fs["base-works"].get("drop_why") == "wrong"
    H.Loop.apply_change(None, H.parse_record_lines("FINDING_SET: M1: base-works: It works after all.")[0][0], claims, "", [], {}, fs)
    check(dropped and not fs["base-works"]["dropped"] and H.placed_claims(fs.values()) == {"acc-90"},
          "a dropped finding comes back when it's set again")
    A = types.SimpleNamespace
    probs = [H.Loop.record_problem(None, A(role=r), H.parse_record_lines(x)[0][0], {"M1"}, set(claims), {"base-works"})
             for r, x in (("coder", "FINDING_SET: M1: f: x"), ("planner", "FINDING_WHY: nope: x"),
                          ("planner", "FINDING_CLAIMS: base-works: acc-90, gone"), ("planner", "FINDING_SET: M4: f: x"),
                          ("planner", "FINDING_CLAIMS: base-works: acc-90, loose"))]
    check(probs[0] and "can't write FINDING_SET" in probs[0] and "no finding nope" in probs[1] and "no claim gone" in probs[2]
          and "no milestone M4" in probs[3] and probs[4] is None,
          "only the planner writes findings, over findings and claims that exist, under milestones that exist")
    md = H.render_claims_md(list(claims.values()), H.parse_milestones(MILESTONES), list(fs.values()))
    check(md.startswith("# Claims") and "findings.jsonl" in md and "It works after all." not in md
          and "**loose** (proposed): u" in md and "Not under" not in md,
          "CLAIMS.md lists every claim directly, leaving historical interpretations in findings.jsonl")
    check(H.render_claims_md(list(claims.values()), H.parse_milestones(MILESTONES)).count("Not under a finding") == 0,
          "with no findings at all, CLAIMS.md doesn't nag about them")
    check("FINDING" not in H.strip_markers("x\nFINDING_SET: M1: a: b\nFINDING_CLAIMS: a: b"), "finding lines stay out of summaries")
    check("STATUS" not in H.strip_markers("x\nCLAIM_NEW: M1: a: b\nSTATUS: STEP_DONE") and
          "CLAIM_NEW" not in H.strip_markers("x\nCLAIM_NEW: M1: a: b"), "record lines stay out of summaries")

    # claim badges: pre-registered, independently reviewed (by agent identity, not just team), and replicated
    res_map = {
        "exp-1": {"id": "exp-1", "hypothesis": "h1", "expected": "e1"},
        "exp-1_correction": {"id": "exp-1_correction", "hypothesis": "h1", "expected": "e1"},
        "exp-2": {"id": "exp-2", "hypothesis": "h2", "expected": "e2"},
    }
    c_within = {"id": "c1", "evidence": [{"kind": "result", "ref": "exp-1"}, {"kind": "result", "ref": "exp-2"}],
                "history": [{"status": "proposed", "by": "t1-coder"}, {"status": "supported", "by": "t1-science"}]}
    check(set(H.claim_badges(c_within, res_map)) == {"independently reviewed"},
          "distinct IDs and forecast prose alone grant neither replication nor registration")
    c_self = {"id": "c2", "evidence": [{"kind": "result", "ref": "exp-1"}, {"kind": "result", "ref": "exp-1_correction"}],
              "history": [{"status": "proposed", "by": "t1-science"}, {"status": "supported", "by": "t1-science"}]}
    check(H.claim_badges(c_self, res_map) == [],
          "self-support does not earn independently reviewed, and an addendum/correction does not count as replication")

    # same-agent self-certification guard
    sc_prob = H.Loop.record_problem(None, A(role="science", label="t1-science"),
                                    H.parse_record_lines("CLAIM_STATUS: self-c: supported: trust me")[0][0],
                                    {"M1"}, {"self-c"}, set(), {"self-c": "t1-science"})
    other_ok = H.Loop.record_problem(None, A(role="science", label="t1-science"),
                                     H.parse_record_lines("CLAIM_STATUS: coder-c: supported: verified")[0][0],
                                     {"M1"}, {"coder-c"}, set(), {"coder-c": "t1-coder"})
    check(sc_prob and "proposed this claim yourself" in sc_prob and other_ok is None,
          "an agent cannot mark supported a claim it proposed itself, while reviewing another agent's claim passes")

    # fenced ```record / ```json blocks inside ## Record (ignoring non-record JSON code blocks elsewhere)
    json_rep = ("## For the team\n```json\n{\"not\": \"a record\"}\n```\n## Record\n```json\n"
                "[{\"do\": \"claim_new\", \"milestone\": \"M1\", \"claim\": \"json-c\", \"text\": \"Works from JSON\"},"
                " {\"do\": \"claim_evidence\", \"claim\": \"json-c\", \"ref\": \"exp-1\", \"shows\": \"90% acc\"}]\n```\n")
    jch, jpr = H.parse_record_lines(json_rep)
    check(len(jch) == 2 and not jpr and jch[0]["claim"] == "json-c" and jch[1]["shows"] == "90% acc",
          "fenced ```json blocks inside ## Record are parsed while unrelated JSON blocks are ignored")

    # compact CLAIMS.md for done milestones (while keeping contested claims and active milestones full)
    ms_done = H.parse_milestones("## M1: Done one\n- Status: done\n## M2: Active one\n- Status: active\n")
    cl_mix = [
        {"id": "settled", "milestone": "M1", "statement": "Settled claim.", "status": "supported",
         "evidence": [{"kind": "result", "ref": "e1", "shows": "long details here"}],
         "history": [{"status": "supported", "by": "t1-science", "why": "detailed verdict"}]},
        {"id": "disputed", "milestone": "M1", "statement": "Disputed claim.", "status": "contested",
         "evidence": [{"kind": "result", "ref": "e2", "shows": "conflict details"}],
         "history": [{"status": "contested", "by": "t1-science", "why": "missing control"}]},
        {"id": "live", "milestone": "M2", "statement": "Active claim.", "status": "supported",
         "evidence": [{"kind": "result", "ref": "e3", "shows": "active details"}],
         "history": [{"status": "supported", "by": "t1-science", "why": "active verdict"}]},
    ]
    compact_md = H.render_claims_md(cl_mix, ms_done)
    check("[1 evidence: `e1`]" in compact_md and "long details here" not in compact_md
          and "conflict details" in compact_md and "active details" in compact_md,
          "CLAIMS.md compacts settled claims under done milestones while keeping contested and active claims full")

    # structured decision option parser
    opt_q = ("### The Crux\nPick speed vs rigor.\n### Options\n"
             "1. **Three-seed run** — High confidence, takes 2h.\n"
             "2. **Single-seed check** — Fast, noisy.\n### Recommendation\nOption 1 is safer.\n")
    parsed_q = H.parse_question_options(opt_q)
    check(len(parsed_q["options"]) == 2 and parsed_q["options"][0]["recommended"]
          and not parsed_q["options"][1]["recommended"] and "speed vs rigor" in parsed_q["crux"],
          "parse_question_options extracts crux, numbered options, and recommended flag")
    # glossary backend: brief extraction, priority merge (OBJECTIVE > explain > brief > core), and on-demand explain
    raw_br = ("Lead sentence.\n\n### Recent progress\n- Did MLP freezing.\n\n```glossary\n"
              '[{"term": "MLP freezing", "definition": "Holding feed-forward layers fixed during a swap."}]\n```\n')
    clean_br, br_terms = H.extract_briefing_terms(raw_br)
    check("```glossary" not in clean_br and len(br_terms) == 1 and br_terms[0]["term"] == "MLP freezing",
          "extract_briefing_terms strips the glossary fence from displayed brief text and parses terms")
    # Project Brief: notes ahead of the lead are dropped, and the Big picture context leaves the teams' work out
    BRF = sys.modules["sloop.briefing"]
    noted = "I couldn't open the feed; this draws on the reviews.\n\n---\n\nThe real lead.\n\n### Recent progress\n- A.\n\n---\n\n- B."
    check(BRF._strip_preamble(noted).startswith("The real lead.") and BRF._strip_preamble(noted).endswith("---\n\n- B.")
          and BRF._strip_preamble("Lead.\n\n### Coming next\n- X.") == "Lead.\n\n### Coming next\n- X."
          and BRF._strip_preamble("Only a note.\n\n---\n") == "Only a note.\n\n---",
          "the brief drops a model's notes set off before its lead, and nothing else")
    with tempfile.TemporaryDirectory() as btd:
        br_repo = Path(btd)
        (br_repo / "research").mkdir()
        (br_repo / "research" / "OBJECTIVE.md").write_text("# Objective\n\nDoes the new loss beat the old one?\n")
        (br_repo / "research" / "MILESTONES.md").write_text(
            "# Milestones\n\n## M1: Baseline\n- Status: done\n\n## M2: Ablate\n- Status: active\n- Objective: Test each part.\n\n"
            "## M3: Scale\n- Status: planned\n\n## M4: Write up\n- Status: planned\n")
        (br_repo / H.LOOP).mkdir()
        (br_repo / H.LOOP / "state.json").write_text(json.dumps({"teams": {
            "t1": {"active": True, "milestone": "M2"}, "t2": {"active": True, "milestone": "M3"},
            "t3": {"active": False, "milestone": "M4"}}}))
        (br_repo / H.LOOP / "briefing.json").write_text(json.dumps({
            "text": "Notes on what I read.\n\n---\n\nM2 is half done.\n\n### Coming next\n- More.", "headline": "Notes on what I read.",
            "t": time.time()}))
        ctx = BRF._briefing_context(br_repo)
        bv = BRF.briefing_view(br_repo)
        check([m["id"] for m in ctx["milestones"]] == ["M2"] and ctx["done"] == ["M1"] and ctx["total"] == 4
              and "work" not in ctx and "loss" in ctx["question"],
              f"Big picture includes the objective and assigned active milestones only ({ctx})")
        check(bv["brief"]["text"].startswith("M2 is half done.") and bv["brief"]["headline"] == "M2 is half done.",
              f"a brief saved with notes ahead of its lead shows its real lead ({bv['brief']})")
    with tempfile.TemporaryDirectory() as gtd:
        gr = Path(gtd)
        (gr / "research").mkdir()
        (gr / "research" / "OBJECTIVE.md").write_text(
            "# Scientific objective\n## Terms\n- **Ablation**: Project-specific ablation definition.\n"
        )
        H.merge_glossary_terms(gr, [
            {"term": "ablation", "definition": "Brief ablation def should lose to OBJECTIVE."},
            {"term": "logit lens", "definition": "Brief logit lens definition."},
        ], source="brief")
        H.merge_glossary_terms(gr, [
            {"term": "logit lens", "definition": "User-explained logit lens definition."},
        ], source="explain")
        H.merge_glossary_terms(gr, [
            {"term": "logit lens", "definition": "Later brief must not overwrite explain."},
        ], source="brief")
        gv = H.glossary_view(gr)["terms"]
        by_t = {x["term"].lower(): x for x in gv}
        check(by_t.get("ablation", {}).get("source") == "objective"
              and "Project-specific" in by_t.get("ablation", {}).get("definition", ""),
              "glossary_view prioritizes OBJECTIVE.md ## Terms over brief and core definitions")
        check(by_t.get("logit lens", {}).get("source") == "explain"
              and "User-explained" in by_t.get("logit lens", {}).get("definition", ""),
              "glossary_view keeps user-explained definitions above passive brief harvesting")
        check("overfitting" in by_t and by_t["overfitting"]["source"] == "core",
              "glossary_view includes core ML/research fallback definitions")
        ex_cached = H.explain_term(gr, "ablation")
        check(ex_cached.get("ok") and ex_cached.get("cached") and "Project-specific" in ex_cached.get("definition", ""),
              "explain_term returns cached glossary definitions instantly without invoking a CLI model")
    # Regression: options list without a Recommendation section must not match every "Option X" in src,
    # and a Recommendation mentioning "Choose Option 2 if..." or "recommend a ..." must only tag the recommended one
    opt_inline = (
        "Pick how to proceed:\n"
        "- **Option A**: Keep current gate (Recommended) — preserves comparability.\n"
        "- **Option B**: Lower gate to 75% — fast, not recommended.\n"
        "- **Option C**: Pause and redesign — slowest.\n"
    )
    pq_inline = H.parse_question_options(opt_inline)
    check([o["recommended"] for o in pq_inline["options"]] == [True, False, False]
          and "(Recommended)" not in pq_inline["options"][0]["title"],
          "parse_question_options tags only the single inline (Recommended) option when no Recommendation heading exists")
    opt_cond = (
        "### Options\n"
        "- **Option A**: Keep current setup — baseline.\n"
        "- **Option B**: Switch to 4x fitting pairs — cleaner transfer.\n"
        "- **Option C**: Add task-specific year tokens — ad hoc.\n"
        "### Recommendation\n"
        "I recommend a staged rollout with Option B rather than Option A. Choose Option C if you want custom tokens.\n"
    )
    pq_cond = H.parse_question_options(opt_cond)
    check([o["recommended"] for o in pq_cond["options"]] == [False, True, False],
          "parse_question_options ignores 'Choose Option X if...' and 'recommend a ...' when identifying the recommended option")
    opt_choose_if = (
        "### Options\n"
        "1. **Keep gate unchanged** — preserves comparability.\n"
        "2. **Revise gate to 75%** — loosens threshold.\n"
        "### Recommendation\n"
        "Option 1 keeps results comparable. Choose Option 2 if you think the 85% bar is too strict.\n"
    )
    pq_ci = H.parse_question_options(opt_choose_if)
    check([o["recommended"] for o in pq_ci["options"]] == [True, False],
          "parse_question_options tags only Option 1 when Recommendation includes 'Choose Option 2 if...'")
    opt_none = (
        "### Options\n"
        "- **Option A**: Path A — tradeoff one.\n"
        "- **Option B**: Path B — tradeoff two.\n"
    )
    pq_none = H.parse_question_options(opt_none)
    check([o["recommended"] for o in pq_none["options"]] == [False, False],
          "parse_question_options tags zero options when none is recommended")
    # A rewritten brief can have numbered setup questions and one heading per actual choice.
    headed = (
        "## Decision needed\n### Two questions for you\n1. Which machine?\n2. When should we start?\n\n---\n"
        "### Option 1: Start locally now (recommended)\n- Lock the inputs.\n  1. Verify the lock.\n"
        "### Option 2: Review locally first\n- Wait for signoff.\n"
        "### Option 3: Use the cluster\n- Keep the laptop free.\n"
        "### What the reviewers say\nThe reviewers agree.\n"
        "### Recommendation\n**Option 1:** Start locally now.\n- Choose Option 3 if the laptop is busy."
    )
    ph = H.parse_question_options(headed)
    check([(o["key"], o["title"], o["recommended"]) for o in ph["options"]] == [
              ("1", "Start locally now", True), ("2", "Review locally first", False), ("3", "Use the cluster", False)]
          and "When should we start?" in ph["preamble"] and "Verify the lock" in ph["options"][0]["detail"]
          and ph["options"][2]["detail"] == "- Keep the laptop free."
          and ph["team_stance"] == "The reviewers agree." and ph["recommendation"].startswith("**Option 1:**")
          and "Use the cluster" not in ph["extra"],
          "option headings own their details and leave questions, reviewer comments and recommendations outside cards")
    letters = H.parse_question_options("### Choices\n#### **Option A:** Start\nFirst.\n"
                                       "#### Option B — Wait\nSecond.\n### Recommendation\nOption B is safer.")
    check([(o["key"], o["title"], o["recommended"]) for o in letters["options"]]
          == [("A", "Start", False), ("B", "Wait", True)], "lettered option headings work inside Choices")
    check(not H.parse_question_options(headed.replace("Option 3:", "Option 1:"))["options"]
          and not H.parse_question_options("### Options\n1. First\n1. Second")["options"],
          "duplicate choice labels never produce clickable answers")
    check(not H.parse_question_options("### Two questions for you\n1. When?\n2. Where?\n"
                                       "### Recommendation\n**Option 1:** Start locally.")["options"],
          "a fallback scan never combines setup questions with recommendation prose")
    planner = types.SimpleNamespace(agents={"planner": types.SimpleNamespace(role="planner", team=None)})
    saved = {"agent": "planner", "question": "### Options\n1. Now (recommended)\n2. Later\n3. Cluster",
             "plain_question": headed}
    ctx = H.Loop.request_context(planner, saved)
    check(ctx["plain_question"] == headed and ctx["parsed"]["options"][2]["title"] == "Use the cluster",
          "a saved rewrite with matching choices keeps the plain-language cards")
    saved["plain_question"] = headed.replace("Option 3:", "Option 1:")
    ctx = H.Loop.request_context(planner, saved)
    check(not ctx["plain_question"] and ctx["parsed"]["options"][2]["title"] == "Cluster",
          "stored rewrites with ambiguous choices fall back to the original question")
    # Zero truncation & full section extraction (preamble, long crux, long option title >140 chars, team stance, rec, extra)
    long_crux = ("We must decide whether to freeze the evaluation gate before running the second behavior on unseen prompts. " * 5).strip()
    long_title = "Keep the existing eighty-five percent stability gate completely unchanged across both held-out behaviors before any retrospective adjustment at the end of the milestone"
    long_rec = ("Option 1 keeps both confirmation runs directly comparable under the pre-registered rules without moving goalposts mid-stream. " * 4).strip()
    opt_full = (
        "Quick context before the decision.\n\n"
        f"### The Crux\n{long_crux}\n\n"
        "### Options\n"
        f"1. **{long_title}** — Upside: clean comparability.\n"
        "   - Risk: a borderline layer could still flip 20% of low-confidence prompts.\n"
        "   - Reversibility: high after both runs finish.\n"
        "2. **Lower the stability gate to 75% now** — Upside: clears the current milestone immediately.\n\n"
        "### Where the team stands\nThe planner favors waiting; the science reviewer prefers deciding now.\n\n"
        f"### Recommendation\n{long_rec} Choose Option 2 if you already consider 75% sufficient.\n\n"
        "### Open notes\n- This does not pause Team 2's background work.\n"
    )
    pq_full = H.parse_question_options(opt_full)
    check(len(pq_full["options"]) == 2
          and pq_full["crux"] == long_crux and "…" not in pq_full["crux"]
          and pq_full["options"][0]["title"] == long_title and "…" not in pq_full["options"][0]["title"]
          and "borderline layer" in pq_full["options"][0]["detail"]
          and pq_full["options"][0]["recommended"] and not pq_full["options"][1]["recommended"]
          and "science reviewer" in pq_full["team_stance"]
          and pq_full["recommendation"].startswith(long_rec) and "…" not in pq_full["recommendation"]
          and "Quick context" in pq_full["preamble"] and "background work" in pq_full["extra"],
          f"parse_question_options preserves full preamble/crux/options/stance/recommendation/extra with zero truncation ({pq_full})")

    # glob SHARE_INTO_TEAMS resolution
    stmp = Path(tempfile.mkdtemp(prefix="rl-share-"))
    try:
        (stmp / ".venv-gpu").mkdir(); (stmp / "models").mkdir(); (stmp / "tracked_dir").mkdir()
        (stmp / "tracked_dir" / "a.txt").write_text("hi")
        for ga in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@x"],
                   ["add", "tracked_dir"], ["commit", "-q", "-m", "init"]):
            H.git(stmp, *ga)
        se = H.shared_entries(stmp, [".venv*", "models", "tracked_dir"])
        check(set(se) == {".venv-gpu", "models"}, f"glob SHARE_INTO_TEAMS matches .venv* and models, skipping tracked ({se})")
        # batched commit subject resolution
        h0 = H.git_head(stmp)
        subs = H.batch_commit_subjects(stmp, [h0, "deadbeef"])
        check(subs.get(h0) == "init" and subs.get("deadbeef") is None, "batch_commit_subjects resolves valid SHAs and ignores invalid ones")
    finally:
        shutil.rmtree(stmp, ignore_errors=True)

    # safe config editing validation
    cfg_before = H._config.editable_config()
    check("MAX_TEAMS" in cfg_before["values"] and "HEADLESS_REVIEWERS" in cfg_before["values"]
          and "BRIEFING_AFTER_CHECKPOINT" in cfg_before["values"] and "BRIEFING_MODEL" in cfg_before["values"]
          and "ADVISOR_MODEL" in cfg_before["values"] and "DATAVIZ_MODEL" in cfg_before["values"]
          and {"BRIEFING_MODEL", "ADVISOR_MODEL", "DATAVIZ_MODEL"} <= set((cfg_before.get("choices") or {}).keys())
          and bool(cfg_before.get("model_groups")),
          "editable_config exposes safe settings including Project Brief, Advisor, and Visualization model choices")
    # concrete '<kind>:<model_id>@<effort>' resolution, validation, and agent model detection
    check(H._config._coerce_setting("ADVISOR_MODEL", "agy:gemini-4-neon@xhigh") == "agy:gemini-4-neon@xhigh"
          and H._config._coerce_setting("BRIEFING_MODEL", "claude:opus@high") == "claude:opus@high"
          and H._config._coerce_setting("DATAVIZ_MODEL", "codex:gpt-6.3-astra@max") == "codex:gpt-6.3-astra@max"
          and H._config._coerce_setting("DATAVIZ_MODEL", "Codex") == "Codex",
          "_coerce_setting accepts concrete <kind>:<model_id>@<effort> specs and legacy CLI names")
    bad_spec_err = False
    try:
        H._config._coerce_setting("ADVISOR_MODEL", "agy:bad;rm -rf /")
    except ValueError:
        bad_spec_err = True
    bad_eff_err = False
    try:
        H._config._coerce_setting("ADVISOR_MODEL", "claude:opus@bogus")
    except ValueError:
        bad_eff_err = True
    check(bad_spec_err and bad_eff_err, "_coerce_setting rejects unsafe model IDs and unknown effort levels")
    m_con, _, eff_con, _ = H._config.resolve_model_setting("ADVISOR_MODEL", "claude:sonnet@xhigh")
    check(m_con and m_con["kind"] == "claude" and m_con["spec"] == "claude:sonnet@xhigh"
          and m_con["args"][-4:] == ["--model", "sonnet", "--effort", "xhigh"] and eff_con == "Claude Sonnet (XHigh)",
          f"resolve_model_setting injects --model and --effort for Claude ({m_con})")
    m_v55, _, eff_v55, _ = H._config.resolve_model_setting("ADVISOR_MODEL", "claude:claude-opus-5-5@xhigh")
    check(m_v55 and m_v55["kind"] == "claude" and m_v55["spec"] == "claude:claude-opus-5-5@xhigh"
          and m_v55["args"][-4:] == ["--model", "claude-opus-5-5", "--effort", "xhigh"]
          and eff_v55 == "Claude Opus 5.5 (XHigh)",
          f"resolve_model_setting resolves versioned Claude model IDs ({m_v55})")
    with tempfile.TemporaryDirectory() as ctmp:
        cdir = Path(ctmp) / ".claude" / "cache" / "model-catalog"
        cdir.mkdir(parents=True)
        (cdir / "old-cc.json").write_text(json.dumps({
            "fetchedAt": 100, "catalog": {"config": {"models": [{"id": "claude-opus-5-4", "name": "Opus 5.4", "section": "main"}]}}
        }))
        (cdir / "new-cc.badges.json").write_text(json.dumps({
            "fetchedAt": 999, "catalog": {"config": {"models": [{"id": "claude-opus-9-9", "section": "main"}]}}
        }))
        (cdir / "new-cc.json").write_text(json.dumps({
            "fetchedAt": 200, "catalog": {"config": {"models": [
                {"id": "claude-opus-5-5", "name": "Opus 5.5", "section": "main",
                 "runtime": {"family": "opus", "effort_levels": ["low", "medium", "high", "xhigh", "max"]}},
                {"id": "claude-opus-5-6", "name": "Opus 5.6", "section": "main",
                 "runtime": {"family": "opus", "effort_levels": ["low", "medium", "high", "xhigh", "max"]}},
                {"id": "claude-haiku-4-5-20251001", "name": "Haiku 4.5", "section": "overflow",
                 "runtime": {"family": "haiku", "effort_levels": None}},
                {"id": "claude-opus-4-6", "name": "Opus 4.6", "section": "overflow",
                 "runtime": {"family": "opus", "effort_levels": ["low", "medium", "high", "max"]}},
            ]}}
        }))
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = ctmp
        try:
            c_items, _, _ = H._config._discover_cli_models("claude")
            c_vals = [x["value"] for x in c_items]
            by_val = {x["value"]: x for x in c_items}
            check(c_vals[:6] == ["claude:opus", "claude:sonnet", "claude:haiku", "claude:fable",
                                 "claude:claude-opus-5-6", "claude:claude-opus-5-5"]
                  and "claude:claude-opus-4-6" in c_vals and "claude:claude-opus-5-4" not in c_vals
                  and "claude:claude-opus-9-9" not in c_vals
                  and by_val["claude:claude-opus-5-5"]["label"] == "Claude Opus 5.5"
                  and by_val["claude:claude-opus-5-6"]["label"] == "Claude Opus 5.6"
                  and by_val["claude:claude-opus-4-6"]["efforts"] == ["max", "high", "medium", "low"]
                  and by_val["claude:claude-haiku-4-5-20251001"]["efforts"] == [],
                  f"_discover_cli_models reads newest Claude catalog sorted newest-first with per-model efforts ({c_vals})")
        finally:
            if old_home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = old_home
    m_cx, _, eff_cx, _ = H._config.resolve_model_setting("ADVISOR_MODEL", "codex:gpt-6.3-astra@high")
    check(m_cx and m_cx["kind"] == "codex"
          and m_cx["args"][-4:] == ["--model", "gpt-6.3-astra", "-c", 'model_reasoning_effort="high"']
          and "(High)" in eff_cx,
          f"resolve_model_setting injects --model and model_reasoning_effort for Codex ({m_cx})")
    check(H._config.agent_model_label("claude", "science", args=["--model", "claude-opus-5-5", "--effort", "xhigh"]) == "Claude Opus 5.5 (XHigh)"
          and H._config.agent_model_label("codex", "bugs", args=["-m", "gpt-6.3-astra", "-c", 'model_reasoning_effort="high"']) in ("GPT-6.3-Astra (High)", "gpt-6.3-astra (High)"),
          "agent_model_label formats explicit agent CLI model and effort flags cleanly")
    # AGENT_ARGS are per role, so they can outlive a change of the role's CLI: never pass one CLI's flags to another
    roles_old = [{"kind": "agy", "args": ["--mode=auto"]}, {"kind": "codex", "args": ["--mode=auto"]},
                 {"kind": "agy", "args": ["--sandbox", "workspace-write", "--ask-for-approval", "never"]}]
    k_c, a_c = H._config._role_flags_for_spec("codex:gpt-6.3-astra@high", "codex", ["--mode=auto"], roles_old)
    k_b, a_b = H._config._role_flags_for_spec("agy:gemini-4-neon@high", "agy", roles_old[2]["args"], roles_old)
    check(k_c == "codex" and "--mode=auto" not in a_c and a_c[:4] == ["--sandbox", "workspace-write", "--ask-for-approval", "never"]
          and k_b == "agy" and a_b[0] == "--mode=auto" and "--ask-for-approval" not in a_b,
          f"a role's flags written for another CLI are replaced by ones that fit its CLI ({a_c}, {a_b})")
    C = H._config
    auto = C.resolve_swarm_explorer_specs(3)
    saved = {k: getattr(C, k) for k in C.SWARM_MODEL_KEYS}
    try:
        C.SWARM_EXPLORER_2_MODEL, C.SWARM_SYNTH_MODEL = "codex:gpt-6.3-astra@xhigh", "codex:gpt-6.3-astra@low"
        got, synth = C.resolve_swarm_explorer_specs(3), C.resolve_swarm_synth_spec()
        check([e["slot"] for e in got] == ["s1", "s2", "s3"] and got[0] == auto[0] and got[2] == auto[2]
              and got[1]["kind"] == "codex" and 'model_reasoning_effort="xhigh"' in got[1]["args"]
              and "--ask-for-approval" in got[1]["args"] and "(XHigh)" in got[1]["model"]
              and synth["kind"] == "codex" and 'model_reasoning_effort="low"' in synth["args"]
              and C.resolve_swarm_explorer_specs(3, overrides=False) == auto,
              f"a swarm explorer's and the synthesizer's own model settings win; the others stay automatic ({got[1]}, {synth})")
    finally:
        for k, v in saved.items():
            setattr(C, k, v)
    check(C._coerce_setting("SWARM_EXPLORER_4_MODEL", "claude:opus@high") == "claude:opus@high"
          and "SWARM_SYNTH_MODEL" in C.EDITABLE_KEYS and "SWARM_EXPLORER_1_MODEL" in C.editable_config()["swarm_auto"],
          "swarm model settings are checked like the others, editable, and Settings learns what Auto means for each")
    try:
        C._coerce_setting("SWARM_EXPLORER_1_MODEL", "agy:bad;rm -rf /")
        bad_sw = False
    except ValueError:
        bad_sw = True
    check(bad_sw, "a bad swarm model setting is refused")
    try:
        H._config.update_user_config({"SHARE_INTO_TEAMS": ["../escape"]})
        bad_cfg = False
    except ValueError:
        bad_cfg = True
    check(bad_cfg, "update_user_config rejects path traversal in SHARE_INTO_TEAMS")
    try:
        H._config.update_user_config({"BRIEFING_MODEL": "nonexistent-model"})
        bad_bm = False
    except ValueError:
        bad_bm = True
    check(bad_bm, "update_user_config rejects unknown BRIEFING_MODEL values")
    try:
        H._config.update_user_config({"ADVISOR_MODEL": "nonexistent-model"})
        bad_am = False
    except ValueError:
        bad_am = True
    try:
        H._config.update_user_config({"DATAVIZ_MODEL": "nonexistent-model"})
        bad_dm = False
    except ValueError:
        bad_dm = True
    check(bad_am and bad_dm, "update_user_config rejects unknown ADVISOR_MODEL and DATAVIZ_MODEL values")

    # Visualization unit checks: response parser, schema peek, sandboxed read-only extract.py, staleness tracking
    parsed_v = H.parse_viz_response(
        "```viz-meta\n{\"title\":\"Acc\",\"caption\":\"Good\",\"kind\":\"data\",\"sources\":[\"a.csv\"]}\n```\n"
        "```viz-extract\nimport json\nprint(json.dumps({'mode':'plotly','data':[{'x':[1],'y':[2]}]}))\n```\n"
    )
    check(parsed_v["meta"].get("title") == "Acc" and "plotly" in parsed_v["extract_py"],
          "parse_viz_response extracts viz-meta and viz-extract blocks")
    vtmp = Path(tempfile.mkdtemp(prefix="rl-viz-"))
    try:
        (vtmp / "scores.csv").write_text("seed,acc\n1,0.91\n2,0.93\n")
        (vtmp / ".env").write_text("SECRET=123\n")
        pk = H.peek_file_schema(vtmp, "scores.csv")
        pk_env = H.peek_file_schema(vtmp, ".env")
        pk_esc = H.peek_file_schema(vtmp, "../outside.csv")
        check("seed, acc" in pk and "2 rows" in pk and "not found" in pk_env and "not found" in pk_esc,
              "peek_file_schema inspects CSV columns/rows while blocking .env secrets and traversal")
        payload, perr = H.run_extract_script(
            vtmp,
            "import csv, json\n"
            "rows = list(csv.DictReader(open('scores.csv')))\n"
            "print(json.dumps({'mode':'plotly','data':[{'type':'bar','x':[r['seed'] for r in rows],'y':[float(r['acc']) for r in rows]}],'table':rows}))\n"
        )
        check(not perr and payload and payload["mode"] == "plotly" and payload["data"][0]["y"] == [0.91, 0.93],
              f"run_extract_script reads real project files into Plotly JSON ({perr})")
        if sys.platform == "darwin" and os.path.exists("/usr/bin/sandbox-exec"):
            _, werr = H.run_extract_script(vtmp, "open('hacked.txt', 'w').write('no')\nprint('{}')\n")
            check(bool(werr) and not (vtmp / "hacked.txt").exists(),
                  "run_extract_script denies writes inside the project repo via sandbox-exec")
        snap = [{"path": "scores.csv", "mtime": (vtmp / "scores.csv").stat().st_mtime,
                 "size": (vtmp / "scores.csv").stat().st_size, "exists": True}]
        check(not H.sources_stale(vtmp, snap), "sources_stale returns False when source files are unchanged")
        (vtmp / "scores.csv").write_text("seed,acc\n1,0.91\n2,0.93\n3,0.95\n")
        check(H.sources_stale(vtmp, snap), "sources_stale detects updated source data")

        # Visualization runtime file-access audit, hard allowlist blocking, comparability audit & plain-language lint
        (vtmp / "older.csv").write_text("seed,acc\n1,0.42\n")
        pl_aud, opened_aud, blocked_aud, err_aud = H.run_extract_script_audited(
            vtmp,
            "import json\n"
            "a = open('scores.csv').read(); b = open('older.csv').read()\n"
            "print(json.dumps({'mode':'plotly','data':[{'x':[1],'y':[len(a)+len(b)]}]}))\n",
        )
        check(not err_aud and pl_aud and "scores.csv" in opened_aud and "older.csv" in opened_aud and not blocked_aud,
              f"run_extract_script_audited records every repo data file actually opened at runtime ({opened_aud})")
        pl_blk, opened_blk, blocked_blk, err_blk = H.run_extract_script_audited(
            vtmp,
            "import json\n"
            "a = open('scores.csv').read(); b = open('older.csv').read()\n"
            "print(json.dumps({'mode':'plotly','data':[{'x':[1],'y':[1]}]}))\n",
            allowed_files=["scores.csv"],
        )
        check(pl_blk is None and bool(err_blk) and "older.csv" in blocked_blk and "Visualization source scope blocked" in err_blk,
              f"run_extract_script_audited hard-blocks unapproved data files via sys.addaudithook ({blocked_blk}, {err_blk})")

        # Code tab unit checks: file tree, secret/traversal blocking, commit hunk line ranges, claim/experiment context
        (vtmp / "src").mkdir()
        (vtmp / "src" / "eval.py").write_text("def run():\n    return 0.91\n")
        (vtmp / ".herdr-loop").mkdir()
        (vtmp / "research").mkdir()
        for ga in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@x"],
                   ["add", "src/eval.py", "scores.csv"], ["commit", "-q", "-m", "add eval script"]):
            H.git(vtmp, *ga)
        sha1 = H.git_head(vtmp)
        (vtmp / ".herdr-loop" / "results.jsonl").write_text(
            json.dumps({"id": "exp-eval", "milestone": "M1", "commit": sha1, "command": "python3 src/eval.py --seed 1",
                        "metrics": {"acc": 0.91}, "artifacts": ["scores.csv"]}) + "\n"
            + json.dumps({"id": "exp-old", "milestone": "M0", "commit": sha1, "metrics": {"acc": 0.42},
                          "artifacts": ["older.csv"]}) + "\n"
        )
        (vtmp / "research" / "claims.jsonl").write_text(
            json.dumps({"id": "eval-works", "milestone": "M1", "status": "supported", "statement": "Eval hits 91%.",
                        "evidence": [{"kind": "result", "ref": "exp-eval"}], "history": []}) + "\n"
            + json.dumps({"id": "old-retracted", "milestone": "M0", "status": "retracted", "statement": "Old broken run.",
                          "evidence": [{"kind": "result", "ref": "exp-old"}], "history": []}) + "\n"
        )
        vcat = H.viz_data_catalog(vtmp)
        exp_by_id = {e["id"]: e for e in vcat["experiments"]}
        check("exp-eval" in exp_by_id and exp_by_id["exp-eval"]["status"] == "supported"
              and "exp-old" in exp_by_id and exp_by_id["exp-old"]["retracted"] is True,
              f"viz_data_catalog classifies supported vs retracted experiments and links artifacts ({exp_by_id})")
        prov_bad = H.audit_viz_provenance(
            vtmp,
            {"title": "Mix", "kind": "data", "sources": ["scores.csv"],
             "series": [{"name": "Current", "experiments": ["exp-eval"], "files": ["scores.csv"], "milestone": "M1"},
                        {"name": "Backfill", "experiments": ["exp-old"], "files": ["older.csv"], "milestone": "M0"}]},
            {}, ["scores.csv", "older.csv"], {"mode": "strict"}, prompt="Compare current tasks", catalog=vcat,
        )
        check(prov_bad["integrity"] == "warning" and len(prov_bad["strict_failures"]) >= 2
              and any("retracted" in w.lower() for w in prov_bad["warnings"])
              and any("multiple milestones" in w.lower() for w in prov_bad["warnings"]),
              f"audit_viz_provenance flags retracted and cross-milestone backfilling in strict mode ({prov_bad['warnings']})")
        prov_omit = H.audit_viz_provenance(
            vtmp,
            {"title": "Clean", "kind": "data", "sources": ["scores.csv"],
             "series": [{"name": "Current", "experiments": ["exp-eval"], "files": ["scores.csv"], "milestone": "M1"}],
             "omitted": [{"item": "Older baseline", "reason": "No comparable run under the current protocol."}]},
            {}, ["scores.csv"], {"mode": "strict"}, prompt="Compare current tasks", catalog=vcat,
        )
        check(prov_omit["integrity"] == "omitted" and not prov_omit["warnings"] and len(prov_omit["omitted"]) == 1,
              f"audit_viz_provenance marks honest omission without warnings ({prov_omit})")
        vl_bad = H.lint_viz_text(
            vtmp,
            {"title": "Results for exp-eval-v3 on D003", "caption": "Read scores.csv for mlp_delta_tol.", "how_to_read": ""},
            {"data": [{"name": "raw_metric_val"}], "layout": {"yaxis": {"title": "mlp_delta_tol"}}},
        )
        vl_ok = H.lint_viz_text(
            vtmp,
            {"title": "Held-out accuracy clears the 85% target",
             "caption": "Current evaluation runs reach 91% held-out accuracy, clearing the 85% bar.",
             "how_to_read": "Each bar shows held-out accuracy for one evaluation run; the dashed line marks the 85% target."},
            {"data": [{"name": "Held-out accuracy"}], "layout": {"yaxis": {"title": "Held-out accuracy (%)"}}},
        )
        check(len(vl_bad["failures"]) >= 3 and not vl_ok["failures"],
              f"lint_viz_text blocks snake_case/paths/IDs/missing how_to_read and passes plain chart text ({vl_bad['failures']}, {vl_ok})")
        # Visualization second-model review: auto-picks another provider, supports 1 warm-session revision round, updates progress steps
        vp_rev = H.viz_progress("review", has_reviewer=True)
        vp_rev2 = H.viz_progress("review2", has_reviewer=True, revised=True, prev_pct=vp_rev["pct"])
        check(any(s["key"] == "review" and s["state"] == "active" for s in vp_rev["steps"])
              and any(s["key"] == "revise" for s in vp_rev2["steps"])
              and vp_rev2["pct"] > vp_rev["pct"],
              f"viz_progress includes Review and Revise steps with monotonic pct ({vp_rev}, {vp_rev2})")
        fb_txt = H.format_viz_review_feedback({"summary": "Missing context.", "issues": [{"area": "caption", "problem": "Vague", "fix": "Add target bar."}]})
        check("Reviewer feedback to address" in fb_txt and "Add target bar." in fb_txt,
              "format_viz_review_feedback formats reviewer issues cleanly")
        vfake = Path(tempfile.mkdtemp(prefix="rl-vrev-"))
        old_path_env = os.environ.get("PATH", "")
        old_xdg_state = os.environ.get("XDG_STATE_HOME")
        old_fake_dir = os.environ.get("FAKE_DIR")
        _vcf = H._config.config_file()
        _orig_vcfg = _vcf.read_text() if _vcf.exists() else None
        try:
            os.environ["PATH"] = f"{code / 'fake-herdr'}{os.pathsep}{old_path_env}"
            os.environ["XDG_STATE_HOME"] = str(vfake / "state")
            os.environ["FAKE_DIR"] = str(vfake / "fake")
            (vfake / "fake").mkdir(parents=True, exist_ok=True)
            H._config.update_user_config({"DATAVIZ_MODEL": "claude:opus", "DATAVIZ_REVIEW_MODEL": ""})
            b_mod, r_mod = H.viz_models()
            check(b_mod and r_mod and b_mod["kind"] == "claude" and r_mod["kind"] != "claude",
                  f"viz_models auto-selects a reviewer from a different provider than the builder ({b_mod}, {r_mod})")
            it_rev, chosen_rev, err_rev = H.create_viz_job(vtmp, "Plot M1 accuracy (needs-viz-review)")
            check(bool(it_rev) and not err_rev, f"create_viz_job creates a Visualization review test job ({err_rev})")
            run_res = H.run_viz_job(vtmp, it_rev["id"], "Plot M1 accuracy (needs-viz-review)", chosen_rev, env=dict(os.environ))
            item_after = H.viz_item_view(vtmp, it_rev["id"])
            vcalls = [json.loads(l) for l in (vfake / "fake" / "viz-calls.jsonl").read_text().splitlines() if l.strip()]
            rcalls = [json.loads(l) for l in (vfake / "fake" / "viz-review-calls.jsonl").read_text().splitlines() if l.strip()]
            check(run_res.get("ok") and len(vcalls) == 2 and vcalls[1]["review_revise"] and bool(vcalls[1]["session"])
                  and len(rcalls) == 2 and rcalls[0]["kind"] != "claude" and not rcalls[0]["pass"] and rcalls[1]["pass"]
                  and bool(rcalls[1]["session"]) and (item_after.get("review") or {}).get("pass") is True
                  and (item_after.get("review") or {}).get("rounds") == 2
                  and "(revised)" in item_after.get("title", ""),
                  f"Visualization reviewer runs on another provider, triggers 1 warm-session revision, and confirms pass ({vcalls}, {rcalls}, {item_after.get('review')})")
        finally:
            if _orig_vcfg is None:
                _vcf.unlink(missing_ok=True)
            else:
                _vcf.write_text(_orig_vcfg)
            H._config._load_user_config()
            H.reload_config()
            os.environ["PATH"] = old_path_env
            if old_xdg_state is None:
                os.environ.pop("XDG_STATE_HOME", None)
            else:
                os.environ["XDG_STATE_HOME"] = old_xdg_state
            if old_fake_dir is None:
                os.environ.pop("FAKE_DIR", None)
            else:
                os.environ["FAKE_DIR"] = old_fake_dir
            shutil.rmtree(vfake, ignore_errors=True)
        tr = H.code_tree(vtmp)
        tpaths = [f["path"] for f in tr["files"]]
        check("src/eval.py" in tpaths and ".env" not in tpaths and ".herdr-loop/results.jsonl" not in tpaths,
              f"code_tree lists project code while hiding .env and .herdr-loop ({tpaths})")
        cf = H.code_file(vtmp, "src/eval.py")
        check(cf["lang"] == "python" and any(r["id"] == "exp-eval" for r in cf["refs"]) and len(cf["commits"]) == 1,
              "code_file returns language, experiment backlinks, and file commit history")
        try:
            H.code_file(vtmp, ".env")
            env_blocked = False
        except PermissionError:
            env_blocked = True
        check(env_blocked, "code_file blocks .env secret files")
        cm = H.code_commit(vtmp, sha1)
        eval_c = next((f for f in cm["files"] if f["path"] == "src/eval.py"), None)
        check(eval_c is not None and eval_c["ranges"] == [[1, 2]],
              f"code_commit extracts exact changed line ranges per file ({eval_c})")
        cctx = H.code_context(vtmp, "claim", "eval-works")
        check(cctx["primary_file"] == "src/eval.py" and cctx["primary_lines"] == [[1, 2]]
              and any(c["sha"] == sha1 for c in cctx["commits"]),
              f"code_context traces a claim through its experiment to the script, commit, and changed lines ({cctx['primary_file']})")
    finally:
        shutil.rmtree(vtmp, ignore_errors=True)

    # Storage hygiene, adaptive monitoring, safe cleanups, and prior-work backfill detection
    stmp = Path(tempfile.mkdtemp(prefix="sloop-storage-"))
    ext_dir = Path(tempfile.mkdtemp(prefix="sloop-ext-"))
    try:
        (ext_dir / "huge.bin").write_bytes(b"x" * (4 * 1024 * 1024))
        (stmp / "README.md").write_text("# Demo\n")
        for gargs in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@e"],
                      ["add", "-A"], ["commit", "-q", "-m", "init"]):
            subprocess.run(["git", *gargs], cwd=stmp, check=True, capture_output=True)
        pw0 = H.repo_prior_work(stmp)
        check(not pw0["has_prior_work"] and not pw0["needs_backfill"],
              f"fresh single-commit repo is not flagged as having prior work ({pw0})")
        # Add prior agentic work: extra commits, CLAUDE.md, results/, and a symlink to ext_dir (must never be followed)
        (stmp / "CLAUDE.md").write_text("# Repo conventions\n- Always run 3 seeds.\n")
        (stmp / "results").mkdir()
        (stmp / "results" / "summary.json").write_text('{"acc": 0.91}\n')
        os.symlink(ext_dir, stmp / "linked_data")
        for gargs in (["add", "CLAUDE.md", "results/summary.json"], ["commit", "-q", "-m", "prior experiment"]):
            subprocess.run(["git", *gargs], cwd=stmp, check=True, capture_output=True)
        pw1 = H.repo_prior_work(stmp)
        check(pw1["has_prior_work"] and pw1["needs_backfill"] and "CLAUDE.md" in pw1["agent_docs"]
              and "results" in pw1["result_dirs"] and pw1["commits"] == 2,
              f"repo with prior commits, CLAUDE.md, and results/ is flagged for backfill ({pw1})")
        # Register a retired, clean working copy with the previous run.
        t2_wd = stmp / ".herdr-loop" / "teams" / "t2"
        H.git(stmp, "worktree", "add", "--quiet", "-b", "loop/test-t2", str(t2_wd), "main")
        H.save_json(stmp / ".herdr-loop/state.json", dict(run_id="test", branch="main", teams={
            "t2": dict(active=False, workdir=".herdr-loop/teams/t2", branch="loop/test-t2")}))
        (t2_wd / ".herdr-loop" / "steps" / "0001").mkdir(parents=True)
        (t2_wd / ".herdr-loop" / "steps" / "0001" / "coder.md").write_text("step 1 report\n")
        # Create uncompressed archived run + 8 slide versions + rotated log
        run_old = stmp / ".herdr-loop" / "archive" / "run-20261201-1200"
        (run_old / "steps" / "0001").mkdir(parents=True)
        (run_old / "NOTEBOOK.md").write_text("# Old notebook\n")
        (run_old / "steps" / "0001" / "coder.md").write_text("hello " * 2000)
        sv_dir = stmp / ".herdr-loop" / "slides" / "versions"
        sv_dir.mkdir(parents=True)
        for i in range(1, 9):
            (sv_dir / f"v{i:03d}.html").write_text(f"<section>v{i}</section>\n" * 50)
        (stmp / ".herdr-loop" / "logs").mkdir(parents=True)
        (stmp / ".herdr-loop" / "logs" / "loop.log.1").write_text("old log\n" * 200)
        scan = H.storage_scan(stmp, force=True, active_teams=set(), checkpoint=0, record_history=True)
        check(scan["ok"] and scan["buckets"]["project_bytes"] < 1024 * 1024
              and any(r["team"] == "t2" and r["clean_safe"] for r in scan["retired_teams"]),
              f"storage_scan ignores symlink targets and detects clean retired worktree t2 ({scan['buckets']})")
        # Clean retired team worktree, compress old run (keeping NOTEBOOK.md readable), prune slide versions & logs
        r_clean = H.storage_clean(stmp, "retired_teams", active_teams=set(), main_branch="main")
        check(r_clean["ok"] and not t2_wd.exists() and any((stmp / ".herdr-loop" / "archive").glob("team-t2-*.tar.gz")),
              "retired clean worktree is archived and removed safely")
        c_run = H.compress_uncompressed_runs(stmp)
        check(c_run["compressed"] == ["run-20261201-1200"] and (run_old / "NOTEBOOK.md").exists()
              and (run_old / "files.tar.gz").exists() and not (run_old / "steps").exists(),
              f"compress_uncompressed_runs packs bulky dirs while keeping NOTEBOOK.md directly readable ({c_run})")
        sv = next(c for c in H.storage_scan(stmp, force=True, active_teams=set())["cleanables"]
                  if c["action"] == "old_slide_versions")
        check(len(sv["items"]) == 8 and sv["keep"] == 5 and sv["keep_min"] == 2
              and sv["bytes"] == sum(it["bytes"] for it in sv["items"][:3]),
              f"the scan sizes each slide version, so the dialog can price any keep count ({sv['bytes']}, {len(sv['items'])})")
        r_sl = H.storage_clean_many(stmp, [{"action": "old_slide_versions", "keep": 7}], active_teams=set())
        check(r_sl["ok"] and len(list(sv_dir.glob("v*.html"))) == 7 and (sv_dir / "v002.html").exists(),
              "several cleanups run together, each keeping the newest N it was given")
        H.storage_clean_many(stmp, [{"action": "old_slide_versions", "keep": 0}], active_teams=set())
        check(len(list(sv_dir.glob("v*.html"))) == 2, "slide versions never go below 2, whatever keep count is sent")
        for i in range(1, 9):
            (sv_dir / f"v{i:03d}.html").write_text(f"<section>v{i}</section>\n" * 50)
        r_sl = H.storage_clean(stmp, "old_slide_versions", active_teams=set())
        check(r_sl["ok"] and len(list(sv_dir.glob("v*.html"))) == 5,
              "old_slide_versions cleanup keeps the 5 newest slide versions")
        r_lg = H.storage_clean(stmp, "old_logs", active_teams=set())
        check(r_lg["ok"] and not (stmp / ".herdr-loop" / "logs" / "loop.log.1").exists(),
              "old_logs cleanup deletes rotated backup logs")
        (stmp / ".herdr-loop" / "logs" / "loop.log.2").write_text("old log\n")
        r_mix = H.storage_clean_many(stmp, [{"action": "no_such_cleanup"}, {"action": "old_logs"}], active_teams=set())
        check(r_mix["ok"] and len(r_mix["errors"]) == 1 and "storage" in r_mix
              and not (stmp / ".herdr-loop" / "logs" / "loop.log.2").exists(),
              f"one cleanup failing doesn't stop or hide the others ({r_mix['errors']}, {r_mix['msg']})")
        loose = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=stmp, input="what an agent's commit is writing\n",
                               capture_output=True, text=True).stdout.strip()
        H.storage_clean(stmp, "git_gc", active_teams=set())
        check(H.git(stmp, "cat-file", "-t", loose).strip() == "blob",
              "compacting git's history keeps objects nothing points to yet (no --prune=now)")
        # Per-project soft budget triggers over_budget alert + agent disk notice
        (stmp / "runs").mkdir()
        (stmp / "runs" / "big.bin").write_bytes(b"0" * (12 * 1024 * 1024))
        H.set_project_budget(stmp, 0.01)
        scan_over = H.storage_scan(stmp, force=True, active_teams=set())
        check(any(a["code"] == "over_budget" for a in scan_over["alerts"])
              and "Disk space notice" in H.disk_notice_for_agent(stmp),
              f"per-project soft budget triggers over_budget alert and agent disk notice ({scan_over['alerts']})")
        H.set_project_budget(stmp, 0)
        # Large tracked file detection & log rotation helper
        (stmp / "tracked_big.bin").write_bytes(b"z" * (2 * 1024 * 1024))
        H.git(stmp, "add", "tracked_big.bin")
        H.git(stmp, "commit", "-q", "-m", "add big")
        big_t = H.find_large_tracked_files(stmp, min_mb=1)
        big_c = H.large_commit_files(stmp, "HEAD~1", "HEAD", min_mb=1)
        check(any(x["path"] == "tracked_big.bin" for x in big_t) and any(x["path"] == "tracked_big.bin" for x in big_c),
              f"large tracked files and large commits are detected cleanly ({big_t}, {big_c})")
        rot_f = stmp / ".herdr-loop" / "logs" / "app-test.log"
        rot_f.write_bytes(b"a" * 5000)
        H.rotate_file_if_large(rot_f, max_bytes=1000)
        check(not rot_f.exists() and rot_f.with_name("app-test.log.1").exists(),
              "rotate_file_if_large rotates oversized append-only logs")
        # c00 card includes backfill instructions when prior work exists
        (stmp / "research").mkdir()
        (stmp / "research" / "OBJECTIVE.md").write_text("# Scientific objective\n## The question\nDoes X beat Y?\n")
        (stmp / "research" / "MILESTONES.md").write_text("# Milestones\n\n## M1: Baseline\n- Status: done\n- Objective: Done.\n- Done when:\n  - Beat 0.8\n")
        dummy_st = H.base_state("test", stmp, "t", "main", [], [], 5)
        dummy_loop = H.Loop(H.Paths(stmp), dummy_st, types.SimpleNamespace(wait_poll_sec=60))
        dummy_loop.add_team("t1")
        dummy_loop.st["teams"]["t1"]["active"] = True
        dummy_loop.st["checkpoint"] = {"id": 0, "reason": "start of the run", "stage": "reviews"}
        sci_c0 = dummy_loop.cp_review_card("t1", "science", 0, True)
        pl_c0 = dummy_loop.planner_card(0, True)
        check("Backfill prior work" in sci_c0 and "CLAUDE.md" in sci_c0
              and "Backfill existing repository progress" in pl_c0 and "MILESTONE_CHECK" in pl_c0 and "prior" in pl_c0
              and "FINDING_" not in pl_c0,
              "c00 science reviewer and planner cards instruct backfilling claims, criterion marks, and results.jsonl")
    finally:
        shutil.rmtree(stmp, ignore_errors=True)
        shutil.rmtree(ext_dir, ignore_errors=True)

    # structured Standing Rules (NOTES.md): multi-line parsing, title extraction, auto-splitting pasted bullets
    sample_notes = (
        "# Standing instructions from the human\n\n"
        "- (2026-12-15) **Unity cluster:** Use Slurm arrays for multi-seed runs.\n"
        "  - Keep short runs local on Mac.\n"
        "  - Cap at 4 GPUs and clean up temp files.\n"
        "- (2026-12-15, through the planner) Always report three seeds.\n"
    )
    items = H.parse_notes_items(sample_notes)
    check(len(items) == 2 and items[0]["title"] == "Unity cluster" and items[0]["collapsible"]
          and "Cap at 4 GPUs" in items[0]["body"] and items[1]["by"] == "planner" and not items[1]["collapsible"],
          f"parse_notes_items preserves multi-line rules and extracts bold titles ({items})")
    split_in = H.split_note_input("- **Seeds:** Report 3 seeds\n- **Split:** Keep test set untouched")
    check(len(split_in) == 2 and "Seeds" in split_in[0] and "Split" in split_in[1],
          f"split_note_input splits pasted top-level bullets into separate rules ({split_in})")
    fmt_blk = H.format_note_block("**Compute:** Prefer local Mac\n- Under 10 min stays local", date="2026-12-15", by="you")
    check(fmt_blk.startswith("- (2026-12-15) **Compute:**") and "\n  - Under 10 min stays local" in fmt_blk,
          f"format_note_block preserves multi-line indentation ({fmt_blk!r})")

    # without a record, PROTOCOL.md stays completely free of project-record instructions
    class Fake:
        st = {"goal_files": ["README.md"]}
        N = 5

        def record_on(self):
            return False
    a = Fake()
    a.rules = H.load_rules()
    pt_no_rec = H.protocol_text(a)
    check("## Who's who" in pt_no_rec and "## CODER" in pt_no_rec and "## PLANNER" in pt_no_rec
          and not any(w in pt_no_rec for w in ("## The project record", "CLAIMS.md", "MILESTONES.md", "CLAIM_NEW", "FINDING_SET")),
          "without a record, PROTOCOL.md omits all project-record, milestone, claim and finding rules")
    r = H.load_rules()
    check(not r["missing"] and "**A milestone is an outcome" in r["goals_milestones"] and "<!--" not in r["goals_milestones"],
          "the rules include how to write the objective and milestones")

    class FakeRec(Fake):
        def milestones(self):
            return H.parse_milestones(MILESTONES)

        def record_on(self):
            return True
    f = FakeRec()
    f.rules = r
    text = H.protocol_text(f)
    check(text.index("### How to write the objective and milestones") > text.index("## PLANNER")
          and text.index("### How to write the objective and milestones") < text.index("## The project record"),
          "with a record, the planner's part of the rulebook says how to write milestones")

    # the reporter: a run whose reporter was another tool gets a new one of the configured kind, under a new name
    rep_spec = H.resolve_role_spec("reporter")
    rep_kind, rep_args = rep_spec["kind"], list(rep_spec.get("args") or [])
    other_kind = "agy" if rep_kind != "agy" else "claude"

    class FakeLoop:
        def __init__(self, kind):
            self.lock, self.agents, self.events, self.groups = threading.RLock(), {}, [], []
            self.st = {"prefix": "x", "agents": {} if kind is None else {"reporter": {
                "name": "x-reporter", "kind": kind, "args": rep_args if kind == rep_kind else [],
                "role": "reporter", "team": None, "fresh": False, "turns": 3, "pane": "p1"}}}
            self.repo = code

        def save(self):
            pass

        def ev(self, msg):
            self.events.append(msg)

        def ensure_group(self, agents, label, cwd):
            self.groups.append([a.name for a in agents])
    for kind, name, note in ((None, "x-reporter", False), (rep_kind, "x-reporter", False), (other_kind, f"x-reporter-{rep_kind}", True)):
        f = FakeLoop(kind)
        f.rebuild_agents = lambda f=f: H.Loop.rebuild_agents(f)
        a = H.Loop.ensure_reporter(f)
        check(a.kind == rep_kind and a.name == name and f.groups == [[name]]
              and (f.st["agents"]["reporter"]["pane"] is None) == (kind != rep_kind)
              and any(f"instead of {other_kind}" in e for e in f.events) == note,
              f"the reporter, {'in a new run' if kind is None else 'after ' + ('an ' if kind == 'agy' else 'a ') + kind + ' one'}: {name}"
              + (", and the old one's pane is named" if note else ""))

    # team merges: an untracked file in the main checkout doesn't block one; a tracked change does; a merge that
    # would overwrite an untracked file is skipped (and retried at the next checkpoint), not sent to t1 as a conflict
    class FakeMerge:
        def __init__(self, repo):
            self.repo, self.lock, self.events = repo, threading.RLock(), []
            self.st = {"branch": "main", "teams": {
                "t1": {"workdir": ".", "integrate": []},
                "t2": {"active": True, "workdir": f"{H.LOOP}/teams/t2", "branch": "loop/r-t2", "workstream": "ws"}}}

        def ev(self, msg):
            self.events.append(msg)
    for name in ("can_parallel", "team", "team_dir", "sync_clone", "active_teams"):
        setattr(FakeMerge, name, getattr(H.Loop, name))

    def merge_case(tmp: Path, setup):
        repo = tmp / "main"
        repo.mkdir()
        (repo / "a.txt").write_text("a\n")
        for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@x"],
                     ["add", "-A"], ["commit", "-q", "-m", "init"]):
            H.git(repo, *args)
        H.add_git_exclude(repo, [f"{H.LOOP}/"])
        wd = repo / H.LOOP / "teams" / "t2"
        subprocess.run(["git", "clone", "-q", str(repo), str(wd)], check=True, capture_output=True)
        (wd / "new.txt").write_text("from the team\n")
        for args in (["config", "user.name", "t"], ["config", "user.email", "t@x"], ["add", "-A"],
                     ["commit", "-q", "-m", "team work"]):
            H.git(wd, *args)
        setup(repo)
        f, cp = FakeMerge(repo), {}
        H.Loop.merge_teams(f, cp)
        return repo, f, " ".join(cp["merge_notes"])

    with tempfile.TemporaryDirectory() as t:
        repo, f, notes = merge_case(Path(t), lambda r: (r / "notes.txt").write_text("mine\n"))
        check("was merged" in notes and (repo / "new.txt").exists() and (repo / "notes.txt").read_text() == "mine\n",
              "a team's work merges with an untracked file in the main checkout, which stays as it was")
    with tempfile.TemporaryDirectory() as t:
        repo, f, notes = merge_case(Path(t), lambda r: (r / "a.txt").write_text("edited\n"))
        check("uncommitted changes" in notes and not (repo / "new.txt").exists()
              and (repo / "a.txt").read_text() == "edited\n", "a tracked change in the main checkout still blocks a merge")
    with tempfile.TemporaryDirectory() as t:
        repo, f, notes = merge_case(Path(t), lambda r: (r / "new.txt").write_text("mine\n"))
        check("already in the main checkout" in notes and (repo / "new.txt").read_text() == "mine\n"
              and not f.st["teams"]["t1"]["integrate"] and not (repo / ".git" / "MERGE_HEAD").exists(),
              "a merge that would overwrite an untracked file is skipped, not sent to t1 as a conflict")

    # commit_summaries (a snapshot's commits, in two git calls) says what commit_diff says, merges included
    with tempfile.TemporaryDirectory() as t:
        repo = Path(t)
        for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@x"]):
            H.git(repo, *args)
        for i, (branch, f) in enumerate([("main", "a.txt"), ("side", "b.txt"), ("main", "c.txt")]):
            if i == 1:
                H.git(repo, "checkout", "-q", "-b", "side")
            elif i == 2:
                H.git(repo, "checkout", "-q", "main")
            (repo / f).write_text(f"{f}\n")
            H.git(repo, "add", "-A")
            H.git(repo, "commit", "-q", "-m", f"add {f}")
        H.git(repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
        shas = H.git(repo, "log", "--all", "--format=%h").split()
        got = H.commit_summaries(repo, shas + ["deadbeef", "a.txt"])
        same = all({k: got[s][k] for k in ("sha", "short", "author", "date", "subject", "stat")}
                   == {k: H.commit_diff(repo, s)[k] for k in ("sha", "short", "author", "date", "subject", "stat")}
                   for s in shas)
        check(sorted(got) == sorted(shas) and same and "b.txt" in got[shas[0]]["stat"],
              "commit summaries, for many commits at once, match commit_diff's (a merge's files included)")

    # the Explorer's plain words (sloop/plain.py): written for the pieces whose record text changed, reviewed, and
    # sent back for rewriting when the reviewer doesn't pass them
    PL = sys.modules["sloop.plain"]
    rv = {"goals": "# Objective\n\n## Question\nDoes the new loss beat the baseline?\n",
          "milestones": [{"id": "M1", "title": "A baseline", "status": "active", "objective": "Measure it.",
                          "stands": "Halfway.", "done_when": ["three seeds", "no leakage"],
                          "checks": [{"state": "met", "why": "3 of 3 seeds"}, None],
                          "findings": ["f1", "f-gone"], "claims": ["c1", "c2", "c-old"]}],
          "findings": {"f1": {"statement": "The baseline holds.", "why": "It's the bar.", "status": "established",
                              "claims": ["c1"], "dropped": False},
                       "f-gone": {"statement": "Dropped one.", "why": "", "status": "dropped", "claims": [], "dropped": True}},
          "claims": {"c1": {"statement": "It reaches 90%.", "status": "supported",
                            "history": [{"status": "supported", "why": "Two runs agree."}],
                            "evidence": [{"kind": "file", "ref": "a.txt", "shows": "the first run's log"},
                                         {"kind": "commit", "ref": "abc1234"}]},
                     "c2": {"statement": "It's stable.", "status": "proposed", "history": [], "evidence": []},
                     "c-old": {"statement": "Withdrawn.", "status": "retracted", "history": [], "evidence": []}},
          "unlinked": {"claims": []}}
    srcs = PL.plain_sources(rv)
    check([s[0] for s in srcs] == ["ms:M1", "cl:c1", "cl:c2"] and srcs[1][2]["evidence"] == [
        {"i": 0, "kind": "file", "shows": "the first run's log"}] and srcs[1][2]["status_reason"] == "Two runs agree."
          and srcs[0][2]["done_when"][1] == {"criterion": "no leakage", "state": "", "note": ""},
          "plain words cover each milestone and claim in the Explorer's order (not dropped or withdrawn ones)")
    check(PL._json_block("Here:\n```json\n{\"items\": {}}\n```\nDone.") == {"items": {}} and PL._json_block("no json") == {},
          "a model's JSON reply is found inside its text")
    calls = []
    cold_cwds = []

    def fake(model, prompt, repo, env, on_proc, is_stopped, what, never_pass=False, fail_write=False, dirty_once=False):
        pieces = json.loads(re.findall(r"```json\n(.*?)\n```", prompt, re.S)[-1])
        if "# Plain words cold read" in prompt:
            role = "cold_read"
            cold_cwds.append((repo, sorted(p.name for p in Path(repo).iterdir()), any("record" in x for x in pieces)))
            calls.append((model["name"], role, [x["key"] for x in pieces]))
            return {"items": {x["key"]: {"answers": ["clear point", "solid check", "moderate confidence"], "stuck_terms": []}
                              for x in pieces}}, ""
        role = "review" if "# Plain words review" in prompt else "write"
        calls.append((model["name"], role, [x["key"] for x in pieces]))
        if role == "write":
            if fail_write:
                return {}, "the writer timed out"
            out = {}
            for x in pieces:
                r = x["record"]
                if dirty_once and x["key"] == "cl:c1" and not x.get("notes"):
                    it = {"gist": "See scripts/run_eval.py and eid 1f33a29ea201 in P026.", "why": "Simply."}
                else:
                    it = {"gist": ("Clearer: " if x.get("notes") else "") + (r.get("title") or r.get("statement")), "why": "Simply."}
                if x["kind"] == "milestone":
                    it.update(stands="Half done.", checks=[{"what": "Repeat it three times", "how": "Done."}])
                if x["kind"] == "claim":
                    it["evidence"] = {"0": "The first run reached 90%.", "7": "not a real entry"}
                out[x["key"]] = it
            return {"items": out, "glossary": [{"term": "seed", "definition": "A starting number for randomness."}]}, ""
        return {"items": {x["key"]: ({"pass": False, "answerable": 2, "clarity": 3, "notes": "Say what 90% is of."}
                                     if x["key"] == "cl:c1" and (never_pass or "Clearer" not in x["plain"]["gist"])
                                     else {"pass": True, "answerable": 5, "clarity": 5, "accurate": True})
                          for x in pieces}}, ""
    old_rv, old_models, old_cold = PL.record_view, PL.plain_models, H._config.PLAIN_COLD_READ
    PL.record_view = lambda repo: rv
    PL.plain_models = lambda: ({"name": "W", "kind": "claude"}, {"name": "R", "kind": "codex"})
    H._config.PLAIN_COLD_READ = True
    try:
        with tempfile.TemporaryDirectory() as t:
            repo = Path(t)
            res = PL.generate_plain(repo, call=fake)
            st = json.loads((repo / H.LOOP / "plain.json").read_text())
            c1 = st["items"]["cl:c1"]
            check(res["ok"] and res["written"] == 3 and res["sent_back"] == 1
                  and [c[1] for c in calls] == ["write", "cold_read", "review", "write", "review"]
                  and calls[0][0] == "W" and calls[1][0] == "R" and calls[2][0] == "R"
                  and calls[3][2] == ["cl:c1"] and c1["plain"]["gist"].startswith("Clearer") and c1["review"]["pass"]
                  and c1["review"]["rounds"] == 2 and c1["plain"]["evidence"] == {"0": "The first run reached 90%."}
                  and st["items"]["ms:M1"]["plain"]["checks"] == [{"what": "Repeat it three times", "how": "Done."}, {"what": "", "how": ""}]
                  and not (repo / H.LOOP / "plain.busy").exists(),
                  f"a writer writes them, a second model cold-reads on round 0 and reviews them, and revision skips redundant cold read ({res}, {calls})")
            check(cold_cwds and all(Path(cwd) != repo and entries == [] and not saw_rec for cwd, entries, saw_rec in cold_cwds),
                  f"Milestones cold read runs in an empty scratch folder with zero record text ({cold_cwds})")
            check(PL._plain_cli_command("claude", [], "hi", repo)[-2:] == ["--tools", ""],
                  "plain-language Claude CLI invocations disable built-in file tools for fast single-turn completions")
            # Shared read-only session resume CLI builders & session-id parsers
            BR = sys.modules["sloop.briefing"]
            c_cmd = BR._cli_command("claude", [], "hi", repo, session="s-cl", no_tools=True)
            x_cmd = BR._cli_command("codex", [], "hi", repo, session="s-cx")
            a_cmd = BR._cli_command("agy", [], "hi", repo, session="s-ag")
            check("--resume" in c_cmd and "s-cl" in c_cmd and c_cmd[-2:] == ["--tools", ""]
                  and x_cmd[:3] == ["codex", "exec", "resume"] and x_cmd[-2:] == ["s-cx", "hi"]
                  and "--conversation" in a_cmd and "s-ag" in a_cmd,
                  f"read-only CLI builder supports session resume across Claude, Codex, and Antigravity ({c_cmd}, {x_cmd}, {a_cmd})")
            check(BR._parse_cli_output_session("claude", json.dumps({"result": "ok", "session_id": "s1"})) == ("ok", "s1", "")
                  and BR._parse_cli_output_session("codex", json.dumps({"type": "thread.started", "thread_id": "t1"}) + "\n"
                                                   + json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "hi", "phase": "final_answer"}})) == ("hi", "t1", "")
                  and BR._parse_cli_output_session("agy", json.dumps({"response": "yo", "conversation_id": "c1", "status": "SUCCESS"})) == ("yo", "c1", ""),
                  "read-only output parser extracts session/thread/conversation IDs for resume")
            # 5 numbers in a field is an advisory warning (not a hard block), while 8+ numbers is a blocking dump
            f5, w5 = PL.lint_plain_text("Across 20 pairs, 12 stayed, 8 flipped, 0.29 margin, 3 seeds.", set(), set(), {}, numbers_max=4)
            f8, _ = PL.lint_plain_text("Scores: 1, 2, 3, 4, 5, 6, 7, 8.", set(), set(), {}, numbers_max=4)
            check(not f5 and w5 and f8,
                  f"5 numbers in one field is a soft warning while 8+ numbers blocks as a dump ({f5}, {w5}, {f8})")
            check(any(g.get("term") == "seed" for g in sys.modules["sloop.glossary"].load_project_glossary(repo)),
                  "terms the writer needed go into the hover glossary")
            v = PL.plain_view(repo, rv)
            check(v["stale"] == 0 and set(v["items"]) == {"ms:M1", "cl:c1", "cl:c2"} and v["busy"] is None,
                  "the Explorer gets every piece's plain words")
            calls.clear()
            check(PL.generate_plain(repo, call=fake)["written"] == 0 and not calls, "nothing changed, so nothing is rewritten")
            # Pre-review automatic lint-fix pass catches internal names/paths on ONLY the failing piece
            calls.clear()
            res_lint = PL.generate_plain(repo, call=lambda *a: fake(*a, dirty_once=True), force=True)
            check(res_lint["ok"] and [c[1] for c in calls][:4] == ["write", "write", "cold_read", "review"]
                  and calls[1][2] == ["cl:c1"],
                  f"pre-review lint catches internal IDs/paths and runs a targeted fix pass on only the failing piece ({calls})")
            # PLAIN_COLD_READ = False skips cold read cleanly
            H._config.PLAIN_COLD_READ = False
            calls.clear()
            res_force = PL.generate_plain(repo, call=fake, force=True)
            check(res_force["ok"] and res_force["written"] == 3
                  and [c[1] for c in calls] == ["write", "review", "write", "review"],
                  f"PLAIN_COLD_READ=False skips the blind cold read cleanly ({calls})")
            H._config.PLAIN_COLD_READ = True
            # Active-milestone-first priority + scoped single-milestone rewrite + parallel chunk execution
            rv_prio = {
                "goals": rv["goals"],
                "milestones": [
                    {"id": "M0", "title": "Early setup", "status": "done", "objective": "Set up.", "stands": "",
                     "done_when": [], "progress": {}, "findings": [], "claims": ["c_m0"]},
                    {"id": "M1", "title": "Active milestone", "status": "active", "objective": "Prove it.", "stands": "",
                     "done_when": [], "progress": {}, "findings": [], "claims": [f"c_m1_{i}" for i in range(9)]},
                    {"id": "M2", "title": "Later work", "status": "planned", "objective": "Follow up.", "stands": "",
                     "done_when": [], "progress": {}, "findings": [], "claims": ["c_m2"]},
                ],
                "findings": {},
                "claims": {
                    "c_m0": {"statement": "Setup ready.", "status": "supported", "history": [], "evidence": []},
                    "c_m2": {"statement": "Planned work.", "status": "proposed", "history": [], "evidence": []},
                    **{f"c_m1_{i}": {"statement": f"Claim {i} holds.", "status": "supported", "history": [], "evidence": []} for i in range(9)},
                },
                "unlinked": {"claims": []},
            }
            prio_keys = [k for k, *_ in PL._prioritize_todo(PL.plain_sources(rv_prio), rv_prio)]
            check(prio_keys[0] == "ms:M1" and prio_keys[-2:] == ["ms:M0", "cl:c_m0"],
                  f"active milestones are prioritized ahead of planned and done milestones ({prio_keys})")
            # Parallel multi-chunk + scoped milestone="M2" test
            PL.record_view = lambda _r: rv_prio
            p_calls, p_lock = [], threading.Lock()
            def fake_par(model, prompt, rp, env, on_proc, is_stopped, what):
                pcs = json.loads(re.findall(r"```json\n(.*?)\n```", prompt, re.S)[-1])
                role = "cold_read" if "# Plain words cold read" in prompt else ("review" if "# Plain words review" in prompt else "write")
                with p_lock:
                    p_calls.append((role, [x["key"] for x in pcs], threading.get_ident()))
                if role == "cold_read":
                    return {"items": {x["key"]: {"answers": ["ok"], "stuck_terms": []} for x in pcs}}, ""
                if role == "review":
                    return {"items": {x["key"]: {"pass": True, "answerable": 5, "clarity": 5, "accurate": True} for x in pcs}}, ""
                return {"items": {x["key"]: {"gist": "Plain summary for this item.", "why": "Why it matters."} for x in pcs}}, ""
            with tempfile.TemporaryDirectory() as pt:
                prepo = Path(pt)
                res_all = PL.generate_plain(prepo, call=fake_par, force=True, max_workers=3)
                check(res_all["ok"] and res_all["written"] == 14
                      and len([c for c in p_calls if c[0] == "write"]) >= 2,
                      f"multi-chunk plain rewrite runs chunks cleanly and writes all 14 items ({res_all}, {len(p_calls)} calls)")
                p_calls.clear()
                res_scoped = PL.generate_plain(prepo, call=fake_par, force=True, milestone="M2", max_workers=3)
                write_keys = [k for r, ks, _ in p_calls if r == "write" for k in ks]
                check(res_scoped["ok"] and res_scoped["written"] == 2 and set(write_keys) == {"ms:M2", "cl:c_m2"}
                      and len(json.loads((prepo / H.LOOP / "plain.json").read_text())["items"]) == 14,
                      f"scoped milestone='M2' rewrites ONLY M2 while preserving all other milestones ({res_scoped}, {write_keys})")
                # Checkpoint-and-resume across app close (force=True rewrite interrupted at start of chunk 2)
                stop_flag = [False]
                write_chunks = [0]
                def fake_par_int(model, prompt, rp, env, on_proc, is_stopped, what):
                    if "# Plain words (read-only)" in prompt:
                        write_chunks[0] += 1
                        if write_chunks[0] >= 2:
                            stop_flag[0] = True
                            return {}, "Stopped."
                    return fake_par(model, prompt, rp, env, on_proc, is_stopped, what)
                p_calls.clear()
                res_int = PL.generate_plain(prepo, call=fake_par_int, force=True, max_workers=1,
                                            is_stopped=lambda: stop_flag[0], keep_job_on_stop=lambda: True)
                rjob = PL.resumable_plain_job(prepo)
                check(not res_int["ok"] and res_int["written"] == 8 and res_int.get("resumable") is True
                      and rjob and len(rjob["done_keys"]) == 8 and len(rjob["pending_keys"]) == 6
                      and rjob["pid"] == 0,
                      f"app-close interruption saves plain-job.json with finished chunk done and remaining keys pending ({res_int}, {rjob})")
                p_calls.clear()
                res_res = PL.generate_plain(prepo, trigger="resume", call=fake_par, resume=True, max_workers=3)
                resumed_write_keys = [k for r, ks, _ in p_calls if r == "write" for k in ks]
                check(res_res["ok"] and res_res["written"] == 6
                      and set(resumed_write_keys) == set(rjob["pending_keys"])
                      and not PL.plain_job_file(prepo).exists(),
                      f"resume=True finishes ONLY the remaining 6 pending keys without redoing finished chunks ({res_res}, {resumed_write_keys})")
                # Explicit user Stop (keep_job_on_stop=False) clears plain-job.json so it never auto-resumes
                stop_flag[0], write_chunks[0] = False, 0
                res_ustop = PL.generate_plain(prepo, call=fake_par_int, force=True, max_workers=1,
                                              is_stopped=lambda: stop_flag[0], keep_job_on_stop=lambda: False)
                check(not res_ustop["ok"] and not res_ustop.get("resumable")
                      and not PL.plain_job_file(prepo).exists() and PL.resumable_plain_job(prepo) == {},
                      f"explicit user Stop clears plain-job.json so stopped runs do not auto-resume ({res_ustop})")
            PL.record_view = lambda _r: rv
            sys.modules["sloop.slides_story"].write_story(
                repo,
                "# Story\n\n## Running examples\n- Year prompts like 1732 to 17__.\n\n"
                "## Terms\n- **logit**: raw preference score.\n\n"
                "## Keep out of the main story\n- Internal script flags.\n",
            )
            ctx_txt = PL._context(repo, rv)
            check("1732 to 17__" in ctx_txt and "raw preference score" in ctx_txt and "Internal script flags" in ctx_txt,
                  "Milestones plain-language context shares running examples and terms from story.md")
            # Request lint & lint-triggered plain-language rewrite
            clean_req = "### The Crux\nChoose whether to run three seeds or one.\n### Options\n1. **Three seeds** — Safer.\n2. **One seed** — Faster."
            rw_clean = PL.rewrite_request_plain(repo, clean_req, kind="question", call=lambda *a: ("SHOULD NOT RUN", ""))
            check(not rw_clean["rewritten"] and rw_clean["text"] == clean_req and not rw_clean["issues"],
                  f"clean human request passes lint with zero rewrite call ({rw_clean})")
            seen = []
            with_ctx = "### What happened\nThe team ran one seed; Git refused its commit.\n" + clean_req
            rw_team = PL.rewrite_request_plain(repo, clean_req, kind="question", about="Asked by Team 1's coder.",
                                               call=lambda *a: (seen.append(a[1]) or with_ctx, ""))
            check(rw_team["rewritten"] and rw_team["text"].startswith("### What happened") and len(seen) == 1
                  and "## About this request\nAsked by Team 1's coder." in seen[0] and "What happened" in seen[0],
                  f"a team's question is rewritten with its context even when nothing is flagged ({rw_team})")
            messy_req = (
                "### The Crux\nCheck `scripts/run_eval.py` and `eid 1f33a29ea201` from P026 / c36 before running `strict_eval_gate`.\n"
                "### Options\n1. **Keep gate** — Use `scripts/run_eval.py`.\n2. **Lower gate** — Edit `research/MILESTONES.md`."
            )
            cleaned_req = (
                "### The Crux\nDecide whether to keep the strict evaluation gate before the next run.\n"
                "### Options\n1. **Keep gate** — Keep the current evaluation bar.\n2. **Lower gate** — Relax the milestone bar."
            )
            rw_messy = PL.rewrite_request_plain(repo, messy_req, kind="question", call=lambda *a: (cleaned_req, ""))
            check(rw_messy["rewritten"] and "scripts/run_eval.py" not in rw_messy["text"] and rw_messy["issues"],
                  f"messy request with file paths/IDs triggers one plain-language rewrite ({rw_messy})")
            rw_dropped = PL.rewrite_request_plain(repo, messy_req, kind="question", call=lambda *a: ("Just a short paragraph with no options.", ""))
            check(not rw_dropped["rewritten"] and rw_dropped["text"] == messy_req,
                  "rewrite_request_plain fails open to original text if the rewrite accidentally drops options")
            for labels in ("11", "13", "21", "123"):
                changed = "### Options\n" + "\n".join(f"{key}. **Choice {key}**" for key in labels)
                rw = PL.rewrite_request_plain(repo, messy_req, call=lambda *args: (changed, ""))
                check(not rw["rewritten"] and rw["text"] == messy_req,
                      f"rewritten choices {labels} cannot replace original choices 12")
            changed = cleaned_req + "\n### Recommendation\nChoose Option 2."
            rw = PL.rewrite_request_plain(repo, messy_req, call=lambda *args: (changed, ""))
            check(not rw["rewritten"] and rw["text"] == messy_req, "a rewrite cannot invent a recommendation")
            check(PL.strip_status_prefix("Supported. Three seeds agree.") == "Three seeds agree."
                  and PL.strip_status_prefix("Met — all tests pass.") == "All tests pass."
                  and PL.strip_status_prefix("Supported.") == ""
                  and PL.strip_status_prefix("Three seeds agree.") == "Three seeds agree.",
                  "strip_status_prefix removes redundant leading status words without harming normal prose")
            calls.clear()
            rv["claims"]["c2"]["statement"] = "It's stable across three seeds."
            v = PL.plain_view(repo, rv)
            check(v["stale"] == 1 and "cl:c2" not in v["items"] and "cl:c1" in v["items"],
                  "a piece whose record text changed isn't shown in its old plain words")
            res = PL.generate_plain(repo, call=fake)
            check(res["written"] == 1 and calls[0][2] == ["cl:c2"] and PL.plain_view(repo, rv)["stale"] == 0,
                  "only the changed piece is rewritten")
            rv["claims"]["c1"]["statement"] = "It reaches 91%."
            calls.clear()
            PL.generate_plain(repo, call=lambda *a: fake(*a, never_pass=True))
            c1 = json.loads((repo / H.LOOP / "plain.json").read_text())["items"]["cl:c1"]
            check([c[1] for c in calls].count("write") == 1 + PL.REWRITES and c1["review"]["pass"] is False
                  and c1["review"]["notes"] == "Say what 90% is of." and PL.plain_view(repo, rv)["items"]["cl:c1"]["review"]["pass"] is False,
                  "after its rewrites, a piece the reviewer still doesn't pass is kept, marked with its notes")
            rv["claims"]["c2"]["statement"] = "Changed again."
            res = PL.generate_plain(repo, call=lambda *a: fake(*a, fail_write=True))
            st = json.loads((repo / H.LOOP / "plain.json").read_text())
            check(not res["ok"] and st["last_error"] == "the writer timed out" and st["items"]["cl:c2"]["plain"]["gist"] == "It's stable across three seeds."
                  and PL.plain_view(repo, rv)["stale"] == 1 and not (repo / H.LOOP / "plain.busy").exists(),
                  "a writer that fails leaves the error, and the piece stays out of date")
            res = PL.generate_plain(repo, call=fake, is_stopped=lambda: True)
            check(res["error"] == "Stopped." and res["written"] == 0, "it can be stopped")
    finally:
        PL.record_view, PL.plain_models, H._config.PLAIN_COLD_READ = old_rv, old_models, old_cold

    # Overview Slides, Phase 0 of SLIDES_PLAN.md: the story packet (inputs.md), the automatic checks, the reviewer's
    # text version of the deck, and checkpoint slides that wait for the plain words
    SS, SLL, REC = sys.modules["sloop.slides_story"], sys.modules["sloop.slides_lint"], sys.modules["sloop.record"]
    old_rec = REC.record_view
    rv = json.loads(json.dumps(rv))   # the plain-words checks above changed some wording; start from known text
    rv["claims"]["c1"]["statement"], rv["claims"]["c2"]["statement"] = "It reaches 90%.", "It's stable."
    try:
        with tempfile.TemporaryDirectory() as t:
            repo = Path(t)
            (repo / H.LOOP).mkdir()
            srcs = {k: s for k, _, s, _ in PL.plain_sources(rv)}
            (repo / H.LOOP / "plain.json").write_text(json.dumps({"items": {
                "fd:f1": {"src": "historic", "plain": {"gist": "PLAIN finding gist.", "why": "PLAIN why."}},
                "cl:c1": {"src": PL._hash(srcs["cl:c1"]), "plain": {"gist": "PLAIN claim gist.", "why": "PLAIN claim why."}},
                "cl:c2": {"src": "stale", "plain": {"gist": "OLD gist."}}}}))
            (repo / H.LOOP / "glossary.json").write_text(json.dumps({"terms": [
                {"term": "swap test", "definition": "Copying a value from one input into another.", "source": "explain"}]}))
            (repo / H.LOOP / "briefing.json").write_text(json.dumps({
                "text": "Lead.\n\n### Big picture\nBIG PICTURE TEXT\n\n### Coming next\n- NEXT THING\n", "checkpoint": "c01",
                "t": time.time()}))
            (repo / H.LOOP / "feed.jsonl").write_text(json.dumps({"kind": "checkpoint", "id": 2, "t": time.time()}) + "\n")
            REC.record_view = lambda r: dict(rv, on=True)
            f = SS.build_inputs(repo, 0)
            txt = f.read_text() if f else ""
            check(f == repo / H.LOOP / "slides" / "inputs.md" and "PLAIN finding gist." not in txt and "PLAIN claim gist." in txt
                  and "OLD gist." not in txt and "It's stable. _(record wording; no plain version yet)_" in txt
                  and "Withdrawn." not in txt and "| proposed |" in txt and "This is the first version" in txt
                  and "**swap test**" in txt and "BIG PICTURE TEXT" in txt and "NEXT THING" in txt
                  and "latest checkpoint is c02" in txt,
                  "the story packet: current plain words, the record's wording where none is current, no withdrawn "
                  "claims, how firmly to state each status, the project's terms, and the brief (flagged as out of date)")
            rv2 = json.loads(json.dumps(rv))
            rv2["claims"]["c2"].update(status="supported", history=[{"status": "proposed", "t": 100},
                                                                    {"status": "supported", "t": 300, "why": "It replicated."}])
            REC.record_view = lambda r: dict(rv2, on=True)
            txt2 = SS.build_inputs(repo, 200).read_text()
            check("**`c2`** went from proposed to supported" in txt2 and "It replicated." in txt2
                  and "Exact wording: “It's stable.”" in txt2 and "Exact wording: “It reaches 90%.”" not in txt2,
                  "the story packet says which claims changed status since the last deck, quoting their exact wording")
            REC.record_view = lambda r: 1 / 0
            check(SS.build_inputs(repo, 0) is None, "a story packet that can't be built doesn't stop a slides update")
    finally:
        REC.record_view = old_rec

    deck = ('<section class="slide cover" data-section="main"><div class="band"><h1>The question</h1></div></section>\n'
            '<section class="slide" data-section="method"><h2>Step one</h2><p>Team t1 found 1, 2, 3, 4, 5, 6, 7, 8, 9, 10 and 97% in run_v2.py '
            '<a href="#claim-a">a</a> <a href="#claim-b">b</a> <a href="#claim-c">c</a></p></section>\n'
            + "".join(f'<section class="slide" data-section="method"><h2>Filler {i}</h2><p>{"word " * 110}</p>'
                      f'<svg viewBox="0 0 9 9"><text>label {i} 0.5 1.5 2.5 3.5 4.5</text></svg></section>\n' for i in range(130))
            + '<section class="slide" data-section="upcoming"><h2>The very last slide</h2>'
              '<div class="steps"><span class="now">1. Find</span><span>2. Fit</span><span>3. Test</span></div>'
              '<p>Accuracy rose to 97% against an 80% bar.</p></section>\n')
    lint = SLL.lint_deck(deck)
    kinds = {(w["n"], w["check"]) for w in lint["warnings"]}
    check(len(deck) > 60000 and lint["counts"]["slides"] == 133 and {(2, "structure"), (2, "ids"), (2, "numbers"),
          (2, "claims"), (2, "words"), (133, "structure")} <= kinds
          and not any(w["n"] in range(3, 133) for w in lint["warnings"]) and (133, "numbers") not in kinds,
          f"the automatic checks: a missing divider, internal names, too many numbers, claim links, a thin slide; "
          f"drawing labels and a steps strip don't count as data ({sorted(kinds)})")
    small = SLL.compact_lint(lint)
    check(small["total"] == lint["total"] and len(small["warnings"]) <= SLL.MAX_WARNINGS
          and "internal names" in small["summary"] and "more than 6 numbers" in small["summary"]
          and SLL.lint_summary(SLL.lint_deck(deck.split("\n")[0])) == "",
          f"a version keeps the checks' counts, a summary line and the first warnings ({small['summary']})")
    text = SLL.deck_text(deck)
    check("--- Slide 133 of 133 · Upcoming Work · content ---" in text and "Title: The very last slide" in text
          and "[Steps strip: 1. Find · 2. Fit · 3. Test]" in text and "[Drawing; its labels: label 0" in text
          and "[3 claim links]" in text and "<section" not in text and len(text) < len(deck),
          "the deck as text: every slide, however long the HTML, with its category, drawings and links")
    seen = []

    def cap(model, prompt, r, env, on_proc, is_stopped, what):
        seen.append(prompt)
        if "# Slides cold read" in prompt:
            return {"title_only_story": "Big deck.", "newcomer_answers": [], "operator_answers": [], "stuck_slides": [], "stuck_terms": []}, ""
        return {"pass": True, "clarity": 5, "narrative": 5, "probes": 5, "accurate": True, "summary": "Fine.", "issues": []}, ""
    with tempfile.TemporaryDirectory() as t:
        rev, _ = H.review_slides_deck(Path(t), deck, {"ok": True, "name": "R", "kind": "codex"}, call=cap,
                                      html_path=".herdr-loop/slides/deck.html")
    check(rev and len(seen) == 2
          and "Title: The very last slide" in seen[0] and "<section" not in seen[0]
          and "Title: The very last slide" in seen[1] and "<section" not in seen[1]
          and "## Automatic checks (from code)" in seen[1] and ".herdr-loop/slides/deck.html" in seen[1]
          and rev["pass"] is False and rev.get("lint_failures", 0) >= 3,
          "the slides reviewer runs cold read + accuracy check on every slide as text (no 60k HTML cut) and blocks pass when lint failures remain")

    class DeckWait:
        brief_done_n = 0
    dw, now = DeckWait(), time.time()
    waiting = {"t": now, "wait_brief": 1, "pid": os.getpid()}
    check(not H.Loop.deck_ready(dw, waiting) and H.Loop.deck_ready(dw, {"t": now, "human": True})
          and H.Loop.deck_ready(dw, dict(waiting, pid=-1)) and H.Loop.deck_ready(dw, dict(waiting, t=now - 100000)),
          "a checkpoint's slides wait for the plain words, unless the wait timed out or an earlier loop queued them")
    dw.brief_done_n = 1
    check(H.Loop.deck_ready(dw, waiting), "the slides start once the briefing round with the plain words is done")

    # deterministic guards: MILESTONE_STATUS: done, PLAN: COMPLETE, and DIRECTIVE_DONE review gate
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        (repo / "research").mkdir()
        (repo / "research" / "MILESTONES.md").write_text(MILESTONES)
        (repo / ".herdr-loop" / "steps").mkdir(parents=True)
        (repo / ".herdr-loop" / "checkpoints").mkdir(parents=True)

        class FakeGuardLoop:
            def request_advice(self, reason):
                self.events.append(reason)

            def __init__(self, r: Path):
                self.repo = r
                self.p = H.Paths(r)
                self.lock = threading.RLock()
                self.events, self.feed, self.cp_reqs, self.fired_events = [], [], [], []
                self.followups, self.human_replies = [], []
                self.stop_req = threading.Event()
                self.N = 5
                self.rules = H.load_rules()
                self.reminder = "Write plainly."
                self.st = {
                    "run_id": "r1", "prefix": "x", "plan_no": 1, "next_step": 1, "paused": False,
                    "checkpoint": None, "checkpoints": [], "orders": [], "goal_files": [], "prior": [],
                    "notes_seen": {}, "tells": {},
                    "teams": {
                        "t1": {
                            "id": "t1", "active": True, "workstream": "ws", "title": "Work", "directive": "D001",
                            "milestone": "M1", "workdir": ".", "branch": "main", "phase": "review",
                            "phase_started": time.time(), "phase_head": None, "step": 1, "last_step": None,
                            "steps_since_cp": 0, "cp_steps": [], "health": H.new_health(), "wait": None,
                            "wait_result": None, "coder_status": "DIRECTIVE_DONE", "new_directive": False,
                            "directive_held_back": False, "integrate": [], "results_offset": 0, "error": None,
                        }
                    },
                    "agents": {
                        "planner": {"name": "x-planner", "kind": "claude", "role": "planner", "team": None, "fresh": False, "turns": 0, "pane": None},
                        "t1.coder": {"name": "x-t1-coder", "kind": "claude", "role": "coder", "team": "t1", "fresh": False, "turns": 0, "pane": None},
                        "t1.bugs": {"name": "x-t1-bugs", "kind": "claude", "role": "bugs", "team": "t1", "fresh": False, "turns": 0, "pane": None},
                        "t1.science": {"name": "x-t1-science", "kind": "claude", "role": "science", "team": "t1", "fresh": False, "turns": 0, "pane": None},
                    },
                }
                self.agents = {}
                H.Loop.rebuild_agents(self)

            def save(self):
                H.save_json(self.p.state, self.st)

            def ev(self, msg):
                self.events.append(msg)

            def feed_add(self, entry):
                e = dict(entry, t=time.time(), run="r1")
                self.feed.append(e)
                with self.p.feed.open("a") as f:
                    f.write(json.dumps(e) + "\n")

            def request_checkpoint(self, reason, **extra):
                self.cp_reqs.append(reason)

            def fire_event(self, ev, why=""):
                self.fired_events.append(ev)

            def parallel(self, jobs):
                return [fn(*args) for fn, *args in jobs]

            def resolve_human(self, a, card, out, key, v, det, default):
                return v, det

            def scan_record(self, a, out, where, **kwargs):
                return H.Loop.scan_record(self, a, out, where, **kwargs)

            def check_proposal(self, a, k, started, **kwargs):
                pass

            def write_status_md(self):
                pass

            def followup(self, a, text):
                self.followups.append((a.role, text))
                if getattr(self, "_on_followup", None):
                    self._on_followup(a, text)

            def wait_for_human(self, a, reason, out, key):
                self.human_replies.append(reason)
                return getattr(self, "_human_reply", "complete")

            def max_teams(self):
                return 1

        for name in (
            "record_on", "milestones", "capabilities", "goal_edit_ids",
            "load_claims", "load_findings", "pending_record", "hold_record",
            "evidence_kind", "record_problem", "projected_record_state", "milestone_done_problem",
            "unfinished_milestones", "check_record", "team", "team_dir", "is_isolated", "loop_dir", "step_dir",
            "agent_of",
            "active_teams", "set_team_phase", "step_feed", "flush_steps", "_report_followup", "results_since", "R", "header", "directive_label",
            "record_lines", "record_part", "rule_lines", "orders_block", "write_block", "coder_card",
            "review_card", "phase_review", "cp_planner", "plan_milestones_problem", "check_plan_milestones",
        ):
            setattr(FakeGuardLoop, name, getattr(H.Loop, name))

        g = FakeGuardLoop(repo)
        planner = g.agents["planner"]
        # 1) MILESTONE_STATUS: done blocked by unmet criteria + no supported claim
        ok, probs = g.check_record(planner, "## Record\nMILESTONE_STATUS: M1: done: looks done\n", "cp/p.md", {"checkpoint": 1})
        check(not ok and len(probs) == 1 and "Done when criteria not met/moot: #1 (open), #2 (open)" in probs[0][1]
              and "no supported claim on M1" in probs[0][1],
              "MILESTONE_STATUS: done is blocked when criteria are open and no claim is supported")
        # 2) non-done statuses remain allowed without met criteria/claims
        ok, probs = g.check_record(planner, "## Record\nMILESTONE_STATUS: M1: active: starting\nMILESTONE_STATUS: M2: dropped: out of scope\n",
                                   "cp/p.md", {"checkpoint": 1})
        check(len(ok) == 2 and not probs, "non-done milestone statuses (active, dropped) are not blocked")
        # 3) contested claim (via pending_record) blocks done even when all criteria are met
        (repo / "research" / "claims.jsonl").write_text(
            json.dumps({"id": "c-ok", "milestone": "M1", "statement": "s", "status": "supported", "evidence": [], "history": []}) + "\n"
            + json.dumps({"id": "c-bad", "milestone": "M1", "statement": "t", "status": "proposed", "evidence": [], "history": []}) + "\n"
        )
        g.hold_record("cp/sci.md", [{"do": "claim_status", "key": "CLAIM_STATUS", "claim": "c-bad", "status": "contested",
                                     "why": "leakage", "by": "t1-science", "t": 1.0, "eid": "e1"}])
        ok, probs = g.check_record(
            planner,
            "## Record\nMILESTONE_CHECK: M1: 1: met: 3 seeds ran\nMILESTONE_CHECK: M1: 2: met: clean\nMILESTONE_STATUS: M1: done: ready\n",
            "cp/p.md", {"checkpoint": 1},
        )
        check(len(ok) == 2 and len(probs) == 1 and "contested claim(s) on M1: c-bad" in probs[0][1],
              "a pending contested claim blocks MILESTONE_STATUS: done even when all criteria are marked met")
        # 4) passes when criteria are met/moot (even listed after MILESTONE_STATUS: done) and a supported claim exists with none contested
        g.hold_record("cp/sci.md", [{"do": "claim_status", "key": "CLAIM_STATUS", "claim": "c-bad", "status": "supported",
                                     "why": "verified", "by": "t1-science", "t": 2.0, "eid": "e2"}])
        ok, probs = g.check_record(
            planner,
            "## Record\nMILESTONE_STATUS: M1: done: ready\nMILESTONE_CHECK: M1: 1: met: 3 seeds ran\nMILESTONE_CHECK: M1: 2: moot: covered by #1\n",
            "cp/p.md", {"checkpoint": 1},
        )
        check(len(ok) == 3 and not probs,
              "MILESTONE_STATUS: done passes when all criteria are met/moot in the same report (any order) and supported claims exist with none contested")

        # 5) unfinished_milestones and PLAN: COMPLETE guard
        g.hold_record("cp/sci.md", [])
        check([m["id"] for m in g.unfinished_milestones()] == ["M1", "M2"], "unfinished_milestones lists open milestones")
        cp_dir = repo / ".herdr-loop" / "checkpoints" / "c01"
        cp_dir.mkdir(parents=True, exist_ok=True)
        out_p = cp_dir / "planner.md"
        g.st["checkpoint"] = {"id": 1, "reason": "test", "stage": "planner", "stage_started": time.time()}
        def fake_marker_complete(a, card, make_card, out, key, default, label, **kwargs):
            out.write_text("## For the human\nAll done.\nPLAN: COMPLETE\n")
            return "COMPLETE", "", False
        g.marker_turn = fake_marker_complete
        def fix_to_continue(a, txt):
            (repo / ".herdr-loop" / "PLAN.md").write_text("# Plan P002\n## Workstream: ws\n### Milestone\nM1\n### Objective\nFinish.\n")
            out_p.write_text("## For the human\nContinuing.\nPLAN: CONTINUE\n")
        g._on_followup = fix_to_continue
        v_cont = g.cp_planner(1)
        check(v_cont == "CONTINUE" and any("M1 (planned), M2 (planned)" in t for _, t in g.followups) and not g.human_replies,
              "PLAN: COMPLETE with unfinished milestones prompts planner and accepts switch to CONTINUE")
        # If planner persists with COMPLETE despite open milestones, human is asked
        g.followups.clear()
        g._on_followup = None
        g._human_reply = "complete"
        v_hum = g.cp_planner(1)
        check(v_hum == "COMPLETE" and len(g.followups) == 1 and len(g.human_replies) == 1
              and "still open: M1 (planned), M2 (planned)" in g.human_replies[0],
              "persisting with PLAN: COMPLETE while milestones are open asks the human before ending the loop")

        # 6) DIRECTIVE_DONE review card checklist + CHANGES holdback vs OK acceptance
        (repo / ".herdr-loop" / "DIRECTIVE.md").write_text("# Directive D001\n### Objective\nDo it.\n### Done when\nTests pass.\n")
        (repo / ".herdr-loop" / "directives").mkdir(parents=True, exist_ok=True)
        (repo / ".herdr-loop" / "directives" / "D001-t1.md").write_text("### Objective\nDo it.\n### Done when\nTests pass.\n")
        g.st["teams"]["t1"]["coder_status"] = "STEP_DONE"
        rc_step = g.review_card("t1", "bugs", 1, False)
        g.st["teams"]["t1"]["coder_status"] = "DIRECTIVE_DONE"
        rc_done = g.review_card("t1", "bugs", 1, False)
        check("declared `STATUS: DIRECTIVE_DONE`" not in rc_step and "declared `STATUS: DIRECTIVE_DONE`" in rc_done,
              "review_card includes the 'Done when' checklist only when coder declared DIRECTIVE_DONE")
        sd1 = repo / ".herdr-loop" / "steps" / "0001"
        sd1.mkdir(parents=True, exist_ok=True)
        (sd1 / "coder.md").write_text("## For the human\nDone.\nSTATUS: DIRECTIVE_DONE\n")
        g.review_turn = lambda a, *args: ("CHANGES", "", False) if a.role == "bugs" else ("OK", "", False)
        g.phase_review("t1")
        t1 = g.st["teams"]["t1"]
        check(not g.cp_reqs and "directive_done" not in g.fired_events and "step_done" in g.fired_events
              and t1.get("directive_held_back") is True and json.loads(g.p.feed.read_text().splitlines()[-1]).get("directive_held_back") is True,
              "DIRECTIVE_DONE with CHANGES holds back checkpoint & directive_done order and flags directive_held_back")
        rv_held = H.record_view(repo)
        check(rv_held["subgoals"].get("D001-t1", {}).get("status") != "done",
              "Explorer does not mark a held-back DIRECTIVE_DONE sub-goal as done")
        cc = g.coder_card("t1", 2, False)
        check("DIRECTIVE_DONE` was held back" in cc and not t1.get("directive_held_back"),
              "next coder_card informs coder that DIRECTIVE_DONE was held back and clears the flag")
        # Now both reviewers pass OK -> directive is accepted
        g.st["teams"]["t1"].update(step=2, phase="review", coder_status="DIRECTIVE_DONE")
        sd2 = repo / ".herdr-loop" / "steps" / "0002"
        sd2.mkdir(parents=True, exist_ok=True)
        (sd2 / "coder.md").write_text("## For the human\nFixed.\nSTATUS: DIRECTIVE_DONE\n")
        g.review_turn = lambda a, *args: ("OK", "", False)
        g.phase_review("t1")
        check(any("reports its directive is done" in r for r in g.cp_reqs)
              and "directive_done" in g.fired_events and not g.st["teams"]["t1"].get("directive_held_back"),
              "DIRECTIVE_DONE with OK from both reviewers requests checkpoint and fires directive_done")
        rv_ok = H.record_view(repo)
        check(rv_ok["subgoals"].get("D001-t1", {}).get("status") == "done",
              "Explorer marks the sub-goal done once DIRECTIVE_DONE passes review")

        # 7) Role model settings (PLANNER_MODEL / CODER_MODEL / BUGS_MODEL / SCIENCE_MODEL / REPORTER_MODEL)
        cfg_mod = H._config
        all_roles = [
            {"kind": "agy", "args": ["--mode=auto"]},
            {"kind": "codex", "args": ["--sandbox", "workspace-write", "--ask-for-approval", "never"]},
            {"kind": "claude", "args": ["--permission-mode", "auto"]},
        ]
        k1, a1 = cfg_mod._role_flags_for_spec("agy:gemini-4-neon@xhigh", "agy", ["--mode=auto", "--model", "old"], all_roles)
        check(k1 == "agy" and a1 == ["--mode=auto", "--model", "gemini-4-neon-xhigh"],
              f"same-harness agy role model preserves permission flags and replaces --model ({k1}, {a1})")
        k2, a2 = cfg_mod._role_flags_for_spec("codex:gpt-5.4@high", "codex",
                                              ["--sandbox", "workspace-write", "--ask-for-approval", "never"], all_roles)
        check(k2 == "codex" and a2 == ["--sandbox", "workspace-write", "--ask-for-approval", "never",
                                       "--model", "gpt-5.4", "-c", 'model_reasoning_effort="high"'],
              f"same-harness codex role model preserves sandbox flags and adds effort ({k2}, {a2})")
        k3, a3 = cfg_mod._role_flags_for_spec("claude:sonnet@high", "agy", ["--mode=auto"], all_roles)
        check(k3 == "claude" and "--mode=auto" not in a3
              and a3 == ["--permission-mode", "auto", "--model", "sonnet", "--effort", "high"],
              f"switching role harness borrows target harness flags instead of keeping incompatible ones ({k3}, {a3})")
        cfg_file = cfg_mod.config_file()
        orig_cfg = cfg_file.read_text() if cfg_file.exists() else None
        try:
            ec = cfg_mod.update_user_config({
                "CODER_MODEL": "claude:opus@high",
                "BUGS_MODEL": "codex:gpt-5.4@xhigh",
                "SCIENCE_MODEL": "claude:sonnet@medium",
            })
            check(ec["values"]["CODER_MODEL"] == "claude:opus@high"
                  and ec["values"]["BUGS_MODEL"] == "codex:gpt-5.4@xhigh"
                  and ec["values"]["SCIENCE_MODEL"] == "claude:sonnet@medium"
                  and ec["role_defaults"]["CODER_MODEL"] == "Codex"
                  and ec["role_defaults"]["BUGS_MODEL"] == "Antigravity"
                  and ec["role_defaults"]["SCIENCE_MODEL"] == "Claude Code",
                  f"update_user_config persists role models and returns role_defaults ({ec.get('role_defaults')})")
            check(cfg_mod.TEAM_ROLES["coder"]["kind"] == "claude"
                  and "--model" in cfg_mod.TEAM_ROLES["coder"]["args"]
                  and "opus" in cfg_mod.TEAM_ROLES["coder"]["args"]
                  and "--permission-mode" in cfg_mod.TEAM_ROLES["coder"]["args"]
                  and "--mode=auto" not in cfg_mod.TEAM_ROLES["coder"]["args"]
                  and cfg_mod.TEAM_ROLES["bugs"]["kind"] == "codex"
                  and 'model_reasoning_effort="xhigh"' in cfg_mod.TEAM_ROLES["bugs"]["args"]
                  and cfg_mod.TEAM_ROLES["science"]["kind"] == "claude"
                  and "sonnet" in cfg_mod.TEAM_ROLES["science"]["args"],
                  f"TEAM_ROLES reflects saved Settings role model overrides ({cfg_mod.TEAM_ROLES})")
            # agent_model_label matches updated role when live kind matches, and doesn't mix flags if live kind is stale
            check(cfg_mod.agent_model_label("claude", "coder") == "Claude Opus (High)"
                  and "opus" not in cfg_mod.agent_model_label("agy", "coder").lower(),
                  "agent_model_label reflects updated role model and avoids mixing flags across mismatched harnesses")
            bad_err = False
            try:
                cfg_mod._coerce_setting("CODER_MODEL", "claude:opus@bogus")
            except ValueError:
                bad_err = True
            check(bad_err, "role model settings reject unknown thinking efforts")
            # Clear overrides back to defaults
            cfg_mod.update_user_config({"CODER_MODEL": "", "BUGS_MODEL": "", "SCIENCE_MODEL": ""})
            check(cfg_mod.TEAM_ROLES["coder"]["kind"] == "codex" and "--model" not in cfg_mod.TEAM_ROLES["coder"]["args"],
                  "clearing role model overrides restores the role's default harness and args")
            # extract_slides_html extracts <section> blocks cleanly and strips <script>
            raw_sl = 'Here you go:\n```html\n<section class="slide" data-section="main"><h1>Hi</h1><script>alert(1)</script></section>\n```\n## Note\n- Fresh deck.\n'
            cleaned_sl = H.extract_slides_html(raw_sl)
            check('<section class="slide" data-section="main"><h1>Hi</h1></section>' == cleaned_sl,
                  f"extract_slides_html extracts clean section HTML and strips script tags ({cleaned_sl!r})")

            # Slides reviewer: cross-provider default + write -> review -> revise -> pass loop
            rev_for_agy, _, _ = H.slides_reviewer_model("agy")
            rev_for_cl, _, _ = H.slides_reviewer_model("claude")
            check(rev_for_agy and rev_for_agy["kind"] != "agy" and rev_for_cl and rev_for_cl["kind"] != "claude",
                  f"slides_reviewer_model defaults to another installed provider (for agy: {rev_for_agy and rev_for_agy['kind']}, for claude: {rev_for_cl and rev_for_cl['kind']})")
            sr_repo = Path(tempfile.mkdtemp(prefix="sloop-slrev-"))
            try:
                (sr_repo / "research").mkdir()
                (sr_repo / "research" / "OBJECTIVE.md").write_text("# Scientific objective\n## Question\nDoes X beat Y?\n")
                (sr_repo / "research" / "MILESTONES.md").write_text("## M1: Baseline\n- Status: active\n- Objective: Measure Y.\n")
                sr_log, sr_prompts = [], []

                def fake_sl_call(model, prompt, r, env, on_proc, is_stopped, what):
                    is_rev = "# Slides review (read-only)" in prompt
                    sr_prompts.append(prompt)
                    sr_log.append((model["kind"], "review" if is_rev else "write", "## Reviewer feedback" in prompt))
                    if not is_rev:
                        revised = "## Reviewer feedback to address" in prompt
                        return (f'<section class="slide cover" data-section="main"><h1>Deck{" (revised)" if revised else ""}</h1></section>', "")
                    if "(revised)" not in prompt:
                        return ({"pass": False, "clarity": 3, "narrative": 3, "accurate": True,
                                 "summary": "Needs clearer takeaway.", "issues": [{"slide": "Deck", "problem": "Vague", "fix": "Add numbers"}]}, "")
                    return ({"pass": True, "clarity": 5, "narrative": 5, "accurate": True, "summary": "Clear and accurate.", "issues": []}, "")

                orig_ss, orig_cr = cfg_mod.SLIDES_STORY, cfg_mod.SLIDES_COLD_READ
                try:
                    cfg_mod.SLIDES_STORY = False
                    cfg_mod.SLIDES_COLD_READ = False
                    res_sr = H.generate_slides(sr_repo, rebuild=True, call=fake_sl_call)
                finally:
                    cfg_mod.SLIDES_STORY = orig_ss
                    cfg_mod.SLIDES_COLD_READ = orig_cr
                sv_sr = H.slides_view(sr_repo)
                check(res_sr["ok"] and res_sr["sent_back"] == 1 and res_sr["review"]["pass"] is True
                      and res_sr["review"]["rounds"] == 2
                      and [x[1] for x in sr_log] == ["write", "review", "write", "review"]
                      and sr_log[2][2] is True and sr_log[0][0] != sr_log[1][0]
                      and "(revised)" in sv_sr["deck"] and sv_sr["versions"][0]["review"]["pass"] is True,
                      f"generate_slides runs cross-provider review and revises once when reviewer flags issues ({sr_log}, {res_sr})")
                kit_tail = (code / "rules" / "slides-kit.html").read_text().strip()[-200:]
                check("slides/inputs.md" in sr_prompts[0] and (sr_repo / H.LOOP / "slides" / "inputs.md").exists()
                      and kit_tail in sr_prompts[0] and ".herdr-loop/slides/draft.html" in sr_prompts[2]
                      and "<h1>Deck</h1>" not in sr_prompts[2] and not (sr_repo / H.LOOP / "slides" / "draft.html").exists()
                      and "lint" in sv_sr["versions"][0],
                      "standalone slides: the reporter starts from inputs.md, gets the whole kit, revises a draft read "
                      "from disk (removed afterwards), and the version keeps the automatic checks")

                # Phase 1: story contract, storyline checks (teaching order + evidence + findings), critic, and unified pipeline
                st_repo = Path(tempfile.mkdtemp(prefix="sloop-story-"))
                try:
                    (st_repo / "research").mkdir()
                    (st_repo / "research" / "OBJECTIVE.md").write_text("# Scientific objective\n## Question\nDoes X beat Y?\n")
                    (st_repo / "research" / "MILESTONES.md").write_text(MILESTONES)
                    (st_repo / "research" / "claims.jsonl").write_text(
                        json.dumps({"id": "c-good", "milestone": "M1", "statement": "X reaches 90% vs 80%.", "status": "supported", "evidence": [], "history": []}) + "\n"
                        + json.dumps({"id": "c-ret", "milestone": "M1", "statement": "Old claim.", "status": "retracted", "evidence": [], "history": []}) + "\n"
                    )
                    (st_repo / "research" / "findings.jsonl").write_text(
                        json.dumps({"id": "f-main", "milestone": "M1", "statement": "X beats Y by 10 points.", "why": "Settles M1.", "claims": ["c-good"], "dropped": False}) + "\n"
                    )
                    (st_repo / H.LOOP).mkdir(parents=True, exist_ok=True)
                    (st_repo / H.RESULTS_FILE).write_text(json.dumps({"id": "exp-1", "metrics": {"acc": 0.9}}) + "\n")

                    good_story = (
                        "# Story contract\n\n"
                        "## Readers\n- Operator and newcomer (assumed: basic accuracy).\n\n"
                        "## The audience question\nDoes X beat Y?\n\n"
                        "## The main point\nX beats Y by 10 points on held-out data.\n\n"
                        "## Key findings\n- `f-main`: X beats Y by 10 points.\n\n"
                        "## The spine\n- Once upon a time: Y was the bar.\n- Until finally: X wins.\n\n"
                        "## Running examples\n- Example A.\n\n"
                        "## Terms\n- **held-out** (teach): data kept aside during training.\n"
                        "- **latency** (replace): response time.\n\n"
                        "## Keep out of the main story\n- Internal script flags.\n\n"
                        "## Slide budget\n- Main: 1, Progress: 1.\n"
                    )
                    check(H.story_problems(good_story) == []
                          and H.parse_story(good_story)["key_findings"] == ["f-main"]
                          and len(H.parse_story(good_story)["terms"]) == 2,
                          "story.md parser reads fixed headings, key finding ids, and per-term policies")
                    check(bool(H.story_problems("## Readers\nOnly one section.")),
                          "story_problems flags missing required story contract headings")

                    # story_needs_revision triggers only when objective/milestones/findings change, and respects human edits
                    need0, _ = H.story_needs_revision(st_repo)
                    H.write_story(st_repo, good_story, human_edited=False)
                    need1, _ = H.story_needs_revision(st_repo)
                    need1_reb, _ = H.story_needs_revision(st_repo, rebuild=True)
                    H.write_story(st_repo, good_story, human_edited=True)
                    need_human_reb, _ = H.story_needs_revision(st_repo, rebuild=True)
                    (st_repo / "research" / "OBJECTIVE.md").write_text("# Scientific objective\n## Question\nDoes X beat Z?\n")
                    need_obj_chg, r_obj = H.story_needs_revision(st_repo)
                    check(need0 is True and need1 is False and need1_reb is True
                          and need_human_reb is False and need_obj_chg is False and "objective" in r_obj,
                          f"story_needs_revision reuses unchanged contracts, reports source changes without overwriting human edits ({need0},{need1},{need1_reb},{need_human_reb},{need_obj_chg})")

                    # Resume with a machine-authored story for the remaining revision checks.
                    SS.story_state_file(st_repo).unlink()
                    H.write_story(st_repo, good_story)
                    # Teaching-order check (Python port of SlideSage check-dag.mjs) + uses + evidence + key findings
                    bad_dag = {
                        "main_point": "X beats Y.",
                        "concepts": [
                            {"id": "a", "needs": ["b"]},
                            {"id": "b", "needs": ["a"]},
                            {"id": "c", "needs": ["unknown-p"]},
                            {"id": "late", "needs": []},
                        ],
                        "slides": [
                            {"id": "s1", "section": "main", "headline": "Intro", "teaches": ["c"], "uses": ["late"], "evidence": ["claim:does-not-exist"]},
                            {"id": "s2", "section": "progress", "headline": "Result", "teaches": ["late"], "uses": [], "evidence": ["claim:c-ret"]},
                        ],
                    }
                    rv_st = H.record_view(st_repo)
                    res_st = H.jsonl_dicts(st_repo / H.RESULTS_FILE)
                    chk_bad = H.check_storyline(bad_dag, rv=rv_st, results=res_st, story_text=good_story)
                    errs_joined = " | ".join(chk_bad["errors"])
                    check(not chk_bad["ok"] and "cycle" in errs_joined and "unknown prerequisite" in errs_joined
                          and "before slide 2 teaches it" in errs_joined and "unknown claim" in errs_joined
                          and 'Key finding "f-main"' in errs_joined and len(chk_bad["warnings"]) == 1,
                          f"check_storyline catches cycles, unknown prereqs, early uses, unknown evidence, missing key findings, and warns on retracted claims ({chk_bad})")

                    good_sl = {
                        "main_point": "X beats Y by 10 points.",
                        "concepts": [
                            {"id": "base", "needs": [], "assumed": True, "policy": "teach"},
                            {"id": "held-out", "needs": ["base"], "assumed": False, "policy": "teach"},
                        ],
                        "slides": [
                            {"id": "cover", "section": "main", "kind": "cover", "headline": "Does X beat Y?", "teaches": ["held-out"], "uses": ["base"], "evidence": []},
                            {"id": "f-main", "section": "progress", "kind": "content", "headline": "X beats Y by 10 points", "teaches": [], "uses": ["held-out"],
                             "evidence": ["finding:f-main", "claim:c-good", "result:exp-1"],
                             "numbers": [{"text": "90%", "vs": "80%", "src": "claim:c-good"}]},
                        ],
                    }
                    chk_good = H.check_storyline(good_sl, rv=rv_st, results=res_st, story_text=good_story)
                    check(chk_good["ok"] and not chk_good["errors"] and not chk_good["warnings"],
                          f"check_storyline passes a valid acyclic storyline covering all key findings and live evidence ({chk_good})")

                    # Two-stage standalone pipeline (storyline -> critic -> HTML -> cold_read -> review) + routine update critic gating
                    p1_calls, p1_cold_dirs = [], []

                    def fake_p1_call(model, prompt, r, env, on_proc, is_stopped, what):
                        if "# Overview Slides storyline (read-only)" in prompt:
                            p1_calls.append("storyline")
                            return ("```story\n" + good_story + "```\n```storyline\n" + json.dumps(good_sl) + "\n```", "")
                        if "# Narrative critic (read-only)" in prompt:
                            p1_calls.append("critic")
                            return ({"decision": "pass", "score": 4.7, "summary": "Coherent arc.", "title_only_story": "X beats Y by 10 points.", "fixes": []}, "")
                        if "# Slides cold read (read-only, deck text only)" in prompt:
                            p1_calls.append("cold_read")
                            p1_cold_dirs.append((str(r), list(Path(r).iterdir())))
                            return ({
                                "title_only_story": "X beats Y by 10 points on held-out data.",
                                "newcomer_answers": [{"q": 1, "answer": "Whether X beats Y."}],
                                "operator_answers": [{"q": 1, "answer": "X beats Y by 10 points."}],
                                "stuck_slides": [], "stuck_terms": [],
                            }, "")
                        if "# Slides review (read-only)" in prompt:
                            p1_calls.append("review")
                            return ({"pass": True, "clarity": 5, "narrative": 5, "probes": 5, "accurate": True,
                                     "summary": "Great.", "probe_scores": [{"probe": "N1", "grade": "right"}], "issues": []}, "")
                        p1_calls.append("html")
                        bump_txt = "v2 body" if "v1" in prompt else "v1 body"
                        return (
                            '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Does X beat Y?</h1></section>\n'
                            f'<section class="slide" data-section="progress" data-slide-id="f-main"><h2>X beats Y by 10 points</h2><p>{bump_txt}</p></section>',
                            "",
                        )

                    # Fresh Regenerate: must run storyline -> critic -> html -> cold_read -> review
                    r_p1 = H.generate_slides(st_repo, rebuild=True, call=fake_p1_call)
                    check(r_p1["ok"] and p1_calls == ["storyline", "critic", "html", "cold_read", "review"]
                          and p1_cold_dirs and p1_cold_dirs[0][0] != str(st_repo) and p1_cold_dirs[0][1] == []
                          and (st_repo / H.LOOP / "slides" / "story.md").exists()
                          and (st_repo / H.LOOP / "slides" / "storyline.json").exists()
                          and (st_repo / H.LOOP / "slides" / "versions" / "v001.storyline.json").exists()
                          and (r_p1.get("critic") or {}).get("decision") == "pass"
                          and (r_p1.get("review") or {}).get("probes") == 5,
                          f"Phase 1+3 Regenerate runs storyline -> critic -> html -> blind cold_read -> review ({p1_calls}, {p1_cold_dirs})")
                    # Routine update with unchanged storyline structure: must skip storyline turn AND skip critic!
                    p1_calls.clear()
                    r_p1_routine = H.generate_slides(st_repo, request="Clarify one bullet", rebuild=False, call=fake_p1_call)
                    check(r_p1_routine["ok"] and p1_calls == ["html", "cold_read", "review"],
                          f"routine slides update with unchanged storyline structure runs one writer turn and skips narrative critic ({p1_calls})")

                    # Phase 2: stable data-slide-id diffing, belief vs evidence vs wording classification, and churn lint
                    d_old = (
                        '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Question</h1></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="f-acc"><h2>Baseline reaches 80%</h2><p>Score 80%.</p></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="f-speed"><h2>Runs in 10 s</h2><p>Time 10 s.</p></section>\n'
                        '<section class="slide" data-section="upcoming" data-slide-id="next"><h2>Next steps</h2><p>Plan ahead.</p></section>\n'
                        '<section class="slide" data-section="upcoming" data-slide-id="drop-me"><h2>Old slide</h2><p>Bye.</p></section>'
                    )
                    d_new = (
                        '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Question</h1></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="f-acc"><h2>Baseline reaches 92% after fix</h2><p>Score 92%.</p></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="f-speed"><h2>Runs in 10 s</h2><p>Time 9 s across 3 seeds.</p></section>\n'
                        '<section class="slide" data-section="upcoming" data-slide-id="next"><h2>Next steps</h2><p>Plan carefully ahead.</p></section>\n'
                        '<section class="slide" data-section="upcoming" data-slide-id="brand-new"><h2>New ablation</h2><p>Added.</p></section>'
                    )
                    dd = H.slides_diff_detail(d_old, d_new)
                    by_id = {c["id"]: c for c in dd["changes"]}
                    check(by_id["f-acc"]["kind"] == "belief"
                          and by_id["f-acc"]["was"] == "Baseline reaches 80%"
                          and by_id["f-acc"]["now"] == "Baseline reaches 92% after fix"
                          and by_id["f-speed"]["kind"] == "evidence"
                          and by_id["next"]["kind"] == "wording"
                          and by_id["brand-new"]["kind"] == "new"
                          and by_id["drop-me"]["kind"] == "removed"
                          and dd["wording_count"] == 1
                          and len(dd["belief_changes"]) == 1,
                          f"slides_diff_detail tracks belief shifts by data-slide-id, separates evidence vs wording, and tracks new/removed ({dd})")
                    # Churn lint warns when > 1/3 of >= 3 edited slides are wording-only
                    d_churn = (
                        '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Question</h1><p>Tweaked copy.</p></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="f-acc"><h2>Baseline reaches 80%</h2><p>Score 80% slightly reworded.</p></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="f-speed"><h2>Runs in 10 s</h2><p>Time 10 s rephrased.</p></section>\n'
                        '<section class="slide" data-section="upcoming" data-slide-id="next"><h2>Next steps</h2><p>Plan ahead.</p></section>\n'
                        '<section class="slide" data-section="upcoming" data-slide-id="drop-me"><h2>Old slide</h2><p>Bye.</p></section>'
                    )
                    l_ch = H.lint_deck(d_churn, diff=H.slides_diff_detail(d_old, d_churn))
                    check(l_ch["counts"].get("churn", 0) == 1
                          and any(w["check"] == "churn" for w in l_ch["warnings"]),
                          f"lint_deck warns when more than a third of changed slides are wording-only edits ({l_ch['counts']})")

                    # Phase 3: full slides lint (terms, untraced numbers, status firmness, filler, rules file)
                    # + pre-review lint fix turn + cold-read probe gating
                    lrules = H.load_lint_rules()
                    check(lrules["words_cap"] == 215 and lrules["method_words_cap"] == 270
                          and lrules["numbers_max"] == 6 and lrules["numbers_fail_max"] == 10
                          and "mlp" in lrules["acronyms"] and "here's the thing" in lrules["filler"],
                          f"load_lint_rules reads section-aware thresholds, allowed terms, and filler phrases from rules/slides-lint.md ({lrules})")
                    # Section-aware budgets: Technical Explanations allow rich detail (~100–220w, up to 270w cap) and <=6 numbers cleanly
                    d_sec = (
                        '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Question</h1></section>\n'
                        '<section class="slide" data-section="main" data-slide-id="m-rich"><h2>Main rich</h2><p>' + ('detail ' * 175) + '</p></section>\n'
                        '<section class="slide" data-section="main" data-slide-id="m-cap"><h2>Main too long</h2><p>' + ('detail ' * 225) + '</p></section>\n'
                        '<section class="slide divider teal" data-section="method" data-slide-id="d-m"><h1>Method</h1></section>\n'
                        '<section class="slide" data-section="method" data-slide-id="t-ok"><h2>Method rich ok</h2><p>' + ('detail ' * 180) + ' Bars: 1, 2, 4, 8, 85%, 20%.</p></section>\n'
                        '<section class="slide" data-section="method" data-slide-id="t-thin"><h2>Method too thin</h2><p>' + ('detail ' * 70) + '</p></section>\n'
                        '<section class="slide" data-section="method" data-slide-id="t-warn-num"><h2>Method 8 nums</h2><p>' + ('detail ' * 120) + ' Values: 1, 2, 3, 4, 5, 6, 7, 8.</p></section>\n'
                        '<section class="slide" data-section="method" data-slide-id="t-dump"><h2>Method stat dump</h2><p>' + ('detail ' * 120) + ' Values: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11.</p></section>\n'
                        '<section class="slide" data-section="method" data-slide-id="t-warn-w"><h2>Method 230 words</h2><p>' + ('detail ' * 230) + '</p></section>\n'
                        '<section class="slide" data-section="method" data-slide-id="t-cap"><h2>Method over cap</h2><p>' + ('detail ' * 275) + '</p></section>\n'
                    )
                    l_sec = H.lint_deck(d_sec)
                    by_slide_w = {(w["slide"], w["check"], w["level"]) for w in l_sec["warnings"]}
                    check(("Main rich", "words", "warn") in by_slide_w
                          and ("Main too long", "words", "fail") in by_slide_w
                          and not any(w["slide"] == "Method rich ok" for w in l_sec["warnings"])
                          and ("Method too thin", "words", "warn") in by_slide_w
                          and ("Method 8 nums", "numbers", "warn") in by_slide_w
                          and ("Method stat dump", "numbers", "fail") in by_slide_w
                          and ("Method 230 words", "words", "warn") in by_slide_w
                          and ("Method over cap", "words", "fail") in by_slide_w
                          and l_sec["counts"]["over_cap"] == 2,
                          f"section-aware slide lint gives Technical Explanations room for detailed mechanisms while blocking walls/stat dumps ({sorted(by_slide_w)})")
                    # 3-act sections (system / implementation / status) + pithy conceptual headline lint
                    d_3act = (
                        '<section class="slide cover" data-section="system" data-slide-id="cover"><h1>Automating Mechanistic Explanations</h1></section>\n'
                        '<section class="slide" data-section="system" data-slide-id="sys-piece"><h2>Piece 1: Isolating Causal Directions</h2>'
                        '<p class="sub">Finds the fewest linear patterns that transfer the effect.</p><p>' + ('detail ' * 120) + '</p></section>\n'
                        '<section class="slide divider sage" data-section="implementation" data-slide-id="div-impl"><h1>Implementation</h1></section>\n'
                        '<section class="slide" data-section="implementation" data-slide-id="m1-long">'
                        '<h2>An Automated Procedure Explained How Selected GPT-2 Parts Drive Verb Agreement and Now Awaits a One-Shot Test</h2>'
                        '<p>' + ('detail ' * 95) + '</p></section>\n'
                        '<section class="slide" data-section="implementation" data-slide-id="m2-semi">'
                        '<h2>Step 2, Continued: Agreement Passed; Greater-Than Declined</h2>'
                        '<p>' + ('detail ' * 95) + '</p></section>\n'
                        '<section class="slide divider amber" data-section="status" data-slide-id="div-st"><h1>System Status</h1></section>\n'
                        '<section class="slide" data-section="status" data-slide-id="status-board"><h2>System Status Board</h2>'
                        '<p class="sub">Maps each system piece back to milestones and what remains.</p><p>' + ('detail ' * 95) + '</p></section>\n'
                    )
                    l_3act = H.lint_deck(d_3act)
                    h_warns = [(w["slide"], w["level"], w["detail"]) for w in l_3act["warnings"] if w["check"] == "headline"]
                    sl_3act = {
                        "main_point": "Two pieces are validated and one awaits M2.",
                        "pieces": [{"id": "dir", "name": "Direction Finder", "milestones": ["M1", "M2"], "status": "partial"}],
                        "concepts": [],
                        "slides": [
                            {"id": "cover", "section": "system", "kind": "cover", "headline": "Automating Mechanistic Explanations", "sub": "Overview."},
                            {"id": "too-long", "section": "implementation", "kind": "content",
                             "headline": "One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen",
                             "sub": "Too verbose."},
                            {"id": "status-board", "section": "status", "kind": "content", "headline": "System Status Board", "sub": "Where each piece stands."},
                        ],
                    }
                    chk_3act = H.check_storyline(sl_3act)
                    summ_3act = H.storyline_summary_text(sl_3act)
                    check(any(w[1] == "fail" and "17 words" in w[2] for w in h_warns)
                          and any(w[1] == "warn" and "semicolons" in w[2] for w in h_warns)
                          and any(w[1] == "warn" and "Continued" in w[2] for w in h_warns)
                          and not any(w["slide"] in ("Piece 1: Isolating Causal Directions", "System Status Board") for w in l_3act["warnings"])
                          and "System pieces: Direction Finder" in summ_3act
                          and any("16 words" in e for e in chk_3act["errors"])
                          and any('Piece "Direction Finder"' in e for e in chk_3act["errors"]),
                          f"3-act slide sections and pithy headline lint pass crisp conceptual titles and flag/block verbose or clunky ones ({h_warns}, {chk_3act})")
                    # 2-slides-per-piece check (idea + method/implementation consecutively in Act 1, pipeline order)
                    sl_2p_ok = {
                        "main_point": "Two pieces find and verify causal directions.",
                        "pieces": [
                            {"id": "screen", "name": "Site Screening", "milestones": ["M1"], "status": "done"},
                            {"id": "dir", "name": "Direction Finder", "milestones": ["M1", "M2"], "status": "partial"},
                        ],
                        "concepts": [],
                        "slides": [
                            {"id": "cover", "section": "system", "kind": "cover", "headline": "Discovering Verifiable Causal Circuits", "sub": "Testing whether neural networks store compact causal variables.", "beat": "system:cover"},
                            {"id": "objective", "section": "system", "kind": "content", "headline": "Scientific Objectives & Proof Bar", "sub": "Core scientific goal, why standard methods fall short, and what counts as proof.", "beat": "system:objective"},
                            {"id": "sys-overview", "section": "system", "kind": "content", "headline": "The Two-Piece System", "sub": "How both pieces connect.", "beat": "system:overview"},
                            {"id": "piece-screen-idea", "section": "system", "kind": "content", "headline": "Piece 1 (Idea): Narrowing Causal Sites", "sub": "Why screen layers first.", "beat": "piece:screen:idea"},
                            {"id": "piece-screen-method", "section": "system", "kind": "content", "headline": "Piece 1 (Method): Activation Patching Sweep", "sub": "Exact layer-sweep algorithm.", "beat": "piece:screen:method"},
                            {"id": "piece-dir-idea", "section": "system", "kind": "content", "headline": "Piece 2 (Idea): Isolating Causal Directions", "sub": "Why look inside the layer.", "beat": "piece:dir:idea"},
                            {"id": "piece-dir-method", "section": "system", "kind": "content", "headline": "Piece 2 (Method): Low-Rank Orthogonal Patching", "sub": "How the basis is fitted.", "beat": "piece:dir:method"},
                            {"id": "div-st", "section": "status", "kind": "divider", "headline": "System Status", "sub": "Summary."},
                            {"id": "status-board", "section": "status", "kind": "content", "headline": "System Status Board", "sub": "Where each piece stands.", "beat": "status:board"},
                        ],
                    }
                    chk_2p_ok = H.check_storyline(sl_2p_ok)
                    d_2p_ok = "\n".join([
                        '<section class="slide cover" data-section="system" data-slide-id="cover"><h1>Discovering Verifiable Causal Circuits</h1></section>',
                        '<section class="slide" data-section="system" data-slide-id="objective"><h2>Scientific Objectives &amp; Proof Bar</h2><p>' + ('goal ' * 85) + '</p></section>',
                        '<section class="slide" data-section="system" data-slide-id="sys-overview"><h2>The Two-Piece System</h2><p>Piece 1 feeds Piece 2 cleanly. ' + ('detail ' * 80) + '</p></section>',
                        '<section class="slide" data-section="system" data-slide-id="piece-screen-idea"><h2>Piece 1 (Idea): Narrowing Causal Sites</h2><p>' + ('detail ' * 90) + '</p></section>',
                        '<section class="slide" data-section="system" data-slide-id="piece-screen-method"><h2>Piece 1 (Method): Activation Patching Sweep</h2><p>' + ('detail ' * 120) + '</p></section>',
                        '<section class="slide" data-section="system" data-slide-id="piece-dir-idea"><h2>Piece 2 (Idea): Isolating Causal Directions</h2><p>' + ('detail ' * 90) + '</p></section>',
                        '<section class="slide" data-section="system" data-slide-id="piece-dir-method"><h2>Piece 2 (Method): Low-Rank Orthogonal Patching</h2><p>' + ('detail ' * 120) + '</p></section>',
                        '<section class="slide divider amber" data-section="status" data-slide-id="div-st"><h1>System Status</h1></section>',
                        '<section class="slide" data-section="status" data-slide-id="status-board"><h2>System Status Board</h2><p>' + ('detail ' * 85) + '</p></section>',
                    ])
                    l_2p_ok = H.lint_deck(d_2p_ok, storyline=sl_2p_ok)
                    sl_2p_collapsed = dict(sl_2p_ok, slides=[
                        sl_2p_ok["slides"][0],
                        sl_2p_ok["slides"][1],
                        {"id": "piece-screen", "section": "system", "kind": "content", "headline": "Piece 1: Site Screening", "sub": "Combined.", "beat": "piece:screen"},
                        {"id": "piece-dir-idea", "section": "system", "kind": "content", "headline": "Piece 2 (Idea): Isolating Directions", "sub": "Missing method.", "beat": "piece:dir:idea"},
                    ])
                    sl_2p_order = dict(sl_2p_ok, slides=[
                        sl_2p_ok["slides"][0],
                        sl_2p_ok["slides"][1],
                        {"id": "piece-dir-method", "section": "system", "kind": "content", "headline": "Piece 2 (Method): Patching", "sub": "Reversed.", "beat": "piece:dir:method"},
                        {"id": "piece-dir-idea", "section": "system", "kind": "content", "headline": "Piece 2 (Idea): Directions", "sub": "Reversed.", "beat": "piece:dir:idea"},
                        {"id": "piece-screen-idea", "section": "system", "kind": "content", "headline": "Piece 1 (Idea): Sites", "sub": "Split apart.", "beat": "piece:screen:idea"},
                        {"id": "filler-mid", "section": "system", "kind": "content", "headline": "Extra Interlude", "sub": "Breaks pair."},
                        {"id": "piece-screen-method", "section": "implementation", "kind": "content", "headline": "Piece 1 (Method): Sweep", "sub": "Wrong act.", "beat": "piece:screen:method"},
                    ])
                    p_col = " | ".join(H.piece_slides_problems(sl_2p_collapsed))
                    p_ord = " | ".join(H.piece_slides_problems(sl_2p_order))
                    l_2p_bad = H.lint_deck(d_2p_ok, storyline=sl_2p_collapsed)
                    check(chk_2p_ok["ok"] and not chk_2p_ok["errors"] and not chk_2p_ok["warnings"]
                          and not l_2p_ok["failures"]
                          and SLL.find_numbers("Piece 1 hands off to Piece 2 and Piece 3.") == []
                          and "only 1 slide" in p_col and "missing its method/implementation slide" in p_col
                          and "before its idea slide" in p_ord and "consecutive" in p_ord
                          and 'section "system"' in p_ord and "pipeline order" in p_ord
                          and any(w["check"] == "structure" and "only 1 slide" in w["detail"] for w in l_2p_bad["failures"]),
                          f"2-slides-per-piece validation passes valid idea+method pairs and blocks collapsed/missing/misordered/wrong-act pieces ({chk_2p_ok}, {l_2p_ok['failures']}, {p_col}, {p_ord})")
                    # Opening slides check: Slide 1 cover = scientific objective title, Slide 2 = Scientific Objectives summary,
                    # and slides/inputs.md surfaces research/OBJECTIVE.md near the top.
                    sl_obj_missing = dict(sl_2p_ok, slides=[sl_2p_ok["slides"][0], *sl_2p_ok["slides"][2:]])
                    sl_obj_leaky = dict(sl_2p_ok, slides=[
                        {"id": "cover", "section": "system", "kind": "cover", "headline": "M5 Reaches 94% on Verb Agreement", "sub": "Results.", "beat": "system:cover", "evidence": ["result:exp-1"]},
                        {"id": "objective", "section": "system", "kind": "content", "headline": "Scientific Objectives", "sub": "Goal.", "beat": "system:objective", "evidence": ["claim:c-good"]},
                        *sl_2p_ok["slides"][2:],
                    ])
                    oe_miss, ow_miss = H.objective_opening_problems(sl_obj_missing)
                    oe_leak, ow_leak = H.objective_opening_problems(sl_obj_leaky)
                    l_obj_miss = H.lint_deck(d_2p_ok, storyline=sl_obj_missing)
                    inp_path = H.build_inputs(st_repo, 0.0)
                    inp_txt = inp_path.read_text() if inp_path else ""
                    check(any('beat "system:objective"' in e for e in oe_miss) and not ow_miss
                          and not oe_leak
                          and any("milestone or numeric result" in w for w in ow_leak)
                          and any("Slide 2" in w and "scientific objectives" in w for w in ow_leak)
                          and any(w["check"] == "structure" and 'beat "system:objective"' in w["detail"] for w in l_obj_miss["failures"])
                          and "## The scientific objective (from research/OBJECTIVE.md)" in inp_txt
                          and inp_txt.index("## The scientific objective") < inp_txt.index("## What changed since the last version"),
                          f"Slides 1–2 scientific-objective checks enforce Slide 2 objective summary, warn on result-heavy openings, and place OBJECTIVE.md at top of inputs.md ({oe_miss}, {ow_leak})")
                    # Technical capabilities (research/CAPABILITIES.md): parsing, record lines, write_record, loop updates, and slides alignment
                    cap_md = (
                        "# Technical capabilities\n\n"
                        "Two connected capabilities.\n\n"
                        "## C1: Site Screening\n"
                        "- Status: active\n"
                        "- Idea: Narrow the search to layers that causally shift the answer.\n"
                        "- Approach: Run activation patching across layers on paired prompts.\n"
                        "- Success bar: Recover at least 90% of full-model shift.\n"
                        "- Milestones: M1\n\n"
                        "## C2: Direction Finder\n"
                        "- Status: planned\n"
                        "- Idea: Isolate a compact linear subspace inside the screened layer.\n"
                        "- Approach: Open — to be explored in M2.\n"
                        "- Milestones: M1, M2\n\n"
                        "## C3: Old Probe\n"
                        "- Status: dropped\n"
                        "- Idea: Legacy linear probe.\n"
                    )
                    parsed_caps = H.parse_capabilities(cap_md)
                    cap_updated = H.set_capability_status(H.set_capability_field(cap_md, "C2", "Approach", "Rotated low-rank patching."), "C2", "partial")
                    cap_lines_ok, cap_lines_err = H.parse_record_lines(
                        "CAPABILITY_STATUS: C1: done: Cleared 90% bar across all 3 seeds.\n"
                        "CAPABILITY_APPROACH: C2: Fit orthonormal basis on training pairs and test complement.\n"
                        "CAPABILITY_STATUS: bad: done: invalid id\n"
                        "CAPABILITY_STATUS: C1: bogus: invalid status\n"
                        "```record\n[{\"do\": \"CAPABILITY_APPROACH\", \"capability\": \"C1\", \"text\": \"Layer sweep v2\"}]\n```"
                    )
                    check(len(parsed_caps) == 3
                          and parsed_caps[0]["id"] == "C1" and parsed_caps[0]["slug"] == "site-screening"
                          and parsed_caps[0]["status"] == "partial" and parsed_caps[0]["milestones"] == ["M1"]
                          and parsed_caps[1]["milestones"] == ["M1", "M2"]
                          and H.capabilities_problem("") is None and H.capabilities_problem(cap_md) is None
                          and "twice" in (H.capabilities_problem("## C1: A\n## C1: B\n") or "")
                          and "unknown status" in (H.capabilities_problem("## C1: A\n- Status: mystery\n") or "")
                          and "- Status: partial" in cap_updated and "- Approach: Rotated low-rank patching." in cap_updated
                          and len(cap_lines_ok) == 3 and len(cap_lines_err) == 2,
                          f"CAPABILITIES.md parser, mutators, validator, and CAPABILITY_* record lines work cleanly ({parsed_caps}, {cap_lines_ok}, {cap_lines_err})")
                    H.write_record(st_repo, (st_repo / "research" / "OBJECTIVE.md").read_text(),
                                   (st_repo / "research" / "MILESTONES.md").read_text(),
                                   "add capabilities", capabilities=cap_md)
                    rv_cap = H.record_view(st_repo)
                    hits_cap = H.search_project(st_repo, "Direction Finder")["hits"]
                    inp_cap_p = H.build_inputs(st_repo, 0.0)
                    inp_cap_txt = inp_cap_p.read_text() if inp_cap_p else ""
                    need_cap_rev, r_cap_rev = H.story_needs_revision(st_repo)
                    sl_cap_ok = dict(sl_2p_ok, pieces=[
                        {"id": "site-screening", "name": "Site Screening", "milestones": ["M1"], "status": "partial"},
                        {"id": "direction-finder", "name": "Direction Finder", "milestones": ["M1", "M2"], "status": "planned"},
                    ], slides=[
                        sl_2p_ok["slides"][0], sl_2p_ok["slides"][1], sl_2p_ok["slides"][2],
                        {"id": "piece-site-screening-idea", "section": "system", "kind": "content", "headline": "Piece 1 (Idea): Site Screening", "sub": "Why.", "beat": "piece:site-screening:idea"},
                        {"id": "piece-site-screening-method", "section": "system", "kind": "content", "headline": "Piece 1 (Method): Patching Sweep", "sub": "How.", "beat": "piece:site-screening:method"},
                        {"id": "piece-direction-finder-idea", "section": "system", "kind": "content", "headline": "Piece 2 (Idea): Direction Finder", "sub": "Why.", "beat": "piece:direction-finder:idea"},
                        {"id": "piece-direction-finder-method", "section": "system", "kind": "content", "headline": "Piece 2 (Method): Orthogonal Basis", "sub": "How.", "beat": "piece:direction-finder:method"},
                        sl_2p_ok["slides"][-2], sl_2p_ok["slides"][-1],
                    ])
                    sl_cap_missing = dict(sl_cap_ok, pieces=[sl_cap_ok["pieces"][0]])
                    cc_ok = H.canonical_capabilities_problems(sl_cap_ok, rv_cap)
                    cc_miss = H.canonical_capabilities_problems(sl_cap_missing, rv_cap)
                    l_cap_miss = H.lint_deck(d_2p_ok, storyline=sl_cap_missing, rv=rv_cap)
                    # Check loop role permissions + checkpoint application for CAPABILITY_APPROACH & CAPABILITY_STATUS
                    cap_loop = H.Loop(H.Paths(st_repo), H.base_state("cap-test", st_repo, "t", None, [], [], 5), None)
                    coder_a = H.Agent("t1.coder", "claude", "coder", "t1", "coder", st_repo)
                    plan_a = H.Agent("planner", "agy", "planner", None, "planner", st_repo)
                    ok_c, prob_c = cap_loop.check_record(coder_a, "CAPABILITY_STATUS: C1: done: tried", "s1", {})
                    ok_p, prob_p = cap_loop.check_record(
                        plan_a,
                        "CAPABILITY_STATUS: C1: done: Cleared the 90% bar.\n"
                        "CAPABILITY_APPROACH: C2: Rotated subspace patching with complement check.\n",
                        "c01", {"checkpoint": 1},
                    )
                    cap_loop.hold_record("c01", ok_p)
                    cap_loop.apply_record(1)
                    caps_after_cp = H.parse_capabilities((st_repo / "research" / "CAPABILITIES.md").read_text())
                    H.write_record(st_repo, (st_repo / "research" / "OBJECTIVE.md").read_text(),
                                   (st_repo / "research" / "MILESTONES.md").read_text(),
                                   "clear capabilities", capabilities="")
                    check(len(rv_cap["capabilities"]) == 3
                          and any(c["id"] == "C1" for c in rv_cap["milestones"][0]["capabilities"])
                          and any(h["kind"] == "capability" and h["id"] == "C2" for h in hits_cap)
                          and "## Technical capabilities (from research/CAPABILITIES.md)" in inp_cap_txt
                          and "slug: `site-screening`" in inp_cap_txt and "Old Probe" not in inp_cap_txt
                          and need_cap_rev and "capabilities" in r_cap_rev
                          and not cc_ok and any("Direction Finder" in e for e in cc_miss)
                          and any(w["check"] == "structure" and "Direction Finder" in w["detail"] for w in l_cap_miss["failures"])
                          and not ok_c and prob_c and len(ok_p) == 2 and not prob_p
                          and caps_after_cp[0]["status"] == "done"
                          and "Rotated subspace patching" in caps_after_cp[1]["approach"]
                          and "Isolate a compact linear subspace" in caps_after_cp[1]["idea"]
                          and not (st_repo / "research" / "CAPABILITIES.md").exists(),
                          f"CAPABILITIES.md integrates end-to-end across record_view, search, loop checkpoints, slides inputs, and canonical piece validation ({cc_ok}, {cc_miss}, {caps_after_cp})")
                    # A capability's slides start their titles with its number from the Milestones tab (C1, C2, ...)
                    def cap_deck(t1, t2):
                        return ('<section class="slide cover" data-section="system" data-slide-id="cover"><h1>Finding Circuits</h1></section>'
                                f'<section class="slide" data-section="system" data-slide-id="piece-site-screening-idea"><h2>{t1}</h2><p>Why.</p></section>'
                                f'<section class="slide" data-section="system" data-slide-id="piece-direction-finder-method"><h2>{t2}</h2><p>How.</p></section>')

                    def cap_fails(lint):
                        return [w for w in lint["failures"] if w["check"] == "headline" and "technical capability" in w["detail"]]
                    cap_bad = cap_fails(H.lint_deck(cap_deck("Piece 1 (Idea): Site Screening", "C1 (Method): Orthogonal Basis"), rv=rv_cap))
                    cap_good = cap_fails(H.lint_deck(cap_deck("C1 (Idea): Site Screening", "C2 (Method): Orthogonal Basis"), rv=rv_cap))
                    cap_none = cap_fails(H.lint_deck(cap_deck("Piece 1 (Idea): Site Screening", "Piece 2 (Method): Orthogonal Basis"),
                                                     rv={"on": True, "capabilities": []}))
                    sl_cap_num = dict(sl_cap_ok, slides=[dict(x, headline=re.sub(r"^Piece (\d)", r"C\1", x["headline"])) for x in sl_cap_ok["slides"]])
                    st_cap_bad = [e for e in H.check_storyline(sl_cap_ok, rv=rv_cap)["errors"] if "technical capability" in e]
                    st_cap_good = [e for e in H.check_storyline(sl_cap_num, rv=rv_cap)["errors"] if "technical capability" in e]
                    check(len(cap_bad) == 2 and cap_bad[0]["n"] == 2 and "start its title with C1" in cap_bad[0]["detail"]
                          and cap_bad[1]["n"] == 3 and "starts with C1" in cap_bad[1]["detail"] and "C2" in cap_bad[1]["detail"]
                          and not cap_good and not cap_none
                          and len(st_cap_bad) == 4 and not st_cap_good
                          and "C1 (Idea)" in inp_cap_txt,
                          f"a capability's slides must start their titles with its number, in the deck and the storyline "
                          f"({cap_bad}, {cap_good}, {st_cap_bad}, {st_cap_good})")
                    (st_repo / "research" / "claims.jsonl").write_text(
                        json.dumps({"id": "c-good", "milestone": "M1", "statement": "X reaches 90% on 50k held-out pairs.", "status": "supported",
                                    "evidence": [{"source": "exp-1", "shows": "0.90 accuracy across 50k pairs"}], "history": []}) + "\n"
                        + json.dumps({"id": "c-prop", "milestone": "M1", "statement": "X generalizes to Y.", "status": "proposed",
                                      "evidence": [], "history": []}) + "\n"
                    )
                    rv_p3 = H.record_view(st_repo)
                    res_p3 = H.jsonl_dicts(st_repo / H.RESULTS_FILE)
                    d_p3_bad = (
                        '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Question</h1></section>\n'
                        '<section class="slide" data-section="main" data-slide-id="m-jargon">'
                        '<h2>Method overview</h2>'
                        '<p>Here\'s the thing — our quiet-head ZZZZ check — not just fast, but exact — tracks a Quantum Metric (QM) on D003.</p></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="p-nums">'
                        '<h2>X beats every benchmark decisively</h2>'
                        '<p>Hit 90% on 50,000 pairs and 99% on unseen data <a href="#claim-c-good">c-good</a>.</p></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="p-firm">'
                        '<h2>X generalizes universally</h2>'
                        '<p>Works on every task <a href="#claim-c-prop">c-prop</a>.</p></section>'
                    )
                    l_p3 = H.lint_deck(d_p3_bad, rv=rv_p3, results=res_p3, story_text=good_story)
                    f_chks = {w["check"] for w in l_p3["failures"]}
                    w_chks = {w["check"] for w in l_p3["warnings"]}
                    term_details = " ".join(w["detail"] for w in l_p3["warnings"] if w["check"] == "terms")
                    untr_details = " ".join(w["detail"] for w in l_p3["warnings"] if w["check"] == "untraced")
                    check({"ids", "terms"} <= f_chks
                          and "quiet-head" in term_details and "ZZZZ" in term_details and "QM" not in term_details
                          and "untraced" in w_chks and "99%" in untr_details and "90%" not in untr_details and "50,000" not in untr_details
                          and "firmness" in w_chks and "filler" in w_chks,
                          f"Phase 3 lint catches undefined terms (skipping in-deck expansions), internal IDs, untraced numbers (normalizing 50k/50,000 & 0.90/90%), status firmness, and AI-tell filler ({l_p3['warnings']})")

                    # Phase 3 pipeline: pre-review automatic lint fix turn + cold-read probe gating (<4 fails review even with clarity=5)
                    p3_seq = []

                    def fake_p3_call(model, prompt, r, env, on_proc, is_stopped, what):
                        if "# Overview Slides storyline (read-only)" in prompt:
                            p3_seq.append("storyline")
                            return ("```story\n" + good_story + "```\n```storyline\n" + json.dumps(good_sl) + "\n```", "")
                        if "# Narrative critic (read-only)" in prompt:
                            p3_seq.append("critic")
                            return ({"decision": "pass", "score": 4.8, "summary": "Good.", "title_only_story": "X beats Y.", "fixes": []}, "")
                        if "# Slides cold read (read-only, deck text only)" in prompt:
                            p3_seq.append("cold_read")
                            stuck = [] if "(clarified)" in prompt else ["held-out"]
                            return ({"title_only_story": "X beats Y.", "newcomer_answers": [{"q": 1, "answer": "can't tell" if stuck else "Whether X beats Y."}],
                                     "operator_answers": [], "stuck_slides": [], "stuck_terms": stuck}, "")
                        if "# Slides review (read-only)" in prompt:
                            p3_seq.append("review")
                            clarified = "(clarified)" in prompt
                            # First review returns pass:True & clarity=5 & narrative=5, BUT probes=3 -> must FAIL and trigger revision!
                            return ({"pass": True, "clarity": 5, "narrative": 5, "probes": 5 if clarified else 3, "accurate": True,
                                     "summary": "Clear." if clarified else "Cold reader missed Q1.",
                                     "probe_scores": [{"probe": "N1", "grade": "right" if clarified else "can't tell"}],
                                     "issues": [] if clarified else [{"slide": "X beats Y by 10 points", "problem": "Missing context", "fix": "Spell out baseline."}]}, "")
                        if "## Blocking automatic checks to fix before review" in prompt:
                            p3_seq.append("lint_fix")
                            return (
                                '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Does X beat Y?</h1></section>\n'
                                '<section class="slide" data-section="progress" data-slide-id="f-main"><h2>X beats Y by 10 points</h2><p>Clean body.</p></section>',
                                "",
                            )
                        if "## Reviewer feedback to address" in prompt:
                            p3_seq.append("revise")
                            return (
                                '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Does X beat Y?</h1></section>\n'
                                '<section class="slide" data-section="progress" data-slide-id="f-main"><h2>X beats Y by 10 points</h2><p>Clean body (clarified).</p></section>',
                                "",
                            )
                        p3_seq.append("html_bad_lint")
                        # Round 0 intentionally includes internal ID D003 -> triggers automatic pre-review lint_fix turn!
                        return (
                            '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Does X beat Y?</h1></section>\n'
                            '<section class="slide" data-section="progress" data-slide-id="f-main"><h2>X beats Y by 10 points</h2><p>From D003.</p></section>',
                            "",
                        )

                    r_p3 = H.generate_slides(st_repo, rebuild=True, call=fake_p3_call)
                    check(r_p3["ok"]
                          and p3_seq == ["storyline", "critic", "html_bad_lint", "lint_fix", "cold_read", "review", "revise", "cold_read", "review"]
                          and r_p3["sent_back"] == 1 and r_p3["review"]["pass"] is True and r_p3["review"]["probes"] == 5
                          and not H.slides_job_file(st_repo).exists(),
                          f"Phase 3 pipeline runs pre-review lint_fix on blocking failures and enforces probes>=4 during cold-read review ({p3_seq}, {r_p3})")

                    # Overview Slides stage checkpoint & resume: interrupt right after lint_done, resume skips story/critic/html/lint_fix
                    p3_seq.clear()
                    sl_stop = [False]
                    def fake_p3_int(model, prompt, r, env, on_proc, is_stopped, what):
                        if "# Slides cold read" in prompt:
                            sl_stop[0] = True
                            return ({}, "Stopped.")
                        return fake_p3_call(model, prompt, r, env, on_proc, is_stopped, what)
                    r_slint = H.generate_slides(st_repo, rebuild=True, call=fake_p3_int,
                                                is_stopped=lambda: sl_stop[0], keep_job_on_stop=lambda: True)
                    sjob = H.resumable_slides_job(st_repo)
                    check(not r_slint["ok"] and r_slint.get("resumable") is True
                          and sjob and sjob["stage_done"] == "lint_done" and sjob["pid"] == 0
                          and (st_repo / H.LOOP / "slides" / "draft.html").exists(),
                          f"interrupting slides generation on app close keeps draft.html and stage checkpoint ({r_slint}, {sjob})")
                    p3_seq.clear()
                    r_slres = H.generate_slides(st_repo, resume=True, call=fake_p3_call)
                    check(r_slres["ok"]
                          and p3_seq == ["cold_read", "review", "revise", "cold_read", "review"]
                          and not H.slides_job_file(st_repo).exists()
                          and not (st_repo / H.LOOP / "slides" / "draft.html").exists(),
                          f"resuming slides skips completed story/critic/html/lint_fix stages and finishes cleanly ({p3_seq}, {r_slres})")

                    # Progress helpers: monotonic percentage & step markers for Milestones plain text and Overview Slides
                    pp_w = H.plain_progress_pct(0, 24, [(8, "writing", 0), (8, "writing", 0), (8, "writing", 0)])
                    pp_c = H.plain_progress_pct(0, 24, [(8, "cold_reading", 0), (8, "cold_reading", 0), (8, "writing", 0)], prev_pct=pp_w)
                    pp_r = H.plain_progress_pct(8, 24, [(8, "reviewing", 0), (8, "rewriting", 1)], prev_pct=pp_c)
                    pp_done = H.plain_progress_pct(24, 24, [], prev_pct=pp_r)
                    check(3 <= pp_w < pp_c < pp_r <= 99 and pp_done == 100
                          and H.plain_progress_pct(0, 24, [(8, "writing", 0)], prev_pct=50) == 50,
                          f"plain_progress_pct advances smoothly across in-flight chunk stages and stays monotonic ({pp_w}, {pp_c}, {pp_r}, {pp_done})")
                    sp_seq = []
                    prev_p = 0
                    for st_n, r_n in [("storyline", 0), ("critiquing", 0), ("writing", 0), ("fixing_lint", 0),
                                      ("cold_reading", 1), ("reviewing", 1), ("revising", 1), ("cold_reading", 2), ("reviewing", 2)]:
                        sp = H.slides_progress(st_n, two_stage=True, has_reviewer=True, cold_on=True, rnd=r_n, prev_pct=prev_p)
                        sp_seq.append(sp)
                        prev_p = sp["pct"]
                    pcts = [x["pct"] for x in sp_seq]
                    w_steps = {x["key"]: x["state"] for x in sp_seq[2]["steps"]}
                    check(all(pcts[i] < pcts[i + 1] for i in range(len(pcts) - 1)) and pcts[-1] <= 98
                          and w_steps == {"storyline": "done", "critiquing": "done", "writing": "active", "cold_reading": "pending", "reviewing": "pending"}
                          and any(x["key"] == "fixing_lint" and x["state"] == "active" for x in sp_seq[3]["steps"])
                          and any(x["key"] == "revising" and x["state"] == "active" for x in sp_seq[6]["steps"]),
                          f"slides_progress advances monotonically through stages and revision rounds with accurate step states ({pcts}, {w_steps})")

                    # Phase 4: story_template, newcomer export (Start here, used-only Terms, optional Check yourself off by default),
                    # and human-edited story.md driving the next storyline pass without being overwritten
                    tpl = H.story_template(st_repo)
                    check(H.story_problems(tpl) == [], f"story_template builds a valid starter contract ({H.story_problems(tpl)})")
                    (st_repo / "research" / "OBJECTIVE.md").write_text(
                        "# Scientific objective\n## Question\nDoes X beat Y?\n\n"
                        "## Terms\n"
                        "- **held-out**: data kept aside during training so accuracy tests generalization.\n"
                        "- **unused-zorblax**: a term never mentioned in any slide.\n"
                    )
                    (st_repo / H.LOOP / "slides" / "deck.html").write_text(
                        '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Does X beat Y?</h1></section>\n'
                        '<section class="slide" data-section="progress" data-slide-id="f-main">'
                        '<h2>X beats Y on held-out data</h2><p>Accuracy reaches 90% on held-out pairs.</p></section>\n'
                    )
                    _, exp_def = H.export_slides_html(st_repo, check_yourself=False)
                    _, exp_quiz = H.export_slides_html(st_repo, check_yourself=True)
                    check("Start here: what you will be able to answer" in exp_def
                          and exp_def.find('data-slide-id="cover"') < exp_def.find('data-slide-id="export-start-here"') < exp_def.find('data-slide-id="f-main"')
                          and "Terms used in this deck" in exp_def
                          and "held-out" in exp_def.split("Terms used in this deck", 1)[1]
                          and "unused-zorblax" not in exp_def
                          and "Check yourself" not in exp_def,
                          "Phase 4 export includes Start here (after cover) and Terms used in this deck (used terms only) while omitting Check yourself by default")
                    check("Check yourself" in exp_quiz and "Check yourself: answers" in exp_quiz,
                          "Phase 4 export includes Check yourself retrieval-practice slides when check_yourself=True")
                    # Editing story.md with human_edited=True preserves the human contract and feeds it into the next storyline pass
                    edited_story = good_story.replace("X beats Y by 10 points on held-out data.", "HUMAN_MAIN_POINT: X beats Y cleanly across 3 seeds.")
                    H.write_story(st_repo, edited_story, human_edited=True, strict=True)
                    saw_human_story = []

                    def fake_p4_call(model, prompt, r, env, on_proc, is_stopped, what):
                        if "# Overview Slides storyline (read-only)" in prompt:
                            saw_human_story.append(("storyline", "Reuse the existing `story.md` unchanged" in prompt))
                            sl2 = dict(good_sl, main_point="HUMAN_MAIN_POINT: X beats Y cleanly across 3 seeds.")
                            return ("```storyline\n" + json.dumps(sl2) + "\n```", "")
                        if "# Narrative critic (read-only)" in prompt:
                            saw_human_story.append(("critic", "HUMAN_MAIN_POINT" in prompt))
                            return ({"decision": "pass", "score": 4.9, "summary": "Aligned.", "title_only_story": "X beats Y.", "fixes": []}, "")
                        if "# Slides cold read (read-only, deck text only)" in prompt:
                            return ({"title_only_story": "X beats Y.", "newcomer_answers": [], "operator_answers": [], "stuck_slides": [], "stuck_terms": []}, "")
                        if "# Slides review (read-only)" in prompt:
                            return ({"pass": True, "clarity": 5, "narrative": 5, "probes": 5, "accurate": True, "summary": "Good.", "issues": []}, "")
                        return (
                            '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Does X beat Y?</h1></section>\n'
                            '<section class="slide" data-section="progress" data-slide-id="f-main"><h2>X beats Y cleanly across 3 seeds</h2><p>Updated from human story.</p></section>',
                            "",
                        )

                    r_p4 = H.generate_slides(st_repo, rebuild=True, call=fake_p4_call)
                    check(r_p4["ok"]
                          and ("storyline", True) in saw_human_story
                          and ("critic", True) in saw_human_story
                          and "HUMAN_MAIN_POINT" in H.read_story(st_repo)
                          and H.load_storyline(st_repo).get("main_point", "").startswith("HUMAN_MAIN_POINT"),
                          f"editing story.md preserves human edits and drives the next storyline pass ({saw_human_story})")

                    # Phase 5: browser render fit feedback (fit.json -> format_fit_feedback -> writer + reviewer prompts)
                    H.save_fit_report(st_repo, 1, [{"n": 1, "id": "cover", "title": "Cover", "fit": 1.0, "overflow": False}])
                    check(H.format_fit_feedback(st_repo, 1) == "",
                          "format_fit_feedback stays silent when every slide fits cleanly at 1280x720")
                    H.save_fit_report(st_repo, 2, [
                        {"n": 2, "id": "f-main", "title": "Dense slide", "fit": 0.76, "overflow": True},
                        {"n": 3, "id": "f-tight", "title": "Tight slide", "fit": 0.84, "overflow": False},
                    ])
                    ff_txt = H.format_fit_feedback(st_repo)
                    check("Dense slide" in ff_txt and "overflowed" in ff_txt
                          and "Tight slide" in ff_txt and "84%" in ff_txt
                          and ff_txt.find("Dense slide") < ff_txt.find("Tight slide"),
                          f"format_fit_feedback highlights overflowed slides before shrunk slides ({ff_txt!r})")
                    saw_fit = []

                    def fake_p5_call(model, prompt, r, env, on_proc, is_stopped, what):
                        if "# Overview Slides (read-only generation)" in prompt:
                            saw_fit.append(("writer", "Render fit feedback" in prompt and "Dense slide" in prompt))
                            return (
                                '<section class="slide cover" data-section="main" data-slide-id="cover"><h1>Does X beat Y?</h1></section>\n'
                                '<section class="slide" data-section="progress" data-slide-id="f-main"><h2>X beats Y cleanly</h2><p>Split cleanly.</p></section>',
                                "",
                            )
                        if "# Slides cold read" in prompt:
                            return ({"title_only_story": "X beats Y.", "newcomer_answers": [], "operator_answers": [], "stuck_slides": [], "stuck_terms": []}, "")
                        if "# Slides review (read-only)" in prompt:
                            saw_fit.append(("reviewer", "Render fit feedback" in prompt and "Dense slide" in prompt))
                            return ({"pass": True, "clarity": 5, "narrative": 5, "probes": 5, "accurate": True, "summary": "Good.", "issues": []}, "")
                        return ("", "")

                    r_p5 = H.generate_slides(st_repo, request="Split dense slide", rebuild=False, call=fake_p5_call)
                    check(r_p5["ok"] and ("writer", True) in saw_fit and ("reviewer", True) in saw_fit,
                          f"Phase 5 render fit feedback reaches both writer and reviewer ({saw_fit})")
                finally:
                    shutil.rmtree(st_repo, ignore_errors=True)
            finally:
                shutil.rmtree(sr_repo, ignore_errors=True)

            # 8) Auto-fallback & preflight when one or more CLIs aren't installed on PATH
            def make_bin(*names):
                d = Path(tempfile.mkdtemp(prefix="sloop-bin-"))
                for nm in names:
                    f = d / nm
                    f.write_text("#!/bin/sh\nexit 0\n")
                    f.chmod(0o755)
                return d

            bins = [make_bin("claude"), make_bin("claude", "codex"), make_bin("agy", "claude"), make_bin()]
            try:
                b_cl, b_cl_cx, b_agy_cl, b_none = [str(b) for b in bins]
                pf_cl = cfg_mod.preflight_roles(path=b_cl, include_reporter=True)
                check(pf_cl["ok"] and all(r["kind"] == "claude" for r in pf_cl["roles"].values())
                      and "--permission-mode" in pf_cl["roles"]["coder"]["args"]
                      and "--mode=auto" not in pf_cl["roles"]["coder"]["args"]
                      and "Antigravity" in pf_cl["fallback_note"] and "Codex" in pf_cl["fallback_note"]
                      and "Claude Code" in pf_cl["fallback_note"],
                      f"Claude-only PATH auto-falls back all default roles cleanly with Claude args ({pf_cl['fallback_note']!r})")
                ec_cl = cfg_mod.editable_config(path=b_cl)
                check(all(v == "Claude Code" for v in ec_cl["role_defaults"].values())
                      and ec_cl["values"]["PLANNER_MODEL"] == "",
                      f"editable_config reports effective fallback defaults when only Claude is installed ({ec_cl['role_defaults']})")

                pf_cl_cx = cfg_mod.preflight_roles(path=b_cl_cx, include_reporter=True)
                check(pf_cl_cx["ok"] and pf_cl_cx["roles"]["planner"]["kind"] == "claude"
                      and pf_cl_cx["roles"]["coder"]["kind"] == "codex"
                      and pf_cl_cx["roles"]["bugs"]["kind"] == "claude"
                      and pf_cl_cx["roles"]["science"]["kind"] == "claude",
                      f"Claude+Codex PATH preserves dual-provider review ({ {k: v['kind'] for k, v in pf_cl_cx['roles'].items()} })")

                pf_agy_cl = cfg_mod.preflight_roles(path=b_agy_cl)
                check(pf_agy_cl["ok"] and pf_agy_cl["roles"]["coder"]["kind"] == "agy"
                      and pf_agy_cl["roles"]["bugs"]["kind"] == "agy"
                      and pf_agy_cl["roles"]["science"]["kind"] == "claude",
                      f"Antigravity+Claude PATH falls back Coder to Antigravity while keeping dual-provider review ({ {k: v['kind'] for k, v in pf_agy_cl['roles'].items()} })")

                pf_none = cfg_mod.preflight_roles(path=b_none)
                check((not pf_none["ok"]) and pf_none["installed_clis"] == []
                      and "No supported agent CLI" in pf_none["message"],
                      f"zero installed CLIs fails preflight with clear guidance ({pf_none['message']!r})")

                # Explicit override pointing at an uninstalled CLI fails preflight instead of silently falling back
                cfg_mod.update_user_config({"CODER_MODEL": "codex:gpt-5.4@high"})
                pf_exp = cfg_mod.preflight_roles(path=b_cl)
                check((not pf_exp["ok"]) and len(pf_exp["missing"]) == 1
                      and pf_exp["missing"][0]["role"] == "coder" and pf_exp["missing"][0]["explicit"] is True
                      and "Coder is set to Codex" in pf_exp["message"],
                      f"explicitly configured missing CLI fails preflight cleanly ({pf_exp['message']!r})")
                cfg_mod.update_user_config({"CODER_MODEL": ""})
            finally:
                for b in bins:
                    shutil.rmtree(b, ignore_errors=True)
        finally:
            if orig_cfg is None:
                cfg_file.unlink(missing_ok=True)
            else:
                cfg_file.write_text(orig_cfg)
            cfg_mod._load_user_config()
            H.reload_config()

    # Smart per-role context lifecycle, /compact vs /clear, turn-age tracking, and compact fresh-start handoffs
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        gsh = lambda *a: subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, check=True)
        gsh("init", "-q", "-b", "main")
        gsh("config", "user.name", "test")
        gsh("config", "user.email", "test@example.com")
        (repo / "src").mkdir()
        (repo / "src" / "model.py").write_text("x = 1\n")
        (repo / "research").mkdir()
        (repo / "research" / "OBJECTIVE.md").write_text("# Objective\nTest context lifecycle.\n")
        (repo / "research" / "MILESTONES.md").write_text(MILESTONES)
        gsh("add", "-A")
        gsh("commit", "-q", "-m", "initial code")
        (repo / "src" / "eval.py").write_text("y = 2\n")
        gsh("add", "-A")
        gsh("commit", "-q", "-m", "add eval script")

        cfg_mod = H._config
        check(cfg_mod.RESET_AT_CHECKPOINT is False
              and cfg_mod.PLANNER_COMPACT_CHECKPOINTS == 8 and cfg_mod.PLANNER_RESET_CHECKPOINTS == 16
              and cfg_mod.CODER_COMPACT_TURNS == 8 and cfg_mod.CODER_RESET_TURNS == 18
              and cfg_mod.REVIEWER_RESET_TURNS == 6
              and cfg_mod.PLANNER_MODEL == "agy:gemini-4-neon@xhigh"
              and cfg_mod.CODER_MODEL == "codex:gpt-6.3-astra@high"
              and cfg_mod.BUGS_MODEL == "agy:gemini-4-neon@high"
              and cfg_mod.SCIENCE_MODEL == "claude:opus@xhigh"
              and cfg_mod.PLAIN_MODEL == "claude:opus@high"
              and cfg_mod.PLAIN_REVIEW_MODEL == "codex:gpt-6.3-astra@high"
              and cfg_mod.REPORTER_MODEL == "claude:opus@high"
              and cfg_mod.SLIDES_REVIEW_MODEL == "agy:gemini-4-neon@high"
              and cfg_mod.DATAVIZ_MODEL == "claude:opus@high"
              and cfg_mod.DATAVIZ_REVIEW_MODEL == "codex:gpt-6.3-astra@high"
              and cfg_mod.COMPACT_COMMAND["claude"].startswith("/compact")
              and cfg_mod.COMPACT_COMMAND["codex"].startswith("/compact")
              and cfg_mod.COMPACT_COMMAND["agy"] == "",
              "default context-policy & role-model settings use recommended budgets and cross-family defaults")
        # Bounds validation in _coerce_setting
        check(cfg_mod._coerce_setting("PLANNER_COMPACT_CHECKPOINTS", "0") == 0
              and cfg_mod._coerce_setting("PLANNER_RESET_CHECKPOINTS", "12") == 12
              and cfg_mod._coerce_setting("CODER_COMPACT_TURNS", 12) == 12
              and cfg_mod._coerce_setting("CODER_RESET_TURNS", 20) == 20
              and cfg_mod._coerce_setting("REVIEWER_RESET_TURNS", 6) == 6,
              "_coerce_setting accepts valid context-policy turn/checkpoint budgets")
        bad_bound = False
        try:
            cfg_mod._coerce_setting("CODER_RESET_TURNS", -1)
        except ValueError:
            bad_bound = True
        check(bad_bound, "_coerce_setting rejects negative context-policy values")
        # Legacy PLANNER_RESET_EVERY in older herdr_loop_config.py maps to compact=N, reset=2*N unless overridden
        _cf = cfg_mod.config_file()
        _orig_cf = _cf.read_text() if _cf.exists() else None
        try:
            _cf.write_text("PLANNER_RESET_EVERY = 5\n")
            cfg_mod._load_user_config()
            check(cfg_mod.PLANNER_COMPACT_CHECKPOINTS == 5 and cfg_mod.PLANNER_RESET_CHECKPOINTS == 10,
                  "legacy PLANNER_RESET_EVERY maps to PLANNER_COMPACT_CHECKPOINTS=N and PLANNER_RESET_CHECKPOINTS=2*N")
        finally:
            if _orig_cf is None:
                _cf.unlink(missing_ok=True)
            else:
                _cf.write_text(_orig_cf)
            cfg_mod._load_user_config()

        p = H.Paths(repo)
        p.root.mkdir(parents=True, exist_ok=True)
        p.cps.mkdir(parents=True, exist_ok=True)
        p.directives.mkdir(parents=True, exist_ok=True)
        p.protocol.write_text("# Protocol\n")
        p.notebook.write_text("# Notebook\nProgress.\n")
        p.notes.write_text("# Standing instructions\n- Always run pytest before committing.\n")
        p.plan.write_text("# Plan P001\n## Workstream: baseline\n### Milestone\nM1\n### Objective\nBuild baseline.\n")
        (p.root / "DIRECTIVE.md").write_text(
            "# Directive D001 · workstream `baseline` (team t1)\n"
            "_From the planner's plan P001 at checkpoint c00. The full plan is in `.herdr-loop/PLAN.md`._\n\n"
            "### Milestone\nM1\n### Objective\nBuild baseline.\n"
        )

        class FakeCtxLoop:
            def __init__(self):
                self.p, self.repo = p, repo
                self.lock = threading.RLock()
                self.rules = H.load_rules()
                self.rules_sig = (H.rules_signature(), True)
                self.holds = {}
                self.blocked = set()
                self.events = []
                self.cleared = []
                self.compacted = []
                self.cards_seen = []
                self.st = {
                    "run_id": "r-ctx", "plan_no": 1, "checkpoint_every": 5, "phase": "running",
                    "branch": "main", "goal_files": [], "prior": [], "prefix": "ctx",
                    "checkpoints": [], "checkpoint": None, "tells": {}, "notes_seen": {}, "protocol_seen": {},
                    "orders": [], "pending": [], "proposals": [], "convo": [], "review_errors": [],
                    "teams": {
                        "t1": {
                            "id": "t1", "active": True, "workstream": "baseline", "title": "baseline",
                            "directive": "D001", "milestone": "M1", "workdir": ".", "branch": "main",
                            "phase": "coder", "phase_started": time.time(), "phase_head": None,
                            "step": None, "last_step": 1, "steps_since_cp": 2, "cp_steps": [1],
                            "health": H.new_health(), "wait": None, "wait_result": None, "coder_status": None,
                            "new_directive": False, "directive_held_back": False,
                            "rot_flag": False, "directive_completed": False,
                            "integrate": [], "results_offset": 0, "error": None,
                        }
                    },
                    "agents": {
                        "planner": {"name": "ctx-planner", "kind": "claude", "role": "planner", "team": None,
                                    "fresh": False, "compact": False, "turns": 2, "turns_since_reset": 2,
                                    "turns_since_compact": 2, "pane": None},
                        "t1.coder": {"name": "ctx-t1-coder", "kind": "claude", "role": "coder", "team": "t1",
                                     "fresh": False, "compact": False, "turns": 2, "turns_since_reset": 2,
                                     "turns_since_compact": 2, "pane": None},
                        "t1.bugs": {"name": "ctx-t1-bugs", "kind": "codex", "role": "bugs", "team": "t1",
                                    "fresh": False, "compact": False, "turns": 2, "turns_since_reset": 2,
                                    "turns_since_compact": 2, "pane": None},
                        "t1.science": {"name": "ctx-t1-science", "kind": "claude", "role": "science", "team": "t1",
                                       "fresh": False, "compact": False, "turns": 2, "turns_since_reset": 2,
                                       "turns_since_compact": 2, "pane": None},
                    },
                }
                self.agents = {}
                H.Loop.rebuild_agents(self)

            def save(self):
                H.save_json(self.p.state, self.st)

            def ev(self, msg):
                self.events.append(msg)

            def settle(self, a):
                pass

            def refresh_rules(self):
                pass

            def mirror_shared(self, tid):
                pass

            def clear_context(self, a):
                self.cleared.append(a.id)
                return True

            def compact_context(self, a):
                cmd = (cfg_mod.COMPACT_COMMAND.get(a.kind) or "").strip()
                if not cmd:
                    return False
                self.compacted.append((a.id, cmd))
                return True

            def prompt_and_wait(self, a, prompt):
                m = re.search(r"read `([^`]+)`", prompt)
                if m:
                    self.cards_seen.append((a.id, (a.cwd / m.group(1)).read_text()))

            def apply_record(self, k):
                return []

            def feed_add(self, entry):
                pass

            def request_slides(self, *a, **kw):
                pass

            def request_briefing(self, *a, **kw):
                pass

            request_advice = request_briefing

            def ensure_team_agents(self, tid):
                pass

            def archive_old(self):
                pass

            def storage_hygiene(self, k):
                pass

            def fire_event(self, *a, **kw):
                pass

            def alert(self, *a, **kw):
                pass

            def max_teams(self):
                return 2

            def can_parallel(self):
                return True

            def write_status_md(self):
                pass

            def resolve_human(self, a, card, out, key, v, det, default):
                return v, det

            def scan_record(self, *a, **kw):
                pass

            def check_proposal(self, *a, **kw):
                pass

            def check_plan_milestones(self, *a, **kw):
                pass

            def marker_turn(self, a, card, make_card, out, key, default, label):
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("## For the human\nOK.\nPLAN: CONTINUE\n")
                return "CONTINUE", "", False

            def settings_changed(self, a):
                return ""

        for mname in (
            "record_on", "milestones", "capabilities", "goal_edit_ids", "pending_record",
            "team", "team_dir", "is_isolated", "loop_dir", "step_dir", "cp_dir",
            "agent_of", "active_teams", "R", "header", "directive_label", "record_lines", "record_part",
            "rule_lines", "orders_block", "write_block", "coder_card", "turn", "_prepare_assignments", "cp_apply", "queue_publication", "flush_steps", "cp_planner",
            "plan_milestones_problem", "local_replan_team", "local_replan_card", "new_team_state", "add_team", "role_spec",
            "reminder", "last_tag", "code_base", "request_about", "compact_supported", "_coder_compaction_healthy",
        ):
            setattr(FakeCtxLoop, mname, getattr(H.Loop, mname))

        cl = FakeCtxLoop()
        cl.stop_req = threading.Event()
        # 1) cp_apply on continuing workstream with unchanged directive keeps BOTH coder and reviewers warm
        cl.st["checkpoint"] = {"id": 1, "reason": "scheduled", "plan_value": "CONTINUE"}
        cl.cp_apply(1)
        check(not cl.st["agents"]["t1.coder"]["fresh"] and not cl.st["agents"]["t1.coder"]["compact"]
              and not cl.st["agents"]["t1.bugs"]["fresh"] and not cl.st["agents"]["t1.science"]["fresh"],
              "cp_apply on unchanged continuing workstream keeps coder and reviewers warm")

        # 2) cp_apply on same workstream with updated directive body keeps BOTH coder and reviewers warm
        p.plan.write_text("# Plan P003\n## Workstream: baseline\n### Milestone\nM1\n### Objective\nRun 3-seed validation.\n")
        cl.st["checkpoint"] = {"id": 2, "reason": "scheduled", "plan_value": "CONTINUE"}
        cl.cp_apply(2)
        check(not cl.st["agents"]["t1.coder"]["fresh"] and not cl.st["agents"]["t1.coder"]["compact"]
              and not cl.st["agents"]["t1.bugs"]["fresh"] and not cl.st["agents"]["t1.science"]["fresh"],
              "cp_apply with routine directive body edit on same milestone keeps coder and reviewers warm")

        # 2b) cp_apply with renamed workstream slug on the SAME milestone soft-compacts coder instead of wiping team
        p.plan.write_text("# Plan P004\n## Workstream: baseline-confirmation\n### Milestone\nM1\n### Objective\nConfirm baseline.\n")
        cl.st["checkpoint"] = {"id": 2, "reason": "scheduled", "plan_value": "CONTINUE"}
        cl.cp_apply(2)
        check(not cl.st["agents"]["t1.coder"]["fresh"] and cl.st["agents"]["t1.coder"]["compact"] is True
              and not cl.st["agents"]["t1.bugs"]["fresh"] and not cl.st["agents"]["t1.science"]["fresh"],
              "cp_apply with workstream slug rename within the same milestone soft-compacts coder and keeps reviewers warm")

        # 3) cp_apply when rot_flag is set hard-resets coder and reviewers and clears rot_flag
        for r in ("coder", "bugs", "science"):
            cl.st["agents"][f"t1.{r}"].update(fresh=False, compact=False)
        cl.st["teams"]["t1"]["rot_flag"] = True
        cl.st["checkpoint"] = {"id": 3, "reason": "OFF_TRACK", "plan_value": "CONTINUE"}
        cl.cp_apply(3)
        check(cl.st["agents"]["t1.coder"]["fresh"] is True and cl.st["agents"]["t1.bugs"]["fresh"] is True
              and cl.st["agents"]["t1.science"]["fresh"] is True and not cl.st["teams"]["t1"].get("rot_flag"),
              "cp_apply with rot_flag hard-resets coder and reviewers and clears rot_flag")

        # 4) cp_apply on milestone switch hard-resets all team roles
        for r in ("coder", "bugs", "science"):
            cl.st["agents"][f"t1.{r}"].update(fresh=False, compact=False)
        p.plan.write_text("# Plan P005\n## Workstream: ablation\n### Milestone\nM2\n### Objective\nRun ablation.\n")
        cl.st["checkpoint"] = {"id": 4, "reason": "pivot", "plan_value": "CONTINUE"}
        cl.cp_apply(4)
        check(all(cl.st["agents"][f"t1.{r}"]["fresh"] is True for r in ("coder", "bugs", "science")),
              "cp_apply on milestone switch hard-resets all team roles")

        # 5) Legacy RESET_AT_CHECKPOINT = True forces hard reset on unchanged workstream
        for r in ("coder", "bugs", "science"):
            cl.st["agents"][f"t1.{r}"].update(fresh=False, compact=False)
        orig_reset_cp = cfg_mod.RESET_AT_CHECKPOINT
        try:
            cfg_mod.RESET_AT_CHECKPOINT = True
            cl.st["checkpoint"] = {"id": 5, "reason": "scheduled", "plan_value": "CONTINUE"}
            cl.cp_apply(5)
            check(all(cl.st["agents"][f"t1.{r}"]["fresh"] is True for r in ("coder", "bugs", "science")),
                  "legacy RESET_AT_CHECKPOINT=True still hard-resets all team roles at checkpoints")
        finally:
            cfg_mod.RESET_AT_CHECKPOINT = orig_reset_cp

        # 6) local_replan_team on same milestone keeps coder and reviewers warm below turn cap, resetting reviewer only at cap
        for r in ("coder", "bugs", "science"):
            cl.st["agents"][f"t1.{r}"].update(fresh=False, compact=False, turns_since_reset=2, turns_since_compact=2)
        cl.st["agents"]["t1.science"]["turns_since_reset"] = cfg_mod.REVIEWER_RESET_TURNS
        def fake_lr_marker(a, card, make_card, out, key, default, label):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text("## For the human\nNext directive.\nPLAN: CONTINUE\n")
            dir_out = out.with_name(out.name.replace(".md", ".directive.md"))
            dir_out.write_text("## Workstream: ablation\n### Milestone\nM2\n### Objective\nAblation part 2.\n")
            return "CONTINUE", "", False
        cl.marker_turn = fake_lr_marker
        ok_lr = cl.local_replan_team("t1")
        check(ok_lr and not cl.st["agents"]["t1.coder"]["fresh"] and not cl.st["agents"]["t1.coder"]["compact"]
              and not cl.st["agents"]["t1.bugs"]["fresh"] and cl.st["agents"]["t1.science"]["fresh"] is True,
              "local_replan_team on same milestone keeps coder and under-budget reviewer warm while resetting reviewer at cap")

        # 7) Planner age starts at a real clear, with a safety ceiling even without a milestone switch.
        orig_pc, orig_pr = cfg_mod.PLANNER_COMPACT_CHECKPOINTS, cfg_mod.PLANNER_RESET_CHECKPOINTS
        try:
            cfg_mod.PLANNER_COMPACT_CHECKPOINTS = 3
            cfg_mod.PLANNER_RESET_CHECKPOINTS = 5
            def fake_cp_marker(a, card, make_card, out, key, default, label, **kwargs):
                cl.p.plan.write_text("## Workstream: ablation\n### Milestone\nM2\n### Objective\nContinue.\n")
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("## For the human\nOK.\nPLAN: CONTINUE\n")
                return "CONTINUE", "", False
            cl.marker_turn = fake_cp_marker
            cl.st["agents"]["planner"].update(fresh=False, compact=False, reset_checkpoint=0)
            cl.st["checkpoint"] = {"id": 3, "reason": "c3", "stage": "planner", "stage_started": 0.0}
            cl.cp_planner(3)
            soft_ok = cl.st["agents"]["planner"]["compact"] is True and cl.st["agents"]["planner"]["fresh"] is False
            cl.st["agents"]["planner"].update(fresh=False, compact=False)
            cl.st["checkpoint"] = {"id": 5, "reason": "c5", "stage": "planner", "stage_started": 0.0}
            cl.cp_planner(5)
            deferred = not cl.st["agents"]["planner"]["fresh"]
            # At age 10, the hard ceiling wins. An earlier manual reset moved the origin to c05.
            cl.st["agents"]["planner"].update(fresh=False, compact=False, reset_checkpoint=5)
            cfg_mod.PLANNER_COMPACT_CHECKPOINTS = 2
            cl.st["checkpoint"] = {"id": 15, "reason": "c15", "stage": "planner", "stage_started": 0.0}
            cl.cp_planner(15)
            both_ok = cl.st["agents"]["planner"]["fresh"] is True and cl.st["agents"]["planner"]["compact"] is False
            check(soft_ok and deferred and both_ok,
                  "cp_planner compacts, stays warm through the threshold, then clears at the safety ceiling")
        finally:
            cfg_mod.PLANNER_COMPACT_CHECKPOINTS, cfg_mod.PLANNER_RESET_CHECKPOINTS = orig_pc, orig_pr

        # 8) turn() enforces CODER_COMPACT_TURNS, CODER_RESET_TURNS, REVIEWER_RESET_TURNS, keep=True, and agy native auto-compact
        orig_cc, orig_cr, orig_rr = cfg_mod.CODER_COMPACT_TURNS, cfg_mod.CODER_RESET_TURNS, cfg_mod.REVIEWER_RESET_TURNS
        try:
            cfg_mod.CODER_COMPACT_TURNS = 2
            cfg_mod.CODER_RESET_TURNS = 4
            cfg_mod.REVIEWER_RESET_TURNS = 2
            coder = cl.agents["t1.coder"]
            cl.st["agents"]["t1.coder"].update(fresh=True, compact=False, turns=0, turns_since_reset=0, turns_since_compact=0)
            cl.cleared.clear()
            cl.compacted.clear()
            fresh_flags = []
            def run_coder_turn(idx, keep=False):
                calls_cnt = [0]
                def chk():
                    calls_cnt[0] += 1
                    return "ok" if calls_cnt[0] > 2 else None
                def mk(f):
                    fresh_flags.append(f)
                    return f"# Card {idx}\n" + ("**Fresh context.**\n" if f else "")
                cl.turn(coder, p.root / f"c{idx}.task.md", mk, chk, "", f"t{idx}", keep=keep)
            run_coder_turn(1)  # turns 0->1, fresh=True (no clear since prev_turns==0)
            run_coder_turn(2)  # turns 1->2, warm
            run_coder_turn(3)  # tsr=2, tsc=2 -> /compact (still warm!)
            run_coder_turn(4)  # tsr=3, tsc=1 -> warm
            run_coder_turn(5)  # tsr=4, tsc=2 -> /compact again (mid-directive hard reset deferred up to 2x ceiling = 8)
            cast = cl.st["agents"]["t1.coder"]
            check(fresh_flags == [True, False, False, False, False]
                  and not cl.cleared and len(cl.compacted) == 2 and cl.compacted[0][0] == "t1.coder"
                  and cast["turns"] == 5 and cast["turns_since_reset"] == 5 and cast["turns_since_compact"] == 1,
                  f"turn() compacts at CODER_COMPACT_TURNS and defers routine mid-directive reset while compaction is healthy "
                  f"(fresh={fresh_flags}, cleared={cl.cleared}, compacted={cl.compacted}, ast={cast})")
            # At 2x CODER_RESET_TURNS (8), mid-directive hard ceiling forces /clear
            cast["turns_since_reset"] = 8
            run_coder_turn(55)
            check(fresh_flags[-1] is True and cl.cleared == ["t1.coder"]
                  and cast["turns_since_reset"] == 1 and cast["turns_since_compact"] == 1,
                  f"turn() enforces 2x CODER_RESET_TURNS hard ceiling mid-directive (cleared={cl.cleared}, ast={cast})")
            # keep=True follow-up must NOT clear or compact even when tsr >= 2*CODER_RESET_TURNS
            cast.update(turns_since_reset=10, turns_since_compact=10, fresh=True, compact=True)
            cl.cleared.clear()
            cl.compacted.clear()
            run_coder_turn(6, keep=True)
            check(not cl.cleared and not cl.compacted and cast["fresh"] is True,
                  "keep=True follow-up never clears or compacts context even above turn limits")
            # agy coder skips /compact command (unsupported), preserves turns_since_compact, and keeps normal hard reset
            coder.kind = "agy"
            cast.update(kind="agy", fresh=False, compact=False, turns=2, turns_since_reset=2, turns_since_compact=2)
            cl.cleared.clear()
            cl.compacted.clear()
            run_coder_turn(7)
            check(not cl.cleared and not cl.compacted and cast["compact_status"] == "unsupported"
                  and cast["turns_since_compact"] == 3 and cast["turns_since_reset"] == 3,
                  f"Antigravity coder skips /compact without falsely resetting turns_since_compact (ast={cast})")
            # The reviewer keeps context through the next fix, up to the safety ceiling.
            bugs = cl.agents["t1.bugs"]
            cl.st["agents"]["t1.bugs"].update(fresh=False, compact=False, turns=2, turns_since_reset=2, turns_since_compact=2)
            cl.cleared.clear()
            rev_fresh = []
            c_chk = [0]
            cl.turn(bugs, p.root / "r1.task.md", lambda f: (rev_fresh.append(f) or "# Rev\n"),
                    lambda: (c_chk.__setitem__(0, c_chk[0] + 1) or ("ok" if c_chk[0] > 2 else None)), "", "rev")
            check(rev_fresh == [False] and not cl.cleared,
                  "reviewer keeps context within an assignment at REVIEWER_RESET_TURNS")
            cl.st["agents"]["t1.bugs"]["turns_since_reset"] = 4
            c_chk[0] = 0
            cl.turn(bugs, p.root / "r2.task.md", lambda f: (rev_fresh.append(f) or "# Rev\n"),
                    lambda: (c_chk.__setitem__(0, c_chk[0] + 1) or ("ok" if c_chk[0] > 2 else None)), "", "rev")
            check(rev_fresh[-1] and cl.cleared == ["t1.bugs"] and cl.st["agents"]["t1.bugs"]["turns_since_reset"] == 1,
                  "reviewer resets at twice the turn threshold during a long assignment")
        finally:
            cfg_mod.CODER_COMPACT_TURNS, cfg_mod.CODER_RESET_TURNS, cfg_mod.REVIEWER_RESET_TURNS = orig_cc, orig_cr, orig_rr

        # 9) Fresh card inlines short DIRECTIVE.md & NOTES.md and builds deterministic handoff snapshot
        sd1 = p.root / "steps" / "0001"
        sd1.mkdir(parents=True, exist_ok=True)
        (sd1 / "review-bugs.md").write_text(
            "## MUST FIX\n- Fix seed determinism in eval.py\n## SHOULD FIX\n- Minor formatting\nVERDICT: CHANGES\n"
        )
        p.feed.write_text(json.dumps({
            "kind": "step", "team": "t1", "step": 1, "status": "STEP_DONE",
            "verdicts": {"bugs": "CHANGES", "science": "OK"},
            "summary": "Added evaluation harness and ran initial baseline check.",
        }) + "\n")
        cl.st["teams"]["t1"].update(last_step=1, new_directive=True)
        fresh_card = cl.coder_card("t1", 2, fresh=True)
        check("### Current directive" in fresh_card and "Ablation part 2." in fresh_card
              and "### Standing instructions" in fresh_card and "Always run pytest" in fresh_card
              and "### Handoff from recent steps" in fresh_card
              and "Step 1 (STEP_DONE; bugs=CHANGES, science=OK)" in fresh_card
              and "`src/eval.py`" in fresh_card
              and "Open MUST FIX (step 1, bugs): Fix seed determinism in eval.py" in fresh_card
              and "- `.herdr-loop/DIRECTIVE.md`: your team's directive" not in fresh_card
              and "- `.herdr-loop/NOTES.md`: standing instructions" not in fresh_card
              and "inlined above" in fresh_card,
              "fresh coder_card inlines short DIRECTIVE.md & NOTES.md, omits redundant read items, and adds deterministic handoff")
        # Oversized NOTES.md falls back to file-path read list instead of bloating card
        p.notes.write_text("# Standing instructions\n" + ("- Rule line for testing length cap.\n" * 80))
        big_card = cl.coder_card("t1", 3, fresh=True)
        check("### Standing instructions" not in big_card and "NOTES.md`: standing instructions" in big_card,
              "oversized NOTES.md falls back to the read list instead of bloating fresh task cards")
        # Warm card with new_directive inlines short DIRECTIVE.md directly
        cl.st["teams"]["t1"]["new_directive"] = True
        warm_card = cl.coder_card("t1", 3, fresh=False)
        check("Fresh context" not in warm_card and "**New directive" in warm_card and "> ### Objective" in warm_card,
              "warm coder_card with new_directive inlines short DIRECTIVE.md directly")
        # A team's question gets what its plain rewrite needs: the team's work in plain words, its report, and the
        # human's last answers to that agent. The planner's gets nothing extra.
        feed_before = p.feed.read_text() if p.feed.exists() else ""
        coder = cl.agents["t1.coder"]
        cl.st["teams"]["t1"]["directive"] = "D901"
        (p.directives / "D901-t1.md").write_text(
            "# D001\n### In plain words\n- Check the baseline on data it never saw\n- Three seeds on the held-out split.\n")
        with p.feed.open("a") as f:
            for e in ({"kind": "question", "id": "q7", "agent": coder.label, "reason": "Git refuses the commit."},
                      {"kind": "answer", "id": "q7", "agent": coder.label, "answer": "Give it write access to git."},
                      {"kind": "answer", "id": "q8", "agent": "t1-bugs", "answer": "Someone else's answer."}):
                f.write(json.dumps(e) + "\n")
        rep = p.root / "ask-report.md"
        rep.write_text("## For the human\n**The commit is still blocked.**\n## Question for the human\n### The Crux\nRetry?\n")
        about = cl.request_about(coder, rep)
        check(f"Asked by {sys.modules['sloop.phone'].agent_name(coder.label)}" in about and "Check the baseline on data it never saw" in about
              and "The commit is still blocked" in about and "Give it write access to git" in about
              and "Git refuses the commit" in about and "Someone else's answer" not in about,
              f"a team's question carries its plain work, its report and the human's last answers to it ({about!r})")
        check(cl.request_about(cl.agents["planner"], rep) == "", "the planner's question carries no team context")
        p.feed.write_text(feed_before)
        (p.directives / "D901-t1.md").unlink()
        rep.unlink()


def codex_sandbox(H):
    """Codex agents in the project get their workspace-write sandbox widened to their checkout's git folders and the
    run queue's lock folder (a permission profile), so they can commit and queue. Never runs the real codex."""
    cfg = sys.modules["sloop.config"]
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "proj"
        repo.mkdir()
        for a in (["init", "-q", "-b", "main"], ["-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q",
                                                  "--allow-empty", "-m", "init"],
                  ["worktree", "add", "-q", ".herdr-loop/swarms/w1", "-b", "w1"]):
            subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
        wt = repo / ".herdr-loop" / "swarms" / "w1"
        q = lambda path: json.dumps(str(path.resolve())) + '="write"'  # noqa: E731
        grant = lambda args: next((x for x in args if x.startswith("permissions.sloop.filesystem=")), "")  # noqa: E731
        saved = dict(cfg._CODEX_PROFILE_OK)
        try:
            cfg._CODEX_PROFILE_OK["codex"] = True
            base = ["--sandbox", "workspace-write", "--ask-for-approval", "never", "--model", "m"]
            got = cfg.codex_sandbox_args(base, wt, repo)
            check("workspace-write" not in got and got[:4] == ["--ask-for-approval", "never", "--model", "m"]
                  and 'default_permissions="sloop"' in got and 'permissions.sloop.extends=":workspace"' in got
                  and all(q(x) in grant(got) for x in (repo / ".git", repo / ".git" / "worktrees" / "w1",
                                                       repo / ".herdr-loop" / "locks")),
                  f"a Codex agent in a worktree may write its git folders and the run queue, and nothing else more ({got})")
            online = cfg.codex_sandbox_args(["--sandbox=workspace-write"], wt, repo, network=True)
            check("permissions.sloop.network.enabled=false" in got and "permissions.sloop.network.enabled=true" in online
                  and grant(online) == grant(got), "network is explicitly off by default and leaves file grants unchanged")
            main = cfg.codex_sandbox_args(["-s", "workspace-write"], repo, repo)
            check(q(repo / ".git") in grant(main) and "worktrees" not in grant(main) and "-s" not in main,
                  "one in the main checkout gets the project's git folder")
            check(cfg.codex_sandbox_args(["--sandbox", "danger-full-access"], wt, repo) == ["--sandbox", "danger-full-access"]
                  and cfg.codex_sandbox_args(["--model", "m"], wt, repo) == ["--model", "m"]
                  and cfg.codex_sandbox_args(["-s", "read-only"], wt, repo, network=True) == ["-s", "read-only"],
                  "any other sandbox setting is left as it is")
            # start_agent passes them to herdr for a Codex agent in the project; its recorded flags stay the role's
            L = sys.modules["sloop.loop"]
            pth = H.Paths(repo)
            pth.root.mkdir(exist_ok=True)
            loop = H.Loop(pth, H.base_state("test", repo, "test", None, [], [], 5), None)
            a = H.Agent("t1.s1", "codex", "explorer", "t1", "x-t1-s1", wt)
            loop.st["agents"][a.id] = {"name": a.name, "kind": "codex", "role": "explorer", "team": "t1", "args": base}
            sent, old_herdr, old_ok = [], L.herdr, dict(cfg._UNATTENDED_OK)
            L.herdr = lambda *x: sent.append(x) or {}
            cfg._UNATTENDED_OK["codex"] = True  # (so the real codex isn't asked)
            try:
                coder = H.Agent("t2.coder", "codex", "coder", "t2", "x-t2-coder", wt)
                loop.st["agents"][coder.id] = {"name": coder.name, "kind": "codex", "role": "coder", "args": base}
                check(not loop.settings_changed(coder), "default-on access does not restart an unlaunched coder")
                loop.st["agents"][coder.id]["started_network"] = False
                with patch.object(cfg, "CODER_NETWORK_PROJECTS", {str(wt.resolve()): False}):
                    loop.start_agent(a, "p1")
                    check("permissions.sloop.network.enabled=false" in sent[-1]
                          and not cfg.network_enabled(wt, "coder"), "default coder access excludes explorers and respects project opt-outs")
                    check(loop.settings_changed(coder), "enabling network refreshes even a coder with pinned model flags")
                    loop.start_agent(coder, "p2")
                    check("permissions.sloop.network.enabled=true" in sent[-1] and not loop.settings_changed(coder),
                          "a team coder in a worktree uses its project's default without repeated restarts")
                with patch.object(cfg, "CODER_NETWORK_PROJECTS", {str(repo.resolve()): False}):
                    check(loop.settings_changed(coder), "revoking network triggers a coder restart")
                    loop.start_agent(coder, "p2")
                    check("permissions.sloop.network.enabled=false" in sent[-1] and not loop.settings_changed(coder),
                          "coder returns to offline on next launch")
                loop.start_agent(coder, "p2")
                with patch.object(cfg, "SWARM_NETWORK_PROJECTS", [str(repo.resolve())]):
                    check(loop.settings_changed(a) and not loop.settings_changed(coder),
                          "swarm changes affect pinned explorers independently of the coder")
                    loop.start_agent(a, "p1")
                    check("permissions.sloop.network.enabled=true" in sent[-1] and not loop.settings_changed(a),
                          "swarm network access reaches the explorer launch")
                check(loop.settings_changed(a), "revoking swarm access refreshes the explorer before another task")
            finally:
                L.herdr = old_herdr
                cfg._UNATTENDED_OK.clear()
                cfg._UNATTENDED_OK.update(old_ok)
            cmd = list(sent[0]) if sent else []
            check(cmd[:2] == ["agent", "start"] and "workspace-write" not in cmd and grant(cmd) == grant(got)
                  and "check_for_update_on_startup=false" in cmd and loop.st["agents"][a.id]["started_args"] == base,
                  f"a Codex agent is started with them, and its recorded flags stay its role's ({cmd[-6:]})")
            cfg._CODEX_PROFILE_OK["codex"] = False
            fb = cfg.codex_sandbox_args(base, wt, repo)
            check("sandbox_workspace_write.network_access=false" in fb and "sandbox_workspace_write.network_access=true"
                  in cfg.codex_sandbox_args(base, wt, repo, network=True), "legacy sandbox explicitly sets both network states")
            check(fb[:6] == base and fb.count("--add-dir") == 3,
                  f"a Codex that doesn't take a profile gets the folders as --add-dir ({fb})")
        finally:
            cfg._CODEX_PROFILE_OK.clear()
            cfg._CODEX_PROFILE_OK.update(saved)


def cleanup_unit(H):
    """How much code a project has, when a cleanup is suggested, and how the checkpoint that starts one rearranges the
    plan and briefs the cleanup team."""
    cfg, C = sys.modules["sloop.config"], sys.modules["sloop.cleanup"]
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        files = {"src/a.py": 100, "web/b.js": 50, "research/x.py": 40, ".herdr-loop/y.py": 40, "vendor/lib/z.js": 40,
                 "data/d.csv": 40, "notes.md": 40}
        for f, n in files.items():
            (repo / f).parent.mkdir(parents=True, exist_ok=True)
            (repo / f).write_text("".join(f"x{i}\n" for i in range(n)))
        g = lambda *a: subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True, text=True).stdout  # noqa: E731
        g("init", "-q", "-b", "main")
        g("add", "-A", "-f")
        g("-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "one")
        first = g("rev-parse", "HEAD").strip()
        (repo / "src" / "c.py").write_text("y\n" * 30)
        (repo / "scripts" / "run.py").parent.mkdir(parents=True, exist_ok=True)
        (repo / "scripts" / "run.py").write_text("s\n" * 20)
        (repo / "tests" / "test_a.py").parent.mkdir(parents=True, exist_ok=True)
        (repo / "tests" / "test_a.py").write_text("t\n" * 10)
        g("add", "-A")
        g("-c", "user.name=t", "-c", "user.email=t@e", "commit", "-q", "-m", "two")
        now, then = C.code_size(repo, top=2), C.code_size(repo, first)
        check(now["lines"] == 210 and now["files"] == 5 and now["biggest"][0] == {"path": "src/a.py", "lines": 100}
              and now["breakdown"] == {"core": {"lines": 180, "files": 3}, "experiments": {"lines": 20, "files": 1}, "tests": {"lines": 10, "files": 1}}
              and then["lines"] == 150 and then["files"] == 2
              and then["breakdown"]["core"] == {"lines": 150, "files": 2},
              f"code size counts tracked source files with core/experiments/tests breakdown ({now}, {then})")
        check(C.classify_code_path("src/mechdisc/studies/s1.py") == "experiments"
              and C.classify_code_path("src/mechdisc/core/x.py") == "core"
              and C.classify_code_path("tests/test_x.py") == "tests"
              and C.classify_code_path("scripts/train.sh") == "experiments",
              "classify_code_path separates core, experiments & scripts, and tests")
        check(C.code_size(Path(tmp) / "nope") == {}, "a folder that isn't a repository has no code size")
    saved = {k: getattr(cfg, k) for k in ("CLEANUP_SUGGEST", "CLEANUP_GROWTH", "CLEANUP_MIN_LINES")}
    try:
        cfg.CLEANUP_SUGGEST, cfg.CLEANUP_GROWTH, cfg.CLEANUP_MIN_LINES = True, 0.5, 2000
        base = {"lines": 2000, "why": "cleanup", "at": 1.0}
        grown = C.suggestion({"lines": 3000, "files": 9}, base)
        check(grown and grown["why"] == "growth" and grown["base_lines"] == 2000 and grown["base_why"] == "cleanup",
              "a cleanup is suggested once the code grew by half since the last one")
        check(C.suggestion({"lines": 2300}, base) is None
              and (C.suggestion({"lines": 2300}, base, ["M2"]) or {}).get("milestones") == ["M2"]
              and C.suggestion({"lines": 2100}, base, ["M2"]) is None,
              "a finished milestone suggests one when the code grew a tenth, and not before")
        check(C.suggestion({"lines": 1500}, {"lines": 100}) is None, "small projects never get one suggested")
        cfg.CLEANUP_SUGGEST = False
        check(C.suggestion({"lines": 9000}, base, ["M2"]) is None, "suggestions can be switched off")
    finally:
        for k, v in saved.items():
            setattr(cfg, k, v)
    ws = [("baseline", "baseline", "b"), ("cleanup", "cleanup", "c"), ("ablation", "ablation", "a")]
    paused, note = C.plan_workstreams(ws, "pause", {"ablation"})
    check([w[0] for w in paused] == ["cleanup", "ablation"] and "baseline" in note,
          "pausing the other teams keeps only the cleanup (first, for team t1) and a team that's running a swarm")
    kept, _ = C.plan_workstreams(ws, "keep")
    fallback, note = C.plan_workstreams(ws[:1], "pause")
    check([w[0] for w in kept] == ["cleanup", "baseline", "ablation"]
          and fallback[0][0] == "cleanup" and "### Objective" in fallback[0][2] and len(fallback) == 1
          and "standard" in note,
          "other teams keep working when asked, and a plan without the cleanup gets the standard one")
    cl = {"size": "thorough", "others": "keep", "note": "keep the plots", "cp": 3, "team": "t1", "lines_before": 9000}
    d = C.directive_lines(cl, {"lines": 8000, "files": 40, "biggest": [{"path": "big.py", "lines": 3000}]},
                          {"lines": 6000, "why": "run"}, "RULES-TEXT", ["src/a.py"])
    check("RULES-TEXT" in d and "including step 6" in d and "cleanup gets 4." in d and "keep the plots" in d
          and "`src/a.py`" in d and "`big.py` (3,000)" in d and "6,000 at the start of this run" in d,
          "the cleanup's directive carries the rules, its scope and steps, the human's note and the cited files")
    pl = "\n".join(C.planner_lines(dict(cl, others="pause", size="light"), {"lines": 1}, {"lines": 1}, "R"))
    end = "\n".join(C.planner_end_lines(cl, {"lines": 8000}))
    check("write no other workstream" in pl and "sized for 2 steps" in pl and "c03" in end and "9,000" in end
          and "paused teams" not in end,
          "the planner is told how to plan a cleanup, and to wrap it up at the checkpoint after")


def terminal_prompts(H):
    """Menus in an agent's terminal, read off its screen as each CLI draws them (Antigravity's is copied from the real
    one; the others follow their layouts): the question above, the options, which one is highlighted."""
    U = sys.modules["sloop.util"]
    agy = ("Accessing workspace:\n\n/Users/x/proj/.herdr-loop/swarms/sw001/r1-s2\n\nDo you trust the contents of this "
           "project?\n\nAntigravity CLI requires permission to read, edit, and execute files here.\n\n"
           "> Yes, I trust this folder\n  No, exit\n\n  ↑/↓ Navigate · enter Confirm\n" + " " * 90 + "auto · Gemini Neon")
    codex = ("• Ran pytest -q\n  └ 12 passed\n\n  Would you like to run the following command?\n\n  $ git push origin x\n\n"
             "› 1. Yes, proceed (y)\n  2. Yes, and don't ask again for commands that start with `git push` (p)\n"
             "  3. No, and tell Codex what to do differently (esc)\n\n  Press enter to confirm or esc to cancel")
    claude = ("╭────────────────────────────────────────╮\n│ Bash command                           │\n"
              "│                                        │\n│   rm -rf build/cache                   │\n"
              "│                                        │\n│ Do you want to proceed?                │\n"
              "│ ❯ 1. Yes                               │\n│   2. Yes, and don't ask again for rm   │\n"
              "│      commands in this folder           │\n│   3. No (esc)                          │\n"
              "╰────────────────────────────────────────╯")
    update = ("  ✨ Update available! 0.178.0 -> 0.179.0\n\n  1. Update now (runs `brew upgrade codex`)\n› 2. Skip\n"
              "  3. Skip until next version\n\n  Press enter to continue")
    idle = "───────────\n> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)\n───────────\n? for shortcuts"
    a, c, cl, u, i = (U.parse_terminal_prompt(x) for x in (agy, codex, claude, update, idle))
    check(a["options"] == ["Yes, I trust this folder", "No, exit"] and a["cursor"] == 0
          and a["question"].startswith("Accessing workspace:") and a["question"].endswith("execute files here.")
          and U.prompt_kind(a["question"], a["options"]) == "trust", f"Antigravity's folder-trust question ({a})")
    check(c["options"][0] == "Yes, proceed" and len(c["options"]) == 3 and "Ran pytest" not in c["question"]
          and c["question"].endswith("$ git push origin x") and U.prompt_kind(c["question"], c["options"]) == "approval",
          f"a Codex command approval, without the transcript above it and the key hints ({c})")
    check(cl["options"] == ["Yes", "Yes, and don't ask again for rm commands in this folder", "No"]
          and "rm -rf build/cache" in cl["question"] and cl["question"].endswith("Do you want to proceed?"),
          f"a boxed Claude Code approval, with a wrapped option ({cl})")
    check(u["cursor"] == 1 and U.prompt_kind(u["question"], u["options"]) == "update" and u["sig"] != c["sig"],
          f"an update menu, highlighted on its second option ({u})")
    check(not i["options"] and U.prompt_kind(i["question"], i["options"]) == "unknown",
          "an idle input box isn't read as a menu")
    Hd = sys.modules["sloop.herdr"]
    old = Hd.herdr
    Hd.herdr = lambda *a: {"raw": "  Would you like to run the following command?\n\n  $ git push origin main\n\n"
                                  "› 1. Yes, proceed\n  2. No"}
    try:
        top = U.parse_terminal_prompt(Hd.agent_read_tail("x", 40))
    finally:
        Hd.herdr = old
    check(top["question"] == "Would you like to run the following command?\n\n$ git push origin main",
          f"a question at the very top of the screen keeps its layout ({top['question']!r})")


def blocked_agents(H):
    """Swarm explorers stuck at a prompt in their terminal (say, a CLI's update prompt): each one says so, stays
    listed until it's cleared even while its peers go on, and notifies once. herdr is scripted; no agent processes."""
    L = sys.modules["sloop.loop"]
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        p = H.Paths(repo)
        p.root.mkdir()
        loop = H.Loop(p, H.base_state("test", repo, "test", None, [], [], 5), None)
        s1, s3 = (H.Agent(f"t1.{s}", "codex", "explorer", "t1", f"x-t1-{s}", repo) for s in ("s1", "s3"))
        check([s1.label, s3.label, H.Agent("t1.synth", "claude", "synthesizer", "t1", "x", repo).label]
              == ["t1-s1", "t1-s3", "t1-synth"], "each swarm agent has a label of its own")
        gate = {"x-t1-s1": threading.Event(), "x-t1-s3": threading.Event()}
        menu = {"cursor": 0, "moves": True}  # explorer 1 sits at Codex's update menu; explorer 3's screen isn't a menu
        keys = []

        def screen(name):
            if name != "x-t1-s1":
                return "Working (3m 12s)\n⠋ thinking"
            opts = ["Update now (runs `brew upgrade codex`)", "Skip", "Skip until next version"]
            return ("  ✨ Update available! 0.178.0 -> 0.179.0\n\n" + "\n".join(
                ("› " if i == menu["cursor"] else "  ") + f"{i + 1}. {o}" for i, o in enumerate(opts))
                + "\n\n  Press enter to continue")

        def fake_herdr(*args):
            if args[:2] == ("agent", "wait"):
                if gate[args[2]].is_set():
                    return {"result": {"agent": {"agent_status": "idle"}}}
                if "--until" in args:
                    time.sleep(0.05)
                    raise H.HerdrError(args, {"code": "timeout"}, 0.05)
                return {"result": {"agent": {"agent_status": "blocked"}}}
            if args[:2] == ("agent", "read"):
                return {"raw": screen(args[2])}
            if args[:2] == ("agent", "send-keys"):
                keys.append(args[3])
                if args[3] in ("up", "down") and menu["moves"]:
                    menu["cursor"] += 1 if args[3] == "down" else -1
                return {}
            if args[:2] == ("agent", "get"):
                return {"result": {"agent": {"agent_status": "idle" if gate[args[2]].is_set() else "blocked"}}}
            raise AssertionError(args)

        notes = []
        old = (L.herdr, L.agent_read_tail.__globals__["herdr"], L.notify_os)
        L.herdr = L.agent_read_tail.__globals__["herdr"] = fake_herdr
        L.notify_os = notes.append
        loop.ev = lambda *a, **k: None
        loop.agents.update({s1.id: s1, s3.id: s3})
        loop.st["teams"]["t1"] = {"id": "t1", "active": True}
        try:
            s1.set("swarm sw001 s1")
            ths = [threading.Thread(target=loop.settle, args=(a,), daemon=True) for a in (s1, s3)]
            for th in ths:
                th.start()
            time.sleep(0.4)
            check(loop.blocked == {"t1-s1", "t1-s3"} and s1.activity == s3.activity == "waiting for you in its terminal",
                  f"two blocked explorers are each listed and say they're waiting ({loop.blocked}, {s1.activity!r})")
            info = dict(loop.blocked_info)
            i1, i3 = info.get("t1-s1") or {}, info.get("t1-s3") or {}
            check(i1.get("kind") == "update" and i1.get("options") == ["Update now (runs `brew upgrade codex`)", "Skip",
                                                                      "Skip until next version"]
                  and i1.get("plain", "").startswith("Codex found a newer version of itself")
                  and i3.get("kind") == "unknown" and not i3.get("options") and "thinking" in i3.get("screen", "")
                  and any("explorer 1 is waiting in its terminal: Codex asks whether to install an update" in n
                          for n in notes),
                  f"each says in plain words what its terminal asks, with the menu's options, or shows the screen "
                  f"when it can't read one ({i1.get('plain')!r}, {i3.get('kind')!r}, {notes})")
            try:
                loop.term_pick("t1-s1", 1, "not-the-menu-shown")
                stale = False
            except ValueError:
                stale = True
            menu["moves"] = False
            try:
                loop.term_pick("t1-s1", 1, i1["sig"])
                stuck = False
            except ValueError:
                stuck = True
            check(stale and stuck and keys == ["down"],
                  f"an option isn't chosen when the menu changed since it was shown, or the highlight didn't get there "
                  f"({keys})")
            menu["moves"], menu["cursor"] = True, 0
            keys.clear()
            gate["x-t1-s1"].set()
            msg = loop.term_pick("t1-s1", 1, i1["sig"])
            check(keys == ["down", "enter"] and "Skip" in msg and "t1-s1" not in loop.blocked,
                  f"choosing an option moves the highlight to it, presses Enter, and the request goes ({keys}, {msg!r})")
            gate["x-t1-s1"].clear()
            ths[0].join(5)  # that answer let explorer 1's turn go on; its next turn gets stuck again
            ths[0] = threading.Thread(target=loop.settle, args=(s1,), daemon=True)
            ths[0].start()
            time.sleep(0.4)
            gate["x-t1-s3"].set()
            ths[1].join(5)
            time.sleep(0.2)
            check(loop.blocked == {"t1-s1"} and s1.activity == "waiting for you in its terminal" and s3.activity == "idle",
                  f"one explorer going on doesn't clear the other's request or status ({loop.blocked})")
            gate["x-t1-s1"].set()
            ths[0].join(5)
            check(not loop.blocked and s1.activity == "swarm sw001 s1",
                  f"once it's cleared, its request goes and its status is back ({s1.activity!r})")
            check(len(notes) == 3 and any(n.startswith("Team 1's explorer 1 is waiting") for n in notes),
                  f"each time an explorer gets stuck it notifies once, by its plain name ({notes})")
        finally:
            L.herdr, L.agent_read_tail.__globals__["herdr"], L.notify_os = old


def trust_questions(H):
    """Antigravity asks whether to trust each new folder it starts in, and waits. The loop trusts the project's folders
    in agy's settings before an agent starts there, answers the question for one inside the project (on a turn, or from
    blocked_watch for an agent no turn is waiting on), and lists any other question as waiting. herdr is scripted."""
    L, cfg = sys.modules["sloop.loop"], sys.modules["sloop.config"]
    f = Path(os.environ["SLOOP_AGY_SETTINGS"])
    old_file = f.read_text() if f.exists() else None
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "proj"
        (repo / ".herdr-loop").mkdir(parents=True)
        wt = repo / ".herdr-loop" / "swarms" / "sw001" / "r1-s2"
        forms = cfg.folder_forms(wt)
        f.write_text(json.dumps({"model": "Gemini 4 Neon", "trustedWorkspaces": ["/elsewhere"]}))
        check(not cfg.trust_folder("codex", wt) and json.loads(f.read_text())["trustedWorkspaces"] == ["/elsewhere"],
              "only Antigravity's folders are trusted this way")
        cfg.trust_folder("agy", wt)
        cfg.trust_folder("agy", wt)
        d = json.loads(f.read_text())
        check(d["trustedWorkspaces"] == ["/elsewhere", *forms] and d["model"] == "Gemini 4 Neon" and len(forms) == 2,
              f"a folder is added once, as written and as resolved, keeping agy's other settings ({d})")
        cfg.untrust_folder(wt)
        check(json.loads(f.read_text())["trustedWorkspaces"] == ["/elsewhere"], "untrusting a folder takes only it off")
        f.write_text("{not json")
        check(not cfg.trust_folder("agy", wt) and f.read_text() == "{not json",
              "a settings file that doesn't read as JSON is left alone")
        f.unlink()
        check(cfg.trust_folder("agy", wt) and json.loads(f.read_text()) == {"trustedWorkspaces": forms},
              "a missing settings file is created with the folder")
        f.write_text("{}")

        p = H.Paths(repo)
        p.root.mkdir(exist_ok=True)
        loop = H.Loop(p, H.base_state("test", repo, "test", None, [], [], 5), None)
        loop.ev = lambda *a, **k: None
        s2 = H.Agent("t1.s2", "agy", "explorer", "t1", "x-t1-s2", wt)
        out = H.Agent("t1.s4", "agy", "explorer", "t1", "x-t1-s4", Path(tmp) / "outside")
        s1 = H.Agent("t1.s1", "codex", "explorer", "t1", "x-t1-s1", repo)
        asking = {"x-t1-s2", "x-t1-s4"}
        status = {"x-t1-s1": "blocked"}
        keys, prompts = [], []

        def screen(name, cwd):
            if name not in asking:
                return "> waiting for a prompt"
            w = str(cwd)
            return (f"Accessing workspace:\n\n{w[:20]}\n{w[20:]}\n\nDo you trust the contents of this project?\n\n"
                    "> Yes, I trust this folder\n  No, exit\n")

        def fake_herdr(*args):
            name = args[2] if len(args) > 2 else ""
            if args[:2] == ("agent", "read"):
                return {"raw": screen(name, {"x-t1-s2": wt, "x-t1-s4": out.cwd}.get(name, repo))}
            if args[:2] == ("agent", "send-keys"):
                keys.append((name, args[3:]))
                asking.discard(name)
                return {}
            if args[:2] == ("agent", "wait"):
                st = "blocked" if name in asking else status.get(name, "idle")
                if st == "blocked" and "--until" in args:
                    time.sleep(0.05)
                    raise H.HerdrError(args, {"code": "timeout"}, 0.05)
                return {"result": {"agent": {"agent_status": st}}}
            if args[:2] == ("agent", "list"):
                return {"result": {"agents": [{"name": n, "agent_status": "blocked" if n in asking else status.get(n, "idle")}
                                              for n in ("x-t1-s1", "x-t1-s2", "x-t1-s4")]}}
            if args[:2] == ("agent", "prompt"):
                prompts.append(name)
                return {}
            raise AssertionError(args)

        notes = []
        old = (L.herdr, L.agent_read_tail.__globals__["herdr"], L.notify_os)
        L.herdr = L.agent_read_tail.__globals__["herdr"] = fake_herdr
        L.notify_os = notes.append
        try:
            loop.holds[s2.id] = time.time() + 60
            check(not loop.answer_trust(s2) and not keys, "it isn't answered while you're typing in that terminal")
            loop.holds.clear()
            check(not loop.answer_trust(out) and not keys, "a folder outside the project isn't trusted for you")
            check(not loop.answer_trust(s1) and not keys, "only Antigravity's question is answered")
            th = threading.Thread(target=loop.settle, args=(s2,), daemon=True)
            th.start()
            th.join(10)
            check(not th.is_alive() and keys == [("x-t1-s2", ("enter",))] and not notes and not loop.blocked
                  and set(forms) <= set(json.loads(f.read_text())["trustedWorkspaces"]),
                  f"on a turn, the question for a folder in the project is answered once, trusted, and not raised "
                  f"({keys}, {notes})")

            keys.clear()
            asking.add("x-t1-s2")
            loop.trust_answered.clear()  # a later question
            both = []
            ths = [threading.Thread(target=lambda: both.append(loop.answer_trust(s2)), daemon=True) for _ in range(2)]
            for th in ths:
                th.start()
            for th in ths:
                th.join(10)
            check(both == [True, True] and keys == [("x-t1-s2", ("enter",))],
                  f"when a turn and the watch both see the question, it's answered once and neither lists it ({keys})")
            keys.clear()
            asking.add("x-t1-s2")
            loop.trust_answered.clear()
            for a in (s1, s2, out):
                loop.agents[a.id] = a
            loop.BLOCKED_POLL_SEC = 0.05
            watch = threading.Thread(target=loop.blocked_watch, daemon=True)
            watch.start()
            time.sleep(3)
            check(keys == [("x-t1-s2", ("enter",))] and loop.blocked == {"t1-s1", "t1-s4"}
                  and s1.activity == out.activity == "waiting for you in its terminal" and len(notes) == 2,
                  f"with no turn waiting, the watch answers the question in the project and lists the others as "
                  f"waiting, notifying once each ({keys}, {loop.blocked}, {notes})")
            th = threading.Thread(target=loop.settle, args=(s1,), daemon=True)
            th.start()
            time.sleep(0.3)
            check(len(notes) == 2 and loop.blocked >= {"t1-s1"},
                  "a turn that finds the same agent already listed doesn't notify again")
            status["x-t1-s1"] = "idle"
            asking.discard("x-t1-s4")
            th.join(5)
            time.sleep(0.3)
            check(not loop.blocked and s1.activity == "idle" and out.activity == "idle",
                  f"once they're cleared, they come off the list ({loop.blocked})")
            check(not prompts, "no task is typed into a question")
        finally:
            loop.exiting.set()
            L.herdr, L.agent_read_tail.__globals__["herdr"], L.notify_os = old
    if old_file is None:
        f.unlink(missing_ok=True)
    else:
        f.write_text(old_file)


def interrupted_steps(H):
    """Reload a saved step from disk as a new coordinator would. No real agent processes."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        H.git(repo, "init", "-q")
        H.git(repo, "config", "user.name", "test")
        H.git(repo, "config", "user.email", "test@example.com")
        H.git(repo, "commit", "--allow-empty", "-qm", "before")
        base = H.git_head(repo)
        p = H.Paths(repo)
        p.root.mkdir()
        loop = H.Loop(p, H.base_state("test", repo, "test", None, [], [], 5), None)
        loop.add_team("t1")
        loop.team("t1").update(active=True, step=7, phase_head=base, results_mark=1)
        loop.st["next_step"] = 8
        loop.st["agents"]["t1.coder"].update(turns=100, fresh=True, compact=True)
        loop.request_checkpoint("after this step")
        d = loop.step_dir("t1", 7)
        d.mkdir(parents=True)
        card, out = d / "coder.task.md", d / "coder.md"
        original = "# Original card\nOne-time human guidance\n"
        card.write_text(original)
        out.write_text("Partial report\n")
        p.results.write_text('{"id":"old"}\n{"id":"new"}\n{"team":"t2","id":"other"}\n')
        H.git(repo, "commit", "--allow-empty", "-qm", "progress")
        (repo / "unfinished.txt").write_text("preserve")
        saved = p.state.read_text()

        def restart():
            resumed = H.Loop(p, json.loads(saved), None)
            resumed.check_disk_guard = lambda: False
            resumed.settle = Mock()
            resumed.prompt_and_wait = Mock()
            resumed.clear_context = resumed.compact_context = Mock(side_effect=AssertionError("lost context"))
            return resumed

        resumed = restart()
        check(not resumed.hold_needed("t1"), "pending checkpoint lets an interrupted step finish")
        with patch("sloop.loop.agent_read_tail", return_value=""):
            try:
                resumed.phase_coder("t1")
            except RuntimeError as e:
                check("valid coder report" in str(e), "no report after a repair request leaves the step open")
            else:
                check(False, "missing report should not count as a completed step")
        prompt = resumed.prompt_and_wait.call_args_list[0].args[1]
        check(resumed.team("t1")["phase"] == "coder" and card.read_text() == original
              and all(s in prompt for s in ("Resume step 7", base, H.git(repo, "rev-parse", "--short", "HEAD"),
                                             "uncommitted", "partial report", "team results found: 1", "job launches")),
              "recovery preserves the original card and inspects commits, edits, partial report and team results")

        resumed = restart()
        def finish_while_busy(a):
            check("reconnecting" in a.activity, "the dashboard shows the agent reconnecting while still busy")
            out.write_text("STATUS: STEP_DONE\n")

        resumed.settle.side_effect = finish_while_busy
        resumed.phase_coder("t1")
        check(not resumed.prompt_and_wait.called and resumed.team("t1")["phase"] == "review"
              and resumed.team("t1")["step"] == 7 and resumed.st["next_step"] == 8,
              "a busy agent finishing on reconnect needs no second prompt or new step")
        out.unlink()
        resumed = restart()
        resumed.prompt_and_wait.side_effect = lambda a, prompt: out.write_text("WAIT_FOR: file done\nSTATUS: WAITING\n")
        resumed.phase_coder("t1")
        check(resumed.prompt_and_wait.call_count == 1 and resumed.team("t1")["wait"]["target"] == "done"
              and resumed.team("t1")["phase"] == "review", "a resumed coder can report a job already running")
        out.write_text("STATUS: STEP_DONE\n")
        resumed = restart()
        resumed.phase_coder("t1")
        check(not resumed.prompt_and_wait.called and resumed.team("t1")["phase"] == "review",
              "an already finished report survives another restart")
        for role in ("science", "bugs"):
            (d / f"review-{role}.task.md").write_text(original)
        (d / "review-bugs.md").write_text("VERDICT: OK\n")
        resumed.prompt_and_wait.side_effect = lambda a, prompt: (d / f"review-{a.role}.md").write_text("VERDICT: OK\n")
        with patch("sloop.loop.cfg.HEADLESS_REVIEWERS", False):
            resumed.phase_review("t1")
        resumed.pool.shutdown()
        a, prompt = resumed.prompt_and_wait.call_args.args
        check(resumed.prompt_and_wait.call_count == 1 and a.role == "science" and "independent review" in prompt
              and resumed.hold_needed("t1") and resumed.team("t1")["last_step"] == 7,
              "only the unfinished reviewer continues, then the team parks for its checkpoint")

    # Command Center checkpoint_list_view enrichment (digest, headline, teams, reviews, activity window, git tag -> commit)
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
        (repo / "README.md").write_text("# Demo\n")
        (repo / "research").mkdir()
        (repo / "research" / "MILESTONES.md").write_text(
            "# Milestones\n\n## M1: Establish strong baseline\n- Status: active\n- Objective: Reach 90% accuracy.\n"
        )
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
        head_sha = H.git(repo, "rev-parse", "HEAD")
        subprocess.run(["git", "tag", "-f", "hl-run1-c01"], cwd=repo, check=True)

        loop_d = repo / ".herdr-loop"
        (loop_d / "directives").mkdir(parents=True)
        (loop_d / "directives" / "D002-t1.md").write_text("# Directive D002\n### In plain words\nVerify three-seed baseline\n")
        cp0_d = loop_d / "checkpoints" / "c00"
        cp1_d = loop_d / "checkpoints" / "c01"
        cp0_d.mkdir(parents=True)
        cp1_d.mkdir(parents=True)
        (cp0_d / "planner.md").write_text("## For the human\nInitial assessment complete; starting M1 baseline.\nPLAN: CONTINUE\n")
        (cp0_d / "record-applied.json").write_text(json.dumps({"changes": [{"line": "MILESTONE_STATUS: M1: active: start"}]}))
        (cp1_d / "planner.md").write_text("## For the human\nBaseline reached 91% across 3 seeds. Moving to ablation.\nPLAN: CONTINUE\n")
        (cp1_d / "review-bugs.md").write_text("Looks clean.\nASSESSMENT: ON_TRACK\n")
        (cp1_d / "review-science.md").write_text("Needs extra control.\nASSESSMENT: DRIFTING\n")

        feed_rows = [
            {"t": 1000.0, "run": "run1", "kind": "checkpoint", "id": 0, "reason": "start", "plan": "CONTINUE", "teams": {}},
            {"t": 1010.0, "run": "run1", "kind": "step", "team": "t1", "step": 1, "commits": ["abc1234 feat: seed 1", "def5678 feat: seed 2"], "results": ["exp_01"]},
            {"t": 1020.0, "run": "run1", "kind": "step", "team": "t1", "step": 2, "commits": ["1112223 feat: seed 3"], "results": [{"id": "exp_02"}]},
            {"t": 1025.0, "run": "run1", "kind": "swarm", "team": "t1", "swarm_id": "sw001", "decision": "PROMOTE"},
            {
                "t": 1030.0, "run": "run1", "kind": "checkpoint", "id": 1, "reason": "scheduled", "plan": "CONTINUE",
                "digest": "**Baseline reached 91%** across 3 seeds. Now focusing on [the ablation](docs/ablation.md).",
                "teams": {"t1": {"workstream": "baseline", "milestone": "M1", "directive": "D002", "new_directive": True}},
                "record": ["CLAIM_NEW: M1: base-91: Baseline reaches 91%", "CAPABILITY_STATUS: C1: working: verified"],
                "merge_notes": ["merged t2 cleanly"],
            },
        ]
        (loop_d / "feed.jsonl").write_text("\n".join(json.dumps(x) for x in feed_rows) + "\n")
        cps_raw = [
            {"id": 0, "reason": "start", "plan": "CONTINUE", "tag": None, "at": 1000.0, "teams": {}},
            {"id": 1, "reason": "scheduled", "plan": "CONTINUE", "tag": "hl-run1-c01", "at": 1030.0, "teams": {"t1": "baseline"}},
        ]
        enriched = H.checkpoint_list_view(repo, cps_raw, run_id="run1")
        check(len(enriched) == 2, f"checkpoint_list_view returns both checkpoints ({len(enriched)})")
        c0, c1 = enriched[0], enriched[1]
        check(c0["feed_n"] == 0 and c1["feed_n"] == 4,
              "live checkpoint actions are keyed to the exact events in the feed")
        other = H.checkpoint_list_view(repo, cps_raw, run_id="other")
        check(all(c["feed_n"] is None for c in other) and "91%**" not in other[1]["digest"],
              "checkpoints without matching feed events never borrow another run's summary")
        with (loop_d / "feed.jsonl").open("a") as f:
            f.write(json.dumps(dict(feed_rows[-1], t=1040, digest="Replanned")) + "\n")
        repeated = H.checkpoint_list_view(repo, cps_raw, run_id="run1")
        check(repeated[-1]["feed_n"] == 5 and repeated[-1]["digest"] == "Replanned",
              "repeated checkpoint IDs resolve to the latest event in this run")
        check("Initial assessment complete" in c0["digest"] and c0["record"] == ["MILESTONE_STATUS: M1: active: start"]
              and c0["planner_file"] == ".herdr-loop/checkpoints/c00/planner.md",
              f"c00 falls back to planner.md and record-applied.json when feed digest/record missing ({c0})")
        check(c1["commit"] == head_sha and c1["headline"].startswith("Baseline reached 91% across 3 seeds.")
              and c1["steps"] == 2 and c1["commits"] == 3 and c1["swarms"] == 1
              and c1["experiments"] == ["exp_01", "exp_02"]
              and c1["teams"][0]["plain"] == "Verify three-seed baseline"
              and c1["teams"][0]["milestone_title"] == "Establish strong baseline"
              and c1["teams"][0]["new_directive"] is True
              and len(c1["record"]) == 2 and c1["merge_notes"] == ["merged t2 cleanly"]
              and {(r["role"], r["verdict"]) for r in c1["reviews"]} == {("bugs", "ON_TRACK"), ("science", "DRIFTING")},
              f"c01 enriches commit, headline, activity window, plain workstream, milestone, reviews & record ({c1})")


# ─────────────────────────────── runs with the stand-in herdr ───────────────────────────────
class Run:
    def __init__(self, tmp: Path, code: Path, name: str, py: str, rules: dict, record: bool, nl: dict = None):
        # short folder names: a Unix socket's path must stay under ~104 characters
        self.dir, self.code, self.py = tmp / name, code, py
        self.proj = self.dir / "proj"
        for d in ("s", "c", "f"):
            (self.dir / d).mkdir(parents=True)
        self.proj.mkdir()
        g = lambda *a: subprocess.run(["git", *a], cwd=self.proj, capture_output=True, text=True, check=True)
        g("init", "-q", "-b", "main")
        g("config", "user.name", "test")
        g("config", "user.email", "test@example.com")
        (self.proj / "README.md").write_text("# Toy project\nA baseline, then an ablation.\n")
        if record:
            (self.proj / "research").mkdir()
            # the old name, from before the scientific objective was renamed: the loop renames it as it starts
            (self.proj / "research" / "GOALS.md").write_text("# Goals\n## Question\nDoes the toy model work?\n")
            (self.proj / "research" / "MILESTONES.md").write_text(MILESTONES)
        g("add", "-A")
        g("commit", "-q", "-m", "init")
        self.env = dict(os.environ, PATH=f"{code / 'fake-herdr'}{os.pathsep}{os.environ['PATH']}",
                        SLOOP_AGY_SETTINGS=str(self.dir / "agy-settings.json"),
                        FAKE_DIR=str(self.dir / "f"), XDG_STATE_HOME=str(self.dir / "s"),
                        XDG_CONFIG_HOME=str(self.dir / "c"),
                        HERDR_SOCKET_PATH=str(self.dir / "c" / "herdr" / "herdr.sock"),
                        FAKE_DELAY="0.1", FAKE_RULES=json.dumps(rules), FAKE_NL=json.dumps(nl or {}))
        for k in ("HERDR_SESSION", "HERDR_ENV"):
            self.env.pop(k, None)
        self.log = self.proj / ".herdr-loop" / "logs" / "loop.log"
        self.proc = None

    def start(self, every: int = 2, extra: tuple = ()) -> None:
        self.out = open(self.dir / "run.out", "a")
        self.proc = subprocess.Popen([self.py, str(self.code / "herdr_loop.py"), "run", "--repo", str(self.proj),
                                      "--yes", "--prompt", "Build a baseline, then an ablation.",
                                      "--checkpoint-every", str(every), *extra], env=self.env, stdout=self.out,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=self.dir)

    def cli(self, *args) -> str:
        r = subprocess.run([self.py, str(self.code / "herdr_loop.py"), *args, "--repo", str(self.proj)],
                           env=self.env, capture_output=True, text=True, timeout=60)
        return r.stdout + r.stderr

    def wait(self, pattern: str, timeout: float = 120) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            text = self.log.read_text(errors="replace") if self.log.exists() else ""
            if re.search(pattern, text):
                return True
            if self.proc.poll() is not None:
                print(f"  (the loop exited while waiting for {pattern!r}; its output ends:)")
                print("    " + "\n    ".join((self.dir / "run.out").read_text(errors="replace").splitlines()[-15:]))
                return False
            time.sleep(0.3)
        print(f"  (timed out waiting for {pattern!r}; last log lines:)")
        print("    " + "\n    ".join((self.log.read_text(errors="replace") if self.log.exists() else "").splitlines()[-25:]))
        return False

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.cli("stop", "now")
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.out.close()

    def git(self, *args, cwd=None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.proj, capture_output=True, text=True).stdout.strip()

    def send(self, cmd: str, *args) -> dict:
        """One command over the loop's control socket (as the app sends it); its last response."""
        sock = next((self.dir / "s" / "herdr-loop").glob("*.sock"))
        s = socket.socket(socket.AF_UNIX)
        s.connect(str(sock))
        s.sendall((json.dumps({"cmd": cmd, "args": list(args)}) + "\n").encode())
        with s.makefile("r") as f:
            last = [json.loads(line) for line in f][-1]
        s.close()
        return last

    def state(self) -> dict:
        """The dashboard state, asked over the loop's control socket (as the app does)."""
        last = self.send("state")
        return last.get("state") or last

    def calls(self) -> list:
        return jsonl(self.dir / "f" / "calls.jsonl")


def jsonl(f: Path) -> list:
    return [json.loads(l) for l in f.read_text().splitlines() if l.strip()] if f.exists() else []


def text(f: Path) -> str:
    return f.read_text(errors="replace") if f.exists() else ""


def run_with_record(tmp: Path, code: Path, py: str) -> None:
    print("run with a project record (two parallel teams)", flush=True)
    rules = {
        "planner:c0": "PLAN:baseline=M1|MILESTONE_STATUS: M1: active: the baseline comes first",
        "t1-coder:1": "CLAIM_NEW: M1: base-acc: The baseline reaches 90% held-out accuracy"
                      "|CLAIM_EVIDENCE: base-acc: work/t1-coder-1.txt: the first run's accuracy log",
        "t1-science:1": "CLAIM_STATUS: base-acc: supported: the held-out split is clean",
        "t1-coder:2": "CLAIM_EVIDENCE: base-acc: work/t1-coder-2.txt: a second run agrees"
                      "|CLAIM_STATUS: base-acc: refuted: coders may not do this"
                      "|CLAIM_EVIDENCE: no-such-claim: work/t1-coder-2.txt: x"
                      "|CLAIM_EVIDENCE: base-acc: does/not/exist.txt: x"
                      "|CLAIM_NEW: M1: base-acc: the same id again",
        "t1-bugs:2": "NEEDS_HUMAN: which benchmark should the baseline use?",
        "planner:c1": "PLAN:baseline=M1,ablation=M2|MILESTONE_STATUS: M2: active: the ablation starts"
                      "|MILESTONE_NOTE: M1: One seed so far: 90% held out. Two more seeds are next."
                      "|FINDING_SET: M1: base-works: The baseline holds up on data it never saw."
                      "|FINDING_WHY: base-works: It is what the first criterion asks for."
                      "|FINDING_CLAIMS: base-works: base-acc"
                      "|MILESTONE_CHECK: M1: 1: partly: One of the three seeds has run."
                      "|PROPOSE:add a milestone that checks the results replicate",
        "t2-coder:*": "CLAIM_NEW: M2: abl-{step}: Removing the attention layer drops accuracy"
                      "|CLAIM_EVIDENCE: abl-{step}: work/t2-coder-{step}.txt: the ablation's log",
        "t2-bugs:*": "CLAIM_STATUS: abl-{step}: contested: the split leaks test data",
        "planner:c2": "PLAN:baseline=none,ablation=M2"
                      "|MILESTONE_CHECK: M1: 1: met: All three seeds reached 90% held-out accuracy."
                      "|MILESTONE_CHECK: M1: 2: met: The split was audited and has zero overlap."
                      "|MILESTONE_STATUS: M1: done: the baseline is reported",
        "t1-science:c3": "CLAIM_STATUS: base-acc: contested: late replication check raised a doubt",
        "planner:c3": "PLAN:baseline=none,ablation=M2|MILESTONE_STATUS: M2: done: premature closure while contested",
    }
    r = Run(tmp, code, "a", py, rules, record=True)
    r.start()
    try:
        check(r.wait(r"planner: ", 60), "the loop is up")
        rd0, mig = r.proj / "research", r.git("log", "--format=%H", "--grep=rename research/GOALS.md to OBJECTIVE.md")
        check(not (rd0 / "GOALS.md").exists() and text(rd0 / "OBJECTIVE.md").startswith("# Scientific objective\n## Question")
              and len(mig.split()) == 1 and r.git("show", "--no-renames", "--name-status", "--format=", mig).split() ==
              ["D", "research/GOALS.md", "A", "research/OBJECTIVE.md"]
              and "`OBJECTIVE.md`: the scientific objective" in text(r.proj / ".herdr-loop" / "PROTOCOL.md"),
              "as the loop starts, GOALS.md (the old name) becomes OBJECTIVE.md, committed on its own, and the rules name it")
        out = r.send("order", json.dumps({"event": "milestone_done", "milestone": "M1", "then": "notify"}))
        check(out.get("ok"), f"an order for when M1 is done is added ({out.get('msg')})")
        out = r.send("order", json.dumps({"event": "milestone_done", "milestone": "M7", "then": "notify"}))
        check(not out.get("ok") and "no milestone" in out.get("msg", ""), "an order for an unknown milestone is refused")
        ok = r.wait(r"needs you \(q1\)")
        check(ok, "the bug reviewer's question reaches the human")
        if ok:
            check("Sent to t1-bugs" in r.cli("say", "#q1 Use the toy benchmark."), "the answer is delivered")
        ok = r.wait(r"proposes a change to the milestones \(mp1\)")
        check(ok, "the planner's milestone proposal reaches the human")
        if ok:
            props = (r.state().get("record") or {}).get("proposals") or []
            check(len(props) == 1 and any(d["id"] == "M9" and d["change"] == "added" for d in props[0].get("changes", [])),
                  f"the dashboard state lists what the proposal changes, for the phone ({props[:1]})")
            check("Approved mp1" in r.cli("approve", "mp1", "replication matters"), "the proposal is approved")
        if r.wait(r"c02 done", 180):  # the human edits the objective and milestones in the app while the loop runs
            bad = r.send("record_edit", json.dumps({"milestones": "# nothing\n"}))
            check(not bad.get("ok") and "can't be used" in bad.get("msg", ""), "an unusable edit of the milestones is refused")
            ms = text(r.proj / "research" / "MILESTONES.md")
            edit = (ms.replace("## M2: An ablation", "## M2: An ablation study") + "\n## M10: Hand-checked results\n"
                    "- Status: planned\n- Objective: Check the numbers by hand.\n- Done when: every table is rechecked\n")
            out = r.send("record_edit", json.dumps({"milestones": edit, "goals": "# Scientific objective\n\nShow that the new loss helps.\n",
                                                    "why": "tidying up"}))
            check(out.get("ok") and "next checkpoint" in out.get("msg", ""),
                  "an edit of the objective and milestones is held for the next checkpoint")
            check("## M10" not in text(r.proj / "research" / "MILESTONES.md"), "... and research/ doesn't change before it")
        check(r.wait(r"c03 done", 180), "the run gets through checkpoint c03")
        rs = r.state().get("record", {})
        check(rs.get("on") and [m["id"] for m in rs.get("milestones", [])] == ["M1", "M2", "M9", "M10"]
              and rs.get("claims", {}).get("contested", 0) >= 2 and rs.get("proposals") == [],
              "the dashboard state has the record summary")
        check(r.wait(r"Research Record summaries: [1-9]\d* rewritten", 120),
              "after a checkpoint, the loop rewrites changed Research Record summaries in plain words")
    finally:
        r.stop()
    p, rd = r.proj, r.proj / "research"
    pc = jsonl(r.dir / "f" / "plain-calls.jsonl")
    pj = json.loads(text(p / ".herdr-loop" / "plain.json") or "{}")
    check({(c["role"], c["kind"]) for c in pc} >= {("write", "claude"), ("review", "codex")}
          and any(k.startswith("ms:") for k in pj.get("items", {})) and not (p / ".herdr-loop" / "plain.busy").exists(),
          f"a writer (Claude Code) and a reviewer of another kind (Codex) did it ({len(pc)} calls)")
    claims = {c["id"]: c for c in jsonl(rd / "claims.jsonl")}
    b = claims.get("base-acc", {})
    check(b.get("milestone") == "M1" and [h["status"] for h in b.get("history", [])] ==
          ["proposed", "supported", "contested"], "base-acc: proposed, then supported, then contested")
    check(b.get("status") == "contested" and b["history"][-1].get("checkpoint") == 3,
          "the checkpoint review's contest is applied")
    check(sorted(e["ref"] for e in b.get("evidence", [])) == ["work/t1-coder-1.txt", "work/t1-coder-2.txt"]
          and all(e["kind"] == "file" for e in b.get("evidence", [])), "base-acc's evidence: two files")
    check(sorted(e.get("shows", "") for e in b.get("evidence", [])) == ["a second run agrees", "the first run's accuracy log"],
          "each piece of evidence keeps what it shows")
    abl = [c for k, c in claims.items() if k.startswith("abl-")]
    check(bool(abl) and all(c["milestone"] == "M2" and c["status"] == "contested" and c["evidence"] for c in abl),
          f"the parallel team's claims are recorded and contested ({len(abl)})")
    check("no-such-claim" not in claims, "the unknown claim was not created")
    ms = {m["id"]: m for m in load(code / "herdr_loop.py", "hl_ed").parse_milestones(text(rd / "MILESTONES.md"))}
    check(ms.get("M2", {}).get("title") == "An ablation study" and "M10" in ms and "M9" in ms
          and ms.get("M1", {}).get("status") == "done" and text(rd / "OBJECTIVE.md") == "# Scientific objective\n\nShow that the new loss helps.\n",
          "the human's edit landed at the next checkpoint, keeping the statuses changed before it")
    dec = jsonl(rd / "decisions.jsonl")
    check(any(d.get("kind") == "milestones_changed" and not d.get("proposal") and d.get("why") == "tidying up" for d in dec)
          and any(d.get("kind") == "goals_changed" for d in dec), "the edit is recorded as the human's decision")

    # the slides: the reporter updates them after checkpoints, on its own; they're committed with the record
    vs = jsonl(p / ".herdr-loop" / "slides" / "versions.jsonl")
    check(len(vs) >= 2 and vs[0]["added"] and "Where things stand" in vs[-1]["changed"],
          f"the reporter made a deck and updated it after checkpoints ({len(vs)} versions)")
    starts = [c for c in r.calls() if c.get("cmd") == "agent start" and c["args"][0].endswith("-reporter")]
    check(len(starts) == 1 and "claude" in starts[0]["args"], "the reporter is one agent, of the configured kind")
    by_kind = {}
    for c in r.calls():
        if c.get("cmd") == "agent start" and "--kind" in c["args"]:
            by_kind.setdefault(c["args"][c["args"].index("--kind") + 1], []).append(c["args"])
    check(by_kind.get("codex") and all("check_for_update_on_startup=false" in a for a in by_kind["codex"])
          and not any("check_for_update_on_startup=false" in a for k, al in by_kind.items() if k != "codex" for a in al),
          f"Codex agents start without their update prompt, and only they get that setting ({sorted(by_kind)})")
    check(text(rd / "slides" / "deck.html").startswith('<section class="slide cover"')
          and "research/slides/deck.html" in r.git("log", "--name-only", "--format=", "--", "research/slides")
          and "research/slides/story.md" in r.git("log", "--name-only", "--format=", "--", "research/slides")
          and (p / ".herdr-loop" / "slides" / "storyline.json").exists()
          and (p / ".herdr-loop" / "slides" / "versions" / "v001.html").exists()
          and (p / ".herdr-loop" / "slides" / "versions" / "v001.storyline.json").exists(),
          "the deck and story contract are committed with the record, with versioned HTML and storylines")
    check(any(e.get("kind") == "slides" for e in jsonl(p / ".herdr-loop" / "feed.jsonl")), "the feed has the slides")
    fixes = [c for c in r.calls() if c.get("event") == "record_fix"]
    coder_fixes = [c for c in fixes if c["who"] == "t1-coder"]
    planner_fixes = [c for c in fixes if c["who"] == "planner"]
    check(len(coder_fixes) == 1 and len(coder_fixes[0]["removed"]) == 4,
          "the coder got one fix request for its four wrong lines")
    check(len(planner_fixes) == 1 and any("MILESTONE_STATUS: M2: done" in x for x in planner_fixes[0]["removed"]),
          "the planner got a fix request blocking premature MILESTONE_STATUS: M2: done while M2 is contested/unmet")
    log = text(r.log)
    check("dropped a record line" not in log, "no record line had to be dropped after the fix")
    cmd = text(rd / "CLAIMS.md")
    check("**base-acc** (contested)" in cmd and "## M2: An ablation" in cmd, "CLAIMS.md is written")
    fj = {f["id"]: f for f in jsonl(rd / "findings.jsonl")}
    bw = fj.get("base-works", {})
    check(bw.get("claims") == ["base-acc"] and bw.get("why") == "It is what the first criterion asks for."
          and bw["history"][0].get("by") == "planner" and "**base-works**" not in cmd and "findings.jsonl" in cmd,
          "legacy Finding writes remain readable without duplicating their prose in CLAIMS.md")
    cards = sorted((p / ".herdr-loop" / "checkpoints").glob("c*/planner.task.md"))
    c2 = text(cards[-1]) if cards else ""
    check("Claims not under" not in c2 and "FINDING_SET," not in c2 and "Link decisive evidence" in c2,
          "checkpoint asks for a current linked answer without mandatory Finding placement")
    rv = load(code / "herdr_loop.py", "hl_rv").record_view(p)
    m1v = next(m for m in rv["milestones"] if m["id"] == "M1")
    check(m1v["findings"] == ["base-works"] and rv["findings"]["base-works"]["status"] == "in_question"
          and "base-acc" not in m1v["unplaced"], "the Explorer gets M1's finding with its status, and its claim is placed")
    ba = rv["claims"]["base-acc"]
    check(ba["origin"] and ba["origin"][0]["team"] == "t1" and 1 in ba["origin"][0]["steps"],
          "a claim knows the work it came from (team t1, step 1)")
    ms = {m["id"]: m for m in load(code / "herdr_loop.py", "hl_x").parse_milestones(text(rd / "MILESTONES.md"))}
    check(ms.get("M1", {}).get("status") == "done" and ms.get("M2", {}).get("status") == "active",
          "milestone statuses were set by the planner")
    check(ms.get("M1", {}).get("stands") == "One seed so far: 90% held out. Two more seeds are next.",
          "the planner's note on where M1 stands is in MILESTONES.md")
    pr = json.loads(text(rd / "progress.json") or "{}").get("M1", {})
    ck = (pr.get("checks") or {}).get("held-out accuracy is reported with three seeds") or {}
    check(ck.get("state") == "met" and ck.get("why") == "All three seeds reached 90% held-out accuracy."
          and pr.get("stands", {}).get("by") == "planner",
          "its mark on M1's first criterion is in progress.json, with who said where M1 stands")
    check(re.search(r"standing order O\d+ \(when M1 is done → notify\) fired: M1 was marked done at checkpoint c02",
                    log) is not None, "the order fired when checkpoint c02 marked M1 done")

    # the Research Feed's view of the run
    H = load(code / "herdr_loop.py", "hl_feed")
    fv = H.feed_view(p, limit=500)
    es = fv["entries"]
    qs = [e for e in es if e["kind"] == "question"]
    check(len(qs) == 1 and qs[0].get("answer") == "Use the toy benchmark." and not any(e["kind"] == "answer" for e in es),
          "the feed pairs the answer with its question")
    check(any(e["kind"] == "order_fired" for e in es) and all(e.get("run") for e in es), "the feed has the fired order, "
          "and every entry its run")
    check([e["t"] for e in es] == sorted((e["t"] for e in es), reverse=True), "the feed is newest first")
    t2 = H.feed_view(p, team="t2", limit=500)["entries"]
    check({e.get("team") for e in t2 if e["kind"] == "step"} == {"t2"} and any(e["kind"] == "checkpoint" for e in t2),
          "filtering the feed by team keeps the checkpoints as dividers")
    m2 = H.feed_view(p, milestone="M2", kind="steps", limit=500)["entries"]
    check(m2 and all(e.get("milestone") == "M2" for e in m2 if e["kind"] == "step"), "filtering by milestone and kind")
    check(H.feed_view(p, limit=3)["more"] and len(H.feed_view(p, limit=3)["entries"]) == 3, "the feed pages")
    check("M9" in ms, "the approved proposal replaced the milestones (M9 is there)")
    dec = jsonl(rd / "decisions.jsonl")
    kinds = [d["kind"] for d in dec]
    check(kinds.count("milestone_status") >= 2 and "milestones_changed" in kinds, "decisions: milestone changes")
    check(any(d["kind"] == "answer" and d["answer"] == "Use the toy benchmark." and d.get("milestone") == "M1"
              for d in dec), "decisions: the human's answer, tied to the team's milestone")

    # research/ is written only at checkpoints, and only by the loop (and once as it starts, to rename GOALS.md)
    subjects = r.git("log", "--format=%H %s", "--", "research").splitlines()
    rec = [s.split(" ", 1) for s in subjects if "project record" in s]
    check(all("loop: update the project record at checkpoint c" in s or s.endswith(" init")
              or s.endswith(" loop: rename research/GOALS.md to OBJECTIVE.md (the scientific objective)") for s in subjects),
          "every commit touching research/ is the loop's (or the first one)")
    only = all(all(f.startswith("research/") for f in r.git("show", "--name-only", "--format=", sha).splitlines())
               for sha, _ in rec)
    check(bool(rec) and only, f"the loop's record commits touch only research/ ({len(rec)} commits)")
    tags = {int(t[-2:]): t for t in r.git("tag").splitlines() if re.search(r"-c\d\d$", t)}
    timing = True
    for sha, subj in rec:
        k = int(subj[-2:])
        inside = subprocess.run(["git", "merge-base", "--is-ancestor", sha, tags.get(k, "")], cwd=p).returncode == 0
        before = k > 0 and subprocess.run(["git", "merge-base", "--is-ancestor", sha, tags.get(k - 1, "")],
                                          cwd=p).returncode == 0
        timing = timing and inside and not before
    check(timing, "each record commit happened during its own checkpoint (in its tag, not in the one before)")
    check(r.git("status", "--porcelain", "--", "research") == "", "research/ has no uncommitted changes")
    check("was merged into the main branch" in log and "conflicts with the main branch" not in log,
          "team t2's work merged without conflicts")
    clone = p / ".herdr-loop" / "teams" / "t2" / "research" / "MILESTONES.md"
    check(clone.exists() and "## M9" in clone.read_text(), "team t2's clone received the updated record")
    check(any(c.get("event") == "plan_milestone_fix" for c in r.calls()),
          "a workstream without a milestone got one fix request")
    feed = jsonl(p / ".herdr-loop" / "feed.jsonl")
    fk = {f["kind"] for f in feed}
    check({"step", "checkpoint", "question", "answer", "proposal", "proposal_decided"} <= fk, "the feed has every kind")
    s1 = next((f for f in feed if f["kind"] == "step" and f["step"] == 1), {})
    check(s1.get("milestone") == "M1" and s1.get("record") and s1.get("commits") and s1.get("summary"),
          "a step in the feed has its milestone, record lines, commits and summary")
    t2 = [f for f in feed if f["kind"] == "step" and f["team"] == "t2"]
    check(bool(t2) and all(f.get("milestone") == "M2" for f in t2), "the parallel team's steps carry its milestone")
    check(all(f.get("milestone") == "M1" for f in feed if f["kind"] == "step" and f["team"] == "t1"),
          "team t1's steps carry M1 (the untagged workstream was tagged after the fix request)")
    c1 = next((f for f in feed if f["kind"] == "checkpoint" and f["id"] == 1), {})
    check(c1.get("teams", {}).get("t2", {}).get("directive") == "D002" and c1["teams"]["t2"].get("milestone") == "M2",
          "a checkpoint in the feed says which directive and milestone each team got")
    order = [(f["kind"], f.get("id")) for f in feed if f["kind"] in ("step", "checkpoint")]
    first_t2 = next(i for i, f in enumerate(feed) if f["kind"] == "step" and f["team"] == "t2") if t2 else 0
    check(("checkpoint", 1) in order and feed.index(next(f for f in feed if f["kind"] == "checkpoint"
                                                         and f["id"] == 1)) < first_t2,
          "checkpoint c01 is in the feed before the steps that follow it")
    proto = text(p / ".herdr-loop" / "PROTOCOL.md")
    check("## The project record" in proto and "What counts as a claim" not in proto
          and "A claim is a specific result" in proto, "PROTOCOL.md has the record section and rules/claims.md")
    card = next(iter(sorted((p / ".herdr-loop" / "steps").glob("*/coder.task.md"))), None)
    check(card is not None and "Your team's milestone: **M1" in card.read_text() and "## Record" in card.read_text(),
          "the coder's task card names its milestone and the Record section")


def run_objective_task(tmp: Path, code: Path, py: str) -> None:
    print("Objective-only record and two interactive assignments", flush=True)
    rules = {"planner:c0": "PLAN:baseline=none", "planner:c1": "CHECK_IN",
             "planner:c2": "PLAN:diagnose=none", "planner:c3": "CHECK_IN"}
    r = Run(tmp, code, "quick", py, rules, record=False)
    r.start(every=1, extra=("--create-objective", "--checkin"))
    try:
        if not r.wait("c01 done: planner -> CHECK_IN", 70):
            check(False, "quick assignment reached a handoff")
            return
        s = r.state()
        check(s["checkin"] and s["paused"] and s["waiting_checkin"]["text"] and s["needs_human"],
              "the answer is delivered and the controller is paused")
        check(s["record"]["on"] and not s["record"]["milestones"] and
              (r.proj / "research/OBJECTIVE.md").is_file() and
              "research/OBJECTIVE.md" not in r.git("ls-tree", "-r", "main"),
              "the objective is created on the new branch only")
        check("### Milestone" not in (r.proj / ".herdr-loop/DIRECTIVE.md").read_text()
              and not (r.proj / "research/MILESTONES.md").exists(),
              "no invented milestone in the directive or repository")
        r.send("no-ask", "on")
        check(r.state()["checkin"], "No-ask doesn't change cadence")
        r.send("resume")
        check(r.wait("c03 done: planner -> CHECK_IN", 70), "resume replans before dispatching the next task")
        events = jsonl(r.proj / ".herdr-loop/feed.jsonl")
        check([e["workstream"] for e in events if e["kind"] == "step"] == ["baseline", "diagnose"],
              "one step per assignment with no replay")
        check(not (r.proj / ".herdr-loop/checkpoints/c02/review-science.md").exists(),
              "replanning unchanged work skips repeat checkpoint reviews")
    finally:
        r.stop()


def run_no_ask(tmp: Path, code: Path, py: str) -> None:
    print("turning on No-ask while an agent is waiting", flush=True)
    rules = {"t1-coder:1": "NEEDS_HUMAN: Which metric?", "t1-science:1": "NEEDS_HUMAN: Is this adequate?",
             "t1-coder:2": "NEEDS_HUMAN: Which control?", "planner:c1": "NEEDS_HUMAN: Which direction?"}
    r = Run(tmp, code, "na", py, rules, record=False)
    r.start()
    try:
        check(r.wait(r"needs you \(q1\)", 60), "asking is allowed by default")
        check(r.send("no-ask", "on").get("ok") and r.state().get("no_ask"), "the live switch enables No-ask")
        check(r.wait("c01 done", 60), "the open question returns to the coder and a checkpoint finishes unaided")
        calls = {ev["key"] for ev in r.calls() if ev.get("event") == "self_decision"}
        check({"STATUS", "VERDICT", "PLAN"} <= calls, f"coder, reviewer and planner decide independently ({calls})")
        events = jsonl(r.proj / ".herdr-loop" / "feed.jsonl")
        check([e["kind"] for e in events if e["kind"] in ("question", "answer", "question_returned")]
              == ["question", "question_returned"], "no extra questions or invented answers enter the feed")
        check("No-ask is off" in r.cli("no-ask", "off") and not r.state()["no_ask"], "CLI restores asking")
    finally:
        r.stop()


def run_without_record(tmp: Path, code: Path, py: str) -> None:
    print("run without a project record", flush=True)
    rules = {"t1-coder:1": "CLAIM_NEW: M1: x: record lines are ignored here", "planner:c1": "PLAN:baseline,ablation",
             "planner:c2": "PLAN:baseline,ablation"}
    r = Run(tmp, code, "b", py, rules, record=False)
    r.env["FAKE_AGY_TRUST"] = "always"  # Antigravity asks whether to trust a folder whenever one of its agents starts
    r.start()
    p = r.proj
    try:
        check(r.wait(r"c03 done", 180), "the run gets through checkpoint c03")
        ev = [json.loads(line) for line in text(r.dir / "f" / "trust.jsonl").splitlines()]
        asked = sorted(e["agent"] for e in ev if e["event"] == "asked")
        check(asked and asked == sorted(e["agent"] for e in ev if e["event"] == "answered")
              and not any(e["event"] == "prompt while asking" for e in ev)
              and "told Antigravity to trust" in text(r.log) and "waiting on an approval" not in text(r.log),
              f"each time an Antigravity agent asks whether to trust its folder in the project, the loop says yes "
              f"before giving it a task, without asking you ({asked})")
        check(r.state().get("record") == {"on": False}, "the dashboard state says there's no record")
        log = text(r.log)
        check(not (p / "research").exists(), "no research/ folder appears")
        check(not (p / ".herdr-loop" / "slides").exists()
              and not any(c.get("cmd") == "agent start" and c["args"][0].endswith("-reporter") for c in r.calls()),
              "no reporter and no slides")
        check("## The project record" not in text(p / ".herdr-loop" / "PROTOCOL.md"), "PROTOCOL.md has no record")
        cards = "".join(f.read_text() for f in p.rglob("*.task.md"))
        check(not any(w in cards for w in ("## Record", "### Milestone", "project record", "milestones-proposed",
                                             "CLAIMS.md", "MILESTONES.md")), "no task card mentions the record")
        check("record change" not in log and not any(c.get("event") in ("record_fix", "plan_milestone_fix")
                                                     for c in r.calls()), "record lines are ignored")
        check("was merged into the main branch" in log, "the parallel team still merges")
        check((p / ".herdr-loop" / "feed.jsonl").exists(), "the feed is kept")

        # the human sets up a record in the app while the loop runs: it starts at the next checkpoint
        out = r.send("record_edit", json.dumps({"milestones": MILESTONES, "goals": "# Scientific objective\n\nShow it works.\n"}))
        check(out.get("ok") and "next checkpoint" in out.get("msg", "") and not (p / "research").exists(),
              "a record set up while the loop runs is held for the next checkpoint")
        r.send("checkpoint", "the record is set up")
        check(r.wait(r"c04 done", 180), "the run gets through checkpoint c04")
        rs = r.state().get("record", {})
        check(rs.get("on") and [m["id"] for m in rs.get("milestones", [])] == ["M1", "M2"]
              and "research/MILESTONES.md" in r.git("log", "--name-only", "--format=", "--", "research")
              and text(p / "research" / "OBJECTIVE.md") == "# Scientific objective\n\nShow it works.\n",
              "at the checkpoint, the record appears and is committed, with the objective under its new name")
    finally:
        r.stop()


def run_reliability_and_worktree(tmp: Path, code: Path, py: str) -> None:
    print("fail-closed review outage, single-reviewer churn, worktrees and full decisions", flush=True)
    long_q = "Long strategic decision: " + ("context detail about methodology and trade-offs. " * 60)
    rules = {
        "planner:c0": "PLAN:baseline=M1",
        "t1-bugs:1": "CRASH_ONCE",
        "t1-bugs:2": "CRASH",
        "t1-coder:2": f"NEEDS_HUMAN: {long_q}",
        "t1-bugs:3": "CHANGES",
        "t1-bugs:4": "CHANGES",
        "t1-bugs:5": "CHANGES",
        "planner:c1": "PLAN:baseline=M1,ablation=M2",
        "planner:c2": "COMPLETE",
    }
    r = Run(tmp, code, "c", py, rules, record=True)
    # Create untracked .venv-gpu and models dirs before starting to test glob SHARE_INTO_TEAMS into worktree
    (r.proj / ".venv-gpu").mkdir()
    (r.proj / "models").mkdir()
    r.start(every=8)
    p = r.proj
    try:
        # Step 1: t1-bugs crashes once -> loop must fail closed and surface review_errors (NOT auto-approve OK!)
        check(r.wait(r"fail-closed", 90), "crashed review fails closed instead of auto-approving OK")
        deadline = time.time() + 20
        re1 = None
        while time.time() < deadline:
            errs = r.state().get("review_errors") or []
            if errs:
                re1 = errs[0]
                break
            time.sleep(0.3)
        check(re1 is not None and re1["agent"] == "t1-bugs" and "429 rate limit" in (re1.get("tail") or ""),
              f"review_errors captures diagnostic terminal tail ({re1 and re1.get('id')})")
        # Retry step 1 review -> succeeds cleanly!
        out = r.send("review_retry", re1["id"])
        check(out.get("ok"), "review_retry retries the failed review")
        # Step 2: coder raises long NEEDS_HUMAN (>2500 chars) -> answer it
        check(r.wait(r"needs you \(q1\)", 90), "long question reaches the human")
        r.send("say", "#q1 Proceed with option 1")
        # Step 2: t1-bugs crashes persistently -> human opts to proceed single-reviewed once
        deadline = time.time() + 45
        re2 = None
        while time.time() < deadline:
            errs = r.state().get("review_errors") or []
            if errs:
                re2 = errs[0]
                break
            time.sleep(0.3)
        check(re2 is not None and re2["step"] == 2, "persistent review crash pauses again for human decision")
        out = r.send("review_skip", re2["id"])
        check(out.get("ok"), "review_skip lets the human explicitly proceed single-reviewed once")
        # Steps 3, 4, 5: t1-bugs returns CHANGES 3x while t1-science returns OK -> single-reviewer churn triggers c01!
        check(r.wait(r"c01 done", 120), "single-reviewer CHANGES streak triggers early checkpoint c01")
        log_txt = text(r.log)
        check("bugs reviewer asked for changes 3 steps in a row" in log_txt,
              "single-reviewer churn reason is logged on checkpoint c01")
        # Team t2 created at c01 should be a real git worktree with glob-linked .venv-gpu and models
        t2_dir = p / ".herdr-loop" / "teams" / "t2"
        check((t2_dir / ".git").is_file() and (t2_dir / ".venv-gpu").is_symlink() and (t2_dir / "models").is_symlink(),
              "parallel team uses git worktree and links glob-matched .venv* and models folders")
        # Check feed recorded SKIPPED honestly + health tracks single_reviewed
        feed = [json.loads(l) for l in text(p / ".herdr-loop" / "feed.jsonl").splitlines() if l.strip()]
        s2 = next((e for e in feed if e.get("kind") == "step" and e.get("step") == 2 and e.get("team") == "t1"), {})
        check(s2.get("verdicts", {}).get("bugs") == "SKIPPED" and s2.get("single_reviewed") is True,
              "skipped review is honestly recorded as SKIPPED / single_reviewed in feed.jsonl")
        # Check decisions.jsonl kept full >2500-char question untruncated
        decs = [json.loads(l) for l in text(p / "research" / "decisions.jsonl").splitlines() if l.strip()]
        ans_dec = next((d for d in decs if d.get("kind") == "answer" and d.get("qid") == "q1"), {})
        check(len(ans_dec.get("question", "")) > 2400,
              f"decisions.jsonl preserves full question text without 2000-char truncation ({len(ans_dec.get('question', ''))} chars)")
    finally:
        r.stop()


def run_cleanup(tmp: Path, code: Path, py: str) -> None:
    print("code cleanups: asked for, planned, paused teams, steps, ended", flush=True)
    rules = {
        "planner:c0": "PLAN:baseline=M1",
        "planner:c1": "PLAN:baseline=M1,ablation=M2",
        "planner:c2": "PLAN:baseline=M1,ablation=M2",   # no cleanup in the plan: team t1 gets the standard one
        "planner:c3": "PLAN:baseline=M1,ablation=M2",
        "planner:c4": "PLAN:cleanup=none,ablation=M2",  # the planner writes it, without a milestone
    }
    r = Run(tmp, code, "k", py, rules, record=True)
    r.start(every=3)
    p = r.proj
    try:
        check(r.wait(r"c01 done", 120), "the run reaches its first re-plan")
        st = r.state()
        check(isinstance(((st.get("cleanup") or {}).get("size") or {}).get("lines"), int),
              "the dashboard has the code's size from the last checkpoint")
        out = r.send("cleanup", json.dumps({"size": "light", "others": "pause", "note": "keep the plots"}))
        again = r.send("cleanup", json.dumps({}))
        check(out.get("ok") and not again.get("ok") and (r.state().get("cleanup") or {}).get("now", {}).get("status")
              == "queued", "asking for a cleanup queues one and asks for a checkpoint; a second is refused")
        check(r.wait(r"c02 done", 120), "the checkpoint the cleanup asked for runs")
        st = r.state()
        teams = {t["id"]: t for t in st.get("teams") or []}
        card = text(p / ".herdr-loop" / "checkpoints" / "c02" / "planner.task.md")
        directive = text(p / ".herdr-loop" / "DIRECTIVE.md")
        check("### Code cleanup (the human asked for one)" in card and "write no other workstream" in card,
              "the planner's task card asks it to plan the cleanup and pause the other teams")
        check(teams.get("t1", {}).get("workstream") == "cleanup" and "t2" not in {
            t["id"] for t in st.get("teams") or [] if t.get("active", True)},
              f"team 1 does the cleanup and team 2 waits ({ {k: v.get('workstream') for k, v in teams.items()} })")
        check("## How to do this cleanup" in directive and "keep the plots" in directive
              and "cleanup gets 2." in directive and "standard one" in text(r.log),
              "the cleanup's directive has the rules, its steps and the human's note (the standard cleanup here)")
        check("don't name one of the milestones" not in text(r.log),
              "the cleanup workstream isn't asked to name a milestone")
        check(r.wait(r"the code cleanup used its 2 steps", 120) and r.wait(r"c03 done", 120),
              "the cleanup ends at a checkpoint once its steps are used")
        st = r.state()
        cl = st.get("cleanup") or {}
        teams = {t["id"]: t for t in st.get("teams") or []}
        check(cl.get("now") is None and (cl.get("last") or {}).get("cp_end") == 3
              and "### The code cleanup has ended" in text(p / ".herdr-loop" / "checkpoints" / "c03" / "planner.task.md")
              and teams.get("t2", {}).get("workstream") == "ablation",
              "after it, the planner wraps it up and team 2 gets its work back")
        # a paused run resumes for a cleanup, and pauses again at the checkpoint that ends it
        check(r.send("pause").get("ok") and r.state().get("paused"), "the run is paused")
        out = r.send("cleanup", json.dumps({"size": "thorough", "others": "keep", "after": "pause"}))
        check(out.get("ok") and "pauses again" in out.get("msg", "") and not r.state().get("paused")
              and r.wait(r"resumed for the code cleanup", 30),
              f"on a paused run, asking for a cleanup resumes it ({out.get('msg')})")
        check(r.wait(r"c04 done", 120), "a second cleanup can be asked for once the first ended")
        st = r.state()
        teams = {t["id"]: t for t in st.get("teams") or []}
        directive = text(p / ".herdr-loop" / "DIRECTIVE.md")
        check(teams.get("t1", {}).get("workstream") == "cleanup" and teams.get("t2", {}).get("workstream") == "ablation"
              and "including step 6" in directive and "## How to do this cleanup" in directive,
              "with the other teams kept working, the planner's own cleanup workstream goes to team 1 beside them")
        check(r.wait(r"pausing the run again now that the code cleanup is done", 300) and r.state().get("paused"),
              "the checkpoint that ends it pauses the run again, as asked")
        # a stopped run started again for a cleanup (as the app's dialog does), carrying on afterwards
        r.stop()
        k = json.loads(text(p / ".herdr-loop" / "state.json"))["checkpoints"][-1]["id"]
        r.start(every=3, extra=("--cleanup", json.dumps({"size": "light", "others": "pause", "after": "run"})))
        check(r.wait(rf"c{k + 1:02d} done", 120), "a stopped run started with a cleanup plans it at once")
        st = r.state()
        teams = {t["id"]: t for t in st.get("teams") or []}
        now = (st.get("cleanup") or {}).get("now") or {}
        check(not st.get("paused") and now.get("status") == "running" and now.get("repause") is False
              and teams.get("t1", {}).get("workstream") == "cleanup",
              f"it resumes the paused run, and team 1 cleans up ({now}, { {k2: v.get('workstream') for k2, v in teams.items()} })")
    finally:
        r.stop()


def swarm_unit(H, code: Path) -> None:
    print("swarm unit checks", flush=True)
    # 1. Explorer model strategy: diverse_frontier round-robins across installed frontier CLIs, auto-falls back when 1 CLI
    with tempfile.TemporaryDirectory() as td:
        bin3 = Path(td) / "bin3"
        bin1 = Path(td) / "bin1"
        bin3.mkdir(); bin1.mkdir()
        for k in ("agy", "claude", "codex"):
            p = bin3 / k
            p.write_text("#!/bin/sh\nexit 0\n")
            p.chmod(0o755)
        p1 = bin1 / "claude"
        p1.write_text("#!/bin/sh\nexit 0\n")
        p1.chmod(0o755)
        specs_div = H.resolve_swarm_explorer_specs(4, strategy="diverse_frontier", path=str(bin3))
        check([s["kind"] for s in specs_div][:3] == ["codex", "agy", "claude"] and specs_div[3]["kind"] == "codex",
              f"diverse_frontier round-robins across installed frontier CLIs ({[s['kind'] for s in specs_div]})")
        specs_same = H.resolve_swarm_explorer_specs(3, strategy="same", path=str(bin3))
        check([s["kind"] for s in specs_same] == ["codex", "codex", "codex"],
              f"same strategy puts Coder model on every explorer ({[s['kind'] for s in specs_same]})")
        specs_one = H.resolve_swarm_explorer_specs(3, strategy="diverse_frontier", path=str(bin1))
        check([s["kind"] for s in specs_one] == ["claude", "claude", "claude"],
              f"diverse_frontier auto-falls back to single-model Self-MoA when only 1 CLI is installed ({[s['kind'] for s in specs_one]})")

    # 2. Heavy local lock: serializes heavy local runs (max_slots=1), tracks active/waiting, auto-cleans stale PIDs, unlimited when 0
    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        events = []
        overlap = []
        active = {"n": 0}
        def worker(slot):
            with H.acquire_heavy_slot(repo, slot, max_slots=1, cmd_desc="train.py"):
                active["n"] += 1
                overlap.append(active["n"])
                events.append(("enter", slot))
                time.sleep(0.15)
                events.append(("exit", slot))
                active["n"] -= 1
        t1 = threading.Thread(target=worker, args=("t1-s1",))
        t2 = threading.Thread(target=worker, args=("t1-s2",))
        t1.start(); time.sleep(0.03); t2.start()
        time.sleep(0.04)
        st_mid = H.read_heavy_lock_state(repo)
        t1.join(); t2.join()
        check(max(overlap) == 1 and len(events) == 4, f"heavy_lock serializes concurrent local heavy runs (max_active={max(overlap)})")
        check(len(st_mid["running"]) == 1 and len(st_mid["waiting"]) == 1,
              f"read_heavy_lock_state reports running + waiting holders ({st_mid['by_holder']})")
        check(not H.read_heavy_lock_state(repo)["by_holder"], "heavy_lock cleans up status metadata after release")
        # Stale PID auto-pruning
        stale = repo / ".herdr-loop" / "locks" / "status" / "dead-999999.json"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text(json.dumps({"holder": "t1-s9", "state": "running", "pid": 9999999, "since": 1.0}))
        check(not H.read_heavy_lock_state(repo)["by_holder"] and not stale.exists(),
              "read_heavy_lock_state auto-prunes dead PID status files")
        # CLI invocation
        rc = subprocess.run(
            [sys.executable, str(code / "sloop" / "heavy_lock.py"), "--repo", str(repo), "--slot", "t1-cli", "--max", "1",
             "--", sys.executable, "-c", "print('locked-ok')"],
            capture_output=True, text=True,
        )
        check(rc.returncode == 0 and "locked-ok" in rc.stdout, "heavy_lock.py CLI runs wrapped heavy command cleanly")

    # 3. Swarm parsers (PLAN ### Swarm, SWARM.md contract, Seed elites, SWARM_DECISION, candidate packets, comparative notes)
    specs_line = H.machine_specs_summary()
    check(bool(specs_line) and "CPU" in specs_line, f"machine_specs_summary detects local CPU/RAM specs ({specs_line})")
    ws_body = ("### Objective\nSolve X.\n### Swarm\n- Explorers: 3\n- Max rounds: 2\n- Models: same\n"
               "- Local heavy max: 2\n"
               "- Eval: pytest dev.py\n- Held-out: test_locked.json\n"
               "- s1: Spectral SVD — Low-rank spectral projection\n"
               "- s2: Sparse L1 — L1 sparse basis\n")
    sp = H.parse_swarm_spec(ws_body)
    sp_unlim = H.parse_swarm_spec("### Swarm\n- Local heavy max: unlimited\n- Eval: pytest dev.py\n")
    sp_def = H.parse_swarm_spec("### Swarm\n- Eval: pytest dev.py\n")
    check(sp is not None and sp["explorers"] == 3 and sp["max_rounds"] == 2 and sp["models"] == "same"
          and sp["max_local_heavy"] == 2 and sp_unlim["max_local_heavy"] == 0 and sp_def["max_local_heavy"] is None
          and H.parse_max_local_heavy_line("## Notes\n- Local heavy max: 3\n") == 3
          and H.parse_max_local_heavy_line("Local heavy max: parallel (cluster runs)") == 0
          and len(sp["approaches"]) == 2 and sp["approaches"][0]["name"] == "Spectral SVD",
          f"parse_swarm_spec and Local heavy max parser read per-swarm concurrency limits cleanly ({sp}, {sp_unlim})")
    with tempfile.TemporaryDirectory(prefix="rl-hlhint-") as htd:
        hrepo = Path(htd)
        hloop = H.Loop(H.Paths(hrepo), H.base_state("hl", hrepo, "t", None, [], [], 5), None)
        h_def = hloop.heavy_lock_hint("t1", "s1", max_slots=None)
        h_two = hloop.heavy_lock_hint("t1", "s1", max_slots=2)
        h_unlim = hloop.heavy_lock_hint("t1", "s1", max_slots=0)
        check("--max 1 --" in h_def and "--max 2 --" in h_two and "heavy_lock.py" not in h_unlim,
              f"heavy_lock_hint enforces planner-selected per-swarm limits and defaults safely to 1 ({h_def}, {h_two}, {h_unlim})")
    contract = H.render_swarm_contract("sw001", "Solve X", "pytest dev.py", "locked.json", sp["approaches"], "t1", "M1", "baseline")
    cp = H.parse_swarm_contract(contract, max_explorers=3)
    check(cp["objective"] == "Solve X" and "pytest dev.py" in cp["dev_eval"] and "locked.json" in cp["held_out"]
          and [a["slot"] for a in cp["approaches"]] == ["s1", "s2"],
          "render_swarm_contract / parse_swarm_contract round-trip cleanly")
    seeded = H.parse_swarm_approaches("### s1: Elite\nSeed: s2\nRefine s2.\n### s2: Fresh\nNew angle.\n", max_explorers=3)
    check(seeded[0]["seed"] == "s2" and seeded[1]["seed"] is None, f"parse_swarm_approaches extracts Seed elites ({seeded})")
    check(H.parse_swarm_decision("PROMOTE", "s2 beats baseline", ["s1", "s2"])["slot"] == "s2"
          and H.parse_swarm_decision("SYNTHESIZE", "combine Explorer 1 and Explorer 2", ["s1", "s2"])["slots"] == ["s1", "s2"]
          and H.parse_swarm_decision("NO_WINNER", "none passed", ["s1", "s2"])["action"] == "NO_WINNER",
          "parse_swarm_decision handles PROMOTE, SYNTHESIZE, and NO_WINNER")
    notes = H.parse_comparative_notes("- **s1**: VALID — clean\n- **s2**: #1 — 0.94 dev_acc\n", ["s1", "s2"])
    check("VALID" in notes.get("s1", "") and "0.94" in notes.get("s2", ""), f"parse_comparative_notes extracts slot lines ({notes})")

    swarm_ideas_unit(H)

    # 4. Swarm settings validation via editable_config / update_user_config
    ec = H._config.editable_config()
    check(ec["values"]["SWARM_EXPLORER_MODELS"] == "diverse_frontier"
          and ec["values"]["SWARM_MAX_EXPLORERS"] == 3
          and ec["values"]["SWARM_MAX_ROUNDS"] == 2
          and "SWARM_MAX_LOCAL_HEAVY" not in ec["values"]
          and ec["values"]["SWARM_ALLOW_SUGGESTIONS"] is True,
          "default swarm settings are exposed in editable_config() without static SWARM_MAX_LOCAL_HEAVY")
    bad_ok = False
    try:
        H._config._coerce_setting("SWARM_EXPLORER_MODELS", "weak_random")
    except ValueError:
        bad_ok = True
    check(bad_ok, "invalid SWARM_EXPLORER_MODELS choice is rejected")


def swarm_ideas_unit(H) -> None:
    from sloop import swarm
    open_spec = H.parse_swarm_spec("### Swarm\n- Objective: Solve X\n- Benchmark: dev\n- Rounds: 2\n- K: 3")
    check(not open_spec["approaches"], "swarm metadata leaves all approaches open for brainstorming")

    fixed = [{"name": "Baseline", "charter": "Refine the baseline", "seed": "s2"}]
    ideas = [{"name": "Kernel A", "charter": "Map features"},
             {"name": "Kernel B", "charter": "Implicit map"},
             {"name": "kernel-A", "charter": "Same title"},
             {"name": "Renamed", "charter": "Map features."}]
    pool = swarm._idea_pool(fixed, [ideas])
    grouped = "## Mechanism groups\n- P1 | Linear | P1 | keep\n- P2, P3 | Kernel | P3 | nonlinear\n"
    selected = swarm.select_swarm_ideas(grouped, pool, 2, 1)
    check(len(pool) == 3 and selected[0]["seed"] == "s2" and selected[1]["name"] == "Kernel B"
          and selected[1]["slot"] == "s2", "collapse repeated proposals and preserve the required seed")
    invalid = [grouped.replace("Kernel", "LINEAR!"), grouped.replace("P2, P3", "P3"),
               grouped.replace("P2, P3", "P1, P3"), grouped.replace("P2, P3", "P2, P9"),
               grouped.replace("| P3 |", "| P1 |"), grouped.replace("| P3 |", "| - |"),
               grouped.replace("P1 | Linear | P1", "P1, P2 | Linear | P2").replace("P2, P3", "P3")]
    for bad in invalid:
        try:
            swarm.select_swarm_ideas(bad, pool, 2, 1)
        except ValueError:
            continue
        raise AssertionError(f"invalid swarm groups accepted: {bad}")
    check(True, "selection rejects duplicate mechanisms, missing/unknown/reused IDs, invalid picks and displaced seeds")

    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        loop = H.Loop(H.Paths(wd), {"agents": {}}, None)
        spec = {"slot": "s1", "model": "test", "kind": "codex",
                "args": ["--sandbox", "workspace-write", "-m", "test", "-c", 'model_reasoning_effort="high"']}
        reply = "### First\nTry this\nSeed: s2\n### Second\nTry another\n"
        path = wd / "ideas-s1.json"
        with patch.object(swarm, "run_readonly_turn", side_effect=[("garbage", "", ""), (reply, "", "")]) as run:
            check(not loop._brainstorm_slot(spec, "prompt", path) and not path.exists(),
                  "failed idea calls remain retryable")
            saved = loop._brainstorm_slot(spec, "prompt", path)
            cached = loop._brainstorm_slot(spec, "prompt", path)
            check(saved == cached and len(saved) == 2 and "seed" not in saved[0] and run.call_count == 2,
                  "resume reuses completed proposals and ignores branch instructions from idea authors")
            check(run.call_args.args[0]["args"] == ["--model", "test", "-c", 'model_reasoning_effort="high"']
                  and run.call_args.kwargs["no_tools"], "idea generation keeps model and effort without coding permissions")
        loop.pool.shutdown()


def run_swarm_lifecycle(tmp: Path, code: Path, py: str) -> None:
    print("swarm lifecycle: explicit-only guard, 2-round exploration, synthesis, promotion & cleanup", flush=True)
    rules = {
        # c00 tries an unprompted ### Swarm block in PLAN.md -> must be IGNORED (human-explicit-only!)
        "planner:c0": "PLAN:baseline=M1|PLAN_SWARM:baseline",
        # Round 1: s3 abandons cleanly; Planner chooses NEXT_ROUND seeding s2
        "t1-s3:swarm:sw001:r1": "ABANDONED",
        "planner:swarm:sw001:r1": "NEXT_ROUND: refine s2 and test hybrid angle",
        # Round 2: Planner chooses SYNTHESIZE: s1, s2 -> convergence synthesizer + Bug/Science review -> promoted!
        "planner:swarm:sw001:r2": "SYNTHESIZE: s1, s2",
        # Checkpoint c01: Planner suggests a swarm via NEEDS_HUMAN -> human approves -> sw002 runs and promotes s2!
        "planner:c1": "OPTIONS_Q: Should we run a 2-explorer swarm for M1?",
        "planner:swarm:sw002:r1": "PROMOTE: s2",
        "planner:c2": "COMPLETE",
    }
    nl = {
        "run a 3-explorer swarm": [{"do": "swarm", "team": "t1", "goal": "Solve direction finding", "explorers": 3, "max_rounds": 2}],
    }
    r = Run(tmp, code, "sw", py, rules, nl=nl, record=True)
    r.env["FAKE_AGY_TRUST"] = "1"  # as Antigravity does: it asks in a folder that isn't on its trusted list
    (r.proj / "models").mkdir()
    r.start(every=6)
    p = r.proj
    try:
        # Wait for c00 and confirm unprompted ### Swarm in PLAN.md was ignored
        check(r.wait(r"c00 done", 90), "checkpoint c00 completes")
        check("ignored unprompted ### Swarm block" in text(r.log),
              "unprompted ### Swarm in PLAN.md is ignored without human authorization")
        # Wait for step 1 so team t1 is active and healthy, then request swarm via Direct the Planner!
        check(r.wait(r"t1 step 1: bugs OK", 90), "step 1 completes normally before swarm")
        out = r.send("msg", "planner", "Please run a 3-explorer swarm to solve direction finding")
        check(out.get("ok") and "queued a 3-explorer swarm" in out.get("msg", ""),
              f"Direct the Planner queues authorized swarm action ({out.get('msg', '')[:100]})")
        # Wait for sw001 to run Round 1 (3 explorers, s3 abandoned, NEXT_ROUND) -> Round 2 -> SYNTHESIZE -> PROMOTE!
        check(r.wait(r"t1 swarm sw001 finished -> PROMOTE", 240),
              "sw001 completes 2 rounds, synthesis + dual review, and promotes hybrid winner")
        root = p / ".herdr-loop" / "swarms" / "sw001"
        calls = [json.loads(line) for line in text(r.dir / "f" / "swarm-ideas.jsonl").splitlines()]
        check(len(calls) == 6 and len({c["cwd"] for c in calls}) == 6
              and all(not c["session"] and not c["files"] for c in calls)
              and {c["kind"] for c in calls[:3]} == {"agy", "claude", "codex"}
              and len({c["prompt"] for c in calls[:3]}) == 3
              and all("Spectral SVD" not in c["prompt"] for c in calls[:3]),
              "three independent model calls per round use fresh empty folders and distinct prompts")
        pool = text(root / "r1" / "ideas.md")
        first, second = text(root / "SWARM.md"), text(root / "r2" / "SWARM.md")
        check(pool.count("### P") == 5 and "Rank truncation" in pool and "Rank truncation" not in first
              and "Nearest neighbors" not in first and "Spectral SVD" in first and "Nonlinear MLP" in first
              and "Sparse L1" in first and "## Mechanism groups" in text(root / "r1" / "charter.md"),
              "Planner groups overlapping proposals and assigns only the selected representatives")
        check("Refined Sparse L1" in second and "Decision tree" in second and "Prototype matching" in second
              and "round 1 settings" in second and "heldout_test.json round 1" in second
              and "round 2 settings" not in second and "seeded from s2" in text(r.log)
              and all("Prior round lessons" in c["prompt"] for c in calls[3:]),
              "later brainstorming uses prior lessons, keeps the chosen branch and freezes the evaluation")
        # Verify promoted synthesized file landed on team t1 checkout & losing branches/worktrees cleaned up!
        check((p / "work" / "swarm-sw001-r1-synth.txt").exists() or any((p / "work").glob("swarm-sw001-*synth.txt")),
              "synthesized winning code landed on Team 1's branch")
        sw1_worktrees = [d for d in (p / ".herdr-loop" / "swarms" / "sw001").iterdir() if d.is_dir() and (d.name.startswith("r1-s") or d.name.startswith("r2-s") or d.name == "synth")]
        check(not sw1_worktrees, f"all sw001 explorer & synthesizer worktrees cleaned up ({sw1_worktrees})")
        trusted = json.loads(text(Path(r.env["SLOOP_AGY_SETTINGS"]))).get("trustedWorkspaces") or []
        check(not (r.dir / "f" / "trust.jsonl").exists() and str(p.resolve()) in trusted
              and not [t for t in trusted if "/swarms/sw001/" in t],
              "Antigravity agents never stop to ask about their folder: each is trusted before they start, and an "
              "explorer's comes off the list with its worktree")
        st_after = r.state()
        leftover_exp = [a for a in st_after.get("agents_info") or [] if a.get("role") in ("explorer", "synthesizer")]
        check(not leftover_exp, f"transient swarm explorer agents removed from agents_info after convergence ({leftover_exp})")
        # Verify results.jsonl recorded all attempted explorer experiments with swarm tags
        res_rows = [json.loads(l) for l in text(p / ".herdr-loop" / "results.jsonl").splitlines() if l.strip()]
        sw1_res = [x for x in res_rows if x.get("swarm") == "sw001"]
        check(len(sw1_res) >= 4 and {x.get("swarm_slot") for x in sw1_res} >= {"s1", "s2", "synth"},
              f"results.jsonl recorded all sw001 explorer & synth runs with swarm tags ({len(sw1_res)} rows)")
        # Verify Research Feed emitted synthesized swarm comparison cards (NEXT_ROUND, SYNTHESIZE, PROMOTE)
        feed = [json.loads(l) for l in text(p / ".herdr-loop" / "feed.jsonl").splitlines() if l.strip()]
        sw1_feed = [e for e in feed if e.get("kind") == "swarm" and e.get("swarm_id") == "sw001"]
        check([e.get("decision") for e in sw1_feed] == ["NEXT_ROUND", "SYNTHESIZE", "PROMOTE"],
              f"feed.jsonl emitted clean synthesized Swarm Comparison cards ({[e.get('decision') for e in sw1_feed]})")
        # Verify next coder step card received the held-out confirmatory handoff!
        check(r.wait(r"t1 step 3:", 90) or r.wait(r"t1 step 2:", 90), "post-swarm coder step runs")
        cards_txt = "\n".join(f.read_text() for f in (p / ".herdr-loop" / "steps").glob("*/coder.task.md"))
        check("Swarm convergence handoff" in cards_txt and "locked held-out confirmatory check" in cards_txt,
              "post-swarm coder task card receives held-out confirmatory check handoff")

        # Now test Planner-suggests-and-asks path at checkpoint c01 -> human approves swarm -> sw002 runs & promotes s2!
        r.send("checkpoint", "test planner-suggested swarm approval")
        check(r.wait(r"needs you \(q1\)", 120), "planner suggests a swarm via NEEDS_HUMAN at checkpoint c01")
        r.send("say", "#q1 Run a 2-explorer swarm on Solve baseline via approved swarm")
        check(r.wait(r"t1 swarm sw002 finished -> PROMOTE", 240),
              "human approval of planner swarm suggestion authorizes sw002 and promotes s2")
        check(len(text(r.dir / "f" / "swarm-ideas.jsonl").splitlines()) == len(calls)
              and "Ridge" in text(p / ".herdr-loop" / "swarms" / "sw002" / "SWARM.md"),
              "a fully prescribed set of approaches bypasses brainstorming")
        check((p / "work" / "swarm-sw002-r1-s2.txt").exists() and not (p / "work" / "swarm-sw002-r1-s1.txt").exists(),
              "PROMOTE merges ONLY winning branch s2 into Team 1 (losing branch s1 never merged)")
    finally:
        r.stop()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="rl-"))
    # the loop adds folders to Antigravity's trusted list: never the real one (Run passes this to each loop too)
    os.environ["SLOOP_AGY_SETTINGS"] = str(tmp / "agy-settings.json")
    try:
        code = setup_code(tmp)
        unit(code)
        run_objective_task(tmp, code, args.python)
        run_no_ask(tmp, code, args.python)
        run_with_record(tmp, code, args.python)
        run_without_record(tmp, code, args.python)
        run_reliability_and_worktree(tmp, code, args.python)
        run_swarm_lifecycle(tmp, code, args.python)
        run_cleanup(tmp, code, args.python)
    finally:
        if args.keep:
            print(f"kept {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{'FAILED: ' + str(len(FAILS)) if FAILS else 'all passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
