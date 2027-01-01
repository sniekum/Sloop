"""Overview Slides story layer (SLIDES_PLAN.md, Phases 0–1):
- Story packet (`build_inputs()` -> `.herdr-loop/slides/inputs.md`): checked plain words from `plain.json`, claim-status
  firmness rules, changes since the last version, project terms, story contract, and the Project Brief's big picture.
- Story contract (`slides/story.md`, copied to `research/slides/story.md` with the deck): stable audience, main point,
  key findings, spine, running examples, term decisions, out-of-scope boundaries, and slide budget.
- Storyline (`slides/storyline.json`): headlines-only ghost deck with stable slide ids, evidence links, and concepts,
  checked for schema, evidence validity, key-finding coverage, and concept teaching order (Python port of SlideSage's
  `scripts/check-dag.mjs`, MIT, Copyright (c) 2026 Ved Raut; see rules/THIRD_PARTY.md).
- Narrative critic (`critique_storyline()`): adapted from RehgLab/ArcDeck's outline critic & judge (MIT) plus the
  pyramid title-only test, checking the headlines-only storyline against `story.md` before HTML is written."""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path

from . import config as cfg
from .slides_lint import section_key, section_label
from .record import working_hypotheses
from .util import Paths, clip_words, heading_body, jsonl_dicts, load_json, objective_file, read_text, save_json, section, strip_markers

STATUS_USE = [
    ("supported", "State it directly, without making it stronger."),
    ("proposed", "Say it's an early result that hasn't been checked yet, or leave it to Upcoming Work."),
    ("contested", "Only as an open problem, saying what would settle it."),
    ("refuted", "Only under what didn't work, and why."),
]
TERMS_MAX = 150   # the project's own terms; the built-in core glossary is left out

STORY_HEADINGS = (
    "Readers",
    "The audience question",
    "The main point",
    "Key findings",
    "The spine",
    "Running examples",
    "Terms",
    "Keep out of the main story",
    "Slide budget",
)
_SLIDE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

CRITIC_PROMPT = """# Narrative critic (read-only)

You are critiquing the headlines-only storyline for an Overview Slides research deck BEFORE any HTML is written.
**Do NOT create, modify, or delete any file.** Read only the story contract and storyline provided below.

Evaluate the storyline strictly against the story contract and these five standards:
1. **Pithy, intuitive, conceptual titles & scientific-objective cover:** Are titles short (3–9 words, zero semicolons, zero 15+ word mini-abstracts, zero "Continued" / "Part 2" labels, zero engineering plumbing) with the detailed verdict or bridge placed cleanly in `sub`? Does **Slide 1's cover title** summarize the project's **overarching scientific objective** (from `OBJECTIVE.md`) rather than a narrow implementation mechanism, milestone ID, or experimental result?
2. **Smooth 3-act structure & logical flow (never a pile of unconnected slides):**
   - Read the era titles and motivations in isolation. Can a newcomer see why each pursuit mattered to the objective, what previous obstacle prompted it and what changed? Flag a title about an incidental detail, an unexplained transition or a reason invented in hindsight.
   - **Act 1 (`system` — Conceptual System):** Slide 1 Cover (overarching scientific objective title) → **Slide 2 (`system:objective` — Scientific Objectives summary from `OBJECTIVE.md`: core scientific goal, gap, proof bar, motivating examples, with ZERO implementation details or experimental results)** → Full System Overview naming 3–5 core technical pieces → **2 consecutive slides per piece** in pipeline order: Slide 1 (`piece:<id>:idea`) explains the conceptual idea and role; Slide 2 (`piece:<id>:method`) explains how it is (or will be) implemented at a technical level that conveys the actual method/algorithm.
   - **Act 2 (`implementation` — Implementation & Milestones):** Milestone Map (`M1..Mn` in chronological order linked to the Act 1 pieces) → chronological milestone-by-milestone walkthrough (`M1 → Mn`) showing completed experiment results & interpretations AND clearly differentiating planned / not-yet-run experiments.
   - **Act 3 (`status` — System Status):** Final System Status Board returning directly to Act 1's exact named technical pieces, showing completion status, connected milestones, and what remains.
3. **No redundancy, no plumbing, no jumps:** Every slide must motivate the next smoothly. Flag duplicate slides on the same milestone, abrupt topic jumps, or engineering-plumbing slides (restart fixes, folder tooling).
4. **Main point & key findings:** Does the storyline clearly deliver the contract's main point and cover every key finding without overlap?
5. **Title + subtitle flow test:** Reading `headline — sub` from Slide 1 to the end, does it read like one coherent, well-paced story?

Reply with ONLY one fenced ```json block:
```json
{
  "decision": "pass",
  "score": 4.5,
  "summary": "One concise sentence on whether the storyline is ready.",
  "title_only_story": "In 2–3 plain sentences, summarize the story inferred from the titles and subtitles alone.",
  "fixes": [
    {
      "priority": 1,
      "severity": "high",
      "slide": "slide-id-or-section",
      "issue": "What breaks flow, bloats a title, blurs completed vs. planned, or violates the 3-act structure",
      "fix": "Concrete edit (reorder, merge, split, cut, or shorten title to 3–9 conceptual words)"
    }
  ]
}
```
Without milestones, evaluate the sequence of comparisons and findings instead of a milestone map. When no
technical pieces are outlined, accept `"pieces": []` and a status board reporting evidence, limits and next tests.
Set `"decision": "revise"` if there is any high-severity problem (clunky/verbose 12+ word titles, Slide 1's cover title or Slide 2 focuses on specific implementation details or results instead of summarizing the project's scientific objectives, missing 3-act flow or System Status Board, any outlined piece missing its 2-slide idea + method/implementation pair, completed vs. planned blurred, missing key finding, out-of-scope plumbing, broken transitions, or score below 4.0); otherwise `"pass"` (`fixes` may be `[]`)."""


def inputs_file(repo: Path) -> Path:
    return Paths(repo).slides / "inputs.md"


def story_file(repo: Path) -> Path:
    return Paths(repo).slides / "story.md"


def record_story_file(repo: Path) -> Path:
    return Paths(repo).record / "slides" / "story.md"


def story_state_file(repo: Path) -> Path:
    return Paths(repo).slides / "story-state.json"


def outline_state_file(repo: Path) -> Path:
    return Paths(repo).slides / "outline-state.json"


def storyline_file(repo: Path) -> Path:
    return Paths(repo).slides / "storyline.json"


def read_story(repo: Path) -> str:
    """Read `.herdr-loop/slides/story.md`, seeding from `research/slides/story.md` if present."""
    sf = story_file(repo)
    txt = read_text(sf)
    if txt.strip():
        return txt
    rsf = record_story_file(repo)
    rtxt = read_text(rsf)
    if rtxt.strip():
        try:
            sf.parent.mkdir(parents=True, exist_ok=True)
            sf.write_text(rtxt)
        except OSError:
            pass
        return rtxt
    return ""


def parse_story(text: str) -> dict:
    """Parse `story.md` into fixed sections, missing headings, main point, key finding ids, and term decisions."""
    raw = str(text or "")
    sections, missing = {}, []
    for h in STORY_HEADINGS:
        body = heading_body(raw, h)
        sections[h] = body.strip()
        if not sections[h]:
            missing.append(h)
    # Extract explicit finding ids like `f-id` or `finding:id` from Key findings
    kf_ids = []
    for m in re.finditer(r"`(?:finding:)?([a-z0-9][a-z0-9_-]{1,60})`", sections.get("Key findings", ""), re.I):
        fid = m.group(1).strip()
        if fid and fid not in kf_ids:
            kf_ids.append(fid)
    sources = list(dict.fromkeys(re.findall(r"`((?:claim|result):[\w.:-]+)`", sections.get("Key findings", ""))))
    # Parse Terms lines: "- **term** (teach|replace|cut): ..." or "- term — teach: ..."
    terms = []
    for ln in sections.get("Terms", "").splitlines():
        s = re.sub(r"^\s*[-*•]\s*", "", ln).strip()
        if not s:
            continue
        m = re.match(
            r"^(?:\*\*)?([^:*—–()]+?)(?:\*\*)?\s*(?:\((teach|replace|cut)\)|[:—–-]\s*(teach|replace|cut)\b)?\s*[:—–-]?\s*(.*)$",
            s,
            re.I,
        )
        if m:
            term = m.group(1).strip(" `*")
            policy = (m.group(2) or m.group(3) or "teach").strip().lower()
            note = m.group(4).strip()
            if term:
                terms.append({"term": term, "policy": policy, "note": note})
    return {
        "raw": raw,
        "sections": sections,
        "missing": missing,
        "main_point": " ".join(sections.get("The main point", "").split()),
        "key_findings": kf_ids,
        "key_sources": sources,
        "terms": terms,
        "out_of_scope": sections.get("Keep out of the main story", ""),
    }


def story_problems(text: str) -> list:
    """Return human-readable problems with a story contract (empty list when valid)."""
    if not str(text or "").strip():
        return ["story.md is empty."]
    parsed = parse_story(text)
    if parsed["missing"]:
        return [f"Missing or empty section(s) in story.md: {', '.join(parsed['missing'])}."]
    return []


def story_record_fingerprint(repo: Path) -> dict:
    """Track narrative changes separately from the incremental deck's full change list."""
    from .record import record_view
    from .evidence import EvidenceSnapshot

    root = Path(repo)
    rd = root / cfg.RECORD_DIR
    obj = " ".join(read_text(objective_file(rd)).split())
    obj_hash = hashlib.sha1(obj.encode("utf-8")).hexdigest()[:12]
    snapshot = EvidenceSnapshot(root)
    rv = record_view(root, applied_only=True, snapshot=snapshot)
    ms = {m["id"]: str(m.get("status") or "planned") for m in (rv.get("milestones") or []) if m.get("id")}
    caps = {
        c["id"]: f"{c.get('status') or 'planned'}:{c.get('name') or ''}"
        for c in (rv.get("capabilities") or [])
        if isinstance(c, dict) and c.get("id") and c.get("status") != "dropped"
    }
    selected = parse_story(read_story(root))
    claims, findings = rv.get("claims") or {}, rv.get("findings") or {}
    cited = {ref.split(":", 1)[1] for ref in selected["key_sources"] if ref.startswith("claim:")}
    rids = {ref.split(":", 1)[1] for ref in selected["key_sources"] if ref.startswith("result:")}
    fds = {}
    for key in selected["key_findings"]:
        if key in findings:
            f = findings[key]
            fds[key] = [f.get("status"), f.get("statement"), f.get("claims")]
            cited.update(f.get("claims") or [])
    for cid in cited:
        rids.update(e["ref"] for e in claims.get(cid, {}).get("evidence") or []
                    if e.get("kind") == "result" and e.get("ref"))
    # Revisit a major reversal even if the previous story missed it. Routine proposals
    # and edits to the wording of the daily progress note only affect the deck.
    issues = {cid: c["status"] for cid, c in claims.items()
              if c.get("status") in ("contested", "refuted", "retracted")}
    checks = {m["id"]: [(check or {}).get("state", "open") for check in m.get("checks", [])]
              for m in rv.get("milestones") or []}
    cited_results = {rid: snapshot.signature(rid) for rid in rids}
    from .questions import reviewed
    guide = reviewed(repo, rv) if rv.get("questions") or rv.get("capabilities") else {}
    evidence = [issues, checks, {cid: [claims.get(cid, {}).get(k) for k in ("statement", "status", "evidence")]
                                 for cid in cited}, cited_results,
                [m["id"] for m in rv.get("milestones", []) if m.get("evidence_warning")]]
    if guide:
        evidence.append(guide)
    return {"objective": obj_hash, "capabilities": caps, "milestones": ms, "findings": fds,
            "evidence": hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()}


def story_needs_revision(repo: Path, rebuild: bool = False) -> tuple:
    """Whether `story.md` should be written or revised: (needs_bool, plain_reason)."""
    root = Path(repo)
    cur_story = read_story(root)
    if not cur_story.strip():
        return True, "no story contract exists yet"
    st = load_json(story_state_file(root), {}) or {}
    if rebuild and not st.get("human_edited"):
        return True, "full regeneration requested"
    fp = story_record_fingerprint(root)
    prev_fp = st.get("fingerprint") if isinstance(st.get("fingerprint"), dict) else None
    if not prev_fp:
        if st.get("human_edited"):
            return False, "keeping the human-edited story contract"
        return True, "story contract hasn't been synced to the record yet"
    changed = []
    if prev_fp.get("objective") != fp["objective"]:
        changed.append("scientific objective changed")
    if (prev_fp.get("capabilities") or {}) != fp["capabilities"]:
        changed.append("technical capabilities changed")
    if prev_fp.get("milestones") != fp["milestones"]:
        changed.append("milestone status changed")
    if prev_fp.get("findings") != fp["findings"] or prev_fp.get("evidence") != fp["evidence"]:
        changed.append("key evidence or criterion status changed")
    if st.get("human_edited"):
        return False, "keeping the human-edited story contract" + (" despite changes to " + ", ".join(changed) if changed else "")
    if changed:
        return True, "; ".join(changed)
    return False, "objective, milestones and key evidence are unchanged; reusing story.md"


def record_story_state(repo: Path, human_edited: bool = False) -> dict:
    """Save the current record fingerprint (and whether the human edited `story.md`)."""
    root = Path(repo)
    sf = story_state_file(root)
    sf.parent.mkdir(parents=True, exist_ok=True)
    prev = load_json(sf, {}) or {}
    state = {
        "fingerprint": story_record_fingerprint(root),
        "t": time.time(),
        "human_edited": bool(human_edited or prev.get("human_edited")),
    }
    if human_edited:
        state["edited_t"] = time.time()
    elif prev.get("edited_t"):
        state["edited_t"] = prev["edited_t"]
    save_json(sf, state)
    return state


def write_story(repo: Path, text: str, human_edited: bool = False, strict: bool = False) -> Path:
    """Save `slides/story.md` and update `story-state.json`."""
    clean = str(text or "").strip()
    if strict:
        probs = story_problems(clean)
        if probs:
            raise ValueError(" ".join(probs))
    sf = story_file(repo)
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text(clean + "\n")
    record_story_state(repo, human_edited=human_edited)
    return sf


def story_template(repo: Path) -> str:
    """Build a starter `story.md` draft from the project record so Edit story starts pre-filled even before a first run."""
    from .record import parse_terms, record_view

    root = Path(repo)
    rd = root / cfg.RECORD_DIR
    obj = read_text(objective_file(rd))
    q = section(obj, "Question") or section(obj, "The question")
    if not q:
        body = re.sub(r"^\s*#\s+[^\n]*\n+", "", obj)
        q = re.split(r"\n\s*\n|\n#", body, maxsplit=1)[0]
    q = " ".join(q.split())[:400] or "What question is this project answering, and why does it matter?"
    rv = record_view(root)
    terms = parse_terms(obj)
    term_lines = [f"- **{t['term']}** (teach): {t['definition']}" for t in terms[:8] if t.get("term")]
    live_caps = [c for c in (rv.get("capabilities") or []) if isinstance(c, dict) and c.get("name") and c.get("status") != "dropped"]
    sys_idea_line = (
        f"- System idea: the full system and its {len(live_caps)} connected technical capabilities ("
        + ", ".join(c["name"] for c in live_caps) + ")."
        if live_caps else
        "- Setup: explain the approach, evaluation and baseline. Only name technical pieces actually outlined."
    )
    return "\n".join([
        "# Story contract",
        "",
        "## Readers",
        "- Operator (needs what changed in belief, what is blocked, and upcoming decisions) and adjacent-field newcomer (assumed: basic scientific literacy).",
        "",
        "## The audience question",
        q,
        "",
        "## The main point",
        "State the single governing takeaway here in 1–2 plain sentences.",
        "",
        "## Key findings",
        "- Choose a few decisive comparisons, including important counterexamples. "
        "Cite each selected claim or result by its exact typed ID in backticks.",
        "",
        "## The spine",
        "- Scientific objective: the overarching scientific goal, why it matters, why obvious approaches fall short, and what counts as proof (Slide 1 cover title & Slide 2).",
        sys_idea_line,
        "- Early validation: what the first experiments established or exposed.",
        "- Crucial test / twist: what real-world completed runs showed and how we interpret them.",
        "- Planned next: what unrun experiments come next and what they will test.",
        "- System status: what has been validated, what remains uncertain and the next test.",
        "",
        "## Running examples",
        "- Name 1–2 concrete running examples used across the deck.",
        "",
        "## Terms",
        *(term_lines or ["- **Example term** (teach): plain-language meaning."]),
        "",
        "## Keep out of the main story",
        "- Internal run IDs, file paths, and engineering-only plumbing (restart fixes, folder tooling).",
        "",
        "## Slide budget",
        "- Act 1 Conceptual System: objective and setup + 2 slides per outlined technical piece. "
        "Act 2: decisive tests in time order. Act 3: status and next test.",
        "",
    ])


# ─────────────────────────────── storyline (ghost deck) ───────────────────────────────

def load_storyline(repo: Path, v: int = 0) -> dict:
    """Load `slides/storyline.json` (or `versions/vNNN.storyline.json` if `v` > 0). Returns {} if missing/invalid."""
    p = Paths(repo)
    if v:
        f = p.slides / "versions" / f"v{int(v):03d}.storyline.json"
        if f.exists():
            d = load_json(f, {})
            return d if isinstance(d, dict) else {}
    d = load_json(storyline_file(repo), {})
    return d if isinstance(d, dict) else {}


def save_storyline(repo: Path, data: dict) -> Path:
    f = storyline_file(repo)
    f.parent.mkdir(parents=True, exist_ok=True)
    save_json(f, data if isinstance(data, dict) else {})
    return f


_PLANNED_SLIDE_RE = re.compile(r"\((?:on hold|under way|planned)\)|^(?:planned|under way)\b", re.I)
_MS_PREFIX_RE = re.compile(r"^M(\d+)(?:[–-]M\d+)?\s*[:—-]\s*", re.I)


def storyline_eras(story: dict) -> list:
    """Return concise chronological research eras from storyline.json.

    Uses explicit `story["eras"]` when present; otherwise deterministically groups completed
    `implementation` slides into ~4-7 eras so long histories collapse cleanly with zero LLM calls.
    """
    if not isinstance(story, dict):
        return []
    raw_eras = story.get("eras")
    if isinstance(raw_eras, list) and raw_eras:
        out = []
        for idx, item in enumerate(raw_eras):
            if not isinstance(item, dict):
                continue
            title = " ".join(str(item.get("title") or "").split()).strip()
            if not title:
                continue
            eid = re.sub(r"[^a-z0-9_-]", "-", str(item.get("id") or f"era-{idx + 1}").strip().lower()).strip("-") or f"era-{idx + 1}"
            beats = [
                {
                    "id": str(b.get("id") or b.get("slide_id") or ""),
                    "headline": " ".join(str(b.get("headline") or "").split()).strip(),
                    "sub": " ".join(str(b.get("sub") or "").split()).strip(),
                    "evidence": [str(x) for x in (b.get("evidence") or []) if isinstance(x, str)],
                }
                for b in (item.get("beats") or []) if isinstance(b, dict) and (b.get("headline") or b.get("sub"))
            ]
            out.append({
                "id": eid,
                "title": title,
                "date_range": " ".join(str(item.get("date_range") or "").split()).strip(),
                "question": " ".join(str(item.get("question") or "").split()).strip(),
                "motivation": " ".join(str(item.get("motivation") or "").split()).strip(),
                "takeaway": " ".join(str(item.get("takeaway") or "").split()).strip(),
                "status": str(item.get("status") or "completed").strip().lower(),
                "evidence": [str(x) for x in (item.get("evidence") or []) if isinstance(x, str)],
                "first_ref": str(item.get("first_ref") or "").strip(),
                "last_ref": str(item.get("last_ref") or "").strip(),
                "beats": beats,
                "derived": False,
            })
        if out:
            return out

    slides = [
        s for s in (story.get("slides") or [])
        if isinstance(s, dict)
        and str(s.get("section") or "").lower() == "implementation"
        and str(s.get("kind") or "content").lower() == "content"
        and not str(s.get("beat") or "").lower().endswith((":divider", ":roadmap"))
        and not _PLANNED_SLIDE_RE.search(str(s.get("headline") or ""))
        and not _PLANNED_SLIDE_RE.search(str(s.get("sub") or ""))
    ]
    if not slides:
        return []

    def _bucket_key(slide: dict) -> str:
        beat = str(slide.get("beat") or "")
        m = re.search(r"\b(M\d+)\b", beat, re.I) or re.match(r"^(M\d+)\b", str(slide.get("headline") or ""), re.I)
        return m.group(1).upper() if m else ""

    # Group consecutive slides sharing a phase/milestone tag, then coalesce adjacent small 1-slide buckets.
    groups = []
    for s in slides:
        key = _bucket_key(s)
        if groups and key and groups[-1][0] == key:
            groups[-1][1].append(s)
        else:
            groups.append([key, [s]])
    merged = []
    for key, items in groups:
        if merged and len(items) == 1 and len(merged[-1][1]) < 3 and (not key or len(merged[-1][1]) == 1 or len(groups) > 7):
            merged[-1][1].extend(items)
            if key and key not in merged[-1][0]:
                merged[-1][0].append(key)
        else:
            merged.append(([key] if key else [], list(items)))
    # Cap at 7 eras if a very long milestone-free storyline had many unlabeled slides
    while len(merged) > 7:
        idx = min(range(len(merged) - 1), key=lambda i: len(merged[i][1]) + len(merged[i + 1][1]))
        merged[idx][0].extend(k for k in merged[idx + 1][0] if k not in merged[idx][0])
        merged[idx][1].extend(merged[idx + 1][1])
        merged.pop(idx + 1)

    eras = []
    for idx, (tags, items) in enumerate(merged, 1):
        first_hl = _MS_PREFIX_RE.sub("", str(items[0].get("headline") or "")).strip() or f"Research phase {idx}"
        last_hl = _MS_PREFIX_RE.sub("", str(items[-1].get("headline") or "")).strip()
        title = first_hl if len(items) == 1 else (f"{tags[0]}–{tags[-1]}: {first_hl}" if len(tags) >= 2 else (f"{tags[0]}: {first_hl}" if len(tags) == 1 else first_hl))
        takeaway = " ".join(str(items[-1].get("sub") or items[0].get("sub") or "").split()).strip()
        if len(items) > 1 and last_hl and last_hl.lower() not in takeaway.lower() and last_hl != first_hl:
            takeaway = f"{last_hl}. {takeaway}".strip() if takeaway else last_hl
        ev = list(dict.fromkeys(str(x) for s in items for x in (s.get("evidence") or []) if isinstance(x, str)))
        beats = [
            {
                "id": str(s.get("id") or ""),
                "headline": " ".join(str(s.get("headline") or "").split()).strip(),
                "sub": " ".join(str(s.get("sub") or "").split()).strip(),
                "evidence": [str(x) for x in (s.get("evidence") or []) if isinstance(x, str)],
            }
            for s in items
        ]
        eras.append({
            "id": f"era-{idx}-{re.sub(r'[^a-z0-9]+', '-', str(items[0].get('id') or idx).lower()).strip('-')[:24]}",
            "title": title,
            "date_range": f"{tags[0]}–{tags[-1]}" if len(tags) >= 2 else (tags[0] if len(tags) == 1 else ""),
            "question": "",
            "takeaway": takeaway,
            "status": "completed",
            "evidence": ev[:16],
            "beats": beats,
            "derived": True,
        })
    return eras


def _outline_design_sig(repo: Path) -> str:
    p = Paths(repo)
    obj = read_text(objective_file(p.record))
    caps = read_text(p.capabilities)
    return hashlib.sha256((obj + "\n---\n" + caps).encode("utf-8", "replace")).hexdigest()[:16]


def _reviewed_event_count(repo: Path) -> int:
    p = Paths(repo)
    return sum(1 for e in jsonl_dicts(p.feed) if e.get("kind") in ("step", "checkpoint", "swarm"))


def save_outline_state(repo: Path, *, reason: str = "", model: str = "", critic: dict = None) -> dict:
    """Persist lightweight Stage 1 outline state independently of HTML deck builds."""
    p = Paths(repo)
    st = {
        "t": time.time(),
        "event_count": _reviewed_event_count(repo),
        "design_sig": _outline_design_sig(repo),
        "reason": str(reason or ""),
        "model": str(model or ""),
        **({"critic": {"decision": critic.get("decision"), "score": critic.get("score"),
                       "summary": critic.get("summary", "")}} if isinstance(critic, dict) and critic else {}),
    }
    p.slides.mkdir(parents=True, exist_ok=True)
    save_json(outline_state_file(repo), st)
    return st


def outline_needs_refresh(repo: Path, *, strategy_changed: bool = False, event_threshold: int = 50) -> tuple:
    """Milestone-free freshness check for the decoupled Stage 1 narrative outline.

    Returns `(needed: bool, reason: str)`. Never depends on `MILESTONES.md`.
    """
    p = Paths(repo)
    if not (objective_file(p.record).is_file() or p.capabilities.is_file()):
        return False, ""
    if strategy_changed:
        return True, "strategy_changed"
    sl = load_storyline(repo)
    ev_count = _reviewed_event_count(repo)
    if not sl.get("slides"):
        return (True, "initial") if ev_count >= 3 else (False, "")
    ost = load_json(outline_state_file(repo), {})
    if not isinstance(ost, dict) or not ost.get("t"):
        # Existing project with storyline.json predating outline-state.json: don't force an immediate
        # unsolicited refresh unless design changed or strategy pivoted.
        return False, ""
    if ost.get("design_sig") and ost["design_sig"] != _outline_design_sig(repo):
        return True, "design_changed"
    if ev_count - int(ost.get("event_count") or 0) >= max(10, int(event_threshold or 50)):
        return True, "era_completed"
    return False, ""


def parse_storyline_json(text: str) -> dict:
    """Extract a storyline JSON dict from raw text or fenced ```storyline / ```json blocks."""
    raw = str(text or "")
    cands = re.findall(r"```(?:storyline|json)\s*\n(.*?)\n\s*```", raw, re.S | re.I)
    for cand in [*reversed(cands), raw]:
        try:
            d = json.loads(cand)
        except ValueError:
            continue
        if isinstance(d, dict) and isinstance(d.get("slides"), list):
            return d
    return {}


def extract_story_and_storyline(raw: str) -> tuple:
    """Extract (story_md, storyline_dict) from a standalone model reply with ```story and ```storyline/```json blocks."""
    txt = str(raw or "")
    story_md = ""
    sm = re.search(r"```(?:story|story\.md)\s*\n(.*?)\n\s*```", txt, re.S | re.I)
    if sm:
        story_md = sm.group(1).strip()
    else:
        mm = re.search(r"```(?:markdown|md)\s*\n(.*?)\n\s*```", txt, re.S | re.I)
        if mm and "## The main point" in mm.group(1):
            story_md = mm.group(1).strip()
    storyline = parse_storyline_json(txt)
    return story_md, storyline


def concept_order_problems(storyline: dict) -> list:
    """Verify concept prerequisites are acyclic AND every non-assumed concept is taught before or on the slide
    that depends on or uses it. Python port of SlideSage's `scripts/check-dag.mjs` (MIT, Ved Raut) extended to `uses`."""
    if not isinstance(storyline, dict):
        return []
    concepts = storyline.get("concepts") or []
    slides = storyline.get("slides") or []
    if not concepts:
        return []

    problems = []
    prereq = {}
    assumed = set()
    skip_teach = set()
    for c in concepts:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "").strip()
        if not cid:
            continue
        needs = c.get("needs") if c.get("needs") is not None else (c.get("prerequisites") or [])
        prereq[cid] = [str(x).strip() for x in (needs or []) if str(x).strip()]
        if c.get("assumed"):
            assumed.add(cid)
        if str(c.get("policy") or "teach").strip().lower() in ("replace", "cut"):
            skip_teach.add(cid)

    # 1) Cycle detection & unknown prerequisite check (3-color DFS, matching SlideSage's check-dag.mjs)
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {k: WHITE for k in prereq}
    cycles = []

    def dfs(u: str, path: list) -> bool:
        color[u] = GRAY
        for v in prereq.get(u, []):
            if v not in prereq:
                problems.append(f'Concept "{u}" lists unknown prerequisite "{v}".')
                continue
            if color[v] == GRAY:
                cycles.append(" → ".join([*path, u, v]))
                return True
            if color[v] == WHITE and dfs(v, [*path, u]):
                return True
        color[u] = BLACK
        return False

    for k in list(prereq):
        if color[k] == WHITE:
            dfs(k, [])
    for cyc in cycles:
        problems.append(f"Concept prerequisite cycle: {cyc}.")

    # 2) Teaching order: prerequisites taught before or on the slide teaching their dependent
    first_taught = {}
    for idx, s in enumerate(slides):
        if not isinstance(s, dict):
            continue
        for c in s.get("teaches") or []:
            cs = str(c).strip()
            if cs and cs not in first_taught:
                first_taught[cs] = idx

    for cid, needs in prereq.items():
        if cid not in first_taught:
            continue
        for p in needs:
            if p in assumed or p in skip_teach:
                continue
            if p not in first_taught:
                problems.append(
                    f'Concept "{cid}" (slide {first_taught[cid] + 1}) needs "{p}", which is never taught '
                    '(teach it earlier or mark it "assumed": true).'
                )
            elif first_taught[p] > first_taught[cid]:
                problems.append(
                    f'Concept "{p}" is taught (slide {first_taught[p] + 1}) AFTER "{cid}" '
                    f'(slide {first_taught[cid] + 1}) which needs it.'
                )

    # 3) Uses order: no slide uses a declared non-assumed concept before the slide that teaches it
    for idx, s in enumerate(slides):
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or f"slide-{idx + 1}")
        for u in s.get("uses") or []:
            us = str(u).strip()
            if not us or us in assumed or us in skip_teach:
                continue
            if us not in first_taught:
                problems.append(
                    f'Slide {idx + 1} ("{sid}") uses concept "{us}", which is never taught '
                    '(teach it on an earlier slide or mark it "assumed": true).'
                )
            elif first_taught[us] > idx:
                problems.append(
                    f'Slide {idx + 1} ("{sid}") uses concept "{us}" before slide {first_taught[us] + 1} teaches it.'
                )
    return problems


_OBJECTIVE_BEATS = {"system:objective", "system:objectives", "system:goal", "system:goals", "system:scientific-objective"}
_RESULT_TITLE_RE = re.compile(r"\bM\d+\b|\b\d+(?:\.\d+)?\s*%|\b\d+\.\d{2,}\b")


def objective_opening_problems(storyline: dict) -> tuple:
    """For 3-act storylines (`pieces` non-empty), verify Slide 1 is a cover whose title frames the overarching
    scientific objective (not a milestone or numeric result) and Slide 2 summarizes the project's scientific
    objectives (`beat: "system:objective"`) before introducing the system architecture, implementation, or results.
    Returns (errors, warnings)."""
    errors, warnings = [], []
    if not isinstance(storyline, dict):
        return errors, warnings
    raw_pieces = [p for p in (storyline.get("pieces") or []) if isinstance(p, dict) and (p.get("id") or p.get("name"))]
    slides = storyline.get("slides") or []
    if not raw_pieces or not slides:
        return errors, warnings

    s1 = slides[0] if isinstance(slides[0], dict) else {}
    s1_id = str(s1.get("id") or "cover")
    s1_kind = str(s1.get("kind") or "").strip().lower()
    s1_sec = section_key(str(s1.get("section") or ""))
    s1_head = str(s1.get("headline") or "").strip()
    if s1_kind != "cover" or s1_sec != "system":
        errors.append(
            f'Slide 1 ("{s1_id}") must be the Act 1 cover (kind "cover", section "system") whose title summarizes '
            "the project's overarching scientific objective."
        )
    if s1_head and _RESULT_TITLE_RE.search(s1_head):
        warnings.append(
            f'Slide 1 ("{s1_id}") cover title mentions a milestone or numeric result ("{s1_head[:60]}"); '
            "make Slide 1's title a broad summary of the project's scientific objectives."
        )
    s1_ev = [str(x).strip().lower() for x in (s1.get("evidence") or []) if str(x).strip()]
    if any(r.startswith(("result:", "claim:")) for r in s1_ev):
        warnings.append(
            f'Slide 1 ("{s1_id}") cover cites specific results/claims; keep the cover focused on the overarching scientific objective.'
        )

    if len(slides) < 2 or not isinstance(slides[1], dict):
        errors.append(
            'Slide 2 is missing: add a Scientific Objectives slide (beat "system:objective", drawn from OBJECTIVE.md) '
            "immediately after the cover, before the system overview or pieces."
        )
        return errors, warnings

    s2 = slides[1]
    s2_id = str(s2.get("id") or "slide-2")
    s2_sec = section_key(str(s2.get("section") or ""))
    s2_kind = str(s2.get("kind") or "content").strip().lower()
    s2_beat = str(s2.get("beat") or "").strip().lower()
    s2_id_low = s2_id.lower()
    is_obj_beat = (
        s2_beat in _OBJECTIVE_BEATS
        or (not s2_beat and any(k in s2_id_low for k in ("objective", "goal", "scientific-goal")))
    )
    if s2_sec != "system" or s2_kind != "content" or not is_obj_beat:
        errors.append(
            f'Slide 2 ("{s2_id}") must summarize the project\'s scientific objectives '
            '(section "system", beat "system:objective", drawn from OBJECTIVE.md) before the system overview, implementation, or results.'
        )
    s2_ev = [str(x).strip().lower() for x in (s2.get("evidence") or []) if str(x).strip()]
    if any(r.startswith(("result:", "claim:")) for r in s2_ev):
        warnings.append(
            f'Slide 2 ("{s2_id}") cites specific results/claims; keep Slide 2 as a summary of the project\'s '
            "scientific objectives rather than implementation or experimental results."
        )
    return errors, warnings


_PIECE_IDEA_ROLES = {"idea", "concept", "overview", "why"}
_PIECE_METHOD_ROLES = {"method", "impl", "implementation", "algorithm", "how"}


def _piece_slide_role(slide: dict, pid: str) -> str:
    """Return 'idea', 'method', 'single', or '' describing how `slide` covers outlined piece `pid`."""
    if not isinstance(slide, dict) or not pid:
        return ""
    if str(slide.get("kind") or "content").strip().lower() != "content":
        return ""
    pids = {pid, pid.replace("_", "-"), pid.replace("-", "_")}
    beat = str(slide.get("beat") or "").strip().lower()
    for p in pids:
        if beat == f"piece:{p}":
            return "single"
        if beat.startswith(f"piece:{p}:"):
            role = beat.split(":", 2)[2].strip()
            if role in _PIECE_IDEA_ROLES:
                return "idea"
            if role in _PIECE_METHOD_ROLES:
                return "method"
            return "single"
    sid = str(slide.get("id") or "").strip().lower()
    for p in pids:
        for suf in _PIECE_IDEA_ROLES:
            if sid in (f"piece-{p}-{suf}", f"piece_{p}_{suf}", f"{p}-{suf}", f"{p}_{suf}"):
                return "idea"
        for suf in _PIECE_METHOD_ROLES:
            if sid in (f"piece-{p}-{suf}", f"piece_{p}_{suf}", f"{p}-{suf}", f"{p}_{suf}"):
                return "method"
        if sid in (f"piece-{p}", f"piece_{p}"):
            return "single"
    return ""


def piece_slides_problems(storyline: dict) -> list:
    """Verify every outlined piece in `storyline['pieces']` has 2 consecutive Conceptual System slides:
    an idea slide (`piece:<id>:idea`) immediately followed by a method/implementation slide (`piece:<id>:method`),
    in pipeline order."""
    if not isinstance(storyline, dict):
        return []
    raw_pieces = storyline.get("pieces") or []
    slides = storyline.get("slides") or []
    if not raw_pieces or not slides:
        return []

    problems = []
    prev_pair = None
    for pc in raw_pieces:
        if not isinstance(pc, dict):
            continue
        pid = str(pc.get("id") or "").strip().lower()
        pname = str(pc.get("name") or pid).strip()
        if not pid:
            if pname:
                problems.append(f'Piece "{pname}" in storyline.json is missing an "id" slug.')
            continue
        matches = []
        for idx, s in enumerate(slides):
            role = _piece_slide_role(s, pid)
            if role:
                sec = section_key(str(s.get("section") or ""))
                sid = str(s.get("id") or f"slide-{idx + 1}")
                matches.append((idx, role, sec, sid))
        ideas = [m for m in matches if m[1] == "idea"]
        methods = [m for m in matches if m[1] == "method"]
        singles = [m for m in matches if m[1] == "single"]

        if not matches:
            problems.append(
                f'Piece "{pname}" ("{pid}") needs 2 consecutive Conceptual System slides: '
                f'an idea slide (beat "piece:{pid}:idea") followed by a method/implementation slide (beat "piece:{pid}:method").'
            )
            continue
        if ideas and not methods:
            problems.append(
                f'Piece "{pname}" ("{pid}") has an idea slide (slide {ideas[0][0] + 1}) but is missing its '
                f'method/implementation slide (beat "piece:{pid}:method") immediately after it.'
            )
            continue
        if methods and not ideas:
            problems.append(
                f'Piece "{pname}" ("{pid}") has a method/implementation slide (slide {methods[0][0] + 1}) but is '
                f'missing its idea slide (beat "piece:{pid}:idea") immediately before it.'
            )
            continue
        if not ideas and not methods:
            if len(singles) == 1:
                problems.append(
                    f'Piece "{pname}" ("{pid}") has only 1 slide ("{singles[0][3]}"); split every outlined piece '
                    f'into 2 consecutive Conceptual System slides: idea (beat "piece:{pid}:idea") followed by '
                    f'method/implementation (beat "piece:{pid}:method").'
                )
            else:
                problems.append(
                    f'Piece "{pname}" ("{pid}") has {len(singles)} slides without idea/method beats; label them '
                    f'"piece:{pid}:idea" (first) and "piece:{pid}:method" (second).'
                )
            continue

        i_idx, _, i_sec, _ = ideas[0]
        m_idx, _, m_sec, _ = methods[0]
        if i_sec != "system" or m_sec != "system":
            problems.append(
                f'Piece "{pname}" ("{pid}") idea and method slides must both be in section "system" (Act 1: Conceptual System).'
            )
        if m_idx < i_idx:
            problems.append(
                f'Piece "{pname}" ("{pid}") places its method slide (slide {m_idx + 1}) before its idea slide '
                f'(slide {i_idx + 1}); place idea first, then method/implementation.'
            )
        elif m_idx != i_idx + 1:
            problems.append(
                f'Piece "{pname}" ("{pid}") idea slide (slide {i_idx + 1}) and method slide (slide {m_idx + 1}) '
                f'should be consecutive.'
            )
        if prev_pair is not None and i_idx < prev_pair[1]:
            problems.append(
                f'Piece "{pname}" (slide {i_idx + 1}) appears before "{prev_pair[0]}" (slide {prev_pair[1] + 1}); '
                f'keep Act 1 piece pairs in pipeline order.'
            )
        prev_pair = (pname, i_idx)
    return problems


def canonical_capabilities_problems(storyline: dict, rv: dict = None) -> list:
    """When `research/CAPABILITIES.md` defines live (non-dropped) technical capabilities, verify `storyline['pieces']`
    covers every one of them (so Act 1 Idea+Method pairs and Act 3 System Status stay synced to the canonical record)."""
    if not isinstance(storyline, dict) or not isinstance(rv, dict) or not rv.get("on"):
        return []
    live_caps = [
        c for c in (rv.get("capabilities") or [])
        if isinstance(c, dict) and c.get("id") and c.get("status") != "dropped"
    ]
    if not live_caps:
        return []
    sl_pieces = [p for p in (storyline.get("pieces") or []) if isinstance(p, dict)]
    if not sl_pieces:
        return [
            f'research/{cfg.CAPABILITIES_FILE} defines {len(live_caps)} technical capability(ies), so storyline.json '
            'must list them in "pieces" (each with 2 consecutive slides: piece:<id>:idea then piece:<id>:method).'
        ]
    piece_keys = set()
    for p in sl_pieces:
        for raw_k in (p.get("id"), p.get("capability"), p.get("name")):
            s = re.sub(r"[^a-z0-9]+", "-", str(raw_k or "").strip().lower()).strip("-")
            if s:
                piece_keys.add(s)
    problems = []
    for cap in live_caps:
        c_keys = {
            re.sub(r"[^a-z0-9]+", "-", str(x or "").strip().lower()).strip("-")
            for x in (cap.get("id"), cap.get("slug"), cap.get("name"))
            if str(x or "").strip()
        }
        if not (c_keys & piece_keys):
            problems.append(
                f'Canonical capability {cap["id"]} ("{cap.get("name") or cap["id"]}") from '
                f'research/{cfg.CAPABILITIES_FILE} is missing from storyline.json "pieces" '
                f'(use id "{cap.get("slug") or cap["id"].lower()}").'
            )
    return problems


def capability_title_problems(slides: list, storyline: dict = None, rv: dict = None) -> list:
    """A slide about one technical capability from `research/CAPABILITIES.md` (its Idea or Method slide) starts its
    title with the capability's number, as the Research Record tab shows it: `C2 (Idea): ...`. `slides` are dicts with
    id, kind, beat and title. Returns [(index in `slides`, problem)]."""
    if not isinstance(rv, dict) or not rv.get("on"):
        return []
    caps = [c for c in (rv.get("capabilities") or [])
            if isinstance(c, dict) and c.get("id") and c.get("status") != "dropped"]
    if not caps:
        return []

    def slug(x):
        return re.sub(r"[^a-z0-9]+", "-", str(x or "").strip().lower()).strip("-")

    pairs = []   # (piece id, capability): the storyline's pieces, then each capability's own slug and number
    pieces = storyline.get("pieces") if isinstance(storyline, dict) else None
    for p in pieces or []:
        if not isinstance(p, dict) or not str(p.get("id") or "").strip():
            continue
        keys = {slug(p.get(k)) for k in ("id", "capability", "name")} - {""}
        cap = next((c for c in caps if keys & ({slug(c.get(k)) for k in ("id", "slug", "name")} - {""})), None)
        if cap:
            pairs.append((str(p["id"]).strip().lower(), cap))
    for c in caps:
        pairs += [(slug(c.get("slug")), c), (c["id"].lower(), c)]

    out = []
    for i, s in enumerate(slides):
        title = str((s or {}).get("title") or "").strip()
        cap = next((c for pid, c in pairs if pid and _piece_slide_role(s, pid)), None) if title else None
        if not cap:
            continue
        m = re.match(r"\s*(C\d+)\b", title)
        have = m.group(1) if m else ""
        if have == cap["id"]:
            continue
        name = cap.get("name") or cap["id"]
        if have:
            out.append((i, f'Its title starts with {have}, but the slide covers technical capability {cap["id"]} '
                           f'("{name}"): start it with {cap["id"]}, the number the Research Record tab gives it.'))
        else:
            out.append((i, f'The slide covers technical capability {cap["id"]} ("{name}"), so start its title with '
                           f'{cap["id"]}, the number the Research Record tab gives it (for example "{cap["id"]} (Idea): ...").'))
    return out


def _check_evidence_ref(ref: str, live_findings: set, live_claims: set, retracted_claims: set,
                        live_results: set, milestones: set) -> tuple:
    """Validate one evidence reference string. Returns (level, message) where level is '', 'error', or 'warning'."""
    s = str(ref or "").strip()
    if not s:
        return "", ""
    if ":" in s:
        kind, ident = s.split(":", 1)
        kind, ident = kind.strip().lower(), ident.strip()
        if kind == "finding":
            return ("", "") if ident in live_findings else ("error", f'unknown finding "{ident}"')
        if kind == "claim":
            if ident in live_claims:
                return "", ""
            if ident in retracted_claims:
                return "warning", f'retracted claim "{ident}" (mention only to explain a retraction)'
            return "error", f'unknown claim "{ident}"'
        if kind == "result":
            return ("", "") if ident in live_results else ("error", f'unknown result "{ident}"')
        if kind == "milestone":
            return ("", "") if ident in milestones else ("error", f'unknown milestone "{ident}"')
    # Bare id fallback
    if s in live_findings or s in live_claims or s in live_results or s in milestones:
        return "", ""
    if s in retracted_claims:
        return "warning", f'retracted claim "{s}" (mention only to explain a retraction)'
    return "error", f'unknown evidence "{s}"'


def check_storyline(storyline: dict, rv: dict = None, results: list = None, story_text: str = "") -> dict:
    """Validate `storyline.json` schema, teaching order, evidence links, and key-finding coverage.
    Returns {"ok": bool, "errors": [...], "warnings": [...]}."""
    errors, warnings = [], []
    if not isinstance(storyline, dict) or not storyline:
        return {"ok": False, "errors": ["Storyline is missing or not valid JSON."], "warnings": []}

    if not str(storyline.get("main_point") or "").strip():
        errors.append('Storyline is missing a non-empty "main_point".')

    slides = storyline.get("slides")
    if not isinstance(slides, list) or not slides:
        errors.append('Storyline has no "slides" list.')
        return {"ok": False, "errors": errors, "warnings": warnings}

    seen_ids = set()
    covered_findings, covered_sources = set(), set()
    live_findings, live_claims, retracted_claims, milestones = set(), set(), set(), set()
    if isinstance(rv, dict):
        for fid, f in (rv.get("findings") or {}).items():
            if isinstance(f, dict) and not f.get("dropped"):
                live_findings.add(str(fid))
        for cid, c in (rv.get("claims") or {}).items():
            if isinstance(c, dict):
                if c.get("status") == "retracted":
                    retracted_claims.add(str(cid))
                else:
                    live_claims.add(str(cid))
        for m in rv.get("milestones") or []:
            if isinstance(m, dict) and m.get("id"):
                milestones.add(str(m["id"]))
    live_results = {str(r.get("id")) for r in (results or []) if isinstance(r, dict) and r.get("id")}
    check_ev = isinstance(rv, dict) and bool(rv.get("on"))

    for idx, s in enumerate(slides, 1):
        if not isinstance(s, dict):
            errors.append(f"Slide {idx} is not an object.")
            continue
        sid = str(s.get("id") or "").strip()
        if not sid:
            errors.append(f"Slide {idx} is missing an \"id\".")
        elif not _SLIDE_ID_RE.match(sid):
            errors.append(f'Slide {idx} id "{sid}" should be a short lowercase slug (letters, digits, dashes).')
        elif sid in seen_ids:
            errors.append(f'Duplicate slide id "{sid}" at slide {idx}.')
        else:
            seen_ids.add(sid)

        sec = section_key(str(s.get("section") or ""))
        if not sec:
            errors.append(f'Slide {idx} ("{sid or idx}") is missing a valid "section".')
        headline = str(s.get("headline") or "").strip()
        if not headline:
            errors.append(f'Slide {idx} ("{sid or idx}") is missing a "headline".')
        else:
            hw = len([w for w in headline.split() if re.search(r"\w", w)])
            if hw > 15:
                errors.append(f'Slide {idx} ("{sid or idx}") headline has {hw} words (>15): shorten to a pithy conceptual title (3–9 words) and put details in "sub".')
            elif hw > 11 or ";" in headline or re.search(r"(?:,\s*continued\b|\(\s*cont(?:inued|\.)?\s*\)|\bpart\s+[2-9]\b)", headline, re.I):
                warnings.append(f'Slide {idx} ("{sid or idx}") headline is verbose or multi-clause ("{headline[:60]}"); keep titles pithy (3–9 conceptual words) and move nuance into "sub".')

        # Track finding coverage from id, beat, and evidence
        for tok in (sid, str(s.get("beat") or "")):
            for fid in live_findings:
                if fid == tok or tok.endswith(":" + fid) or tok == "f-" + fid:
                    covered_findings.add(fid)

        if check_ev:
            for ref in s.get("evidence") or []:
                lvl, msg = _check_evidence_ref(ref, live_findings, live_claims, retracted_claims, live_results, milestones)
                if lvl == "error":
                    errors.append(f'Slide {idx} ("{sid or headline[:40]}") cites {msg}.')
                elif lvl == "warning":
                    warnings.append(f'Slide {idx} ("{sid or headline[:40]}") cites {msg}.')
                rs = str(ref or "").strip()
                covered_sources.add(rs)
                if rs.startswith("finding:"):
                    covered_findings.add(rs.split(":", 1)[1].strip())
                elif rs in live_findings:
                    covered_findings.add(rs)
            for num in s.get("numbers") or []:
                if not isinstance(num, dict):
                    continue
                src = str(num.get("src") or "").strip()
                if src:
                    covered_sources.add(src)
                    lvl, msg = _check_evidence_ref(src, live_findings, live_claims, retracted_claims, live_results, milestones)
                    if lvl == "error":
                        errors.append(f'Slide {idx} ("{sid or headline[:40]}") number "{num.get("text", "")}" cites {msg}.')
                    elif lvl == "warning":
                        warnings.append(f'Slide {idx} ("{sid or headline[:40]}") number "{num.get("text", "")}" cites {msg}.')

    # Historical eras schema & evidence references
    raw_eras = storyline.get("eras")
    if raw_eras is not None:
        if not isinstance(raw_eras, list):
            errors.append('Storyline "eras" must be a list when present.')
        else:
            seen_era_ids = set()
            for eidx, era in enumerate(raw_eras, 1):
                if not isinstance(era, dict):
                    errors.append(f"Era {eidx} is not an object.")
                    continue
                etitle = str(era.get("title") or "").strip()
                eid = str(era.get("id") or f"era-{eidx}").strip()
                if not etitle:
                    errors.append(f'Era {eidx} ("{eid}") is missing a "title".')
                if eid in seen_era_ids:
                    errors.append(f'Duplicate era id "{eid}" at era {eidx}.')
                else:
                    seen_era_ids.add(eid)
                if check_ev:
                    for ref in era.get("evidence") or []:
                        lvl, msg = _check_evidence_ref(ref, live_findings, live_claims, retracted_claims, live_results, milestones)
                        if lvl == "error":
                            errors.append(f'Era {eidx} ("{eid}") cites {msg}.')
                        elif lvl == "warning":
                            warnings.append(f'Era {eidx} ("{eid}") cites {msg}.')
                    for bidx, beat in enumerate(era.get("beats") or [], 1):
                        if not isinstance(beat, dict):
                            continue
                        for ref in beat.get("evidence") or []:
                            lvl, msg = _check_evidence_ref(ref, live_findings, live_claims, retracted_claims, live_results, milestones)
                            if lvl == "error":
                                errors.append(f'Era {eidx} ("{eid}") beat {bidx} cites {msg}.')
                            elif lvl == "warning":
                                warnings.append(f'Era {eidx} ("{eid}") beat {bidx} cites {msg}.')

    # Concept DAG & teaching order
    errors.extend(concept_order_problems(storyline))

    # Opening slides: Slide 1 cover (scientific objective title) + Slide 2 scientific objectives summary
    obj_errs, obj_warns = objective_opening_problems(storyline)
    errors.extend(obj_errs)
    warnings.extend(obj_warns)

    # Canonical capabilities coverage (when research/CAPABILITIES.md exists)
    errors.extend(canonical_capabilities_problems(storyline, rv))
    for i, prob in capability_title_problems(
            [dict(s, title=s.get("headline")) if isinstance(s, dict) else {} for s in slides], storyline, rv):
        errors.append(f'Slide {i + 1} ("{str(slides[i].get("id") or slides[i].get("headline") or "")[:40]}"): {prob}')

    # Act 1 piece pairs: 2 consecutive slides (idea + method/implementation) per outlined piece
    errors.extend(piece_slides_problems(storyline))

    # Legacy story contracts use bare Finding IDs. New selections must have exact evidence links.
    if story_text and check_ev:
        selected = parse_story(story_text)
        for ref in selected["key_sources"]:
            if ref not in covered_sources:
                errors.append(f'Key source "{ref}" from story.md has no slide in storyline.json.')
        for fid in selected["key_findings"]:
            if fid not in live_findings:
                continue
            if fid not in covered_findings:
                errors.append(f'Key finding "{fid}" from story.md has no slide in storyline.json.')

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}


def storyline_structure_signature(storyline: dict) -> list:
    """Structure fingerprint for deciding whether the narrative critic needs to run on a routine update."""
    if not isinstance(storyline, dict):
        return []
    out = []
    for s in storyline.get("slides") or []:
        if isinstance(s, dict):
            out.append((
                str(s.get("id") or "").strip(),
                section_key(str(s.get("section") or "")),
                " ".join(str(s.get("headline") or "").split()),
            ))
    return out


def storyline_structure_changed(old_sl: dict, new_sl: dict) -> bool:
    """True when slides were added, removed, reordered, moved across sections, or had a headline change."""
    if not old_sl or not isinstance(old_sl, dict) or not old_sl.get("slides"):
        return True
    return storyline_structure_signature(old_sl) != storyline_structure_signature(new_sl)


def storyline_summary_text(storyline: dict) -> str:
    """Compact headlines-only rendering of `storyline.json` for the narrative critic (a few hundred words)."""
    if not isinstance(storyline, dict) or not storyline.get("slides"):
        return ""
    L = []
    mp = str(storyline.get("main_point") or "").strip()
    if mp:
        L += [f"Main point: {mp}", ""]
    pieces = storyline.get("pieces") or []
    if pieces:
        pparts = []
        for pc in pieces:
            if not isinstance(pc, dict) or not (pc.get("name") or pc.get("id")):
                continue
            nm = str(pc.get("name") or pc.get("id")).strip()
            ms = ",".join(str(x) for x in (pc.get("milestones") or []) if x)
            st = str(pc.get("status") or "").strip()
            extra = "; ".join(x for x in (f"milestones={ms}" if ms else "", f"status={st}" if st else "") if x)
            pparts.append(f"{nm}" + (f" ({extra})" if extra else ""))
        if pparts:
            L += ["System pieces: " + " → ".join(pparts), ""]
    concepts = storyline.get("concepts") or []
    if concepts:
        cparts = []
        for c in concepts:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            pol = "assumed" if c.get("assumed") else str(c.get("policy") or "teach")
            needs = ", ".join(c.get("needs") or c.get("prerequisites") or [])
            cparts.append(f"{c['id']} ({pol}" + (f"; needs {needs}" if needs else "") + ")")
        if cparts:
            L += ["Concepts: " + "; ".join(cparts), ""]
    raw_eras = storyline.get("eras") or []
    if isinstance(raw_eras, list) and raw_eras:
        L.append("Eras:")
        for idx, era in enumerate(raw_eras, 1):
            if not isinstance(era, dict):
                continue
            eid = str(era.get("id") or f"era-{idx}").strip()
            title = str(era.get("title") or "(untitled)").strip()
            dr = str(era.get("date_range") or "").strip()
            st = str(era.get("status") or "").strip()
            q = str(era.get("question") or "").strip()
            tk = str(era.get("takeaway") or "").strip()
            ev = [str(x) for x in (era.get("evidence") or []) if x]
            span = "..".join(x for x in (str(era.get("first_ref") or "").strip(), str(era.get("last_ref") or "").strip()) if x)
            meta = [x for x in (dr, st, f"refs={span}" if span else "", f"evidence={','.join(ev)}" if ev else "") if x]
            L.append(f"{idx}. [{eid}] {title}" + (f" ({'; '.join(meta)})" if meta else ""))
            if era.get("motivation"):
                L.append(f"   Motivation: {era['motivation']}")
            if q:
                L.append(f"   Question: {q}")
            if tk:
                L.append(f"   Takeaway: {tk}")
        L.append("")
    L.append("Slides:")
    for idx, s in enumerate(storyline.get("slides") or [], 1):
        if not isinstance(s, dict):
            continue
        sec = section_label(str(s.get("section") or "")) or "Other"
        kind = str(s.get("kind") or "content")
        sid = str(s.get("id") or f"slide-{idx}")
        head = str(s.get("headline") or "(untitled)")
        sub = str(s.get("sub") or "").strip()
        meta = []
        if s.get("beat"):
            meta.append(f"beat={s['beat']}")
        if s.get("teaches"):
            meta.append("teaches=" + ",".join(str(x) for x in s["teaches"]))
        if s.get("uses"):
            meta.append("uses=" + ",".join(str(x) for x in s["uses"]))
        if s.get("evidence"):
            meta.append("evidence=" + ",".join(str(x) for x in s["evidence"]))
        L.append(f"{idx}. [{sid} · {sec} · {kind}] {head}" + (f" — {sub}" if sub else "")
                 + (f" ({'; '.join(meta)})" if meta else ""))
    return "\n".join(L)


def _critic_json_block(text: str) -> dict:
    for cand in [*reversed(re.findall(r"```(?:json)?\s*\n(.*?)\n\s*```", text or "", re.S)), text or ""]:
        try:
            d = json.loads(cand)
        except ValueError:
            continue
        if isinstance(d, dict):
            return d
    return {}


def critique_storyline(
    repo: Path,
    story_text: str,
    storyline: dict,
    reviewer: dict,
    story_checks: dict = None,
    env=None,
    on_proc=None,
    is_stopped=None,
    call=None,
) -> tuple:
    """Run the headlines-only narrative critic against `story.md` and `storyline.json`.
    Returns (critic_dict_or_None, error_str)."""
    from .briefing import _cli_command, _guarded, run_readonly

    root = Path(repo)
    if not reviewer or not reviewer.get("ok") or not isinstance(storyline, dict) or not storyline.get("slides"):
        return None, ""
    checks_lines = []
    if isinstance(story_checks, dict):
        if story_checks.get("errors"):
            checks_lines += ["## Automatic storyline errors (must fix)", *(f"- {e}" for e in story_checks["errors"][:15]), ""]
        if story_checks.get("warnings"):
            checks_lines += ["## Automatic storyline warnings", *(f"- {w}" for w in story_checks["warnings"][:10]), ""]
    prompt = "\n".join([
        CRITIC_PROMPT,
        "",
        "## Story contract (`story.md`)",
        (story_text or "(no story contract yet)").strip()[:12000],
        "",
        "## Headlines-only storyline (`storyline.json`)",
        storyline_summary_text(storyline)[:18000],
        "",
        *checks_lines,
    ])
    if call is not None:
        raw, err = call(reviewer, prompt, root, env, on_proc, is_stopped, "Critiquing the storyline")
        parsed = raw if isinstance(raw, dict) else _critic_json_block(str(raw or ""))
    else:
        cmd = _guarded(_cli_command(reviewer["kind"], reviewer.get("args") or [], prompt, root), root)
        text, err = run_readonly(reviewer, cmd, root, env, on_proc, is_stopped, "Critiquing the storyline")
        parsed = _critic_json_block(text)
    if err or not parsed:
        return None, err or "The narrative critic didn't return structured JSON."
    fixes = []
    for it in (parsed.get("fixes") or [])[:12]:
        if isinstance(it, dict) and (it.get("issue") or it.get("fix")):
            fixes.append({
                "priority": int(it.get("priority") or (len(fixes) + 1)),
                "severity": str(it.get("severity") or "medium").strip().lower(),
                "slide": " ".join(str(it.get("slide") or "Storyline").split())[:100],
                "issue": " ".join(str(it.get("issue") or "").split())[:320],
                "fix": " ".join(str(it.get("fix") or "").split())[:320],
            })
    dec = str(parsed.get("decision") or "").strip().lower()
    raw_pass = parsed.get("pass")
    has_high = any(f["severity"] == "high" for f in fixes)
    if raw_pass is False or dec == "revise" or has_high:
        dec = "revise"
    elif dec == "pass" or raw_pass is True:
        dec = "pass"
    else:
        return None, "The narrative critic returned a malformed verdict (missing decision or pass)."
    critic = {
        "decision": dec,
        "pass": dec == "pass",
        "score": parsed.get("score"),
        "summary": " ".join(str(parsed.get("summary") or "").split())[:400],
        "title_only_story": " ".join(str(parsed.get("title_only_story") or "").split())[:600],
        "fixes": fixes,
        "reviewer": reviewer["name"],
    }
    return critic, ""


def format_critic_feedback(critic: dict = None, story_checks: dict = None) -> str:
    """Format storyline code checks and narrative critic fixes for the reporter."""
    L = []
    errs = (story_checks or {}).get("errors") or []
    warns = (story_checks or {}).get("warnings") or []
    if errs:
        L += ["## Storyline checks to fix before writing HTML", *(f"- {e}" for e in errs[:12]), ""]
    if warns:
        L += ["## Storyline notes", *(f"- {w}" for w in warns[:6]), ""]
    if isinstance(critic, dict) and (not critic.get("pass") or critic.get("fixes")):
        L.append("## Narrative critic feedback on your storyline")
        if critic.get("summary"):
            L.append(f"Overall ({critic.get('decision', 'revise')}): {critic['summary']}")
        if critic.get("title_only_story"):
            L.append(f"What a reader inferred from headlines alone: “{critic['title_only_story']}”")
        for f in (critic.get("fixes") or [])[:10]:
            sev = f"[{f.get('severity', 'medium')}] " if f.get("severity") else ""
            L.append(f"- {sev}**{f.get('slide', 'Storyline')}:** {f.get('issue', '')}"
                     + (f" -> *Fix:* {f['fix']}" if f.get("fix") else ""))
        L.append("Update `storyline.json` as you fix these points, and build the HTML deck to match the fixed storyline.")
        L.append("")
    return "\n".join(L).strip()


# ─────────────────────────────── story packet (inputs.md) ───────────────────────────────

def _plain_items(repo: Path, rv: dict) -> dict:
    """The Explorer's plain versions that are still current for their record text, by key (ms:/fd:/cl: + id)."""
    from .plain import _hash, plain_file, plain_sources
    have = (load_json(plain_file(repo), {}) or {}).get("items") or {}
    out = {}
    for key, _, src, _ in plain_sources(rv):
        it = have.get(key) or {}
        if it.get("src") == _hash(src) and isinstance(it.get("plain"), dict):
            out[key] = it["plain"]
    return out


def _one(text, chars: int = 400) -> str:
    return clip_words(" ".join(str(text or "").split()), chars)


def _changes_since(rv: dict, since: float) -> tuple:
    """Claims new since `since`, and claims whose status changed since then: ({id}, [(id, from, to, why)])."""
    new, shifts = set(), []
    if not since:
        return new, shifts
    for cid, c in (rv.get("claims") or {}).items():
        hist = c.get("history") or []
        if hist and (hist[0].get("t") or 0) > since:
            new.add(cid)
        for i, h in enumerate(hist):
            if (h.get("t") or 0) <= since:
                continue
            before = hist[i - 1].get("status") if i else "new"
            if before != h.get("status") and i:
                shifts.append((cid, before, h.get("status") or "", h.get("why") or ""))
    return new, shifts


def _latest_checkpoint(repo: Path) -> str:
    cps = [e for e in jsonl_dicts(Paths(repo).feed) if e.get("kind") == "checkpoint"]
    return f"c{int(cps[-1].get('id') or 0):02d}" if cps else ""


def _brief(repo: Path) -> tuple:
    """(label, big picture, coming next) from the Project Brief, or ('', '', '')."""
    from .briefing import validated
    brief, assessment, _, stale, _ = validated(repo)
    b = brief or {}
    text = str(b.get("text") or "")
    if not text.strip():
        return "", "", ""
    cp = str(b.get("checkpoint") or "")
    when = time.strftime("%b %d, %H:%M", time.localtime(b.get("t") or 0)) if b.get("t") else ""
    label = ", ".join(x for x in (f"after checkpoint {cp}" if cp else "", when) if x)
    next_step = ""
    if assessment:
        next_step = "Independent recommendation, not an adopted instruction: " + assessment["text"]
    elif not stale:
        next_step = heading_body(text, "Next steps & decisions") or heading_body(text, "Coming next")
    return label, heading_body(text, "Big picture"), next_step


def build_inputs(repo: Path, since: float = 0.0) -> Path:
    """Write inputs.md for the next slides update (`since`: when the deck's last version was made, 0 for none).
    Returns its path, or None if it couldn't be built (the update then goes on without it)."""
    try:
        return _build(Path(repo), since)
    except Exception as e:  # never let the packet stop a slides update
        cfg.log.warning("slides: couldn't build inputs.md (%s: %s); the reporter goes on without it",
                        type(e).__name__, e)
        return None


def _build(repo: Path, since: float) -> Path:
    from .glossary import glossary_view
    from .record import record_view
    p = Paths(repo)
    rv = record_view(repo)
    if not rv.get("on"):
        return None
    plain = _plain_items(repo, rv)
    claims = rv.get("claims") or {}
    new, shifts = _changes_since(rv, since)
    changed = new | {s[0] for s in shifts}
    n_plain = n_record = 0

    def gist(key: str, record_text: str, field: str = "gist") -> str:
        nonlocal n_plain, n_record
        pl = plain.get(key) or {}
        if str(pl.get(field) or "").strip():
            n_plain += 1
            return _one(pl[field])
        n_record += 1
        return _one(record_text, 600) + " _(record wording; no plain version yet)_"

    L = ["# What to write the slides from", "",
         f"_Sloop builds this file before every slides update (this one: {time.strftime('%Y-%m-%d %H:%M')}). The "
         "plain versions below were written for a reader from outside the field and checked by a second model: "
         "write the slides' words from them. Use the exact wording quoted here, `research/CLAIMS.md`, "
         "`.herdr-loop/results.jsonl` and `changes.md` only to check a number or a detail, never as slide text. "
         "Each claim's exact wording is in `research/CLAIMS.md` under its id; it's quoted here only for claims that "
         "are new or changed since the last deck._", "",
         "## How firmly a slide may state a claim", "",
         "| The claim's status | How a slide may use it |", "|---|---|",
         *[f"| {s} | {u} |" for s, u in STATUS_USE], "",
         "Retracted claims are left out of this file. Mention one only to explain a retraction that changed what the "
         "project believes.", ""]

    from .questions import reviewed
    guide = reviewed(repo, rv) if rv.get("questions") or rv.get("capabilities") else {}
    selected_claims = set()
    if guide:
        L += ["## Research chapters and sources", "When a slide addresses one of these questions, add its exact ID as the "
              "optional question string on that storyline slide. This is navigation only. Keep the same question wording "
              "and capability names when labeling sections. Use the capability order for the story. Questions provide supporting evidence. Check the underlying claims and results "
              "for every comparison and cite their exact IDs. Preserve contrary evidence and the limits of each test.", ""]
        if "research" in guide:
            L.append(guide["research"]["short_answer"])
        for q in rv["questions"]:
            a = guide.get("q:" + q["id"])
            if a and not q.get("earlier"):
                selected_claims.update(q["claims"])
                L.extend(["", "### " + a["title"], "Question ID " + q["id"], a["what_we_know"], a["why_uncertain"],
                          " ".join(q["issues"]), " ".join("claim:" + cid for cid in q["claims"]),
                          " ".join("result:" + rid for rid in list(dict.fromkeys(q.get("key_results", []) + q["experiments"]))[:12])])
    story_txt = read_story(repo).strip()
    if story_txt:
        L += ["## The story contract (slides/story.md)", "",
              "Follow this contract unless a revision was requested. If the human edited it, their wording wins.", "",
              story_txt, ""]

    obj_raw = read_text(objective_file(repo / cfg.RECORD_DIR)).strip()
    obj_body = re.sub(r"(?im)^##\s+Terms\b[\s\S]*$", "", obj_raw).strip()
    L += ["Use the same order, names and running example as Research. Teach the objective, how the pieces "
          "fit together, each current method, then the end-to-end evidence. Present the decisive tests in "
          "chronological order. Treat old milestone IDs as citations only. Never infer verification from a label."]
    from .brief_evidence import comparison_context
    L += [comparison_context(repo, rv),
          "Show matched comparisons, negative results, and the next test. Distinguish diagnostics from success criteria.",
          "", "## Current assignment", section(read_text(p.notebook), "Current assignment"),
          "", "## Working hypotheses", working_hypotheses(p)[0], ""]
    if obj_body:
        L += ["## The scientific objective (from research/OBJECTIVE.md)", "",
              "_Use this for **Slide 1's cover title** (the project's overarching scientific objective) and "
              "**Slide 2's Scientific Objectives summary** — keep Slides 1–2 focused on scientific goals and what "
              "counts as proof, NOT narrow implementation details or experimental results._", "",
              obj_body[:4000], ""]

    live_caps = [c for c in (rv.get("capabilities") or []) if isinstance(c, dict) and c.get("id") and c.get("status") != "dropped"]
    if live_caps:
        L += [f"## Technical capabilities (from research/{cfg.CAPABILITIES_FILE})", "",
              "_Use these canonical capabilities as the exact `pieces` in `storyline.json` (same names, slugs, and order). "
              "For each capability, write **2 consecutive Conceptual System slides**: Slide 1 from its **Idea** (what it "
              "accomplishes and why), and Slide 2 from its **Approach** (how it is or will be implemented algorithmically, "
              "plus its success bar). Return to these exact pieces on Act 3's System Status Board._", "",
              "_Number them as the Research Record tab does: start each of a capability's slide titles (and its "
              "`headline`s in `storyline.json`) with its number, as in `C1 (Idea): ...` and `C1 (Method): ...`, and "
              "label each piece with the same number on the Full System Overview and the System Status Board._", ""]
        for cap in live_caps:
            ms_str = ", ".join(cap.get("milestones") or [])
            meta = "; ".join(x for x in (
                "status: verified" if cap.get("verified") else "status: unverified" if cap.get("status") == "done" else f"status: {cap.get('status') or 'planned'}",
                f"slug: `{cap.get('slug') or cap['id'].lower()}`",
                f"milestones: {ms_str}" if ms_str else "",
            ) if x)
            L.append(f"- **{cap['id']} — {cap.get('name') or cap['id']}** ({meta})")
            if cap.get("idea"):
                L.append(f"  - **Idea:** {_one(cap['idea'], 400)}")
            if cap.get("approach"):
                L.append(f"  - **Approach:** {_one(cap['approach'], 500)}")
            summary = guide.get("part:" + cap["id"]) if guide else None
            if summary:
                L.extend("  - " + summary[k] for k in ("short_answer", "what_we_know", "why_uncertain") if summary.get(k))
            if cap.get("success_bar"):
                L.append(f"  - **Success bar:** {_one(cap['success_bar'], 350)}")
        L.append("")

    L += ["## What changed since the last version of the deck", ""]
    if not since:
        L += ["This is the first version of the deck.", ""]
    elif not changed:
        L += ["No claim is new or changed status since then.", ""]
    else:
        for cid, before, after, why in shifts:
            c = claims.get(cid) or {}
            L.append(f"- **`{cid}`** went from {before} to {after}: {gist('cl:' + cid, c.get('statement', ''))}"
                     + (f" Why: {_one(why, 350)}" if why else ""))
        for cid in sorted(new - {s[0] for s in shifts}):
            c = claims.get(cid) or {}
            L.append(f"- **`{cid}`** is new ({c.get('status') or 'proposed'}): {gist('cl:' + cid, c.get('statement', ''))}")
        L.append("")

    def claim_lines(cid: str, indent: str = "- ") -> list:
        c = claims.get(cid)
        if not c or c.get("status") == "retracted":
            return []
        st = c.get("status") or "proposed"
        pl = plain.get("cl:" + cid) or {}
        out = [f"{indent}Claim `{cid}` ({st}): {gist('cl:' + cid, c.get('statement', ''))}"
               + (f" Why it's {st}: {_one(pl['why'], 350)}" if str(pl.get("why") or "").strip() else "")]
        if cid in changed:   # the rest are in research/CLAIMS.md under their ids
            out.append(f"{' ' * len(indent)}Exact wording: “{_one(c.get('statement', ''), 1500)}”")
        return out

    chosen = parse_story(story_txt)
    selected_claims.update(ref[6:] for ref in chosen["key_sources"] if ref.startswith("claim:"))
    for fid in chosen["key_findings"]:
        selected_claims.update(rv.get("findings", {}).get(fid, {}).get("claims", []))

    def evidence_lines(m):
        return [line for cid in m.get("claims") or []
                if not guide or not selected_claims or cid in selected_claims or cid in changed
                or claims.get(cid, {}).get("status") in ("contested", "refuted")
                for line in claim_lines(cid)] + [""]

    L += ["## What the project has learned", ""]
    project = rv.get("project") or {}
    if project.get("claims"):
        L += ["### Project claims", *evidence_lines(project)]
    # Still supply sources explicitly named in older story contracts.
    for fid in parse_story(read_story(repo))["key_findings"]:
        f = (rv.get("findings") or {}).get(fid)
        if f and not f.get("dropped"):
            L.append(f"Earlier finding `{fid}` ({f.get('status')}): {f.get('statement')} "
                     f"(claims: {', '.join(f.get('claims') or [])})")
    if rv.get("milestones"):
        L += ["## Historical context", "These are older accounts. Their status labels describe past work only.", ""]
    for m in rv.get("milestones") or []:
        mid, pm = m["id"], plain.get("ms:" + m["id"]) or {}
        L.append(f"### {mid}: {m.get('title', '')} (status: {m.get('status') or 'planned'})")
        L.append(f"What it's for: {gist('ms:' + mid, m.get('objective', ''))}")
        if str(pm.get("why") or "").strip():
            L.append(f"Why it matters: {_one(pm['why'])}")
        if str(pm.get("stands") or m.get("stands") or "").strip():
            L.append(f"Where it stands: {gist('ms:' + mid, m.get('stands', ''), 'stands')}")
        crit, checks, pchecks = m.get("done_when") or [], m.get("checks") or [], pm.get("checks") or []
        if crit:
            L.append("Done when:")
            for i, d in enumerate(crit):
                ck = (checks[i] if i < len(checks) else None) or {}
                pc = (pchecks[i] if i < len(pchecks) else None) or {}
                what = pc.get("what") or d
                how = pc.get("how") or ck.get("why") or ""
                mark = f"[{ck['state']}] " if ck.get("state") else ""
                what = _one(what, 300)
                sep = " " if what.endswith((".", "?", "!", "…")) else ": "
                L.append(f"- {mark}{what}" + (f"{sep}{_one(how, 350)}" if how else ""))
        L.extend(evidence_lines(m))

    # Active workstreams in plain outcome terms for Upcoming Work
    active_sg = [sg for sg in (rv.get("subgoals") or {}).values() if isinstance(sg, dict) and sg.get("status") == "active"]
    if active_sg:
        L += ["## Active work right now (in plain outcome terms)", ""]
        for sg in active_sg:
            title = _one(sg.get("title") or sg.get("workstream") or "Active work", 140)
            summ = _one(sg.get("summary") or "", 300)
            ms_tag = f" ({sg['milestone']})" if sg.get("milestone") else ""
            L.append(f"- **{title}**{ms_tag}" + (f": {summ}" if summ else ""))
        L.append("")

    terms = [t for t in (glossary_view(repo).get("terms") or []) if t.get("source") != "core"][:TERMS_MAX]
    if terms:
        L += ["## The project's terms", "",
              "Define a term on the slide where it first appears, or use an everyday phrase that's just as accurate. "
              "In the app, these terms also explain themselves on hover.", ""]
        L += [f"- **{t['term']}**: {_one(t.get('definition', ''), 300)}" for t in terms]
        L.append("")

    label, big, nxt = _brief(repo)
    if big or nxt:
        latest = _latest_checkpoint(repo)
        L += [f"## The big picture (from the Project Brief{', ' + label if label else ''})", ""]
        if latest and f"checkpoint {latest}" not in label:
            L += [f"_The latest checkpoint is {latest}, so this may be out of date. Use the current objective, "
                  "standards and reviewed evidence above for any disputed details._", ""]
        if big:
            L += [strip_markers(big).strip(), ""]
        if nxt:
            L += ["### Coming next", strip_markers(nxt).strip(), ""]

    L += [f"_Plain versions used: {n_plain}; record wording used where none was current: {n_record}._", ""]
    p.slides.mkdir(parents=True, exist_ok=True)
    f = inputs_file(repo)
    f.write_text("\n".join(L))
    return f


def inputs_note(repo: Path, f: Path) -> str:
    """The line a task card or prompt uses to point at inputs.md (relative to the project), or ''."""
    if not f or not Path(f).exists():
        return ""
    try:
        rel = Path(f).relative_to(Path(repo))
    except ValueError:
        rel = Path(f)
    return (f"- `{rel}`: **start here.** The story contract, objective, capabilities and claims in checked plain words, "
            "with each claim's status and how firmly a slide may state it, what changed since the last deck, active "
            "work in outcome terms, the project's terms, and the big picture. Write the slides' words from it.")


def read_inputs(repo: Path) -> str:
    return read_text(inputs_file(repo))


_EVID_NUM_RE = re.compile(r"(?<![A-Za-z0-9_])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(%|×|[kKMB](?![A-Za-z0-9_]))?")
_MULT = {"k": 1e3, "K": 1e3, "M": 1e6, "B": 1e9}


def _parse_numeric_tokens(text: str) -> list:
    """Return list of (float_val, is_pct) parsed from text, expanding percentages and k/M/B units."""
    out = []
    for m in _EVID_NUM_RE.finditer(str(text or "")):
        raw = m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else "")
        try:
            v = float(raw)
        except ValueError:
            continue
        unit = m.group(3) or ""
        if unit in _MULT:
            v *= _MULT[unit]
        is_pct = unit == "%"
        out.append((v, is_pct))
        if is_pct:
            out.append((v / 100.0, False))
        elif 0.0 < v <= 1.0 and m.group(2) and not unit:
            out.append((v * 100.0, True))
    return out


def _num_matches(val: float, is_pct: bool, pool: list) -> bool:
    for pv, ppct in pool:
        if abs(val - pv) <= 1e-6:
            return True
        if is_pct or ppct:
            if abs(val - pv) <= max(0.6, 0.015 * abs(pv)):
                return True
        elif abs(pv) >= 10:
            if abs(val - pv) <= max(0.6, 0.015 * abs(pv)):
                return True
        else:
            if abs(val - pv) <= 0.02:
                return True
    return False


def trace_numbers(slides: list, storyline: dict, rv: dict, results: list = None) -> list:
    """Check whether data numbers on slides appear (within rounding) in the findings/claims/results cited for that
    slide. Returns warning dicts [{n, slide, check: 'untraced', level: 'warn', detail}]."""
    from .slides_lint import find_numbers

    if not slides or not isinstance(rv, dict) or not rv.get("on"):
        return []
    sl_by_id = {}
    sl_by_title = {}
    if isinstance(storyline, dict):
        for s in storyline.get("slides") or []:
            if not isinstance(s, dict):
                continue
            if s.get("id"):
                sl_by_id[str(s["id"]).strip().lower()] = s
            if s.get("headline"):
                sl_by_title[" ".join(str(s["headline"]).split()).lower()] = s
    claims = rv.get("claims") or {}
    findings = rv.get("findings") or {}
    res_map = {str(r.get("id")): r for r in (results or []) if isinstance(r, dict) and r.get("id")}

    warnings = []
    for s in slides:
        if s.get("kind") != "content":
            continue
        sl_e = (sl_by_id.get(s.get("id") or "")
                or sl_by_title.get(" ".join(str(s.get("title") or "").split()).lower()))
        refs = list((sl_e or {}).get("evidence") or [])
        for lnk in s.get("links") or []:
            if lnk.startswith("claim-"):
                cid = lnk[len("claim-"):]
                if f"claim:{cid}" not in refs:
                    refs.append(f"claim:{cid}")
        if not refs:
            continue
        ev_parts = []
        seen_c = set()
        for ref in refs:
            rs = str(ref or "").strip()
            kind, _, ident = rs.partition(":")
            if not ident:
                ident = kind
                kind = "finding" if ident in findings else "claim" if ident in claims else "result" if ident in res_map else ""
            if kind == "finding" and ident in findings:
                f = findings[ident]
                ev_parts.append(str(f.get("statement") or ""))
                ev_parts.append(str(f.get("why") or ""))
                for cid in f.get("claims") or []:
                    seen_c.add(cid)
            elif kind == "claim" and ident in claims:
                seen_c.add(ident)
            elif kind == "result" and ident in res_map:
                r = res_map[ident]
                ev_parts.append(json.dumps(r.get("metrics") or {}))
                ev_parts.append(str(r.get("expected") or ""))
                ev_parts.append(str(r.get("notes") or ""))
        for cid in seen_c:
            c = claims.get(cid)
            if not c:
                continue
            ev_parts.append(str(c.get("statement") or ""))
            for ev in c.get("evidence") or []:
                ev_parts.append(str(ev.get("shows") or ""))
                src = str(ev.get("source") or "")
                if src in res_map:
                    ev_parts.append(json.dumps(res_map[src].get("metrics") or {}))
                    ev_parts.append(str(res_map[src].get("expected") or ""))
        ev_text = "\n".join(ev_parts)
        pool = _parse_numeric_tokens(ev_text)
        if not pool:
            continue
        vis = " ".join([s.get("title") or "", s.get("sub") or "", *(s.get("lines") or [])])
        untraced = []
        for raw_num in find_numbers(vis):
            # Extract individual numeric components from e.g. "17 of 18" or "97%"
            sub_toks = _parse_numeric_tokens(raw_num)
            if not sub_toks:
                continue
            # Check primary token (before percentage/fraction expansion)
            primary_val, primary_pct = sub_toks[0]
            # Ignore plain years (1700-2099) and tiny bare counts (0..5) without %, decimals, multipliers, or ratios
            if (not primary_pct and "." not in raw_num and "/" not in raw_num and "×" not in raw_num
                    and "of" not in raw_num.lower() and not re.search(r"[kKMB]$", raw_num)):
                if (0 <= primary_val <= 5) or (1700 <= primary_val <= 2099):
                    continue
            if not any(_num_matches(v, pct, pool) for v, pct in sub_toks[:2]):
                if raw_num not in untraced:
                    untraced.append(raw_num)
        if untraced:
            ex = ", ".join(untraced[:4]) + (f" (+{len(untraced) - 4} more)" if len(untraced) > 4 else "")
            warnings.append({
                "n": s["n"], "slide": s["title"], "check": "untraced", "level": "warn",
                "detail": f"Number(s) not found in this slide's cited evidence: {ex}.",
            })
    return warnings


# ─────────────────────────────── render fit feedback (Phase 5) ───────────────────────────────
FIT_WARN_BELOW = 0.88   # slides shrinking below 88% font size at 1280×720 are crowded enough to tighten
FIT_MAX_VERSIONS = 10


def fit_file(repo: Path) -> Path:
    return Paths(repo).slides / "fit.json"


def save_fit_report(repo: Path, v: int, slides: list) -> dict:
    """Record browser-measured render fit (`--fit`, `overflow`) per slide for deck version `v`."""
    try:
        ver = int(v)
    except (TypeError, ValueError):
        raise ValueError("version v must be an integer")
    if ver <= 0:
        return {"ok": False, "msg": "version v must be positive"}
    if not isinstance(slides, list):
        raise ValueError("slides must be a list")
    f = fit_file(repo)
    data = load_json(f, {})
    if not isinstance(data, dict):
        data = {}
    versions = data.get("versions") if isinstance(data.get("versions"), dict) else {}
    vkey = str(ver)
    vmap = versions.get(vkey) if isinstance(versions.get(vkey), dict) else {}
    now = time.time()
    for item in slides[:100]:
        if not isinstance(item, dict):
            continue
        try:
            n = int(item.get("n") or 0)
            fit_val = float(item.get("fit") if item.get("fit") is not None else 1.0)
        except (TypeError, ValueError):
            continue
        if n <= 0:
            continue
        fit_val = round(max(0.1, min(1.0, fit_val)), 2)
        vmap[str(n)] = {
            "n": n,
            "id": re.sub(r"[^a-z0-9_-]", "", str(item.get("id") or "").strip().lower())[:64],
            "title": " ".join(str(item.get("title") or "").split())[:160],
            "fit": fit_val,
            "overflow": bool(item.get("overflow")),
            "t": now,
        }
    versions[vkey] = vmap
    # Cap stored versions to the most recent FIT_MAX_VERSIONS
    vnums = sorted((int(k) for k in versions if str(k).isdigit()), reverse=True)[:FIT_MAX_VERSIONS]
    kept = {str(k): versions[str(k)] for k in vnums}
    f.parent.mkdir(parents=True, exist_ok=True)
    save_json(f, {"versions": kept, "latest_v": vnums[0] if vnums else ver})
    return {"ok": True, "v": ver, "count": len(vmap)}


def load_fit_report(repo: Path, v: int = 0) -> dict:
    """Return {slide_n_str: {n, id, title, fit, overflow, t}} for version `v` (or the latest recorded version)."""
    data = load_json(fit_file(repo), {})
    if not isinstance(data, dict):
        return {}
    versions = data.get("versions")
    if not isinstance(versions, dict) or not versions:
        return {}
    if v:
        got = versions.get(str(int(v)))
        return got if isinstance(got, dict) else {}
    vnums = sorted((int(k) for k in versions if str(k).isdigit()), reverse=True)
    if not vnums:
        return {}
    got = versions.get(str(vnums[0]))
    return got if isinstance(got, dict) else {}


def format_fit_feedback(repo: Path, v: int = 0, heading: str = "## Render fit feedback (1280×720)") -> str:
    """Format browser-measured overflow / heavy-shrink slides for the reporter and reviewer, or '' when all fit."""
    rep = load_fit_report(repo, v)
    if not rep:
        return ""
    bad = []
    for item in rep.values():
        if not isinstance(item, dict):
            continue
        ov = bool(item.get("overflow"))
        fit_val = float(item.get("fit") if item.get("fit") is not None else 1.0)
        if ov or fit_val < FIT_WARN_BELOW:
            bad.append((0 if ov else 1, fit_val, int(item.get("n") or 0), item))
    if not bad:
        return ""
    bad.sort(key=lambda x: (x[0], x[1], x[2]))
    L = [heading, "These slides overflowed or had to shrink heavily when rendered at 1280×720; split or trim them:", ""]
    for _, fit_val, n, item in bad[:12]:
        title = item.get("title") or f"Slide {n}"
        sid = f" (`{item['id']}`)" if item.get("id") else ""
        pct = int(round(fit_val * 100))
        if item.get("overflow"):
            L.append(f"- **Slide {n} “{title}”**{sid}: **overflowed** (clipped even at {pct}% text size) — split into two slides or cut content.")
        else:
            L.append(f"- **Slide {n} “{title}”**{sid}: shrank to {pct}% text size — tighten wording or simplify layout.")
    return "\n".join(L)
