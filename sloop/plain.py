"""Unified plain-language layer for Milestones/Claims/Evidence and lint-triggered Request rewrites.

Shares vocabulary (`story.md` running examples & term policies), editable lint lists (`rules/slides-lint.md`),
editable prompts (`rules/plain.md`), deterministic pre-review lint, and true two-call blind cold read + accuracy
review (`PLAIN_COLD_READ`) with Overview Slides.

The record stays as the agents wrote it (precise, for each other); Milestones shows these plain versions first.
Active milestones are processed first so the milestone you are looking at updates immediately. Only pieces whose
record text changed are rewritten (`.herdr-loop/plain.json` keeps a hash of the text each version was written from).
"""
from __future__ import annotations

import concurrent.futures
from functools import wraps
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import comparisons, config as cfg, narrative, reading
from .evidence import EvidenceSnapshot
from .briefing import _cli_command, _guarded, run_readonly, run_readonly_turn
from .glossary import glossary_view, merge_glossary_terms
from .jobs import (
    active_busy_marker,
    pid_alive as _pid_alive,
    read_live_config_values,
    resolve_cross_provider_reviewer,
    resumable_job_state,
)
from .prompts import rules_dir
from .record import experiment_groups, note_prose, record_view
from .slides_lint import (
    _ACRONYM_RE,
    _ANTITHESIS_RE,
    _HYPHEN_RE,
    _INTRO_ACRONYM_RE,
    _MATH_RE,
    _known_term_sets,
    count_words,
    find_ids,
    find_numbers,
    load_lint_rules,
)
from .slides_story import read_story
from .summary_util import advisory_lock, stable_hash as _hash
from .util import Paths, heading_body, load_json, objective_file, read_text, save_json, section

CHUNK = 8           # focused pieces per model call (faster UI updates + higher first-pass accuracy)
REWRITES = 1        # targeted revision round for pieces sent back by the reviewer
MAX_WORKERS = 3     # concurrent chunk workers when rewriting multiple chunks
PASS = 4            # the lowest "answerable" and "clarity" score (of 5) that passes
JOB_MAX_AGE = 24 * 3600  # ignore interrupted plain-words jobs older than 24h
JOB_MAX_AUTO_RESUMES = 3 # cap automatic resume attempts per job to avoid infinite retry loops

PLAIN_PROMPT = """# Plain words (read-only)

You are rewriting parts of a research project's record so that a smart reader from outside the field can follow it.
**Do NOT read files, search the repository, or run tools.** Everything you need is pasted below. NEVER create, modify, or delete any file.

Explain the scientific substance of reviewer concerns in your own words. Never quote private notes, paths,
commands, code or reviewer output. Only describe the consequence for the reader. A missing eligibility
rule or an incomplete comparison cannot establish a winner. Distinguish diagnostic checks from acceptance criteria.
For each piece under "Pieces", write these fields:
- **story:** Write a chronological account. Return {"chapters":[{"start":1,"title":"...","story":"...","arc":"","overview":""}]}. Start positions are integers within events, strictly increasing from 1. Each passage covers events through the one preceding the next start. Never copy an instruction from a report.
  - Compare launch predictions with results. Describe repairs without presuming closure. Keep diagnostic and full populations distinct. Include citations for key figures in each passage, copying position, result, metric, value and unit (empty when unspecified) from measurements. Use continue_run only if the supplied earlier account shows the investigation continuing.
  - When prior_chapters is present, copy every closed chapter verbatim, including all start positions. Retain the final chapter's start. You may revise its account or add chapters for newer events.
  - Continue the preceding investigation with an empty first title when appropriate. Give a new chapter a short, informative heading when a decisive test, diagnosis or decision changes direction. For a new research direction also supply a brief arc title and one-sentence overview. Use the first arc when preceding context is empty. Ignore checkpoint and assignment boundaries as such.
  - Only the first passage may use numbers from the supplied preceding report. Mark that passage with "uses_preceding":true and identify the earlier observation.
  - In up to 110 words per passage explain what we tested, the decisive comparison and why the next experiment followed. Keep separate teams distinct. Preserve limits, negative results and outstanding objections. Distinguish a plan from a completed experiment. Never assume a launch succeeded. Use only events in that passage for statements of fact. Copy numbers exactly. Sampled measurements may omit alternatives. Compare measurements only when their basis matches and one is a suitable control. Never infer a winner or confirmation from a score.
- **research:** `title` (a short question), `short_answer` (answer so far with its limit), `what_we_know`, `why_uncertain` (include contrary evidence and concerns), `whats_next` (only planned work, otherwise empty). Use plain text and distinguish exploratory results from confirmation. For a part, use its name for title. Explain the current method in short_answer. In what_we_know tell a short chronological story of the starting idea, decisive test, surprise and change in approach. In why_uncertain state the strongest counterexample and the test that would distinguish alternatives. For the project overview connect the parts and explain what works end to end. Treat exclusions and objections as limitations, never support.
  Lead with its current limit and job in short_answer. Use the supplied comparison and baseline in what_we_know
  when present. Name any disputed or unreviewed challengers separately. Distinguish design from
  demonstrated behavior. Never assume a test passed. Preserve counterexamples, units and denominators.
- **milestone:** `gist` (<=25 words), `why` (<=45 words), `stands` (aim for <=55 words, cap 75, "" if empty), `checks` (`{"what", "how"}`).
- **experiment:** Write a concrete `question` (18 words), `takeaway` (what was compared, what happened and the decisive number, 55 words) and `why` (what we learned or cannot conclude, 35 words). Use everyday words and exact units. Separate unrelated tests. Never turn an incomplete sample into a claim about the whole group. Preserve negative results, objections, corrections and limits.\n- **claim:** `gist` (<=25 words), `why` (<=45 words), `evidence` (`{"<i>": "<=30 words>"}`).

Everyday words; zero internal IDs, file paths, hashes, `snake_case`, or coined hyphenated shorthand. Put any needed technical term in `glossary`.

Reply with only one fenced ```json block:
```json
{"items": {"<key>": {"gist": "...", "why": "...", "...": "..."}}, "glossary": [{"term": "...", "definition": "..."}]}
```"""

COLD_READ_PROMPT = """# Plain words cold read (read-only, plain text only)

You are reading short plain-language summaries of a research project as a smart researcher from an adjacent field who has NEVER seen this project before.
**Do NOT read, search, create, modify, or delete any files.** Answer STRICTLY from each piece's `shown_under`, `plain` text, and `Glossary` below. Write `"can't tell"` where unclear.

Reply with only one fenced ```json block:
```json
{"items": {"<key>": {"answers": ["..."], "stuck_terms": ["..."]}}}
```"""

REVIEW_PROMPT = """# Plain words review (read-only)

You are reviewing plain-language versions of a research project's record written for a smart reader from outside the field.
**Do NOT read files, search the repository, or run tools.** Everything you need is pasted below. NEVER create, modify, or delete any file.

Score `answerable` (1–5: how well the cold reader's answers match `record`), `clarity` (1–5), and `accurate` (bool), catching both untranslated jargon and hollowed-out claims. Set `pass: true` only when both scores are >= 4, `accurate` is true, and no blocking lint issues remain.

Reply with only one fenced ```json block:
```json
{"items": {"<key>": {"answers": ["..."], "answerable": 4, "clarity": 4, "accurate": true, "pass": true, "notes": ""}}}
```"""

REQUEST_REWRITE_PROMPT = """# Plain-language request rewrite (read-only)

Rewrite this agent request to the human researcher into clean, scannable, jargon-free plain language.
**Do NOT read files, search the repository, or run tools.** Everything you need is pasted below. NEVER create, modify, or delete any file.
Remove file paths, commit hashes, internal IDs, `snake_case` names, and unexplained coined compounds while preserving EVERY option, trade-off, caveat, disagreement, and decisive number faithfully.
Open a question with `### What happened`: 2–4 plain sentences, from the draft and `About this request`, saying what the team was trying to do and what it ran into, so the human can follow it without having read the agent's work.
Reply with ONLY the rewritten Markdown text."""

REWRITE_NOTE = """

## These pieces were sent back
A reviewer read your earlier version of each piece below (under `earlier`) and sent it back with `notes`. Write each
again, fixing what the notes say. Keep what worked. For a dense paragraph, choose ONE decisive comparison
and explain the remaining evidence in words. Keep the baseline and the caveat. Avoid hyphenated shorthand."""

LINT_FIX_NOTE = """

## Fix these blocking plain-language checks before review
Automatic checks found internal names, undefined jargon/coined terms, dense numbers, or overlong fields in your draft below (under `earlier`, with exact issues in `notes`). Fix every issue cleanly while keeping the meaning accurate."""

FIELDS = {"research": ("title", "short_answer", "what_we_know", "why_uncertain", "whats_next"), "experiment": ("question", "takeaway", "why"), "milestone": ("gist", "why", "stands"), "finding": ("gist", "why"), "claim": ("gist", "why")}
_STATUS_PRIORITY = {"active": 0, "blocked": 1, "planned": 2, "done": 3, "dropped": 4}
_STATUS_ECHO_RE = re.compile(
    r"^(?:(?:status\s*:\s*)?(?:supported|contested|refuted|proposed|retracted|established|emerging|in\s+question|"
    r"met|partly\s+met|partially\s+met|not\s+yet|no\s+longer\s+needed|done|active|planned|blocked))"
    r"(?:\s*[:—–\-]\s*|\.\s+|\s+because\s+)",
    re.I,
)
_BARE_STATUS_RE = re.compile(
    r"^(?:supported|contested|refuted|proposed|retracted|established|emerging|in\s+question|"
    r"met|partly\s+met|not\s+yet|no\s+longer\s+needed)\.?$",
    re.I,
)
_PREFIX_OK = (
    "non", "pre", "post", "multi", "anti", "self", "sub", "semi", "counter", "inter", "intra",
    "over", "under", "cross", "well", "half", "zero", "one", "two", "three", "four", "five", "six",
    "single", "double", "mid", "un", "de", "co", "re",
)


def _plain_rules() -> dict:
    """Load editable Writer / Cold read / Accuracy check / Request rewrite prompts from `rules/plain.md`."""
    out = {
        "writer": PLAIN_PROMPT,
        "cold_read": COLD_READ_PROMPT,
        "review": REVIEW_PROMPT,
        "request_rewrite": REQUEST_REWRITE_PROMPT,
    }
    raw = read_text(rules_dir() / "plain.md")
    if not raw.strip():
        return out
    clean = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    for key, heading in (
        ("writer", "Writer"),
        ("cold_read", "Cold read"),
        ("review", "Accuracy check"),
        ("request_rewrite", "Request rewrite"),
    ):
        # Each editable block starts with a single-# prompt title. Only a sibling ## ends it.
        match = re.search(rf"(?ms)^##[ \t]+{re.escape(heading)}[ \t]*$\n(.*?)(?=^##[ \t]|\Z)", clean)
        body = match.group(1).strip() if match else ""
        if body:
            out[key] = body
    return out


def strip_status_prefix(text: str) -> str:
    """Remove redundant leading status words ('Supported. ...', 'Met — ...') that repeat the UI's status pill."""
    s = " ".join(str(text or "").split()).strip()
    if not s:
        return ""
    if _BARE_STATUS_RE.match(s):
        return ""
    s2 = _STATUS_ECHO_RE.sub("", s, count=1).strip()
    if s2 and s2 != s:
        s2 = s2[0].upper() + s2[1:]
    return s2


def _repo_term_context(repo: Path, extra_glossary: list = None) -> tuple:
    """Build (rules_dict, known_acronyms, known_hyphens) shared across Milestones, Slides, and Requests."""
    root = Path(repo)
    rules = load_lint_rules()
    gloss = glossary_view(root)
    if extra_glossary:
        terms = list((gloss.get("terms") or []) if isinstance(gloss, dict) else [])
        terms.extend(t for t in extra_glossary if isinstance(t, dict) and t.get("term"))
        gloss = {"terms": terms}
    obj_terms = heading_body(read_text(objective_file(root / cfg.RECORD_DIR)), "Terms")
    story_txt = read_story(root)
    known_ac, known_hy = _known_term_sets(rules, glossary=gloss, story_text=story_txt, extra_terms=obj_terms)
    return rules, known_ac, known_hy


_STEP_REF_RE = re.compile(r"(?i)\b(?:step|checkpoint)\s+\d+\b|\bc\d{2,}\b")
_RATIO_NUM_RE = re.compile(r"(?i)\b\d+(?:\.\d+)?(?:\s*(?:of|out of|/)\s*|-of-)\d+(?:\.\d+)?\b")


def _plain_numbers(text: str) -> list:
    """Count distinct numeric measurements in plain text, ignoring step/checkpoint labels and counting ratios once."""
    stripped = _STEP_REF_RE.sub(" ", text)
    ratios = [m.group(0) for m in _RATIO_NUM_RE.finditer(stripped)]
    rest = _RATIO_NUM_RE.sub(" ", stripped)
    return ratios + find_numbers(rest)


def lint_plain_text(
    text: str,
    known_ac: set,
    known_hy: set,
    rules: dict,
    *,
    word_target: int = 0,
    word_cap: int = 0,
    numbers_max: int = 4,
    check_terms: bool = True,
    check_compounds: bool = True,
    compounds_as_warnings: bool = False,
) -> tuple:
    """Run deterministic plain-language checks on a text snippet. Returns (failures, warnings)."""
    raw = str(text or "").strip()
    if not raw:
        return [], []
    failures, warnings = [], []
    clean = _MATH_RE.sub(" ", raw)

    ids = find_ids(clean)
    if ids:
        ex = ", ".join(f"{x} ({k})" for k, x in ids[:4])
        if len(ids) > 4:
            ex += f" (+{len(ids) - 4} more)"
        failures.append(f"Internal names a reader won't know: {ex}.")

    if check_terms:
        local_ac = {a.lower() for a in _INTRO_ACRONYM_RE.findall(clean)}
        bad_acronyms, bad_compounds = [], []
        for a in _ACRONYM_RE.findall(clean):
            al = a.lower()
            if al in known_ac or al in local_ac or re.fullmatch(r"m\d+", al):
                continue
            if a not in bad_acronyms:
                bad_acronyms.append(a)
        for h in _HYPHEN_RE.findall(clean) if check_compounds else ():
            hl = h.lower()
            if hl in known_hy or hl.rstrip("s") in known_hy:
                continue
            parts = hl.split("-")
            if parts[0] in _PREFIX_OK:
                continue
            orig_parts = h.split("-")
            if len(parts) == 2 and parts[1] in ("free", "only", "based", "valued", "level"):
                if not orig_parts[0].isupper() or parts[0] in known_ac or parts[0] in local_ac:
                    continue
            if h not in bad_compounds and h not in bad_acronyms:
                bad_compounds.append(h)
        if compounds_as_warnings:
            if bad_acronyms:
                ex = ", ".join(bad_acronyms[:4]) + (f" (+{len(bad_acronyms) - 4} more)" if len(bad_acronyms) > 4 else "")
                failures.append(f"Undefined acronym (use plain words or add to glossary): {ex}.")
            if bad_compounds:
                ex = ", ".join(bad_compounds[:4]) + (f" (+{len(bad_compounds) - 4} more)" if len(bad_compounds) > 4 else "")
                warnings.append(f"Hyphenated compound (prefer everyday wording if unclear): {ex}.")
        else:
            bad_terms = bad_acronyms + bad_compounds
            if bad_terms:
                ex = ", ".join(bad_terms[:4]) + (f" (+{len(bad_terms) - 4} more)" if len(bad_terms) > 4 else "")
                failures.append(f"Undefined acronym or coined compound (use plain words or add to glossary): {ex}.")

    nums = _plain_numbers(clean)
    if numbers_max and len(nums) > max(numbers_max + 3, 7):
        ex = ", ".join(nums[:5]) + (f" (+{len(nums) - 5} more)" if len(nums) > 5 else "")
        failures.append(f"{len(nums)} numbers (number dump; keep only decisive ones with their baseline): {ex}.")
    elif numbers_max and len(nums) > numbers_max:
        ex = ", ".join(nums[:5]) + (f" (+{len(nums) - 5} more)" if len(nums) > 5 else "")
        warnings.append(f"{len(nums)} numbers (aim for <= {numbers_max} decisive ones with their baseline): {ex}.")

    wc = count_words(clean)
    if word_cap and wc > word_cap:
        failures.append(f"Too long ({wc} words, over {word_cap}-word cap; aim for <= {word_target or word_cap}).")
    elif word_target and wc > word_target:
        warnings.append(f"{wc} words (aim for <= {word_target}).")

    low = clean.lower()
    hits = []
    for ph in (rules.get("filler") or []):
        if ph and re.search(rf"(?<!\w){re.escape(ph)}(?!\w)", low):
            hits.append(f'"{ph}"')
    if _ANTITHESIS_RE.search(clean):
        hits.append('"not just X, but Y" pattern')
    if hits:
        warnings.append("Filler phrasing to tighten: " + ", ".join(hits[:3]) + ".")

    return failures, warnings


def lint_plain_piece(kind: str, piece: dict, *, rules: dict, known_ac: set, known_hy: set) -> dict:
    """Run deterministic plain-language checks across every field of a milestone/finding/claim piece."""
    if not isinstance(piece, dict):
        return {"failures": ["Missing plain text."], "warnings": []}
    fails, warns = [], []

    def chk(label: str, val: str, wt: int, wc: int, *, numbers_max: int = 4, compounds_as_warnings: bool = False):
        f, w = lint_plain_text(
            val, known_ac, known_hy, rules, word_target=wt, word_cap=wc,
            numbers_max=numbers_max, compounds_as_warnings=compounds_as_warnings,
        )
        fails.extend(f"{label}: {x}" for x in f)
        warns.extend(f"{label}: {x}" for x in w)

    if kind == "story":
        for part in piece["chapters"]:
            for label, limit in zip(narrative.TEXT, (16, 110, 16, 42)):
                if part[label]:
                    cap = limit + max(10, limit // 3)
                    chk(label, part[label], limit, cap,
                        numbers_max=8 if label == "story" else 4, compounds_as_warnings=True)
        return {"failures": fails, "warnings": warns}
    if kind in ("research", "experiment"):
        # Small overruns are advice for the editor. Still reject substantially oversized text.
        targets = (20, 35, 85, 55, 45) if kind == "research" else (18, 55, 35)
        for label, target in zip(FIELDS[kind], targets):
            value = piece.get(label) or ""
            if not value and label != "whats_next":
                fails.append(f"Supply {label}.")
            chk(label, value, target, target + max(5, target // 4), compounds_as_warnings=True)
        if kind == "research" and piece.get("how_it_works"):
            chk("how_it_works", piece["how_it_works"], 60, 75, compounds_as_warnings=True)
        return {"failures": fails, "warnings": warns}
    chk("gist", piece.get("gist") or "", 25, 35)
    chk("why", piece.get("why") or "", 45, 60)
    if kind == "milestone":
        chk("stands", piece.get("stands") or "", 55, 75)
        for i, c in enumerate(piece.get("checks") or [], 1):
            if isinstance(c, dict):
                chk(f"criterion {i}", c.get("what") or "", 45, 60)
                chk(f"criterion {i} status", c.get("how") or "", 45, 60)
    elif kind == "claim":
        ev = piece.get("evidence") or {}
        if isinstance(ev, dict):
            for idx, line in ev.items():
                chk(f"evidence {idx}", line or "", 30, 40)
    return {"failures": fails, "warnings": warns}


def lint_request_text(repo: Path, text: str) -> list:
    """Check an incoming agent question or milestone proposal for internal clutter (file paths, hashes, IDs,
    `snake_case`, undefined acronyms/coined compounds, or heavy number walls). Returns [] when clean."""
    raw = str(text or "").strip()
    if not raw:
        return []
    rules, known_ac, known_hy = _repo_term_context(repo)
    # Strip markdown code fences/formatting only mildly so file paths/code names in backticks ARE caught
    clean = re.sub(r"`([^`\n]+)`", r"\1", raw)
    # Allow ordinary option labels ("Option A", "A", "B") and milestone IDs ("M6")
    req_ac = set(known_ac) | {"uid", "uids", "sha", "cpu", "gb", "mb", "ioi"}
    fails, _ = lint_plain_text(clean, req_ac, known_hy, rules, word_target=0, word_cap=0, numbers_max=0, check_terms=True)
    # Also flag paragraphs that pack > 7 numbers into a single block (number dumps in a request)
    dense_paras = 0
    for para in re.split(r"\n\s*\n", clean):
        if len(find_numbers(para)) > 7:
            dense_paras += 1
    if dense_paras:
        fails.append(f"{dense_paras} dense number-heavy block(s) (>7 numbers in one paragraph); keep only decisive numbers.")
    return fails


def plain_file(repo: Path) -> Path:
    return Paths(repo).root / "plain.json"


def plain_busy_file(repo: Path) -> Path:
    return Paths(repo).root / "plain.busy"


def plain_job_file(repo: Path) -> Path:
    return Paths(repo).root / "plain-job.json"


def clear_plain_job(repo: Path) -> None:
    try:
        plain_job_file(repo).unlink()
    except OSError:
        pass


def resumable_plain_job(repo: Path) -> dict:
    """Return an interrupted plain-words job checkpoint ready to auto-resume, or {} if none/expired/active."""
    return resumable_job_state(
        plain_job_file(repo),
        max_age_sec=JOB_MAX_AGE,
        max_auto_resumes=JOB_MAX_AUTO_RESUMES,
        is_busy=lambda: bool(is_plain_busy(repo)),
        clear_fn=lambda: clear_plain_job(repo),
        require_key="pending_keys",
    )


def plain_progress_pct(
    done: int,
    total: int,
    active_chunks: list,
    *,
    has_reviewer: bool = True,
    prev_pct: int = 0,
) -> int:
    """Compute a monotonic 0–99% progress estimate for Milestones plain-language generation.
    `active_chunks` is a sequence of `(chunk_size, stage, round)` tuples for in-flight chunks so the bar
    moves steadily through writing -> checking -> cold-reading -> reviewing even before the first chunk finishes."""
    if total <= 0:
        return max(int(prev_pct or 0), 4)
    if done >= total:
        return 100
    partial = 0.0
    for item in active_chunks or ():
        try:
            size, st, rnd = int(item[0]), str(item[1] or ""), int(item[2] or 0)
        except (TypeError, ValueError, IndexError):
            continue
        if size <= 0:
            continue
        if not has_reviewer:
            w = 0.78 if st == "fixing_lint" else 0.45
        elif rnd >= 1:
            w = 0.92 if st == "reviewing" else 0.84
        else:
            w = {"writing": 0.15, "fixing_lint": 0.40, "cold_reading": 0.55, "reviewing": 0.75, "rewriting": 0.84}.get(st, 0.15)
        partial += size * w
    raw = int(round(((max(0, done) + partial) / float(total)) * 100.0))
    clamped = max(3, min(99, raw))
    return max(int(prev_pct or 0), clamped)


def is_plain_busy(repo: Path) -> dict:
    """The running rewrite's progress, or {} (a stale marker is removed)."""
    return active_busy_marker(plain_busy_file(repo), 6 * 3600)


def read_live_plain_settings() -> bool:
    """PLAIN_AFTER_CHECKPOINT, read live from herdr_loop_config.py (Settings edits apply to running processes)."""
    live = read_live_config_values({"PLAIN_AFTER_CHECKPOINT": cfg.PLAIN_AFTER_CHECKPOINT})
    return bool(live["PLAIN_AFTER_CHECKPOINT"])


def plain_models() -> tuple:
    """(writer, reviewer): model dicts or None. Built-in reviewer stays cross-provider if writer switches."""
    writer, _, _, _ = cfg.resolve_model_setting("PLAIN_MODEL")
    w_ok = writer if writer and writer.get("ok") else None
    reviewer, _, _ = resolve_cross_provider_reviewer("PLAIN_REVIEW_MODEL", w_ok["kind"] if w_ok else "", reload=False)
    return w_ok, reviewer


def _claim_why(c: dict) -> str:
    """The reason given for the claim's current status (as the Explorer's claimWhy)."""
    h = next((h for h in reversed(c.get("history") or []) if h.get("status") == c.get("status") and h.get("why")), {})
    return h.get("why", "")


def plain_sources(rv: dict) -> list:
    """Every piece the Explorer shows, in its order: [(key, kind, record text, what the reader sees above it)]."""
    from .questions import sources
    out, seen = sources(rv), set()

    def claim(cid: str, under: str) -> None:
        c = rv["claims"].get(cid)
        if not c or c.get("status") == "retracted" or cid in seen:
            return
        seen.add(cid)
        ev = [{"i": i, "kind": e.get("kind", ""), "shows": e["shows"]}
              for i, e in enumerate(c.get("evidence") or []) if str(e.get("shows") or "").strip()]
        st = c.get("status") or "proposed"
        out.append(("cl:" + cid, "claim", {"statement": c.get("statement", ""), "status": st,
                                            "status_reason": _claim_why(c), "evidence": ev},
                    f"status badge shown: {st}; under {under}"))
    for m in rv.get("milestones") or []:
        checks = m.get("checks") or []
        crit = [{"criterion": d, "state": (checks[i] or {}).get("state", "") if i < len(checks) and checks[i] else "",
                 "note": note_prose((checks[i] or {}).get("why", "")) if i < len(checks) and checks[i] else ""}
                for i, d in enumerate(m.get("done_when") or [])]
        out.append(("ms:" + m["id"], "milestone", {"id": m["id"], "title": m.get("title", ""),
                                                    "status": m.get("status", ""), "objective": m.get("objective", ""),
                                                    "where_it_stands": note_prose(m.get("stands", "")), "done_when": crit},
                    f"The milestones of the project, listed in order ({m['id']} is number "
                    f"{rv['milestones'].index(m) + 1} of {len(rv['milestones'])})"))
        for cid in m.get("claims") or []:
            claim(cid, f"milestone {m['id']}: {m.get('title', '')}")
    for cid in rv.get("claims") or {}:
        claim(cid, "project claims")
    return out


EXPERIMENT_BATCH = 20
_RUN_FACTS = ("paired_metrics", "comparison_role", "comparison_limits", "ranking_unknown", "id", "mode", "directive_kind", "hypothesis", "expected", "declared_hypotheses",
              "dataset", "split", "target", "budget", "comparison_group", "primary_metric", "metric_direction",
              "evidence_status", "superseded_by", "corrects_id", "is_baseline", "feasible", "constraints",
              "preregistered", "seed", "metrics", "raw_metrics", "notes", "arm", "baseline_id", "unit", "units",
              "denominator", "review_status", "review_concerns", "registration_state", "best_feasible", "highest_observed")


def _sample_runs(rows):
    """Reserve space for the whole comparison before adding longer predictions and notes."""
    selected = comparisons.select(rows, 24)
    multi = any(isinstance(r.get("metrics"), dict) and len(r["metrics"]) > 1 for r in rows)
    sample, room = [], 12000 if multi and len(rows) <= 24 else 4200
    # Give every arm a compact entry before adding prose or secondary facts.
    compact = len(selected) > 6
    for row in selected:
        arm = comparisons.compact_arm(row)
        if compact:
            arm = {k: v for k, v in arm.items() if k not in ("comparison_group", "notes", "target", "dataset",
                   "registration_state", "budget", "highest_observed")}
            if row.get("metrics"):
                numbers = comparisons.metric_facts(row, 6)
                if numbers:
                    arm["metrics"] = numbers
                    arm["other_metrics"] = len(row["metrics"]) - len(numbers)
        cost = len(json.dumps(arm)) + 2
        if cost <= room:
            sample.append(arm)
            room -= cost
    by_id = {r["id"]: r for r in selected}
    for arm in sample:
        row = by_id[arm["id"]]
        for k in ("hypothesis", "expected", "feasible", "constraints", "seed", "directive_kind", "notes"):
            if compact and k in ("hypothesis", "expected") and len(sample) > 10 and arm is not sample[0]:
                continue
            if k not in row or row[k] in (None, "", []):
                continue
            limit = 240 if k == "notes" else 420
            value = row[k] if len(str(row[k])) <= limit else str(row[k])[:limit]
            cost = len(json.dumps({k: value})) - (len(json.dumps({k: arm[k]})) if k in arm else 0)
            if cost <= room:
                arm[k] = value
                room -= cost
    return sample


def _experiment_source(key, rows, report=None):
    """Hash the complete scientific inputs. Bound what the writer sees, including large sweeps."""
    facts = [{k: r[k] for k in _RUN_FACTS if k in r and r[k] not in (None, "", [])} for r in rows]
    facts.sort(key=lambda f: (not f.get("is_baseline"), str(f["id"])))
    sample = _sample_runs(rows)
    label = ("Single run" if len(rows) == 1 else
             "Comparison" if key.startswith("expgrp:cg:") else "Step batch, no shared comparison assumed")
    source = {"type": label, "total": len(rows), "runs": sample, "omitted": len(rows) - len(sample),
              "source_hash": _hash(facts), "format": 3}
    if report:
        source["step_report"] = str(report["summary"])[:1600]
        source["step_reviews"] = report["verdicts"]
        if report.get("shared"):
            source["scope"] = "The report covers multiple groups. Use it for context only. Attribute numbers to these rows only."
    return key, "experiment", source, "Experiments"


def all_sources(rv, individual=()):
    """Retention is independent of the work selected in this pass."""
    sources = plain_sources(rv)
    for group, rows in experiment_groups(rv.get("experiments") or []).items():
        report = rv.get("experiment_reports", {}).get(group)
        sources.append(_experiment_source("expgrp:" + group, rows, report))
        for row in rows:
            key = "exp:" + row["id"]
            if key in individual:
                sources.append(_experiment_source(key, [row]))
    return sources


def _comparison_queues(rv, stale):
    # Keep a fixed front window: automatic refreshes never quietly drain an old project's backlog.
    groups = experiment_groups(rv.get("experiments") or [])
    keys = ["expgrp:" + key for key in groups]
    important = ["expgrp:" + k for k, rows in groups.items() if any(r.get("key_evidence") for r in rows)]
    window = list(dict.fromkeys(important[:10] + keys))[:EXPERIMENT_BATCH]
    return ([k for k in window if k in stale], [k for k in keys if k in stale and k not in window])


def _skip_claim_rewrites(rv: dict) -> bool:
    """Avoid auto-rewriting hundreds of individual claims once a project uses capabilities, questions, or objective-only mode."""
    return bool(
        rv.get("questions")
        or any(c.get("status") != "dropped" for c in (rv.get("capabilities") or []))
        or not rv.get("milestones")
    )


def _supplied_evidence_ids(src: dict) -> set:
    """Collect claim and experiment IDs explicitly supplied in a research source dict."""
    out = set()
    if not isinstance(src, dict):
        return out
    for list_key in ("recent", "comparison", "integration", "shared_context", "curated_arc", "runs", "claims"):
        for item in src.get(list_key) or []:
            if isinstance(item, dict):
                if item.get("id"):
                    out.add(str(item["id"]))
                if item.get("claim_id"):
                    out.add(str(item["claim_id"]))
    for key in ("branches", "children", "subquestions"):
        for child in src.get(key) or []:
            if isinstance(child, dict):
                out.update(_supplied_evidence_ids(child))
                for ex in child.get("example") or []:
                    if isinstance(ex, dict) and ex.get("id"):
                        out.add(str(ex["id"]))
    for item in src.get("system") or []:
        if isinstance(item, dict):
            for ex in item.get("comparisons") or []:
                if isinstance(ex, dict) and ex.get("id"):
                    out.add(str(ex["id"]))
    return out


def _plain_todo(rv, sources, items, scope, force):
    stale = {k for k, _, src, _ in sources if not (items.get(k) or {}).get("plain")
             or items[k].get("src") != _hash(src)}
    stale.difference_update(k for k, kind, src, _ in sources if kind == "story" and
                            (narrative.matches(src, items.get(k, {}).get("failed_src")) or
                             narrative.matches(src, items.get(k, {}).get("src"))))
    stale.update(k for k, kind, _, _ in sources if kind == "research" and
                 ((items.get(k) or {}).get("review") or {}).get("pass") is not True)
    recent, older = _comparison_queues(rv, stale)
    stories = [k for k, kind, _, _ in sources if kind == "story"]
    if scope == "timeline":
        chosen = set(stories[-2:])
    elif scope == "timeline:older":
        chosen = set([k for k in reversed(stories[:-2]) if k in stale][:2])
    elif scope in ("research", "chapters"):
        chosen = {k for k, kind, _, _ in sources if kind == "research" and (scope=="research" or not k.startswith("q:")) and (force or k in stale)}
    elif scope.startswith("comparison:"):
        chosen = {"expgrp:" + scope[len("comparison:"):]}
    elif scope.startswith("runs:"):
        rows = experiment_groups(rv.get("experiments") or []).get(scope[5:], [])
        chosen = set(["exp:" + e["id"] for e in rows if "exp:" + e["id"] in stale][:EXPERIMENT_BATCH])
    elif scope in ("comparisons:older", "comparisons:recent"):
        chosen = set(older[:EXPERIMENT_BATCH] if scope.endswith(":older") else recent)
    else:
        owner = _owner_milestone_map(rv)
        skip_claims = _skip_claim_rewrites(rv)
        chosen = {k for k, kind, _, _ in sources if kind not in ("experiment", "story") and (scope or not k.startswith("q:")) and (not scope or owner.get(k) == scope)
                  and (kind != "claim" or not skip_claims or scope or force)
                  and (force or k in stale)}
        if not scope:
            # Do not spend quota rewriting an imported project's entire history.
            chosen.update(k for k in stories[-2:] if force or k in stale)
        if not scope and not force:
            # A failed review already had its revision round. Wait for changed evidence
            # or an explicit retry before spending another automatic checkpoint on it.
            same_failed = {k for k, kind, src, _ in sources if kind == "experiment"
                           and (items.get(k, {}).get("failed_src") == _hash(src) or (
                               (items.get(k, {}).get("review") or {}).get("pass") is False
                               and items[k].get("src") == _hash(src)))}
            chosen.update(set(recent) - same_failed)
    return [s for s in sources if s[0] in chosen]


def _owner_milestone_map(rv: dict) -> dict:
    """Map every ms:/cl: key to its owning milestone id (or '' if unlinked)."""
    owner_ms = {}
    for m in rv.get("milestones") or []:
        mid = m.get("id") or ""
        if not mid:
            continue
        owner_ms["ms:" + mid] = mid
        for cid in m.get("claims") or []:
            owner_ms.setdefault("cl:" + cid, mid)
    return owner_ms


def _prioritize_todo(todo: list, rv: dict) -> list:
    """Order pieces to rewrite so active milestones (and their claims) run first, then blocked/planned/done."""
    if not todo:
        return []
    ms_status = {m["id"]: str(m.get("status") or "planned").lower() for m in (rv.get("milestones") or []) if m.get("id")}
    owner_ms = _owner_milestone_map(rv)
    ms_order = {m["id"]: i for i, m in enumerate(rv.get("milestones") or []) if m.get("id")}

    def sort_key(item):
        k = item[0]
        if item[1] == "story":
            return (-2, 0)
        if item[1] == "research":
            return (-1, 0)
        mid = owner_ms.get(k, "")
        prio = _STATUS_PRIORITY.get(ms_status.get(mid, ""), 5) if mid else 6
        return (prio, ms_order.get(mid, 999))

    return sorted(todo, key=sort_key)


def _parent_map(rv: dict) -> dict:
    """Map key -> ('ms', mid) so shown_under can substitute already-translated plain parent gists."""
    pm = {}
    for m in rv.get("milestones") or []:
        mid = m.get("id") or ""
        if not mid:
            continue
        for cid in m.get("claims") or []:
            pm.setdefault("cl:" + cid, ("ms", mid))
    return pm


def _shown_under_plain(key: str, default_under: str, parent_map: dict, plain_items: dict, chunk_texts: dict) -> str:
    """Substitute the translated plain gist of a claim's parent when already available."""
    par = parent_map.get(key)
    if not par:
        return default_under
    pkind, pid = par
    pkey = f"{pkind}:{pid}"
    pgist = (chunk_texts.get(pkey) or {}).get("gist") or ((plain_items.get(pkey) or {}).get("plain") or {}).get("gist")
    if not pgist:
        return default_under
    prefix = default_under.split("; under ", 1)[0] if "; under " in default_under else ""
    lead = f"{prefix}; under " if prefix else "under "
    return f"{lead}milestone {pid}: {pgist}"


def _json_block(text: str) -> dict:
    """The reply's JSON: its last fenced block that parses, or the whole reply."""
    for cand in [*reversed(re.findall(r"```(?:json)?\s*\n(.*?)\n\s*```", text or "", re.S)), text or ""]:
        try:
            d = json.loads(cand)
        except ValueError:
            continue
        if isinstance(d, dict):
            return d
    return {}


def _has_plan(src):
    """The overview and parent questions receive plans in the same branch digests the reviewer reads."""
    return any(src.get("planned") or []) or any(
        _has_plan(child) for key in ("branches", "children", "subquestions") for child in src.get(key, [])
    )


def _annotations(src, raw):
    """Optional reading aids only. Pin each to a row, a numeric measure and a
    literal span of the published step report. Never change ranking inputs."""
    rows = {r["id"]: r for r in src.get("runs", []) if r.get("id")}
    report = src.get("step_report") or ""
    seen, labels = set(), []
    if not report or not isinstance(raw, list):
        return []
    for item in raw[:24]:
        if not isinstance(item, dict):
            continue
        rid, key, label, quote = (item.get(k) for k in ("result", "metric", "label", "quote"))
        if not all(isinstance(v, str) and v.strip() for v in (rid, key, label, quote)):
            continue
        row = rows.get(rid, {})
        value = (row.get("metrics") or {}).get(key)
        if (type(value) not in (int, float) or (rid, key) in seen or len(label) > 64 or
                not 8 <= len(quote) <= 300 or quote not in report or re.search(r"[\n`<>]", label)
                or {narrative._norm_num(n) for n in narrative._NUMBER.findall(label)} - narrative._numbers(quote)):
            continue
        start = report.index(quote)
        seen.add((rid, key))
        labels.append(dict(result=rid, metric=key, value=value, label=label.strip(),
                           span=[start, start+len(quote)]))
    return labels


def _clean(kind: str, src: dict, raw) -> dict:
    """A writer's piece, kept to the fields its kind has (None if it's missing its gist)."""
    if kind == "story":
        return narrative.clean(src, raw)
    if kind == "research":
        if not isinstance(raw, dict) or any(not isinstance(raw.get(k), str) or not raw[k].strip()
                                            for k in ("title", "short_answer", "what_we_know", "why_uncertain")):
            return None
        out = {k: " ".join(str(raw.get(k) or "").split()) for k in FIELDS[kind]}
        if not _has_plan(src):
            out["whats_next"] = ""
        if isinstance(raw.get("how_it_works"), str) and raw["how_it_works"].strip():
            out["how_it_works"] = " ".join(raw["how_it_works"].split())
        if isinstance(raw.get("cited_evidence"), list):
            supplied = _supplied_evidence_ids(src)
            cited = list(dict.fromkeys(
                str(x).strip() for x in raw["cited_evidence"]
                if isinstance(x, str) and str(x).strip() in supplied
            ))
            if cited:
                out["cited_evidence"] = cited[:12]
        return out
    if kind == "experiment" and (not isinstance(raw, dict) or
                                 not all(isinstance(raw.get(k), str) and raw[k].strip() for k in FIELDS[kind])):
        return None
    if not isinstance(raw, dict) or not str(raw.get("question" if kind == "experiment" else "gist") or "").strip():
        return None
    out = {k: " ".join(str(raw.get(k) or "").split()) for k in FIELDS[kind]}
    if kind == "experiment" and (labels := _annotations(src, raw.get("labels"))):
        out["labels"] = labels
    if kind in ("finding", "claim"):
        out["why"] = strip_status_prefix(out.get("why", ""))
    if kind == "milestone":
        got = raw.get("checks") if isinstance(raw.get("checks"), list) else []
        out["checks"] = [{"what": " ".join(str((c or {}).get("what") or "").split()),
                          "how": strip_status_prefix((c or {}).get("how") or "")}
                         for c in (got + [{}] * len(src["done_when"]))[:len(src["done_when"])]]
    if kind == "claim":
        got = raw.get("evidence") if isinstance(raw.get("evidence"), dict) else {}
        out["evidence"] = {str(e["i"]): " ".join(str(got.get(str(e["i"])) or "").split())
                           for e in src["evidence"] if str(got.get(str(e["i"])) or "").strip()}
    return out


def _previous_feedback(item, src):
    """Reuse specific review advice on retry only while the source is identical."""
    review = item.get("review") or {}
    if item.get("failed_src") == _hash(src) and item.get("failure"):
        return {"earlier": item.get("draft_plain") or {}, "notes": item["failure"]}
    if review.get("pass") is False and review.get("notes") and item.get("src") == _hash(src):
        return {"earlier": item.get("plain") or {}, "notes": review["notes"]}
    return {}


def _passes(r: dict, lint_failures: int = 0) -> bool:
    try:
        if lint_failures > 0:
            return False
        return r.get("pass") is True and int(r.get("answerable") or 0) >= PASS and int(r.get("clarity") or 0) >= PASS \
            and r.get("accurate") is True
    except (TypeError, ValueError):
        return False


def _context(repo: Path, rv: dict) -> str:
    """Shared plain-language context from OBJECTIVE.md, capabilities, and story.md (terms & running examples)."""
    goals = rv.get("goals") or ""
    q = section(goals, "Question") or section(goals, "The question")
    if not q:
        body = re.sub(r"^\s*#\s+[^\n]*\n+", "", goals)
        q = re.split(r"\n\s*\n|\n#", body, maxsplit=1)[0]
    q = " ".join(q.split())
    parts = [f"\n\n## The project\nIts question, from `research/OBJECTIVE.md`: {q}"]
    names = [f"- {c['id']} {c['name']}" for c in rv.get("capabilities") or [] if c.get("status") != "dropped"]
    if names:
        parts.append("System parts in presentation order:\n" + "\n".join(names))
    obj_ex = heading_body(goals, "Running examples") or heading_body(goals, "Running example")
    story_txt = read_story(repo)
    st_ex = heading_body(story_txt, "Running examples") if story_txt else ""
    st_terms = heading_body(story_txt, "Terms") if story_txt else ""
    st_out = heading_body(story_txt, "Keep out of the main story") if story_txt else ""
    run_ex = (st_ex or obj_ex).strip()
    if run_ex:
        parts.append("\n### Running examples (ground abstract ideas in these)\n" + run_ex[:1200])
    if st_terms.strip():
        parts.append("\n### Term choices from `story.md` (follow these consistently)\n" + st_terms.strip()[:1400])
    if st_out.strip():
        parts.append("\n### Keep out of plain summaries\n" + st_out.strip()[:600])
    return "\n".join(parts) + "\n"


def _plain_cli_command(kind: str, args: list, prompt: str, repo: Path) -> list:
    """Single-turn read-only CLI command: disables built-in tools on Claude so every call is one fast completion."""
    if kind == "claude":
        return ["claude", "-p", prompt, "--output-format", "json"] + [str(a) for a in args] + [
            "--permission-mode", "dontAsk", "--tools", ""]
    return _cli_command(kind, args, prompt, repo)


def _call_with_session(
    model: dict,
    prompt: str,
    repo: Path,
    env,
    on_proc,
    is_stopped,
    what: str,
    *,
    session: str = "",
    fresh_prompt: str = "",
) -> tuple:
    """Single-turn no-tools JSON call with optional session resume and automatic fresh fallback."""
    text, sid, err = run_readonly_turn(
        model, prompt, repo,
        session=session, fresh_prompt=fresh_prompt, no_tools=True,
        env=env, on_proc=on_proc, is_stopped=is_stopped, what=what,
    )
    return _json_block(text), sid, err


def _prompt_pieces(pieces):
    """Cache fingerprints establish freshness locally. They have no meaning to a reader."""
    def present(piece):
        if piece["kind"] not in ("story", "research", "experiment") or "record" not in piece:
            return piece
        src = piece["record"]
        if piece["kind"] == "story":
            src = dict(src, events=[{k: v for k, v in e.items() if k != "source"} for e in src["events"]])
        return dict(piece, record={k: v for k, v in src.items() if k not in ("source_hash", "design_hash")})
    return json.dumps([present(p) for p in pieces], ensure_ascii=False, separators=(",", ":"))


def _cold_read_plain_chunk(
    keys: list,
    by_key: dict,
    texts: dict,
    shown_map: dict,
    terms: list,
    reviewer: dict,
    cold_prompt: str,
    env,
    on_proc,
    is_stopped,
    call,
) -> dict:
    """Run a blind cold read of a chunk from an empty scratch folder with ONLY shown_under, plain, and glossary."""
    pieces = [{"key": k, "kind": by_key[k][1], "shown_under": shown_map[k], "plain": texts[k]} for k in keys]
    prompt = (
        cold_prompt
        + "\n\n## Glossary\n" + json.dumps(terms, ensure_ascii=False)
        + "\n\n## Pieces\n```json\n" + _prompt_pieces(pieces) + "\n```\n"
    )
    cold_dir = Path(tempfile.mkdtemp(prefix="sloop-plain-cold-"))
    try:
        reply, err = call(reviewer, prompt, cold_dir, env, on_proc, is_stopped, "Cold-reading the plain words")
    finally:
        shutil.rmtree(cold_dir, ignore_errors=True)
    if err or not isinstance(reply, dict):
        return {}
    got = reply.get("items")
    return got if isinstance(got, dict) else {}


def summary_chunks(todo, *, ordered=False):
    chunks, cur = [], []
    for s in todo:  # a milestone's pieces stay together where they fit
        separate = cur and s[1] != cur[-1][1] and bool({s[1], cur[-1][1]} & {"research", "story"})
        limit = {"story": 1 if ordered else 2, "research": 2, "experiment": 4, "milestone": CHUNK // 2}.get(s[1], CHUNK)
        if separate or len(cur) >= limit:
            chunks.append(cur)
            cur = []
        cur.append(s)
    if cur:
        chunks.append(cur)
    return chunks


def _one_writer(fn):
    @wraps(fn)
    def exclusive(repo, *args, **kwargs):
        with advisory_lock(plain_file(repo)):
            return fn(repo, *args, **kwargs)
    return exclusive


@_one_writer
def generate_plain(
    repo: Path,
    trigger: str = "manual",
    env: dict = None,
    on_proc=None,
    is_stopped=None,
    call=None,
    force: bool = False,
    milestone: str = None,
    max_workers: int = MAX_WORKERS,
    resume: bool = False,
    keep_job_on_stop=None,
) -> dict:
    """Write plain-words versions of the pieces whose record text changed (or every piece when `force=True`,
    optionally scoped to one `milestone` id like `'M6'`). Supports checkpoint-and-resume via `.herdr-loop/plain-job.json`
    (`resume=True` finishes only remaining `pending_keys` without redoing completed chunks). Runs deterministic
    pre-review lint, blind cold read on round 0 (`PLAIN_COLD_READ`), accuracy review, and up to `REWRITES` targeted
    revision rounds. Active milestones run first, and multiple chunks run concurrently (`max_workers`). Saves
    `.herdr-loop/plain.json` as each chunk finishes. `call(model, prompt, repo, env, on_proc, is_stopped, what)` is for tests."""
    custom_call = call is not None
    call = call or (lambda m, pr, rp, ev, op, st, wh: _call_with_session(m, pr, rp, ev, op, st, wh)[0::2])
    writer, reviewer = plain_models()
    if not writer:
        raise ValueError("No model is installed to write plain words. Choose an installed Writer model in Research Record.")
    p = Paths(repo)
    p.root.mkdir(parents=True, exist_ok=True)
    snapshot = EvidenceSnapshot(p)
    rv = record_view(repo, snapshot=snapshot)
    store = load_json(plain_file(repo), {}) or {}
    if store.get("curated_links") or store.get("reading_links"):
        reading.attach_links(rv, store, repo=repo)
    scope = str(milestone or "").strip()
    job = (load_json(plain_job_file(repo), {}) or {}) if resume else {}
    if resume:
        scope = str(job.get("scope") or scope)
    history = scope.startswith("history:")
    if history and not reviewer:
        raise ValueError("Reading history requires an independent reviewer.")
    individual = set(store.get("items") or {})
    if scope.startswith("runs:") or resume:
        individual.update("exp:" + e["id"] for e in rv.get("experiments") or [])
    story_sources = narrative.sources(snapshot)
    srcs = all_sources(rv, individual) + story_sources
    keys = {s[0] for s in srcs}
    items = {k: v for k, v in (store.get("items") or {}).items() if history or k in keys}
    done_keys_init: list = []
    started_at = time.time()
    auto_resumes = 0
    if history:
        context = reading.review_context(repo, rv, writer, reviewer)
        srcs = reading.checked_todo(scope, snapshot, rv, srcs, items, context, resume=resume)
        start = reading.SCOPE.fullmatch(scope)[1]
        story_sources = story_sources[next((i for i, s in enumerate(story_sources) if s[0] == "story:" + start),
                                          len(story_sources)):]
    if resume:
        if isinstance(job, dict) and job.get("pending_keys"):
            scope = str(job.get("scope") or scope).strip()
            force = bool(job.get("force", force))
            if trigger == "resume":
                auto_resumes = int(job.get("auto_resumes") or 0) + 1
            started_at = float(job.get("started_at") or started_at)
            want_set = set(job.get("pending_keys") or [])
            done_keys_init = [k for k in (job.get("done_keys") or []) if k in keys and k not in want_set]
            todo = [s for s in srcs if s[0] in want_set]
        else:
            clear_plain_job(repo)
            return {"ok": True, "written": 0, "sent_back": 0}
    else:
        todo = srcs if history else _plain_todo(rv, srcs, items, scope, force)
        if trigger not in ("manual", "refresh", "rewrite") and not scope:
            todo = [entry for entry in todo if entry[1] not in ("milestone", "claim")]
    if not reviewer:
        todo = [s for s in todo if s[1] not in ("research", "experiment", "story")]
    store.update(items=items, last_error="", comparison_error=False)
    if not todo:
        save_json(plain_file(repo), store)
        clear_plain_job(repo)
        return {"ok": True, "written": 0, "sent_back": 0}
    if not history:
        todo = _prioritize_todo(todo, rv)
    chunks = summary_chunks(todo, ordered=history)
    continuity = narrative.continuity(story_sources, items, {k for k, kind, _, _ in todo if kind == "story"})
    prules = _plain_rules()
    ctx = _context(repo, rv)
    pmap = _parent_map(rv)
    cold_on = bool(getattr(cfg, "PLAIN_COLD_READ", True))
    busy_f = plain_busy_file(repo)
    job_f = plain_job_file(repo)
    state_lock = threading.Lock()
    cancel = threading.Event()
    stopped = lambda: bool(cancel.is_set() or (is_stopped and is_stopped()))  # noqa: E731
    active_stages: dict = {}
    chunk_sizes = {idx: len(ch) for idx, ch in enumerate(chunks)}
    stage_rank = {"rewriting": 5, "reviewing": 4, "cold_reading": 3, "fixing_lint": 2, "writing": 1}
    pending_keys = [s[0] for s in todo]
    done_keys = list(done_keys_init)
    total_all = len(done_keys) + len(pending_keys)
    init_pct = plain_progress_pct(len(done_keys), total_all, [], has_reviewer=bool(reviewer))
    busy = {
        "pid": os.getpid(), "t": time.time(), "started_at": started_at, "model": writer["name"],
        "reviewer": (reviewer or {}).get("name", ""), "trigger": trigger,
        "scope": scope, "done": len(done_keys), "total": total_all, "stage": "writing",
        "pct": init_pct, "active_chunks": 0, "chunks_done": 0, "chunks_total": len(chunks),
    }

    turns = int(job.get("turns", 0))
    cap = int(job.get("turn_limit", len(chunks) * (3 + int(cold_on) + 3 * REWRITES)))
    approved = int(job.get("approved", 0))

    def _save_job_locked(pid_val: int = None) -> None:
        save_json(job_f, {
            "pid": os.getpid() if pid_val is None else pid_val,
            "started_at": started_at, "updated_at": time.time(),
            "trigger": trigger, "force": bool(force), "scope": scope,
            "model": writer["name"], "reviewer": (reviewer or {}).get("name", ""),
            "pending_keys": list(pending_keys), "done_keys": list(done_keys),
            "turns": turns, "turn_limit": cap, "approved": approved,
            "total": total_all, "auto_resumes": auto_resumes,
        })

    save_json(busy_f, busy)
    _save_job_locked()
    written, sent_back, err, terms = 0, 0, "", []
    withheld = []
    failed_stories = []

    def _save_busy_locked() -> None:
        if active_stages:
            top = max((st for st, _ in active_stages.values()), key=lambda st: stage_rank.get(st, 0))
            busy["stage"] = top
        busy["active_chunks"] = len(active_stages)
        active_prog = [(chunk_sizes.get(ci, 0), st, rn) for ci, (st, rn) in active_stages.items()]
        busy["pct"] = plain_progress_pct(
            busy["done"], busy["total"], active_prog,
            has_reviewer=bool(reviewer), prev_pct=int(busy.get("pct") or 0),
        )
        busy["t"] = time.time()
        save_json(busy_f, busy)

    def _set_stage(cidx: int, stage: str, rnd: int = 0) -> None:
        with state_lock:
            active_stages[cidx] = (stage, rnd)
            _save_busy_locked()

    def before_turn():
        nonlocal turns
        if stopped():
            return "Stopped."
        if history:
            with state_lock:
                if turns >= cap:
                    return "Turn limit reached. Preview the remaining history again."
                turns += 1
                _save_job_locked()
        return ""

    def cold_call(*args):
        reason = before_turn()
        return ({}, reason) if reason else call(*args)

    def _process_chunk(cidx: int, chunk: list) -> None:
        nonlocal written, sent_back, err, approved
        if stopped():
            return
        if history and reading.live_due(p):
            with state_lock:
                err = "Paused for a live project update. Preview the remaining history to continue."
                cancel.set()
            return
        by_key = {s[0]: s for s in chunk}
        texts, reviews, notes = {}, {}, {}
        with state_lock:
            prior = {key: narrative.prior_chapters(src, items.get(key, {}))
                     for key, kind, src, _ in chunk if kind == "story"}

        failures = {}
        rejected_drafts = {}

        def clean_reply(k, reply):
            raw = (reply.get("items") or {}).get(k)
            if k in prior:
                errors = []
                result = narrative.revise(by_key[k][2], raw, prior[k], errors)
                if result and not continuity.get(k):
                    result["chapters"][0].pop("continue_run", None)
                if errors:
                    failures[k] = errors[0]
                    if isinstance(raw, dict) and raw:
                        rejected_drafts[k] = raw
                else:
                    failures.pop(k, None)
                    rejected_drafts.pop(k, None)
                return result
            return _clean(by_key[k][1], by_key[k][2], raw)

        chunk_terms: list = []
        chunk_sent_back = 0
        chunk_err = ""
        writer_sid, reviewer_sid = "", ""

        def invoke_json(model: dict, prompt: str, *, session: str = "", fresh_prompt: str = "", what: str = "") -> tuple:
            if reason := before_turn():
                return {}, "", reason
            if custom_call or history:
                reply, e = call(model, fresh_prompt or prompt, repo, env, on_proc, stopped, what)
                return reply, "", e
            return _call_with_session(
                model, prompt, repo, env, on_proc, stopped, what,
                session=session, fresh_prompt=fresh_prompt or prompt,
            )

        try:
            for rnd in range(REWRITES + 1):
                if stopped():
                    chunk_err = "Stopped."
                    break
                want = [k for k in by_key if k not in texts or k in notes]
                with state_lock:
                    items_snap = dict(items)
                    base_terms = list(terms)
                shown_map = {k: _shown_under_plain(k, by_key[k][3], pmap, items_snap, texts) for k in by_key}
                pieces = [{"key": k, "kind": by_key[k][1], "record": by_key[k][2], "shown_under": shown_map[k],
                           **({"earlier": texts.get(k) or rejected_drafts.get(k) or {}, "notes": notes[k]} if k in notes else
                              _previous_feedback(items_snap.get(k, {}), by_key[k][2]))} for k in want]
                for piece in pieces:
                    if note := continuity.get(piece["key"]):
                        piece["continuity"] = note
                    if previous := prior.get(piece["key"]):
                        piece["prior_chapters"] = previous
                _set_stage(cidx, "rewriting" if rnd else "writing", rnd)
                pieces_json = "\n## Pieces\n```json\n" + _prompt_pieces(pieces) + "\n```\n"
                retry = any("notes" in piece for piece in pieces)
                full_prompt = prules["writer"] + (REWRITE_NOTE if retry else "") + ctx + pieces_json
                if rnd and writer_sid:
                    delta_prompt = (
                        "# Plain words (read-only)\n"
                        "Continue in this session (same rules and project context)."
                        + REWRITE_NOTE + pieces_json
                    )
                else:
                    delta_prompt = full_prompt
                reply, new_wsid, e = invoke_json(
                    writer, delta_prompt, session=writer_sid if rnd else "", fresh_prompt=full_prompt,
                    what="Writing the plain words",
                )
                if new_wsid:
                    writer_sid = new_wsid
                if e or stopped():
                    chunk_err = e or "Stopped."
                    break
                for k in want:
                    got = clean_reply(k, reply)
                    if got:
                        texts[k] = got
                    elif k in prior:
                        texts.pop(k, None)
                        reviews.pop(k, None)
                chunk_terms += [t for t in reply.get("glossary") or [] if isinstance(t, dict)]

                # Deterministic plain-language lint on newly written pieces (shared rules/slides-lint.md + glossary + story.md)
                all_terms = base_terms + chunk_terms
                lrules, known_ac, known_hy = _repo_term_context(repo, extra_glossary=all_terms)
                lint_by_key = {
                    k: lint_plain_piece(by_key[k][1], texts[k], rules=lrules, known_ac=known_ac, known_hy=known_hy)
                    for k in want if k in texts
                }
                # Pre-review automatic deterministic repair pass (schema/number/citation + plain-language lint)
                # Runs on any round so a deterministic slip after reviewer edits never discards the whole batch.
                clean_bad = [k for k in want if k not in texts and k in failures and k in rejected_drafts]
                lint_bad = [k for k, lr in lint_by_key.items() if lr["failures"]]
                fix_bad = list(dict.fromkeys(clean_bad + lint_bad))
                if fix_bad and not stopped():
                    shown_map = {k: _shown_under_plain(k, by_key[k][3], pmap, items_snap, texts) for k in by_key}
                    fix_pieces = []
                    for k in fix_bad:
                        errs_k = ([failures[k]] if k in clean_bad else []) + (lint_by_key.get(k, {}).get("failures") or [])[:4]
                        fp = {
                            "key": k, "kind": by_key[k][1], "record": by_key[k][2], "shown_under": shown_map[k],
                            "earlier": texts.get(k) or rejected_drafts.get(k) or {},
                            "notes": " ".join(errs_k),
                        }
                        if note := continuity.get(k):
                            fp["continuity"] = note
                        if previous := prior.get(k):
                            fp["prior_chapters"] = previous
                        fix_pieces.append(fp)
                    _set_stage(cidx, "fixing_lint", rnd)
                    fx_json = "\n## Pieces\n```json\n" + _prompt_pieces(fix_pieces) + "\n```\n"
                    full_fx_prompt = prules["writer"] + LINT_FIX_NOTE + ctx + fx_json
                    delta_fx_prompt = (
                        "# Plain words (read-only)\n"
                        "Continue in this session (same rules and project context)."
                        + LINT_FIX_NOTE + fx_json
                    ) if writer_sid else full_fx_prompt
                    fx_reply, new_wsid, fx_e = invoke_json(
                        writer, delta_fx_prompt, session=writer_sid, fresh_prompt=full_fx_prompt,
                        what="Fixing plain-language checks",
                    )
                    if new_wsid:
                        writer_sid = new_wsid
                    if fx_e or stopped():
                        chunk_err = fx_e or "Stopped."
                        break
                    for k in fix_bad:
                        got = clean_reply(k, fx_reply)
                        if got:
                            texts[k] = got
                        elif k in prior:
                            texts.pop(k, None)
                            reviews.pop(k, None)
                    chunk_terms += [t for t in fx_reply.get("glossary") or [] if isinstance(t, dict)]
                    all_terms = base_terms + chunk_terms
                    lrules, known_ac, known_hy = _repo_term_context(repo, extra_glossary=all_terms)
                    for k in fix_bad:
                        if k in texts:
                            lint_by_key[k] = lint_plain_piece(
                                by_key[k][1], texts[k], rules=lrules, known_ac=known_ac, known_hy=known_hy
                            )

                if not reviewer:
                    break
                ask = [k for k in want if k in texts]
                missing = {k: (failures.get(k, "Return ordered chapters starting at 1.")
                               if by_key[k][1] == "story" else "Supply all required fields for " + by_key[k][1] + " as plain strings.")
                           for k in want if k not in texts and by_key[k][1] in ("experiment", "research", "story")}
                if not ask:
                    if missing and rnd < REWRITES:
                        notes = missing
                        continue
                    break
                shown_map = {k: _shown_under_plain(k, by_key[k][3], pmap, items_snap, texts) for k in by_key}
                cold_map = {}
                # Blind cold read runs strictly fresh on round 0; revision rounds verify targeted fixes in reviewer session
                if cold_on and rnd == 0:
                    _set_stage(cidx, "cold_reading", rnd)
                    cold_map = _cold_read_plain_chunk(
                        ask, by_key, texts, shown_map, all_terms, reviewer, prules["cold_read"],
                        env, on_proc, stopped, cold_call,
                    )
                    if stopped():
                        chunk_err = "Stopped."
                        break
                _set_stage(cidx, "reviewing", rnd)
                pieces = [{
                    "key": k, "kind": by_key[k][1], "shown_under": shown_map[k], "plain": texts[k],
                    "record": by_key[k][2],
                    **({"cold_read": cold_map[k]} if k in cold_map else {}),
                    **({"lint": lint_by_key[k]["failures"]} if lint_by_key.get(k, {}).get("failures") else {}),
                    **({"suggestions": lint_by_key[k]["warnings"]} if lint_by_key.get(k, {}).get("warnings") else {}),
                } for k in ask]
                rev_pieces_json = "\n\n## Pieces\n```json\n" + _prompt_pieces(pieces) + "\n```\n"
                full_rev_prompt = prules["review"] + ctx + "\n## Glossary\n" + json.dumps(all_terms, ensure_ascii=False) + rev_pieces_json
                if rnd and reviewer_sid:
                    delta_rev_prompt = (
                        "# Plain words review (read-only)\n\n"
                        "Continue in this session. Re-check ONLY the revised pieces below against your earlier notes, "
                        "their `record`, and any `lint` flags. Reply with ONLY one fenced ```json block."
                        + rev_pieces_json
                    )
                else:
                    delta_rev_prompt = full_rev_prompt
                reply, new_rsid, e = invoke_json(
                    reviewer, delta_rev_prompt, session=reviewer_sid if rnd else "", fresh_prompt=full_rev_prompt,
                    what="Reviewing the plain words",
                )
                if new_rsid:
                    reviewer_sid = new_rsid
                if e or stopped():
                    chunk_err = e or "Stopped."
                    break
                notes = {}
                for k in ask:
                    r = (reply.get("items") or {}).get(k)
                    r = r if isinstance(r, dict) else {"pass": False, "notes": "The reviewer didn't return this piece."}
                    lf = (lint_by_key.get(k) or {}).get("failures") or []
                    passed = _passes(r, lint_failures=len(lf))
                    note_txt = str(r.get("notes") or "").strip()
                    if lf and not passed:
                        lf_str = " ".join(lf[:3])
                        note_txt = (f"{lf_str} {note_txt}").strip() if note_txt else lf_str
                    reviews[k] = {
                        "pass": passed,
                        "answerable": r.get("answerable"),
                        "clarity": r.get("clarity"),
                        "accurate": r.get("accurate"),
                        "notes": note_txt[:600],
                        "rounds": rnd + 1,
                        **({"lint_failures": len(lf)} if lf else {}),
                    }
                    if not passed:
                        notes[k] = note_txt[:600] or "Make it simpler and clearer for a newcomer."
                notes.update(missing)
                if not notes or rnd == REWRITES:
                    break
                chunk_sent_back += len(notes)
        except Exception as exc:
            # A provider interruption is not an editorial verdict. Keep the
            # pending batch and count the attempted turn without publishing it.
            chunk_err = f"Summary interrupted ({type(exc).__name__}). Preview the remaining history again."
            if not history:
                raise
        finally:
            if history and not chunk_err and not stopped():
                try:
                    check = reading.prepare(repo, *reading.SCOPE.fullmatch(scope).groups()[:3])
                    if not reading.same_inputs(scope, check["scope"]):
                        chunk_err = "The selected evidence changed. Preview the range again."
                except (OSError, ValueError) as exc:
                    chunk_err = str(exc)
            with state_lock:
                active_stages.pop(cidx, None)
                now = time.time()
                if not chunk_err and is_stopped and is_stopped():
                    chunk_err = "Stopped."
                if not chunk_err:
                    for k, kind, src, _ in chunk:
                        if kind in ("experiment", "research", "story") and not reviews.get(k, {}).get("pass"):
                            previous = items.get(k, {})
                            if (previous.get("review") or {}).get("pass") is True and previous.get("src") == _hash(src):
                                continue
                            if kind == "story":
                                reason = failures.get(k) or notes.get(k) or "Review did not approve this chapter."
                                failed_stories.append(k)
                                items[k] = dict(previous, failed_src=_hash(src), failure=reason[:400])
                                continue
                            if kind == "experiment":
                                withheld.append(k)
                                if (previous.get("review") or {}).get("pass"):
                                    items[k] = dict(previous, failed_src=_hash(src), failure=notes.get(k, "")[:400])
                                else:
                                    items[k] = {"src": _hash(src), "review": reviews.get(k) or {"pass": False},
                                                "failed_src": _hash(src), "failure": notes.get(k, "")[:400]}
                                continue
                            if kind == "research":
                                withheld.append(k)
                                reason = (notes.get(k) or (reviews.get(k) or {}).get("notes")
                                          or "Review did not approve this summary.")
                                draft_t = dict(texts[k]) if isinstance(texts.get(k), dict) else None
                                if (previous.get("review") or {}).get("pass") is True and previous.get("plain"):
                                    kept = dict(previous, failed_src=_hash(src), failure=str(reason)[:400])
                                    if draft_t:
                                        kept["draft_plain"] = draft_t
                                    items[k] = kept
                                else:
                                    rec = {"src": _hash(src), "review": reviews.get(k) or {"pass": False},
                                           "failed_src": _hash(src), "failure": str(reason)[:400]}
                                    if draft_t:
                                        rec["draft_plain"] = draft_t
                                    items[k] = rec
                                continue
                        if k not in texts:
                            continue
                        t = dict(texts[k]) if isinstance(texts[k], dict) else texts[k]
                        cited_ev = t.pop("cited_evidence", None) if (kind == "research" and isinstance(t, dict)) else None
                        old = items.get(k, {})
                        items[k] = {"src": _hash(by_key[k][2]), "plain": t, "t": now, "model": writer["name"],
                                    "review": reviews.get(k) or {}, "reviewer": (reviewer or {}).get("name", "")}
                        if kind == "research":
                            from .questions import research_evidence_meta
                            dhash = research_evidence_meta(rv, k)["design_hash"]
                            if dhash:
                                items[k]["design_hash"] = dhash
                            items[k]["as_of"] = now
                            if cited_ev:
                                items[k]["cited_evidence"] = cited_ev
                        if (kind in ("story", "experiment") and old.get("plain") and
                                (old.get("review") or {}).get("pass") is True):
                            items[k]["previous"] = reading.version(old)
                        if kind == "story":
                            items[k]["refs"] = [e["event_ref"] for e in reading.story_events(snapshot, k, len(src["events"]))]
                            items[k]["event_count"] = len(src["events"])
                            items[k]["pins"] = narrative.pins(src, t)
                        if kind != "research" or reviews.get(k, {}).get("pass"):
                            written += 1
                            approved += 1
                    done_set = {s[0] for s in chunk}
                    pending_keys[:] = [k for k in pending_keys if k not in done_set]
                    for s in chunk:
                        if s[0] not in done_keys:
                            done_keys.append(s[0])
                    busy["done"] = len(done_keys)
                    busy["chunks_done"] += 1
                else:
                    if not err:
                        err = chunk_err
                        cancel.set()
                sent_back += chunk_sent_back
                terms.extend(chunk_terms)
                store.update(items=items, t=now)
                save_json(plain_file(repo), store)
                _save_busy_locked()
                if not stopped() or (keep_job_on_stop and keep_job_on_stop()):
                    _save_job_locked()

    try:
        workers = max(1, min(int(max_workers or 1), len(chunks)))
        if history:
            # Independent comparisons can share a wave. Finish each passage before
            # drafting its successor, then yield to any newly due live summary.
            idx = 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                while idx < len(chunks) and not stopped():
                    if chunks[idx][0][1] == "story":
                        continuity.update(narrative.continuity(story_sources, items, {chunks[idx][0][0]}))
                        _process_chunk(idx, chunks[idx])
                        idx += 1
                        continue
                    wave = []
                    while idx < len(chunks) and len(wave) < workers and chunks[idx][0][1] != "story":
                        wave.append(pool.submit(_process_chunk, idx, chunks[idx]))
                        idx += 1
                    for future in wave:
                        future.result()
        elif workers == 1:
            for idx, chunk in enumerate(chunks):
                if stopped():
                    if not err:
                        err = "Stopped."
                    break
                _process_chunk(idx, chunk)
                if err:
                    break
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool_exec:
                futs = [pool_exec.submit(_process_chunk, idx, chunk) for idx, chunk in enumerate(chunks)]
                for fut in concurrent.futures.as_completed(futs):
                    fut.result()
    finally:
        try:
            busy_f.unlink()
        except OSError:
            pass
    if terms and not history:
        try:
            merge_glossary_terms(repo, terms, source="plain")
        except OSError:
            pass
    if not err and pending_keys and stopped():
        err = "Stopped."
    keep_for_resume = bool(err and pending_keys and keep_job_on_stop and keep_job_on_stop())
    if keep_for_resume:
        with state_lock:
            _save_job_locked(pid_val=0)
    else:
        clear_plain_job(repo)
    issue = ""
    if withheld:
        issue = ("One experiment summary did" if len(withheld) == 1 else f"{len(withheld)} experiment summaries did")
        issue += " not pass review. You can retry from the experiment card."
    if history:
        first, last, mode = reading.SCOPE.fullmatch(scope).groups()[:3]
        store["history_update"] = dict(first=first, last=last, mode=mode, date=time.time(), turns=turns,
                                       cap=cap, approved=approved, remaining=total_all-approved,
                                       paused=bool(err), elapsed=round(time.time()-started_at))
    store.update(items=items, last_error=("" if keep_for_resume else err or issue),
                 comparison_error=bool(issue and not err), t=time.time(), trigger=trigger)
    save_json(plain_file(repo), store)
    return {"ok": not err, "written": written, "sent_back": sent_back, "error": err, "resumable": keep_for_resume,
            "history_update": store.get("history_update") if history else None,
            "failed_stories": len(failed_stories), "failed_experiments": len(withheld)}


def rewrite_request_plain(
    repo: Path,
    text: str,
    kind: str = "question",
    env: dict = None,
    call=None,
    is_stopped=None,
    about: str = "",
) -> dict:
    """Lint an incoming agent question or milestone proposal and run one fast read-only plain-language rewrite
    using the Milestones writer model: when lint flags internal clutter (file paths, hashes, IDs, `snake_case`,
    undefined jargon/coined compounds, or number dumps), and always when `about` is given (a team's question,
    with what the team is doing and the human's earlier answers, so the rewrite can say what happened).
    Fails open to original text on any error."""
    from .feed import question_for_display

    raw = str(text or "").strip()
    if not raw:
        return {"rewritten": False, "text": raw, "issues": []}
    issues = lint_request_text(repo, raw)
    about = str(about or "").strip()
    if not issues and not about:
        return {"rewritten": False, "text": raw, "issues": []}
    writer, _ = plain_models()
    if not writer:
        return {"rewritten": False, "text": raw, "issues": issues}
    root = Path(repo)
    rv = record_view(root)
    prules = _plain_rules()
    label = "Milestone proposal" if kind == "proposal" else "Question for the human"
    prompt = "\n".join([
        prules["request_rewrite"],
        _context(root, rv),
        *(["## About this request", about[:6000], ""] if about else []),
        "## Issues flagged in the agent's draft",
        *([f"- {x}" for x in issues[:8]] or ["- No clutter was flagged. Make it stand on its own for someone who "
                                              "hasn't followed the team's work (see What happened)."]),
        "",
        f"## Original {label} to rewrite",
        raw,
    ])
    try:
        if call is not None:
            rewritten, err = call(writer, prompt, root, env, None, is_stopped, "Rewriting request in plain language")
            rewritten = str(rewritten or "").strip()
        else:
            cmd = _guarded(_plain_cli_command(writer["kind"], writer.get("args") or [], prompt, root), root)
            rewritten, err = run_readonly(writer, cmd, root, env, None, is_stopped, "Rewriting request in plain language")
            rewritten = str(rewritten or "").strip()
    except Exception:
        return {"rewritten": False, "text": raw, "issues": issues}
    if err or not rewritten or len(rewritten) < 20:
        return {"rewritten": False, "text": raw, "issues": issues}
    # Strip accidental outer markdown fence if a model wrapped its reply
    m = re.match(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", rewritten, re.S | re.I)
    if m:
        rewritten = m.group(1).strip()
    if kind == "question":
        rewritten, _ = question_for_display(raw, rewritten)
        if not rewritten:
            return {"rewritten": False, "text": raw, "issues": issues}
    return {"rewritten": True, "text": rewritten[:12000], "issues": issues, "model": writer["name"]}


def plain_view(repo: Path, rv: dict) -> dict:
    """The Explorer's plain words: current versions plus lifecycle-aware capability/synthesis summaries."""
    from .questions import research_evidence_meta
    store = load_json(plain_file(repo), {}) or {}
    if "reading_links" not in rv and store.get("curated_links"):
        rv = dict(rv)
        reading.attach_links(rv, store, repo=repo)
    have = store.get("items") or {}
    items, stale = {}, 0
    missing_groups, outdated, research_stale = set(), [], 0
    skip_claims = _skip_claim_rewrites(rv)
    for key, kind, src, _ in all_sources(rv, have):
        it = have.get(key) or {}
        if kind == "research":
            r = it.get("review") or {}
            passed = r.get("pass") is True and bool(it.get("plain"))
            if passed and it.get("src") == _hash(src):
                entry = {"plain": it["plain"], "review": {"pass": True, "notes": r.get("notes", "")},
                         "state": "current", "as_of": it.get("as_of") or it.get("t")}
                if it.get("cited_evidence"):
                    entry["cited_evidence"] = it["cited_evidence"]
                items[key] = entry
            elif passed and not key.startswith("q:"):
                cited = [cid for cid in (it.get("cited_evidence") or []) if isinstance(cid, str)]
                meta = research_evidence_meta(rv, key, extra_ids=cited)
                as_of = float(it.get("as_of") or it.get("t") or 0)
                design_ok = bool(it.get("design_hash") and it.get("design_hash") == meta["design_hash"])
                contrary_since = [c for c in meta["contrary"]
                                  if (not cited or c["id"] not in cited) and (not as_of or not c.get("t") or c["t"] >= as_of)]
                shown_plain = (dict(it["plain"]) if design_ok
                               else {pk: pv for pk, pv in it["plain"].items() if pk != "how_it_works"})
                research_stale += 1
                stale += 1
                if cited:
                    invalidated = {
                        cid: (meta["bad_ids"][cid]["reason"] if cid in meta["bad_ids"]
                              else f"Cited evidence {cid} is no longer present.")
                        for cid in cited if cid in meta["bad_ids"] or cid not in meta["valid_ids"]
                    }
                    if invalidated:
                        outdated.append(key)
                        kept = {"how_it_works": it["plain"]["how_it_works"]} if (design_ok and it["plain"].get("how_it_works")) else {}
                        items[key] = {"plain": kept, "review": {"pass": True, "notes": r.get("notes", "")},
                                      "state": "invalidated", "as_of": as_of, "design_ok": design_ok,
                                      "invalidated": invalidated}
                    else:
                        items[key] = {"plain": shown_plain, "review": {"pass": True, "notes": r.get("notes", "")},
                                      "state": "stale_evidence", "as_of": as_of, "design_ok": design_ok,
                                      "cited_evidence": cited,
                                      **({"contrary_since": contrary_since[:4]} if contrary_since else {})}
                else:
                    # Conservative legacy recovery: without explicit cited_evidence, suppress on any new/pending/undated dispute or correction.
                    recent_bad = {
                        bid: info["reason"] for bid, info in meta["bad_ids"].items()
                        if info.get("pending") or info.get("t") is None or not as_of or info["t"] >= as_of - 60
                    }
                    if recent_bad:
                        outdated.append(key)
                        if design_ok and it["plain"].get("how_it_works"):
                            items[key] = {"plain": {"how_it_works": it["plain"]["how_it_works"]},
                                          "review": {"pass": True, "notes": r.get("notes", "")},
                                          "state": "invalidated", "as_of": as_of, "design_ok": True,
                                          "invalidated": dict(list(recent_bad.items())[:6])}
                    else:
                        items[key] = {"plain": shown_plain, "review": {"pass": True, "notes": r.get("notes", "")},
                                      "state": "legacy", "as_of": as_of, "design_ok": design_ok, "legacy": True,
                                      **({"contrary_since": contrary_since[:4]} if contrary_since else {})}
            else:
                if it:
                    outdated.append(key)
                if not key.startswith("q:"):
                    research_stale += 1
                    stale += 1
        elif kind == "experiment" and (it.get("review") or {}).get("pass") is False:
            if key.startswith("expgrp:"):
                missing_groups.add(key)
        elif it.get("src") == _hash(src) and it.get("plain"):
            r = it.get("review") or {}
            items[key] = {"plain": it["plain"], "review": {"pass": r.get("pass"), "notes": r.get("notes", "")}}
            if kind == "experiment" and it.get("previous"):
                items[key]["has_previous"] = True
        elif kind != "experiment":
            stale += int(kind != "claim" or not skip_claims)
        elif key.startswith("expgrp:"):
            missing_groups.add(key)
    # Read old summaries while their exact sources match. Never queue another Finding rewrite.
    for fid, f in (rv.get("findings") or {}).items():
        key = "fd:" + fid
        it = have.get(key)
        if it and not f.get("dropped") and it.get("plain") and it.get("src") == _hash({
                "statement": f.get("statement", ""), "why_it_matters": f.get("why", ""),
                "status": f.get("status") or "emerging"}):
            items[key] = {"plain": it["plain"], "review": it.get("review") or {}}
    recent, older = _comparison_queues(rv, missing_groups)
    busy = is_plain_busy(repo)
    w_res, w_cfg, w_eff, _ = cfg.resolve_model_setting("PLAIN_MODEL")
    r_res, r_cfg, r_eff, _ = cfg.resolve_model_setting("PLAIN_REVIEW_MODEL")
    writer, reviewer = plain_models()
    return {
        "items": items, "stale": stale, "outdated": outdated,
        "research_stale": research_stale, "review_ok": bool(reviewer),
        "comparisons": {"recent": len(recent), "older": len(older),
                        "ready": sum(k.startswith("expgrp:") for k in items)},
        "busy": {k: busy.get(k) for k in ("done", "total", "stage", "pct", "started_at", "model", "reviewer", "scope", "active_chunks", "chunks_done", "chunks_total", "t")} if busy else None,
        "last_error": store.get("last_error", ""), "comparison_error": store.get("comparison_error", False),
        "auto": read_live_plain_settings(),
        "model_ok": bool(writer),
        "model_configured": w_cfg, "model_effective": (writer["name"] if writer else w_eff),
        "review_configured": r_cfg, "review_effective": (reviewer["name"] if reviewer else r_eff),
    }
