"""Sloop's phone remote: the moments that need you, as reminders in Apple Reminders.

It works only on a Mac, with an iPhone signed in to the same iCloud account and Reminders on in iCloud on both.

Run it with `python3 herdr_loop.py phone` when you leave the Mac. It reads each running loop's state over the loop's
own local socket and keeps one Reminders list (PHONE_LIST, "Sloop" by default) in step with it. A question, a stuck
agent, a review that didn't finish, a milestone proposal, a fired trigger, a team error or the end of a run each
becomes a reminder with an alert; what you can do about it becomes reminders right under it. iCloud carries the list
to your phone and watch, and ticking one of those reminders is how you act.

It opens no port and listens for nothing: it only talks to the loops' sockets and, through osascript, to the Reminders
app on this Mac. A tick acts only when it is on a reminder this remote made, for an item that is still the same in the
loop, within PHONE_ACTION_HOURS. Each kind of tick maps to one fixed loop command (answer with one of the question's own
options, restart a stuck agent, retry or skip a review, approve or reject a milestone proposal, pause, resume), and
nothing typed on the phone reaches an agent.
Everything it does goes to phone.log in the state folder and, marked as coming from your phone, to the loop's own log.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config as cfg
from .util import state_dir

MARK = "Sent by Sloop's phone remote."
DONE_KEEP_SEC = 3600            # a "Done: …" reminder stays this long, then the remote removes it
NOTE_KEEP_SEC = 24 * 3600       # a "Not done: …" reminder stays this long unless you tick it away
STATUS_MIN_SEC = 300            # the status reminder is renamed at most this often (on change)
HANDLED_KEEP_SEC = 1800         # after acting on an item, don't make it again for this long while the loop catches up
TERMINAL_LINES = 12
START_WAIT_SEC = 20             # switching it on in the app waits this long for the remote to say it's on
ROOT = Path(__file__).resolve().parent.parent

PHONE_DOC = """\
herdr_loop.py phone: Sloop's moments that need you, as reminders on your phone.
Mac only. Your iPhone has to be signed in to the same iCloud account as the Mac, with Reminders on in iCloud on both.

    python3 herdr_loop.py phone            keep the Reminders list in step with your running loops (Ctrl-C stops)
    python3 herdr_loop.py phone setup      check that Sloop can use Reminders, and time a tick from your phone
    python3 herdr_loop.py phone clear      remove every reminder the phone remote made
    --list NAME                            use another Reminders list (default: PHONE_LIST, "Sloop")

Tick one of the reminders under an item to act on it; tick the item itself to clear it from your phone.
The Sloop app's Settings can turn it on and off too. Only one runs at a time.
"""

ROLE_NAMES = {"coder": "coder", "bugs": "bug reviewer", "science": "science reviewer"}
SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
PROPOSAL_ID = re.compile(r"^mp\d+$")
FIELD_WORDS = {"title": "title", "status": "status", "objective": "objective", "done_when": "done when",
               "depends_on": "depends on"}


class PhoneError(Exception):
    """Something the person can act on, in plain words."""


class ListGone(PhoneError):
    """The Reminders list isn't there anymore (deleted, say). Only `ensure` makes a list."""


# ── Reminders on this Mac ──────────────────────────────────────────────────────────────────────────────────────────

# JavaScript for Automation. The script never changes; the request comes in as one JSON argument.
JXA_LIB = r"""
function sloopList(app, req) {
  if (req.list_id) {
    try { var byId = app.lists.byId(req.list_id); byId.name(); return byId; } catch (e) {}
  }
  var found = app.lists.whose({name: req.list})();
  return found.length ? found[0] : null;
}
function sloop(req) {
  var app = Application('Reminders');
  var list = sloopList(app, req);
  if (req.op === 'ensure') {
    var made = false;
    if (!list) {
      app.lists.push(app.List({name: req.list}));
      made = true;
      for (var t = 0; t < 40 && !list; t++) {
        var found = app.lists.whose({name: req.list})();
        if (found.length) { list = found[0]; } else { delay(0.25); }
      }
      if (!list) throw new Error('the new list did not appear');
    }
    return {ok: true, id: list.id(), made: made};
  }
  if (!list) return {ok: false, missing_list: true};
  if (req.op === 'read') {
    var ids = list.reminders.id(), names = list.reminders.name(), done = list.reminders.completed();
    var bodies = list.reminders.body(), items = [];
    for (var i = 0; i < ids.length; i++) {
      items.push({id: ids[i], name: names[i] || '', done: !!done[i], body: bodies[i] || ''});
    }
    return {ok: true, items: items};
  }
  if (req.op === 'add') {
    var out = [];
    req.items.forEach(function (it) {
      var props = {name: it.name, body: it.body || ''};
      if (typeof it.alert_in === 'number') props.remindMeDate = new Date(Date.now() + it.alert_in * 1000);
      var r = app.Reminder(props);
      list.reminders.push(r);
      out.push(r.id());
    });
    return {ok: true, ids: out};
  }
  var missing = [];
  if (req.op === 'update') {
    req.items.forEach(function (it) {
      try {
        var r = list.reminders.byId(it.id);
        if (typeof it.name === 'string') r.name = it.name;
        if (typeof it.body === 'string') r.body = it.body;
        if (typeof it.done === 'boolean') r.completed = it.done;
      } catch (e) { missing.push(it.id); }
    });
    return {ok: true, missing: missing};
  }
  if (req.op === 'delete') {
    req.ids.forEach(function (id) {
      try { list.reminders.byId(id).delete(); } catch (e) { missing.push(id); }
    });
    return {ok: true, missing: missing};
  }
  throw new Error('unknown op ' + req.op);
}
"""
JXA_RUN = "\nfunction run(argv) { return JSON.stringify(sloop(JSON.parse(argv[0]))); }\n"


def explain_osascript_error(stderr: str) -> str:
    err = (stderr or "").strip()
    if "-1743" in err or "Not authorized" in err or "not allowed" in err.lower():
        return ("Sloop isn't allowed to use Reminders. In System Settings, open Privacy & Security, then Automation "
                "(and Reminders), and allow the app you started Sloop from, such as Terminal. Then try again.")
    if "-600" in err or "isn't running" in err:
        return "Reminders didn't start. Open the Reminders app once, then try again."
    return "Reminders gave an error: " + (err.splitlines()[-1] if err else "no details")


class Reminders:
    """One Reminders list on this Mac, through osascript. `runner` replaces osascript in tests: it gets the JSON
    request as a string and returns the JSON reply as a string.

    The list is found by its id once `ensure` has run (or `list_id` is given), so a second list with the same name,
    made by hand or by an earlier interrupted run, never splits the reminders between two lists."""

    def __init__(self, list_name: str, runner=None, list_id: str = ""):
        self.list = list_name
        self.list_id = list_id or ""
        self._runner = runner

    def _osascript(self, payload: str) -> str:
        if not shutil.which("osascript"):
            raise PhoneError("The phone remote needs macOS: osascript isn't on this computer.")
        try:
            p = subprocess.run(["osascript", "-l", "JavaScript", "-e", JXA_LIB + JXA_RUN, payload],
                               capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise PhoneError("Reminders didn't answer within 90 seconds.")
        if p.returncode != 0:
            raise PhoneError(explain_osascript_error(p.stderr))
        return p.stdout

    def call(self, op: str, **kw) -> dict:
        payload = json.dumps(dict(kw, op=op, list=self.list, list_id=self.list_id))
        raw = self._runner(payload) if self._runner else self._osascript(payload)
        try:
            out = json.loads(raw or "{}")
        except ValueError:
            raise PhoneError("Reminders sent back something unreadable.")
        if isinstance(out, dict) and out.get("missing_list"):
            self.list_id = ""
            raise ListGone(f"The Reminders list “{self.list}” isn't there anymore. It will be made again.")
        if not isinstance(out, dict) or not out.get("ok"):
            raise PhoneError("Reminders didn't do what was asked.")
        return out

    def ensure(self) -> bool:
        """Find the list (by id, then by name), or make it. True when it was just made."""
        out = self.call("ensure")
        self.list_id = str(out.get("id") or "")
        return bool(out.get("made"))

    def read(self) -> list:
        return [r for r in self.call("read").get("items", []) if isinstance(r, dict) and r.get("id")]

    def add(self, items: list) -> list:
        if not items:
            return []
        ids = self.call("add", items=items).get("ids", [])
        if len(ids) != len(items):
            raise PhoneError("Reminders made fewer reminders than asked.")
        return ids

    def update(self, items: list) -> None:
        if items:
            self.call("update", items=items)

    def delete(self, ids) -> None:
        ids = [i for i in ids if i]
        if ids:
            self.call("delete", ids=ids)


# ── the loops ──────────────────────────────────────────────────────────────────────────────────────────────────────

def live_loops() -> list:
    """Running loops, from their files in the state folder (as `herdr_loop.py status` finds them)."""
    out = []
    for f in sorted(state_dir().glob("*.json")):
        try:
            info = json.loads(f.read_text())
            os.kill(int(info["pid"]), 0)
            if Path(info["sock"]).exists() and info.get("repo"):
                out.append({"key": f.stem, "repo": info["repo"], "sock": info["sock"]})
        except (OSError, KeyError, ValueError, TypeError):
            continue
    return out


def ask_loop(sock: str, cmd: str, args: list, timeout: float = 20.0) -> dict:
    """One request on a loop's control socket, marked as coming from the phone. Returns the last answer."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(str(sock))
        s.sendall((json.dumps({"cmd": cmd, "args": args, "via": "phone"}) + "\n").encode())
        last = {"ok": False, "msg": "The loop didn't answer."}
        with s.makefile("r") as f:
            for line in f:
                try:
                    last = json.loads(line)
                except ValueError:
                    continue
        return last
    finally:
        s.close()


# ── words ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def h(text: str) -> str:
    return hashlib.sha1(str(text or "").encode()).hexdigest()[:10]


def cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def agent_name(label: str) -> str:
    """t2-bugs → "Team 2's bug reviewer"; t1-s2 → "Team 1's explorer 2"; planner → "the planner"."""
    label = str(label or "")
    if label in ("planner", "reporter"):
        return f"the {label}"
    m = re.match(r"^t(\d+)-(\w+)$", label)
    if m:
        role = m.group(2)
        slot = re.match(r"^s(\d+)$", role)
        name = f"explorer {slot.group(1)}" if slot else "synthesizer" if role == "synth" else ROLE_NAMES.get(role, role)
        return f"Team {m.group(1)}'s {name}"
    return label or "an agent"


def team_name(tid: str) -> str:
    m = re.match(r"^t(\d+)$", str(tid or ""))
    return f"Team {m.group(1)}" if m else str(tid or "A team")


def one_line(text: str, n: int = 140) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


def clip(text: str, n: int) -> str:
    s = str(text or "").strip()
    if len(s) <= n:
        return s
    cut = s[:n]
    sp = cut.rfind(" ")
    return (cut[:sp] if sp > n * 0.7 else cut).rstrip() + " … (the rest is in the app)"


SECRET_PATTERNS = [
    re.compile(r"\b(sk|rk|pk)-[A-Za-z0-9_-]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)\b(api[_-]?key|token|secret|password|passwd)\b(\s*[:=]\s*)\S+"),
    re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"),
]


def scrub(text: str) -> str:
    """Mask things that look like keys, tokens and passwords before terminal text leaves the Mac."""
    out = str(text or "")
    for p in SECRET_PATTERNS:
        out = p.sub(lambda m: (m.group(1) + m.group(2) + "[hidden]") if m.lastindex == 2 else "[hidden]", out)
    return out


def body(*parts: str) -> str:
    return "\n\n".join(p for p in parts if p) + "\n\n" + MARK


# ── what the loop needs, as items ──────────────────────────────────────────────────────────────────────────────────

def question_options(req: dict) -> list:
    parsed = req.get("parsed") if isinstance(req.get("parsed"), dict) else {}
    out = []
    for o in parsed.get("options") or []:
        if not isinstance(o, dict):
            continue
        key, title = str(o.get("key") or "").strip(), one_line(o.get("title"), 300)
        if not key or not title:
            continue
        label = str(o.get("label") or f"Option {key}").strip()
        out.append({"key": key, "label": label, "title": title, "detail": str(o.get("detail") or ""),
                    "recommended": bool(o.get("recommended"))})
    return out


def proposal_changes(p: dict) -> str:
    """What a milestone proposal changes, one line per milestone, as the Milestones tab lists it."""
    lines = []
    for d in (p.get("changes") or [])[:20]:
        if not isinstance(d, dict):
            continue
        what = {"added": "New", "removed": "Removed"}.get(d.get("change"), "Changed")
        fields = [FIELD_WORDS.get(f, str(f)) for f in d.get("fields") or []]
        lines.append(f"- {what}: {one_line(d.get('id'), 12)} {one_line(d.get('title'), 120)}"
                     + (f" ({', '.join(fields)})" if fields else ""))
    return "What changes:\n" + "\n".join(lines) if lines else ""


def items_from_state(project: str, st: dict, tail_for=None) -> dict:
    """The items one loop's state calls for, by key. Each has a header (the reminder that alerts) or None, the
    options under it (each with one fixed action), and what must still hold for an option to act."""
    where = f" ({project})"
    paused = bool(st.get("paused"))
    items = {}

    def pause_opt():
        return {"name": f"Pause the run in {project}", "body": body("The run stops after the current turns. You "
                "can resume it from here or from the app."), "action": {"do": "pause"}}

    for q in st.get("requests") or []:
        qid = str(q.get("id") or "")
        if not re.match(r"^q\d+$", qid):
            continue
        text = q.get("plain_question") or q.get("question") or ""
        opts = question_options(q)
        how = ("Tick one of the answers below to send it. Ticking this one only clears it from your phone."
               if opts else "This one has no set answers, so answer it in the app. Ticking this clears it here.")
        options = []
        for o in opts:
            options.append({
                "name": one_line(f"Answer {o['key']}: {o['title']}", 200) + (" (recommended)" if o["recommended"] else ""),
                "body": body(clip(o["detail"], 1500)),
                "action": {"do": "answer", "qid": qid, "text": one_line(f"{o['label']}: {o['title']}", 400),
                           "short": o["label"]},
            })
        items[f"q:{qid}:{h(q.get('question'))}"] = {
            "header": {"name": f"{cap(agent_name(q.get('agent')))} asks a question{where}",
                       "body": body(clip(text, 2500), how)},
            "options": options,
            "check": {"kind": "question", "qid": qid, "hash": h(q.get("question"))},
        }

    for label in st.get("blocked") or []:
        label = str(label)
        if not SAFE_ID.match(label):
            continue
        who = agent_name(label)
        tail = scrub(tail_for(label)) if tail_for else ""
        options = [{"name": f"Restart {who}", "body": body(f"{cap(who)} gets a fresh process and redoes its current "
                    "task. Whatever it was asking in its terminal is dropped."),
                    "action": {"do": "respawn", "label": label}}]
        if not paused:
            options.append(pause_opt())
        items[f"b:{label}"] = {
            "header": {"name": f"{cap(who)} is stuck{where}",
                       "body": body(f"{cap(who)} is waiting on an approval or a question in its terminal, and its team "
                                    "can't go on until that's cleared. You can't approve it from your phone: restart "
                                    "it, or pause the run until you're back.",
                                    ("What its terminal shows:\n" + tail) if tail else "")},
            "options": options,
            "check": {"kind": "blocked", "label": label},
        }

    for e in st.get("review_errors") or []:
        eid = str(e.get("id") or "")
        if not SAFE_ID.match(eid):
            continue
        who = agent_name(e.get("agent"))
        scope = "checkpoint" if e.get("scope") == "checkpoint" else "step"
        items[f"r:{eid}"] = {
            "header": {"name": f"A review didn't finish{where}",
                       "body": body(f"{cap(who)} stopped without a verdict, so that {scope} is on hold.",
                                    "It quit within seconds, which often means its tool hit a sign-in or usage limit."
                                    if e.get("fast_crash") else "")},
            "options": [
                {"name": "Retry the review", "body": body("The same reviewer tries again."),
                 "action": {"do": "review_retry", "id": eid}},
                {"name": "Restart the reviewer and retry", "body": body("The reviewer gets a fresh process, then "
                 "tries again."), "action": {"do": "review_respawn", "id": eid}},
                {"name": "Go ahead with only one review", "body": body(f"The {scope} goes on with the other "
                 "reviewer's verdict alone, this once."), "action": {"do": "review_skip", "id": eid}},
            ],
            "check": {"kind": "review", "id": eid},
        }

    for p in (st.get("record") or {}).get("proposals") or []:
        pid = str(p.get("id") or "")
        if PROPOSAL_ID.match(pid):
            items[f"mp:{pid}"] = {
                "header": {"name": f"The planner proposes changing the milestones{where}",
                           "body": body(clip(p.get("plain_why") or p.get("why") or "", 1500),
                                        proposal_changes(p) or "The app shows what changes.",
                                        "Tick Approve or Reject below. Ticking this one only clears it from your "
                                        "phone. The proposed milestones in full are in the app's Milestones tab.")},
                "options": [
                    {"name": "Approve the new milestones", "body": body("They replace the current milestones at the "
                     "next checkpoint. Statuses changed since the planner wrote them are kept."),
                     "action": {"do": "approve", "id": pid}},
                    {"name": "Reject the proposal", "body": body("The milestones stay as they are, and the planner is "
                     "told you rejected it. To tell it why, reject it in the app instead."),
                     "action": {"do": "reject", "id": pid}},
                ],
                "check": {"kind": "proposal", "id": pid},
            }

    for o in (st.get("orders_view") or {}).get("fired") or []:
        oid = str(o.get("id") or "")
        if oid:
            items[f"o:{oid}"] = {
                "header": {"name": f"A trigger fired{where}", "body": body(clip(o.get("text") or "", 1500))},
                "options": [], "check": {"kind": "info"},
            }

    for t in st.get("teams") or []:
        err = str(t.get("error") or "").strip()
        tid = str(t.get("id") or "")
        if err and tid:
            items[f"e:{tid}:{h(err)}"] = {
                "header": {"name": f"{team_name(tid)} stopped with an error{where}",
                           "body": body(clip(err.splitlines()[0], 600), "Open the app to see what happened.")},
                "options": [] if paused else [pause_opt()],
                "check": {"kind": "team_error", "team": tid, "hash": h(err)},
            }

    if st.get("phase") == "done" or st.get("stopping"):
        what = "finished" if st.get("phase") == "done" else "is stopping"
        items[f"d:{st.get('run')}:{what}"] = {
            "header": {"name": f"The run in {project} {what}", "body": body()},
            "options": [], "check": {"kind": "info"},
        }
    elif paused:
        items["c:resume"] = {"header": None, "check": {"kind": "control"}, "options": [{
            "name": f"Resume the run in {project}", "body": body("Tick to let the run carry on."),
            "action": {"do": "resume"}}]}
    else:
        items["c:pause"] = {"header": None, "check": {"kind": "control"}, "options": [pause_opt()]}
    return items


def status_summary(project: str, st: dict) -> tuple:
    """(name, body) of a loop's status reminder: a one-line state, then a line per team."""
    state = ("stopping" if st.get("stopping") else "finished" if st.get("phase") == "done"
             else "paused" if st.get("paused") else "running")
    bits = []
    nq, nb, nr = len(st.get("requests") or []), len(st.get("blocked") or []), len(st.get("review_errors") or [])
    if nq:
        bits.append(f"{nq} question{'s wait' if nq > 1 else ' waits'} for you")
    if nb:
        bits.append(f"{nb} agent{'s are' if nb > 1 else ' is'} stuck")
    if nr:
        bits.append(f"{nr} review{'s' if nr > 1 else ''} didn't finish")
    name = f"{project}: {state}" + ("" if not bits else " · " + " · ".join(bits))
    lines = []
    for t in st.get("teams") or []:
        what = t.get("plain") or t.get("workstream") or "its directive"
        coder = (t.get("agents") or {}).get("coder") or ["", 0]
        doing = "background job running" if t.get("wait") else (coder[0] or "idle")
        mins = coder[1] if len(coder) > 1 else 0
        lines.append(f"{team_name(t.get('id'))} ({one_line(what, 80)}): coder {doing}"
                     + (f", {mins} min" if mins and doing != "idle" else ""))
    return name, body("\n".join(lines) if lines else "No teams are working.", "Tick this to refresh it.")


def still_valid(item: dict, st: dict, action: dict) -> tuple:
    """Whether a tick on this item may still act, given the loop's state right now: (ok, why not)."""
    if not isinstance(st, dict):
        return False, "Couldn't read the loop's state."
    if item.get("run") and st.get("run") != item["run"]:
        return False, "The loop has started a different run since this was sent."
    c = item.get("check") or {}
    kind = c.get("kind")
    if kind == "question":
        q = next((r for r in st.get("requests") or [] if r.get("id") == c.get("qid")), None)
        if not q:
            return False, "This question was already answered or withdrawn."
        if h(q.get("question")) != c.get("hash"):
            return False, "This question changed since it was sent."
    elif kind == "blocked":
        if c.get("label") not in (st.get("blocked") or []):
            return False, f"{cap(agent_name(c.get('label')))} isn't stuck anymore."
    elif kind == "review":
        if not any(e.get("id") == c.get("id") for e in st.get("review_errors") or []):
            return False, "That review was already dealt with."
    elif kind == "proposal":
        if not any(p.get("id") == c.get("id") for p in (st.get("record") or {}).get("proposals") or []):
            return False, "That milestone proposal was already decided."
    elif kind == "team_error":
        t = next((t for t in st.get("teams") or [] if t.get("id") == c.get("team")), None)
        if not t or h(str(t.get("error") or "").strip()) != c.get("hash"):
            return False, f"{team_name(c.get('team'))} isn't stopped by that error anymore."
    elif kind != "control":
        return False, "There's nothing to do for this one."
    do = action.get("do")
    if do == "pause" and st.get("paused"):
        return False, "The run is already paused."
    if do == "resume" and not st.get("paused"):
        return False, "The run isn't paused."
    return True, ""


def command_for(action: dict) -> tuple:
    """The one loop command a kind of tick may send. Anything else is refused."""
    do = action.get("do")
    if do == "answer":
        qid, text = str(action.get("qid") or ""), one_line(action.get("text"), 400)
        if not re.match(r"^q\d+$", qid) or not text:
            raise ValueError("bad answer")
        return "say", [f"#{qid} {text}"], 30.0
    if do == "respawn":
        label = str(action.get("label") or "")
        if not SAFE_ID.match(label):
            raise ValueError("bad agent")
        return "respawn", [label], 240.0
    if do in ("review_retry", "review_respawn", "review_skip"):
        eid = str(action.get("id") or "")
        if not SAFE_ID.match(eid):
            raise ValueError("bad review")
        return do, [eid], 240.0 if do == "review_respawn" else 30.0
    if do in ("approve", "reject"):
        pid = str(action.get("id") or "")
        if not PROPOSAL_ID.match(pid):
            raise ValueError("bad proposal")
        return do, [pid], 30.0
    if do in ("pause", "resume"):
        return do, [], 30.0
    raise ValueError(f"not a phone action: {do}")


def done_words(action: dict, item: dict) -> str:
    do = action.get("do")
    if do == "answer":
        return f"answered with {action.get('short') or 'your choice'}"
    if do == "respawn":
        return f"restarted {agent_name(action.get('label'))}"
    if do == "review_retry":
        return "retrying the review"
    if do == "review_respawn":
        return "restarted the reviewer and retrying"
    if do == "review_skip":
        return "going ahead with one review"
    if do == "approve":
        return "approved the new milestones; they take effect at the next checkpoint"
    if do == "reject":
        return "rejected the milestone proposal"
    return f"{'paused' if do == 'pause' else 'resumed'} the run in {item.get('project')}"


# ── the remote ─────────────────────────────────────────────────────────────────────────────────────────────────────

def data_file() -> Path:
    return state_dir() / "phone-reminders.json"


def log_file() -> Path:
    return state_dir() / "phone.log"


class PhoneRemote:
    """Keeps a Reminders list in step with the running loops, and acts on ticks.

    `reminders` is a Reminders (or a stand-in with the same methods); `loops` returns the running loops; `ask` sends a
    loop command. With `inline=True` actions run in the calling thread (tests); otherwise one worker thread runs them,
    so a slow restart doesn't hold up the rest."""

    def __init__(self, reminders, loops=live_loops, ask=ask_loop, inline: bool = False, out=print):
        self.rem = reminders
        self.loops = loops
        self.ask = ask
        self.inline = inline
        self.out = out
        self.alert_in = int(getattr(cfg, "PHONE_ALERT_DELAY_SEC", 30))
        self.max_age = float(getattr(cfg, "PHONE_ACTION_HOURS", 12)) * 3600
        self.show_terminal = bool(getattr(cfg, "PHONE_SHOW_TERMINAL", False))
        self.data = {"list": reminders.list, "list_id": "", "items": {}, "notes": [], "dismissed": [], "handled": {},
                     "loops": {}}
        self.jobs: queue.Queue = queue.Queue()
        self.results: queue.Queue = queue.Queue()
        self.worker = None
        self.load()
        if self.data["list_id"] and not self.rem.list_id:
            self.rem.list_id = self.data["list_id"]

    # persistence
    def load(self) -> None:
        try:
            d = json.loads(data_file().read_text())
            if isinstance(d, dict) and d.get("list") == self.rem.list:
                for k in self.data:
                    if isinstance(d.get(k), type(self.data[k])):
                        self.data[k] = d[k]
        except (OSError, ValueError):
            pass
        for it in self.data["items"].values():
            it["status"] = "open"           # an action that was running when the remote stopped is asked again

    def save(self) -> None:
        p = data_file()
        tmp = p.with_name(p.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, p)

    def log(self, project: str, what: str, result: str = "") -> None:
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{project}\t{what}\t{result}\n"
        try:
            fd = os.open(str(log_file()), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(line)
        except OSError:
            pass

    # helpers
    def rids(self, it: dict) -> list:
        return ([it["header"]] if it.get("header") else []) + [o["rid"] for o in it.get("options", [])]

    def drop(self, uid: str, dismiss: bool) -> None:
        it = self.data["items"].pop(uid, None)
        if it:
            self.rem.delete(self.rids(it))
        if dismiss and uid not in self.data["dismissed"]:
            self.data["dismissed"].append(uid)

    def note(self, name: str, text: str = "", keep: float = NOTE_KEEP_SEC, alert: bool = False) -> None:
        rid = self.rem.add([{"name": name, "body": body(text), "alert_in": self.alert_in if alert else None}])[0]
        self.data["notes"].append({"rid": rid, "until": time.time() + keep})

    def tail_for(self, st: dict):
        if not self.show_terminal:
            return None
        names = {a.get("label"): a.get("name") for a in st.get("agents_info") or [] if isinstance(a, dict)}

        def get(label):
            try:
                from .herdr import agent_read_tail
                return agent_read_tail(names.get(label) or label, TERMINAL_LINES)
            except Exception:
                return ""
        return get

    # one pass
    def ensure_list(self) -> None:
        """Find or make the list. When it's a different list from last time, the old one's reminders went with it."""
        old = self.data.get("list_id") or ""
        self.rem.ensure()
        if old and self.rem.list_id != old:
            self.data.update(items={}, notes=[], dismissed=[], handled={})
        self.data["list_id"] = self.rem.list_id

    def startup(self) -> None:
        self.ensure_list()
        self.data["loops"] = {}          # a loop that stopped while the remote was off needs no alert now
        if not self.inline and self.worker is None:
            self.worker = threading.Thread(target=self.work, daemon=True)
            self.worker.start()

    def remove_orphans(self, listing: dict) -> None:
        """Reminders this remote made but no longer tracks (say, after a crash) are removed."""
        known = {r for it in self.data["items"].values() for r in self.rids(it)} | {n["rid"] for n in self.data["notes"]}
        orphans = [rid for rid, r in listing.items() if MARK in (r.get("body") or "") and rid not in known]
        if orphans:
            self.rem.delete(orphans)

    def step(self) -> None:
        """Read the list, act on ticks, then bring the list in step with the loops."""
        if not self.rem.list_id:
            self.ensure_list()
        listing = {r["id"]: r for r in self.rem.read()}
        self.apply_results()
        self.handle_ticks(listing)
        if self.inline:
            self.apply_results()
        self.remove_orphans(listing)
        self.reconcile()
        self.save()

    def handle_ticks(self, listing: dict) -> None:
        now = time.time()
        for n in list(self.data["notes"]):
            r = listing.get(n["rid"])
            if r is None or now > n["until"] or (r["done"] and not n.get("done_kept")):
                if r is not None:
                    self.rem.delete([n["rid"]])
                self.data["notes"].remove(n)
        for uid, it in list(self.data["items"].items()):
            if it.get("status") == "busy":
                continue
            if any(r not in listing for r in self.rids(it)):
                self.drop(uid, dismiss=it["key"] != "s")      # you deleted one of its reminders: leave it alone
                continue
            if it["key"] == "s":
                if listing[it["header"]]["done"]:
                    it["refresh"] = True                       # renamed and unticked, fresh, below
                continue
            ticked = [o for o in it.get("options", []) if listing[o["rid"]]["done"]]
            if len(ticked) > 1:
                self.drop(uid, dismiss=False)
                self.note("Not done: more than one was ticked", "Nothing was sent. Tick just one.")
                self.log(it["project"], "ticks", "more than one ticked; nothing sent")
            elif ticked:
                opt = ticked[0]
                it["status"] = "busy"
                self.rem.update([{"id": opt["rid"], "name": "Working on it: " + opt["name"]}])
                self.log(it["project"], f"tick {opt['action'].get('do')}", "checking")
                job = (uid, dict(it), dict(opt))
                if self.inline:
                    self.results.put((uid, opt["rid"]) + self.act(*job))
                else:
                    self.jobs.put(job)
            elif it.get("header") and listing[it["header"]]["done"]:
                self.drop(uid, dismiss=True)
                self.log(it["project"], "cleared", it["key"])

    def work(self) -> None:
        while True:
            job = self.jobs.get()
            try:
                res = self.act(*job)
            except Exception as e:                          # never let the worker die
                res = ("failed", f"Something went wrong: {e}")
            self.results.put((job[0], job[2]["rid"]) + res)

    def act(self, uid: str, it: dict, opt: dict) -> tuple:
        """Check the item is still current, then send its one command. Runs off the main thread."""
        action = opt.get("action") or {}
        if time.time() - float(it.get("created", 0)) > self.max_age:
            return "refused", "It was sent too long ago, so nothing was done. A fresh one will follow if it still applies."
        loop = next((lp for lp in self.loops() if lp["key"] == it.get("loop")), None)
        if not loop:
            return "refused", f"The loop in {it.get('project')} isn't running anymore."
        try:
            cmd, args, timeout = command_for(action)
            st = (self.ask(loop["sock"], "state", [], 30.0) or {}).get("state")
            ok, why = still_valid(it, st, action)
            if not ok:
                return "refused", why
            r = self.ask(loop["sock"], cmd, args, timeout) or {}
        except (OSError, ValueError) as e:
            return "failed", f"Couldn't reach the loop: {e}"
        return ("done", str(r.get("msg") or "")) if r.get("ok") else ("failed", str(r.get("msg") or "The loop said no."))

    def apply_results(self) -> None:
        while True:
            try:
                uid, rid, outcome, msg = self.results.get_nowait()
            except queue.Empty:
                return
            it = self.data["items"].get(uid)
            if not it:
                continue
            opt = next((o for o in it["options"] if o["rid"] == rid), None) or {"action": {}}
            words = done_words(opt["action"], it)
            self.log(it["project"], f"tick {opt['action'].get('do')}", f"{outcome}: {msg}")
            if outcome == "done":
                keep = it.get("header") or rid
                self.rem.delete([r for r in self.rids(it) if r != keep])
                self.rem.update([{"id": keep, "name": cap(f"Done: {words}"), "done": True}])
                self.data["items"].pop(uid, None)
                self.data["notes"].append({"rid": keep, "until": time.time() + DONE_KEEP_SEC, "done_kept": True})
                if not it["key"].startswith("c:"):
                    self.data["handled"][uid] = time.time()
            else:
                self.data["items"].pop(uid, None)
                self.rem.delete(self.rids(it))
                self.note(one_line(f"Not done: {msg}", 200), f"You ticked “{opt.get('name', '')}” in {it['project']}.")

    def reconcile(self) -> None:
        now = time.time()
        desired, statuses, live = {}, {}, {}
        for lp in self.loops():
            project = Path(lp["repo"]).name
            try:
                st = (self.ask(lp["sock"], "state", [], 30.0) or {}).get("state")
            except (OSError, ValueError):
                continue
            if not isinstance(st, dict):
                continue
            live[lp["key"]] = project
            base = self.tail_for(st)
            tail = None if base is None else (
                lambda label, k=lp["key"], f=base: "" if f"{k}|b:{label}" in self.data["items"] else f(label))
            for key, item in items_from_state(project, st, tail).items():
                desired[f"{lp['key']}|{key}"] = dict(item, key=key, loop=lp["key"], project=project,
                                                     run=st.get("run"))
            statuses[f"{lp['key']}|s"] = (lp["key"], project, st.get("run")) + status_summary(project, st)

        for key, project in self.data["loops"].items():   # loops that went away since the last pass
            if key not in live:
                self.note(f"The loop in {project} isn't running anymore", "Ticks for it do nothing now.",
                          alert=True)
                self.log(project, "loop gone")
        self.data["loops"] = live

        for uid in list(self.data["items"]):
            it = self.data["items"][uid]
            if it.get("status") == "busy":
                continue
            if it["key"] == "s":
                if uid not in statuses:
                    self.drop(uid, dismiss=False)
            elif uid not in desired:
                self.drop(uid, dismiss=False)              # dealt with on the Mac, or gone
        self.data["dismissed"] = [u for u in self.data["dismissed"] if u in desired]
        self.data["handled"] = {u: t for u, t in self.data["handled"].items()
                                if u in desired and now - t < HANDLED_KEEP_SEC}

        new = [(uid, d) for uid, d in desired.items()
               if uid not in self.data["items"] and uid not in self.data["dismissed"] and uid not in self.data["handled"]]
        new_status = [(uid, s) for uid, s in statuses.items() if uid not in self.data["items"]]
        batch = []
        for uid, s in new_status:
            batch.append({"name": s[3], "body": s[4], "alert_in": None})
        for uid, d in new:
            if d.get("header"):
                batch.append(dict(d["header"], alert_in=self.alert_in))
            for i, o in enumerate(d["options"]):
                batch.append({"name": o["name"], "body": o["body"], "alert_in": None})
        ids = iter(self.rem.add(batch))
        for uid, s in new_status:
            self.data["items"][uid] = {"key": "s", "loop": s[0], "project": s[1], "run": s[2], "header": next(ids),
                                       "summary": s[3], "updated": now, "options": [], "check": {"kind": "info"},
                                       "created": now, "status": "open"}
        for uid, d in new:
            header = next(ids) if d.get("header") else None
            options = [{"rid": next(ids), "name": o["name"], "action": o["action"]} for o in d["options"]]
            self.data["items"][uid] = {"key": d["key"], "loop": d["loop"], "project": d["project"], "run": d["run"],
                                       "header": header, "options": options, "check": d["check"],
                                       "created": now, "status": "open"}
            if header:
                self.log(d["project"], "sent", d["key"])

        changes = []
        for uid, s in statuses.items():
            it = self.data["items"].get(uid)
            if not it:
                continue
            if it.pop("refresh", False):
                changes.append({"id": it["header"], "name": s[3], "body": s[4], "done": False})
                it["summary"], it["updated"] = s[3], now
            elif it.get("summary") != s[3] and now - it.get("updated", 0) >= STATUS_MIN_SEC:
                changes.append({"id": it["header"], "name": s[3], "body": s[4]})
                it["summary"], it["updated"] = s[3], now
        self.rem.update(changes)

    def goodbye(self) -> None:
        """Say on the phone that the remote is off; the items stay, and ticks wait for its next start."""
        changes = []
        for it in self.data["items"].values():
            if it["key"] == "s":
                changes.append({"id": it["header"], "name": f"{it['project']}: the phone remote is off"})
                it["summary"], it["updated"] = None, 0
        try:
            self.rem.update(changes)
        except PhoneError:
            pass
        self.save()


# ── one copy at a time, and the app's on/off switch ───────────────────────────────────────────────────────────────
# A running remote holds an flock on phone.lock and writes {pid, list, started, ready} into it. Whether the lock is held
# is the truth about "on" (no stale pid files); the pid in it is what switching it off in the app signals.

_CHILDREN = []                  # remotes this process started (the app), so they get reaped
_LAST = {"error": ""}           # why the last one this process started stopped on its own, for the app to show


def lock_file() -> Path:
    return state_dir() / "phone.lock"


def run_out_file() -> Path:
    return state_dir() / "phone-run.out"


def _open_lock():
    return os.fdopen(os.open(str(lock_file()), os.O_RDWR | os.O_CREAT, 0o600), "r+")


def write_lock(f, info: dict) -> None:
    f.seek(0)
    f.truncate()
    f.write(json.dumps(info))
    f.flush()


def take_lock(list_name: str, tries: int = 40):
    """Hold the lock that lets one phone remote run at a time. Returns the open lock file (keep it open while running),
    or None when another copy holds it. Retries briefly, since remote_status() takes the lock for an instant."""
    f = _open_lock()
    for i in range(tries):
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError:
            if i == tries - 1:
                f.close()
                return None
            time.sleep(0.05)
    write_lock(f, {"pid": os.getpid(), "list": list_name, "started": time.time(), "ready": False})
    return f


def _reap() -> None:
    for p in list(_CHILDREN):
        code = p.poll()
        if code is None:
            continue
        _CHILDREN.remove(p)
        if code not in (0, 130, 143, -signal.SIGTERM, -signal.SIGINT):
            _LAST["error"] = _last_lines() or "The phone remote stopped on its own."


def _last_lines(n: int = 3) -> str:
    try:
        text = run_out_file().read_text(errors="replace")
    except OSError:
        return ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " ".join(lines[-n:])


def remote_status() -> dict:
    """Is a phone remote running? {"state": "off" | "starting" | "on", "pid", "list", "error", "supported"}"""
    _reap()
    out = {"state": "off", "pid": None, "list": str(getattr(cfg, "PHONE_LIST", "Sloop") or "Sloop"),
           "error": _LAST["error"], "supported": sys.platform == "darwin"}
    if not lock_file().exists():
        return out
    try:
        f = _open_lock()
    except OSError:
        return out
    with f:
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            held = True
        else:
            held = False
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        if not held:
            return out
        try:
            info = json.loads(f.read() or "{}")
        except ValueError:
            info = {}               # caught mid-write; the caller asks again
    pid = info.get("pid")
    out.update(state="on" if info.get("ready") else "starting", pid=pid if isinstance(pid, int) else None,
               list=str(info.get("list") or out["list"]), error="")
    return out


def start_remote(argv=None, env=None, wait: float = START_WAIT_SEC) -> dict:
    """Switching it on in the app: start `herdr_loop.py phone` on its own (it outlives the app, like a loop does) and wait for
    it to say it's on. Adds "ok" and "msg" to remote_status()."""
    st = remote_status()
    if st["state"] != "off":
        return dict(st, ok=True, msg="")
    _LAST["error"] = ""
    argv = argv or [sys.executable, "-u", str(ROOT / "herdr_loop.py"), "phone"]
    with os.fdopen(os.open(str(run_out_file()), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as out:
        proc = subprocess.Popen(argv, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True, env=env)
    _CHILDREN.append(proc)
    end = time.time() + wait
    while time.time() < end:
        if proc.poll() is not None:
            _reap()
            st = remote_status()
            return dict(st, ok=st["state"] != "off",
                        msg="" if st["state"] != "off" else (_LAST["error"] or _last_lines() or
                                                             "The phone remote stopped right after it started."))
        st = remote_status()
        if st["state"] == "on":
            return dict(st, ok=True, msg="")
        time.sleep(0.2)
    return dict(remote_status(), ok=True, msg="It's still starting. If macOS asks to let Sloop control Reminders, "
                                                "allow it.")


def stop_remote(wait: float = 15.0) -> dict:
    """Switching it off in the app: ask the running remote to stop (as Ctrl-C would) and wait for it."""
    st = remote_status()
    for _ in range(5):              # the pid can be missing for an instant while the remote rewrites its lock file
        if st["state"] == "off" or st["pid"]:
            break
        time.sleep(0.1)
        st = remote_status()
    if st["state"] == "off":
        return dict(st, ok=True, msg="")
    pid = st["pid"]
    if not pid or pid <= 1 or pid == os.getpid():
        return dict(st, ok=False, msg="Couldn't tell which process is the phone remote. Try again in a moment.")
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    except OSError as e:
        return dict(st, ok=False, msg=f"Couldn't stop it: {e.strerror}.")
    end = time.time() + wait
    while time.time() < end:
        st = remote_status()
        if st["state"] == "off":
            return dict(st, ok=True, msg="")
        time.sleep(0.2)
    return dict(st, ok=False, msg="It hasn't stopped yet; it may be waiting on Reminders. Try again in a minute.")


# ── commands ───────────────────────────────────────────────────────────────────────────────────────────────────────

def keep_awake():
    """While this process runs, keep the Mac from sleeping when it's idle (macOS `caffeinate -i -w <this pid>`, which
    ends by itself when this process does). Returns the caffeinate process, or None (turned off, or not a Mac)."""
    if not getattr(cfg, "PHONE_CAFFEINATE", True):
        return None
    exe = shutil.which("caffeinate")
    if not exe:
        return None
    try:
        return subprocess.Popen([exe, "-i", "-w", str(os.getpid())], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None


def _stop_on_term(signum, frame):
    raise KeyboardInterrupt


def cmd_run(list_name: str) -> int:
    lock = take_lock(list_name)
    if lock is None:
        pid = remote_status()["pid"]
        print("The phone remote is already running" + (f" (process {pid})" if pid else "")
              + ". Only one runs at a time.")
        return 1
    try:
        return _run(list_name, lock)
    finally:
        lock.close()


def _run(list_name: str, lock) -> int:
    rem = Reminders(list_name)
    remote = PhoneRemote(rem)
    poll = max(5, int(getattr(cfg, "PHONE_POLL_SEC", 15)))
    try:
        remote.startup()
    except PhoneError as e:
        print(e)
        return 1
    try:
        signal.signal(signal.SIGTERM, _stop_on_term)    # `kill` (and the app's switch) stop it as Ctrl-C does
    except ValueError:
        pass
    info = json.loads(lock_file().read_text() or "{}")
    write_lock(lock, dict(info, pid=os.getpid(), list=list_name, ready=True))
    awake = keep_awake()
    loops = live_loops()
    print(f"The phone remote is on, using the Reminders list “{list_name}”."
          + (f" Watching: {', '.join(Path(lp['repo']).name for lp in loops)}." if loops else
             " No loop is running yet; it picks them up when they start."))
    if awake:
        print("It keeps the Mac awake while it runs (the display can still sleep; PHONE_CAFFEINATE = False turns "
              "this off).")
    print("Leave this running while you're away. Ctrl-C stops it.")
    problem = ""
    try:
        while True:
            try:
                remote.step()
                if problem:
                    print("Reminders is answering again.")
                problem = ""
            except PhoneError as e:
                if str(e) != problem:
                    print(e)
                problem = str(e)
            time.sleep(poll)
    except KeyboardInterrupt:
        remote.goodbye()
        print("\nThe phone remote is off. Ticks made now wait until it starts again.")
        return 0
    finally:
        if awake:
            awake.terminate()


def cmd_setup(list_name: str) -> int:
    rem = Reminders(list_name)
    print("Checking that Sloop can use Reminders. If macOS asks, allow it.")
    try:
        rem.ensure()
        rid = rem.add([{"name": "Sloop phone test: tick me on your phone",
                        "body": "This checks how long a tick takes to reach your Mac.", "alert_in": 30}])[0]
    except PhoneError as e:
        print(e)
        return 1
    start = time.time()
    print(f"Made a test reminder in the list “{list_name}”. It alerts in about 30 seconds.\n"
          "Tick it on your phone; this waits up to 10 minutes. Ctrl-C stops waiting.")
    try:
        while time.time() - start < 600:
            time.sleep(3)
            r = next((x for x in rem.read() if x["id"] == rid), None)
            if r is None:
                print("The test reminder was deleted, so there's nothing to time.")
                return 1
            if r["done"]:
                print(f"Got your tick {int(time.time() - start)} seconds after the reminder was made. "
                      "The phone remote is ready: run `python3 herdr_loop.py phone` when you leave.")
                return 0
        print("No tick arrived within 10 minutes. Check that the iPhone is signed in to the same iCloud account as "
              "this Mac, that Reminders is turned on in iCloud on both, and that the list isn't under On My Mac.")
        return 1
    except KeyboardInterrupt:
        return 1
    finally:
        try:
            rem.delete([rid])
        except PhoneError:
            pass


def cmd_clear(list_name: str) -> int:
    if remote_status()["state"] != "off":
        print("The phone remote is running. Turn it off first (in Sloop's Settings, or Ctrl-C where it runs).")
        return 1
    rem = Reminders(list_name)
    try:
        mine = [r["id"] for r in rem.read() if MARK in (r.get("body") or "")]
        rem.delete(mine)
    except ListGone:
        print(f"There's no Reminders list “{list_name}”, so there's nothing to clear.")
        return 0
    except PhoneError as e:
        print(e)
        return 1
    try:
        data_file().unlink()
    except OSError:
        pass
    print(f"Removed {len(mine)} reminder{'' if len(mine) == 1 else 's'} the phone remote made in “{list_name}”.")
    return 0


def main(argv: list) -> int:
    argv = list(argv)
    list_name = str(getattr(cfg, "PHONE_LIST", "Sloop") or "Sloop")
    if "--list" in argv:
        i = argv.index("--list")
        if i + 1 >= len(argv):
            print(PHONE_DOC)
            return 2
        list_name = argv[i + 1]
        del argv[i:i + 2]
    sub = argv[0] if argv else "run"
    if sub in ("-h", "--help", "help"):
        print(PHONE_DOC)
        return 0
    if sub == "run":
        return cmd_run(list_name)
    if sub == "setup":
        return cmd_setup(list_name)
    if sub == "clear":
        return cmd_clear(list_name)
    print(f"unknown phone command '{sub}'\n{PHONE_DOC}")
    return 2
