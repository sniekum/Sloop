"""CLI entrypoint, startup wizard, v2 migration, client commands, and text panel."""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import os
import re
import shlex
import shutil
import socket
import sys
import time
import traceback
from pathlib import Path

from . import config as cfg
from .gitops import discover_goal_files, find_repo, git, is_git
from .loop import Loop
from .record import has_record, has_record_files, write_record
from .storage import cleanup_retired_teams, compress_uncompressed_runs
from .team_checkout import LOCK as CHECKOUT_LOCK
from .util import Paths, load_json, new_health, notify_os, read_text, rel, save_json, section, sock_path, state_dir, team_name

CLI_DOC = """\
herdr_loop.py (v4): an automated research loop on Herdr.

  PLANNER (agy, own herdr workspace): maintains the strategy, NOTEBOOK.md and assignments;
      decides when to split the work into parallel workstreams; is your point of contact.
  TEAMS, one per workstream (up to MAX_TEAMS), each in its own herdr workspace:
      CODER (agy) works one step at a time; BUG REVIEWER (Codex) and SCIENCE REVIEWER
      (Claude Code) review every step. Parallel teams work in their own git worktrees and
      are merged into your branch at every checkpoint.
  Every N steps (or earlier when something looks off) the reviewers assess progress and
  the planner re-plans.

The app (one window for everything: projects, starting and resuming runs, the dashboard, and live
terminals into every agent):   python3 herdr_loop.py app      (install_app.sh gives it an icon)

Or from a terminal:
    python3 herdr_loop.py run [--prompt "..."] [--yes] [--fresh]     start or resume in this repo
    <plain text>         answers a waiting question if there is one, otherwise goes to the planner
    @<agent> <text>      talk to one agent, e.g. @t2-coder why did you switch optimizers?
    /no-ask on|off    /checkin on|off
    /status /brief /pause /resume /stop [now] /checkpoint [reason] /orders /cancel O2
    /restart <agent> /respawn <agent> /wake <team> /rollback cNN /log /help
  From another terminal:  python3 herdr_loop.py say "..." | msg <agent> "..." | status | pause | ...
  Historical review:      python3 herdr_loop.py backfill --repo PATH [--model claude:opus@high | --apply]
  Check experiment links: python3 herdr_loop.py audit-results --repo PATH  (read-only)
  The text panel:         python3 herdr_loop.py panel
  Your phone, through Apple Reminders:   python3 herdr_loop.py phone   (phone setup | phone clear)
                                         (Mac only, with an iPhone on the same iCloud account)

Settings: herdr_loop_config.py next to herdr_loop.py overrides defaults (start from herdr_loop_config.example.py).
"""

HELP_TEXT = """Plain text: answers the waiting question if there is one, otherwise goes to the planner
            (e.g. "stop once the new model beats the baseline", "what is team 2 doing?")
#q3 <text>  answer a specific question        @<agent> <text>  talk to one agent (e.g. @t2-science ...)
/checkin on|off  pause at assignment handoffs or keep iterating within limits
/no-ask on|off  let agents resolve questions themselves within existing permissions
/status /brief /pause /resume /stop [now] /checkpoint [reason] /orders /cancel O2
/tell <agent|group> <msg> /note <text> /restart <agent> /respawn <agent> /wake [team] /rollback cNN --yes /log [n]
/review_retry re1  /review_respawn re1  /review_skip re1   resolve a failed review outage
Use convert-record from the shell to review earlier project commitments."""


def parse_input(line: str):
    line = line.strip()
    if line.startswith("/"):
        try:
            parts = shlex.split(line[1:])
        except ValueError:
            parts = line[1:].split()
        return (parts[0].lower() if parts else "help"), parts[1:]
    if line.startswith("@"):
        who, _, rest = line[1:].partition(" ")
        return "msg", [who, rest.strip()]
    if line.lower() in ("help", "?"):
        return "help", []
    return "say", [line]


def ask_yes(q: str, yes: bool, default: bool = True) -> bool:
    if yes:
        return default
    a = input(f"{q} [{'Y/n' if default else 'y/N'}] ").strip().lower()
    return default if not a else a.startswith("y")


def archive_previous(p: Paths) -> list:
    prior = []
    if not p.root.exists():
        return prior
    p.archive.mkdir(parents=True, exist_ok=True)
    legacy = [f for f in p.root.iterdir() if f.is_file() and re.fullmatch(r"(step|review)-\d+\.md", f.name)]
    if legacy:
        dest = p.archive / "legacy-v1"
        dest.mkdir(exist_ok=True)
        for f in legacy + [p.root / n for n in ("PROTOCOL.md", "STOP", "PAUSE") if (p.root / n).exists()]:
            shutil.move(str(f), str(dest / f.name))
        prior.append(rel(dest, p.repo))
    if p.state.exists():
        old_branch = None
        try:
            old_st = json.loads(p.state.read_text())
            old = old_st.get("run_id", "old")
            old_branch = old_st.get("branch")
        except json.JSONDecodeError:
            old = "old"
        # Clean merged retired team checkouts from the previous run before archiving
        try:
            cleanup_retired_teams(p.repo, active_teams=set(), main_branch=old_branch)
        except Exception as exc:
            print(f"Could not verify old team folders. Keeping them. {exc}", file=sys.stderr)
        teams_dir = p.root / "teams"
        if teams_dir.is_dir() and not teams_dir.is_symlink():
            for d in teams_dir.iterdir():
                if re.fullmatch(r"t[1-9]\d*", d.name):
                    print(f"Kept {d} from the previous run. Inspect it in Storage before reusing Team {d.name[1:]}.",
                          file=sys.stderr)
        dest = p.archive / f"run-{old}"
        dest.mkdir(exist_ok=True)
        keep = {"objective-conversion.json", "objective-reconciliation.json", "INSTRUCTIONS.md", "NOTES.md", "no-ask", "guards.json", "archive", "recall", "skills", "teams", "refactors", "feed.jsonl", "steering.jsonl", "slides", "storage.json", "storage-config.json",
                CHECKOUT_LOCK, "glossary.json", p.results.name if p.results.parent == p.root else ""}
        for f in list(p.root.iterdir()):
            if f.name not in keep:
                shutil.move(str(f), str(dest / f.name))
        try:
            compress_uncompressed_runs(p.repo)
        except Exception:
            pass
        prior.append(rel(dest, p.repo))
    for d in sorted(p.archive.glob("run-*")) + [p.archive / "legacy-v1"]:
        r = rel(d, p.repo)
        if d.exists() and r not in prior:
            prior.append(r)
    return prior


def base_state(run_id: str, repo: Path, prefix: str, branch, goals: list, prior: list, every: int) -> dict:
    return {
        "version": 3, "run_id": run_id, "repo": str(repo), "prefix": prefix, "branch": branch,
        "goal_files": goals, "prior": prior, "checkpoint_every": every, "phase": "running",
        "next_step": 1, "plan_no": 0, "checkpoint": None, "checkpoints": [], "teams": {},
        "agents": {"planner": {"name": f"{prefix}-planner", "kind": cfg.resolve_role_spec("planner")["kind"],
                               "role": "planner", "team": None, "fresh": True, "compact": False,
                               "turns": 0, "turns_since_reset": 0, "turns_since_compact": 0, "pane": None}},
        "planner_health": new_health(), "orders": [], "order_seq": 0, "pending": [], "q_seq": 0,
        "review_errors": [], "review_error_seq": 0,
        "msg_seq": 0, "convo": [], "tells": {}, "notes_seen": {}, "paused": False,
        "proposals": [], "proposal_seq": 0,
    }


def prepare_project(p: Paths, objective: str | None, run_id: str, *, new_branch: bool, yes: bool):
    """Select the working branch and optionally save a new objective, without creating a run."""
    repo = p.repo
    creating = objective is not None
    if creating:
        if not objective.strip():
            raise ValueError("Enter a scientific objective.")
        if has_record_files(repo) or p.state.exists():
            raise ValueError("Existing project files found. Review them before starting.")
    branch = None
    if is_git(repo):
        try:
            cur = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        except RuntimeError:
            cur = None
        if creating and not cur and new_branch:
            raise ValueError("No Git commit to branch from. Create one first or start without a new branch.")
        branch = cur
        if cur and new_branch and ask_yes(f"You're on '{cur}'. Do the loop's work on a new branch "
                                                  f"'loop/{run_id}'?", yes):
            try:
                git(repo, "checkout", "-b", f"loop/{run_id}")
                branch = f"loop/{run_id}"
            except RuntimeError as e:
                if creating:
                    raise ValueError(f"Could not create the requested branch: {e}")
                print(f"  couldn't create the branch ({e}); staying on '{cur}'")
    if creating:
        if has_record_files(repo) or p.state.exists():
            raise ValueError("Project files appeared during setup. Review them before starting.")
        saved = write_record(repo, "# Scientific objective\n\n" + objective.strip() + "\n", "", "Sloop: save the scientific objective")
        if saved["commit"].startswith("not committed"):
            raise ValueError("Goal saved but " + saved["commit"] + ". Resolve the Git error and start from the saved goal.")
    return branch


def wizard(p: Paths, args) -> dict:
    repo = p.repo
    run_id = time.strftime("%Y%m%d-%H%M")
    print(f"\nherdr loop: new run in {repo}\n")
    previous = load_json(p.state, {})
    objective_arg = getattr(args, "objective", None)
    creating = objective_arg is not None or getattr(args, "create_objective", False)
    if objective_arg is not None and (args.prompt or args.prompt_file):
        sys.exit("Pass the objective alone or use --create-objective with a prompt file.")
    if creating and (has_record_files(repo) or p.state.exists()):
        sys.exit("Existing project files found. Resume or use the record editor to finish setup.")
    goals = discover_goal_files(repo)
    if args.goal_files is not None:
        goals = list(args.goal_files)
    elif not args.yes:
        print("Goal files found: " + (", ".join(goals) or "none"))
        for e in input("Enter to accept, or type more paths (space-separated; -name drops one): ").split():
            if e.startswith("-"):
                goals = [g for g in goals if g != e[1:]]
            elif (repo / e).exists():
                goals.append(e)
            else:
                print(f"  (not found, skipped: {e})")
    kickoff = objective_arg if objective_arg is not None else args.prompt or (Path(args.prompt_file).read_text() if args.prompt_file else "")
    if not kickoff and not args.yes:
        print("Kickoff prompt (optional): what should this run achieve? Finish with an empty line.")
        lines = []
        while True:
            line = input("> " if not lines else "  ")
            if not line.strip():
                break
            lines.append(line)
        kickoff = "\n".join(lines)
    if creating:
        for goal in goals:
            path = (repo / goal).resolve()
            if not path.is_file() or repo.resolve() not in path.parents:
                sys.exit(f"Invalid project reference: {goal}")
    try:
        branch = prepare_project(p, kickoff if creating else None, run_id, new_branch=not args.no_branch, yes=args.yes)
    except ValueError as e:
        sys.exit(str(e))
    from . import research_plan
    research_plan.migrate_instructions(p)
    limits = research_plan.instructions(p)
    prior = archive_previous(p)
    if limits and not p.instructions.exists():
        p.root.mkdir(parents=True, exist_ok=True)
        p.instructions.write_text(research_plan._format_instructions(limits))
    if prior:
        print("Earlier loop material (the planner will read it): " + ", ".join(prior))
    p.root.mkdir(parents=True, exist_ok=True)
    if kickoff.strip():
        p.kickoff.write_text("# Kickoff prompt from the human\n\n" + kickoff.strip() + "\n")
    prefix = re.sub(r"[^a-z0-9]+", "-", (args.name or repo.name).lower()).strip("-")[:20] or "loop"
    st = base_state(run_id, repo, prefix, branch, goals, prior, args.checkpoint_every or cfg.CHECKPOINT_EVERY)
    st["checkin"] = bool(getattr(args, "checkin", False))
    if kickoff.strip():
        st["convo"].append({"kind": "msg", "who": "you", "text": kickoff.strip(), "t": time.time()})
    if previous.get("orders"):
        st["orders"] = [o for o in previous["orders"] if o.get("active")]
        st["order_seq"] = previous.get("order_seq", 0)
    st["skill_version"] = previous.get("skill_version", "")
    if previous.get("history_seen"):
        st["history_seen"] = previous["history_seen"]
    st["checkpoint"] = {"id": 0, "reason": "start of the run", "stage": "reviews", "at": time.time(),
                        "stage_started": time.time()}
    return st


def migrate_v2(st: dict) -> dict:
    if st.get("version", 2) >= 3:
        return st
    old, prefix = st.get("agents", {}), st["prefix"]
    new = base_state(st["run_id"], Path(st["repo"]), prefix, st.get("branch"), st.get("goal_files", []),
                     st.get("prior", []), st.get("checkpoint_every") or cfg.CHECKPOINT_EVERY)
    new["agents"]["planner"].update({k: v for k, v in old.get("planner", {}).items() if k in ("name", "pane", "turns")})
    new["agents"]["planner"].update(fresh=True, compact=False, turns_since_reset=0, turns_since_compact=0)
    for oldk, role, kind in (("coder", "coder", "agy"), ("codex", "bugs", "codex"), ("claude", "science", "claude")):
        o = old.get(oldk, {})
        new["agents"][f"t1.{role}"] = {"name": o.get("name", f"{prefix}-t1-{role}"), "kind": kind, "role": role,
                                       "team": "t1", "fresh": True, "compact": False, "turns": o.get("turns", 0),
                                       "turns_since_reset": 0, "turns_since_compact": 0, "pane": o.get("pane")}
    step, last_cp = st.get("step", 1), st.get("last_cp_step", 0)
    phase = st.get("phase", "coder")
    t1 = {"id": "t1", "active": phase != "done", "workstream": "main", "title": "main",
          "directive": f"D{st.get('directive_no', 0):03d}", "workdir": ".", "branch": st.get("branch"),
          "phase": {"review": "review", "wait": "wait"}.get(phase, "coder"), "phase_started": time.time(),
          "phase_head": st.get("phase_head"), "step": step if phase == "review" else None,
          "last_step": step - 1 if step > 1 else None, "steps_since_cp": max(0, step - 1 - last_cp),
          "cp_steps": list(range(last_cp + 1, step)), "health": new_health(), "wait": st.get("wait"),
          "wait_result": st.get("wait_result"), "coder_status": st.get("coder_status"), "new_directive": False,
          "integrate": [], "error": None}
    if phase == "wait" and not st.get("wait"):
        t1["phase"] = "coder"
    new["teams"]["t1"] = t1
    new.update(next_step=step + 1 if phase == "review" else step, plan_no=st.get("directive_no", 0),
               checkpoints=st.get("checkpoints", []), tells={}, notes_seen={},
               paused=st.get("paused", False), phase="done" if phase == "done" else "running")
    if phase == "checkpoint" and st.get("checkpoint"):
        c = st["checkpoint"]
        new["checkpoint"] = {"id": c["id"], "reason": c["reason"], "stage": "reviews", "at": time.time(),
                             "stage_started": time.time()}
    return new


def migrate_files_v2(p: Paths, st: dict) -> None:
    if not p.plan.exists() and (p.root / "DIRECTIVE.md").exists():
        body = re.sub(r"^# .*\n", "", read_text(p.root / "DIRECTIVE.md"), count=1)
        body = re.sub(r"^## ", "### ", body, flags=re.M)
        p.plan.write_text(f"# Plan P{st.get('plan_no', 0):03d}\n## Workstream: main\n{body}\n")


def setup_logging(p: Paths) -> None:
    p.logs.mkdir(parents=True, exist_ok=True)
    cfg.log.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(p.logs / "loop.log", maxBytes=2_000_000, backupCount=3)
    fh.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("[%(asctime)s] %(message)s", "%H:%M:%S"))
    cfg.log.addHandler(fh)
    cfg.log.addHandler(sh)


def cmd_run(args) -> int:
    if not shutil.which("herdr"):
        sys.exit("herdr not found on PATH")
    repo = find_repo(args.repo)
    p = Paths(repo)
    from .conversion import required, hold
    if reason := hold(p):
        sys.exit(reason)
    if required(p):
        sys.exit(f"Review earlier commitments before starting. Preview with herdr_loop.py convert-record --repo {repo}")
    pf = cfg.preflight_roles(include_reporter=bool(cfg.SLIDES_AFTER_CHECKPOINT and (has_record(repo) or args.create_objective or args.objective is not None)))
    if not pf["ok"]:
        sys.exit(pf["message"])
    sp = sock_path(repo)
    if sp.exists():
        try:
            s = socket.socket(socket.AF_UNIX)
            s.connect(str(sp))
            s.close()
            sys.exit(f"a loop is already running for {repo} (try `status`)")
        except OSError:
            sp.unlink(missing_ok=True)
    if (args.create_objective or args.objective is not None) and p.state.exists():
        sys.exit("An objective is already set up or a run exists. Resume this project instead.")
    if p.state.exists() and not args.fresh:
        st = json.loads(p.state.read_text())
        if st.get("version", 2) < 3:
            print("Upgrading this run's state to v3 (Team 1 takes over your current coder and reviewers).")
            st = migrate_v2(st)
            migrate_files_v2(p, st)
        from .reports import pending
        if st.get("phase") == "done" and not pending(st):
            sys.exit("This run is complete. Start a new one with `run --fresh` (the old run is archived).")
        teams = ", ".join(f"{team_name(tid)} ({t.get('workstream')})" for tid, t in sorted(st["teams"].items()) if t.get("active"))
        print(f"\nResuming run {st['run_id']} in {repo}: plan P{st.get('plan_no', 0):03d}, "
              f"{len(st['checkpoints'])} checkpoint(s) done, teams: {teams or 'none yet'}"
              + (", PAUSED" if st.get("paused") else ""))
        if not ask_yes("Resume?", args.yes):
            return 0
        if args.checkpoint_every:
            st["checkpoint_every"] = args.checkpoint_every
        if st.get("branch") and is_git(repo):
            cur = git(repo, "rev-parse", "--abbrev-ref", "HEAD")
            if cur != st["branch"] and ask_yes(f"You're on '{cur}' but this run works on '{st['branch']}'. "
                                               "Switch?", args.yes):
                git(repo, "checkout", st["branch"])
                if reason := hold(p):
                    sys.exit(reason)
                if required(p):
                    sys.exit("The run branch still has commitments to review. Use convert-record before resuming.")
        st["pending"] = []
        st["review_errors"] = []
        for t in st["teams"].values():
            t["error"] = None
        for aid, ainfo in (st.get("agents") or {}).items():
            role = ainfo.get("role") or ""
            if role and ainfo.get("kind") and not shutil.which(str(ainfo["kind"])):
                spec = cfg.resolve_role_spec(role)
                if spec["installed"] and spec["kind"] != ainfo["kind"]:
                    ainfo["kind"] = spec["kind"]
                    ainfo["pane"] = None
                    ainfo["fresh"] = True
    else:
        st = wizard(p, args)
    st["planning_basis"] = "objective"
    p.root.mkdir(parents=True, exist_ok=True)
    save_json(p.state, st)
    setup_logging(p)
    if pf.get("fallback_note"):
        cfg.log.info("Auto-fallback: %s", pf["fallback_note"])
    loop = Loop(p, st, args)
    if cfg.LEAD not in st["teams"]:
        loop.add_team(cfg.LEAD)
        with loop.lock:
            st["teams"][cfg.LEAD]["active"] = True
            loop.save()
    if args.cleanup:  # the File Explorer's code cleanup, asked for while the run was stopped
        try:
            loop.ask_cleanup(json.loads(args.cleanup))
        except (ValueError, TypeError, AttributeError) as e:
            loop.ev(f"couldn't ask for the code cleanup: {e}")
    return loop.run()


def live_loops() -> list:
    out = []
    for f in state_dir().glob("*.json"):
        try:
            info = json.loads(f.read_text())
            os.kill(info["pid"], 0)
            if Path(info["sock"]).exists():
                out.append(info)
        except (OSError, KeyError, json.JSONDecodeError):
            continue
    return out


def locate(repo_arg, choose: bool = False) -> Path:
    if repo_arg:
        return sock_path(find_repo(repo_arg))
    here = sock_path(find_repo(None))
    if here.exists():
        return here
    loops = live_loops()
    if len(loops) == 1:
        return Path(loops[0]["sock"])
    if not loops:
        raise LookupError("No running loop found (start one with `run`).")
    if choose:
        for i, l in enumerate(loops, 1):
            print(f"  {i}. {l['repo']}")
        return Path(loops[int(input("Which loop? ")) - 1]["sock"])
    raise LookupError("Several loops are running; pass --repo:\n" + "\n".join("  " + l["repo"] for l in loops))


def request(sock: Path, cmd: str, args: list, on_resp=None) -> dict:
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(sock))
    s.sendall((json.dumps({"cmd": cmd, "args": args}) + "\n").encode())
    last = {"ok": False, "msg": "no response"}
    with s.makefile("r") as f:
        for line in f:
            last = json.loads(line)
            if on_resp:
                on_resp(last)
    s.close()
    return last


def format_status(s: dict, plain: bool = False) -> str:
    state = ("STOPPING" if s["stopping"] else "PAUSED" if s["paused"]
             else "REVIEW OUTAGE" if s.get("review_errors")
             else "WAITING FOR YOU" if s["pending"]
             else "DONE" if s["phase"] == "done" else f"CHECKPOINT c{s['checkpoint']['id']:02d}" if s["checkpoint"]
             else "RUNNING")
    out = [f"herdr loop · {Path(s['repo']).name} · run {s['run']} · {state}",
           f"plan {s['plan']} · last checkpoint {s['last_checkpoint'] or '-'} · checkpoints every {s['every']} steps"]
    if s.get("waiting_checkin"):
        out.append("Ready for your next task. Send a new assignment or use /resume to replan.")
        out.append(s["waiting_checkin"]["text"])
    if s.get("no_ask"):
        out.append("No-ask is on. Use /no-ask off to allow questions again.")
    if s["checkpoint"]:
        out.append(f"checkpoint c{s['checkpoint']['id']:02d} ({s['checkpoint']['stage']}): {s['checkpoint']['reason']}")
    pa, pm = s["planner"]
    out.append(f"planner: {pa}" + (f" {pm}m" if pa != "idle" else ""))
    for t in s["teams"]:
        ags = " · ".join(f"{r} {a}" + (f" {m}m" if a != "idle" else "") for r, (a, m) in t["agents"].items())
        sw = t.get("swarm")
        sw_txt = (f" · swarm {sw['id']} r{sw['round']}/{sw['max_rounds']} ({sw['stage']})" if sw else "")
        extra = (f" · ERROR: {t['error']}" if t["error"] else
                 f" · background job running ({t['wait']['target']})" if t["wait"] else " · parked" if t["parked"] else "")
        out.append(f"{team_name(t['id'])} {t['workstream'] or '-'} · {t.get('mode', 'exploration')} · step {t['step'] or '-'} ({t['phase']}){sw_txt}{extra}\n    {ags}")
    if s["orders"]:
        out.append("standing orders: " + "; ".join(f"{o['id']} {o['text']}" for o in s["orders"]))
    if s.get("review_errors"):
        out.append("── review outages (paused) " + "─" * 26)
        for e in s["review_errors"]:
            out.append(f"[{e['id']}] {e['agent']} ({e['scope']}): no valid {e['key']} ({e['elapsed']}s). "
                       f"Use /review_retry {e['id']}, /review_respawn {e['id']}, or /review_skip {e['id']}.")
    if s["pending"]:
        out.append("── needs you " + "─" * 40)
        for q in s["pending"]:
            body = q["question"] if not plain else q["reason"]
            out.append(f"[{q['id']}] {q['agent']}:\n" + "\n".join("    " + x for x in body.splitlines()[:40]))
        out.append("Type your answer (it goes to the oldest question; '#q2 ...' picks another).")
    if s["convo"]:
        out.append("── conversation " + "─" * 37)
        for c in s["convo"]:
            text = c["text"] if len(c["text"]) < 600 else c["text"][:600] + " …"
            out.append(f"{c['t']} {c['who']}: " + text.replace("\n", "\n      "))
    out.append("── recent " + "─" * 43)
    out += ["  " + e for e in s["events"]]
    return "\n".join(out)


def format_response(r: dict) -> str:
    if "status" in r:
        return format_status(r["status"])
    return ("" if r.get("ok", True) else "error: ") + r.get("msg", "")


def cmd_client(cmd: str, argv: list) -> int:
    repo, yes, notify = None, False, False
    args, it = [], iter(argv)
    for a in it:
        if a == "--repo":
            repo = next(it, None)
        elif a == "--yes":
            yes = True
        elif a == "--notify":
            notify = True
        else:
            args.append(a)
    try:
        sock = locate(repo)
    except LookupError as e:
        print(e)
        return 1
    if cmd == "rollback" and not yes:
        if input(f"Reset the branch to checkpoint {args[0] if args else '?'}? Commits after it are kept under a tag. "
                 "[y/N] ").strip().lower() != "y":
            return 1
    last = request(sock, cmd, args, on_resp=lambda r: print(format_response(r), flush=True))
    if notify:
        notify_os(format_response(last).splitlines()[0] if format_response(last) else cmd)
    return 0 if last.get("ok") else 1


def cmd_panel(argv: list) -> int:
    repo = argv[argv.index("--repo") + 1] if "--repo" in argv else None
    while True:
        try:
            sock = locate(repo, choose=True)
            break
        except LookupError as e:
            print(f"\033[2J\033[H{e}")
            if input("Enter to retry, q to close: ").strip().lower() in ("q", "quit"):
                return 0
    shown_help = False
    while True:
        print("\033[2J\033[H", end="")
        try:
            print(format_response(request(sock, "status", [])))
        except OSError:
            print("The loop isn't running any more.")
            input("(Enter to close)")
            return 0
        print("\n" + (HELP_TEXT if not shown_help else "plain text → question or planner · @agent · /help · /q closes"))
        shown_help = True
        try:
            line = input("> ").strip()
        except EOFError:
            return 0
        except KeyboardInterrupt:
            continue
        if not line:
            continue
        if line in ("/q", "/quit", "q", "quit", "exit"):
            return 0
        cmd, args = parse_input(line)
        if cmd == "help":
            print(HELP_TEXT)
            input("(Enter to continue)")
            continue
        if cmd == "rollback":
            if input("Reset the branch to that checkpoint? [y/N] ").strip().lower() != "y":
                continue
            args = [x for x in args if x != "--yes"]
        try:
            request(sock, cmd, args, on_resp=lambda r: print(format_response(r), flush=True))
        except KeyboardInterrupt:
            print("\n(stopped waiting; the answer will appear in the conversation)")
        except OSError as e:
            print(f"error: {e}")
        try:
            input("(Enter to continue)")
        except (EOFError, KeyboardInterrupt):
            pass


def main() -> int:
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(CLI_DOC)
        return 0
    cmd = argv[0]
    if cmd in ("app", "gui"):
        sys.path.insert(0, str(cfg.BASE_DIR))
        import herdr_app
        return herdr_app.main(argv[1:])
    if cmd == "convert-record":
        from . import conversion
        ap = argparse.ArgumentParser(description="Preview conversion to objective-led research. No model calls.")
        ap.add_argument("--repo", type=Path, default=Path.cwd())
        choice = ap.add_mutually_exclusive_group()
        choice.add_argument("--inventory", action="store_true", help="inspect the current local commitments privately")
        choice.add_argument("--reconcile", type=Path, help="accept local resolutions from a reviewed inventory")
        choice.add_argument("--apply", type=Path, help="apply a reviewed JSON preview to a stopped project")
        choice.add_argument("--restore", action="store_true", help="undo a conversion before work resumes")
        args = ap.parse_args(argv[1:])
        repo = args.repo.expanduser().resolve(strict=True)
        try:
            if args.inventory:
                print(json.dumps(conversion.inventory(Paths(repo)), indent=2))
            elif args.reconcile:
                print(conversion.reconcile(Paths(repo), json.loads(args.reconcile.read_text())))
            elif args.apply or args.restore:
                print(conversion.convert(repo, json.loads(args.apply.read_text()) if args.apply else None,
                                         restore=args.restore))
            else:
                print(json.dumps(conversion.preview(repo), indent=2))
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            ap.error(str(exc))
        return 0
    if cmd == "audit-results":
        from .result_audit import audit
        ap = argparse.ArgumentParser(description="Check the full Feed and claims against the project registry. Read-only.")
        ap.add_argument("--repo", type=Path, default=Path.cwd())
        try:
            report = audit(ap.parse_args(argv[1:]).repo.expanduser().resolve())
        except (OSError, ValueError) as exc:
            ap.error(str(exc))
        print(json.dumps(report, indent=2))
        return 0
    if cmd == "backfill":
        from . import backfill
        ap = argparse.ArgumentParser(description="Preview retrospective research memory without changing the record.")
        ap.add_argument("--repo", type=find_repo, default=Path.cwd())
        action = ap.add_mutually_exclusive_group()
        action.add_argument("--model", help="Send research excerpts to the chosen Claude CLI for one local draft.")
        action.add_argument("--apply", action="store_true", help="Commit the inspected draft locally while idle.")
        try:
            return backfill.main(ap.parse_args(argv[1:]))
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError) as exc:
            ap.error(str(exc))
    if cmd == "phone":
        from .phone import main as phone_main
        return phone_main(argv[1:])
    if cmd == "panel":
        try:
            return cmd_panel(argv[1:])
        except Exception:
            err = traceback.format_exc()
            (state_dir() / "panel.log").write_text(err)
            print(err + "\nThe panel crashed (saved to ~/.local/state/herdr-loop/panel.log).")
            input("(Enter to close)")
            return 1
    if cmd == "run":
        ap = argparse.ArgumentParser(prog="herdr_loop.py run", description="Start or resume the loop.")
        ap.add_argument("--repo", help="repo root (default: the git repo you're in)")
        ap.add_argument("--prompt", help="kickoff prompt for a new run")
        ap.add_argument("--prompt-file", help="read the kickoff prompt from a file")
        ap.add_argument("--goal-files", nargs="*", help="planning documents (default: README/MILESTONES/ROADMAP/GOALS)")
        ap.add_argument("--yes", action="store_true", help="accept defaults, don't ask")
        ap.add_argument("--objective", help="start a new project with this objective and no milestones")
        ap.add_argument("--create-objective", "--quick-task", action="store_true",
                        help="create a new project objective from --prompt or --prompt-file")
        ap.add_argument("--checkin", action=argparse.BooleanOptionalAction, help="pause after each assignment")
        ap.add_argument("--fresh", action="store_true", help="start a new run; the previous one is archived")
        ap.add_argument("--no-branch", action="store_true", help="work on the current branch")
        ap.add_argument("--name", help="prefix for the herdr agent names (default: repo folder name)")
        ap.add_argument("--checkpoint-every", type=int, help=f"steps between checkpoints (default {cfg.CHECKPOINT_EVERY})")
        ap.add_argument("--wait-poll-sec", type=int, help=argparse.SUPPRESS)
        ap.add_argument("--cleanup", help=argparse.SUPPRESS)  # JSON {size, others, note, after}: ask for a code cleanup
        return cmd_run(ap.parse_args(argv[1:]))
    if cmd.startswith("@"):
        return cmd_client("msg", [cmd[1:]] + argv[1:])
    aliases = {"reply": "say", "ask": "msg", "toggle-pause": "toggle"}
    if cmd in {"status", "brief", "say", "msg", "no-ask", "checkin", "pause", "resume", "toggle", "stop", "checkpoint", "orders",
               "cancel", "restart", "respawn", "review_retry", "review_respawn", "review_skip",
               "wake", "rollback", "log", "tell", "note", "proposals", "approve",
               "reject"} | set(aliases):
        cmd = aliases.get(cmd, cmd)
        if cmd == "stop" and "--now" in argv:
            argv = [a if a != "--now" else "now" for a in argv]
        return cmd_client(cmd, argv[1:])
    print(f"unknown command '{cmd}'\n{CLI_DOC}")
    return 2
