"""Overview Slides generation, review, diffing, progress tracking, and standalone HTML export."""
from __future__ import annotations

import base64
import html
import json
import mimetypes
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from . import config as cfg, slides_update as update
from .gitops import git, is_git
from .jobs import (
    active_busy_marker,
    extract_json_block as _slides_json_block,
    resolve_cross_provider_reviewer,
    resumable_job_state,
)
from .prompts import load_rules, rules_dir
from .record import has_record, parse_milestones
from .slides_lint import (
    compact_lint,
    deck_headlines,
    deck_text,
    find_numbers,
    format_lint_feedback,
    lint_repo_deck,
    parse_slides,
)
from .slides_story import (
    _changes_since,
    build_inputs,
    check_storyline,
    critique_storyline,
    extract_story_and_storyline,
    format_critic_feedback,
    format_fit_feedback,
    inputs_note,
    load_storyline,
    outline_needs_refresh,
    outline_state_file,
    parse_story,
    read_story,
    record_story_state,
    save_outline_state,
    save_storyline,
    story_file,
    story_needs_revision,
    story_state_file,
    story_template,
    storyline_eras,
    storyline_file,
    storyline_structure_changed,
    write_story,
)
from .util import (
    Paths,
    clip_words,
    directive_plain,
    heading_body,
    jsonl_dicts,
    load_json,
    mtime,
    newest,
    objective_file,
    read_marker,
    read_text,
    rel,
    save_json,
    section,
    strip_markers,
    team_of,
)



def is_html_deck(text: str) -> bool:
    return bool(re.search(r"<section\b", text or "", re.I))


def split_slides(text: str) -> list:
    """A deck's slides as [(title, text)]. An HTML deck is a series of <section> elements, each titled by its first
    <h1> or <h2>. In an older Markdown deck, slides are separated by a line of just `---` outside code blocks, and a
    slide's title is its first heading."""
    if is_html_deck(text):
        out = []
        for m in re.finditer(r"<section\b[^>]*>(.*?)</section\s*>", text, re.S | re.I):
            body = m.group(0).strip()
            h = re.search(r"<h([12])\b[^>]*>(.*?)</h\1\s*>", m.group(1), re.S | re.I)
            title = " ".join(html.unescape(re.sub(r"<[^>]*>", "", h.group(2))).split()) if h else ""
            out.append((title or f"Slide {len(out) + 1}", body))
        return out
    parts, cur, fence = [], [], False
    for line in text.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        if not fence and line.strip() == "---":
            parts.append(cur)
            cur = []
        else:
            cur.append(line)
    parts.append(cur)
    out = []
    for lines in parts:
        body = "\n".join(lines).strip()
        if body:
            m = re.search(r"^#{1,3}\s+(.+?)\s*#*$", body, re.M)
            out.append((m.group(1).strip() if m else body.splitlines()[0][:80], body))
    return out


def slide_entries(text: str) -> list:
    """A deck's slides as [{id, title, body, section}]. Keeps `split_slides()` unchanged for older callers."""
    if is_html_deck(text):
        out = []
        for m in re.finditer(r"<section\b([^>]*)>(.*?)</section\s*>", text, re.S | re.I):
            attrs, inner = m.group(1), m.group(2)
            body = m.group(0).strip()
            h = re.search(r"<h([12])\b[^>]*>(.*?)</h\1\s*>", inner, re.S | re.I)
            title = " ".join(html.unescape(re.sub(r"<[^>]*>", "", h.group(2))).split()) if h else ""
            sm = re.search(r"""\bdata-slide-id\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", attrs or "", re.I)
            raw_id = next((g for g in sm.groups() if g is not None), "") if sm else ""
            sid = re.sub(r"[^a-z0-9_-]", "", raw_id.strip().lower())[:64]
            cm = re.search(r"""\bdata-section\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", attrs or "", re.I)
            sec = next((g for g in cm.groups() if g is not None), "") if cm else ""
            out.append({"id": sid, "title": title or f"Slide {len(out) + 1}", "body": body, "section": sec})
        return out
    return [{"id": "", "title": t, "body": b, "section": ""} for t, b in split_slides(text)]


def _evidence_sig(body: str, sl_entry: dict = None) -> tuple:
    """Signature of numbers, links, figures, tables, drawings, and storyline evidence on one slide."""
    parsed = parse_slides(body)
    if parsed:
        p = parsed[0]
        vis = " ".join([p["sub"], *p["lines"]])
        nums = tuple(find_numbers(vis))
        links = tuple(sorted(p["links"]))
        imgs = tuple(p["images"])
        labels = tuple(p["labels"])
    else:
        nums = tuple(find_numbers(body))
        links, imgs, labels = (), (), ()
    sl_ev = tuple(sorted(str(x) for x in ((sl_entry or {}).get("evidence") or [])))
    sl_nums = tuple((str(x.get("text") or ""), str(x.get("vs") or "")) for x in ((sl_entry or {}).get("numbers") or []) if isinstance(x, dict))
    return (nums, links, imgs, labels, sl_ev, sl_nums)


def slides_diff_detail(old: str, new: str, old_storyline: dict = None, new_storyline: dict = None) -> dict:
    """Detailed diff of two decks: keyed by `data-slide-id` when both versions carry ids (falling back to title),
    classifying each change into `belief` (headline shifted), `new`, `removed`, `evidence` (same headline, new
    support/numbers/visuals), or `wording` (prose-only edits)."""
    old_e, new_e = slide_entries(old), slide_entries(new)
    use_ids = bool(old_e and new_e and any(x["id"] for x in old_e) and any(x["id"] for x in new_e))
    old_sl_map = {str(s.get("id") or "").lower(): s for s in ((old_storyline or {}).get("slides") or []) if isinstance(s, dict) and s.get("id")}
    new_sl_map = {str(s.get("id") or "").lower(): s for s in ((new_storyline or {}).get("slides") or []) if isinstance(s, dict) and s.get("id")}

    old_by_id = {x["id"]: x for x in old_e if x["id"]}
    old_by_title = {x["title"]: x for x in old_e}
    matched_old = set()

    changed_titles, added_titles, removed_titles = [], [], []
    changes, belief_changes = [], []
    wording_count = 0

    for ne in new_e:
        oe = None
        if use_ids and ne["id"] and ne["id"] in old_by_id:
            oe = old_by_id[ne["id"]]
            matched_old.add(("id", oe["id"]))
        elif ne["title"] in old_by_title and (not use_ids or not ne["id"] or not old_by_title[ne["title"]]["id"]):
            oe = old_by_title[ne["title"]]
            matched_old.add(("title", oe["title"]))

        if oe is None:
            added_titles.append(ne["title"])
            changes.append({"id": ne["id"], "kind": "new", "title": ne["title"]})
            continue

        if oe["body"] == ne["body"]:
            continue

        changed_titles.append(ne["title"])
        if oe["title"] != ne["title"]:
            item = {"id": ne["id"], "kind": "belief", "title": ne["title"], "was": oe["title"], "now": ne["title"]}
            changes.append(item)
            belief_changes.append({"id": ne["id"], "was": oe["title"], "now": ne["title"]})
        else:
            osig = _evidence_sig(oe["body"], old_sl_map.get(oe["id"]))
            nsig = _evidence_sig(ne["body"], new_sl_map.get(ne["id"]))
            if osig != nsig:
                changes.append({"id": ne["id"], "kind": "evidence", "title": ne["title"]})
            else:
                wording_count += 1
                changes.append({"id": ne["id"], "kind": "wording", "title": ne["title"]})

    new_ids = {x["id"] for x in new_e if x["id"]}
    new_titles = {x["title"] for x in new_e}
    for oe in old_e:
        if use_ids and oe["id"]:
            if ("id", oe["id"]) in matched_old or oe["id"] in new_ids:
                continue
        else:
            if ("title", oe["title"]) in matched_old or oe["title"] in new_titles:
                continue
        removed_titles.append(oe["title"])
        changes.append({"id": oe["id"], "kind": "removed", "title": oe["title"]})

    return {
        "changed": changed_titles,
        "added": added_titles,
        "removed": removed_titles,
        "changes": changes,
        "belief_changes": belief_changes,
        "wording_count": wording_count,
    }


def slides_diff(old: str, new: str) -> dict:
    """Which slides (by id when present, else title) a new version of the deck changed, added and removed."""
    d = slides_diff_detail(old, new)
    return {"changed": d["changed"], "added": d["added"], "removed": d["removed"]}


SLIDES_JOB_MAX_AGE = 24 * 3600
SLIDES_JOB_MAX_AUTO_RESUMES = 3


def slides_busy_file(repo: Path) -> Path:
    return Paths(repo).slides / "busy.json"


def slides_err_file(repo: Path) -> Path:
    return Paths(repo).slides / "last-error.json"


def slides_job_file(repo: Path) -> Path:
    return Paths(repo).slides / "job.json"


def clear_slides_job(repo: Path, *, remove_draft: bool = True) -> None:
    for f in (slides_job_file(repo), *((Paths(repo).slides / "draft.html",) if remove_draft else ())):
        try:
            f.unlink()
        except OSError:
            pass


def resumable_slides_job(repo: Path) -> dict:
    """Return an interrupted standalone slides job checkpoint ready to auto-resume, or {} if none/expired/active."""
    return resumable_job_state(
        slides_job_file(repo),
        max_age_sec=SLIDES_JOB_MAX_AGE,
        max_auto_resumes=SLIDES_JOB_MAX_AUTO_RESUMES,
        is_busy=lambda: bool(is_slides_busy(repo)),
        clear_fn=lambda: clear_slides_job(repo),
    )


def is_slides_busy(repo: Path) -> dict:
    """Return busy metadata dict if standalone Overview Slides generation is currently running, else {}."""
    return active_busy_marker(slides_busy_file(repo), max(cfg.CHAT_TIMEOUT_SEC + 60, 1200))


def resolve_reporter_model(override: str = "") -> tuple:
    """Resolve REPORTER_MODEL against installed CLIs; empty setting uses resolve_role_spec('reporter')."""
    cfg.reload_if_changed()
    chosen, configured, eff_lbl, models = cfg.resolve_model_setting("REPORTER_MODEL", override)
    if not override and not configured:
        eff_kind = cfg.resolve_role_spec("reporter")["kind"]
        if any(m["kind"] == eff_kind and m["ok"] for m in models):
            chosen, _, eff_lbl, models = cfg.resolve_model_setting("REPORTER_MODEL", eff_kind)
    return chosen, configured, eff_lbl, models


def extract_slides_html(raw: str) -> str:
    """Extract clean <section>...</section> slide elements from model output, stripping wrappers and <script>."""
    txt = str(raw or "")
    # Drop optional fenced code block markers while preserving section HTML inside
    sections = []
    for m in re.finditer(r"<section\b[^>]*>.*?</section\s*>", txt, re.S | re.I):
        sec = re.sub(r"<script\b[^>]*>.*?</script\s*>", "", m.group(0), flags=re.S | re.I).strip()
        if sec:
            sections.append(sec)
    return "\n\n".join(sections)


def _extract_slides_note(raw: str) -> str:
    txt = str(raw or "")
    m = re.search(r"(?im)^##\s*(?:Note|For the human)\s*\n+(.+)$", txt, re.S)
    if not m:
        return ""
    note = m.group(1)
    note = re.sub(r"<section\b[^>]*>.*?</section\s*>", "", note, flags=re.S | re.I)
    note = re.sub(r"```.*?```", "", note, flags=re.S)
    return note.strip()[:3000]


SLIDES_REWRITES = 2
SLIDES_PASS = 4  # lowest clarity and narrative score (of 5) that passes

SLIDES_REVIEW_PROMPT = """# Slides review (read-only)

You are reviewing an Overview Slides deck written for a smart researcher or newcomer from an adjacent field.
**You can read this project folder (`research/OBJECTIVE.md`, `research/MILESTONES.md`, `research/CLAIMS.md`,
`.herdr-loop/results.jsonl`), but NEVER create, modify, or delete any file.**

The deck is given below as text, slide by slide: each slide's number, category and kind (cover, divider or content),
its title, subtitle and body, the labels inside its drawings, and its figures. Code extracted this from the deck's
HTML. Use the separate rendered previews when available to inspect the layout. Automatic checks count words,
numbers, claim links and internal names, so don't recount; judge what the counts mean for a reader.

Check the deck strictly against these four standards:
1. **Pithy conceptual titles & smooth 3-act flow:** Are titles intuitive, pithy, and conceptual (3–9 words, zero semicolons, zero 15+ word mini-abstracts), with detailed takeaways in `<p class="sub">`? Does Slide 1's cover title summarize the project's overarching scientific objective (NOT narrow implementation details or results), and does Slide 2 summarize the project's scientific objectives cleanly (free of implementation/results)? Does the deck then flow smoothly through: (1) Conceptual System (`system`: full system overview and **2 consecutive slides per technical piece** — Slide 1 explaining the conceptual idea, Slide 2 explaining how it is or will be implemented algorithmically), (2) Chronological Implementation (`implementation`: milestones `M1..Mn` in order clearly differentiating completed results & interpretations from planned / not-yet-run experiments), and (3) Final System Status Board (`status`: returning to Act 1's exact system pieces with completion status, linked milestones, and what remains)?
2. **Categories & transitions:** Does every slide carry a clear `data-section` (`system`, `implementation`, `status`, optional `appendix`), with section divider slides between acts?
3. **Accuracy & candor against the record:** Do headline numbers, baselines/targets, milestone statuses, claim statuses, completed-vs-planned boundaries, and caveats match `research/` and `.herdr-loop/results.jsonl` faithfully?
4. **Substance, plain language & 1280×720 fit:** No internal loop jargon (`t1`, `D003`, raw step/file IDs), no engineering-plumbing slides, no parenthetical stat dumps, no bare bullet walls, and clear conceptual + algorithmic explanations across each piece's Idea and Method slides (~65–220 words on Conceptual System, ~65–165 on Implementation/Status).

If the researcher requested a specific change, verify the deck actually fulfilled it.

Reply with only one fenced ```json block:
```json
{
  "pass": true,
  "clarity": 5,
  "narrative": 5,
  "accurate": true,
  "summary": "One concise sentence summarizing overall quality or the main gap.",
  "issues": [
    {"slide": "Exact slide title or 'Deck structure'", "problem": "What is wrong or unclear", "fix": "Concrete fix"}
  ]
}
```
Set `pass: false` if any serious gap, inaccuracy, jargon wall, missing category/divider, or overcrowded slide needs
revision (`issues` may be `[]` when `pass: true`)."""


def slides_reviewer_model(writer_kind: str = "") -> tuple:
    """Resolve SLIDES_REVIEW_MODEL. Empty setting (or unpinned built-in default matching `writer_kind`) prefers an
    installed CLI of a DIFFERENT kind than `writer_kind`, falling back to `writer_kind` / first installed when
    only one CLI is available. Returns (reviewer_or_None, configured_spec, effective_label)."""
    return resolve_cross_provider_reviewer("SLIDES_REVIEW_MODEL", writer_kind)


def slides_models(override: str = "") -> tuple:
    """(writer, reviewer): model dicts or None for Overview Slides generation & review."""
    writer, _, _, _ = resolve_reporter_model(override)
    w_ok = writer if writer and writer.get("ok") else None
    reviewer, _, _ = slides_reviewer_model(w_ok["kind"] if w_ok else "")
    return w_ok, reviewer


SLIDES_COLD_READ_PROMPT = """# Slides cold read (read-only, deck text only)

You are reading an Overview Slides deck as a smart researcher from an adjacent field who has NEVER seen this project before.
**Do NOT read, search, create, modify, or delete any files.** Answer STRICTLY from the deck text pasted below. If the deck does not clearly answer a question, write `"can't tell"`.

Reply with ONLY one fenced ```json block:
```json
{
  "title_only_story": "2–3 plain sentences from the numbered headlines alone.",
  "newcomer_answers": [{"q": 1, "answer": "Short answer from the deck, or can't tell."}],
  "operator_answers": [{"q": 1, "answer": "Short answer from the deck, or can't tell."}],
  "stuck_slides": ["Slide title: why you got stuck"],
  "stuck_terms": ["unexplained term or phrase"]
}
```"""


def _slides_review_rules() -> tuple:
    """Load (cold_read_prompt, accuracy_prompt) from `rules/slides-review.md`, falling back to built-in prompts."""
    raw = read_text(rules_dir() / "slides-review.md")
    if raw.strip():
        clean = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
        # Each block has its own title and nested probe headings. heading_body stops at the title.
        cold, _, acc = clean.partition("## Cold read")[2].partition("## Accuracy check")
        cold, acc = cold.strip(), acc.strip()
        if cold and acc:
            return cold, acc
    return SLIDES_COLD_READ_PROMPT, SLIDES_REVIEW_PROMPT


def _slides_review_passes(r: dict, has_cold_read: bool = False, lint_failures: int = 0) -> bool:
    try:
        if lint_failures > 0:
            return False
        if r.get("pass") is not True or r.get("accurate") is not True:
            return False
        if int(r.get("clarity") or 0) < SLIDES_PASS or int(r.get("narrative") or 0) < SLIDES_PASS:
            return False
        if has_cold_read and r.get("probes") is not None and int(r.get("probes") or 0) < SLIDES_PASS:
            return False
        return True
    except (TypeError, ValueError):
        return False


def format_slides_review_feedback(review: dict) -> str:
    """Format a failed slide review into concise actionable instructions for the writer."""
    if not isinstance(review, dict):
        return ""
    lines = ["## Reviewer feedback to address"]
    if review.get("summary"):
        lines.append(f"Overall: {review['summary']}")
    bad_probes = [
        p for p in (review.get("probe_scores") or [])
        if isinstance(p, dict) and str(p.get("grade") or "").lower() in ("wrong", "can't tell", "cant tell", "partly right")
    ]
    if bad_probes:
        lines.append("Cold-reader comprehension gaps (deck alone failed to answer cleanly):")
        for bp in bad_probes[:6]:
            note = f" — {bp['note']}" if bp.get("note") else ""
            lines.append(f"- Probe {bp.get('probe', '?')}: **{bp.get('grade', '?')}**{note}")
    stuck = (review.get("cold_read") or {}).get("stuck_terms") or []
    if stuck:
        lines.append("- Terms that stalled the cold reader: " + ", ".join(str(x) for x in stuck[:8]))
    issues = review.get("issues") or []
    for it in issues[:12]:
        if not isinstance(it, dict):
            continue
        sl = str(it.get("slide") or "Deck").strip()
        prob = str(it.get("problem") or "").strip()
        fix = str(it.get("fix") or "").strip()
        if prob or fix:
            lines.append(f"- **{sl}:** {prob}" + (f" -> *Fix:* {fix}" if fix else ""))
    if len(lines) == 1:
        lines.append("- Improve narrative flow, clarity, and visual fit so a newcomer can follow cleanly.")
    lines.append("\nFix every issue above while preserving everything that already worked well.")
    return "\n".join(lines)


def _format_cold_read_for_review(cold: dict) -> str:
    """Render a cold-read report cleanly for the accuracy reviewer."""
    if not isinstance(cold, dict) or not cold:
        return ""
    L = ["## Cold read (deck text only, zero project access)"]
    if cold.get("title_only_story"):
        L.append(f"**Title-only story:** {cold['title_only_story']}")
    na = cold.get("newcomer_answers") or []
    if na:
        L.append("**Newcomer probe answers:**")
        for a in na[:10]:
            if isinstance(a, dict):
                L.append(f"- N{a.get('q', '?')}: {a.get('answer', '')}")
    oa = cold.get("operator_answers") or []
    if oa:
        L.append("**Operator probe answers:**")
        for a in oa[:6]:
            if isinstance(a, dict):
                L.append(f"- O{a.get('q', '?')}: {a.get('answer', '')}")
    if cold.get("stuck_slides"):
        L.append("**Slides where the cold reader got stuck:** " + "; ".join(str(x) for x in cold["stuck_slides"][:8]))
    if cold.get("stuck_terms"):
        L.append("**Unexplained terms flagged by the cold reader:** " + ", ".join(str(x) for x in cold["stuck_terms"][:12]))
    return "\n".join(L)


def cold_read_slides_deck(
    deck_html: str,
    reviewer: dict,
    env=None,
    on_proc=None,
    is_stopped=None,
    call=None,
) -> tuple:
    """Run the blind cold read from an empty scratch folder with ONLY the deck's headlines and extracted text.
    Returns (cold_read_dict_or_None, error_str)."""
    from .briefing import _cli_command, _guarded, run_readonly

    if not reviewer or not reviewer.get("ok") or not str(deck_html or "").strip():
        return None, ""
    cold_prompt, _ = _slides_review_rules()
    prompt = "\n".join([
        cold_prompt,
        "",
        "## Slide headlines only (for Step 1 — read these first)",
        "```text",
        deck_headlines(deck_html),
        "```",
        "",
        "## Full deck text (for Steps 2–4)",
        "```text",
        _clip_text(deck_text(deck_html), REVIEW_TEXT_MAX),
        "```",
    ])
    cold_dir = Path(tempfile.mkdtemp(prefix="sloop-cold-"))
    try:
        if call is not None:
            raw, err = call(reviewer, prompt, cold_dir, env, on_proc, is_stopped, "Cold-reading the slides")
            parsed = raw if isinstance(raw, dict) else _slides_json_block(str(raw or ""))
        else:
            cmd = _guarded(_cli_command(reviewer["kind"], reviewer.get("args") or [], prompt, cold_dir), cold_dir)
            text, err = run_readonly(reviewer, cmd, cold_dir, env, on_proc, is_stopped, "Cold-reading the slides")
            parsed = _slides_json_block(text)
    finally:
        shutil.rmtree(cold_dir, ignore_errors=True)
    if err or not parsed:
        return None, err or "The cold reader didn't return structured JSON."
    na = [
        {"q": x.get("q"), "answer": " ".join(str(x.get("answer") or "").split())[:260]}
        for x in (parsed.get("newcomer_answers") or [])[:10] if isinstance(x, dict)
    ]
    oa = [
        {"q": x.get("q"), "answer": " ".join(str(x.get("answer") or "").split())[:260]}
        for x in (parsed.get("operator_answers") or [])[:6] if isinstance(x, dict)
    ]
    cold = {
        "title_only_story": " ".join(str(parsed.get("title_only_story") or "").split())[:600],
        "newcomer_answers": na,
        "operator_answers": oa,
        "stuck_slides": [" ".join(str(x).split())[:200] for x in (parsed.get("stuck_slides") or [])[:10] if str(x).strip()],
        "stuck_terms": [" ".join(str(x).split())[:80] for x in (parsed.get("stuck_terms") or [])[:15] if str(x).strip()],
        "reviewer": reviewer["name"],
    }
    return cold, ""


REVIEW_TEXT_MAX = 90000   # chars of deck text in the review prompt: a prompt is one argument, and Linux caps one at 128 KB


def _clip_text(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n].rsplit("\n--- Slide ", 1)[0] + "\n(the rest of the deck is cut here)\n"


def review_slides_deck(
    repo: Path,
    deck_html: str,
    reviewer: dict,
    requests: list = (),
    env=None,
    on_proc=None,
    is_stopped=None,
    call=None,
    html_path: str = "",
    cold_read: dict = None,
    lint: dict = None,
    story_text: str = "",
    run_cold_read=None,
    session_box: dict = None,
    update_scope=None,
) -> tuple:
    """Review an HTML slide deck with a read-only second model (optionally preceded by a blind cold read).
    When `session_box` is provided across rounds, revision rounds resume the reviewer's accuracy-check session
    so it doesn't re-read the whole project from scratch (cold reads always stay fresh and blind).
    Returns (review_dict_or_None, error_str)."""
    from .briefing import run_readonly_turn
    from .visual_review import visual_review

    root = Path(repo)
    if not reviewer or not reviewer.get("ok") or not str(deck_html or "").strip():
        return None, ""
    do_cold = bool(getattr(cfg, "SLIDES_COLD_READ", True)) if run_cold_read is None else bool(run_cold_read)
    if cold_read is None and do_cold:
        cold_read, _ = cold_read_slides_deck(
            deck_html, reviewer, env=env, on_proc=on_proc, is_stopped=is_stopped, call=call,
        )
    _, acc_prompt = _slides_review_rules()
    rd = root / cfg.RECORD_DIR
    obj = read_text(objective_file(rd))
    q = section(obj, "Question") or section(obj, "The question")
    if not q:
        body = re.sub(r"^\s*#\s+[^\n]*\n+", "", obj)
        q = re.split(r"\n\s*\n|\n#", body, maxsplit=1)[0]
    ms_list = parse_milestones(read_text(rd / "MILESTONES.md")) if (rd / "MILESTONES.md").exists() else []
    ms_txt = "\n".join(f"- {m['id']} ({m.get('status') or 'planned'}): {m.get('title', '')}" for m in ms_list)
    from .record import parse_capabilities
    cap_list = parse_capabilities(read_text(rd / cfg.CAPABILITIES_FILE)) if (rd / cfg.CAPABILITIES_FILE).exists() else []
    cap_txt = "\n".join(f"- {c['id']} {c.get('name', '')}" for c in cap_list if c.get("status") != "dropped")
    req_lines = ["## Researcher's requested changes", *(f"- {r}" for r in requests if r), ""] if requests else []
    story_lines = ["## Story contract (`story.md`)", story_text.strip()[:4000], ""] if (story_text or "").strip() else []
    cold_block = _format_cold_read_for_review(cold_read)
    cur_lint = lint if isinstance(lint, dict) else lint_repo_deck(root, deck_html)
    lint_fails = len(cur_lint.get("failures") or [])
    fit_fb = format_fit_feedback(root)
    pages = update_scope[2] if update_scope else None
    review_text = _clip_text(deck_text(deck_html, pages), REVIEW_TEXT_MAX)
    scope_instructions = []
    if update_scope:
        ids, removed, _ = update_scope
        scope_instructions = [
            "Incremental update. Review the changed slides in detail against the latest evidence. Check the "
            "entire narrative for gaps and contradictions, including claims left stale on unchanged slides. "
            "Their titles and subtitles are shown for context. Read the draft file if needed. Ignore unrelated polish. "
            "If another slide needs a correction because of this update, put its exact ID in the issue's slide field.",
            "Added or replaced: " + ", ".join(sorted(ids)), "Removed: " + ", ".join(removed), "",
        ]
    prompt = "\n".join([
        acc_prompt,
        "",
        "## Project context",
        f"Question: {' '.join(q.split())[:600]}",
        *(["Technical capabilities (canonical pieces from CAPABILITIES.md):", cap_txt] if cap_txt else []),
        "Earlier milestones (historical references only):",
        ms_txt or "(none)",
        "",
        *story_lines,
        *([cold_block, ""] if cold_block else []),
        *req_lines,
        *([f"The deck's HTML is in `{html_path}` if you need to check how a slide is built.", ""] if html_path else []),
        *scope_instructions,
        "## The deck to review, as text",
        "```text",
        review_text,
        "```",
        "",
        format_lint_feedback(cur_lint, "## Automatic checks (from code)", limit=25),
        *(["", fit_fb] if fit_fb else []),
    ])
    with visual_review(root, deck=deck_html, is_stopped=is_stopped, pages=pages) as visual:
        if is_stopped and is_stopped():
            return None, "Stopped."
        visual_prompt = visual.prompt(reviewer.get("kind") if call is None else "callback")
        prompt += "\n\n" + visual_prompt
        if call is not None:
            raw, err = call(reviewer, prompt, root, env, on_proc, is_stopped, "Reviewing the slides")
            parsed = raw if isinstance(raw, dict) else _slides_json_block(str(raw or ""))
        else:
            prev_sid = str((session_box or {}).get("sid") or "")
            if prev_sid:
                resumed_prompt = "\n".join([
                    "# Slides review (read-only)",
                    "",
                    "Continue in this session (same rubric, project record, and `story.md`). Review the revised deck below, "
                    "verify whether your earlier issues are fixed, and reply with ONLY one fenced ```json block.",
                    "",
                    *([cold_block, ""] if cold_block else []),
                    *([f"The revised deck's HTML is in `{html_path}` if needed.", ""] if html_path else []),
                    *scope_instructions,
                    "## The revised deck, as text",
                    "```text",
                    review_text,
                    "```",
                    "",
                    format_lint_feedback(cur_lint, "## Automatic checks (from code)", limit=25),
                    visual_prompt,
                ])
            else:
                resumed_prompt = prompt
            text, new_sid, err = run_readonly_turn(
                reviewer, resumed_prompt, root,
                session=prev_sid, fresh_prompt=prompt, images=visual.images,
                env=env, on_proc=on_proc, is_stopped=is_stopped, what="Reviewing the slides",
            )
            if session_box is not None and new_sid:
                session_box["sid"] = new_sid
            parsed = _slides_json_block(text)
    if err or not parsed:
        return None, err or "The slides reviewer didn't return structured JSON feedback."
    issues = []
    for it in (parsed.get("issues") or [])[:12]:
        if isinstance(it, dict) and (it.get("problem") or it.get("fix")):
            issues.append({
                "slide": " ".join(str(it.get("slide") or "Deck").split())[:120],
                "problem": " ".join(str(it.get("problem") or "").split())[:400],
                "fix": " ".join(str(it.get("fix") or "").split())[:400],
            })
    probe_scores = []
    for ps in (parsed.get("probe_scores") or [])[:16]:
        if isinstance(ps, dict) and ps.get("probe"):
            probe_scores.append({
                "probe": str(ps.get("probe"))[:12],
                "grade": str(ps.get("grade") or "")[:24],
                **({"note": " ".join(str(ps.get("note") or "").split())[:200]} if ps.get("note") else {}),
            })
    passed = _slides_review_passes(parsed, has_cold_read=bool(cold_read), lint_failures=lint_fails)
    summary = " ".join(str(parsed.get("summary") or "").split())[:500]
    if not passed and lint_fails and parsed.get("pass") is True:
        summary = (summary + f" ({lint_fails} blocking automatic check{'s' if lint_fails != 1 else ''} remaining.)").strip()
    rev = {
        "pass": passed,
        "clarity": parsed.get("clarity"),
        "narrative": parsed.get("narrative"),
        "accurate": parsed.get("accurate"),
        "summary": summary,
        "issues": issues,
        "reviewer": reviewer["name"],
        **({"probes": parsed.get("probes")} if parsed.get("probes") is not None else {}),
        **({"probe_scores": probe_scores} if probe_scores else {}),
        **({"cold_read": {
            "title_only_story": cold_read.get("title_only_story", ""),
            "stuck_slides": cold_read.get("stuck_slides", [])[:6],
            "stuck_terms": cold_read.get("stuck_terms", [])[:8],
        }} if cold_read else {}),
        **({"lint_failures": lint_fails} if lint_fails else {}),
    }
    if update_scope:
        rev["update_pages"] = pages
    visual.apply(rev, parsed)
    return rev, ""


def slides_progress(
    stage: str,
    *,
    two_stage: bool = True,
    has_reviewer: bool = True,
    cold_on: bool = True,
    rnd: int = 0,
    prev_pct: int = 0,
) -> dict:
    """Compute a monotonic stage progress snapshot for Overview Slides generation (standalone and live loop)."""
    st = str(stage or "writing").strip().lower()
    r = int(rnd or 0)
    if two_stage:
        base = [("storyline", "Plan")]
        if has_reviewer:
            base.append(("critiquing", "Critique"))
        base.append(("writing", "Write"))
    else:
        base = [("writing", "Update")]
        if st == "critiquing":
            base.append(("critiquing", "Critique"))
    if st == "fixing_lint":
        base.append(("fixing_lint", "Fix checks"))
    if has_reviewer:
        if r >= 2 or st == "revising":
            rev_n = r if st == "revising" else max(1, r - 1)
            base.append(("revising", f"Revise {rev_n}" if rev_n > 1 else "Revise"))
        if cold_on:
            base.append(("cold_reading", "Cold read"))
        base.append(("reviewing", "Review"))

    # Compute honest monotonic percentage across stages and revision rounds
    if st == "queued":
        raw_pct = 5
    elif not has_reviewer:
        raw_pct = {"storyline": 30, "writing": 72 if two_stage else 55, "fixing_lint": 88}.get(st, 55)
    elif r >= 2 and st in ("cold_reading", "reviewing"):
        if r == 2:
            raw_pct = 90 if st == "cold_reading" else 93
        else:
            raw_pct = 96 if st == "cold_reading" else 98
    elif st == "revising":
        raw_pct = 86 if r <= 1 else 95
    elif two_stage:
        raw_pct = {
            "storyline": 12, "critiquing": 28, "writing": 46, "fixing_lint": 58,
            "cold_reading": 68, "reviewing": 82 if cold_on else 78,
        }.get(st, 46)
    else:
        raw_pct = {
            "writing": 25, "critiquing": 42, "fixing_lint": 50,
            "cold_reading": 64, "reviewing": 82 if cold_on else 76,
        }.get(st, 25)
    pct = max(int(prev_pct or 0), min(98, raw_pct))

    # Mark each step done / active / pending
    keys = [k for k, _ in base]
    if st == "queued":
        cur_pos = -1
    elif st in keys:
        cur_pos = keys.index(st)
    else:
        cur_pos = 0
    steps = []
    for i, (k, lbl) in enumerate(base):
        state = "done" if (cur_pos >= 0 and i < cur_pos) else "active" if i == cur_pos else "pending"
        steps.append({"key": k, "label": lbl, "state": state})
    return {
        "stage": st, "round": r, "pct": pct,
        "two_stage": bool(two_stage), "has_reviewer": bool(has_reviewer), "cold_on": bool(cold_on),
        "steps": steps, "step_idx": (cur_pos + 1) if cur_pos >= 0 else 0, "step_total": len(steps),
    }


def run_slides_pipeline(
    repo: Path,
    *,
    rebuild: bool,
    requests: list,
    reasons: list,
    writer_name: str,
    reviewer: dict,
    story_step,
    html_step,
    on_stage=None,
    on_feed=None,
    is_stopped=None,
    env=None,
    on_proc=None,
    call=None,
    incremental: bool = True,
    write_draft_for_review: bool = False,
    draft_path: Path = None,
    checkpoint_job: bool = False,
    resume_job: dict = None,
    writer_state: dict = None,
    model_override: str = "",
    keep_job_on_stop=None,
) -> dict:
    """Unified Overview Slides pipeline shared by Loop.update_slides() and standalone generate_slides().

    Steps (when `SLIDES_STORY` is on):
      1. Build `slides/inputs.md` (story packet) and check whether `story.md` needs revision.
      2. On first deck / Regenerate: Stage 1 writes `story.md` + `storyline.json`, runs deterministic checks and
         the narrative critic; Stage 2 writes HTML addressing any critic fixes.
         On Update: merge the edited sections and outline entries by ID. Keep the base deck until publication.
         Routine updates run the narrative critic only if the storyline structure changed.
      3. Run the slides reviewer (up to `SLIDES_REWRITES` revision rounds).
      4. Save `deck.html`, `versions/vNNN.html`, `versions/vNNN.storyline.json`, `versions.jsonl`, and feed entry.
    When `checkpoint_job=True` (standalone mode), saves stage progress to `slides/job.json` + `draft.html` after
    each stage so closing Sloop resumes right from the next unfinished stage (`resume_job`)."""
    from .record import record_view

    root = Path(repo)
    p = Paths(root)
    p.slides.mkdir(parents=True, exist_ok=True)
    if not p.deck.exists() and p.record_deck.exists():
        p.deck.write_text(read_text(p.record_deck))
    prev = newest(p.deck, p.deck_md)
    before = read_text(prev) if prev else ""
    vs = jsonl_dicts(p.deck_versions)
    version = vs[-1]["v"] if vs else 0
    rj = resume_job if isinstance(resume_job, dict) else {}
    incremental = bool(rj.get("incremental") if rj else incremental and before.strip() and not rebuild and not requests)
    state = update.baseline(p, before, version)
    since = state.get("t") or (vs[-1]["t"] if vs else 0)
    snap = rj.get("snapshot") or update.snapshot(p, before, version)

    # Never resume or patch a deck using a stale milestone structure.
    def milestone_keys(snapshot):
        return {key for key in (snapshot.get("items") or {}) if key.startswith("milestone:")}

    if rj and milestone_keys(snap) != {"milestone:" + m["id"] for m in parse_milestones(read_text(p.milestones))}:
        if checkpoint_job:
            clear_slides_job(root)
        return {"ok": False, "error": "Project structure changed. Regenerate the overview."}
    if before and not rj and state and milestone_keys(state) != milestone_keys(snap):
        incremental, rebuild = False, True

    def base_changed():
        latest = jsonl_dicts(p.deck_versions)
        return (snap["version"] != (latest[-1]["v"] if latest else 0)
                or snap["base"] != update.digest(read_text(p.deck)))

    if incremental:
        if base_changed() or prev != p.deck:
            if checkpoint_job:
                clear_slides_job(root)
            return {"ok": False, "error": "The base deck changed or is in Markdown. Try Update again or Regenerate."}
        try:
            update.sections(before)
        except ValueError:
            return {"ok": False, "error": "Update needs unique slide IDs. Regenerate this older deck once."}
        if not rj and state.get("sources") == snap["sources"]:
            return {"ok": True, "unchanged": True}
    prev_sl = load_storyline(root, version if incremental else 0)
    inputs = build_inputs(root, since)
    story_on = bool(getattr(cfg, "SLIDES_STORY", True))
    story_needed, story_reason = story_needs_revision(root, rebuild=rebuild) if story_on and not incremental else (False, "")
    two_stage = bool(rj.get("two_stage")) if "two_stage" in rj else bool(
        not incremental and story_on and story_step is not None and (rebuild or not before.strip() or not prev_sl.get("slides"))
    )
    rv = record_view(root)
    changes = update.deck_changes(p, since, incremental=incremental)
    if incremental:
        files, keys = update.change_summary(p, state, snap, rv, since)
        if keys:
            changes += "\n## New, changed or removed records\n\n" + ", ".join(keys) + "\n"
    (p.slides / "changes.md").write_text(changes)
    results = jsonl_dicts(p.results) if story_on else []
    stopped = lambda: bool(is_stopped and is_stopped())  # noqa: E731

    cold_on = bool(getattr(cfg, "SLIDES_COLD_READ", True))
    started_at = float(rj.get("started_at") or time.time())
    max_pct = int(rj.get("pct") or 0)

    def stage(name: str, rev_name: str = "", rnd: int = 0) -> None:
        nonlocal max_pct
        info = slides_progress(
            name, two_stage=two_stage, has_reviewer=bool(reviewer),
            cold_on=cold_on, rnd=rnd, prev_pct=max_pct,
        )
        max_pct = info["pct"]
        info["started_at"] = started_at
        if on_stage:
            try:
                on_stage(name, rev_name, rnd, info)
            except TypeError:
                on_stage(name, rev_name, rnd)

    stage_order = {"init": 0, "story_done": 1, "html_done": 2, "lint_done": 3, "revise_done": 4}
    draft_f = draft_path or p.slides / "draft.html"
    critic = rj.get("critic")
    story_checks = None
    critic_fb = str(rj.get("critic_fb") or "")
    after = read_text(draft_f) if (rj and draft_f.exists()) else ""
    note = str(rj.get("note") or "")
    review = rj.get("review")
    sent_back = int(rj.get("sent_back") or 0)
    err = ""
    rev_session_box: dict = {"sid": str(rj.get("reviewer_sid") or "")}
    stage_done = str(rj.get("stage_done") or "init")
    # If draft.html is missing when resuming past html_done, fall back cleanly to story_done/init
    if stage_order.get(stage_done, 0) >= stage_order["html_done"] and not after.strip():
        stage_done = "story_done" if (two_stage and load_storyline(root).get("slides")) else "init"
    start_rnd = int(rj.get("next_review_round") or 0) if stage_done in ("lint_done", "revise_done") else 0
    next_review_rnd = start_rnd
    auto_resumes = int(rj.get("auto_resumes") or 0)
    keep_for_resume = False
    pending = {}
    if incremental:
        prev_sl = update.outline(before, prev_sl)
        pending = (rj.get("pending_outline") if after else None) or prev_sl

    def draft_outline():
        return pending if incremental else load_storyline(root)

    def write_html(ctx):
        nonlocal pending
        if not incremental:
            return html_step(ctx)
        draft = ctx["draft"] or before
        draft_f.write_text(draft)
        allowed = None
        if ctx["draft"]:
            allowed = update.scope(before, draft)[0]
            # A reviewer can identify a stale statement beyond the original edits.
            flagged = {i.get("slide") for i in (ctx["review"] or {}).get("issues", [])}
            allowed.update(s["id"] for s in pending["slides"] if s["id"] in flagged)
        guide = update.prompt(p, draft_f, pending, files, keys, ctx, allowed)
        ctx["update_prompt"] = guide + "\n\n## Style for affected slides\n" + load_rules().get("reporter", "")
        raw, _, error = html_step(ctx)
        if error or stopped():
            return "", "", error
        try:
            result, pending, summary = update.patch(raw, draft, pending, allowed)
            return result, summary, ""
        except ValueError as exc:
            return "", "", f"Couldn't apply the slide update. {exc}"

    def review_lint(html, story):
        lint = lint_repo_deck(root, html, storyline=story if story.get("slides") else None)
        if incremental:
            pages = update.scope(before, html)[2]
            for group in ("failures", "warnings"):
                lint[group] = [w for w in lint.get(group, []) if not w.get("n") or w["n"] in pages]
        return lint

    def save_checkpoint(done_name: str, next_rnd: int = 0, *, pid_val: int = None) -> None:
        nonlocal stage_done, next_review_rnd
        stage_done = done_name
        next_review_rnd = int(next_rnd)
        if not checkpoint_job:
            return
        if after.strip() and write_draft_for_review:
            draft_f.write_text(after + "\n")
        ws = writer_state or {}
        save_json(slides_job_file(root), {
            "pid": os.getpid() if pid_val is None else pid_val,
            "started_at": started_at, "updated_at": time.time(),
            "stage_done": done_name, "next_review_round": next_review_rnd, "pct": max_pct,
            "rebuild": bool(rebuild), "two_stage": bool(two_stage),
            "snapshot": snap, "incremental": incremental, "pending_outline": pending,
            "requests": list(requests), "reasons": list(reasons),
            "model_override": model_override, "writer_name": writer_name,
            "note": note, "critic": critic, "critic_fb": critic_fb, "review": review, "sent_back": sent_back,
            "writer_sid": str(ws.get("sid") or ""), "has_html_kit": bool(ws.get("has_html_kit")),
            "reviewer_sid": str(rev_session_box.get("sid") or ""),
            "auto_resumes": auto_resumes,
        })

    if checkpoint_job:
        save_checkpoint(stage_done, start_rnd)

    try:
        # Stage 1: story contract + storyline + deterministic checks + narrative critic (first deck & Regenerate)
        if two_stage and stage_order.get(stage_done, 0) < stage_order["story_done"] and not stopped():
            stage("storyline", "", 0)
            story_step({
                "inputs": inputs, "story_needed": story_needed, "story_reason": story_reason,
                "rebuild": rebuild, "requests": requests,
            })
            if stopped():
                keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
                return {"ok": False, "stopped": True, "unchanged": False, "error": "", "resumable": keep_for_resume}
            if story_file(root).exists():
                inputs = build_inputs(root, since) or inputs
            cur_sl = draft_outline()
            if cur_sl.get("slides"):
                story_checks = check_storyline(cur_sl, rv=rv, results=results, story_text=read_story(root))
                if reviewer and not stopped():
                    stage("critiquing", reviewer["name"], 0)
                    critic, _ = critique_storyline(
                        root, read_story(root), cur_sl, reviewer, story_checks=story_checks,
                        env=env, on_proc=on_proc, is_stopped=is_stopped, call=call,
                    )
                critic_fb = format_critic_feedback(critic, story_checks)
            if not stopped():
                save_outline_state(root, reason="slides_stage1", model=writer_name, critic=critic)
                save_checkpoint("story_done", 0)

        if stopped():
            keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
            return {"ok": False, "stopped": True, "unchanged": False, "error": "", "resumable": keep_for_resume}

        # Stage 2: write HTML deck
        if stage_order.get(stage_done, 0) < stage_order["html_done"]:
            stage("writing", (reviewer or {}).get("name", ""), 0)
            after, note, err = write_html({
                "round": 0, "lint_fix": False, "inputs": inputs, "before": before, "draft": "",
                "review": None, "lint_feedback": "", "critic": critic, "story_checks": story_checks, "critic_feedback": critic_fb,
                "story_needed": (story_needed and not two_stage), "story_reason": story_reason,
                "rebuild": rebuild, "requests": requests, "draft_file": draft_f,
            })
            if stopped():
                keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
                return {"ok": False, "stopped": True, "unchanged": False, "error": "", "resumable": keep_for_resume}
            if incremental and after == before and not err and not base_changed():
                update.remember(p, snap, before, version)
                return {"ok": True, "unchanged": True}
            if not after.strip() or (not rebuild and after == before):
                return {"ok": False, "stopped": False, "unchanged": True, "error": err or ""}

            # On routine updates (single writer turn), check storyline and run critic only if structure changed
            if story_on and not two_stage:
                cur_sl = draft_outline()
                if cur_sl.get("slides"):
                    story_checks = check_storyline(cur_sl, rv=rv, results=results, story_text=read_story(root))
                    if reviewer and not stopped() and storyline_structure_changed(prev_sl, cur_sl):
                        stage("critiquing", reviewer["name"], 0)
                        critic, _ = critique_storyline(
                            root, read_story(root), cur_sl, reviewer, story_checks=story_checks,
                            env=env, on_proc=on_proc, is_stopped=is_stopped, call=call,
                        )
                        critic_fb = format_critic_feedback(critic, story_checks)
            if not stopped():
                save_checkpoint("html_done", 0)

        # Automatic pre-review lint fix turn: if deterministic checks flag blocking failures, fix them before calling
        # the model reviewer (one automatic pass so obvious structure/jargon/ID issues don't waste a review round).
        if stage_order.get(stage_done, 0) < stage_order["lint_done"]:
            cur_sl = draft_outline() if story_on else {}
            cur_lint = review_lint(after, cur_sl)
            if cur_lint.get("failures") and not stopped():
                stage("fixing_lint", (reviewer or {}).get("name", ""), 0)
                if write_draft_for_review:
                    draft_f.write_text(after + "\n")
                lf_txt = format_lint_feedback(
                    cur_lint, "## Blocking automatic checks to fix before review", limit=12, only_failures=True,
                )
                lf_after, lf_note, fix_error = write_html({
                    "round": 0, "lint_fix": True, "inputs": inputs, "before": before, "draft": after,
                    "review": None, "lint_feedback": lf_txt, "critic": None, "story_checks": None, "critic_feedback": "",
                    "story_needed": False, "story_reason": "", "rebuild": False,
                    "requests": requests, "draft_file": draft_f,
                })
                if stopped():
                    keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
                    return {"ok": False, "stopped": True, "unchanged": False, "error": "", "resumable": keep_for_resume}
                if incremental and fix_error:
                    return {"ok": False, "error": fix_error}
                if lf_after.strip():
                    after = lf_after
                if lf_note:
                    note = lf_note
            if not stopped():
                save_checkpoint("lint_done", 0)

        # Stage 3: independent two-call review (cold read + accuracy check) and revision loop
        if reviewer and not stopped():
            for rnd in range(start_rnd, SLIDES_REWRITES + 1):
                if stopped():
                    keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
                    break
                cur_sl = draft_outline() if story_on else {}
                cur_lint = review_lint(after, cur_sl)
                cold_res = None
                if cold_on:
                    stage("cold_reading", reviewer["name"], rnd + 1)
                    cold_res, _ = cold_read_slides_deck(
                        after, reviewer, env=env, on_proc=on_proc, is_stopped=is_stopped, call=call,
                    )
                    if stopped():
                        keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
                        break
                stage("reviewing", reviewer["name"], rnd + 1)
                if write_draft_for_review:
                    draft_f.write_text(after + "\n")
                    hpath = str(draft_f.relative_to(root))
                else:
                    hpath = str(p.deck.relative_to(root))
                rev, _ = review_slides_deck(
                    root, after, reviewer, requests=requests, env=env,
                    on_proc=on_proc, is_stopped=is_stopped, call=call, html_path=hpath,
                    cold_read=cold_res, lint=cur_lint,
                    story_text=read_story(root) if story_on else "", run_cold_read=False,
                    session_box=rev_session_box, update_scope=update.scope(before, after) if incremental else None,
                )
                if stopped():
                    keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
                    break
                if not rev:
                    break
                rev["rounds"] = rnd + 1
                review = rev
                critic_fail = bool(rnd == 0 and not two_stage and critic and not critic.get("pass"))
                if (rev["pass"] and not critic_fail) or rnd == SLIDES_REWRITES:
                    break
                sent_back += 1
                stage("revising", reviewer["name"], rnd + 1)
                if write_draft_for_review:
                    draft_f.write_text(after + "\n")
                lf_txt = format_lint_feedback(
                    cur_lint, "## Automatic checks on your draft", limit=15,
                    only_failures=bool(cur_lint.get("failures")),
                )
                rev_after, rev_note, fix_error = write_html({
                    "round": rnd + 1, "lint_fix": False, "inputs": inputs, "before": before, "draft": after,
                    "review": rev, "lint_feedback": lf_txt, "critic": critic if critic_fail else None,
                    "story_checks": story_checks if critic_fail else None,
                    "critic_feedback": critic_fb if critic_fail else "",
                    "story_needed": False, "story_reason": "", "rebuild": False,
                    "requests": requests, "draft_file": draft_f,
                })
                if stopped():
                    keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
                    break
                if incremental and fix_error:
                    return {"ok": False, "error": fix_error}
                if rev_after.strip():
                    if rev_after != after:
                        review = None  # the revision needs its own verdict
                    after = rev_after
                if rev_note:
                    note = rev_note
                save_checkpoint("revise_done", rnd + 1)
    finally:
        # A quit can also land between stages, including during the storyline critique.
        if checkpoint_job and stopped():
            keep_for_resume = bool(keep_job_on_stop and keep_job_on_stop())
        if checkpoint_job and keep_for_resume:
            save_checkpoint(stage_done, next_review_rnd, pid_val=0)
        else:
            if write_draft_for_review:
                try:
                    draft_f.unlink()
                except OSError:
                    pass
            if checkpoint_job:
                clear_slides_job(root, remove_draft=False)

    if after.strip() and not stopped():
        if incremental and base_changed():
            return {"ok": False, "error": "The deck changed during the update. Please try Update again."}
        p.deck.write_text(after.rstrip() + "\n")
        ver = (vs[-1]["v"] if vs else 0) + 1
        (p.slides / "versions").mkdir(exist_ok=True)
        (p.slides / "versions" / f"v{ver:03d}.html").write_text(after.rstrip() + "\n")
        cur_sl = draft_outline() if story_on else {}
        if story_on:
            if incremental:
                save_storyline(root, cur_sl)
            elif story_file(root).exists():
                record_story_state(root)
                snap["sources"]["story.md"] = update.digest(read_text(story_file(root)))
            if cur_sl.get("slides"):
                save_json(p.slides / "versions" / f"v{ver:03d}.storyline.json", cur_sl)
        diff = slides_diff_detail(before, after, prev_sl, cur_sl)
        lint = lint_repo_deck(root, after, storyline=cur_sl if cur_sl.get("slides") else None, diff=diff)
        compact_critic = None
        if isinstance(critic, dict):
            compact_critic = {
                k: critic[k] for k in ("decision", "pass", "score", "summary", "title_only_story", "reviewer")
                if k in critic
            }
            if critic.get("fixes"):
                compact_critic["fixes"] = critic["fixes"][:8]
        # Record claim status shifts since previous version alongside the slides diff
        claim_shifts = []
        if since and rv.get("on"):
            _, raw_shifts = _changes_since(rv, since)
            for cid, c_from, c_to, c_why in raw_shifts[:12]:
                claim_shifts.append({"claim": cid, "from": c_from, "to": c_to, "why": clip_words(c_why, 180)})
        # Keep non-wording changes explicitly in versions.jsonl (wording-only edits stay summarized as wording_count)
        visible_changes = [c for c in (diff.get("changes") or []) if c.get("kind") != "wording"]
        entry = dict(
            changed=diff["changed"],
            added=diff["added"],
            removed=diff["removed"],
            changes=visible_changes,
            belief_changes=diff["belief_changes"],
            wording_count=diff["wording_count"],
            v=ver,
            research_digest=_research_digest(snap["sources"]),
            links=research_links(p, after, cur_sl),
            t=time.time(),
            reasons=list(reasons),
            requests=list(requests),
            note=note,
            slides=len(split_slides(after)),
            lint=compact_lint(lint),
            **({"claim_shifts": claim_shifts} if claim_shifts else {}),
            **({"model": writer_name} if writer_name else {}),
            **({"critic": compact_critic} if compact_critic else {}),
            **({"review": review} if review else {}),
        )
        with p.deck_versions.open("a") as f:
            f.write(json.dumps(entry) + "\n")
        update.remember(p, snap, after.rstrip() + "\n", ver)
        feed_item = dict(
            {k: entry[k] for k in ("v", "changed", "added", "removed", "requests")},
            kind="slides",
            **({"belief_changes": entry["belief_changes"]} if entry.get("belief_changes") else {}),
            **({"wording_count": entry["wording_count"]} if entry.get("wording_count") else {}),
        )
        if on_feed:
            on_feed(feed_item)
        else:
            try:
                p.root.mkdir(parents=True, exist_ok=True)
                with p.feed.open("a") as f:
                    f.write(json.dumps(dict(feed_item, t=entry["t"])) + "\n")
            except OSError:
                pass
        return {
            "ok": True, "v": ver, "slides": entry["slides"], "model": writer_name,
            "entry": entry, "lint": lint, "review": review, "critic": compact_critic,
            "story_checks": story_checks, "sent_back": sent_back,
        }

    return {"ok": False, "stopped": stopped(), "unchanged": False, "error": err or "", "resumable": keep_for_resume}


def generate_outline(
    repo: Path,
    request: str = "",
    model_override: str = "",
    env=None,
    on_proc=None,
    is_stopped=None,
    call=None,
    reason: str = "manual",
) -> dict:
    """Lightweight Stage 1 narrative outline refresh (`story.md` + `storyline.json` with `eras[]`).

    Runs in 1-2 read-only turns without rendering HTML slides, cold-reading a deck, or running visual review.
    """
    from .briefing import run_readonly_turn
    from .record import record_view

    root = Path(repo)
    p = Paths(root)
    if not has_record(root):
        return {"ok": False, "error": "Add a scientific objective to refresh the narrative outline."}
    chosen, _, eff_lbl, _ = resolve_reporter_model(model_override)
    if not chosen or not chosen.get("ok"):
        return {"ok": False, "error": f"Outline model '{eff_lbl}' isn't available on PATH."}
    reviewer, rev_cfg, rev_lbl = slides_reviewer_model(chosen["kind"])
    rev_explicit = str(rev_cfg or "").strip().lower() not in ("", "none", "off", "false")
    if rev_explicit and (not reviewer or not reviewer.get("ok")):
        return {"ok": False, "error": f"Outline reviewer '{rev_lbl or rev_cfg}' isn't available on PATH."}
    rules = load_rules()
    rd = root / cfg.RECORD_DIR
    p.slides.mkdir(parents=True, exist_ok=True)
    req_clean = str(request or "").strip()[:4000]
    ost = load_json(outline_state_file(root), {}) or {}
    since = float(ost.get("t") or 0)
    inputs = build_inputs(root, since)
    story_needed, story_reason = story_needs_revision(root, rebuild=(reason == "manual"))
    sf, slf = story_file(root), storyline_file(root)
    orig_story = read_story(root)
    L = [
        "# Narrative outline update (Stage 1, read-only)",
        "",
        "You are updating the project's shared narrative outline (`story.md` and `storyline.json`) used by Story and Slides.",
        "**You can read files in this project folder, but NEVER create, modify, or delete any file.** Output ONLY the requested fenced blocks directly in your reply (NO slide HTML).",
        "",
    ]
    if rules.get("slides_story"):
        L += ["## Story & storyline rules", rules["slides_story"], ""]
    L += [
        "## Read from disk",
        *([inputs_note(root, inputs)] if inputs_note(root, inputs) else []),
        f"- `{objective_file(rd).relative_to(root)}`: the project's scientific objective",
        *([f"- `{cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}`: canonical technical capabilities"] if (rd / cfg.CAPABILITIES_FILE).exists() else []),
        f"- `{cfg.RECORD_DIR}/CLAIMS.md` and `{cfg.RESULTS_FILE}`: claims and evidence",
        *([f"- `{sf.relative_to(root)}`: current story contract"] if sf.exists() else []),
        *([f"- `{slf.relative_to(root)}`: previous storyline (keep stable ids)"] if slf.exists() else []),
        "",
    ]
    if req_clean:
        L += ["## Requested focus", "> " + req_clean.replace("\n", "\n> "), ""]
    L += ["## Output format"]
    if story_needed or not orig_story.strip():
        L.append("- First, a fenced ```story block containing the complete `story.md` with every required `##` heading"
                 + (f" ({story_reason})." if story_reason else "."))
    else:
        L.append("- Reuse the existing `story.md` unchanged (no ```story block needed).")
    L += [
        "- A fenced ```storyline block containing valid JSON (`main_point`, `pieces`, `concepts`, `eras`, `slides`).",
        "  Include 3–7 chronological `eras` (`id`, `title`, `date_range`, `motivation`, `question`, `takeaway`, `status`, `evidence`, optional `first_ref`/`last_ref`). Title each by its larger purpose in everyday language. In motivation, explain the project goal or earlier impasse that made this whole line of work worth trying. Put implementation details in individual slides.",
        "- Do NOT output slide HTML.",
        "",
    ]
    prompt = "\n".join(L)
    if call is not None:
        raw, err = call(chosen, prompt, root, env, on_proc, is_stopped, "Refreshing narrative outline")
        text = str(raw or "")
    else:
        text, _, err = run_readonly_turn(
            chosen, prompt, root, env=env, on_proc=on_proc, is_stopped=is_stopped,
            what="Refreshing narrative outline",
        )
    if is_stopped and is_stopped():
        return {"ok": False, "stopped": True, "error": ""}
    if err:
        return {"ok": False, "error": err}
    s_md, sl_obj = extract_story_and_storyline(text)
    if not sl_obj.get("slides"):
        return {"ok": False, "error": "The outline reply did not include a valid storyline block."}
    update_story = bool(s_md and (story_needed or not orig_story.strip()))
    candidate_story = s_md if update_story else orig_story
    rv = record_view(root)
    results = jsonl_dicts(p.results)
    checks = check_storyline(sl_obj, rv=rv, results=results, story_text=candidate_story)
    critic, critic_err = None, ""
    review_required = bool(reviewer and reviewer.get("ok"))
    if review_required and not (is_stopped and is_stopped()):
        critic, critic_err = critique_storyline(
            root, candidate_story, sl_obj, reviewer, story_checks=checks,
            env=env, on_proc=on_proc, is_stopped=is_stopped, call=call,
        )
    if is_stopped and is_stopped():
        return {"ok": False, "stopped": True, "error": ""}
    if not checks.get("ok"):
        return {
            "ok": False,
            "error": "Outline validation failed: " + "; ".join(checks.get("errors") or [])[:400],
            "checks": checks,
            "critic": critic,
        }
    if review_required:
        if critic_err or not isinstance(critic, dict):
            return {
                "ok": False,
                "error": "Outline review failed: " + str(critic_err or "No valid approval returned.")[:400],
                "checks": checks,
                "critic": critic,
            }
        if critic.get("pass") is not True:
            return {
                "ok": False,
                "error": "Outline critique requested revisions: " + str(critic.get("summary") or "See critique notes.")[:400],
                "checks": checks,
                "critic": critic,
            }
    if read_story(root) != orig_story:
        return {
            "ok": False,
            "error": "story.md changed while the outline was generating; preserved your edits without publishing.",
            "checks": checks,
            "critic": critic,
        }
    if update_story:
        write_story(root, s_md, human_edited=False)
    save_storyline(root, sl_obj)
    st = save_outline_state(root, reason=reason, model=chosen["name"], critic=critic)
    return {
        "ok": True,
        "model": chosen["name"],
        "eras": len(storyline_eras(sl_obj)),
        "slides": len(sl_obj.get("slides") or []),
        "checks": checks,
        "critic": critic,
        "state": st,
    }


def generate_slides(
    repo: Path,
    request: str = "",
    rebuild: bool = True,
    model_override: str = "",
    env=None,
    on_proc=None,
    is_stopped=None,
    call=None,
    resume: bool = False,
    keep_job_on_stop=None,
) -> dict:
    """Standalone read-only Overview Slides generation + storyline/critic/review loop
    (works even when the loop is stopped). Checkpoints stage progress to `slides/job.json` + `draft.html`
    so `resume=True` picks up right at the next unfinished stage."""
    from .briefing import run_readonly_turn

    root = Path(repo)
    p = Paths(root)
    if not has_record(root):
        return {"ok": False, "error": "Add a scientific objective to generate Overview Slides."}
    resume_job = None
    if resume:
        rj = load_json(slides_job_file(root), None)
        if not isinstance(rj, dict):
            clear_slides_job(root)
            return {"ok": True, "resumed": False}
        resume_job = dict(rj, auto_resumes=int(rj.get("auto_resumes") or 0) + 1)
        rebuild = bool(rj.get("rebuild", rebuild))
        model_override = str(rj.get("model_override") or model_override)
        if not request and rj.get("requests"):
            request = "\n".join(str(x) for x in rj["requests"] if x)
    if not resume_job and not rebuild and not str(request or "").strip() and update.current(root):
        return {"ok": True, "unchanged": True}
    chosen, _, eff_lbl, _ = resolve_reporter_model(model_override)
    if not chosen or not chosen.get("ok"):
        return {"ok": False, "error": f"Slides model '{eff_lbl}' isn't available on PATH."}
    reviewer, rev_cfg, rev_lbl = slides_reviewer_model(chosen["kind"])
    rev_explicit = str(rev_cfg or "").strip().lower() not in ("", "none", "off", "false")
    if rev_explicit and (not reviewer or not reviewer.get("ok")):
        return {"ok": False, "error": f"Outline reviewer '{rev_lbl or rev_cfg}' isn't available on PATH."}

    rules = load_rules()
    rd = root / cfg.RECORD_DIR
    kit_text = read_text(rules_dir() / "slides-kit.html")
    req_clean = str(request or "").strip()[:4000]
    requests_list = list(resume_job.get("requests") or []) if (resume_job and resume_job.get("requests")) else ([req_clean] if req_clean else [])
    busy_f, err_f = slides_busy_file(root), slides_err_file(root)
    trigger = "regenerate" if rebuild else "change"
    story_on = bool(getattr(cfg, "SLIDES_STORY", True))
    writer_state = {
        "sid": str((resume_job or {}).get("writer_sid") or ""),
        "has_html_kit": bool((resume_job or {}).get("has_html_kit")),
    }

    def invoke_writer(prompt: str, what: str, *, fresh_prompt: str = "") -> tuple:
        if call is not None:
            raw, err = call(chosen, fresh_prompt or prompt, root, env, on_proc, is_stopped, what)
            return str(raw or ""), err
        text, new_sid, err = run_readonly_turn(
            chosen, prompt, root,
            session=writer_state["sid"], fresh_prompt=fresh_prompt or prompt,
            env=env, on_proc=on_proc, is_stopped=is_stopped, what=what,
        )
        if new_sid:
            writer_state["sid"] = new_sid
        return text, err

    def story_step(ctx: dict) -> None:
        inputs = ctx["inputs"]
        sf, slf = story_file(root), storyline_file(root)
        L = [
            "# Overview Slides storyline (read-only)",
            "",
            "You are the **REPORTER** planning the story contract and headlines-only storyline BEFORE writing slide HTML.",
            "**You can read files in this project folder, but NEVER create, modify, or delete any file.** Output the requested fenced blocks directly in your reply.",
            "",
        ]
        if rules.get("slides_story"):
            L += ["## Story & storyline rules", rules["slides_story"], ""]
        L += [
            "## Read from disk",
            *([inputs_note(root, inputs)] if inputs_note(root, inputs) else []),
            f"- `{objective_file(rd).relative_to(root)}`: the project's scientific objective",
            *([f"- `{cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}`: canonical technical capabilities — use these exact pieces (in order) for Act 1 Idea+Method pairs and Act 3 System Status"] if (rd / cfg.CAPABILITIES_FILE).exists() else []),
            f"- `{cfg.RECORD_DIR}/MILESTONES.md` (if present) and `{cfg.RECORD_DIR}/CLAIMS.md`: milestones and claims",
            f"- `{cfg.RESULTS_FILE}`: experiment ids, if cited",
            *([f"- `{sf.relative_to(root)}`: current story contract"] if sf.exists() else []),
            *([f"- `{slf.relative_to(root)}`: previous storyline (keep stable slide ids)"] if slf.exists() else []),
            "",
        ]
        if req_clean:
            L += ["## Requested change from the researcher", "> " + req_clean.replace("\n", "\n> "), ""]
        L += ["## Output format"]
        if ctx["story_needed"]:
            L.append("- First, a fenced ```story block containing the complete `story.md` with every required `##` heading"
                     + (f" ({ctx['story_reason']})." if ctx.get("story_reason") else "."))
        else:
            L.append("- Reuse the existing `story.md` unchanged (no ```story block needed).")
        L += [
            "- A fenced ```storyline block containing valid JSON (`main_point`, `pieces`, `concepts`, `slides`) structured in the 3-act flow (`system`, `implementation`, `status`, optional `appendix`) starting with Slide 1 Cover (title summarizing the overarching scientific objective from `OBJECTIVE.md`, NOT implementation/results) and Slide 2 Scientific Objectives (`beat: \"system:objective\"`, summarizing scientific goals & proof bar without implementation/results), followed by the system overview and **2 consecutive slides per outlined technical piece** (`piece:<id>:idea` followed by `piece:<id>:method`), pithy 3–9 word conceptual headlines, detailed takeaways in `sub`, stable slide ids, acyclic taught-before-used concepts, and live claim/result evidence.",
            "- Do NOT output slide HTML yet.",
            "",
        ]
        text, _ = invoke_writer("\n".join(L), "Planning the slides storyline")
        s_md, sl_obj = extract_story_and_storyline(text)
        if s_md and (ctx["story_needed"] or not read_story(root).strip()):
            write_story(root, s_md, human_edited=False)
        if sl_obj.get("slides"):
            save_storyline(root, sl_obj)

    def html_step(ctx: dict) -> tuple:
        if ctx.get("update_prompt"):
            text, error = invoke_writer(ctx["update_prompt"] +
                "\nRead only. Create no files. Return the requested fenced blocks directly in your reply.", "Updating the slides")
            return text, "", error
        inputs = ctx["inputs"]
        rnd = ctx["round"]
        draft_html = ctx["draft"]
        feedback = ctx["review"]
        critic_fb = ctx["critic_feedback"]
        draft_f = ctx["draft_file"]
        sf, slf = story_file(root), storyline_file(root)
        prev = newest(p.deck, p.deck_md)
        L = [
            "# Overview Slides (read-only generation)",
            "",
            "You are the **REPORTER** building the HTML Overview Slides deck that shows the researcher where this project stands.",
            "**You can read files in this project folder, but NEVER create, modify, or delete any file.** Output the complete slide deck HTML directly in your reply.",
            "",
            "## Your rules",
            rules.get("reporter", ""),
            "",
        ]
        if story_on and rules.get("slides_story"):
            L += ["## Story & storyline rules", rules["slides_story"], ""]
        L += [
            "## Writing for the human",
            rules.get("writing", ""),
            "",
            "## Read from disk",
            *([inputs_note(root, inputs)] if inputs_note(root, inputs) else []),
            *([f"- `{sf.relative_to(root)}`: the story contract"] if story_on and sf.exists() else []),
            *([f"- `{slf.relative_to(root)}`: the storyline (match every slide's `data-slide-id`, section, and order)"] if story_on and slf.exists() else []),
            f"- `{objective_file(rd).relative_to(root)}`: the project's scientific objective",
            *([f"- `{cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}`: canonical technical capabilities (Idea + evolving Approach) for Act 1 piece slides and Act 3 status"] if (rd / cfg.CAPABILITIES_FILE).exists() else []),
            f"- `{cfg.RECORD_DIR}/MILESTONES.md` (if present): the milestones and their status",
            f"- `{cfg.RECORD_DIR}/CLAIMS.md` and `{cfg.RECORD_DIR}/claims.jsonl`: claims and evidence",
            f"- `{cfg.RESULTS_FILE}`: the experiment registry, for concrete numbers and metrics",
            f"- `{cfg.LOOP}/NOTEBOOK.md` and `{cfg.LOOP}/feed.jsonl` (if present): recent narrative progress and decisions",
        ]
        if not rebuild and not draft_html and prev and prev.exists():
            L.append(f"- `{prev.relative_to(root)}`: the existing deck to update")
        L.append("")
        if rebuild and not draft_html:
            L += [
                "## Full regeneration requested",
                "Build a fresh, cohesive slide deck from scratch from the current project record rather than patching old slides.",
                "Follow the 3-act structure (`system`, `implementation`, `status`, optional `appendix`) starting with Slide 1 Cover (overarching scientific objective title) and Slide 2 Scientific Objectives summary (from `OBJECTIVE.md`, free of implementation details and results), then the full system overview and **2 consecutive slides per outlined technical piece** (Slide 1: conceptual idea; Slide 2: how it is or will be implemented algorithmically), pithy 3–9 word conceptual titles, "
                "`data-slide-id` matching `storyline.json`, and section divider slides between acts.",
                "",
            ]
        if req_clean:
            L += ["## Requested change from the researcher", "> " + req_clean.replace("\n", "\n> "), ""]
        if critic_fb:
            L += [critic_fb, ""]
        if draft_html and (feedback or ctx.get("lint_feedback")):
            draft_f.write_text(draft_html + "\n")
            if feedback:
                L += [format_slides_review_feedback(feedback), ""]
            lf = ctx.get("lint_feedback") or format_lint_feedback(
                lint_repo_deck(root, draft_html, storyline=load_storyline(root) if story_on else None),
                "## Automatic checks on your draft",
            )
            if lf:
                L += [lf, ""]
            L += [
                "## Your earlier draft to revise",
                f"It's in `{draft_f.relative_to(root)}`. Read all of it first, then reply with the complete revised deck.",
                "",
            ]
        elif not rebuild and prev and prev.exists() and is_html_deck(ctx["before"]):
            L += [format_lint_feedback(
                lint_repo_deck(root, ctx["before"], storyline=load_storyline(root) if story_on else None),
                "## Automatic checks on the existing deck",
            ), ""]
        fit_fb = format_fit_feedback(root)
        if fit_fb and not draft_html:
            L += [fit_fb, ""]
        L += [
            "## Output format",
            "- Reply with a series of `<section class=\"slide\" data-section=\"...\" data-slide-id=\"...\">...</section>` elements (no `<html>`, `<head>`, `<body>`, or `<style>`).",
            "- Put `data-section=\"system\"`, `\"implementation\"`, `\"status\"`, or `\"appendix\"` (or `\"slug:Label\"`) and `data-slide-id=\"...\"` on EVERY `<section>`.",
            "- Use only classes from the slide kit below, unique pithy 3–9 word conceptual `<h2>` titles on content slides (put the concrete takeaway in `<p class=\"sub\">`), `<section class=\"slide cover\" data-section=\"system\">` first, "
            "inline `<svg viewBox=\"...\">` for drawings, `<img src=\"/path/in/repo.png\">` for repo images, and `<a href=\"#M1\">M1</a>` / `<a href=\"#claim-id\">...</a>` links.",
            *(["- If you changed the outline, also include an updated fenced ```storyline JSON block."] if story_on else []),
            "- Optionally end with a brief `## Note` section: one short bullet per belief change or new slide, "
            "starting with `[slide-id]` (e.g., `- [f-main] Updated takeaway after 3-seed check.`).",
            "",
        ]
        if kit_text:
            L += ["## Slide kit reference (`slides-kit.html`)", "```html", kit_text, "```", ""]
        full_prompt = "\n".join(L)
        if writer_state["sid"] and draft_html and (feedback or ctx.get("lint_feedback")) and writer_state["has_html_kit"]:
            # Fast resumed fix/revision turn: writer already has rules, project record, kit, and its draft in context
            R = [
                "# Overview Slides (read-only generation)",
                "",
                "Continue in this session (same rules, visual kit, and project record). Revise your earlier draft to "
                "address every issue below and reply with the complete updated `<section class=\"slide\">...</section>` "
                "elements followed by `## Note`.",
                "",
            ]
            if feedback:
                R += [format_slides_review_feedback(feedback), ""]
            lf = ctx.get("lint_feedback") or format_lint_feedback(
                lint_repo_deck(root, draft_html, storyline=load_storyline(root) if story_on else None),
                "## Automatic checks on your draft",
            )
            if lf:
                R += [lf, ""]
            if critic_fb:
                R += [critic_fb, ""]
            send_prompt = "\n".join(R)
        elif writer_state["sid"] and not draft_html:
            # Continuing straight from story_step: skip re-reading OBJECTIVE/MILESTONES/CLAIMS/results
            R = [
                "# Overview Slides (read-only generation)",
                "",
                "Continue in this session — you already read the project record and wrote `story.md` and `storyline.json`. "
                "Now build the complete HTML slide deck matching every slide's `data-slide-id`, section, and order in `storyline.json`.",
                "**NEVER create, modify, or delete any file.** Output the complete slide deck HTML directly in your reply.",
                "",
                "## Your rules",
                rules.get("reporter", ""),
                "",
                "## Writing for the human",
                rules.get("writing", ""),
                "",
            ]
            if rebuild:
                R += [
                    "## Full regeneration requested",
                    "Build a fresh, cohesive slide deck from scratch matching `storyline.json`, with section divider slides between categories.",
                    "",
                ]
            if req_clean:
                R += ["## Requested change from the researcher", "> " + req_clean.replace("\n", "\n> "), ""]
            if critic_fb:
                R += [critic_fb, ""]
            if fit_fb:
                R += [fit_fb, ""]
            R += [
                "## Output format",
                "- Reply with a series of `<section class=\"slide\" data-section=\"...\" data-slide-id=\"...\">...</section>` elements (no `<html>`, `<head>`, `<body>`, or `<style>`).",
                "- Put `data-section=\"system\"`, `\"implementation\"`, `\"status\"`, or `\"appendix\"` (or `\"slug:Label\"`) and `data-slide-id=\"...\"` on EVERY `<section>`.",
                "- Use only classes from the slide kit below, unique pithy 3–9 word conceptual `<h2>` titles on content slides (put the concrete takeaway in `<p class=\"sub\">`), `<section class=\"slide cover\" data-section=\"system\">` first, "
                "inline `<svg viewBox=\"...\">` for drawings, `<img src=\"/path/in/repo.png\">` for repo images, and `<a href=\"#M1\">M1</a>` / `<a href=\"#claim-id\">...</a>` links.",
                *(["- If you changed the outline, also include an updated fenced ```storyline JSON block."] if story_on else []),
                "- Optionally end with a brief `## Note` section: one short bullet per belief change or new slide, "
                "starting with `[slide-id]` (e.g., `- [f-main] Updated takeaway after 3-seed check.`).",
                "",
            ]
            if kit_text:
                R += ["## Slide kit reference (`slides-kit.html`)", "```html", kit_text, "```", ""]
            send_prompt = "\n".join(R)
        else:
            send_prompt = full_prompt
        text, err = invoke_writer(send_prompt, "Revising the slides" if rnd else "Slides", fresh_prompt=full_prompt)
        if not err and text.strip():
            writer_state["has_html_kit"] = True
        if story_on and text:
            s_md, sl_obj = extract_story_and_storyline(text)
            if s_md and ctx.get("story_needed"):
                write_story(root, s_md, human_edited=False)
            if sl_obj.get("slides"):
                save_storyline(root, sl_obj)
        cand = extract_slides_html(text) if text else ""
        return cand, (_extract_slides_note(text) if cand else ""), err

    def on_stage(st_name: str, rev_name: str, rnd: int, info: dict = None) -> None:
        data = {
            "pid": os.getpid(), "t": time.time(), "model": chosen["name"],
            "reviewer": rev_name or (reviewer or {}).get("name", ""),
            "trigger": trigger, "stage": st_name, "round": rnd,
        }
        if isinstance(info, dict):
            data.update({k: info[k] for k in ("pct", "started_at", "two_stage", "has_reviewer", "cold_on", "steps", "step_idx", "step_total") if k in info})
        save_json(busy_f, data)

    try:
        res = run_slides_pipeline(
            root,
            rebuild=rebuild,
            requests=requests_list,
            reasons=list((resume_job or {}).get("reasons") or []) or ["you asked to regenerate" if rebuild else "you asked"],
            writer_name=chosen["name"],
            reviewer=reviewer,
            story_step=story_step if story_on else None,
            html_step=html_step,
            on_stage=on_stage,
            is_stopped=is_stopped,
            env=env,
            on_proc=on_proc,
            call=call,
            write_draft_for_review=True,
            checkpoint_job=True,
            resume_job=resume_job,
            writer_state=writer_state,
            model_override=model_override,
            keep_job_on_stop=keep_job_on_stop,
        )
    finally:
        try:
            busy_f.unlink()
        except OSError:
            pass

    if res.get("ok"):
        try:
            err_f.unlink()
        except OSError:
            pass
        if res.get("unchanged"):
            return res
        return {
            "ok": True, "v": res["v"], "slides": res["slides"], "model": chosen["name"],
            "review": res.get("review"), "critic": res.get("critic"), "sent_back": res.get("sent_back", 0),
        }

    was_stopped = bool(res.get("stopped"))
    resumable = bool(res.get("resumable"))
    msg = "" if was_stopped else (res.get("error") or "The model didn't return any <section> slides.")
    if msg:
        save_json(err_f, {"t": time.time(), "error": msg, "model": chosen["name"]})
    return {"ok": False, "error": msg, "stopped": was_stopped, "resumable": resumable}


def _research_digest(sources):
    return update.digest(json.dumps({k: v for k, v in sources.items() if k not in
                         ("story.md", "plain.json", "glossary.json", "briefing.json")}, sort_keys=True))


def research_links(p, deck, story, saved=None):
    """Join explicit storyline references to unique slides. Never match by title or position."""
    from collections import Counter
    from .slides_story import _piece_slide_role
    from .record import parse_capabilities
    from .knowledge import load_entries, suspended_ids
    from .questions import outline
    if not deck or (not saved and not isinstance(story, dict)):
        return {}
    story = story if isinstance(story, dict) else {}
    keys = Counter(s["id"] for s in slide_entries(deck))
    rows = [s for s in story.get("slides") or [] if isinstance(s, dict)]
    counts = Counter(str(s.get("id", "")).lower() for s in rows)
    parts = [c for c in parse_capabilities(read_text(p.capabilities)) if c["status"] != "dropped"]
    questions = set(outline(load_entries(p))) - suspended_ids(p)
    aliases = {c["id"]: {c["id"].lower(), c["slug"]} for c in parts}
    for obj in story.get("pieces") or []:
        if not isinstance(obj, dict):
            continue
        labels = {str(obj.get(k) or "").lower() for k in ("id", "name", "capability")} - {""}
        found = [c for c in parts if (aliases[c["id"]] | {c["name"].lower()}) & labels]
        if len(found) == 1:
            aliases[found[0]["id"]].add(str(obj.get("id") or "").lower())
    def unique(path):
        counts = Counter(str(row["id"]) for row in jsonl_dicts(path) if row.get("id"))
        return {i for i, count in counts.items() if count == 1}

    evidence = {"milestone": {m["id"] for m in parse_milestones(read_text(p.milestones))},
                "result": unique(p.results), "claim": unique(p.claims)}
    if isinstance(saved, dict):
        # Pinned associations survive renames. New targets cannot appear in an older deck.
        allowed = {**evidence, "q": questions, "part": set(aliases)}
        valid = {f"{kind}:{ident}" for kind, ids in allowed.items() for ident in ids}
        links = {}
        for sid, refs in saved.items():
            if keys[sid] == 1 and isinstance(refs, list):
                targets = [ref for ref in refs if isinstance(ref, str) and ref in valid]
                if targets:
                    links[sid] = targets
        return links
    links = {}
    for row in rows:
        sid = str(row.get("id") or "").lower()
        if not sid or keys[sid] != 1 or counts[sid] != 1:
            continue
        targets = []
        qid = row.get("question")
        if isinstance(qid, str) and qid in questions:
            targets.append("q:" + qid)
        matches = [cid for cid, names in aliases.items() if any(_piece_slide_role(row, n) for n in names)]
        if len(matches) == 1:
            targets.append("part:" + matches[0])
        for ref in row.get("evidence") or []:
            kind, _, ident = str(ref).partition(":")
            if ident and ident in evidence.get(kind, set()):
                targets.append(str(ref))
        if targets:
            links[sid] = list(dict.fromkeys(targets))
    return links


def _storyline_summaries(story, links: dict) -> dict:
    """Compact plain-language slide summaries (main point, system parts, status) for Research/Timeline fallbacks."""
    if not isinstance(story, dict):
        return {}
    slides = [s for s in story.get("slides") or [] if isinstance(s, dict)]
    by_id = {str(s.get("id") or "").lower(): s for s in slides if s.get("id")}
    parts: dict = {}
    for sid, refs in (links or {}).items():
        s = by_id.get(str(sid).lower())
        if not s:
            continue
        item = {"id": sid, "headline": str(s.get("headline") or "").strip(), "sub": str(s.get("sub") or "").strip()}
        if not (item["headline"] or item["sub"]):
            continue
        for ref in refs:
            if isinstance(ref, str) and ref.startswith("part:"):
                parts.setdefault(ref[5:], []).append(item)
    status = [
        {"id": str(s.get("id") or ""), "headline": str(s.get("headline") or "").strip(), "sub": str(s.get("sub") or "").strip()}
        for s in slides
        if str(s.get("section") or "").lower() == "status" and (s.get("headline") or s.get("sub"))
    ]
    return {
        "main_point": str(story.get("main_point") or "").strip(),
        "parts": parts,
        "status": status[:4],
    }


def latest_navigation(repo):
    p = Paths(repo)
    versions = jsonl_dicts(p.deck_versions)
    version = versions[-1]["v"] if versions else 0
    story = load_json(p.slides / "versions" / f"v{version:03d}.storyline.json", {}) if version else load_storyline(repo)
    saved = versions[-1].get("links") if versions else None
    links = research_links(p, read_text(p.deck), story, saved)
    return dict(v=version, links=links, summaries=_storyline_summaries(story, links))


def slides_view(repo: Path, v: int = 0) -> dict:
    """The Slides tab: the deck (or one earlier version of it) and its versions, from files alone. The deck is HTML;
    decks and versions from before that are Markdown ("format" says which)."""
    root = Path(repo)
    sd, rd = root / cfg.LOOP / "slides", root / cfg.RECORD_DIR / "slides"
    vs = jsonl_dicts(sd / "versions.jsonl")
    if v:
        f = newest(sd / "versions" / f"v{int(v):03d}.html", sd / "versions" / f"v{int(v):03d}.md")
    else:
        f = newest(sd / "deck.html", sd / "deck.md") or newest(rd / "deck.html", rd / "deck.md")
        v = vs[-1]["v"] if vs else 0
    deck = read_text(f) if f else ""
    prev_deck = ""
    if v and int(v) > 1:
        pf = newest(sd / "versions" / f"v{int(v) - 1:03d}.html", sd / "versions" / f"v{int(v) - 1:03d}.md")
        if pf:
            prev_deck = read_text(pf)
    w_chosen, configured, eff_lbl, _ = resolve_reporter_model()
    kind_labels = {"agy": "Antigravity", "codex": "Codex", "claude": "Claude Code"}
    avail = cfg.installed_clis()
    base_kind = (cfg._BASE_ROLE_KINDS or {}).get("REPORTER_MODEL") or cfg._DEFAULT_SETTINGS["REPORTER"]["kind"]
    eff_def_kind, _ = cfg._resolve_default_kind("reporter", base_kind, avail)
    rev_chosen, rev_cfg, rev_eff = slides_reviewer_model((w_chosen or {}).get("kind") or eff_def_kind)
    err_info = load_json(slides_err_file(root), None)
    last_err = str(err_info.get("error") or "") if isinstance(err_info, dict) else ""
    story_txt = read_story(root)
    story = load_json(sd / "versions" / f"v{int(v):03d}.storyline.json", {}) if v else load_storyline(root)
    if not isinstance(story, dict):
        story = {}
    entry = next((row for row in vs if row.get("v") == v), {})
    freshness = entry.get("research_digest")
    deck_t = float(entry.get("t") or 0)
    checkpoints_behind = sum(
        1 for e in jsonl_dicts(Paths(root).feed)
        if e.get("kind") == "checkpoint" and float(e.get("t") or 0) > deck_t
    ) if deck_t > 0 else 0
    outline_st = load_json(outline_state_file(root), {}) or {}
    return {
        "on": has_record(root),
        "deck": deck,
        "up_to_date": update.current(root),
        "deck_t": deck_t,
        "checkpoints_behind": checkpoints_behind,
        "outline_t": float(outline_st.get("t") or 0),
        "prev_deck": prev_deck,
        "prev_format": "html" if is_html_deck(prev_deck) else "md",
        "v": v,
        "versions": vs[::-1][:60],
        "format": "html" if is_html_deck(deck) else "md",
        "project": root.name,
        "busy": is_slides_busy(root) or None,
        "last_error": last_err,
        "model_configured": configured,
        "model_default": kind_labels.get(eff_def_kind, eff_def_kind),
        "model_effective": eff_lbl,
        "review_configured": rev_cfg,
        "review_effective": rev_chosen["name"] if rev_chosen else rev_eff,
        "story": story_txt,
        "story_template": "" if story_txt.strip() else (story_template(root) if has_record(root) else ""),
        "story_state": load_json(story_state_file(root), {}) or {},
        "storyline": story, "links": research_links(Paths(root), deck, story, entry.get("links")),
        "research_changed": bool(freshness and freshness != _research_digest(update.sources(Paths(root)))),
    }


def _export_start_here_slide(story_parsed: dict, storyline: dict, obj_q: str) -> tuple:
    """Build the newcomer 'Start here' slide (title, section_html) inserted right after the cover."""
    main_pt = (
        str((storyline or {}).get("main_point") or "").strip()
        or str((story_parsed or {}).get("main_point") or "").strip()
        or str(obj_q or "").strip()
    )
    sub_html = f'<p class="sub">{html.escape(main_pt[:260])}</p>' if main_pt else ""
    run_ex = " ".join(str(((story_parsed or {}).get("sections") or {}).get("Running examples") or "").split())
    run_ex = re.sub(r"^\s*[-*]\s*", "", run_ex)[:260]
    note_html = (
        f'<div class="sl-exp-note"><strong>Running example:</strong> {html.escape(run_ex)}</div>'
        if run_ex else ""
    )
    body = (
        '<section class="slide" data-section="main" data-slide-id="export-start-here">'
        '<h2>Start here: what you will be able to answer</h2>'
        f'{sub_html}'
        '<div class="sl-exp-grid">'
        '<div class="sl-exp-card"><h3>The question &amp; method</h3><ul>'
        '<li>What question this project answers and why it matters</li>'
        '<li>Why the obvious approaches fall short</li>'
        '<li>What counts as success</li>'
        '<li>How the method works on the running example</li>'
        '</ul></div>'
        '<div class="sl-exp-card"><h3>What holds up &amp; what comes next</h3><ul>'
        '<li>What the project has established and its main comparison bar</li>'
        '<li>What did not work and why</li>'
        '<li>What is still uncertain or contested</li>'
        '<li>What comes next</li>'
        '</ul></div>'
        '</div>'
        f'{note_html}'
        '</section>'
    )
    return ("Start here: what you will be able to answer", body)


def _export_terms_slides(repo: Path, deck_html: str, story_parsed: dict) -> list:
    """Build appendix slide(s) defining every project/glossary term that actually appears in the deck text."""
    from .glossary import glossary_view

    plain_deck = deck_text(deck_html) if is_html_deck(deck_html) else str(deck_html or "")
    if not plain_deck.strip():
        return []
    candidates = []
    seen = set()

    def add_cand(term: str, defn: str) -> None:
        t = " ".join(str(term or "").split()).strip()
        d = " ".join(str(defn or "").split()).strip()
        if not t or not d or len(t) < 2:
            return
        k = t.lower()
        if k in seen:
            return
        # Check whether the term appears in the deck text (whole word / optional plural s)
        pat = re.escape(t)
        if not re.search(rf"(?<![A-Za-z0-9_]){pat}s?(?![A-Za-z0-9_])", plain_deck, re.I):
            return
        seen.add(k)
        candidates.append((t, d[:240]))

    # Priority 1: terms explicitly marked 'teach' in story.md
    for st in (story_parsed or {}).get("terms") or []:
        if st.get("policy") == "teach" and st.get("note"):
            add_cand(st["term"], st["note"])
    # Priority 2: merged project + core glossary
    gv = glossary_view(repo)
    for gt in (gv.get("terms") or []) if isinstance(gv, dict) else []:
        if isinstance(gt, dict):
            add_cand(gt.get("term") or "", gt.get("definition") or "")

    if not candidates:
        return []
    out = []
    per_slide = 6
    pages = [candidates[i:i + per_slide] for i in range(0, len(candidates), per_slide)]
    for pi, chunk in enumerate(pages, 1):
        suffix = f" ({pi} of {len(pages)})" if len(pages) > 1 else ""
        title = f"Terms used in this deck{suffix}"
        cards = "".join(
            f'<div class="sl-exp-card"><h3>{html.escape(t)}</h3><p>{html.escape(d)}</p></div>'
            for t, d in chunk
        )
        sec_html = (
            f'<section class="slide" data-section="appendix" data-slide-id="export-terms-{pi}">'
            f'<h2>{html.escape(title)}</h2>'
            '<p class="sub">Plain-language definitions for the technical terms used in these slides.</p>'
            f'<div class="sl-exp-grid">{cards}</div>'
            '</section>'
        )
        out.append((title, sec_html))
    return out


def _export_check_yourself_slides(story_parsed: dict, storyline: dict, slides_titles: list, obj_q: str) -> list:
    """Optional retrieval-practice slides appended at the end of exported HTML (off by default)."""
    secs = (story_parsed or {}).get("sections") or {}
    q_ans = " ".join(str(secs.get("The audience question") or obj_q or "").split())[:220]
    mp_ans = " ".join(str((storyline or {}).get("main_point") or (story_parsed or {}).get("main_point") or "").split())[:240]
    ex_ans = re.sub(r"^\s*[-*]\s*", "", " ".join(str(secs.get("Running examples") or "").split()))[:220]
    kf_ans = re.sub(r"^\s*[-*]\s*", "", " ".join(str(secs.get("Key findings") or "").split()))[:240]
    next_heads = [t for t in slides_titles[-3:] if t]
    next_ans = "See the closing slides: " + "; ".join(next_heads) if next_heads else "Review the Upcoming Work slides."
    q_slide = (
        '<section class="slide" data-section="appendix" data-slide-id="export-check-yourself">'
        '<h2>Check yourself</h2>'
        '<p class="sub">Try answering these five questions from memory before turning to the next slide.</p>'
        '<ol class="sl-exp-quiz">'
        '<li>What question is this project answering, and why does it matter?</li>'
        '<li>What is the single main takeaway of the deck so far?</li>'
        '<li>What running example illustrates how the method works?</li>'
        '<li>What are the key findings and what bar are they compared against?</li>'
        '<li>What remains uncertain or open, and what comes next?</li>'
        '</ol>'
        '</section>'
    )
    a_items = [
        ("Question", q_ans or "See the opening Main Story slides."),
        ("Main takeaway", mp_ans or "See the Main Story summary slide."),
        ("Running example", ex_ans or "See the concrete example in Main Story / Technical Explanations."),
        ("Key findings", kf_ans or "See the Progress & Experiments slides."),
        ("Open questions & next steps", next_ans),
    ]
    a_html = "".join(f'<li><strong>{html.escape(k)}:</strong> {html.escape(v)}</li>' for k, v in a_items)
    a_slide = (
        '<section class="slide" data-section="appendix" data-slide-id="export-check-answers">'
        '<h2>Check yourself: answers &amp; where to look</h2>'
        '<p class="sub">Compare your recall against the project’s current story contract and slides.</p>'
        f'<ol class="sl-exp-quiz">{a_html}</ol>'
        '</section>'
    )
    return [("Check yourself", q_slide), ("Check yourself: answers & where to look", a_slide)]


def export_slides_html(repo: Path, v: int = 0, check_yourself: bool = False) -> tuple:
    """Build a self-contained single-file HTML presentation for sharing outside Sloop.
    Includes a newcomer 'Start here' slide, an offline 'Terms used in this deck' appendix filtered to terms
    that actually appear in the deck, and optionally 'Check yourself' retrieval-practice slides (off by default).
    Inlines deck.css and base64-encodes repo images safely (never escaping `repo`).
    Returns (filename, html_string)."""
    root = Path(repo).resolve()
    sv = slides_view(root, v)
    deck = sv.get("deck") or ""
    if not deck.strip():
        raise FileNotFoundError("no slide deck to export")
    raw_slides = split_slides(deck)
    story_parsed = parse_story(sv.get("story") or "")
    storyline = sv.get("storyline") or {}
    rd = root / cfg.RECORD_DIR
    obj = read_text(objective_file(rd))
    obj_q = section(obj, "Question") or section(obj, "The question")
    if not obj_q:
        body_o = re.sub(r"^\s*#\s+[^\n]*\n+", "", obj)
        obj_q = re.split(r"\n\s*\n|\n#", body_o, maxsplit=1)[0]

    # Assemble newcomer extras: Start here (after cover) + Terms used in this deck + optional Check yourself
    slides = list(raw_slides)
    start_here = _export_start_here_slide(story_parsed, storyline, obj_q)
    has_cover = bool(slides and re.search(r'<section\b[^>]*\bclass\s*=\s*["\'][^"\']*\bcover\b', slides[0][1], re.I))
    slides.insert(1 if has_cover else 0, start_here)
    terms_slides = _export_terms_slides(root, deck, story_parsed)
    slides.extend(terms_slides)
    if check_yourself:
        slides.extend(_export_check_yourself_slides(story_parsed, storyline, [t for t, _ in raw_slides], obj_q))

    deck_css = read_text(cfg.BASE_DIR / "web" / "deck.css")
    katex_css = read_text(cfg.BASE_DIR / "vendor" / "katex.min.css")

    def inline_img(m):
        attr, src = m.group(1), m.group(2).strip()
        if src.startswith(("data:", "http://", "https://")):
            return m.group(0)
        relp = src.lstrip("/")
        f = (root / relp).resolve()
        if not str(f).startswith(str(root) + "/") or ".git" in f.relative_to(root).parts or not f.is_file():
            return m.group(0)
        if f.suffix.lower() not in cfg.IMAGE_SUFFIXES or f.stat().st_size > 10_000_000:
            return m.group(0)
        mime = mimetypes.guess_type(f.name)[0] or "image/png"
        b64 = base64.b64encode(f.read_bytes()).decode("ascii")
        return f'{attr}"data:{mime};base64,{b64}"'

    _sec_labels = {
        "main": "Main Story", "method": "Technical Explanations", "progress": "Progress & Experiments",
        "upcoming": "Upcoming Work", "appendix": "Appendix",
    }
    rendered_sections = []
    for idx, (stitle, body) in enumerate(slides):
        if is_html_deck(body):
            # Strip any <script> or on* event handlers defensively before exporting
            safe = re.sub(r"<script\b[^>]*>.*?</script>", "", body, flags=re.S | re.I)
            safe = re.sub(r"\son[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", safe, flags=re.I)
            safe = re.sub(r'(\bsrc\s*=\s*)["\']([^"\']+)["\']', inline_img, safe, flags=re.I)
            sm = re.search(r'<section\b[^>]*\bdata-section\s*=\s*["\']([^"\']+)["\']', safe, re.I)
            sec_raw = sm.group(1).strip() if sm else ""
            if ":" in sec_raw:
                sec_lbl = sec_raw.split(":", 1)[1].strip()
            else:
                sec_lbl = _sec_labels.get(sec_raw.lower(), sec_raw)
            foot_left = f"{sec_lbl}  ·  {root.name}" if sec_lbl else root.name
            rendered_sections.append(f'<div class="sl-frame" data-i="{idx}">{safe}'
                                     f'<div class="sl-foot"><span>{html.escape(foot_left)}</span>'
                                     f'<span>{idx + 1} / {len(slides)}</span></div></div>')
        else:
            rendered_sections.append(
                f'<div class="sl-frame" data-i="{idx}"><section class="slide"><h2>{html.escape(stitle)}</h2>'
                f'<pre style="white-space:pre-wrap;font:inherit">{html.escape(body)}</pre></section>'
                f'<div class="sl-foot"><span>{html.escape(root.name)}</span><span>{idx + 1} / {len(slides)}</span></div></div>'
            )

    ver_tag = f"v{sv['v']}" if sv.get("v") else "deck"
    title = html.escape(f"{root.name} — Slides ({ver_tag})")
    out = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
{katex_css}
{deck_css}
:root{{--bg:#eef2f7;--ink:#1b2a48;--soft:#5a6780}}
html,body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 "Avenir Next",system-ui,sans-serif}}
.bar{{position:sticky;top:0;z-index:10;display:flex;align-items:center;justify-content:space-between;gap:12px;
  padding:10px 20px;background:#fff;border-bottom:1px solid #d2dbe7}}
.bar button{{border:1px solid #d2dbe7;background:#fff;border-radius:6px;padding:5px 12px;cursor:pointer;font:inherit}}
.stage{{display:flex;flex-direction:column;align-items:center;gap:24px;padding:24px}}
.sl-frame{{position:relative;width:1280px;max-width:calc(100vw - 32px);aspect-ratio:16/9;background:#fff;
  border-radius:10px;box-shadow:0 6px 24px rgba(15,28,58,.12);overflow:hidden}}
.sl-frame > section.slide{{width:100%;height:100%;box-sizing:border-box;padding:34px 48px 50px;display:flex;flex-direction:column;gap:14px}}
.sl-frame > section.slide.cover,.sl-frame > section.slide.divider{{padding:0}}
.sl-frame > section.slide h2{{margin:0;font:700 30px/1.2 "Helvetica Neue",Helvetica,Arial,sans-serif;color:#16324F;border-bottom:2px solid #087F8C;padding-bottom:8px}}
.sl-frame > section.slide p.sub{{margin:-4px 0 2px;font-size:17px;color:#4A5C6E}}
.sl-exp-grid{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin:10px 0 0}}
.sl-exp-card{{border:1px solid #D2DCE5;border-radius:8px;padding:16px 18px;background:#F4F7FA}}
.sl-exp-card h3{{margin:0 0 6px;font:700 18px/1.25 "Helvetica Neue",Helvetica,Arial,sans-serif;color:#16324F}}
.sl-exp-card p,.sl-exp-card ul{{margin:0;font-size:16px;line-height:1.42;color:#1C2833}}
.sl-exp-card ul{{padding-left:18px}}
.sl-exp-card li{{margin:5px 0}}
.sl-exp-note{{padding:12px 16px;border-left:4px solid #087F8C;background:#ECF7F8;border-radius:0 6px 6px 0;font-size:16px;color:#1C2833}}
.sl-exp-quiz{{margin:10px 0 0;padding-left:26px;font-size:19px;line-height:1.55;color:#1C2833}}
.sl-exp-quiz li{{margin:10px 0}}
.sl-foot{{position:absolute;left:28px;right:28px;bottom:14px;display:flex;justify-content:space-between;
  font-size:13px;color:var(--soft);pointer-events:none}}
body.present .stage{{padding:0;height:calc(100vh - 48px);justify-content:center}}
body.present .sl-frame{{display:none}}
body.present .sl-frame.cur{{display:block}}
@media print{{.bar{{display:none}}.stage{{padding:0;gap:0}}.sl-frame{{break-after:page;box-shadow:none;border-radius:0;width:100%;max-width:none}}}}
</style></head><body>
<div class="bar">
  <strong>{title}</strong>
  <div style="display:flex;gap:8px;align-items:center">
    <button id="prev">← Prev</button><span id="num">1 / {len(slides)}</span><button id="next">Next →</button>
    <button id="mode">Present</button><button onclick="window.print()">Print / PDF</button>
  </div>
</div>
<div class="stage">{"".join(rendered_sections)}</div>
<script>
const frames=[...document.querySelectorAll('.sl-frame')];let i=0;
function show(n){{i=Math.max(0,Math.min(frames.length-1,n));frames.forEach((f,k)=>f.classList.toggle('cur',k===i));
  document.getElementById('num').textContent=(i+1)+' / '+frames.length;
  if(!document.body.classList.contains('present'))frames[i].scrollIntoView({{behavior:'smooth',block:'center'}});}}
document.getElementById('prev').onclick=()=>show(i-1);
document.getElementById('next').onclick=()=>show(i+1);
document.getElementById('mode').onclick=()=>{{document.body.classList.toggle('present');
  document.getElementById('mode').textContent=document.body.classList.contains('present')?'Scroll all':'Present';show(i);}};
document.addEventListener('keydown',e=>{{if(e.key==='ArrowRight'||e.key===' ')show(i+1);if(e.key==='ArrowLeft')show(i-1);}});
show(0);
</script></body></html>"""
    return f"{root.name}-slides-{ver_tag}.html", out


