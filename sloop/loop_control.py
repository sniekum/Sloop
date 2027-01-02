"""Direct-the-planner conversations, live status snapshots, and Unix-socket command handling for Loop."""
from __future__ import annotations

import json
import os
import re
import socketserver
import sys
import threading
import time
import traceback
from pathlib import Path

from .record import step_directive_kind
from .steering import LIMIT as STEERING_LIMIT
from . import config as cfg, exploration, research_plan
from .gitops import dirty, git_head
from .feed import checkpoint_list_view, question_for_display
from .slides_story import story_problems, write_story
from .storage import storage_alerts_fast
from .swarm import eval_swarm_approval, queue_swarm, swarm_command
from .util import (
    Agent,
    directive_plain,
    format_note_block,
    heading_body,
    jsonl_dicts,
    loop_key,
    parse_notes_blocks,
    parse_notes_items,
    read_text,
    save_json,
    section,
    sock_path,
    split_note_input,
    state_dir,
    strip_markers,
    team_name,
)


def _merge_wall_seconds(intervals: list) -> float:
    """Merge overlapping [t0, t1] intervals so parallel teams never double-count elapsed wall time."""
    clean = sorted((float(a), float(b)) for a, b in intervals if b > a > 0)
    if not clean:
        return 0.0
    total = 0.0
    cur_s, cur_e = clean[0]
    for s, e in clean[1:]:
        if s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += cur_e - cur_s
            cur_s, cur_e = s, e
    return round(total + (cur_e - cur_s), 1)


def telemetry_summary(repo: Path, run_id: str = None) -> dict:
    """Honest phase-interval telemetry separating elapsed wall time from cumulative agent time.
    Degrades cleanly on legacy runs without interval logs (never fabricates percentages)."""
    from .util import Paths
    p = Paths(repo)
    raw = jsonl_dicts(p.telemetry)
    if run_id:
        raw = [r for r in raw if r.get("run") in (run_id, None)]
    by_kind = {"coding": 0.0, "review": 0.0, "wait": 0.0, "checkpoint": 0.0, "background": 0.0,
               "report_wait": 0.0}
    wall_spans = []
    headless_reviews = 0
    total_reviews = 0
    for r in raw:
        kind = str(r.get("kind") or "")
        t0, t1 = r.get("t0"), r.get("t1")
        if not (isinstance(t0, (int, float)) and isinstance(t1, (int, float)) and t1 >= t0 > 0):
            continue
        dur = float(t1 - t0)
        if kind in by_kind:
            by_kind[kind] += dur
        if kind not in ("wait", "report_wait"):
            wall_spans.append((t0, t1))
        if kind == "review":
            total_reviews += 1
            if r.get("headless"):
                headless_reviews += 1
    feed = jsonl_dicts(p.feed)
    if run_id:
        feed = [e for e in feed if e.get("run") in (run_id, None)]
    steps = [e for e in feed if e.get("kind") == "step"]
    reviewed = [e for e in steps if isinstance(e.get("verdicts"), dict) and e["verdicts"]]
    dual_ok = sum(1 for e in reviewed
                  if e["verdicts"].get("bugs") == "OK" and e["verdicts"].get("science") == "OK")
    has_intervals = bool(raw)
    agent_sec = round(by_kind["coding"] + by_kind["review"] + by_kind["checkpoint"] + by_kind["background"], 1)
    return {
        "has_intervals": has_intervals,
        "wall_sec": _merge_wall_seconds(wall_spans) if has_intervals else None,
        "agent_sec": agent_sec if has_intervals else None,
        "phases": {k: round(v, 1) for k, v in by_kind.items()} if has_intervals else None,
        "steps_total": len(steps),
        "reviewed_steps": len(reviewed),
        "dual_ok_steps": dual_ok,
        "dual_ok_rate": round(dual_ok / len(reviewed), 3) if reviewed else None,
        "headless_reviews": headless_reviews,
        "total_reviews": total_reviews,
    }


class ControlMixin:
    # ── conversations ──
    def write_status_md(self) -> None:
        from .cli import format_status
        self.p.status_md.write_text(f"# Loop status, {time.strftime('%Y-%m-%d %H:%M')}\n\n"
                                    + format_status(self.status(), plain=True) + "\n")

    def converse(self, a: Agent, text: str, qid: str = "", client_id: str = ""):
        q = None
        with self.lock:
            waiting = self.st.get("waiting_checkin")
            if qid:
                q = next((x for x in self.st["pending"] if x["id"] == qid), None)
                if not q:
                    raise ValueError(f"no open question {qid}")
                a = self.find_agent(q["agent"])
                q.setdefault("thread", []).append({"who": "you", "text": text[:4000], "t": time.time()})
            self.st["msg_seq"] += 1
            mid = f"m{self.st['msg_seq']:04d}"
            ids = dict(run_id=self.st.get("run_id"), msg_id=mid, client_id=client_id, sent_at=time.time())
            self.save()
        inbox = self.loop_dir(a.team) / "inbox"
        card, reply, actions = inbox / f"{mid}.task.md", inbox / f"{mid}.reply.md", inbox / f"{mid}.actions.json"
        grant = None
        next_swarm = False
        if not q:
            self.say_convo("you", (f"@{a.label} " if a.role != "planner" else "") + text, kind="msg", to=a.label, **ids)
            if a.role == "planner":
                sw_act = eval_swarm_approval(text)
                if sw_act == "grant":
                    if waiting:
                        next_swarm = swarm_command(text)["team"] in self.st["teams"]
                    else:
                        grant = self.grant_swarm_auth("direct_planner", text)
                elif sw_act == "revoke":
                    self.clear_swarm_auth("revoked via Direct the Planner")
        if a.lock.locked():
            yield {"msg": f"{a.label} is busy ({a.activity}); your message goes in when it finishes..."}
        else:
            yield {"msg": f"{a.label} is thinking..."}
        if a.role == "planner" and not q:
            self.write_status_md()
            cp_now = self.st.get("checkpoint") or {}
            if "protected_instructions" not in cp_now:
                research_plan.migrate_instructions(self.p)
        notebook = read_text(self.p.notebook)
        before_instructions = research_plan.instructions(self.p)
        self.turn(a, card, lambda f: self.message_card(a, mid, text, reply, actions, f, q),
                  lambda: True if reply.exists() else None,
                  f"Please write your reply to `{self.R(a, reply)}` now.", "message from the human",
                  keep=bool(q))
        answer = read_text(reply).strip() or "(no reply)"
        if q:
            with self.lock:
                q["thread"].append({"who": a.label, "text": answer[:6000], "t": time.time()})
                self.save()
            yield {"ok": True, "msg": f"{a.label}: {answer}"}
            return
        done = []
        if a.role == "planner" and (actions.exists() or next_swarm):
            acts = None
            for attempt in range(2 if actions.exists() else 0):
                try:
                    data = json.loads(read_text(actions))
                    acts = data.get("actions", []) if isinstance(data, dict) else data
                    break
                except json.JSONDecodeError as e:
                    if attempt:
                        break
                    self.followup(a, f"`{self.R(a, actions)}` isn't valid JSON ({e}). Rewrite it as "
                                     '{"actions": [...]} and stop.')
            if waiting:
                resumed_now = False
                with self.lock:
                    if waiting is not self.st.get("waiting_checkin"):
                        done = ["The assignment has already changed. No new action taken."]
                    else:
                        allowed = [act for act in (acts or []) if isinstance(act, dict)]
                        types = {str(act.get("do", "")).lower() for act in allowed}
                        non_start = [act for act in allowed
                                     if str(act.get("do", "")).lower() not in ("tell", "swarm", "checkpoint", "resume", "pause", "stop")]
                        done = self.apply_actions(non_start) if non_start else []
                        self.st.pop("suggested_task", None)
                        if "stop" in types:
                            done.extend(self.apply_actions([{"do": "stop"}]))
                        elif ("resume" in types or next_swarm) and "pause" not in types:
                            try:
                                done.append(self.resume_assignment(text))
                                cp = self.st["checkpoint"]
                                if next_swarm and cp.get("stage") != "rollback":
                                    auth = self.grant_swarm_auth("direct_planner", text, checkpoint=cp["id"])
                                    done.append("Approved one swarm for the new assignment." if auth
                                                else "No swarm permission issued for that team.")
                                resumed_now = True
                            except ValueError as exc:
                                done.append(f"couldn't resume: {exc}")
                        else:
                            if types & {"swarm", "checkpoint"}:
                                self.st["suggested_task"] = text
                            done.append("Still paused. No task started.")
                        self.save()
                if resumed_now:
                    self.recheck.set()
            else:
                done = self.apply_actions(acts or [])
        if grant and self.st.get("swarm_auth") is grant:
            done.extend(self.apply_actions([dict(do="swarm", team=grant["team"], goal=grant["goal"])]))
            with self.lock:
                if self.st.get("swarm_auth") is grant:
                    self.st["swarm_auth"] = None
                    self.save()
        if a.role == "planner":
            after = read_text(self.p.notebook)
            after_instructions = research_plan.instructions(self.p)
            constraints = after_instructions != before_instructions
            if constraints:
                # A direct instruction replaces the pre-turn copy even on a paused checkpoint.
                with self.lock:
                    cp = self.st.get("checkpoint")
                    if cp and "protected_instructions" in cp:
                        cp["protected_instructions"] = after_instructions
                        self.save()
                for tid in self.active_teams():
                    try:
                        self.mirror_shared(tid)
                    except Exception:
                        pass
                done.append(f"Updated project instructions in {research_plan.instructions_source(self.p)}")
            if constraints or section(after, "Current assignment") != section(notebook, "Current assignment"):
                self.request_advice("Updated project instructions")
        with self.lock:
            saved = True
            try:
                self.p.steering.parent.mkdir(parents=True, exist_ok=True)
                if self.p.steering.is_symlink():
                    raise OSError("linked history file")
                with self.p.steering.open("a") as f:
                    f.write(json.dumps(dict(ids, t=time.time(), id=mid, to=a.label, run=ids["run_id"],
                                            prompt=text[:STEERING_LIMIT], reply=answer[:STEERING_LIMIT],
                                            done=list(done))) + "\n")
            except OSError as exc:
                saved = False
                cfg.log.warning("Could not persist planner exchange %s: %s", mid, exc)
            self.st["steering_rev"] = self.st.get("steering_rev", 0) + 1
            self.say_convo(a.label, answer, kind="msg", done=done, reply=answer[:4000], saved=saved, **ids)
        yield dict(ids, ok=True, msg=f"{a.label}: {answer}" + (("\n\nDone: " + "; ".join(done)) if done else ""))

    def resume_assignment(self, request=""):
        """The caller holds the controller lock. Install the barrier before releasing any team."""
        handoff = self.st["waiting_checkin"]
        if self.stop_req.is_set() or self.st.get("review_errors") or self.st.get("pending"):
            raise ValueError("Resolve outstanding requests or stop first.")
        cp = self.st.get("checkpoint")
        if cp and cp.get("stage") not in ("merge", "rollback"):
            raise ValueError("Resolve the pending checkpoint before starting another task.")
        if not cp:
            unchanged = (not self.active_teams() and not self.pending_record()
                         and handoff.get("commit") == git_head(self.repo)
                         and not dirty(self.repo, untracked=False))
            cp = {"id": len(self.st["checkpoints"]), "reason": "next assignment after check-in",
                  "stage": "planner" if unchanged else "merge", "planner_only": unchanged,
                  "at": time.time(), "stage_started": time.time()}
            self.st["checkpoint"] = cp
        if cp.get("stage") != "rollback":
            cp.update(handoff=handoff, request=request or self.st.get("suggested_task", ""))
        self.st.pop("waiting_checkin")
        self.st.pop("suggested_task", None)
        self.st.update(paused=False, assignment_start=cp["id"])
        self.save()
        return "Replanning before starting the next assignment."

    def apply_actions(self, acts: list) -> list:
        done = []
        for act in acts:
            if not isinstance(act, dict):
                continue
            do = str(act.get("do", "")).lower()
            try:
                if self.st.get("waiting_checkin") and do in ("tell", "swarm", "checkpoint", "resume"):
                    done.append("Still paused. Start the next task from the current check-in.")
                    continue
                if do in ("pause", "resume"):
                    with self.lock:
                        self.st["paused"] = do == "pause"
                        if do == "resume":
                            for t in self.st["teams"].values():
                                t["error"] = None
                        self.save()
                    done.append("paused the loop" if do == "pause" else "resumed the loop")
                elif do == "stop":
                    self.stop_req.set()
                    done.append("stopping after the current turns")
                elif do == "checkpoint":
                    self.request_checkpoint(act.get("reason") or "the human asked for a re-plan")
                    done.append("a checkpoint will run after the teams' current steps")
                elif do == "tell":
                    targets = self.find_agents(act.get("to", "all"))
                    with self.lock:
                        for x in targets:
                            self.st["tells"].setdefault(x.id, []).append(str(act.get("text", "")))
                        self.save()
                    done.append("queued a message for " + ", ".join(x.label for x in targets))
                elif do == "note":
                    done.append("skipped retired action 'note' (keep durable project instructions in INSTRUCTIONS.md and directives)")
                elif do == "order":
                    oid = self.add_order(act.get("when"), act.get("event"), str(act.get("then", "notify")).lower(),
                                         milestone=act.get("milestone"), by="planner", replaces=act.get("replaces"))
                    o = next(x for x in self.st["orders"] if x["id"] == oid)
                    done.append(f"added standing order {oid} ({self.order_text(o).replace(' → ', ', then ')})"
                                + (f", replacing {o['replaces']}" if o.get("replaces") else ""))
                elif do == "cancel_order":
                    done.append(self.cancel_order(str(act.get("id", "")), by="planner"))
                elif do == "set" and "checkpoint_every" in act:
                    with self.lock:
                        self.st["checkpoint_every"] = max(1, int(act["checkpoint_every"]))
                        self.save()
                    done.append(f"checkpoints every {self.N} steps")
                elif do == "restart":
                    a = self.find_agent(act.get("agent", ""))
                    with self.lock:
                        self.st["agents"][a.id]["fresh"] = True
                        self.save()
                    done.append(f"{a.label}'s context resets before its next task")
                elif do == "swarm":
                    tid = str(act.get("team") or cfg.LEAD).strip().lower()
                    if tid not in self.st["teams"] or not self.team(tid).get("active"):
                        raise ValueError(f"{team_name(tid)} is not active")
                    if not self.can_parallel():
                        raise ValueError("swarm exploration requires a git repository with at least one commit on a branch")
                    t = self.team(tid)
                    if t.get("mode") == "confirmation":
                        raise ValueError(f"{team_name(tid)} is confirming a frozen candidate. Assign exploration first.")
                    if t.get("swarm") or t.get("pending_swarm"):
                        raise ValueError(f"{team_name(tid)} already has an active or queued swarm")
                    goal = str(act.get("goal") or t.get("title") or t.get("workstream") or "Swarm exploration").strip()
                    spec = {
                        "goal": goal,
                        "explorers": act.get("explorers"),
                        "max_rounds": act.get("max_rounds"),
                        "model_strategy": act.get("models") or act.get("model_strategy"),
                        "max_local_heavy": act.get("max_local_heavy"),
                        "approaches": act.get("approaches") if isinstance(act.get("approaches"), list) else [],
                        "dev_eval": str(act.get("dev_eval") or ""),
                        "held_out": str(act.get("held_out") or ""),
                        "authorized_by": "human_direct",
                    }
                    if not queue_swarm(self, tid, spec):
                        raise ValueError("no matching approval for this team, directive, goal and limits")
                    k_eff = max(2, min(cfg.SWARM_MAX_EXPLORERS, int(spec["explorers"] or cfg.SWARM_MAX_EXPLORERS)))
                    done.append(f"queued a {k_eff}-explorer swarm on {team_name(tid)} ({goal[:80]})")
                elif do:
                    done.append(f"skipped unknown action '{do}'")
            except (ValueError, TypeError) as e:
                done.append(f"couldn't {do}: {e}")
        for d in done:
            self.ev("action: " + d)
        return done

    def add_note(self, text: str, by: str = "you") -> int:
        items = split_note_input(text)
        if not items:
            raise ValueError("empty note")
        date = time.strftime("%Y-%m-%d")
        with self.lock:
            existing = read_text(self.p.notes)
            blocks = [format_note_block(it, date=date, by=by) for it in items]
            if not existing.strip():
                content = "# Standing instructions from the human\n\n" + "\n".join(blocks) + "\n"
            else:
                sep = "" if existing.endswith("\n") else "\n"
                content = existing + sep + "\n".join(blocks) + "\n"
            self.p.notes.write_text(content)
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return len(items)

    def notes_list(self) -> list:
        return parse_notes_items(read_text(self.p.notes))

    def paused_notes_list(self) -> list:
        from .util import _note_summary_fields
        out = []
        for idx, p in enumerate(self.st.get("paused_notes") or [], 1):
            text = str(p.get("text") or "").strip()
            title, body, collapsible = _note_summary_fields(text)
            out.append({
                "n": idx, "date": p.get("date", ""), "by": p.get("by", ""), "text": text,
                "title": title, "body": body, "collapsible": collapsible, "active": False,
            })
        return out

    def edit_note(self, n: int, new_text: str) -> str:
        new_text = (new_text or "").strip()
        if not new_text:
            raise ValueError("empty note")
        with self.lock:
            raw = read_text(self.p.notes)
            blocks = parse_notes_blocks(raw)
            if not 1 <= n <= len(blocks):
                raise ValueError(f"no note {n}")
            b = blocks[n - 1]
            lines = raw.splitlines()
            formatted = format_note_block(new_text, date=b["date"] or time.strftime("%Y-%m-%d"),
                                          by=b["by"] or "you").splitlines()
            lines[b["start"]:b["end"]] = formatted
            self.p.notes.write_text("\n".join(lines).rstrip() + "\n")
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return "Updated the rule. Every agent re-reads NOTES.md with its next task."

    def toggle_note(self, which: str, n: int) -> str:
        if which == "active":
            with self.lock:
                raw = read_text(self.p.notes)
                blocks = parse_notes_blocks(raw)
                if not 1 <= n <= len(blocks):
                    raise ValueError(f"no note {n}")
                b = blocks[n - 1]
                lines = raw.splitlines()
                del lines[b["start"]:b["end"]]
                self.p.notes.write_text(("\n".join(lines).rstrip() + "\n") if any(x.strip() for x in lines) else "")
                self.st.setdefault("paused_notes", []).append({
                    "text": b["text"], "date": b["date"], "by": b["by"], "paused_at": time.time(),
                })
                self.save()
            for tid in self.active_teams():
                self.mirror_shared(tid)
            return "Paused the rule. Agents won't see it until you resume it."
        if which == "paused":
            with self.lock:
                paused = self.st.setdefault("paused_notes", [])
                if not 1 <= n <= len(paused):
                    raise ValueError(f"no paused note {n}")
                item = paused.pop(n - 1)
                existing = read_text(self.p.notes)
                block = format_note_block(item["text"], date=item.get("date") or time.strftime("%Y-%m-%d"),
                                          by=item.get("by") or "you")
                if not existing.strip():
                    content = "# Standing instructions from the human\n\n" + block + "\n"
                else:
                    sep = "" if existing.endswith("\n") else "\n"
                    content = existing + sep + block + "\n"
                self.p.notes.write_text(content)
                self.save()
            for tid in self.active_teams():
                self.mirror_shared(tid)
            return "Resumed the rule. Every agent re-reads NOTES.md with its next task."
        raise ValueError("expected 'active' or 'paused'")

    def remove_note(self, n: int, which: str = "active") -> str:
        if which == "paused":
            with self.lock:
                paused = self.st.setdefault("paused_notes", [])
                if not 1 <= n <= len(paused):
                    raise ValueError(f"no paused note {n}")
                paused.pop(n - 1)
                self.save()
            return "Removed the paused rule."
        with self.lock:
            raw = read_text(self.p.notes)
            blocks = parse_notes_blocks(raw)
            if not 1 <= n <= len(blocks):
                raise ValueError(f"no note {n}")
            b = blocks[n - 1]
            lines = raw.splitlines()
            del lines[b["start"]:b["end"]]
            self.p.notes.write_text(("\n".join(lines).rstrip() + "\n") if any(x.strip() for x in lines) else "")
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return "Removed the rule. Every agent re-reads NOTES.md with its next task."

    def replace_notes(self, raw_md: str) -> str:
        text = (raw_md or "").strip()
        with self.lock:
            if not text:
                self.p.notes.write_text("")
            else:
                if not text.startswith("#"):
                    text = "# Standing instructions from the human\n\n" + text
                self.p.notes.write_text(text + "\n")
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return "Saved NOTES.md. Every agent re-reads it with its next task."

    def cancel_order(self, oid: str, by: str = "you") -> str:
        with self.lock:
            o = next((x for x in self.st["orders"] if x["id"].lower() == oid.lower() and x["active"]), None)
            if not o:
                raise ValueError(f"no active order {oid}")
            o["active"], o["cancelled"] = False, {"t": time.time(), "by": by}
            self.save()
        return f"cancelled {o['id']}"

    def orders_view(self) -> dict:
        def one(o):
            return dict({k: o[k] for k in ("id", "when", "event", "then", "milestone", "by", "created", "fired",
                                           "cancelled", "replaced_by", "replaces", "acked") if o.get(k) is not None},
                        text=self.order_text(o))
        os_ = self.st["orders"]
        return {"active": [one(o) for o in os_ if o["active"]],
                "fired": [one(o) for o in os_ if o.get("fired") and not o.get("acked")],
                "history": [one(o) for o in os_ if not o["active"]][-15:]}

    # ── status & telemetry ──
    def health_summary(self) -> dict:
        recent = jsonl_dicts(self.p.feed, 300)
        steps = [e for e in recent if e.get("kind") == "step"]
        total = len(steps)
        single = sum(1 for e in steps if e.get("single_reviewed") or any(
            v in ("SKIPPED", "MISSING", "UNAVAILABLE") for v in (e.get("verdicts") or {}).values()))
        dual = max(0, total - single)
        pass_ok = sum(1 for e in steps if (e.get("verdicts") or {}) and all(
            v == "OK" for v in (e.get("verdicts") or {}).values()))
        now = time.time()
        long_turns = []
        for a in self.agents.values():
            if a.team is not None and not self.team(a.team).get("active"):
                continue
            mins = int((now - a.since) / 60)
            if a.activity not in ("idle", "background job running") and mins >= 60:
                long_turns.append({"agent": a.label, "activity": a.activity, "min": mins})
        dc = self.st.get("deferred_checkpoint")
        dc_view = ({"due_min": int((now - float(dc.get("due_at") or now)) / 60),
                    "reason": dc.get("reason") or "", "stalled": bool(dc.get("stalled")),
                    "extra_steps": dict(dc.get("extra_steps") or {})}
                   if isinstance(dc, dict) else None)
        return {
            "steps_total": total,
            "exploration": exploration.summary(recent, self.st.get("run_id")),
            "preparing": {tid: self.team(tid)["prep_streak"] for tid in self.active_teams()
                          if self.team(tid).get("prep_streak", 0) >= 2 and step_directive_kind(self.team(tid)) != "build" and
                          exploration.active(self.team(tid), self.st.get("code_cleanup"))},
            "dual_reviewed": dual,
            "single_reviewed": single,
            "dual_rate": round(100 * dual / total) if total else 100,
            "ok_rate": round(100 * pass_ok / total) if total else None,
            "long_turns": long_turns,
            "checkpoint_waiters": self.checkpoint_waiters(),
            "deferred_checkpoint": dc_view,
            "headless_reviewers": bool(cfg.HEADLESS_REVIEWERS),
            "disk_alerts": storage_alerts_fast(self.repo),
        }

    def _instruction_review(self):
        cp = self.st.get("checkpoint") or {}
        if self.st.get("paused") and "protected_instructions" in cp:
            return research_plan.instruction_review(self.p, cp, research_plan.instructions(self.p))

    def _resolve_instruction_review(self, cmd, token):
        """Under the controller lock, accept or restore only the exact diff shown at this checkpoint."""
        cp = self.st.get("checkpoint") or {}
        if (not self.st.get("paused") or self.stop_req.is_set() or self.starting or self.st.get("waiting_checkin")
                or self.st.get("pending") or self.st.get("review_errors") or self.agents["planner"].lock.locked()):
            raise ValueError("Wait for the Planner and any outstanding requests before approving.")
        current = research_plan.instructions(self.p)
        review = research_plan.instruction_review(self.p, cp, current)
        restore = cmd == "restore-instructions"
        if (not token or not review or token != review.get("token")
                or not review.get("can_restore" if restore else "can_approve")):
            raise ValueError("The instructions changed. Review the latest wording in Overview.")
        if restore:
            research_plan.restore_instructions(self.p, current, cp["protected_instructions"])
            self.ev(f"Checkpoint {cp['id']}: restored the approved project instructions")
        else:
            cp["protected_instructions"] = current
            self.ev(f"Checkpoint {cp['id']}: human approved the displayed change to project instructions")
        for tid in self.active_teams():
            try:
                self.mirror_shared(tid)
            except Exception:
                pass

    def status(self) -> dict:
        with self.lock:
            st = self.st
            last = st["checkpoints"][-1] if st["checkpoints"] else None
            cp = st.get("checkpoint")
            teams = []
            for tid in sorted(st["teams"]):
                t = st["teams"][tid]
                if not t.get("active"):
                    continue
                w = t.get("wait") or self.refactor_waits.get(tid)
                teams.append({"id": tid, "workstream": t.get("workstream"), "directive": t.get("directive"),
                              "directive_kind": "unknown" if t.get("swarm") else step_directive_kind(t),
                              "mode": "exploration" if t.get("swarm") else (
                                  (t.get("step_mode") if t.get("step") else None) or t.get("mode", "exploration")),
                              "plain": directive_plain(self.p.root, t.get("directive"), tid).get("title"),
                              "phase": t["phase"], "step": t.get("step") or t.get("last_step"),
                              "steps_since_cp": t.get("steps_since_cp", 0), "wait": w,
                              "replan_after_wait": t.get("replan_after_wait"),
                              "wait_log": self.wait_log_info(tid, w) if w else None,
                              "error": t.get("error"), "parked": bool(self.parked.get(tid)),
                              "swarm": self.swarm_status(tid),
                              "pending_swarm": t.get("pending_swarm"),
                              "assessments": list(t.get("assessment_flags", {}).values()),
                              "agents": {r: (self.agents[f"{tid}.{r}"].activity,
                                             int((time.time() - self.agents[f"{tid}.{r}"].since) / 60))
                                         for r in cfg.TEAM_ROLES}})
            pl = self.agents["planner"]
            open_proposals = sum(1 for p in st.get("proposals") or [] if p.get("status") == "pending")
            fired_orders = sum(1 for o in st["orders"] if o.get("fired") and not o.get("acked"))
            team_errors = sum(1 for t in teams if t.get("error"))
            cleanup_err = 1 if (st.get("code_cleanup") or {}).get("error") else 0
            pause_reason = st.get("pause_reason") if st.get("paused") else None
            if self._instruction_review():
                pause_reason = research_plan.INSTRUCTION_HOLD
            elif pause_reason == research_plan.INSTRUCTION_HOLD:
                pause_reason = None
            needs_human = (
                len(st["pending"])
                + len(st.get("review_errors") or [])
                + len(self.blocked)
                + open_proposals
                + fired_orders
                + team_errors
                + cleanup_err + int(bool(st.get("waiting_checkin"))) + int(bool(pause_reason))
            )
            return {
                "repo": str(self.repo), "run": st["run_id"], "phase": st.get("phase"), "no_ask": self.p.no_ask,
                "checkin": bool(st.get("checkin")), "waiting_checkin": st.get("waiting_checkin"),
                "suggested_task": st.get("suggested_task", ""),
                "paused": bool(st.get("paused")), "stopping": self.stop_req.is_set(), "starting": self.starting,
                "pause_reason": pause_reason,
                "plan": f"P{st.get('plan_no', 0):03d}",
                "last_checkpoint": f"c{last['id']:02d}" if last else None,
                "checkpoint": {"id": cp["id"], "reason": cp["reason"], "stage": cp.get("stage"),
                               "revising": (cp.get("plan_critique") or {}).get("verdict") == "CHALLENGE"} if cp else None,
                "every": self.N, "planner": (pl.activity, int((time.time() - pl.since) / 60)), "teams": teams,
                "detached_jobs": st.get("detached_jobs", []),
                "checkout_blocks": dict(st.get("checkout_blocks", {})),
                "swarm_auth": dict(st["swarm_auth"]) if isinstance(st.get("swarm_auth"), dict) else None,
                "pending": [{k: q[k] for k in ("id", "agent", "reason", "question")} for q in st["pending"]],
                "review_errors": list(st.get("review_errors", [])),
                "blocked": sorted(self.blocked),
                "needs_human": needs_human,
                "orders": [{"id": o["id"], "text": self.order_text(o)} for o in st["orders"] if o["active"]],
                "convo": [{"t": time.strftime("%H:%M", time.localtime(c["t"])), "who": c["who"], "text": c["text"]}
                          for c in st["convo"][-6:]],
                "events": [f"{time.strftime('%H:%M', time.localtime(t))} {m}" for t, m in list(self.events)[-8:]],
            }

    def summaries(self) -> list:
        clean = strip_markers
        out = []
        last = self.st["checkpoints"][-1] if self.st["checkpoints"] else None
        if last:
            from .checkpoint_reports import reports
            saved = reports(self.p, self.st).get("planner", {})
            origin = " (archived excerpt)" if saved.get("archived") else ""
            out.append({"title": f"Planner, at checkpoint c{last['id']:02d}{origin}",
                        "text": saved.get("excerpt") or "Planner summary unavailable."})
        for tid in self.active_teams():
            t = self.team(tid)
            n = t.get("last_step")
            if n:
                s = clean(section(read_text(self.step_dir(tid, n) / "coder.md"), "For the human"))
                if s:
                    out.append({"title": f"{team_name(tid)} ({t.get('workstream')}), step {n}", "text": s})
        return out

    def brief(self) -> str:
        return "\n\n".join(f"■ {s['title']}\n{s['text']}" for s in self.summaries()) or "No summaries yet."

    def gui_state(self) -> dict:
        s = self.status()
        with self.lock:
            pl = self.agents["planner"]
            if s["pause_reason"] == research_plan.INSTRUCTION_HOLD:
                s["instruction_review"] = self._instruction_review()
            s["research_plan"] = self.st.get("research_plan") or {}
            s["planner_status"] = dict(busy=pl.lock.locked(), activity=pl.activity, paused=s.get("paused"),
                                       msg_seq=self.st.get("msg_seq", 0), revision=self.st.get("steering_rev", 0),
                                       run_id=self.st.get("run_id"))
            s["convo"] = [dict(c, t=time.strftime("%H:%M", time.localtime(c["t"])))
                          for c in self.st["convo"][-40:]]
            live = [a for a in self.agents.values() if a.team is None or self.team(a.team).get("active")]
            s["agents_list"] = [a.label for a in live]
            s["agents_info"] = [{"label": a.label, "name": a.name, "role": a.role, "team": a.team, "kind": a.kind,
                                 "model": (self.st["agents"].get(a.id, {}).get("model")
                                           or cfg.agent_model_label(
                                               a.kind, a.role,
                                               args=self.running_args(a),
                                           )),
                                 "approach": self.st["agents"].get(a.id, {}).get("approach") or "",
                                 "swarm_slot": self.st["agents"].get(a.id, {}).get("swarm_slot") or "",
                                 "activity": a.activity, "min": int((time.time() - a.since) / 60),
                                 "turns": int(self.st["agents"].get(a.id, {}).get("turns", 0) or 0),
                                 "turns_since_reset": int(
                                     self.st["agents"].get(a.id, {}).get(
                                         "turns_since_reset",
                                         self.st["agents"].get(a.id, {}).get("turns", 0),
                                     ) or 0
                                 ),
                                 "held": self.hold_left(a),
                                 "headless": bool(cfg.HEADLESS_REVIEWERS and a.role in cfg.REVIEW_ROLES)} for a in live]
            s["pid"] = os.getpid()
            cps_raw = list(self.st["checkpoints"][-20:])
            cps_total = len(self.st["checkpoints"])
            run_id = str(self.st.get("run_id") or "")
        s["checkpoints_total"] = cps_total
        s["checkpoint_list"] = checkpoint_list_view(self.repo, cps_raw, run_id=run_id, limit=20)
        s["summaries"] = self.summaries()
        s["record"] = self.record_summary()
        s["health"] = self.health_summary()
        s["telemetry"] = telemetry_summary(self.repo, run_id=run_id)
        with self.lock:
            s["requests"] = [self.request_context(q) for q in self.st["pending"]]
            s["review_errors"] = list(self.st.get("review_errors", []))
            s["orders_view"] = self.orders_view()
            s["notes"] = self.notes_list()
            s["paused_notes"] = self.paused_notes_list()
            s["notes_raw"] = read_text(self.p.notes)
            s["queued"] = [{"agent": self.agents[aid].label, "n": i + 1, "text": t}
                           for aid, ts in self.st["tells"].items() if aid in self.agents for i, t in enumerate(ts)]
            s["blocked"] = sorted(self.blocked)
            s["blocked_info"] = [dict({k: v for k, v in (self.blocked_info.get(b) or {}).items() if k != "read"}, agent=b) for b in s["blocked"]]
            s["cleanup"] = {"now": self.cleanup_view(), "suggest": self.st.get("cleanup_suggest"),
                            "size": self.st.get("code_size"), "base": self.st.get("code_base"),
                            "last": (self.st.get("cleanups") or [None])[-1]}
            s["slides"] = {
                "busy": self.deck_busy, "stage": self.deck_stage, "reviewer": self.deck_reviewer,
                "waiting_summaries": any(not self.deck_ready(r) for r in self.st.get("deck_requests", [])),
                "summary_fallback": (self.st.get("plain_fallback") or {}).get("reason", ""),
                "queued": len(self.st.get("deck_requests", [])),
                "requests": [r["request"] for r in self.st.get("deck_requests", []) if r.get("request")],
                **({k: self.deck_progress[k] for k in ("pct", "started_at", "round", "two_stage", "has_reviewer", "cold_on", "steps", "step_idx", "step_total") if k in self.deck_progress} if self.deck_busy and self.deck_progress else {}),
            }
        return s

    def request_context(self, q: dict) -> dict:
        plain, parsed = question_for_display(q.get("question", ""), q.get("plain_question"))
        out = dict({k: q.get(k) for k in ("id", "agent", "reason", "question", "file", "since")},
                   thread=q.get("thread", []), plain_question=plain, parsed=parsed)
        a = self.agents.get(q["agent"].replace("-", ".", 1)) if q["agent"] != "planner" else self.agents["planner"]
        out["role"] = a.role if a else ""
        out["report"] = read_text(self.repo / q["file"])[:12000] if q.get("file") else ""
        tid = a.team if a else None
        if tid and tid in self.st["teams"]:
            t = self.team(tid)
            ms = next((m for m in self.milestones() if m["id"] == t.get("milestone")), None) if self.record_on() else None
            n = t.get("last_step")
            pl = directive_plain(self.p.root, t.get("directive"), tid)
            out.update(team=tid, workstream=t.get("workstream"), step=t.get("step") or n,
                       plain_title=pl.get("title"), plain_summary=pl.get("summary"),
                       milestone=t.get("milestone"), milestone_title=ms["title"] if ms else None,
                       objective=heading_body(read_text(self.loop_dir(tid) / "DIRECTIVE.md"), "Objective")[:2000],
                       last_step=n, last_summary=strip_markers(section(read_text(self.step_dir(tid, n) / "coder.md"),
                                                                       "For the human"))[:4000] if n else "")
        return out

    # ── commands ──
    def handle(self, cmd: str, args: list):
        def ok(msg, **kw):
            return {"ok": True, "msg": msg, **kw}
        cmd = {"reply": "say", "ask": "msg", "toggle-pause": "toggle"}.get(cmd, cmd)
        try:
            if cmd == "status":
                yield ok("", status=self.status())
            elif cmd == "state":
                yield ok("", state=self.gui_state())
            elif cmd == "hold":
                a = self.find_agent(args[0])
                secs = float(args[1]) if len(args) > 1 else 60.0
                with self.lock:
                    self.holds[a.id] = time.time() + secs if secs > 0 else 0
                yield ok(f"{a.label} gets no loop tasks " + (f"for {int(secs)} s." if secs > 0 else "until you release it."))
            elif cmd == "release":
                a = self.find_agent(args[0])
                with self.lock:
                    self.holds.pop(a.id, None)
                yield ok(f"{a.label} is back with the loop.")
            elif cmd == "brief":
                yield ok(self.brief())
            elif cmd == "checkin":
                if not args or args[0] not in ("on", "off", "finish"):
                    raise ValueError("Use checkin on or checkin off.")
                with self.lock:
                    if args[0] == "finish":
                        if not self.st.get("waiting_checkin") or self.active_teams() or not self.record_on():
                            raise ValueError("Conclude the project at check-in after all jobs finish.")
                        if self.pending_record():
                            raise ValueError("Record edits are still pending. You can stop without concluding.")
                        self.st.pop("waiting_checkin")
                        self.st.update(phase="done", paused=False)
                        msg = "Project concluded."
                    else:
                        self.st["checkin"] = args[0] == "on"
                        msg = "One task at a time" if self.st["checkin"] else "Keep iterating"
                    self.save()
                yield ok(msg)
            elif cmd == "no-ask":
                with self.lock:
                    msg = self.p.set_no_ask(args)
                    self.refresh_rules()
                self.ev(msg)
                yield ok(msg)
            elif cmd in ("pause", "resume", "toggle", "approve-instructions", "restore-instructions"):
                with self.lock:
                    new = cmd == "pause" or (cmd == "toggle" and not self.st.get("paused"))
                    handoff = self.st.get("waiting_checkin")
                    if cmd in ("approve-instructions", "restore-instructions"):
                        self._resolve_instruction_review(cmd, args[0] if len(args) == 1 else "")
                    elif not new and self._instruction_review():
                        raise ValueError(research_plan.INSTRUCTION_HOLD)
                    if not new and handoff:
                        msg = self.resume_assignment(" ".join(args))
                    else:
                        self.st["paused"] = new
                        msg = "Pausing after the current turns. You can still talk to everyone." if new else "Resumed."
                    if not new and not handoff:
                        (self.st.get("code_cleanup") or {}).pop("error", None)
                        for t in self.st["teams"].values():
                            t["error"] = None
                    self.save()
                if not new:
                    self.recheck.set()
                self.ev("pause requested: holding after the current turns" if new else "resumed")
                yield ok(msg)
            elif cmd == "stop":
                self.stop_req.set()
                if args and args[0].lstrip("-") == "now":
                    self.ev("stop now requested")
                    threading.Timer(0.5, self.hard_exit).start()
                    yield ok("Stopping now. The agents keep running; resume any time.")
                else:
                    self.ev("stop requested: stopping after the current turns")
                    yield ok("Stopping after the current turns. The agents keep running; resume any time.")
            elif cmd == "checkpoint":
                self.request_checkpoint(" ".join(args).strip() or "the human asked for one")
                yield ok("A checkpoint will run after the teams' current steps.")
            elif cmd == "cleanup":  # cleanup <json {size, others, note, after}>: a code cleanup, planned at a checkpoint now
                yield ok(self.ask_cleanup(json.loads(" ".join(args)) if args else {}))
            elif cmd == "cleanup_cancel":
                yield ok(self.cancel_cleanup())
            elif cmd == "refactor_accept_baseline":
                yield ok(self.accept_refactor_baseline())
            elif cmd == "cleanup_dismiss":  # "Not now" on a suggested cleanup: ask again once the code grows from here
                with self.lock:
                    sug = self.st.get("cleanup_suggest")
                    self.st["cleanup_suggest"] = None
                    if sug:
                        self.st["code_base"] = {"lines": sug.get("lines"), "files": sug.get("files"),
                                                "why": "dismissed", "at": time.time()}
                    self.save()
                yield ok("Sloop will ask again after the code has grown more.")
            elif cmd == "say":
                text = " ".join(args).strip()
                if not text:
                    raise ValueError("say what?")
                m = re.match(r"^#?(q\d+)[:\s]+(.*)$", text, re.S | re.I)
                if m:
                    yield ok(self.answer(m.group(1).lower(), m.group(2).strip()))
                elif self.st["pending"]:
                    yield ok(self.answer(None, text))
                else:
                    yield from self.converse(self.agents["planner"], text)
            elif cmd == "steer":
                if len(args) not in (2, 3) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", args[0]) or not args[1].strip():
                    raise ValueError("Missing planner message or invalid client ID.")
                if len(args) == 3:
                    from .briefing import require_current_draft
                    try:
                        require_current_draft(self.repo, args[2])
                    except ValueError as exc:
                        yield dict(ok=False, msg=str(exc), stale_advice=True)
                        return
                yield from self.converse(self.agents["planner"], args[1], client_id=args[0])
            elif cmd == "msg":
                if len(args) < 2:
                    raise ValueError("usage: @<agent> <message>")
                yield from self.converse(self.find_agent(args[0]), " ".join(args[1:]))
            elif cmd == "followup":
                if len(args) < 2 or not " ".join(args[1:]).strip():
                    raise ValueError("usage: followup <question id> <message>")
                yield from self.converse(self.agents["planner"], " ".join(args[1:]).strip(), qid=args[0].lstrip("#"))
            elif cmd == "tell":
                targets = self.find_agents(args[0])
                with self.lock:
                    for x in targets:
                        self.st["tells"].setdefault(x.id, []).append(" ".join(args[1:]))
                    self.save()
                yield ok("Queued for " + ", ".join(x.label for x in targets) + " (with their next task).")
            elif cmd == "note":
                added = self.add_note(" ".join(args))
                yield ok(f"Added {added} rule{'s' if added != 1 else ''} to NOTES.md; every agent re-reads it with its next task.")
            elif cmd == "orders":
                os_ = [f"{o['id']}: {self.order_text(o)}" for o in self.st["orders"] if o["active"]]
                yield ok("\n".join(os_) or "No standing orders.")
            elif cmd == "cancel":
                yield ok(self.cancel_order(args[0]))
            elif cmd == "order":
                o = json.loads(args[0]) if args else {}
                if not isinstance(o, dict):
                    raise ValueError("expected an order as JSON")
                when = " ".join(str(o.get("when") or "").split()) or None
                oid = self.add_order(when, o.get("event") or None, str(o.get("then", "notify")).lower(),
                                     milestone=o.get("milestone"), by="you", replaces=o.get("replaces"))
                yield ok(f"Added standing order {oid}." + (f" It replaces {o['replaces']}." if o.get("replaces") else ""))
            elif cmd == "ack":
                with self.lock:
                    o = next((x for x in self.st["orders"] if x["id"].lower() == args[0].lower()), None)
                    if not o:
                        raise ValueError(f"no order {args[0]}")
                    o["acked"] = True
                    self.save()
                yield ok("OK.")
            elif cmd == "cancel_generation":
                yield ok(self.cancel_generation(args[0]))
            elif cmd == "slides":
                if not self.record_on():
                    raise ValueError("the slides need a project record (research/MILESTONES.md)")
                fresh = bool(args and args[0] == "--fresh")
                msg_args = args[1:] if fresh else args
                self.request_slides("you asked to regenerate" if fresh else "you asked", " ".join(msg_args),
                                    fresh=fresh, human=True)
                yield ok("The reporter is regenerating the slides from scratch." if fresh
                         else ("The reporter will update the slides" + (" with your change." if msg_args else ".")))
            elif cmd == "story_save":
                if not self.record_on():
                    raise ValueError("the story contract needs a project record (research/MILESTONES.md)")
                text = args[0] if args else ""
                probs = story_problems(text)
                if probs:
                    raise ValueError(" ".join(probs))
                write_story(self.repo, text, human_edited=True, strict=True)
                self.request_slides("you edited the story", fresh=True, human=True)
                yield ok("Saved the story contract and queued a fresh slides update.")
            elif cmd == "note_remove":
                if len(args) >= 2 and args[0] == "paused":
                    yield ok(self.remove_note(int(args[1]), which="paused"))
                else:
                    yield ok(self.remove_note(int(args[0])))
            elif cmd == "note_edit":
                yield ok(self.edit_note(int(args[0]), " ".join(args[1:])))
            elif cmd == "note_toggle":
                yield ok(self.toggle_note(args[0], int(args[1])))
            elif cmd == "notes_replace":
                yield ok(self.replace_notes(args[0] if args else ""))
            elif cmd == "untell":
                a, n = self.find_agent(args[0]), int(args[1])
                with self.lock:
                    q = self.st["tells"].get(a.id, [])
                    if not 1 <= n <= len(q):
                        raise ValueError(f"no queued message {n} for {a.label}")
                    # A delivery or another withdrawal may have shifted the queue since the page rendered.
                    if len(args) > 2 and q[n - 1] != args[2]:
                        raise ValueError("The pending instruction changed. Check the current queue.")
                    q.pop(n - 1)
                    self.save()
                yield ok(f"Withdrawn; {a.label} won't get it.")
            elif cmd == "proposals":
                ps = [p for p in self.st.get("proposals", []) if p["status"] == "pending"]
                yield ok("\n\n".join(f"{p['id']} (from checkpoint c{p['checkpoint']:02d}):\n{p['why']}" for p in ps)
                         or "No open milestone proposals.")
            elif cmd in ("approve", "reject"):
                yield ok(self.decide_proposal(args[0], cmd == "approve", " ".join(args[1:]).strip()))
            elif cmd == "record_edit":
                yield ok(self.record_edit(json.loads(args[0])))
            elif cmd == "record_change":
                yield ok(self.human_change(json.loads(args[0])))
            elif cmd == "restart":
                a = self.find_agent(args[0])
                with self.lock:
                    self.st["agents"][a.id]["fresh"] = True
                    self.st["agents"][a.id]["compact"] = False
                    self.save()
                yield ok(f"{a.label}'s context resets before its next task.")
            elif cmd == "respawn":
                a = self.find_agent(args[0])
                yield ok(self.respawn_agent(a))
            elif cmd == "term_pick":  # term_pick <agent> <option index> <sig>: answer the menu in its terminal
                yield ok(self.term_pick(args[0], int(args[1]), args[2] if len(args) > 2 else ""))
            elif cmd in ("review_retry", "review_respawn", "review_skip"):
                action = cmd.split("_", 1)[1]
                eid = args[0] if args else ""
                yield ok(self.resolve_review_error(eid, action))
            elif cmd == "wake":
                if (self.st.get("code_cleanup") or {}).get("stage") == "drain":
                    raise ValueError("the refactor needs confirmed job completion")
                tid = args[0] if args else next((t for t in self.active_teams() if self.team(t).get("wait")), None)
                if not tid or not self.team(tid).get("wait"):
                    raise ValueError("no team has a background job running")
                self.wakes.setdefault(tid, threading.Event()).set()
                yield ok(f"Ending {team_name(tid)}'s wait; its coder gets its next task.")
            elif cmd in ("rollback", "rollback-preview"):
                k = int(args[0].lower().lstrip("c"))
                if len(args) > 1 and args[1] != self.st["run_id"]:
                    raise ValueError("The run has changed. Select a checkpoint from the current run.")
                if not any(c["id"] == k and c.get("tag") for c in self.st["checkpoints"]):
                    raise ValueError(f"no tagged checkpoint c{k:02d}")
                target = next(c for c in self.st["checkpoints"] if c["id"] == k)
                if len(args) > 2 and args[2] != (target.get("event_id") or ""):
                    raise ValueError("The selected checkpoint has changed. Refresh the Feed.")
                cp = self.st.get("checkpoint")
                if cp and cp.get("stage") not in ("merge", "rollback"):
                    raise ValueError("a checkpoint is in progress; try again when it's done")
                sha, _, jobs, decisions = self.rollback_preview(k)
                if cmd == "rollback-preview":
                    affected = [str(d.get("line") or d.get("answer") or d.get("why") or d.get("kind"))[:180]
                                for d in decisions[:6]]
                    tasks = [f"{team_name(job['team'])} · {job['directive']} · {job['wait'].get('target')}" for job in jobs]
                    yield ok("\n".join([f"Restore {sha[:10]}. {len(decisions)} later decisions or pending edits "
                                        "will be saved for manual recovery.", *affected,
                                        f"{len(jobs)} external jobs may keep running. Sloop will detach their watches.",
                                        *tasks]))
                    return
                self.request_checkpoint(f"the human requested rollback to checkpoint c{k:02d}", stage="rollback",
                                        rollback_to=k, rollback_event=target.get("event_id"), rollback_sha=sha)
                yield ok(f"Rolling back to c{k:02d} once the teams finish their current steps, then re-planning.")
            elif cmd == "cancel-swarm":
                self.clear_swarm_auth("Cancelled by user", args[0])
                yield ok("Pending swarm cancelled.")
            elif cmd == "swarm":
                if (self.st.get("code_cleanup") or {}).get("mode") == "refactor":
                    raise ValueError("wait for the refactor to finish before starting a swarm")
                # Direct human/CLI swarm trigger: `swarm <tid> <json_or_goal>`
                tid = args[0] if args else cfg.LEAD
                raw = " ".join(args[1:]).strip() if len(args) > 1 else ""
                if raw.startswith("{"):
                    spec = json.loads(raw)
                else:
                    spec = {"goal": raw or "Swarm exploration"}
                if tid not in self.st["teams"] or not self.team(tid).get("active"):
                    raise ValueError(f"{team_name(tid)} is not active")
                if not self.can_parallel():
                    raise ValueError("swarm exploration requires a git repository with at least one commit on a branch")
                t = self.team(tid)
                if t.get("mode") == "confirmation":
                    raise ValueError(f"{team_name(tid)} is confirming a frozen candidate. Assign exploration first.")
                if t.get("swarm") or t.get("pending_swarm"):
                    raise ValueError(f"{team_name(tid)} already has an active or queued swarm")
                with self.lock:
                    spec = {
                        "goal": str(spec.get("goal") or t.get("title") or t.get("workstream") or "Swarm exploration"),
                        "explorers": spec.get("explorers"),
                        "max_rounds": spec.get("max_rounds"),
                        "model_strategy": spec.get("models") or spec.get("model_strategy"),
                        "max_local_heavy": spec.get("max_local_heavy"),
                        "approaches": spec.get("approaches") if isinstance(spec.get("approaches"), list) else [],
                        "dev_eval": str(spec.get("dev_eval") or ""),
                        "held_out": str(spec.get("held_out") or ""),
                        "authorized_by": "human_cmd",
                    }
                    if not queue_swarm(self, tid, spec, direct=True):
                        raise ValueError("team no longer eligible")
                yield ok(f"Queued swarm exploration on {team_name(tid)}.")
            elif cmd == "log":
                n = int(args[0]) if args else 40
                with self.lock:
                    lines = [f"{time.strftime('%H:%M:%S', time.localtime(t))} {m}" for t, m in list(self.events)[-n:]]
                yield ok("\n".join(lines))
            else:
                raise ValueError(f"unknown command '/{cmd}' (try /help)")
        except (ValueError, IndexError) as e:
            yield {"ok": False, "msg": str(e) or "bad arguments"}
        except Exception as e:
            cfg.log.error("command %s failed:\n%s", cmd, traceback.format_exc())
            yield {"ok": False, "msg": f"error: {e}"}

    def console(self) -> None:
        from .cli import HELP_TEXT, format_response, parse_input
        while True:
            line = sys.stdin.readline()
            if not line:
                return
            line = line.strip()
            if not line:
                continue
            cmd, args = parse_input(line)
            if cmd == "help":
                print(HELP_TEXT, flush=True)
                continue
            if cmd == "rollback" and "--yes" not in args:
                print("rollback resets the branch: repeat it with --yes to confirm", flush=True)
                continue
            args = [x for x in args if x != "--yes"]

            def run(cmd=cmd, args=args):
                for r in self.handle(cmd, args):
                    print(format_response(r), flush=True)
            if cmd in ("say", "msg"):
                threading.Thread(target=run, daemon=True).start()
            else:
                run()

    def start_server(self) -> None:
        sp = sock_path(self.repo)
        if sp.exists():
            sp.unlink()
        loop = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    req = json.loads(self.rfile.readline() or b"{}")
                    via = req.get("via")
                    if isinstance(via, str) and via and req.get("cmd") not in ("status", "state"):
                        loop.ev(f"from your {via[:20]}: " + " ".join(
                            [str(req.get("cmd", ""))] + [str(a) for a in req.get("args", [])])[:200])
                    for r in loop.handle(req.get("cmd", ""), list(req.get("args", []))):
                        self.wfile.write((json.dumps(r) + "\n").encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, json.JSONDecodeError):
                    pass

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self.server = Server(str(sp), Handler)
        os.chmod(sp, 0o600)
        self.sock_ino = sp.stat().st_ino
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        info = state_dir() / f"{loop_key(self.repo)}.json"
        save_json(info, {"repo": str(self.repo), "pid": os.getpid(), "sock": str(sp), "started": time.time()})
        os.chmod(info, 0o600)

    def stop_server(self) -> None:
        sp, info = sock_path(self.repo), state_dir() / f"{loop_key(self.repo)}.json"
        try:
            if self.sock_ino and sp.stat().st_ino == self.sock_ino:
                sp.unlink()
        except OSError:
            pass
        try:
            if json.loads(info.read_text()).get("pid") == os.getpid():
                info.unlink()
        except (OSError, ValueError):
            pass
        if self.server:
            try:
                self.server.shutdown()
                self.server.server_close()
            except OSError:
                pass
