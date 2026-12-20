#!/usr/bin/env python3
"""Tests for the phone remote (sloop/phone.py), with a stand-in for Reminders and stand-in loops on real Unix sockets.

    python3 dev/test_phone.py [--keep]

Everything happens in a temporary state folder, so it never touches your loops or your Reminders. --keep leaves the
folder behind for a look.
"""
import argparse
import json
import os
import re
import shutil
import socket
import socketserver
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FAILS = []
TMP = tempfile.mkdtemp(prefix="sph", dir="/tmp" if os.path.isdir("/tmp") else None)   # short, for socket paths
os.environ["XDG_STATE_HOME"] = os.path.join(TMP, "st")
os.environ["XDG_CONFIG_HOME"] = os.path.join(TMP, "cfg")
sys.path.insert(0, str(REPO))

from sloop import config as cfg  # noqa: E402
from sloop import phone  # noqa: E402
from sloop.slides_feed import parse_question_options  # noqa: E402

cfg.PHONE_ALERT_DELAY_SEC = 30
cfg.PHONE_ACTION_HOURS = 12
cfg.PHONE_SHOW_TERMINAL = False


def check(cond, what):
    print(("  ok    " if cond else "  FAIL  ") + what, flush=True)
    if not cond:
        FAILS.append(what)


QUESTION = """## The crux
The new baseline is weaker than the old one, so the comparison may be unfair.

## Options
### Option A: Keep the old baseline
Fast, but the comparison stays lopsided.
### Option B: Retune the baseline (recommended)
Slower, but the comparison is fair.
"""


class FakeReminders:
    """The same methods as phone.Reminders, in memory. Insertion order stands for the list's order."""

    def __init__(self, name="Sloop test"):
        self.list = name
        self.list_id = ""
        self.current = ""          # the list that exists, by id ("" = none yet)
        self.gone = False          # set by a test: the list was deleted on the phone
        self.made = 0
        self.items = {}
        self.n = 0

    def ensure(self):
        if self.gone or not self.current:
            self.made += 1
            self.current, self.gone, self.items = f"L{self.made}", False, {}
            self.list_id = self.current
            return True
        self.list_id = self.current
        return False

    def _here(self):
        if self.gone:
            self.list_id = ""
            raise phone.ListGone("the list is gone")

    def read(self):
        self._here()
        return [{"id": i, "name": r["name"], "body": r["body"], "done": r["done"]} for i, r in self.items.items()]

    def add(self, items):
        self._here()
        ids = []
        for it in items:
            self.n += 1
            rid = f"x-apple-reminder://T{self.n}"
            self.items[rid] = {"name": it["name"], "body": it.get("body") or "", "done": False,
                               "alert": it.get("alert_in")}
            ids.append(rid)
        return ids

    def update(self, items):
        self._here()
        for it in items:
            r = self.items.get(it["id"])
            if r is None:
                continue
            for k, field in (("name", "name"), ("body", "body"), ("done", "done")):
                if k in it:
                    r[field] = it[k]

    def delete(self, ids):
        self._here()
        for i in ids:
            self.items.pop(i, None)

    # for the tests
    def named(self, prefix):
        return [(i, r) for i, r in self.items.items() if r["name"].startswith(prefix)]

    def tick(self, prefix):
        found = self.named(prefix)
        assert found, f"no reminder starting {prefix!r}: {[r['name'] for r in self.items.values()]}"
        self.items[found[0][0]]["done"] = True


def base_state():
    return {"run": "r1", "phase": "steps", "paused": False, "stopping": False,
            "teams": [{"id": "t1", "workstream": "probes", "plain": "Sparse probes", "wait": None, "error": None,
                       "agents": {"coder": ["working", 12], "bugs": ["idle", 0], "science": ["idle", 0]}}],
            "requests": [], "blocked": [], "review_errors": [], "record": {"proposals": []},
            "orders_view": {"fired": []}, "agents_info": [{"label": "t1-coder", "name": "proj-t1-coder"}]}


def question(qid="q3", text=QUESTION):
    return {"id": qid, "agent": "t1-coder", "question": text, "plain_question": None,
            "parsed": parse_question_options(text)}


class FakeLoop:
    """A loop's control socket: answers state/status, records every other command (with `via`), and changes its
    state the way the real loop would."""

    def __init__(self, name, key):
        self.repo = f"/projects/{name}"
        self.state = base_state()
        self.got = []
        self.lock = threading.Lock()
        self.sock = os.path.join(TMP, key + ".s")
        fl = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                req = json.loads(self.rfile.readline() or b"{}")
                for r in fl.answer(req):
                    self.wfile.write((json.dumps(r) + "\n").encode())

        class S(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self.server = S(self.sock, H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.reg = phone.state_dir() / f"{key}.json"
        self.reg.write_text(json.dumps({"repo": self.repo, "pid": os.getpid(), "sock": self.sock}))

    def answer(self, req):
        cmd, args = req.get("cmd"), list(req.get("args", []))
        with self.lock:
            if cmd in ("state", "status"):
                return [{"ok": True, "msg": "", cmd: json.loads(json.dumps(self.state))}]
            self.got.append((cmd, args, req.get("via")))
            st = self.state
            if cmd == "say":
                m = re.match(r"^#?(q\d+)[:\s]+(.*)$", " ".join(args), re.S)
                if not m or not any(q["id"] == m.group(1) for q in st["requests"]):
                    return [{"ok": False, "msg": "no such question"}]
                st["requests"] = [q for q in st["requests"] if q["id"] != m.group(1)]
                return [{"ok": True, "msg": f"Sent to {m.group(1)}."}]
            if cmd == "respawn":
                st["blocked"] = [b for b in st["blocked"] if b != args[0]]
            elif cmd.startswith("review_"):
                st["review_errors"] = [e for e in st["review_errors"] if e["id"] != args[0]]
            elif cmd in ("approve", "reject"):
                st["record"]["proposals"] = [p for p in st["record"]["proposals"] if p["id"] != args[0]]
            elif cmd == "pause":
                st["paused"] = True
            elif cmd == "resume":
                st["paused"] = False
            return [{"ok": True, "msg": "OK."}]

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        if self.reg.exists():
            self.reg.unlink()


def fresh():
    """A clean slate: no saved items, no loops left from an earlier test."""
    for f in phone.state_dir().glob("*.json"):
        f.unlink()
    return FakeReminders()


def remote_for(rem):
    r = phone.PhoneRemote(rem, inline=True, out=lambda *a: None)
    r.startup()
    return r


def commands(loop):
    return [(c, a) for c, a, v in loop.got]


# ── tests ──────────────────────────────────────────────────────────────────────────────────────────────────────────

def test_question():
    print("A question becomes a reminder with its options; ticking one answers it")
    rem = fresh()
    loop = FakeLoop("demo", "aaa111")
    loop.state["requests"] = [question()]
    remote = remote_for(rem)
    remote.step()
    head = rem.named("Team 1's coder asks a question (demo)")
    check(len(head) == 1, "the question's reminder is there, named for the agent and the project")
    check(head and head[0][1]["alert"] == 30, "it alerts (30 seconds after it's made)")
    check(head and "unfair" in head[0][1]["body"] and phone.MARK in head[0][1]["body"],
          "its notes hold the question and Sloop's mark")
    a, b = rem.named("Answer A:"), rem.named("Answer B:")
    check(len(a) == 1 and len(b) == 1, "each option has its own reminder")
    check(b and b[0][1]["name"].endswith("(recommended)"), "the recommended option says so")
    check(b and "fair" in b[0][1]["body"], "an option's notes hold its details")
    check(a and a[0][1]["alert"] is None, "options don't alert, only the question does")
    check(len(rem.named("demo: running")) == 1, "a status reminder says the run is going")
    check(len(rem.named("Pause the run in demo")) == 1, "a reminder to pause the run is there")
    rem.tick("Answer B:")
    remote.step()
    sent = [x for x in loop.got if x[0] == "say"]
    check(len(sent) == 1 and sent[0][1][0].startswith("#q3 Option B: Retune the baseline"),
          "the loop got the answer, worded like the app's option card")
    check(sent and sent[0][2] == "phone", "the loop was told it came from the phone")
    done = rem.named("Done: answered with Option B")
    check(len(done) == 1 and done[0][1]["done"], "the question's reminder now says it's done, and is ticked")
    check(not rem.named("Answer A:") and not rem.named("Answer B:"), "the option reminders are gone")
    remote.step()
    check(not rem.named("Team 1's coder asks a question"), "it isn't made again once the loop has the answer")
    loop.stop()


def test_stale_and_two_ticks():
    print("A tick on something already dealt with, or two ticks at once, sends nothing")
    rem = fresh()
    loop = FakeLoop("proj", "bbb222")
    loop.state["requests"] = [question("q4")]
    remote = remote_for(rem)
    remote.step()
    loop.state["requests"] = []                         # answered at the Mac before the tick arrived
    rem.tick("Answer A:")
    remote.step()
    check(not [x for x in loop.got if x[0] == "say"], "nothing was sent for an answered question")
    check(len(rem.named("Not done: This question was already answered or withdrawn.")) == 1,
          "a reminder says why nothing was done")
    loop.state["requests"] = [question("q5")]
    remote.step()
    rem.tick("Answer A:")
    rem.tick("Answer B:")
    remote.step()
    check(not [x for x in loop.got if x[0] == "say"], "nothing was sent when two answers were ticked")
    check(len(rem.named("Not done: more than one was ticked")) == 1, "a reminder says to tick just one")
    remote.step()
    check(len(rem.named("Answer A:")) == 1, "the question comes back so you can tick one")
    loop.stop()


def test_blocked():
    print("A stuck agent can be restarted or the run paused, never approved")
    rem = fresh()
    loop = FakeLoop("proj", "ccc333")
    loop.state["blocked"] = ["t1-bugs"]
    remote = remote_for(rem)
    remote.step()
    check(len(rem.named("Team 1's bug reviewer is stuck (proj)")) == 1, "the stuck agent's reminder is there")
    names = [r["name"] for r in rem.items.values()]
    check("Restart Team 1's bug reviewer" in names, "it offers a restart")
    check(not any("pprove" in n for n in names), "it offers no approval")
    rem.tick("Restart Team 1's bug reviewer")
    remote.step()
    check(("respawn", ["t1-bugs"]) in commands(loop), "the loop got respawn for that agent")
    check(len(rem.named("Done: restarted Team 1's bug reviewer")) == 1, "the reminder says it's done")
    loop.state["blocked"] = ["t1-science"]
    remote.step()
    loop.state["blocked"] = []
    rem.tick("Restart Team 1's science reviewer")
    remote.step()
    check(("respawn", ["t1-science"]) not in commands(loop), "no restart for an agent that isn't stuck anymore")
    check(len(rem.named("Not done: Team 1's science reviewer isn't stuck anymore.")) == 1, "and it says why")
    loop.stop()


def test_review_and_pause():
    print("Review outages and pausing map to their own commands")
    rem = fresh()
    loop = FakeLoop("proj", "ddd444")
    loop.state["review_errors"] = [{"id": "re1", "agent": "t1-science", "scope": "step", "fast_crash": True}]
    remote = remote_for(rem)
    remote.step()
    check(len(rem.named("A review didn't finish (proj)")) == 1, "the review outage has a reminder")
    check(any("usage limit" in r["body"] for _, r in rem.named("A review didn't finish")),
          "it mentions a likely sign-in or usage limit when the reviewer quit at once")
    rem.tick("Go ahead with only one review")
    remote.step()
    check(("review_skip", ["re1"]) in commands(loop), "going ahead with one review sends review_skip")
    rem.tick("Pause the run in proj")
    remote.step()
    check(("pause", []) in commands(loop), "the pause reminder pauses the run")
    remote.step()
    check(len(rem.named("Resume the run in proj")) == 1, "then a resume reminder takes its place")
    check(not rem.named("Pause the run in proj"), "and the pause reminder is gone")
    rem.tick("Resume the run in proj")
    remote.step()
    check(("resume", []) in commands(loop), "the resume reminder resumes the run")
    loop.stop()


def proposal(pid="mp2"):
    return {"id": pid, "checkpoint": 4, "why": "Milestone 2 turned out to be two problems.", "plain_why": "",
            "changes": [{"id": "M2", "change": "changed", "title": "Find the agreement circuit",
                         "fields": ["done_when"]},
                        {"id": "M5", "change": "added", "title": "Test it on new verbs", "fields": []}]}


def test_proposal():
    print("A milestone proposal can be approved or rejected from the phone")
    rem = fresh()
    loop = FakeLoop("proj", "mmm999")
    loop.state["record"]["proposals"] = [proposal("mp2")]
    remote = remote_for(rem)
    remote.step()
    head = rem.named("The planner proposes changing the milestones (proj)")
    hbody = head[0][1]["body"] if head else ""
    check(len(head) == 1 and head[0][1]["alert"] == 30, "the proposal has a reminder that alerts")
    check("two problems" in hbody and "- Changed: M2 Find the agreement circuit (done when)" in hbody
          and "- New: M5 Test it on new verbs" in hbody, f"its notes say why and what changes ({hbody[:200]!r})")
    check(len(rem.named("Approve the new milestones")) == 1 and len(rem.named("Reject the proposal")) == 1,
          "Approve and Reject are reminders under it")
    rem.tick("Approve the new milestones")
    remote.step()
    sent = [x for x in loop.got if x[0] == "approve"]
    check(sent == [("approve", ["mp2"], "phone")], f"approving sends approve for that proposal, from the phone ({sent})")
    check(len(rem.named("Done: approved the new milestones")) == 1 and not rem.named("Reject the proposal"),
          "its reminder now says it's approved, and Reject is gone")
    loop.state["record"]["proposals"] = [proposal("mp3")]
    remote.step()
    rem.tick("Reject the proposal")
    loop.state["record"]["proposals"] = []          # decided on the Mac before the phone's tick was read
    remote.step()
    check(not [x for x in loop.got if x[0] == "reject"], "a proposal decided on the Mac isn't rejected again")
    check(len(rem.named("Not done: That milestone proposal was already decided")) == 1, "a reminder says why")
    loop.state["record"]["proposals"] = [proposal("mp4")]
    remote.step()
    rem.tick("Reject the proposal")
    remote.step()
    check(("reject", ["mp4"]) in commands(loop) and len(rem.named("Done: rejected the milestone proposal")) == 1,
          "rejecting sends reject for that proposal, with nothing typed")
    loop.stop()


def test_clear_and_ignore():
    print("Clearing an item, your own reminders, and things dealt with on the Mac")
    rem = fresh()
    loop = FakeLoop("proj", "eee555")
    loop.state["record"]["proposals"] = [{"id": "mp1", "why": "Milestone 2 is done early.", "plain_why": ""}]
    loop.state["requests"] = [question("q6")]
    remote = remote_for(rem)
    remote.step()
    rem.add([{"name": "Buy milk", "body": ""}])
    rem.tick("Buy milk")
    rem.tick("The planner proposes changing the milestones")
    before = list(loop.got)
    remote.step()
    remote.step()
    check(loop.got == before, "ticking an item itself, or your own reminder, sends nothing")
    check(not rem.named("The planner proposes"), "the cleared item is gone")
    check(len(rem.named("Buy milk")) == 1, "your own reminder is left alone")
    loop.state["requests"] = []
    remote.step()
    check(not rem.named("Team 1's coder asks a question") and not rem.named("Answer A:"),
          "a question answered on the Mac is removed from the phone")
    check(not rem.named("Not done"), "without a 'not done' reminder")
    loop.stop()


def test_restart_and_age():
    print("Ticks made while the remote was off still count; old ones don't")
    rem = fresh()
    loop = FakeLoop("proj", "fff666")
    loop.state["requests"] = [question("q7")]
    remote = remote_for(rem)
    remote.step()
    remote.goodbye()
    check(len(rem.named("proj: the phone remote is off")) == 1, "stopping says so on the phone")
    rem.tick("Answer A:")
    again = remote_for(rem)
    again.step()
    check(any(c == "say" and a[0].startswith("#q7 Option A") for c, a in commands(loop)),
          "a new remote acts on the tick made while it was off")
    check(rem.named("proj: running"), "the status reminder is current again")
    loop.state["requests"] = [question("q8")]
    again.step()
    again.max_age = -1
    rem.tick("Answer A:")
    again.step()
    check(not any(a[0].startswith("#q8") for c, a in commands(loop) if c == "say"), "a tick on an old reminder does nothing")
    check(rem.named("Not done: It was sent too long ago"), "and says so")
    mode = stat.S_IMODE(os.stat(phone.data_file()).st_mode)
    check(mode == 0o600, f"the remote's file is private (mode {oct(mode)})")
    check(stat.S_IMODE(os.stat(phone.log_file()).st_mode) == 0o600, "so is its log")
    loop.stop()


def test_listening_and_loops():
    print("No listening sockets; several loops; a loop that goes away")
    rem = fresh()
    one, two = FakeLoop("alpha", "ggg777"), FakeLoop("beta", "hhh888")
    remote = remote_for(rem)
    orig_bind, orig_listen = socket.socket.bind, socket.socket.listen

    def refuse(*a, **k):
        raise AssertionError("the phone remote tried to listen")
    socket.socket.bind, socket.socket.listen = refuse, refuse
    try:
        remote.step()
        listened = False
    except AssertionError:
        listened = True
    finally:
        socket.socket.bind, socket.socket.listen = orig_bind, orig_listen
    check(not listened, "a pass of the remote never binds or listens on a socket")
    check(rem.named("alpha: running") and rem.named("beta: running"), "each loop gets its own status reminder")
    two.stop()
    remote.step()
    gone = rem.named("The loop in beta isn't running anymore")
    check(len(gone) == 1 and gone[0][1]["alert"] == 30, "a loop that went away gets an alerting reminder")
    check(not rem.named("beta: running") and not rem.named("Pause the run in beta"), "and its reminders are removed")
    check(rem.named("alpha: running"), "the other loop's stay")
    one.stop()


def test_worker_thread():
    print("In normal use a worker thread runs the actions")
    import time
    rem = fresh()
    loop = FakeLoop("proj", "iii999")
    loop.state["blocked"] = ["t1-coder"]
    remote = phone.PhoneRemote(rem, inline=False, out=lambda *a: None)
    remote.startup()
    remote.step()
    rem.tick("Restart Team 1's coder")
    remote.step()
    check(rem.named("Working on it: Restart Team 1's coder"), "the ticked reminder says it's being worked on")
    for _ in range(50):
        if ("respawn", ["t1-coder"]) in commands(loop):
            break
        time.sleep(0.1)
    time.sleep(0.2)
    remote.step()
    check(("respawn", ["t1-coder"]) in commands(loop), "the worker sent the restart")
    check(rem.named("Done: restarted Team 1's coder"), "the next pass shows it's done")
    loop.stop()


def test_loop_logs_phone():
    print("The loop's own log marks commands that came from the phone")
    from sloop import loop as loopmod

    class Dummy:
        pass
    d = Dummy()
    d.repo, d.server, d.sock_ino, d.events = Path(TMP) / "repo", None, None, []
    d.ev = d.events.append
    d.handle = lambda cmd, args: iter([{"ok": True, "msg": "fine", "state": {}}])
    loopmod.Loop.start_server(d)
    try:
        sock = str(loopmod.sock_path(d.repo))
        phone.ask_loop(sock, "state", [])
        phone.ask_loop(sock, "respawn", ["t1-bugs"])
    finally:
        loopmod.Loop.stop_server(d)
    check(d.events == ["from your phone: respawn t1-bugs"], f"one log line, for the command only: {d.events}")


def test_list_identity():
    print("The list is found by its id, and a deleted list is made again")
    seen = []

    def runner(payload):
        req = json.loads(payload)
        seen.append(req)
        if req["op"] == "ensure":
            return json.dumps({"ok": True, "id": "LIST-1", "made": True})
        if req.get("list_id") == "GONE":
            return json.dumps({"ok": False, "missing_list": True})
        return json.dumps({"ok": True, "items": []})
    r = phone.Reminders("Sloop", runner=runner)
    check(r.ensure() is True and r.list_id == "LIST-1", "ensure makes the list and keeps its id")
    r.read()
    check(seen[-1].get("list_id") == "LIST-1", "later calls find the list by that id, not by its name")
    r.list_id = "GONE"
    try:
        r.read()
        gone = False
    except phone.ListGone:
        gone = True
    check(gone and r.list_id == "", "a missing list is reported, and its id forgotten")
    check("whose({name: req.list})" in phone.JXA_LIB and phone.JXA_LIB.count("app.List(") == 1,
          "the script makes a list in one place only")
    check(phone.JXA_LIB.index("app.List(") > phone.JXA_LIB.index("if (req.op === 'ensure')"),
          "and only when asked to ensure it")

    rem = fresh()
    loop = FakeLoop("proj", "jjj000")
    loop.state["requests"] = [question("q11")]
    remote = remote_for(rem)
    remote.step()
    first = rem.list_id
    saved = json.loads(phone.data_file().read_text()).get("list_id")
    check(first and saved == first, "the remote remembers which list it uses")
    other = FakeReminders()
    phone.PhoneRemote(other, inline=True, out=lambda *a: None)
    check(other.list_id == first, "a new start goes back to the same list")
    rem.gone = True
    try:
        remote.step()
        raised = False
    except phone.PhoneError:
        raised = True
    check(raised, "a deleted list stops the pass instead of treating every reminder as cleared")
    remote.step()
    check(rem.list_id and rem.list_id != first, "the next pass makes the list again")
    check(len(rem.named("Team 1's coder asks a question (proj)")) == 1, "and puts what still needs you back in it")
    loop.stop()


def test_keep_awake():
    print("It keeps the Mac awake while it runs, unless turned off")
    started = []

    class FakePopen:
        def __init__(self, argv, **kw):
            started.append(argv)
    orig_popen, orig_which = phone.subprocess.Popen, phone.shutil.which
    phone.subprocess.Popen, phone.shutil.which = FakePopen, lambda name: "/usr/bin/caffeinate"
    try:
        cfg.PHONE_CAFFEINATE = True
        on = phone.keep_awake()
        cfg.PHONE_CAFFEINATE = False
        off = phone.keep_awake()
    finally:
        phone.subprocess.Popen, phone.shutil.which = orig_popen, orig_which
        cfg.PHONE_CAFFEINATE = True
    check(on is not None and started[:1] == [["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())]],
          "it holds caffeinate for exactly as long as it runs")
    check(off is None and len(started) == 1, "PHONE_CAFFEINATE = False turns that off")


HOLDER = """
import os, signal, sys, time
sys.path.insert(0, sys.argv[1])
from sloop import phone
f = phone.take_lock("Test")
if f is None:
    print("someone else has it"); sys.exit(1)
if sys.argv[2] == "ready":
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    phone.write_lock(f, {"pid": os.getpid(), "list": "Test", "ready": True})
time.sleep(120)
"""


def holder(mode="ready"):
    return [sys.executable, "-c", HOLDER, str(REPO), mode]


def test_switch():
    print("The app's On/Off switch, and only one remote at a time")
    st = phone.remote_status()
    check(st["state"] == "off" and st["pid"] is None, "off before anything starts")
    r = phone.start_remote(argv=holder(), wait=10)
    check(r["ok"] and r["state"] == "on" and r["list"] == "Test" and r["pid"] and r["pid"] != os.getpid(),
          "On starts a remote on its own and waits until it says it's on")
    first = r["pid"]
    check(oct(os.stat(phone.lock_file()).st_mode & 0o777) == "0o600", "the lock file is private")
    check(phone.take_lock("X", tries=3) is None, "a second copy can't take the lock")
    check(phone.cmd_run("X") == 1, "so `phone` refuses to run a second copy")
    check(phone.cmd_clear("X") == 1, "and `phone clear` won't run under a live remote")
    again = phone.start_remote(argv=holder(), wait=10)
    check(again["ok"] and again["pid"] == first and len(phone._CHILDREN) == 1, "On while it's on starts nothing new")
    r = phone.stop_remote(wait=10)
    check(r["ok"] and r["state"] == "off", "Off stops it and waits until it's gone")
    check(not phone._CHILDREN and phone.remote_status()["error"] == "",
          "it's reaped, and a stop you asked for isn't an error")
    f = phone.take_lock("X", tries=3)
    check(f is not None, "the lock is free again")
    f.close()

    bad = [sys.executable, "-c", "print('Sloop isn\\'t allowed to use Reminders.'); raise SystemExit(1)"]
    r = phone.start_remote(argv=bad, wait=10)
    check(not r["ok"] and r["state"] == "off" and "allowed to use Reminders" in r["msg"],
          "a remote that stops at once says why")
    check("allowed to use Reminders" in phone.remote_status()["error"], "and the app still shows why when it asks later")

    r = phone.start_remote(argv=holder("slow"), wait=1)
    check(r["ok"] and r["state"] == "starting" and "still starting" in r["msg"] and r["pid"],
          "one that's slow to start (a macOS prompt, say) shows as starting")
    check(phone.remote_status()["error"] == "", "starting again clears the old reason")
    r = phone.stop_remote(wait=10)
    check(r["ok"] and r["state"] == "off", "Off works while it's still starting")


def test_run_holds_lock():
    print("`phone` holds the lock while it runs, says it's on after it starts, and Off stops it cleanly")
    seen = {}
    orig = (phone.Reminders, phone.time.sleep, phone.signal.getsignal(phone.signal.SIGTERM), cfg.PHONE_CAFFEINATE)

    def sleep(sec):
        seen["status"] = phone.remote_status()
        os.kill(os.getpid(), phone.signal.SIGTERM)      # what the Off button sends
        orig[1](0.2)
    phone.Reminders = lambda name: FakeReminders(name)
    phone.time.sleep, cfg.PHONE_CAFFEINATE = sleep, False
    try:
        code = phone.cmd_run("Run test")
    finally:
        phone.Reminders, phone.time.sleep, cfg.PHONE_CAFFEINATE = orig[0], orig[1], orig[3]
        phone.signal.signal(phone.signal.SIGTERM, orig[2])
    st = seen.get("status") or {}
    check(st.get("state") == "on" and st.get("pid") == os.getpid() and st.get("list") == "Run test",
          "while running it shows as on, with its own pid")
    check(code == 0 and phone.remote_status()["state"] == "off", "SIGTERM stops it like Ctrl-C, and the lock is let go")


def test_words_and_safety():
    print("Words, limits and the osascript call")
    items = phone.items_from_state("p", dict(base_state(), requests=[question("q9", "x " * 6000)]))
    head = next(v["header"] for k, v in items.items() if k.startswith("q:q9"))
    check(len(head["body"]) < 3000 and "the rest is in the app" in head["body"], "a long question is cut, and says so")
    check(not next(v for k, v in items.items() if k.startswith("q:q9"))["options"],
          "a question without set answers has no answer reminders")
    paused = phone.items_from_state("p", dict(base_state(), paused=True, blocked=["t1-coder"]))
    check("c:resume" in paused and "c:pause" not in paused, "a paused run offers resume, not pause")
    check(all(o["action"]["do"] != "pause" for o in paused["b:t1-coder"]["options"]),
          "and a stuck agent's reminder doesn't offer to pause it again")
    check(phone.items_from_state("p", dict(base_state(), blocked=["t1; rm -rf ~"])) .get("b:t1; rm -rf ~") is None,
          "an odd agent name is skipped")
    s = phone.scrub("api_key=abc123 sk-ABCDEFGHIJKLMNOP1234 ghp_abcdefghijklmnopqrstuvwxyz0123 plain words")
    check("abc123" not in s and "sk-ABCD" not in s and "ghp_" not in s and "plain words" in s,
          "terminal text has keys and tokens masked")
    for bad in ({"do": "answer", "qid": "q1; drop", "text": "x"}, {"do": "respawn", "label": "a b"}, {"do": "rollback"},
                {"do": "approve", "id": "mp1 now"}, {"do": "reject", "id": "../mp1"}):
        try:
            phone.command_for(bad)
            refused = False
        except ValueError:
            refused = True
        check(refused, f"no command for {bad}")

    seen = {}

    def fake_run(argv, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"ok": True, "ids": ["x1"]}), stderr="")
    orig_run, orig_which = phone.subprocess.run, phone.shutil.which
    phone.subprocess.run, phone.shutil.which = fake_run, lambda name: "/usr/bin/osascript"
    try:
        tricky = 'He said "hi" \'); Application("Finder").quit(); (\''
        phone.Reminders("Sloop").add([{"name": tricky, "body": "", "alert_in": None}])
    finally:
        phone.subprocess.run, phone.shutil.which = orig_run, orig_which
    argv = seen.get("argv") or []
    check(argv[:4] == ["osascript", "-l", "JavaScript", "-e"] and argv[4] == phone.JXA_LIB + phone.JXA_RUN,
          "osascript always runs the same fixed script")
    check(len(argv) == 6 and json.loads(argv[5])["items"][0]["name"] == tricky,
          "the reminder's text travels as data, never as code")
    check(phone.explain_osascript_error("execution error: Not authorized to send Apple events (-1743)")
          .startswith("Sloop isn't allowed to use Reminders"), "a missing permission is explained in plain words")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    try:
        for t in (test_question, test_stale_and_two_ticks, test_blocked, test_review_and_pause, test_proposal, test_clear_and_ignore,
                  test_restart_and_age, test_listening_and_loops, test_worker_thread, test_loop_logs_phone,
                  test_list_identity, test_keep_awake, test_switch, test_run_holds_lock, test_words_and_safety):
            t()
    finally:
        if a.keep:
            print(f"kept {TMP}")
        else:
            shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    for f in FAILS:
        print("  - " + f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
