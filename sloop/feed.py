"""Research Feed rendering, checkpoint history summaries, structured decision options, and Welcome-Back Delta briefings."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import config as cfg
from .gitops import git, is_git
from .record import ResultLinks, parse_milestones
from .history import Timeline, published, result_ids
from .summary_util import summary_sentence
from .util import (
    Paths,
    clip_words,
    directive_plain,
    heading_body,
    jsonl_dicts,
    load_json,
    mtime,
    read_marker,
    read_text,
    rel,
    section,
    strip_markers,
    team_of,
    team_name,
)

_feed_cache: dict = {}
_cp_list_cache: dict = {}


def _feed_rows(snapshot):
    """Pair answers before pagination, without annotating the shared evidence or cached files."""
    rows, asked = [], {}
    for n, source in enumerate(snapshot.feed):
        e = dict(source, n=n, event_ref=snapshot.timeline.refs[n])
        if n in snapshot.timeline.displaced:
            e["rolled_back"] = True
        identity = (e.get("run"), e.get("id"))
        if e.get("kind") == "question":
            asked[identity] = e
        elif e.get("kind") in ("answer", "question_returned"):
            q = asked.pop(identity, None)
            if q is not None:
                q["thread"] = e.get("thread") or []
                if e["kind"] == "question_returned":
                    q["returned_to_agent"] = True
                else:
                    q["answer"], q["answered_t"] = e.get("answer"), e.get("t")
                continue
        rows.append(e)
    return rows


def _feed_page(rows, limit, before, after, around):
    """Newest first. Adjacent pages exclude their boundary even after new events arrive."""
    start, end = 0, min(limit, len(rows))
    ref = before or after or around
    if ref:
        at = next((i for i, e in enumerate(rows) if ref in (e["event_ref"], f"event:{e['n']}")), None)
        if at is None:
            return dict(entries=[], more=False, newer=False, cursor_missing=True, offset=0)
        if after:
            start, end = max(0, at - limit), at
        else:
            start = at + 1 if before else max(0, at - limit // 2)
            end = min(len(rows), start + limit)
    return dict(entries=rows[start:end], more=end < len(rows), newer=start > 0, offset=start)


def _decorate(entries, snapshot):
    """Only resolve titles, receipts, reviews and result previews for the requested page."""
    p = snapshot.p
    eligible = {e["n"]: e for e in snapshot.events}
    links = ResultLinks(p, snapshot.rows, snapshot=snapshot)
    outcomes = {(e.get("run"), o["eid"]): o for e in snapshot.feed if e.get("kind") == "checkpoint"
                for o in e.get("outcomes", []) if o.get("eid")}
    titles = {}

    def title(d, tid):
        if (d, tid) not in titles:
            titles[(d, tid)] = directive_plain(p.root, d, tid).get("title")
        return titles[(d, tid)]

    for e in entries:
        if e.get("record_ids") or e.get("eid"):
            e["receipts"] = [outcomes.get((e.get("run"), eid), {"outcome": "pending"})
                             for eid in e.get("record_ids") or [e.get("eid")]]
        if e.get("kind") == "step":
            label = title(e.get("directive"), e.get("team"))
            if label:
                e["plain"] = label
            final = eligible.get(e["n"])
            if not final:
                continue
            e["in_story"] = True
            for key in ("objections", "corrections"):
                if final.get(key):
                    e[key] = final[key]
            poe = []
            for rid in links.preview(final, 4, include_disputed=True):
                r = links.rows[rid]
                if r and (r.get("hypothesis") or r.get("expected") or r.get("metrics")):
                    m = r.get("metrics")
                    poe.append(dict(id=str(rid), mode=r.get("mode"), review_status=snapshot.reviews.get(rid),
                                    planner_citations=links.citations.get(rid, []),
                                    hypothesis=str(r.get("hypothesis") or "")[:300],
                                    expected=str(r.get("expected") or "")[:300],
                                    metrics=(json.dumps(m) if isinstance(m, (dict, list)) else str(m or ""))[:240],
                                    notes=str(r.get("notes") or "")[:300]))
            if poe:
                e["poe"] = poe
        elif e.get("kind") == "checkpoint" and e.get("teams"):
            teams = e["teams"] = dict(e["teams"])
            for tid, w in teams.items():
                if isinstance(w, dict) and title(w.get("directive"), tid):
                    teams[tid] = dict(w, plain=title(w.get("directive"), tid))


def feed_view(repo: Path, team: str = "", kind: str = "", milestone: str = "", limit: int = 60, *,
              query: str = "", since: float | None = None, before=None, after=None, around=None, snapshot=None) -> dict:
    """Return a bounded window of the full Research Feed, anchored by a public event reference."""
    from .evidence import EvidenceSnapshot
    paths = Paths(repo)
    files = (paths.feed, paths.results, paths.claims, paths.hypotheses, paths.root / "recall" / "reviews.json")
    key = tuple((mtime(f), f.stat().st_size if f.exists() else 0) for f in files)
    if snapshot is None:
        # Cache only the raw inputs. Recheck reviews, rollback and registration at every request.
        hit = _feed_cache.get(str(paths.feed))
        if not hit or hit[0] != key:
            hit = _feed_cache[str(paths.feed)] = (key, jsonl_dicts(paths.feed), jsonl_dicts(paths.results))
        snapshot = EvidenceSnapshot(paths, feed=hit[1], rows=hit[2])
    rows = _feed_rows(snapshot)
    teams = sorted({e["team"] for e in rows if e.get("team")})
    want = cfg.FEED_KINDS.get(kind, ())

    terms = query.casefold().split()[:12]
    reviewed = {e["n"]: e for e in snapshot.events} if terms else {}

    def keep(e):
        k = e.get("kind")
        if kind == "issues" and not (e.get("rolled_back") or e.get("result_conflicts") or
                e.get("single_reviewed") or k == "rollback" or e.get("status") == "NEEDS_HUMAN" or
                any(v and v != "OK" for v in (e.get("verdicts") or {}).values())):
            return False
        if terms:
            text = json.dumps([e, reviewed.get(e["n"], {}).get("objections")], ensure_ascii=False).casefold()
            if not all(term in text for term in terms):
                return False
        if k in ("checkpoint", "rollback"):
            return not want or k in want or kind in ("steps", "swarms", "questions")
        if want and k not in want and not (kind == "decisions" and e.get("answered_t") is not None):
            return False
        if team and e.get("team") != team and team_of(e.get("agent")) != team:
            return False
        if milestone and e.get("milestone") != milestone:
            return False
        return True

    rows = [e for e in rows if keep(e)]
    limit = max(1, min(int(limit or 60), 500))
    ms = parse_milestones(read_text(Path(repo) / cfg.RECORD_DIR / "MILESTONES.md"))
    coverage = {"expected": 0, "context": 0, "unknown": 0}
    # Count matching entries before pagination. A first visit has no saved boundary.
    new_count = 0
    for event in rows:
        if since is not None and (event.get("t") or 0) > since:
            new_count += 1
        if event.get("kind") == "step":
            coverage[(event.get("assignment") or {}).get("kind") or "unknown"] += 1
    page = _feed_page(rows[::-1], limit, before, after, around)
    _decorate(page["entries"], snapshot)
    if around:
        target = next((e for e in page["entries"] if e.get("in_story") and e["event_ref"] == around), None)
        if target and target.get("results"):
            target["tests"] = _step_tests(snapshot, target)
    return dict(page, revision=key, assignment_coverage=coverage, new_count=new_count,
                newest=rows[-1].get("t") if rows else 0,
                timeline_warning=" ".join(snapshot.timeline.warnings.values()), teams=teams,
                milestones={m["id"]: m["title"] for m in ms}, total=len(snapshot.feed), matching=len(rows))


def _step_tests(snapshot, entry):
    """Fetch measurements only on opening a report. Never borrow a later step's controls."""
    from .record import experiments_view, experiment_groups
    from .comparisons import table_sample, metric_facts
    rows = [r for r in experiments_view(snapshot.p.repo, snapshot=snapshot)
            if (snapshot.owners.get(r["id"]) or {}).get("event_ref") == entry["event_ref"]]
    out = []
    for key, group in experiment_groups(rows).items():
        if len(group) < 2 or not key.startswith("cg:"):
            continue
        fields = ("id", "arm", "is_baseline", "comparison_role", "primary_metric", "paired_metrics",
                  "unit", "units", "denominator", "eligible", "ranking_unknown", "limit_conflict",
                  "comparison_limits", "evidence_status", "review_status", "group_key")
        picked = table_sample(group)
        out.append(dict(total=len(group), rows=[dict({k:r[k] for k in fields if k in r},
                                                      metrics=metric_facts(r)) for r in picked]))
    return out


def _checkpoint_headline(digest: str, teams: list, record: list, plan: str) -> str:
    """One-line plain summary preview for a collapsed checkpoint row."""
    for raw in (digest or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or re.fullmatch(r"[-*_]{3,}", line):
            continue
        line = re.sub(r"^(?:[-*•>]+|\d+[.)])\s+", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", line)
        line = re.sub(r"[*_`~]+", "", line)
        line = " ".join(line.split()).strip()
        if not line:
            continue
        m = re.match(r"^(.+?[.!?])(?:\s+|$)", line)
        first = m.group(1) if m and len(m.group(1)) >= 24 else line
        return clip_words(first, 130)
    if str(plan or "").upper() == "COMPLETE":
        return "Scientific objective marked complete"
    if record:
        n = len(record)
        return f"{n} project record update{'s' if n != 1 else ''}"
    if teams:
        names = [t.get("plain") or t.get("workstream") or team_name(t.get("id")) for t in teams[:3]]
        names = [x for x in names if x]
        if names:
            return clip_words("Assigned: " + ", ".join(names), 130)
    return ""


def checkpoint_list_view(repo: Path, checkpoints: list, run_id: str = "", limit: int = 20) -> list:
    """Enrich state.json checkpoint entries with planner digest, assigned teams/milestones,
    record updates, reviewer assessments, activity counts, git commit, and live report paths."""
    repo = Path(repo)
    cps = [c for c in (checkpoints or []) if isinstance(c, dict) and c.get("id") is not None][-max(1, int(limit or 20)):]
    if not cps:
        return []
    loop_root = repo / cfg.LOOP
    feed_p = loop_root / "feed.jsonl"
    ms_p = repo / cfg.RECORD_DIR / "MILESTONES.md"
    cp_sig = tuple(
        (c.get("id"), c.get("tag"), c.get("plan"), c.get("reason"), c.get("at"), c.get("commit"), c.get("event_id"))
        for c in cps
    )
    cp_dir_mtimes = tuple(mtime(loop_root / "checkpoints" / f"c{int(c['id']):02d}") for c in cps)
    refs = repo / ".git"
    tag_stamps = ([mtime(refs / "packed-refs")] + [mtime(refs / "refs/tags" / c["tag"]) for c in cps
                                                  if c.get("tag") and "/" not in c["tag"]])
    key = (
        str(run_id or ""),
        cp_sig,
        tuple(tag_stamps),
        mtime(feed_p),
        feed_p.stat().st_size if feed_p.exists() else 0,
        mtime(ms_p),
        cp_dir_mtimes,
    )
    cache_k = str(repo)
    hit = _cp_list_cache.get(cache_k)
    if hit and hit[0] == key and refs.is_dir():
        return [dict(x) for x in hit[1]]

    rows = jsonl_dicts(feed_p)
    timeline = Timeline(rows)
    run_cp_feed: dict = {}
    for n, e in enumerate(rows):
        if e.get("kind") == "checkpoint" and e.get("id") is not None:
            try:
                cid = int(e["id"])
            except (TypeError, ValueError):
                continue
            if not run_id or not e.get("run") or e.get("run") == run_id:
                run_cp_feed[cid] = (n, e)

    # Activity leading into each checkpoint within the same run
    run_rows = [e for e in rows if not run_id or not e.get("run") or e.get("run") == run_id]
    window_by_id: dict = {}
    cur_steps = cur_commits = cur_swarms = 0
    cur_exps: list = []
    seen_exps: set = set()
    for e in run_rows:
        k = e.get("kind")
        if k == "step":
            cur_steps += 1
            cur_commits += len(e.get("commits") or [])
            for eid in result_ids(e):
                if eid and eid not in seen_exps:
                    seen_exps.add(eid)
                    cur_exps.append(eid)
        elif k == "swarm":
            cur_swarms += 1
        elif k == "checkpoint" and e.get("id") is not None:
            try:
                cid = int(e["id"])
            except (TypeError, ValueError):
                continue
            window_by_id[cid] = {
                "steps": cur_steps,
                "commits": cur_commits,
                "swarms": cur_swarms,
                "experiments": list(cur_exps),
            }
            cur_steps = cur_commits = cur_swarms = 0
            cur_exps, seen_exps = [], set()

    # A moved or deleted tag invalidates the action even if the historical entry still exists.
    tag_commits: dict = {}
    need_tags = any(c.get("tag") for c in cps)
    if need_tags and is_git(repo):
        try:
            out = git(repo, "for-each-ref", "--format=%(refname:short)\t%(*objectname)\t%(objectname)", "refs/tags")
            for line in out.splitlines():
                parts = line.split("\t")
                if len(parts) >= 3 and parts[0]:
                    tag_commits[parts[0]] = (parts[1] or parts[2]).strip()
        except RuntimeError:
            pass

    ms_titles = {m["id"]: m["title"] for m in parse_milestones(read_text(ms_p))}
    plain_cache: dict = {}

    def dir_title(d, tid):
        if not d:
            return ""
        ck = (d, tid)
        if ck not in plain_cache:
            plain_cache[ck] = directive_plain(loop_root, d, tid).get("title") or ""
        return plain_cache[ck]

    out_list: list = []
    for c in cps:
        cid = int(c["id"])
        # The same cNN can occur in another run, or again after rollback.
        feed_n, fe = run_cp_feed.get(cid, (None, {}))
        cp_dir = loop_root / "checkpoints" / f"c{cid:02d}"
        planner_md = cp_dir / "planner.md"
        planner_file = rel(planner_md, repo) if planner_md.is_file() else ""

        digest = str(fe.get("digest") or "").strip()
        if not digest and planner_file:
            digest = strip_markers(section(read_text(planner_md), "For the human")).strip()

        record = [str(x) for x in (fe.get("record") or []) if x]
        receipts = fe.get("outcomes", [])
        if not record and not receipts:
            ra = load_json(cp_dir / "record-applied.json", {})
            if isinstance(ra, dict) and isinstance(ra.get("changes"), list):
                receipts = ra.get("outcomes", [])
                record = [
                    str(ch.get("line") or str(ch.get("do", "")).replace("_", " ")).strip()
                    for ch in ra["changes"]
                    if isinstance(ch, dict) and (ch.get("line") or ch.get("do"))
                ]

        merge_notes = [str(x) for x in (fe.get("merge_notes") or []) if x]

        teams: list = []
        fe_teams = fe.get("teams")
        if isinstance(fe_teams, dict) and fe_teams:
            for tid, w in sorted(fe_teams.items()):
                if not isinstance(w, dict):
                    w = {"workstream": str(w or "")}
                ms_id = str(w.get("milestone") or "")
                teams.append({
                    "id": str(tid),
                    "workstream": str(w.get("workstream") or ""),
                    "plain": str(w.get("plain") or dir_title(w.get("directive"), tid) or ""),
                    "milestone": ms_id,
                    "milestone_title": ms_titles.get(ms_id, ""),
                    "directive": str(w.get("directive") or ""),
                    "new_directive": bool(w.get("new_directive")),
                })
        elif isinstance(c.get("teams"), dict) and c.get("teams"):
            for tid, ws in sorted(c["teams"].items()):
                teams.append({
                    "id": str(tid),
                    "workstream": str(ws or ""),
                    "plain": "",
                    "milestone": "",
                    "milestone_title": "",
                    "directive": "",
                    "new_directive": False,
                })

        # Reviewer checkpoint assessments (from live files and/or saved feed assessments)
        assessments = fe.get("assessments") if isinstance(fe.get("assessments"), dict) else {}
        reviews: list = []
        seen_rev: set = set()
        for role in cfg.REVIEW_ROLES:
            rf = cp_dir / f"review-{role}.md"
            rfile = rel(rf, repo) if rf.is_file() else ""
            verdict = ""
            if rfile:
                mv = read_marker(rf, "ASSESSMENT")
                verdict = str(mv[0]).strip() if mv else ""
            if not verdict:
                verdict = str(assessments.get(f"{cfg.LEAD}.{role}") or assessments.get(role) or "").strip()
            if verdict or rfile:
                reviews.append({"team": cfg.LEAD, "role": role, "verdict": verdict, "file": rfile})
                seen_rev.add((cfg.LEAD, role))
        for ak, av in sorted(assessments.items()):
            if "." not in str(ak) or not av:
                continue
            tid, role = str(ak).split(".", 1)
            if (tid, role) in seen_rev:
                continue
            reviews.append({"team": tid, "role": role, "verdict": str(av).strip(), "file": ""})
            seen_rev.add((tid, role))

        tag = c.get("tag")
        commit = str(c.get("commit") or (tag_commits.get(tag) if tag else "") or "")
        try:
            timeline.target(run_id, c)
            rollback_problem = "" if commit and tag_commits.get(tag) == commit else "Checkpoint tag missing or changed."
        except ValueError as exc:
            rollback_problem = str(exc)
        at = c.get("at") or fe.get("t") or 0
        win = window_by_id.get(cid) or {}
        headline = _checkpoint_headline(digest, teams, record, str(c.get("plan") or ""))

        out_list.append({
            "id": cid,
            "feed_n": feed_n,
            "event_id": c.get("event_id"),
            "rollback_eligible": not rollback_problem, "rollback_problem": rollback_problem,
            "tag": tag,
            "commit": commit,
            "reason": str(c.get("reason") or ""),
            "plan": c.get("plan"),
            "at": at,
            "headline": headline,
            "digest": digest[:4000],
            "teams": teams,
            "merge_notes": merge_notes[:12],
            "record": record[:25], "outcomes": receipts,
            "reviews": reviews,
            "steps": int(win.get("steps", 0)),
            "commits": int(win.get("commits", 0)),
            "swarms": int(win.get("swarms", 0)),
            "experiments": list(win.get("experiments", []))[:8],
            "planner_file": planner_file,
            "plan_critique": c.get("plan_critique") or fe.get("plan_critique"),
            "critique_file": (rel(cp_dir / "plan-critique.md", repo)
                              if (cp_dir / "plan-critique.md").is_file() else ""),
        })

    if len(_cp_list_cache) > 64:
        _cp_list_cache.clear()
    _cp_list_cache[cache_k] = (key, out_list)
    return [dict(x) for x in out_list]


def _split_option_head(rest: str) -> tuple:
    """Split an option's first line into (title, detail) without dropping or truncating any characters."""
    s = rest.strip()
    bm = re.match(
        r"^\*\*(.+?)\*\*(?:\s*(\([^)]*recommended[^)]*\)|\[[^\]]*recommended[^\]]*\]))?"
        r"(?:\s*(?:—|–|:|\s-\s)\s*|\s*)(.*)$",
        s,
        re.I,
    )
    if bm:
        title = (bm.group(1).strip() + (" " + bm.group(2).strip() if bm.group(2) else "")).strip()
        return title, bm.group(3).strip()
    sm = re.match(r"^(.+?)(?:\s+[—–-]\s+|:\s+)(.+)$", s)
    if sm and len(sm.group(1).strip()) <= 180:
        return sm.group(1).strip("*` "), sm.group(2).strip()
    if len(s) > 120:
        pm = re.match(r"^([^.!?]+[.!?])\s+(.+)$", s)
        if pm:
            return pm.group(1).strip("*` "), pm.group(2).strip()
    return s.strip("*` "), ""


def _classify_q_heading(title: str) -> str:
    norm = re.sub(r"[^a-z0-9\s]", "", title.lower()).strip()
    if norm in ("the crux", "crux"):
        return "crux"
    if norm in ("options", "the options", "choices", "decision options"):
        return "options"
    if norm in ("where the team stands", "team stance", "team views", "team position", "team alignment",
                "what the reviewers say", "reviewer feedback"):
        return "team_stance"
    if norm in ("recommendation", "our recommendation", "recommended option", "recommended path", "what we recommend"):
        return "recommendation"
    return "other"


def parse_question_options(text: str) -> dict:
    """Parse a structured `NEEDS_HUMAN` decision brief into complete, untruncated parts so the UI renders ONE
    single copy with clickable option cards and zero dropped or clipped text.
    Returns {preamble, crux, options_intro, options, team_stance, recommendation, extra}."""
    src = str(text or "").strip()
    if not src:
        return {"preamble": "", "crux": "", "options_intro": "", "options": [],
                "team_stance": "", "recommendation": "", "extra": ""}

    sec_re = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
    option_heading = re.compile(r"^Option\s+([A-H1-9])\b\s*[:.)\-–—]?\s*(.*)$", re.I)
    pat = re.compile(
        r"^(?:\s*[-*]\s*|\s*)?(?:\*\*)?(?:Option\s+([A-H1-9])|([1-9])[.)]|([A-H])[.)])(?:\*\*)?\s*[:\-–—.]?\s*(.+)$",
        re.I,
    )
    inline_sec_re = re.compile(
        r"^(?:\s*[-*]\s*)?(?:\*\*)?(Recommendation|Where\s+the\s+team\s+stands|Team\s+stance)(?:\*\*)?\s*[:\-–—]\s*(.*)$",
        re.I,
    )

    # Keep each heading's scope. A numbered list in the introduction or a mention in
    # the recommendation must never become a sibling of an explicitly headed choice.
    blocks = [{"hashes": "", "title": "", "kind": "preamble", "lines": []}]
    for line in src.splitlines():
        hm = sec_re.match(line)
        if hm:
            hashes, title = hm.groups()
            choice = option_heading.match(title.replace("**", ""))
            kind = "option" if choice else _classify_q_heading(title)
            prev = blocks[-1]
            if not (prev["kind"] == "option" and len(hashes) > len(prev["hashes"]) and kind == "other"):
                blocks.append({"hashes": hashes, "title": title, "kind": kind, "choice": choice, "lines": []})
                continue
        blocks[-1]["lines"].append(line)

    preamble_parts, crux_parts, stance_parts, rec_parts, extra_parts = [], [], [], [], []
    options, opt_intro_lines = [], []
    has_headings = any(b["kind"] == "option" for b in blocks)
    has_section = has_headings or any(b["kind"] == "options" for b in blocks)

    def option(key: str, title: str, detail: str) -> dict:
        key = key.upper()
        return {"label": f"Option {key}", "key": key, "title": title, "detail": detail, "recommended": False}

    def parse_opt_lines(lines: list, allow_trailing_prose: bool) -> tuple:
        opts, intro, inline_rec, inline_stance, trailing = [], [], [], [], []
        cur = None
        inline_mode = None
        blank_after_cur = False
        base_indent = None
        for line in lines:
            stripped = line.strip()
            if not stripped:
                if cur is not None:
                    blank_after_cur = True
                elif inline_mode:
                    inline_mode = None
                elif trailing:
                    trailing.append("")
                elif intro:
                    intro.append("")
                continue
            im = inline_sec_re.match(line)
            if im and (opts or allow_trailing_prose):
                cur = None
                blank_after_cur = False
                hdr = im.group(1).lower()
                inline_mode = "recommendation" if "recommend" in hdr else "team_stance"
                first = im.group(2).strip()
                if first:
                    (inline_rec if inline_mode == "recommendation" else inline_stance).append(first)
                continue
            indent = len(line) - len(line.lstrip(" "))
            is_sublist = cur is not None and base_indent is not None and indent >= base_indent + 2 \
                and not re.match(r"^\s*(?:[-*]\s*)?(?:\*\*)?Option\s+[A-H1-9]\b", line, re.I)
            m = None if is_sublist else pat.match(line)
            if m and inline_mode is None:
                if base_indent is None:
                    base_indent = indent
                cur = option(m.group(1) or m.group(2) or m.group(3), *_split_option_head(m.group(4)))
                opts.append(cur)
                blank_after_cur = False
                continue
            if inline_mode == "recommendation":
                inline_rec.append(stripped)
            elif inline_mode == "team_stance":
                inline_stance.append(stripped)
            elif cur is not None:
                if allow_trailing_prose and blank_after_cur and len(opts) >= 2 and indent == 0 \
                        and not re.match(r"^[-*•]\s+", stripped):
                    cur = None
                    trailing.append(line)
                else:
                    sep = "\n\n" if (blank_after_cur and cur["detail"]) else ("\n" if cur["detail"] else "")
                    cur["detail"] = (cur["detail"] + sep + stripped).strip()
                    blank_after_cur = False
            elif opts:
                trailing.append(line)
            else:
                intro.append(line)
        return (
            opts,
            "\n".join(intro).strip(),
            "\n".join(inline_stance).strip(),
            "\n".join(inline_rec).strip(),
            "\n".join(trailing).strip(),
        )

    sections = {"crux": crux_parts, "team_stance": stance_parts, "recommendation": rec_parts}
    for b in blocks:
        kind, body = b["kind"], "\n".join(b["lines"]).strip()
        if kind in sections:
            if body:
                sections[kind].append(body)
            continue
        if kind == "option":
            key, title = b["choice"].groups()
            if not title:
                title, _, body = body.partition("\n")
            options.append(option(key, title.strip("* "), body.strip()))
            continue
        if kind == "options" and has_headings:
            if body:
                opt_intro_lines.append(body)
            continue
        # For an unheaded list, require the choices to come from one block. Never
        # rescan the entire brief, which would also pick up reviewer and recommendation text.
        fallback = not has_section and not options and not re.search(r"\bquestions?\b", b["title"], re.I)
        if kind == "options" or fallback:
            opts, intro, stance, recommendation, trail = parse_opt_lines(b["lines"], allow_trailing_prose=fallback)
            if kind == "options" or len(opts) >= 2:
                options.extend(opts)
                if intro:
                    (preamble_parts if fallback else opt_intro_lines).append(intro)
                if stance:
                    stance_parts.append(stance)
                if recommendation:
                    rec_parts.append(recommendation)
                if trail:
                    extra_parts.append(trail)
                continue
        section_md = f"{b['hashes']} {b['title']}\n{body}".strip()
        if section_md:
            (extra_parts if options else preamble_parts).append(section_md)

    if len(options) < 2 or len({o["key"] for o in options}) != len(options) or any(not o["title"] for o in options):
        options = []

    crux = "\n\n".join(p for p in crux_parts if p).strip()
    team_stance = "\n\n".join(p for p in stance_parts if p).strip()
    rec = "\n\n".join(p for p in rec_parts if p).strip()
    preamble = "\n\n".join(p for p in preamble_parts if p).strip()
    options_intro = "\n\n".join(p for p in opt_intro_lines if p).strip()
    extra = "\n\n".join(p for p in extra_parts if p).strip()

    if not rec:
        rm = re.search(
            r"(?im)^(?:\s*[-*]\s*)?(?:\*\*)?Recommendation(?:\*\*)?\s*[:\-–—]\s*(.+?)(?=\n\s*\n|\n\s*#{1,4}\s|\Z)",
            src,
            re.S,
        )
        if rm:
            rec = rm.group(1).strip()

    # Mark recommended option(s):
    # 1) Explicit inline "(Recommended)" / "[Recommended]" / leading "Recommended" on an option itself takes priority.
    inline_badge_re = re.compile(r"(?:\(\s*recommended\b[^)]*\)|\[\s*recommended\b[^\]]*\])", re.I)
    inline_text_re = re.compile(
        r"(?:\(\s*recommended\b[^)]*\)|\[\s*recommended\b[^\]]*\]|\*\*recommended\*\*|(?:^|[—–\-:,]\s*)recommended\b)",
        re.I,
    )
    neg_rec_re = re.compile(r"\b(?:not|never|isn't|is not|aren't|don't)\s+recommended\b", re.I)
    explicit = []
    for opt in options:
        first_det = (opt["detail"].splitlines() or [""])[0]
        rest_det = "\n".join(opt["detail"].splitlines()[1:])
        head_lines = [opt["title"], first_det]
        matched = any(inline_text_re.search(ln) and not neg_rec_re.search(ln) for ln in head_lines if ln)
        if not matched and rest_det:
            matched = any(inline_badge_re.search(ln) and not neg_rec_re.search(ln) for ln in rest_det.splitlines())
        if matched:
            explicit.append(opt)
    if explicit:
        for opt in explicit:
            opt["recommended"] = True
            cleaned = inline_badge_re.sub("", opt["title"]).strip(" :-–—")
            if cleaned:
                opt["title"] = cleaned
    elif rec:
        # 2) Inspect ONLY the Recommendation text (never the full question/options list).
        by_key = {opt["key"].upper(): opt for opt in options}
        chosen = None
        # 2a) Direct recommendation verb ("recommend Option 2", "recommend going with Option B", "recommend 2")
        for vm in re.finditer(
            r"(?i)\b(?:recommend(?:ed|s|ing)?|prefer(?:red)?|favor(?:ed)?|leaning\s+toward)"
            r"(?:\s+(?:going\s+with|picking|choosing|using))?\s+(?:\*\*)?option\s+([A-H1-9])\b",
            rec,
        ):
            if re.search(r"(?i)\b(?:not|never|don't|do\s+not|wouldn't|would\s+not)\s+$", rec[:vm.start()]):
                continue
            if vm.group(1).upper() in by_key:
                chosen = by_key[vm.group(1).upper()]
                break
        if chosen is None:
            for vm in re.finditer(
                r"\b(?:[Rr]ecommend(?:ed|s|ing)?|[Pp]refer(?:red)?|[Gg]o\s+with)\s+(?:\*\*)?([1-9]|[A-H])(?:\*\*)?(?=[\s.,:;—–\-)]|$)",
                rec,
            ):
                if re.search(r"(?i)\b(?:not|never|don't|do\s+not|wouldn't|would\s+not)\s+$", rec[:vm.start()]):
                    continue
                if vm.group(1).upper() in by_key:
                    chosen = by_key[vm.group(1).upper()]
                    break
        # 2b) Earliest mention before counter-conditional clauses ("Choose Option 2 if...", "rather than Option B")
        if chosen is None:
            rec_head = re.split(
                r"(?i)(?:\b(?:choose|pick|select|use|go\s+with)\s+(?:another|option\s+[a-h1-9]|[a-h1-9]\b)[^.\n]*\bif\b"
                r"|\b(?:rather\s+than|instead\s+of|as\s+opposed\s+to|over\s+option|unless|otherwise)\b)",
                rec,
                maxsplit=1,
            )[0]
            best = None  # (priority, pos, opt)
            for opt in options:
                key = opt["key"]
                m = re.search(rf"(?i)\boption\s+{re.escape(key)}\b", rec_head)
                if m:
                    cand = (0, m.start(), opt)
                    if best is None or cand[:2] < best[:2]:
                        best = cand
                    continue
                tlow = opt["title"].lower().strip()
                if len(tlow) >= 8:
                    pos = rec_head.lower().find(tlow[:24])
                    if pos >= 0:
                        cand = (1, pos, opt)
                        if best is None or cand[:2] < best[:2]:
                            best = cand
            if best is not None:
                chosen = best[2]
        if chosen is not None:
            chosen["recommended"] = True

    return {
        "preamble": preamble,
        "crux": crux,
        "options_intro": options_intro,
        "options": options,
        "team_stance": team_stance,
        "recommendation": rec,
        "extra": extra,
    }


def question_for_display(original: str, rewritten: str) -> tuple:
    """Use a rewrite only when its selectable answers still match the original, including saved requests."""
    def choices(brief):
        return [(o["key"], o["recommended"]) for o in brief["options"]]

    raw = parse_question_options(original)
    if rewritten:
        plain = parse_question_options(rewritten)
        if choices(raw) == choices(plain):
            for src, dst in zip(raw["options"], plain["options"]):
                dst["original"] = f"{src['label']}: {src['title']}"
                dst["detail"] = src["detail"]
            for key in ("team_stance", "recommendation", "extra"):
                if raw.get(key):
                    plain[key] = raw[key]
            return rewritten, plain
    return None, raw


def briefing_since(repo: Path, since: float = 0.0, *, snapshot=None) -> dict:
    """'Since you last looked' delta briefing: steps, checkpoints, belief shifts (claim status changes),
    planner-reviewer tensions, looming decisions (horizon), and single-reviewed step warnings."""
    p = Paths(repo)
    feed = snapshot.events if snapshot else jsonl_dicts(p.feed)
    if not snapshot and any(e.get("kind") == "rollback" for e in feed):
        from .history import published
        feed = published(p, feed)
    if not feed:
        return {"has_delta": False, "since": since, "steps": 0, "checkpoints": 0,
                "belief_shifts": [], "tensions": [], "horizon": [], "single_reviewed": 0}
    # If caller has no saved timestamp, anchor to the previous checkpoint (or 6 hours ago)
    if not since:
        cps = [e for e in feed if e.get("kind") == "checkpoint"]
        since = cps[-2]["t"] if len(cps) >= 2 else (cps[-1]["t"] - 1 if cps else 0.0)
    recent = [e for e in feed if (e.get("t") or 0) > since]
    steps = [e for e in recent if e.get("kind") == "step"]
    cps = [e for e in recent if e.get("kind") == "checkpoint"]
    single_rev = sum(1 for e in steps if any(v in ("MISSING", "SKIPPED", "UNAVAILABLE")
                                             for v in (e.get("verdicts") or {}).values()))

    # Belief shifts: claims whose history has a transition after `since`
    shifts = []
    if p.claims.exists():
        for c in (snapshot.claims if snapshot else jsonl_dicts(p.claims)):
            hist = c.get("history") or []
            for idx, h in enumerate(hist):
                if (h.get("t") or 0) > since:
                    prev_st = hist[idx - 1].get("status") if idx > 0 else "new"
                    cur_st = h.get("status")
                    if prev_st != cur_st:
                        shifts.append({
                            "claim": c.get("id"),
                            "milestone": c.get("milestone"),
                            "from": prev_st,
                            "to": cur_st,
                            "by": h.get("by"),
                            "why": clip_words(h.get("why") or c.get("statement") or "", 180),
                            "t": h.get("t"),
                        })
    shifts.sort(key=lambda x: -(x.get("t") or 0))

    # Extract tensions/overrules and looming decisions from latest checkpoints & NOTEBOOK.md
    tensions, horizon = [], []
    for cp in reversed(cps[-3:]):
        for issue in (cp.get("plan_critique") or {}).get("objections", []):
            if issue.get("decision") == "overrule" and len(tensions) < 4:
                text = (f"Plan Critic questioned {clip_words(issue['concern'], 145)} "
                        f"Planner overruled it because {clip_words(issue['reason'], 145)}")
                tensions.append({"src": f"c{int(cp.get('id') or 0):02d}", "text": text})
    for cp in reversed(cps[-3:]):
        dig = str(cp.get("digest") or "")
        for line in dig.splitlines():
            low = line.lower()
            if any(k in low for k in ("overrul", "tension", "disagree", "concern", "dissent")):
                clean = re.sub(r"^[\s\-*]+", "", line).strip()
                if clean and len(tensions) < 4:
                    tensions.append({"cp": f"c{int(cp.get('id') or 0):02d}", "text": clip_words(clean, 220)})
            if any(k in low for k in ("looming", "horizon", "upcoming decision", "next decision", "soon need")):
                clean = re.sub(r"^[\s\-*]+", "", line).strip()
                if clean and len(horizon) < 4:
                    horizon.append({"src": f"c{int(cp.get('id') or 0):02d}", "text": clip_words(clean, 220)})
    # Also check dedicated `### Looming decisions` or `## Open questions` in latest checkpoint / NOTEBOOK.md
    all_cps = [e for e in feed if e.get("kind") == "checkpoint"]
    if all_cps:
        last_cp = all_cps[-1]
        for hname in ("Looming decisions", "Horizon", "Upcoming decisions"):
            hb = heading_body(str(last_cp.get("digest") or ""), hname)
            if hb:
                for ln in hb.splitlines():
                    ln = re.sub(r"^[\s\-*]+", "", ln).strip()
                    if ln and len(horizon) < 4 and not any(x["text"] == ln for x in horizon):
                        horizon.append({"src": f"c{int(last_cp.get('id') or 0):02d}", "text": clip_words(ln, 220)})
    if not horizon and p.notebook.exists():
        oq = section(read_text(p.notebook), "Open questions")
        for ln in oq.splitlines():
            ln = re.sub(r"^[\s\-*]+", "", ln).strip()
            if ln and len(horizon) < 3:
                horizon.append({"src": "NOTEBOOK", "text": clip_words(ln, 220)})

    # Milestones that changed or steps grouped by milestone
    by_ms: dict = {}
    for s in steps:
        mid = s.get("milestone") or "general"
        by_ms[mid] = by_ms.get(mid, 0) + 1
    latest_digest = ""
    if cps:
        latest_digest = summary_sentence(strip_markers(cps[-1].get("digest") or ""), 320)

    return {
        "has_delta": bool(steps or cps or shifts),
        "since": since,
        "steps": len(steps),
        "checkpoints": len(cps),
        "by_milestone": by_ms,
        "belief_shifts": shifts[:8],
        "tensions": tensions[:4],
        "horizon": horizon[:4],
        "single_reviewed": single_rev,
        "latest_cp": f"c{int(cps[-1]['id']):02d}" if cps else None,
        "latest_digest": latest_digest,
        "digest_t": cps[-1].get("t") if latest_digest else None,
    }
