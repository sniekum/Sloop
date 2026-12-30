"""Reporter management and background Overview Slides / Brief / Plain refresh workers for Loop."""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback

from . import config as cfg, slides_update
from .briefing import generate_briefing, generate_status, is_briefing_busy, read_live_briefing_settings, status_due
from .herdr import HerdrError, herdr
from .plain import generate_plain, is_plain_busy, read_live_plain_settings
from .record import milestones_diff
from .slides import run_slides_pipeline, slides_err_file, slides_reviewer_model
from .slides_lint import lint_summary
from .util import Agent, jsonl_dicts, read_text, save_json, section, strip_markers


class _DeckCanceled(Exception):
    """Raised inside reporter_turn when the user stops the in-flight slides update."""


def _loop_attr(name: str, default):
    mod = sys.modules.get("sloop.loop")
    return getattr(mod, name, default) if mod is not None else default


class SlidesMixin:
    # ── slides ──
    def ensure_reporter(self) -> Agent:
        cfg.reload_if_changed()
        spec = cfg.resolve_role_spec("reporter")
        want_kind = spec["kind"]
        want_args = list(spec.get("args") or [])
        old_pane = None
        old_kind_changed = False
        with self.lock:
            old = self.st["agents"].get("reporter")
            kind_changed = bool(old) and old.get("kind") != want_kind
            args_changed = bool(old) and not kind_changed and (
                (old.get("args") is not None and list(old.get("args") or []) != want_args)
                or (old.get("args") is None and bool(getattr(cfg, "REPORTER_MODEL", "")))
            )
            if kind_changed or args_changed:
                old_pane = old.get("pane")
                old_kind_changed = kind_changed
                del self.st["agents"]["reporter"]
                self.agents.pop("reporter", None)
                if kind_changed:
                    self.ev(f"the reporter is now {want_kind} instead of {old.get('kind')}; closing old pane "
                            f"'{old.get('name')}' and restarting")
                else:
                    self.ev(f"restarting reporter ({want_kind}) with updated model settings")
            if "reporter" not in self.st["agents"]:
                name = f"{self.st['prefix']}-reporter" + (f"-{want_kind}" if old_kind_changed else "")
                self.st["agents"]["reporter"] = {"name": name, "kind": want_kind, "args": want_args,
                                                 "role": "reporter", "team": None, "fresh": True, "compact": False,
                                                 "turns": 0, "turns_since_reset": 0, "turns_since_compact": 0,
                                                 "pane": None}
                self.save()
            self.rebuild_agents()
        if old_pane:
            try:
                _loop_attr("herdr", herdr)("pane", "close", str(old_pane))
            except HerdrError:
                pass
        a = self.agents["reporter"]
        self.ensure_group([a], f"loop:{self.st['prefix']}:reporter", self.repo)
        return a

    def request_slides(self, reason: str, request: str = "", fresh: bool = False, human: bool = False,
                       after_plain: bool = False) -> None:
        """Queue a slides update. `after_plain` (a checkpoint's update): wait until the briefing round that this
        checkpoint starts has rewritten the plain words, which the reporter writes from (at most
        SLIDES_PLAIN_WAIT_SEC). Call it just before request_briefing()."""
        with self.lock:
            r = {"t": time.time(), "reason": reason, "request": request.strip()[:4000], "fresh": bool(fresh),
                 "human": bool(human)}
            if after_plain and read_live_plain_settings() and self.record_on():
                r.update(wait_brief=self.brief_req_n + 1, pid=os.getpid())
            self.st.setdefault("deck_requests", []).append(r)
            self.save()
        self.deck_wake.set()

    def deck_ready(self, r: dict) -> bool:
        """Whether a queued slides update can start: it isn't waiting for plain words, or they're done, or it has
        waited SLIDES_PLAIN_WAIT_SEC, or it was queued by an earlier loop process."""
        w = r.get("wait_brief")
        return (not w or r.get("pid") != os.getpid() or self.brief_done_n >= w
                or time.time() - float(r.get("t") or 0) >= float(getattr(cfg, "SLIDES_PLAIN_WAIT_SEC", 900)))

    def cancel_generation(self, kind: str) -> str:
        if kind == "plain":
            self.plain_cancel.set()
            return "Canceling milestone summaries."
        if kind != "slides":
            raise ValueError("Unknown generation type.")
        with self.lock:
            self.st["deck_requests"] = []
            target = None
            if self.deck_busy:
                self.deck_cancel.set()
                target = self.deck_target
            self.save()
        if target and not self.held(target):
            # Only the reporter prompt for this update, never another agent or a held terminal.
            _loop_attr("herdr", herdr)("agent", "send-keys", target.name, "esc")
        return "Canceling slide generation."

    def deck_worker(self) -> None:
        while not self.exiting.is_set():
            self.deck_wake.wait(5)
            self.deck_wake.clear()
            reqs_q = self.st.get("deck_requests") or []
            has_human = any(r.get("human") for r in reqs_q)
            if self.stop_req.is_set() or not reqs_q or not self.record_on() or (self.st.get("paused") and not has_human):
                continue
            if not any(self.deck_ready(r) for r in reqs_q):   # a checkpoint's update waits for the plain words
                continue
            with self.lock:
                if not self.st.get("deck_requests"):
                    continue  # canceled while checking readiness
                reqs, self.st["deck_requests"] = self.st["deck_requests"], []
                self.deck_cancel.clear()
                self.deck_thread = threading.current_thread()
                self.deck_busy = True
                self.deck_stage = "writing"
                self.deck_reviewer = ""
                self.deck_progress = {}
                self.save()
            try:
                self.update_slides(reqs)
            except _DeckCanceled:
                self.ev("Slide generation canceled.")
            except Exception as e:
                cfg.log.error("slides:\n%s", traceback.format_exc())
                self.alert(f"the reporter couldn't update the slides: {e}", notify=False)
            finally:
                with self.lock:
                    self.deck_busy = False
                    self.deck_thread = self.deck_target = None
                    self.deck_stage = ""
                    self.deck_reviewer = ""
                    self.deck_progress = {}
                    self.save()

    def request_advice(self, reason: str) -> None:
        # Never count a focused update toward the plain-language barrier for slides.
        with self.lock:
            self.advice_trigger = reason
        self.brief_wake.set()

    def request_briefing(self, reason: str) -> None:
        auto, _ = read_live_briefing_settings()
        if not auto and not read_live_plain_settings():
            return
        with self.lock:
            self.brief_trigger = reason
            self.brief_req_n += 1
        self.brief_wake.set()

    def plain_round_done(self, n: int) -> None:
        """A briefing round (brief, then plain words) finished or was skipped: release the slides that waited on it."""
        with self.lock:
            self.brief_done_n = max(self.brief_done_n, n)
        self.deck_wake.set()

    def status_worker(self) -> None:
        """Run independently so checkpoints, milestone rewrites and slides never wait on a status update."""
        started = time.time()
        while not self.exiting.wait(5):
            if self.stop_req.is_set() or self.st.get("paused"):
                continue
            try:
                if status_due(self.repo, started):
                    generate_status(self.repo, trigger="timer", loop_started=started, is_stopped=self.exiting.is_set)
            except Exception as e:
                self.ev(f"Current status update skipped ({e})")
                self.exiting.wait(60)

    def briefing_worker(self) -> None:
        """Background daemon thread: after checkpoints, refreshes the read-only Project Brief, then the Explorer's
        plain words (sloop/plain.py) for the parts of the record that changed."""
        while not self.exiting.is_set():
            if not self.brief_wake.wait(1.0):
                continue
            if self.exiting.wait(0.6):  # combine nearby completions from independent teams
                return
            if is_briefing_busy(self.repo):
                continue
            with self.lock:
                if (not self.brief_trigger and self.st.get("checkpoint")
                        and not any(q.get("scientific") and not q.get("answered")
                                    for q in self.st.get("pending", []))):
                    continue  # don't read a half-written plan or duplicate an imminent checkpoint update
                self.brief_wake.clear()
                focused = not self.brief_trigger
                trigger = self.brief_trigger or self.advice_trigger
                self.brief_trigger = self.advice_trigger = ""
                n = self.brief_req_n
            if not trigger:
                continue
            try:
                self.briefing_round(trigger, focused=focused)
            finally:
                if not focused:
                    self.plain_round_done(n)

    def briefing_round(self, trigger: str, *, focused=False) -> None:
        """A full checkpoint supersedes any queued assessment for earlier steps."""
        auto, _ = read_live_briefing_settings()
        if auto:
            try:
                res = generate_briefing(
                    self.repo, trigger=trigger, focused=focused,
                    on_proc=lambda p: setattr(self, "brief_proc", p),
                    is_stopped=lambda: self.exiting.is_set(),
                )
                if res.get("deferred") or res.get("superseded"):
                    # A step that finished during a full write still needs the checkpoint narrative.
                    # A newer checkpoint takes priority. Don't repeat the plain-language pass here.
                    with self.lock:
                        if not self.brief_trigger:
                            if focused:
                                self.advice_trigger = self.advice_trigger or trigger
                            else:
                                self.brief_trigger = trigger
                            self.brief_wake.set()
                    return
                elif res.get("error") or res.get("advice_error"):
                    self.ev(f"Brief update incomplete ({res.get('error') or res.get('advice_error')})")
                elif res.get("text") or res.get("assessment"):
                    self.ev(f"{'Strategic assessment' if focused else 'Project Brief'} updated ({trigger})")
            except Exception as e:
                self.ev(f"Project Brief skipped ({e})")
            finally:
                self.brief_proc = None
        if focused:
            return
        if self.exiting.is_set() or not read_live_plain_settings() or is_plain_busy(self.repo) \
                or not self.record_on():
            return
        self.plain_cancel.clear()
        try:
            res = generate_plain(self.repo, trigger=trigger,
                                 is_stopped=lambda: self.exiting.is_set() or self.plain_cancel.is_set())
            if res.get("written") or res.get("error"):
                self.ev(f"Research Record summaries: {res.get('written', 0)} rewritten"
                        + (f", {res['sent_back']} sent back by the reviewer" if res.get("sent_back") else "")
                        + (f" ({res['error'][:120]})" if res.get("error") else ""))
        except Exception as e:
            self.ev(f"Plain words skipped ({e})")

    def update_slides(self, reqs: list) -> None:
        self._check_deck_cancel()
        vs = jsonl_dicts(self.p.deck_versions)
        has_baseline = bool(self.p.deck.exists() and vs and slides_update.baseline(
            self.p, read_text(self.p.deck), vs[-1].get("v", 0)))
        incremental = (any(r.get("human") for r in reqs) or has_baseline) and not any(
            r.get("request") or r.get("fresh") for r in reqs)
        if incremental and slides_update.current(self.repo):
            self.ev("The slides are up to date.")
            return
        a = self.ensure_reporter()
        self._check_deck_cancel()
        with self.lock:
            self.st["deck_seq"] = self.st.get("deck_seq", 0) + 1
            n = self.st["deck_seq"]
            self.save()
        requests = [r["request"] for r in reqs if r.get("request")]
        reasons = [r["reason"] for r in reqs]
        rebuild = any(r.get("fresh") for r in reqs)
        if rebuild:
            with self.lock:
                if "reporter" in self.st["agents"]:
                    self.st["agents"]["reporter"]["fresh"] = True
                    self.save()
        reviewer, _, _ = _loop_attr("slides_reviewer_model", slides_reviewer_model)(a.kind)

        def on_stage(stage_name: str, rev_name: str, rnd: int, info: dict = None) -> None:
            with self.lock:
                self.deck_stage = stage_name
                if rev_name:
                    self.deck_reviewer = rev_name
                if isinstance(info, dict):
                    self.deck_progress = dict(info)
                self.save()

        def story_step(ctx: dict) -> None:
            scard = self.p.slides / f"u{n:03d}-story.task.md"
            sout = self.p.slides / f"u{n:03d}-story.report.md"
            self.marker_turn(
                a, scard,
                lambda f: self.reporter_story_card(
                    a, f, requests, sout,
                    story_needed=ctx["story_needed"], story_reason=ctx["story_reason"], rebuild=ctx["rebuild"],
                ),
                sout, "STORY", "UNCHANGED", "planning the slides storyline",
            )

        def html_step(ctx: dict) -> tuple:
            draft = ctx["draft_file"]
            rnd = ctx["round"]
            if ctx.get("lint_fix"):
                card, out = self.p.slides / f"u{n:03d}-lint.task.md", self.p.slides / f"u{n:03d}-lint.report.md"
                lbl = "fixing automatic slide checks"
            elif rnd == 0:
                card, out = self.p.slides / f"u{n:03d}.task.md", self.p.slides / f"u{n:03d}.report.md"
                lbl = "regenerating the slides" if ctx["rebuild"] else "updating the slides"
            else:
                card, out = self.p.slides / f"u{n:03d}-r{rnd}.task.md", self.p.slides / f"u{n:03d}-r{rnd}.report.md"
                lbl = "revising the slides"
            if ctx.get("update_prompt"):
                _, _, bad = self.marker_turn(
                    a, card, lambda f: ctx["update_prompt"] + "\n\n" + "\n".join(self.write_block(
                        a, out, "DECK", ["Only the fenced change list and edited slides described above."])),
                    out, "DECK", "UNCHANGED", lbl,
                )
                return read_text(out), "", "Missing slide update report." if bad else ""
            draft.write_text(ctx["draft"] or ctx["before"])
            self.marker_turn(
                a, card,
                lambda f: self.reporter_card(
                    a, f, requests, out, rebuild=ctx["rebuild"],
                    review_feedback=ctx["review"], critic_feedback=ctx["critic_feedback"],
                    story_needed=ctx["story_needed"], story_reason=ctx["story_reason"],
                    lint_feedback=ctx.get("lint_feedback", ""), draft=draft,
                ),
                out, "DECK", "UNCHANGED", lbl,
            )
            after = read_text(draft)
            note = strip_markers(section(read_text(out), "For the human"))[:3000]
            return after, note, ""

        res = run_slides_pipeline(
            self.repo,
            rebuild=rebuild,
            requests=requests,
            reasons=reasons,
            writer_name="",
            reviewer=reviewer,
            story_step=story_step if getattr(cfg, "SLIDES_STORY", True) else None,
            html_step=html_step,
            on_stage=on_stage,
            on_feed=self.feed_add,
            is_stopped=lambda: self.exiting.is_set() or self.stop_req.is_set() or self.deck_cancel.is_set(),
            incremental=incremental,
            write_draft_for_review=True,
            draft_path=self.p.slides / f"u{n:03d}.draft.html",
        )
        if not res.get("ok"):
            if res.get("error"):
                save_json(slides_err_file(self.repo), {"t": time.time(), "error": res["error"]})
                self.ev(res["error"])
            elif res.get("unchanged"):
                self.ev("the reporter left the slides as they were")
            return
        slides_err_file(self.repo).unlink(missing_ok=True)
        if res.get("unchanged"):
            self.ev("The slides are up to date.")
            return
        entry = res["entry"]
        ver = res["v"]
        review = res.get("review")
        sent_back = res.get("sent_back", 0)
        rev_msg = (f"; reviewed by {review['reviewer']}"
                   + (f" ({sent_back} revision{'s' if sent_back != 1 else ''})" if sent_back else "")
                   + ("" if review.get("pass") else ", flagged")) if review else ""
        checks = lint_summary(res["lint"])
        self.ev(f"the reporter updated the slides (version {ver}: {len(entry['changed'])} changed, "
                f"{len(entry['added'])} new, {len(entry['removed'])} removed{rev_msg})"
                + (f"; checks: {checks}" if checks else ""))

    def record_summary(self) -> dict:
        if not self.record_on():
            return {"on": False}
        counts: dict = {}
        for c in self.load_claims().values():
            counts[c.get("status", "?")] = counts.get(c.get("status", "?"), 0) + 1
        hyps = list(self.load_hypotheses().values()) if hasattr(self, "load_hypotheses") else []
        revisions = [(t.get("t") or 0, h["id"], t) for h in hyps for t in h.get("transitions", [])
                     if not t.get("retrospective") and t.get("interpretation") != "Opened hypothesis" and
                     (t.get("interpretation") or t.get("observation"))]
        latest = None
        if revisions:
            _, hid, tr = max(reversed(revisions), key=lambda x: x[0])
            latest = dict(id=hid, eid=tr.get("eid"), status=tr.get("status"),
                          why=(tr.get("interpretation") or tr.get("observation"))[:260])
        h_counts: dict = {}
        h_live, historical = [], 0
        for h in hyps:
            if (h.get("transitions") or [{}])[-1].get("retrospective"):
                historical += 1
                continue
            st = str(h.get("status") or "active").lower()
            h_counts[st] = h_counts.get(st, 0) + 1
            if st in ("favored", "active", "weakened"):
                h_live.append({"id": h["id"], "status": st, "scope": h.get("scope", ""), "statement": h.get("statement", "")[:180]})
        h_order = {"favored": 0, "active": 1, "weakened": 2}
        h_live.sort(key=lambda x: (h_order.get(x["status"], 9), x["id"]))
        return {"on": True, "milestones": [{k: m[k] for k in ("id", "title", "status")} for m in self.milestones()],
                "claims": counts, "pending": len(self.pending_record()),
                "hypotheses": {"total": len(hyps), "historical": historical, "counts": h_counts, "active": h_live[:5], "active_count": len(h_live), "latest": latest},
                "proposals": [dict({k: p[k] for k in ("id", "checkpoint", "why", "plain_why") if k in p},
                                   changes=milestones_diff(p.get("base", ""), p.get("text", "")))
                              for p in self.st.get("proposals", [])
                              if p["status"] == "pending"]}

