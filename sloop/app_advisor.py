"""Read-only Research Advisor chat threads, CLI headless execution, and draft extraction for the Sloop app."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from . import advisor_context, config as cfg, strategy
from .util import Paths
from .advisor_terminals import REQUEST, TerminalReads
from .app_terminal import child_env
from .jobs import SANDBOX_EXEC, sandbox_readonly_cmd
from .prompts import load_rules
from .util import loop_key, state_dir


def _log_error_default(msg: str) -> None:
    pass


log_error = _log_error_default


# ─────────────────────────────── chat about a project ───────────────────────────────
# A question goes to a command-line agent run headless on the user's subscription (claude -p, codex exec, agy -p), in
# the project's folder. It can read the project but not change it: on macOS a sandbox profile refuses every write
# inside the folder, since Codex and Antigravity don't reliably keep to their own read-only settings. Changes it's
# asked for come back as drafts (SLIDES: and PLANNER: lines) that the human sends with a click. Conversations are
# kept in the app's state folder, not in the project.
CHAT_KINDS = ("claude", "codex", "agy")
CHAT_LOCK = threading.Lock()
CHAT_RUNS: dict = {}  # "<repo key>/<thread id>" -> {"proc": Popen or None, "stopped": bool}
CHAT_DRAFT = re.compile(r"^[ \t>*_`-]*(SLIDES|PLANNER|VIZ|ANSWER(?:\s*\(?#?q\d+\)?)?):[ \t]*(.+?)[ \t*_`]*$", re.M)
CHAT_INTRO = """# Research Advisor (read-only) for a research project

You're the researcher's **read-only Research Advisor**, helping them understand, critique, and steer an ongoing \
research project run by AI agents with Sloop. A planner sets the plan, and teams (coder + bug reviewer + science \
reviewer) take steps toward it. At checkpoints the reviewers assess progress and the planner re-plans. Answer from \
what's actually in this folder.

**You can read this folder but not change it — and you do not steer the loop directly.** Don't edit, create or \
delete files, and don't run anything that writes.

Pedagogical stance:
- **Ground abstract ideas** in the concrete running examples in `research/OBJECTIVE.md` whenever they exist.
- **Think critically when asked to red-team or advise on a decision:** name hidden assumptions, confounds, \
missing controls, pre-mortem failure modes, and the single cheapest experiment that would settle a doubt.
- **Be honest about uncertainty and reviewer disagreements:** check `.herdr-loop/steps/` and `.herdr-loop/checkpoints/` \
for dissent or overruled concerns, not just the final summary.

Where things are, when they exist:
- `research/OBJECTIVE.md` (`research/GOALS.md` in older projects), `research/CAPABILITIES.md` (when present), and \
`research/MILESTONES.md`: the scientific objective, technical capabilities (stable ideas + evolving approaches), \
running examples, glossary terms, and milestones.
- `research/CLAIMS.md`: the claims, with their status and evidence (details in `research/claims.jsonl`). \
`research/decisions.jsonl`: the researcher's decisions.
- `.herdr-loop/NOTEBOOK.md`: the planner's summary at the last checkpoint. `.herdr-loop/PLAN.md`: the plan. \
`.herdr-loop/STATUS.md`: where the loop is now.
- `research/hypotheses.jsonl` and `research/knowledge.jsonl`: beliefs, revisions and questions. Check the cited data.
- `.herdr-loop/checkpoints/cNN/plan-critique.md` and `planner.md`: challenges and their dispositions.
- `.herdr-loop/feed.jsonl`: what happened, one line per step, checkpoint, question and answer.
- `.herdr-loop/steps/NNNN/` and `.herdr-loop/checkpoints/cNN/`: reports and reviews (older ones are archived in \
`.herdr-loop/archive/`).
- `.herdr-loop/results.jsonl`: the experiment registry (including pre-registered hypotheses and expected outcomes).
- `.herdr-loop/slides/deck.html`: the slides, which a reporter agent keeps (one `<section>` per slide).

When the researcher wants a change to happen in the running loop, don't make it yourself: draft it for them to send \
with one click, as a line at the very end of your reply:
- An answer to an open question waiting on the researcher (e.g. `q6`): \
`ANSWER q6: <the answer, in the researcher's voice>` (ALWAYS use `ANSWER <qid>:` rather than `PLANNER:` when \
drafting an answer to an open waiting question, so sending it clears the blockage and unblocks the waiting agent)
- A change to the slides: `SLIDES: <the change, as a request to the reporter>`
- A change to the scientific objective, milestones, or direction of work (not answering a specific open question): \
`PLANNER: <a message to the planner, in the researcher's voice>`
- A data visualization or visual explainer to build in the Visualization tab: \
`VIZ: <what to plot or visually explain>`

One line per draft. They see each draft and decide whether to open or send it."""
RECORD_INTRO = """# The scientific objective, technical capabilities, and milestones of a research project

You're helping a researcher {task}. AI agents work on the project with Sloop, and this record is what they work \
toward:
1. the **scientific objective** (`research/OBJECTIVE.md`): what the project is trying to find out, why it matters, and what counts as scientific proof;
2. the **technical capabilities** (`research/CAPABILITIES.md`, optional but recommended): the 3–6 conceptual pieces/capabilities the approach needs — separating each piece's stable **Idea** (what it must accomplish) from its evolvable **Approach** (current or planned method, which can say *"Open — to be explored in M2"* when unsettled at project start);
3. the optional **milestones** (`research/MILESTONES.md`): the chronological validation stages toward the objective, each with checkable criteria for when it's done.

**You can read this folder but not change it.** The researcher edits your drafts in the app and saves them there.

Whenever you write or change a draft, put the whole of it in your reply, in a fenced block tagged `objective`, \
`capabilities`, or `milestones`. The researcher's editor takes them from there.

The capabilities (when drafted) must follow this format:

```capabilities
# Technical capabilities

A short sentence on how the pieces connect end-to-end.

## C1: <short conceptual name>
- Status: planned
- Idea: <what this capability must accomplish and what it hands off (stable)>
- Approach: <current or planned technical method/algorithm — or "Open — to be explored in M2" if unsettled>
- Success bar: <what makes this capability count as working vs. failing/declining>
- Milestones: M1, M2
- Source: <where it came from, if imported>

## C2: <short conceptual name>
- Status: planned
...
```

A capability status is one of planned, partial, done, blocked or dropped.

Only draft milestones when they add useful gates or the researcher requests them. When present, use this format:

```milestones
# Milestones

## M1: <short title>
- Status: active
- Objective: <one or two sentences, on one line>
- Done when:
  - <a criterion a reviewer could check>
  - <another>
- Depends on: <milestone ids, if any>
- Source: <where it came from, if imported>

## M2: <short title>
- Status: planned
...
```

A milestone status is one of planned, active, done, blocked or dropped. Anything else under a capability or milestone is kept as a note."""
RECORD_TASKS = {"setup": "set up the scientific objective, technical capabilities, and milestones of their project",
                "import": "turn their own planning documents into the scientific objective, technical capabilities, and "
                          "milestones of their project",
                "edit": "change the scientific objective, technical capabilities, and milestones of their project (the "
                        "current ones are in `research/`)"}
RECORD_BLOCK = re.compile(r"^```[ \t]*(objective|goals|capabilities|milestones)[^\n]*\n(.*?)^```[ \t]*$", re.M | re.S)


def chat_file(repo: Path) -> Path:
    return state_dir() / "chat" / f"{loop_key(repo)}.json"


def chat_load(repo: Path) -> dict:
    try:
        d = json.loads(chat_file(repo).read_text())
    except (OSError, ValueError):
        d = {}
    d.setdefault("threads", [])
    d.setdefault("current", "")         # the chat's conversation
    d.setdefault("current_record", "")  # the record editor's
    return d


def chat_save(repo: Path, d: dict) -> None:
    f = chat_file(repo)
    f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, f)


def chat_thread(d: dict, tid: str):
    return next((t for t in d["threads"] if t["id"] == tid), None)


def chat_models() -> list:
    out = []
    for m in cfg.CHAT_MODELS:
        kind = str(m.get("kind", ""))
        out.append({"name": str(m.get("name") or kind), "kind": kind,
                    "ok": kind in CHAT_KINDS and bool(shutil.which(kind))})
    return out


def chat_guard() -> bool:
    return sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC)


def guarded(cmd: list, repo: Path) -> list:
    """cmd, run so that nothing inside the project's folder can be written (macOS; elsewhere cmd as it is)."""
    return sandbox_readonly_cmd(cmd, repo) if chat_guard() else cmd


def chat_command(kind: str, args: list, prompt: str, session: str, repo: Path) -> list:
    """The tool's headless command line: read-only where the tool offers it, resuming its session if there is one."""
    args = [str(a) for a in args]
    if kind == "claude":  # the safety flags last, so they win over the user's
        return (["claude", "-p", prompt, "--output-format", "json"] + (["--resume", session] if session else [])
                + args + ["--permission-mode", "dontAsk", "--allowedTools", "Read,Grep,Glob"])
    if kind == "codex":
        if session:
            return (["codex", "exec", "resume", "--json", "--skip-git-repo-check"] + args
                    + ["-c", 'sandbox_mode="read-only"', session, prompt])
        return ["codex", "exec", "--json", "--skip-git-repo-check", "-C", str(repo)] + args + ["-s", "read-only", prompt]
    has_mode = any(a == "--mode" or a.startswith("--mode=") for a in args)
    extra = ["--mode=auto"] if (not has_mode and chat_guard()) else []
    return ["agy", "-p", prompt, "--output-format", "json"] + (["--conversation", session] if session else []) + extra + args


def chat_parse(kind: str, out: str) -> tuple:
    """(reply, session id, error) from a tool's output."""
    if kind == "codex":  # JSON lines: the session, progress messages, the final answer
        sid, texts, err = "", [], ""
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            item = e.get("item") or {}
            if e.get("type") == "thread.started":
                sid = str(e.get("thread_id") or "")
            elif e.get("type") == "item.completed" and item.get("type") == "agent_message":
                texts.append((item.get("phase") == "final_answer", str(item.get("text") or "")))
            elif e.get("type") in ("error", "turn.failed"):
                err = str(e.get("message") or (e.get("error") or {}).get("message") or "the turn failed")
        final = [t for f, t in texts if f] or [t for _, t in texts]
        return (final[-1] if final else ""), sid, err
    d: dict = {}
    for cand in (out, *reversed(out.strip().splitlines())):
        try:
            d = json.loads(cand)
            break
        except ValueError:
            continue
    if not isinstance(d, dict):
        d = {}
    if kind == "claude":
        res = str(d.get("result") or "")
        return ("", "", res or "it failed") if d.get("is_error") else (res, str(d.get("session_id") or ""), "")
    ok = d.get("status") in (None, "SUCCESS")
    return (str(d.get("response") or "") if ok else ""), str(d.get("conversation_id") or ""), \
        ("" if ok else str(d.get("error") or d.get("status")))


def _thread_request_qid(th: dict) -> str:
    """Return the most recent request question ID (e.g. 'q6') attached in this thread, if any."""
    if not th:
        return ""
    for m in reversed(th.get("msgs") or []):
        ab = m.get("about")
        if not isinstance(ab, dict):
            continue
        if ab.get("kind") == "request" and ab.get("id"):
            return str(ab["id"]).lower()
        found = re.search(r"\bquestion\s+(q\d+)\b", str(ab.get("label") or ""), re.I)
        if found:
            return found.group(1).lower()
    return ""


def _open_questions_hint(repo: Path, st=None) -> str:
    """One-line summary of open waiting questions from state.json so Advisor uses ANSWER <qid>:."""
    if not repo:
        return ""
    if st is None:
        st = advisor_context.read_state(repo)
    pend = (st or {}).get("pending") if isinstance(st, dict) else None
    if not isinstance(pend, list):
        return ""
    bits = [f"{q.get('id')} (from {q.get('agent') or 'an agent'})"
            for q in pend if isinstance(q, dict) and q.get("id")]
    if not bits:
        return ""
    return ("Open waiting question(s) in Command Center: " + ", ".join(bits)
            + ". When drafting an answer to one of them, use `ANSWER <qid>: <reply>` — NOT `PLANNER:`.")


def chat_drafts(text: str, mode: str = "chat", default_qid: str = "") -> tuple:
    """The reply without its drafts, and the drafts: ANSWER/SLIDES/PLANNER/VIZ lines in the chat, or the whole
    objective and milestones in fenced blocks in the record editor (an objective draft keeps its old kind, "goals")."""
    if mode == "record":
        drafts = [{"kind": "goals" if k == "objective" else k, "text": v.strip() + "\n", "sent": 0}
                  for k, v in RECORD_BLOCK.findall(text)]
        return RECORD_BLOCK.sub("", text).strip(), drafts
    drafts = []
    for k, v in CHAT_DRAFT.findall(text):
        ku = k.upper()
        if ku.startswith("ANSWER"):
            qm = re.search(r"(q\d+)", ku, re.I)
            qid = qm.group(1).lower() if qm else str(default_qid or "").lower()
            drafts.append({"kind": "answer", "qid": qid, "text": v.strip(), "sent": 0})
        else:
            drafts.append({"kind": k.lower(), "text": v.strip(), "sent": 0})
    return CHAT_DRAFT.sub("", text).strip(), drafts


def chat_prompt(th: dict, first: bool, repo: Path = None, *, terminals=None) -> str:
    q = th["msgs"][-2]  # the question; the last message is the reply being written
    parts = []
    if first and th.get("mode") == "record":
        rules = load_rules()
        parts += [RECORD_INTRO.format(task=RECORD_TASKS.get(th.get("task", ""), RECORD_TASKS["setup"])),
                  "## How to go about it\n\n" + rules["setup"],
                  "## How to write the objective and milestones\n\n" + rules["goals_milestones"],
                  "## How to write for them\n\n" + rules["writing"]]
        if th.get("files"):
            parts.append("The documents to import:\n" + "\n".join(f"- `{f}`" for f in th["files"]))
    elif first:
        parts += [CHAT_INTRO, "When advising on the next decision: " + strategy.JUDGMENT, "## How to write for them\n\n" + load_rules()["writing"]]
    if first:
        earlier = [m for m in th["msgs"][:-2] if m.get("text")][-20:]  # (when switching models)
        if earlier:
            parts.append("## The conversation so far\n\n" + "\n\n".join(
                f"**{'The researcher' if m['who'] == 'you' else m['who']}:**\n{m['text']}" for m in earlier))
    if q.get("looking"):
        parts.append(f"They're looking at {q['looking']} in the app.")
    if q.get("depth") == "technical":
        parts.append("Explanation depth: **Technical** — include exact metrics, equations, statistical checks, file "
                     "paths, and implementation/method details where relevant.")
    elif q.get("depth") == "plain":
        parts.append("Explanation depth: **Plain** — lead with intuition, plain language, and concrete running "
                     "examples; keep code and file paths minimal unless directly asked.")
    if q.get("about"):  # an item they pressed Ask on, or text they selected
        parts.append(f"They're asking about {q['about']['label']}. What the app shows of it:\n\n"
                     + q["about"]["detail"])
    if th.get("mode", "chat") == "chat":
        if repo:
            from .brief_evidence import advisor_comparisons
            from .evidence import EvidenceSnapshot
            state = terminals.state if terminals else advisor_context.read_state(repo)
            snapshot = EvidenceSnapshot(Paths(repo), state=state)
            parts.append(strategy.context(snapshot.p, state, audience='advisor', snapshot=snapshot))
            if snapshot.rows:
                parts.append(advisor_comparisons(snapshot))
            parts.append(advisor_context.activity_prompt(repo, state, snapshot=snapshot))
            if terminals:
                parts.append(terminals.instructions())
        req_qid = _thread_request_qid(th)
        if req_qid:
            parts.append(f"This conversation concerns open question `{req_qid}`. If you draft a reply to it, "
                         f"use `ANSWER {req_qid}: <the answer>` (not `PLANNER:`) so sending it clears `{req_qid}`.")
        elif repo:
            oh = _open_questions_hint(repo, state)
            if oh:
                parts.append(oh)
    if q.get("editor"):  # the record editor's text, which may have changes the files don't
        parts.append("What their editor has now (maybe not saved yet):\n\n" + "\n\n".join(
            f"```{'objective' if k == 'goals' else k}\n{v.strip()}\n```" for k, v in q["editor"].items() if v.strip()))
    parts.append("Their question:\n\n" + "\n".join("> " + x for x in q["text"].splitlines()))
    return "\n\n".join(parts)


def kill_group(p, sig) -> None:
    try:
        os.killpg(p.pid, sig)
    except OSError:  # it already ended
        pass


def chat_call(repo: Path, key: str, m: dict, prompt: str, session: str) -> tuple:
    run = CHAT_RUNS.get(key, {})
    if run.get("stopped"):
        return "", "", "Stopped."
    left = run.setdefault("deadline", time.monotonic() + cfg.CHAT_TIMEOUT_SEC) - time.monotonic()
    if left <= 0:
        return "", "", "The Advisor ran out of time."
    cmd = guarded(chat_command(m["kind"], m.get("args") or [], prompt, session, repo), repo)
    p = subprocess.Popen(cmd, cwd=str(repo), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=child_env(), start_new_session=True)
    with CHAT_LOCK:
        run = CHAT_RUNS.setdefault(key, {"stopped": False})
        run["proc"] = p
        stopped = run["stopped"]
    if stopped:
        kill_group(p, signal.SIGTERM)
    try:
        out, err_out = p.communicate(timeout=left)
    except subprocess.TimeoutExpired:
        kill_group(p, signal.SIGKILL)
        p.communicate()
        return "", "", f"No reply after {cfg.CHAT_TIMEOUT_SEC // 60} minutes."
    if CHAT_RUNS.get(key, {}).get("stopped"):
        return "", "", "Stopped."
    text, sid, err = chat_parse(m["kind"], out.decode(errors="replace"))
    if not text and not err:
        lines = err_out.decode(errors="replace").strip().splitlines()
        err = lines[-1][:300] if lines else f"It stopped without a reply (exit code {p.returncode})."
    return text, sid, err


def _answer(repo, key, chosen, th, session, terminals):
    def initial(first):
        return chat_prompt(th, first, repo, terminals=terminals)

    text, sid, err = chat_call(repo, key, chosen, initial(not session), session)
    if session and not text and err != "Stopped.":  # the tool may have cleaned up its session
        session = ""
        text, sid, err = chat_call(repo, key, chosen, initial(True), session)
    if not terminals:
        return text, sid, err

    # All three CLIs can return a standalone request and continue the same conversation.
    # Never interpret an embedded marker, draft, user message or terminal line as a request.
    excerpts = []
    while match := REQUEST.fullmatch(text.strip()):
        if not terminals.remaining or err:
            return "", "", "The Advisor reached its terminal lookup limit without answering."
        if CHAT_RUNS.get(key, {}).get("stopped"):
            return "", "", "Stopped."
        excerpt = terminals.followup(match[1])
        if CHAT_RUNS.get(key, {}).get("stopped"):
            return "", "", "Stopped."
        if not cfg.ADVISOR_TERMINALS:
            excerpt = "Terminal access is off. Answer from saved evidence now."
            excerpts.clear()
        excerpts.append(excerpt)
        session = sid or session
        prompt = excerpt if session else initial(True) + "\n\n" + "\n\n".join(excerpts)
        text, sid, err = chat_call(repo, key, chosen, prompt, session)
        if not text and err != "Stopped.":
            return "", "", "The Advisor could not finish the terminal lookup. Try again."
    return text, sid, err


def chat_reply(repo: Path, tid: str, chosen: dict) -> None:
    """Runs in a thread: asks the model, then stores its reply."""
    key = f"{loop_key(repo)}/{tid}"
    sess_key = str(chosen.get("spec") or chosen.get("name") or chosen.get("kind") or "")
    text, sid, err = "", "", ""
    terminals = None
    try:
        with CHAT_LOCK:
            th = chat_thread(chat_load(repo), tid)
        session = th["sessions"].get(sess_key, "")
        if th.get("mode", "chat") == "chat":
            terminals = TerminalReads(repo, advisor_context.read_state(repo))
        text, sid, err = _answer(repo, key, chosen, th, session, terminals)
    except Exception as e:
        if terminals and terminals.sources:  # CLI exceptions can contain the prompt
            err = "The Advisor could not finish the terminal lookup."
        else:
            log_error(traceback.format_exc())
            err = f"error: {e}"
    real = os.path.realpath(str(repo))
    for base in {str(repo), real}:  # links to files in the project, relative (Antigravity writes file:// links)
        text = text.replace(f"file://{base}/", "")
    with CHAT_LOCK:
        d = chat_load(repo)
        th = chat_thread(d, tid)
        body, drafts = chat_drafts(text, th.get("mode", "chat") if th else "chat", default_qid=_thread_request_qid(th))
        if th:
            th["msgs"][-1].update(text=body, drafts=drafts, busy=False, error="" if text else err, t=time.time())
            if terminals and terminals.sources:
                # Rebuild the next turn from visible chat so the raw excerpts stay out of future requests.
                th["msgs"][-1]["terminal_sources"] = terminals.sources
                th["sessions"].pop(sess_key, None)
            elif sid:
                th["sessions"][sess_key] = sid
            chat_save(repo, d)
        CHAT_RUNS.pop(key, None)


def chat_view(repo: Path, mode: str = "chat") -> dict:
    key = loop_key(repo)
    with CHAT_LOCK:
        d = chat_load(repo)
        lost = [m for th in d["threads"] if f"{key}/{th['id']}" not in CHAT_RUNS for m in th["msgs"] if m.get("busy")]
        for m in lost:
            m.update(busy=False, error="The app restarted before the reply came.")
        if lost:
            chat_save(repo, d)
    th = chat_thread(d, d["current_record" if mode == "record" else "current"])
    chosen, configured, eff_name, _ = cfg.resolve_model_setting("ADVISOR_MODEL")
    return {"models": chat_models(), "guard": chat_guard(),
            "terminals": mode == "chat" and cfg.ADVISOR_TERMINALS, "current": th["id"] if th else "", "thread": th,
            "model_configured": configured, "model_effective": eff_name, "model_ok": bool(chosen and chosen.get("ok")),
            "threads": [{"id": t["id"], "title": t["title"], "t": t["t"]} for t in reversed(d["threads"])
                        if t.get("mode", "chat") == mode]}


def chat_post(repo: Path, body: dict) -> dict:
    op, tid = str(body.get("op", "")), str(body.get("thread") or "")
    key = loop_key(repo)
    mode = "record" if body.get("mode") == "record" else "chat"
    cur = "current_record" if mode == "record" else "current"
    if op == "ask":
        text = str(body.get("text", "")).strip()
        model_req = str(body.get("model") or "").strip()
        chosen, _, eff_name, _ = cfg.resolve_model_setting("ADVISOR_MODEL", model_req)
        if not text:
            return {"ok": False, "msg": "Write a question first."}
        if not chosen or not chosen.get("ok"):
            return {"ok": False, "msg": f"{eff_name or 'That model'} isn't available: its CLI command wasn't found."}
        model = chosen["name"]
        with CHAT_LOCK:
            d = chat_load(repo)
            th = chat_thread(d, tid) if tid else None
            if th and th.get("mode", "chat") != mode:
                return {"ok": False, "msg": "Open a conversation in this panel first."}
            ab = body.get("about") if mode == "chat" and isinstance(body.get("about"), dict) else {}
            about = {
                "label": str(ab.get("label") or "")[:200],
                "detail": str(ab.get("detail") or "")[:8000],
                **({"kind": str(ab.get("kind"))[:40]} if ab.get("kind") else {}),
                **({"id": str(ab.get("id"))[:120]} if ab.get("id") else {}),
            }
            if th is None:
                title = f"About {about['label']}: {text}" if about["label"] else text
                th = {"id": f"c{int(time.time() * 1000)}", "t": time.time(), "title": title[:80], "sessions": {},
                      "msgs": [], "mode": mode}
                if mode == "record":
                    th["task"] = body.get("task") if body.get("task") in RECORD_TASKS else "setup"
                    th["files"] = [f for f in (str(x) for x in body.get("files") or [])
                                   if f and (repo / f).resolve().is_relative_to(repo.resolve())][:20]
                d["threads"] = (d["threads"] + [th])[-40:]
            if f"{key}/{th['id']}" in CHAT_RUNS:
                return {"ok": False, "msg": "Still waiting for the last reply."}
            now = time.time()
            ed = body.get("editor") if mode == "record" and isinstance(body.get("editor"), dict) else {}
            depth = str(body.get("depth") or "").lower()
            if depth not in ("plain", "technical"):
                depth = ""
            th["msgs"] += [{"who": "you", "text": text, "t": now, "looking": str(body.get("looking") or "")[:300],
                            **({"depth": depth} if depth else {}),
                            "editor": {k: str(ed.get(k) or "")[:40000] for k in ("goals", "capabilities", "milestones") if ed.get(k)},
                            **({"about": about} if about["label"] else {})},
                           {"who": model, "text": "", "t": now, "busy": True}]
            d[cur] = th["id"]
            chat_save(repo, d)
            CHAT_RUNS[f"{key}/{th['id']}"] = {"proc": None, "stopped": False}
        threading.Thread(target=chat_reply, args=(repo, th["id"], dict(chosen)), daemon=True).start()
        return {"ok": True, "thread": th["id"]}
    if op == "stop":
        with CHAT_LOCK:
            run = CHAT_RUNS.get(f"{key}/{tid}")
            if run:
                run["stopped"] = True
                p = run.get("proc")
                if p and p.poll() is None:
                    kill_group(p, signal.SIGTERM)
        return {"ok": True}
    with CHAT_LOCK:
        d = chat_load(repo)
        if op == "open":  # "" starts a new conversation
            if tid and not chat_thread(d, tid):
                return {"ok": False, "msg": "That conversation is gone."}
            d[cur] = tid
        elif op == "sent":  # the human sent one of the drafts (the page sends it through the loop)
            th = chat_thread(d, tid)
            try:
                dr = th["msgs"][int(body.get("i", -1))]["drafts"][int(body.get("j", -1))]
            except (TypeError, IndexError, KeyError, ValueError):
                return {"ok": False, "msg": "That draft is gone."}
            dr.update(sent=time.time(), text=str(body.get("text") or dr["text"]))
            if body.get("answered_qid"):
                dr["answered_qid"] = str(body["answered_qid"])[:40]
        else:
            return {"ok": False, "msg": f"unknown chat request: {op}"}
        chat_save(repo, d)
    return {"ok": True}


