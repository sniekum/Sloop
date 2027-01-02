"""Project record (research/): objective, milestones, findings, claims, experiments, and search."""
from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter
from pathlib import Path

from . import config as cfg
from .comparisons import _mark_best_feasible, basis as comparison_basis
from .gitops import batch_commit_subjects, commit_paths, discover_goal_files, is_git
from .summary_util import summary_sentence
from .util import (
    HYPOTHESIS_ID,
    Paths,
    clip_words,
    directive_plain,
    first_line_of,
    heading_body,
    jsonl_dicts,
    load_json,
    read_text,
    section,
    slugify,
    step_gist,
    team_name,
)

MS_HEAD = r"^##\s+(M\d+)\s*[:.\-–—]?\s*(.*?)\s*$"
CAP_HEAD = r"^##\s+(C\d+)\s*[:.\-–—]?\s*(.*?)\s*$"
CORRECTION_RE = re.compile(r"(_correction)?_(addendum|correction|erratum)\d*$", re.I)
OK_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")


def rename_objective(record: Path) -> list:
    """GOALS.md (the old name) becomes OBJECTIVE.md, with its title. Returns the paths changed, from the repo root."""
    old, new = record / cfg.OLD_OBJECTIVE_FILE, record / cfg.OBJECTIVE_FILE
    if not old.exists() or new.exists():
        return []
    new.write_text(re.sub(r"\A(\s*)#[ \t]+Goals\b[^\n]*", r"\1# Scientific objective", read_text(old), count=1))
    old.unlink()
    return [f"{cfg.RECORD_DIR}/{cfg.OLD_OBJECTIVE_FILE}", f"{cfg.RECORD_DIR}/{cfg.OBJECTIVE_FILE}"]


def parse_milestones(text: str) -> list:
    """One dict per `## M<n>: <title>` section of MILESTONES.md: id, title, status, objective, done_when, depends_on,
    source, stands (where it stands), notes (other lines)."""
    out, cur, field = [], None, None
    for line in text.splitlines():
        m = re.match(MS_HEAD, line, re.I)
        if m:
            cur = {"id": m.group(1).upper(), "title": m.group(2).strip(), "status": "", "kind": "", "objective": "",
                   "done_when": [], "depends_on": "", "source": "", "stands": "", "notes": []}
            out.append(cur)
            field = None
            continue
        if re.match(r"^#{1,2}\s", line):
            cur = None
            continue
        if cur is None:
            continue
        f = re.match(r"^\s*[-*]\s*(Status|Kind|Objective|Done when|Depends on|Source|Where it stands)\s*:\s*(.*)$", line,
                     re.I)
        sub = re.match(r"^\s{2,}[-*]\s+(.*)$", line)
        if f:
            field, val = f.group(1).lower().replace(" ", "_").replace("where_it_stands", "stands"), f.group(2).strip()
            if field == "done_when":
                cur["done_when"] += [val] if val else []
            elif field == "status":
                cur["status"] = (re.findall(r"[a-z]+", val.lower()) or [""])[0]
            else:
                cur[field] = val
        elif sub and field == "done_when":
            cur["done_when"].append(sub.group(1).strip())
        elif line.strip():
            field = None
            cur["notes"].append(line.strip())
    return out


def has_record(repo: Path) -> bool:
    """An objective activates the record. Older projects may only have goals or milestones."""
    d = repo / cfg.RECORD_DIR
    return any((d / name).is_file() for name in (cfg.OBJECTIVE_FILE, cfg.OLD_OBJECTIVE_FILE, "MILESTONES.md"))


def has_record_files(repo):
    d = repo / cfg.RECORD_DIR
    return d.is_symlink() or (d.exists() and (not d.is_dir() or any(d.iterdir())))


def milestones_problem(text: str, *, required=False):
    """Why a MILESTONES.md text is unusable, or None."""
    ms = parse_milestones(text)
    if not ms:
        if not required and (not text.strip() or re.fullmatch(r"#\s+(?:Research\s+)?Milestones", text.strip(), re.I)):
            return None
        return "it has no `## M<n>: <title>` sections"
    ids = [m["id"] for m in ms]
    untitled = [m["id"] for m in ms if not m["title"]]
    if untitled:
        return "missing a milestone title for " + ", ".join(untitled)
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        return "these milestone ids appear twice: " + ", ".join(dup)
    bad = [m["id"] for m in ms if m["status"] and m["status"] not in cfg.MILESTONE_STATUSES]
    if bad:
        return (f"{', '.join(bad)} {'has' if len(bad) == 1 else 'have'} an unknown status (use one of "
                f"{', '.join(cfg.MILESTONE_STATUSES)})")
    return None


def set_milestone_field(text: str, mid: str, name: str, value: str) -> str:
    """MILESTONES.md with one field line of one milestone (`- Status:`, `- Where it stands:`) changed or added;
    everything else is kept as it is. A new Status line goes first, a new Where-it-stands line last."""
    lines = text.splitlines()
    start = next((i for i, l in enumerate(lines)
                  if re.match(MS_HEAD, l, re.I) and re.match(MS_HEAD, l, re.I).group(1).upper() == mid), None)
    if start is None:
        raise ValueError(f"there's no milestone {mid} in {cfg.RECORD_DIR}/MILESTONES.md")
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^#{1,2}\s", lines[i])), len(lines))
    value = " ".join(value.split())
    for i in range(start + 1, end):
        if re.match(rf"^\s*[-*]\s*{name}\s*:", lines[i], re.I):
            lines[i] = re.sub(rf"({name}\s*:).*$", lambda m: m.group(1) + " " + value, lines[i], flags=re.I)
            break
    else:
        at = start + 1
        if name != "Status":  # after the milestone's last line
            at = end
            while at > start + 1 and not lines[at - 1].strip():
                at -= 1
        lines.insert(at, f"- {name}: {value}")
    return "\n".join(lines) + "\n"


def set_milestone_status(text: str, mid: str, status: str) -> str:
    return set_milestone_field(text, mid, "Status", status)


def milestones_parts(text: str) -> dict:
    """MILESTONES.md for the app's editor: the text before the first milestone, the milestones, and any problem."""
    m = re.search(MS_HEAD, text, re.I | re.M)
    return {"preamble": (text[:m.start()] if m else text).strip(), "milestones": parse_milestones(text),
            "problem": milestones_problem(text)}


def parse_capabilities(text: str) -> list:
    """One dict per `## C<n>: <name>` section of CAPABILITIES.md: id, slug, name, status, idea, approach,
    success_bar, milestones (list of M<n>), milestones_raw, source, notes."""
    out, cur, seen_slugs = [], None, set()
    for line in str(text or "").splitlines():
        m = re.match(CAP_HEAD, line, re.I)
        if m:
            cid = m.group(1).upper()
            name = m.group(2).strip()
            base_slug = slugify(name) if name else cid.lower()
            if not base_slug or base_slug == "work" and name.lower() != "work":
                base_slug = cid.lower()
            slug = base_slug
            n = 2
            while slug in seen_slugs:
                slug = f"{base_slug}-{n}"
                n += 1
            seen_slugs.add(slug)
            cur = {
                "id": cid, "slug": slug, "name": name, "status": "",
                "idea": "", "approach": "", "success_bar": "",
                "milestones": [], "milestones_raw": "", "source": "", "notes": [],
            }
            out.append(cur)
            continue
        if re.match(r"^#{1,2}\s", line):
            cur = None
            continue
        if cur is None:
            continue
        f = re.match(
            r"^\s*[-*]\s*(Status|Idea|Role|Concept|Approach|Method|Implementation|Success bar|Pass bar|Criteria|"
            r"Milestones?|Source)\s*:\s*(.*)$",
            line, re.I,
        )
        if f:
            raw_k = f.group(1).lower().strip()
            val = f.group(2).strip()
            if raw_k == "status":
                st = (re.findall(r"[a-z]+", val.lower()) or [""])[0]
                cur["status"] = "partial" if st == "active" else st
            elif raw_k in ("idea", "role", "concept"):
                cur["idea"] = val
            elif raw_k in ("approach", "method", "implementation"):
                cur["approach"] = val
            elif raw_k in ("success bar", "pass bar", "criteria"):
                cur["success_bar"] = val
            elif raw_k in ("milestone", "milestones"):
                cur["milestones_raw"] = val
                cur["milestones"] = list(dict.fromkeys(x.upper() for x in re.findall(r"\bM\d+\b", val, re.I)))
            elif raw_k == "source":
                cur["source"] = val
        elif line.strip():
            cur["notes"].append(line.strip())
    return out


def capabilities_problem(text: str):
    """Why a CAPABILITIES.md text is unusable, or None (empty text is valid — capabilities are optional)."""
    if not str(text or "").strip():
        return None
    caps = parse_capabilities(text)
    if not caps:
        return "it has no `## C<n>: <name>` sections"
    ids = [c["id"] for c in caps]
    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        return "these capability ids appear twice: " + ", ".join(dup)
    bad = [c["id"] for c in caps if c["status"] and c["status"] not in cfg.CAPABILITY_STATUSES]
    if bad:
        return (f"{', '.join(bad)} {'has' if len(bad) == 1 else 'have'} an unknown status (use one of "
                f"{', '.join(cfg.CAPABILITY_STATUSES)})")
    return None


def set_capability_field(text: str, cid: str, name: str, value: str) -> str:
    """CAPABILITIES.md with one field line of one capability (`- Status:`, `- Approach:`) changed or added;
    everything else is kept as it is."""
    lines = text.splitlines()
    cid_u = cid.upper()
    start = next((i for i, l in enumerate(lines)
                  if re.match(CAP_HEAD, l, re.I) and re.match(CAP_HEAD, l, re.I).group(1).upper() == cid_u), None)
    if start is None:
        raise ValueError(f"there's no capability {cid_u} in {cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}")
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^#{1,2}\s", lines[i])), len(lines))
    value = " ".join(value.split())
    pat_name = r"(?:Approach|Method|Implementation)" if name.lower() == "approach" else re.escape(name)
    for i in range(start + 1, end):
        if re.match(rf"^\s*[-*]\s*{pat_name}\s*:", lines[i], re.I):
            lines[i] = re.sub(rf"({pat_name}\s*:).*$", lambda m: f"{name}: {value}", lines[i], flags=re.I)
            break
    else:
        at = start + 1
        if name.lower() != "status":
            at = end
            while at > start + 1 and not lines[at - 1].strip():
                at -= 1
        lines.insert(at, f"- {name}: {value}")
    return "\n".join(lines) + "\n"


def set_capability_status(text: str, cid: str, status: str) -> str:
    return set_capability_field(text, cid, "Status", status)


def capabilities_parts(text: str) -> dict:
    """CAPABILITIES.md for the app's editor: preamble, capabilities list, and any problem."""
    m = re.search(CAP_HEAD, str(text or ""), re.I | re.M)
    return {"preamble": (text[:m.start()] if m else str(text or "")).strip(),
            "capabilities": parse_capabilities(text),
            "problem": capabilities_problem(text)}


def capabilities_diff(old_text: str, new_text: str) -> list:
    """Differences between two CAPABILITIES.md texts -> [{id, name, change, fields}]."""
    old = {c["id"]: c for c in parse_capabilities(old_text)}
    new = {c["id"]: c for c in parse_capabilities(new_text)}
    out = []
    for cid, c in new.items():
        if cid not in old:
            out.append({"id": cid, "name": c["name"], "change": "added", "fields": []})
        else:
            flds = [k for k in ("name", "status", "idea", "approach", "success_bar", "milestones_raw")
                    if old[cid].get(k) != c.get(k)]
            if flds:
                out.append({"id": cid, "name": c["name"], "change": "changed", "fields": flds})
    for cid, c in old.items():
        if cid not in new:
            out.append({"id": cid, "name": c["name"], "change": "removed", "fields": []})
    return out


def reserved_milestones(p: Paths, current: set) -> set:
    """Historical references and explicit removals must never attach to a new milestone."""
    used = set(load_json(p.progress, {}))
    for path in (p.decisions, p.claims, p.findings, p.results, p.feed, p.hypotheses):
        for row in jsonl_dicts(path):
            used.add(str(row.get("milestone") or row.get("scope") or ""))
            if row.get("kind") == "milestones_changed":
                used.update(row.get("removed", []))
    return {x for x in used - current if isinstance(x, str) and re.fullmatch(r"M\d+", x)}


def milestone_edit_problem(p: Paths, old: str, new: str, *, required=False):
    problem = milestones_problem(new, required=required)
    if problem:
        return problem
    current = {m["id"] for m in parse_milestones(old)}
    added = {m["id"] for m in parse_milestones(new)} - current
    reused = added & reserved_milestones(p, current) if added else set()
    if reused:
        return f"{', '.join(sorted(reused))} already used in this project's history. Choose a fresh milestone ID."


def removed_milestones(old, new):
    return sorted({m["id"] for m in parse_milestones(old)} - {m["id"] for m in parse_milestones(new)})


def write_record(repo: Path, objective: str, milestones: str, msg: str, capabilities=None, why="") -> dict:
    """The scientific objective, optional technical capabilities, and milestones from the app, with no loop running:
    written to research/ and committed (those files only). With a loop running, they go through Loop.record_edit
    instead, so research/ changes only at checkpoints."""
    if not objective.strip():
        raise ValueError("Enter a scientific objective.")
    p = Paths(repo)
    old = read_text(p.milestones)
    prob = milestone_edit_problem(p, old, milestones)
    if prob:
        raise ValueError(f"the milestones can't be used: {prob}")
    if capabilities is not None and str(capabilities).strip():
        cprob = capabilities_problem(str(capabilities))
        if cprob:
            raise ValueError(f"the capabilities can't be used: {cprob}")
    d = repo / cfg.RECORD_DIR
    d.mkdir(exist_ok=True)
    changed = rename_objective(d)
    previous = read_text(p.objective)
    if not parse_milestones(milestones):
        if p.milestones.exists() and old.strip() != milestones.strip():
            p.milestones.unlink()
            changed.append(str(p.milestones.relative_to(repo)))
        milestones = ""
    for name, text in ((cfg.OBJECTIVE_FILE, objective), ("MILESTONES.md", milestones)):
        text = text.strip() + "\n" if text.strip() else ""
        if text and read_text(d / name) != text:
            (d / name).write_text(text)
            if f"{cfg.RECORD_DIR}/{name}" not in changed:
                changed.append(f"{cfg.RECORD_DIR}/{name}")
    if capabilities is not None:
        cap_path = d / cfg.CAPABILITIES_FILE
        cap_txt = str(capabilities).strip() + "\n" if str(capabilities).strip() else ""
        if cap_txt:
            if read_text(cap_path) != cap_txt:
                cap_path.write_text(cap_txt)
                if f"{cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}" not in changed:
                    changed.append(f"{cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}")
        elif cap_path.exists():
            cap_path.unlink()
            if f"{cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}" not in changed:
                changed.append(f"{cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}")
    note = ""
    events = []
    if previous and previous != read_text(p.objective):
        events.append(dict(kind="goals_changed", previous=previous))
    if removed := removed_milestones(old, milestones):
        events.append(dict(kind="milestones_changed", removed=removed))
    if events:
        with p.decisions.open("a") as f:
            for event in events:
                f.write(json.dumps(dict(event, by="human", t=time.time(), why=why)) + "\n")
        changed.append(str(p.decisions.relative_to(repo)))
    if changed and is_git(repo):
        try:
            commit_paths(repo, changed, msg)
            note = "committed"
        except RuntimeError as e:
            note = "not committed: " + " ".join(str(e).split())[:200]
    return {"changed": changed, "commit": note}


RESEARCH_MODES = ("exploration", "confirmation")


DIRECTIVE_KINDS = ("scout", "test", "build")


def _directive_field(body, name, choices, default=""):
    """Read one workstream field, ignoring examples inside code fences."""
    lines = body.splitlines()
    headings, fence = [], ""
    for i, line in enumerate(lines):
        if fence:
            if line.strip().startswith(fence):
                fence = ""
            continue
        code = re.match(r"^\s*(`{3,}|~{3,})", line)
        if code:
            fence = code[1]
        elif re.match(rf"^###\s+{name}\b", line, re.I):
            headings.append(i)
    if not headings:
        return default, body
    if len(headings) != 1:
        raise ValueError(f"give each workstream only one ### {name}")
    start = end = headings[0]
    field = re.fullmatch(rf"###\s+{name}\s*(?::\s*(.+))?", lines[start].strip(), re.I)
    value = field and field[1]
    if field and value is None:
        end = next((i for i in range(start + 1, len(lines)) if lines[i].strip()), len(lines))
        value = lines[end] if end < len(lines) else ""
    mode = (value or "").strip().lower()
    following = next((s.strip().lower() for s in lines[end + 1:] if s.strip()), "")
    if following in choices:
        raise ValueError(f"give each workstream only one {name} value")
    if mode not in choices:
        raise ValueError(f"### {name} must be " + " or ".join(choices))
    lines[start:end + 1] = [f"### {name}", mode]
    return mode, "\n".join(lines)


def directive_mode(body: str) -> tuple:
    mode, body = _directive_field(body, "Mode", RESEARCH_MODES)
    return (mode, body) if mode else ("exploration", "### Mode\nexploration\n" + body)


def directive_kind(body: str, mode: str = "exploration") -> tuple:
    kind, body = _directive_field(body, "Kind", DIRECTIVE_KINDS)
    if mode == "confirmation":
        if kind and kind != "test":
            raise ValueError("confirmation mode requires ### Kind: test")
        if not kind:
            return "test", "### Kind\ntest\n" + body
    return kind, body


def plan_capability_split(body: str, known=None) -> tuple:
    """Parse ### Capabilities into (primary_ids, uses_ids). Supports 'C1, C2', 'C4 (uses C2, C3)', or 'C4\\nUses: C2, C3'."""
    headers = list(re.finditer(r"(?im)^###\s*Capabilities\b[ \t]*:?[ \t]*", body))
    if not headers:
        return [], []
    if len(headers) > 1:
        raise ValueError("use one ### Capabilities section per workstream")
    text = re.split(r"(?m)^#{1,3}\s", body[headers[0].end():], maxsplit=1)[0].strip()
    if not text:
        raise ValueError("list only existing active IDs under ### Capabilities (C1, C2), or omit it")
    primary_raw, uses_raw = [], []
    # Split optional '(uses ...)' inline or 'Uses: ...' line(s)
    m_inline = re.search(r"\(\s*uses\s*:?\s*([^)]*)\)", text, re.I)
    if m_inline:
        uses_raw.append(m_inline.group(1))
        text = (text[:m_inline.start()] + " " + text[m_inline.end():]).strip()
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        m_uses = re.match(r"(?i)^uses\s*:\s*(.*)$", s)
        m_prim = re.match(r"(?i)^primary\s*:\s*(.*)$", s)
        if m_uses:
            uses_raw.append(m_uses.group(1))
        elif m_prim:
            primary_raw.append(m_prim.group(1))
        else:
            # Handle inline 'Primary: C4; Uses: C2, C3' or 'C4; Uses: C2, C3'
            if re.search(r"(?i);\s*uses\s*:", s):
                p_part, u_part = re.split(r"(?i);\s*uses\s*:", s, maxsplit=1)
                primary_raw.append(re.sub(r"(?i)^primary\s*:\s*", "", p_part))
                uses_raw.append(u_part)
            else:
                primary_raw.append(s)

    def _parse_ids(chunks):
        toks = [i.upper() for ch in chunks for i in re.split(r"[\s,;]+", ch.strip()) if i]
        if any(not re.fullmatch(r"C[0-9]+", i) or (known is not None and i not in known) for i in toks):
            raise ValueError("list only existing active IDs under ### Capabilities (C1, C2), or omit it")
        return list(dict.fromkeys(toks))

    primary = _parse_ids(primary_raw)
    uses = [i for i in _parse_ids(uses_raw) if i not in primary]
    if not primary:
        raise ValueError("list only existing active IDs under ### Capabilities (C1, C2), or omit it")
    return primary, uses


def plan_capabilities(body: str, known=None) -> list:
    """Optional primary relevance hints for a single assignment. Never evidence of success."""
    return plan_capability_split(body, known)[0]


def directive_fields(body: str) -> tuple:
    plan_capabilities(body)
    mode, body = directive_mode(body)
    kind, body = directive_kind(body, mode)
    return mode, kind, body


def directive_changes(launch: str, proposed: str) -> list:
    """Compare the workstream itself, including custom fields. Ignore Sloop's changing envelope."""
    def fields(text):
        text = re.split(r"(?mi)^##\s+Other workstreams running in parallel\s*$", text, maxsplit=1)[0]
        text = re.sub(r"^# Directive [^\n]+\n(?:_(?:From the planner's plan |Local replan )[^\n]*_\n)?", "", text)
        _, _, body = directive_fields(text)
        values = {}
        field = "instructions"
        for line in body.splitlines():
            m = re.match(r"^###\s+(.+?)\s*:?\s*$", line)
            if m:
                field = " ".join(m[1].lower().split())
                continue
            line = re.sub(r"(?<!\w)\*\*(.+?)\*\*(?!\w)", r"\1", line)
            words = re.sub(r"^\s*[-*]\s+", "", line).split()
            if words:
                values.setdefault(field, []).extend(words)
        return values
    a, b = fields(launch), fields(proposed)
    return sorted(key for key in a.keys() | b.keys() if a.get(key) != b.get(key))


def plan_kind(body: str, mode: str = "") -> str:
    return directive_kind(body, mode or directive_mode(body)[0])[0]


def step_directive_kind(t) -> str:
    kind = t.get("step_directive_kind") if t.get("step") else t.get("directive_kind")
    return kind if kind in DIRECTIVE_KINDS else "unknown"


def step_mode(t):
    """A job keeps its launch mode through collection, review and resume."""
    return t.get("step_mode") if t.get("step") and t.get("step_mode") else t.get("mode", "exploration")


def plan_mode(body: str) -> str:
    """Mode of a PLAN workstream or DIRECTIVE. Missing means exploration."""
    return directive_mode(body)[0]


def plan_milestone(body: str):
    """The milestone id (M<n>) a plan workstream names in its `### Milestone` section, or None."""
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^#+\s*Milestone\b", line, re.I):
            for cand in [line] + [l for l in lines[i + 1:i + 4] if l.strip()][:1]:
                m = re.search(r"\bM\d+\b", cand, re.I)
                if m:
                    return m.group(0).upper()
            return None
    return None


_HYP_ID_RE = re.compile(HYPOTHESIS_ID, re.I)
_NOTE_HYPOTHESIS = re.compile(rf"^\s*[-*|>`\s]*({HYPOTHESIS_ID})(?![\w-])", re.I)


def norm_hypothesis_id(raw) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if _HYP_ID_RE.fullmatch(s):
        return "H" + s[1:]
    return s


_HYP_STMT_MAX = 260
_HYP_TASK_PLAN_RE = re.compile(
    r"^(?:"
    r"(?:test|check|see|verify|determine|investigate|explore|find\s+out)\s+(?:whether|if)\b"
    r"|(?:run|implement|build|add|create|refactor|measure|evaluate|benchmark|sweep|profile)\s+(?:a|an|the|our|\d+)\b"
    r"|(?:next\s+(?:step|turn)|we\s+will|team\s+\w+\s+will|plan\s+to|going\s+to)\b"
    r")",
    re.I,
)
_HYP_UNFALSIFIABLE_RE = re.compile(
    r"(?:—|--|\s-\s)\s*or\s+(?:identif(?:y|ies)|determines?|measures?|reveals?|shows?|finds?)\b",
    re.I,
)


def _validate_record_change(c: dict):
    """Validate ids, status values and check states on a parsed record change dict; returns error string or None."""
    key = c["key"]
    if "claim" in c and not OK_ID_RE.fullmatch(c["claim"]) or any(not OK_ID_RE.fullmatch(x) for x in c.get("claims", [])):
        return "a claim id is short, lowercase, with dashes instead of spaces"
    if "finding" in c and not OK_ID_RE.fullmatch(c["finding"]):
        return "a finding id is short, lowercase, with dashes instead of spaces"
    if key in ("CLAIM_NEW", "FINDING_SET") and c["milestone"] == "PROJECT":
        c["milestone"] = ""
    elif "milestone" in c and not re.fullmatch(r"M\d+", c["milestone"]):
        return "a milestone is named by its id, like M2"
    if "capability" in c and not re.fullmatch(r"C\d+", c["capability"]):
        return "a capability is named by its id, like C1"
    if "hypothesis" in c and not _HYP_ID_RE.fullmatch(c["hypothesis"]):
        return "use a hypothesis ID such as H1, H2a or H-CA2n"
    if key == "CLAIM_STATUS" and c["status"] not in cfg.CLAIM_STATUSES:
        return f"a claim's status is one of {', '.join(cfg.CLAIM_STATUSES)}"
    if key == "MILESTONE_STATUS" and c["status"] not in cfg.MILESTONE_STATUSES:
        return f"a milestone's status is one of {', '.join(cfg.MILESTONE_STATUSES)}"
    if key == "CAPABILITY_STATUS" and c["status"] not in cfg.CAPABILITY_STATUSES:
        return f"a capability's status is one of {', '.join(cfg.CAPABILITY_STATUSES)}"
    if key == "HYPOTHESIS_STATUS" and c["status"] not in cfg.HYPOTHESIS_STATUSES:
        return f"a hypothesis status is one of {', '.join(cfg.HYPOTHESIS_STATUSES)}"
    if key == "HYPOTHESIS_SET" and c.get("status") and c["status"] not in cfg.HYPOTHESIS_STATUSES:
        return f"a hypothesis status is one of {', '.join(cfg.HYPOTHESIS_STATUSES)}"
    if key == "HYPOTHESIS_SET":
        stmt = str(c.get("statement") or "").strip()
        if len(stmt) > _HYP_STMT_MAX:
            return (f"statement is too long ({len(stmt)} chars; max {_HYP_STMT_MAX}): keep it to 1–2 concise sentences "
                    "stating the core falsifiable claim and move implementation/harness details into next_test")
        if _HYP_TASK_PLAN_RE.search(stmt):
            return ("statement reads like a task or next-turn action plan, not a falsifiable claim; "
                    "state what you expect to be true about the system/mechanism in statement and put the experiment in next_test")
        if _HYP_UNFALSIFIABLE_RE.search(stmt):
            return ("remove the unfalsifiable '—or identifies/determines…' escape clause so the claim can actually be falsified")
    if key == "MILESTONE_CHECK" and not str(c["n"]).isdigit():
        return "name the criterion by its number in the milestone's \"Done when\" list, from 1"
    if key == "MILESTONE_CHECK" and c["state"] not in cfg.CHECK_STATES:
        return f"a criterion's progress is one of {', '.join(cfg.CHECK_STATES)}"
    return None


def _record_obj_to_change(obj: dict):
    """Convert one JSON record object inside a fenced ```record / ```json block into a normalized change dict."""
    if not isinstance(obj, dict):
        return None, (str(obj)[:120], "each JSON record entry must be an object")
    raw_do = str(obj.get("do") or obj.get("key") or obj.get("type") or "").strip().upper()
    if raw_do not in cfg.RECORD_KEYS:
        return None, (json.dumps(obj)[:140], f"unknown record action '{raw_do}' (expected one of {', '.join(cfg.RECORD_KEYS)})")
    key = raw_do
    c = {"key": key, "do": key.lower()}
    s = lambda *ks: next((str(obj[k]).strip() for k in ks if obj.get(k) not in (None, "")), "")
    if key == "STANDARD_MET":
        fields = {k: s(k) for k in ("owner", "criterion", "claim", "result", "why")}
        if not all(fields.values()):
            return None, (json.dumps(obj)[:140], "STANDARD_MET requires owner, criterion, claim, result and why")
        c.update(fields, line="STANDARD_MET: " + ": ".join(fields.values()))
    elif key == "CLAIM_NEW":
        ms, cid, txt = s("milestone").upper() or "PROJECT", s("claim", "id").lower(), s("text", "statement")
        if not (cid and txt):
            return None, (json.dumps(obj)[:140], "CLAIM_NEW requires claim and text")
        c.update(milestone=ms, claim=cid, text=txt, line=f"CLAIM_NEW: {ms}: {cid}: {txt}")
    elif key == "CLAIM_EVIDENCE":
        cid, ref, shows = s("claim", "id").lower(), s("ref", "source"), s("shows", "text")
        if not (cid and ref and shows):
            return None, (json.dumps(obj)[:140], "CLAIM_EVIDENCE requires claim, ref, and shows")
        c.update(claim=cid, ref=ref, shows=shows, line=f"CLAIM_EVIDENCE: {cid}: {ref}: {shows}")
    elif key == "CLAIM_STATUS":
        cid, st, why = s("claim", "id").lower(), s("status").lower(), s("why", "reason")
        if not (cid and st and why):
            return None, (json.dumps(obj)[:140], "CLAIM_STATUS requires claim, status, and why")
        c.update(claim=cid, status=st, why=why, line=f"CLAIM_STATUS: {cid}: {st}: {why}")
        for field in ("replication_ids", "external_registration_ids"):
            if field not in obj:
                continue
            ids = obj[field]
            if (st != "supported" or not isinstance(ids, list) or not ids
                    or not all(isinstance(x, str) and x.strip() for x in ids)
                    or (field == "replication_ids" and (len(ids) != 2 or len(set(ids)) != 2))):
                return None, (c["line"], f"invalid {field} on supported review")
            c[field] = ids
    elif key == "MILESTONE_NOTE":
        ms, txt = s("milestone").upper(), s("text", "note")
        if not (ms and txt):
            return None, (json.dumps(obj)[:140], "MILESTONE_NOTE requires milestone and text")
        c.update(milestone=ms, text=txt, line=f"MILESTONE_NOTE: {ms}: {txt}")
    elif key == "MILESTONE_CHECK":
        ms, n, st, why = s("milestone").upper(), s("n", "criterion"), s("state", "status").lower(), s("why", "reason")
        if not (ms and n and st and why):
            return None, (json.dumps(obj)[:140], "MILESTONE_CHECK requires milestone, n, state, and why")
        c.update(milestone=ms, n=n, state=st, why=why, line=f"MILESTONE_CHECK: {ms}: {n}: {st}: {why}")
    elif key == "FINDING_SET":
        ms, fid, txt = s("milestone").upper() or "PROJECT", s("finding", "id").lower(), s("text", "statement")
        if not (fid and txt):
            return None, (json.dumps(obj)[:140], "FINDING_SET requires finding and text")
        c.update(milestone=ms, finding=fid, text=txt, line=f"FINDING_SET: {ms}: {fid}: {txt}")
    elif key == "FINDING_WHY":
        fid, txt = s("finding", "id").lower(), s("text", "why")
        if not (fid and txt):
            return None, (json.dumps(obj)[:140], "FINDING_WHY requires finding and text")
        c.update(finding=fid, text=txt, line=f"FINDING_WHY: {fid}: {txt}")
    elif key == "FINDING_CLAIMS":
        fid = s("finding", "id").lower()
        raw_cl = obj.get("claims")
        if isinstance(raw_cl, list):
            cl = list(dict.fromkeys(str(x).strip().lower() for x in raw_cl if str(x).strip()))
        else:
            cl = list(dict.fromkeys(x.lower() for x in re.split(r"[,;\s]+", str(raw_cl or "")) if x))
        if not (fid and cl):
            return None, (json.dumps(obj)[:140], "FINDING_CLAIMS requires finding and claims")
        c.update(finding=fid, claims=cl, line=f"FINDING_CLAIMS: {fid}: {', '.join(cl)}")
    elif key == "FINDING_DROP":
        fid, why = s("finding", "id").lower(), s("why", "reason")
        if not (fid and why):
            return None, (json.dumps(obj)[:140], "FINDING_DROP requires finding and why")
        c.update(finding=fid, why=why, line=f"FINDING_DROP: {fid}: {why}")
    elif key == "CAPABILITY_STATUS":
        cid, st, why = s("capability", "id").upper(), s("status").lower(), s("why", "reason")
        if not (cid and st and why):
            return None, (json.dumps(obj)[:140], "CAPABILITY_STATUS requires capability, status, and why")
        c.update(capability=cid, status="partial" if st == "active" else st, why=why,
                 line=f"CAPABILITY_STATUS: {cid}: {'partial' if st == 'active' else st}: {why}")
    elif key == "CAPABILITY_APPROACH":
        cid, txt = s("capability", "id").upper(), s("text", "approach", "method")
        if not (cid and txt):
            return None, (json.dumps(obj)[:140], "CAPABILITY_APPROACH requires capability and text")
        c.update(capability=cid, text=txt, line=f"CAPABILITY_APPROACH: {cid}: {txt}")
    elif key == "HYPOTHESIS_SET":
        hid = norm_hypothesis_id(s("hypothesis", "id"))
        scope = s("scope", "milestone", "workstream") or "project"
        stmt = s("statement", "text")
        if not (hid and stmt):
            return None, (json.dumps(obj)[:140], "HYPOTHESIS_SET requires id and statement")
        c.update(hypothesis=hid, scope=scope, statement=stmt, next_test=s("next_test", "test"),
                 line=f"HYPOTHESIS_SET: {hid}: {scope}: {stmt}")
        if s("status"):
            c["status"] = s("status").lower()
    elif key == "HYPOTHESIS_STATUS":
        hid = norm_hypothesis_id(s("hypothesis", "id"))
        st = s("status").lower()
        interp = s("interpretation", "why", "reason", "text")
        if not (hid and st and interp):
            return None, (json.dumps(obj)[:140], "HYPOTHESIS_STATUS requires id, status, and interpretation/why")
        raw_ev = obj.get("evidence_ids") if "evidence_ids" in obj else obj.get("evidence")
        if isinstance(raw_ev, list):
            ev_ids = list(dict.fromkeys(str(x).strip() for x in raw_ev if str(x).strip()))
        else:
            ev_ids = list(dict.fromkeys(x.strip() for x in re.split(r"[,;\s]+", str(raw_ev or "")) if x.strip()))
        c.update(hypothesis=hid, status=st, interpretation=interp,
                 prediction=s("prediction"), observation=s("observation"),
                 evidence_ids=ev_ids, next_test=s("next_test", "test"),
                 line=f"HYPOTHESIS_STATUS: {hid}: {st}: {interp}")
    else:  # MILESTONE_STATUS
        ms, st, why = s("milestone").upper(), s("status").lower(), s("why", "reason")
        if not (ms and st and why):
            return None, (json.dumps(obj)[:140], "MILESTONE_STATUS requires milestone, status, and why")
        c.update(milestone=ms, status=st, why=why, line=f"MILESTONE_STATUS: {ms}: {st}: {why}")
    err = _validate_record_change(c)
    if err:
        return None, (c["line"], err)
    return c, None


def parse_record_lines(text: str):
    """Record lines (and optional fenced ```record / ```json blocks inside `## Record`) in an agent's report ->
    (changes, problems). Only the format is checked here; the loop checks who may write them and whether the ids and
    the evidence exist."""
    changes, problems = [], []

    def parse_json_block(block: str) -> None:
        raw = block.strip()
        if not raw:
            return
        objs = None
        try:
            parsed = json.loads(raw)
            objs = parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            # Also support JSONL (one JSON object per line) inside a ```record or ```json block
            objs = []
            for ln in raw.splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    objs.append(json.loads(ln))
                except json.JSONDecodeError as e:
                    problems.append((ln[:140], f"invalid JSON in record block ({e.msg})"))
                    return
        for obj in objs or []:
            ch, err = _record_obj_to_change(obj)
            if err:
                problems.append(err)
            elif ch:
                changes.append(ch)

    def parse_bare_line(raw: str) -> None:
        line = re.sub(r"^[\s>*\-`]+", "", raw).replace("`", "").replace("**", "").strip()
        m = re.match(r"^(" + "|".join(cfg.RECORD_KEYS) + r")\s*:\s*(.*)$", line)
        if not m:
            return
        key, rest = m.group(1), m.group(2)
        n = {"STANDARD_MET": 5, "CLAIM_NEW": 3, "CLAIM_EVIDENCE": 3, "CLAIM_STATUS": 3, "MILESTONE_STATUS": 3, "MILESTONE_NOTE": 2,
             "MILESTONE_CHECK": 4, "FINDING_SET": 3, "FINDING_WHY": 2, "FINDING_CLAIMS": 2, "FINDING_DROP": 2,
             "CAPABILITY_STATUS": 3, "CAPABILITY_APPROACH": 2,
             "HYPOTHESIS_SET": 3, "HYPOTHESIS_STATUS": 3}[key]
        parts = [x.strip() for x in rest.split(":", n - 1)]
        if len(parts) < n or not all(parts):
            problems.append((line, "it doesn't match the format in PROTOCOL.md (every part is required)"))
            return
        c = {"key": key, "line": line, "do": key.lower()}
        if key == "STANDARD_MET":
            c.update(owner=parts[0], criterion=parts[1], claim=parts[2], result=parts[3], why=parts[4])
        elif key == "CLAIM_NEW":
            c.update(milestone=parts[0].upper(), claim=parts[1].lower(), text=parts[2])
        elif key == "CLAIM_EVIDENCE":
            c.update(claim=parts[0].lower(), ref=parts[1], shows=parts[2])
        elif key == "CLAIM_STATUS":
            c.update(claim=parts[0].lower(), status=parts[1].lower(), why=parts[2])
        elif key == "MILESTONE_NOTE":
            c.update(milestone=parts[0].upper(), text=parts[1])
        elif key == "MILESTONE_CHECK":
            c.update(milestone=parts[0].upper(), n=parts[1], state=parts[2].lower(), why=parts[3])
        elif key == "FINDING_SET":
            c.update(milestone=parts[0].upper(), finding=parts[1].lower(), text=parts[2])
        elif key == "FINDING_WHY":
            c.update(finding=parts[0].lower(), text=parts[1])
        elif key == "FINDING_CLAIMS":
            c.update(finding=parts[0].lower(), claims=list(dict.fromkeys(
                x.lower() for x in re.split(r"[,;\s]+", parts[1]) if x)))
        elif key == "FINDING_DROP":
            c.update(finding=parts[0].lower(), why=parts[1])
        elif key == "CAPABILITY_STATUS":
            st = "partial" if parts[1].lower() == "active" else parts[1].lower()
            c.update(capability=parts[0].upper(), status=st, why=parts[2])
        elif key == "CAPABILITY_APPROACH":
            c.update(capability=parts[0].upper(), text=parts[1])
        elif key == "HYPOTHESIS_SET":
            stmt, next_test = parts[2], ""
            nt = re.search(r"(?:;\s*|\|\s*)next(?:\s+test)?\s*[:=]\s*(.+)$", stmt, re.I)
            if nt:
                next_test = nt.group(1).strip()
                stmt = stmt[:nt.start()].strip()
            c.update(hypothesis=norm_hypothesis_id(parts[0]), scope=parts[1], statement=stmt, next_test=next_test)
        elif key == "HYPOTHESIS_STATUS":
            interp, ev_ids, pred, obs, next_test = parts[2], [], "", "", ""
            # Allow optional bracketed/semicolon metadata on plain lines, e.g. "[evidence: e1, e2]"
            em = re.search(r"\[evidence\s*:\s*([^\]]+)\]", interp, re.I)
            if em:
                ev_ids = list(dict.fromkeys(x.strip() for x in re.split(r"[,;\s]+", em.group(1)) if x.strip()))
                interp = (interp[:em.start()] + interp[em.end():]).strip(" ;|")
            c.update(hypothesis=norm_hypothesis_id(parts[0]), status=parts[1].lower(), interpretation=interp,
                     prediction=pred, observation=obs, evidence_ids=ev_ids, next_test=next_test)
        else:
            c.update(milestone=parts[0].upper(), status=parts[1].lower(), why=parts[2])
        err = _validate_record_change(c)
        if err:
            problems.append((line, err))
        else:
            changes.append(c)

    in_fence, fence_lang, fence_buf = False, "", []
    in_record_section = False
    for raw in text.splitlines():
        hm = re.match(r"^##\s+(.*)$", raw)
        if hm and not in_fence:
            in_record_section = hm.group(1).strip().lower().startswith("record")
        fm = re.match(r"^\s*```(\w*)\s*$", raw)
        if fm:
            if not in_fence:
                lang = fm.group(1).lower()
                in_fence, fence_lang, fence_buf = True, lang, []
            else:
                if fence_lang == "record" or (fence_lang == "json" and in_record_section):
                    parse_json_block("\n".join(fence_buf))
                in_fence, fence_lang, fence_buf = False, "", []
            continue
        if in_fence:
            if fence_lang == "record" or (fence_lang == "json" and in_record_section):
                fence_buf.append(raw)
            continue
        parse_bare_line(raw)
    return changes, problems


def finding_status(f: dict, claims: dict) -> str:
    """A finding's status follows from its claims: established when they're all supported, in question when one is
    contested or refuted, emerging while some are only proposed; unsupported with no live claim; or dropped."""
    if f.get("dropped"):
        return "dropped"
    st = {claims[i]["status"] for i in f.get("claims", []) if i in claims and claims[i]["status"] != "retracted"}
    return ("unsupported" if not st else "in_question" if st & {"contested", "refuted"} else
            "established" if st == {"supported"} else "emerging")


def placed_claims(findings) -> set:
    """The ids of the claims under a finding that hasn't been dropped."""
    return {i for f in findings if not f.get("dropped") for i in f.get("claims", [])}


_REG_PATH_RE = re.compile(r"[/\\]|\.[a-z0-9]{1,6}$", re.I)


def result_supersession(rows) -> dict:
    """Resolve explicit `corrects_id` and `_correction` suffix chains into canonical lineage roots and supersession."""
    items = list(rows.values()) if isinstance(rows, dict) else list(rows or [])
    by_id = {str(r["id"]): r for r in items if isinstance(r, dict) and r.get("id") is not None}
    corrects = {}
    superseded_by = {}
    for rid, r in by_id.items():
        cid = str(r.get("corrects_id") or "").strip()
        if cid and cid != rid:
            corrects[rid] = cid
            superseded_by[cid] = rid
        else:
            stripped = CORRECTION_RE.sub("", rid)
            if stripped and stripped != rid:
                corrects[rid] = stripped
                if stripped in by_id:
                    superseded_by[stripped] = rid

    def root(rid: str) -> str:
        cur, seen = str(rid or ""), set()
        while cur in corrects and cur not in seen:
            seen.add(cur)
            cur = corrects[cur]
        return CORRECTION_RE.sub("", cur) or cur

    counts = Counter(str(r["id"]) for r in items if isinstance(r, dict) and r.get("id") is not None)

    def status(rid):
        rid = str(rid)
        row = by_id.get(rid)
        if row is None:
            return "missing"
        if counts[rid] > 1 or row.get("collection_conflict"):
            return "ambiguous"
        if row.get("retracted") or str(row.get("status", "")).lower() in ("retracted", "withdrawn"):
            return "withdrawn"
        return "corrected" if rid in superseded_by else "current"

    return {"corrects": corrects, "superseded_by": superseded_by, "root": root, "status": status}


def result_lineage_head(rid: str, sup: dict) -> str:
    """Follow `superseded_by` links to the latest correction/clarification successor (cycle-safe)."""
    sup_by = (sup or {}).get("superseded_by") or {}
    cur, seen = str(rid or ""), set()
    while cur in sup_by and cur not in seen:
        seen.add(cur)
        cur = str(sup_by[cur])
    return cur


def unsettled_results(claim, sup):
    """Keep originals visible. A correction needs its own attachment and subsequent science review."""
    refs = {str(e["ref"]): e.get("t") for e in claim.get("evidence", [])
            if e.get("kind") == "result" and e.get("ref")}
    history = claim.get("history") or []
    review = history[-1] if history else {}
    issues = {}
    for ref in refs:
        state = sup["status"](ref)
        if state == "current":
            continue
        head = result_lineage_head(ref, sup)
        if (state == "corrected" and refs.get(head) is not None and sup["status"](head) == "current"
                and review.get("status") == "supported" and review.get("role") == "science"
                and review.get("by") and review["by"] != history[0].get("by")
                and refs[head] <= review.get("t", 0)):
            continue
        issues[ref] = state
    return issues


def pending_corrections(issues, sup):
    """Map unresolved original IDs to usable replacements. A broken chain still warrants an alert."""
    pairs = {}
    for rid, state in issues.items():
        if state == "corrected":
            head = result_lineage_head(rid, sup)
            if sup["status"](head) == "current":
                pairs[rid] = head
    return pairs


def claims_provenance(live_claims: list, results: dict, sup: dict = None, dup_ids: set = None) -> dict:
    """Mechanical provenance audit across a set of live (non-retracted) claims:
    mode provenance (confirmation / exploration / mixed / unknown), shared result rows across
    distinct claims (single-observation warning), superseded results, and unlinked claims."""
    dup_ids = dup_ids or set()
    if sup is None:
        sup = result_supersession(results)
    res_to_claims = {}
    missing_result_claims = []
    for c in live_claims:
        cid = str(c.get("id") or "")
        refs = list(dict.fromkeys(
            str(e["ref"]) for e in (c.get("evidence") or []) if e.get("kind") == "result" and e.get("ref")
        ))
        if not refs:
            if cid:
                missing_result_claims.append(cid)
            continue
        for rid in refs:
            res_to_claims.setdefault(rid, []).append(cid)

    modes = set()
    superseded = []
    shared = []
    lineage_heads = {}
    for rid in sorted(res_to_claims):
        r = None if rid in dup_ids else results.get(rid)
        mode = r.get("mode") if isinstance(r, dict) and r.get("mode") in RESEARCH_MODES else "unknown"
        modes.add(mode)
        head = result_lineage_head(rid, sup)
        lineage_heads[rid] = head
        if head != rid:
            superseded.append({"id": rid, "by": head})
        if len(res_to_claims[rid]) >= 2:
            shared.append({"id": rid, "claims": res_to_claims[rid]})

    if not res_to_claims:
        mode_summary = "unknown"
    elif "exploration" in modes and "confirmation" in modes:
        mode_summary = "mixed"
    elif modes == {"confirmation"}:
        mode_summary = "confirmation"
    elif modes == {"exploration"}:
        mode_summary = "exploration"
    else:
        mode_summary = "unknown"

    return {
        "modes": sorted(modes),
        "mode_summary": mode_summary,
        "has_unknown_mode": "unknown" in modes,
        "linked_results": sorted(res_to_claims),
        "shared_results": shared,
        "superseded_results": superseded,
        "missing_result_claims": missing_result_claims,
        "lineage_heads": lineage_heads,
    }


def finding_provenance(f: dict, claims: dict, results: dict, sup: dict = None, dup_ids: set = None) -> dict:
    """Compute mechanical provenance metadata for one finding from its live backing claims."""
    live = [claims[cid] for cid in (f.get("claims") or []) if cid in claims and claims[cid].get("status") != "retracted"]
    return claims_provenance(live, results, sup=sup, dup_ids=dup_ids)


def is_registration_path(reg: str) -> bool:
    s = str(reg or "").strip()
    return bool(s) and (s.startswith(".") or bool(_REG_PATH_RE.search(s)))


def registration_file_hash(repo: Path, reg: str, wd: Path = None) -> tuple:
    """Return `(normalized_rel_path, sha256_hex)` for a regular non-empty registration file inside `wd`/`repo`."""
    raw = str(reg or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^[a-zA-Z]:", raw):
        return "", ""
    parts = [x for x in raw.split("/") if x and x != "."]
    if not parts or any(x in ("..", ".git", cfg.LOOP) for x in parts):
        return "", ""
    norm = "/".join(parts)
    base = (wd or repo).resolve()
    try:
        target = (base / norm).resolve()
        if base not in target.parents or not target.is_file():
            return "", ""
        data = target.read_bytes()
        if not data:
            return "", ""
        return norm, hashlib.sha256(data).hexdigest()
    except (OSError, RuntimeError, ValueError):
        return "", ""


def _tampered_registrations(results, repo: Path = None) -> set:
    """Normalized registration paths whose on-disk hash mismatches any pinned `registration_sha256`."""
    if repo is None:
        return set()
    items = list(results.values()) if isinstance(results, dict) else list(results or [])
    bad = set()
    for r in items:
        if not isinstance(r, dict):
            continue
        reg = str(r.get("registration") or "").strip()
        pinned = str(r.get("registration_sha256") or "").strip()
        if not (reg and pinned and is_registration_path(reg)):
            continue
        norm, cur_sha = registration_file_hash(repo, reg)
        if not cur_sha or cur_sha != pinned:
            bad.add(norm or reg.replace("\\", "/").lstrip("./"))
    return bad


def registration_precedes_test(r):
    # Historical "prospective_launch" meant the end of the launch turn, too late to prove timing.
    return r.get("registration_verified") in ("prospective_dispatch", "prospective_prior_step")


def registration_valid(r: dict, repo: Path = None, wd: Path = None, tampered: set = None) -> bool:
    """Check whether a confirmation row's `registration` passes structural and file/prospective checks."""
    reg = str(r.get("registration") or "").strip()
    if not reg:
        return False
    if (not registration_precedes_test(r) or not is_registration_path(reg)
            or not (repo or wd) or not r.get("registration_sha256")):
        return False
    norm, cur_sha = registration_file_hash(repo or wd, reg, wd=wd)
    return bool(cur_sha and cur_sha == r["registration_sha256"] and norm not in (tampered or ()))


def _preregistered(r, repo=None, tampered=None, external=False):
    if r.get("mode") != "confirmation" or not all(str(r.get(k) or "").strip() for k in ("hypothesis", "expected")):
        return False
    reg = str(r.get("registration") or "").strip()
    if external and reg and not is_registration_path(reg):
        return True
    return registration_valid(r, repo=repo, tampered=tampered)


def reviewed_ids(claim, field):
    """Science explicitly attests to evidence already attached to this claim."""
    hist = claim.get("history") or []
    if len(hist) < 2 or claim.get("status") != "supported":
        return set()
    review = hist[-1]
    if (review.get("role") != "science" or review.get("status") != "supported"
            or not review.get("by") or review["by"] == hist[0].get("by")):
        return set()
    return {e["ref"] for e in claim.get("evidence", []) if e.get("kind") == "result"
            and e.get("ref") in (review.get(field) or []) and e.get("t", float("inf")) <= review.get("t", 0)}


def claim_badges(c: dict, results: dict, repo: Path = None, lineage=None, *, snapshot=None) -> list:
    """Evidence-quality badges:
    - pre-registered: an experiment stated its hypothesis and expected result before running (with valid registration in confirmation)
    - independently reviewed: marked supported by a different agent than the one who proposed it
    - replicated: independent science explicitly attested to a concordant repeat on two current lineages
    """
    ev = [e for e in c.get("evidence", []) if e.get("kind") == "result"]
    sup = lineage or result_supersession(results)
    ev = [e for e in ev if sup["status"](e.get("ref")) == "current"]
    regs = [results[e["ref"]] for e in ev]
    out = []
    external = reviewed_ids(c, "external_registration_ids")
    if snapshot is None:
        tampered = _tampered_registrations(results, repo=repo)
        registered = any(_preregistered(r, repo=repo, tampered=tampered, external=r.get("id") in external) for r in regs)
    else:
        registered = any(snapshot.registered(r["id"], external) for r in regs)
    if registered:
        out.append("pre-registered")
    hist = c.get("history") or []
    proposer = str(hist[0].get("by") or "").strip().lower() if hist else ""
    if proposer and any(
        h.get("status") == "supported" and str(h.get("by") or "").strip().lower() not in ("", proposer)
        for h in hist[1:]
    ):
        out.append("independently reviewed")
    repeated = reviewed_ids(c, "replication_ids")
    arms = [r for r in regs if r.get("id") in repeated and not (r.get("is_baseline") or r.get("baseline") is True)]
    if len(arms) == 2 and len({sup["root"](r["id"]) for r in arms}) == 2:
        out.append("replicated")
    return out


def _evidence_label(e):
    return f"[{e['mode']}] " if e.get("kind") == "result" and e.get("mode") else ""


def render_claims_md(claims: list, milestones: list, findings: list = ()) -> str:
    """List each claim once in its own scope. Compact settled claims in completed milestones."""
    titles = {m["id"]: m["title"] for m in milestones}
    statuses = {m["id"]: m.get("status", "") for m in milestones}
    by_ms: dict = {}
    for c in claims:
        by_ms.setdefault(c.get("milestone") or "", []).append(c)
    L = ["# Claims", "", "_Generated at checkpoints from `claims.jsonl`. Update through record lines._", ""]
    if findings:
        L += ["Earlier planner interpretations and their original sources remain in `findings.jsonl`.", ""]
    for mid in [m["id"] for m in milestones] + sorted(k for k in by_ms if k not in titles):
        if mid not in by_ms:
            continue
        is_done = statuses.get(mid) == "done"
        heading = f"{mid}: {titles.get(mid, '(not in MILESTONES.md)')}" if mid else "Project claims"
        L += [f"## {heading}" + (" (done)" if is_done else ""), ""]
        if is_done:
            L += ["_Compact view. Full evidence is in `claims.jsonl`._", ""]
        for c in by_ms.get(mid, []):
            compact = is_done and c.get("status") not in ("contested", "refuted")
            if compact:
                ev = c.get("evidence") or []
                refs = ", ".join(_evidence_label(e) + f"`{e['ref']}`" for e in ev[:3])
                more = f" +{len(ev) - 3} more" if len(ev) > 3 else ""
                ev_str = f" [{len(ev)} evidence: {refs}{more}]" if ev else ""
                L.append(f"- **{c['id']}** ({c['status']}): {c['statement']}{ev_str}")
                continue
            L.append(f"- **{c['id']}** ({c['status']}): {c['statement']}")
            if c.get("evidence"):
                L.append("  - Evidence: " + "; ".join(
                    _evidence_label(e) + f"{e['kind']} `{e['ref']}`" + (f" ({e['shows']})" if e.get("shows") else "") for e in c["evidence"]))
            last = (c.get("history") or [None])[-1]
            if last and last.get("why"):
                who = "imported from the project's documents" if last.get("by") == "import" else f"by {last.get('by', '?')}"
                L.append(f"  - Latest: {last['status']}, {who}: {last['why']}")
        L.append("")
    if not claims:
        L.append("No claims yet.")
    return "\n".join(L).rstrip() + "\n"


def milestones_diff(old: str, new: str) -> list:
    """What a proposal changes, milestone by milestone: [{id, change: added|removed|changed, fields, title}]."""
    a = {m["id"]: m for m in parse_milestones(old)}
    b = {m["id"]: m for m in parse_milestones(new)}
    out = []
    for mid in list(b) + [x for x in a if x not in b]:
        if mid not in a:
            out.append({"id": mid, "change": "added", "title": b[mid]["title"], "fields": []})
        elif mid not in b:
            out.append({"id": mid, "change": "removed", "title": a[mid]["title"], "fields": []})
        else:
            fields = [k for k in ("title", "status", "kind", "objective", "done_when", "depends_on") if a[mid][k] != b[mid][k]]
            if fields:
                out.append({"id": mid, "change": "changed", "title": b[mid]["title"], "fields": fields})
    return out


def parse_terms(objective_text: str) -> list:
    """Extract glossary terms from `## Terms` in OBJECTIVE.md -> [{term, definition, example}]."""
    body = section(objective_text or "", "Terms")
    if not body:
        return []
    out = []
    for line in body.splitlines():
        m = re.match(r"^\s*[-*]\s*\*\*(.+?)\*\*\s*[:\-–—]\s*(.+)$", line)
        if not m:
            m = re.match(r"^\s*[-*]\s*([^:]{2,50}?)\s*:\s*(.+)$", line)
        if not m:
            continue
        term = re.sub(r"[`*]", "", m.group(1)).strip()
        desc = m.group(2).strip()
        ex = ""
        em = re.search(r"(?:\bfor example\b|\be\.g\.|\bexample\s*:)\s*[:,]?\s*(.+)$", desc, re.I)
        if em:
            ex = em.group(1).strip().rstrip(")")
        out.append({"term": term, "definition": desc, "example": ex})
    return out


class ResultLinks:
    """Exact joins on one registry and applied ledger snapshot. Pass as_of for chronological replay."""
    def __init__(self, p, results, claims=None, as_of=None, *, snapshot=None):
        self.rows = {str(r["id"]): r for r in results if r.get("id")}
        self.status = snapshot.status if snapshot else result_supersession(results)["status"]
        self.citations, self.support, self.order = {}, set(), {k: i for i, k in enumerate(self.rows)}

        def visible(event):
            return as_of is None or (event.get("t") is not None and event["t"] <= as_of)

        ledger = {h["id"]: h for h in (snapshot.hypotheses if snapshot else jsonl_dicts(p.hypotheses)) if h.get("id")}
        self.aliases = hypothesis_aliases(ledger)
        for h in ledger.values():
            for tr in h.get("transitions", []):
                if not visible(tr):
                    continue
                for rid in tr.get("evidence_ids") or []:
                    if self.status(rid) not in ("missing", "ambiguous"):
                        self.citations.setdefault(str(rid), []).append(dict(
                            id=norm_hypothesis_id(h["id"]), checkpoint=tr.get("checkpoint"), eid=tr.get("eid"),
                            t=tr.get("t") or 0, run=tr.get("run"), retrospective=bool(tr.get("retrospective"))))
        for c in claims if claims is not None else (snapshot.claims if snapshot else jsonl_dicts(p.claims)):
            reviews = [x for x in c.get("history", []) if visible(x)]
            if (reviews[-1].get("status") if reviews else c.get("status") if as_of is None else "") == "supported":
                self.support.update(e["ref"] for e in c.get("evidence", [])
                                    if e.get("kind") == "result" and e.get("ref") and visible(e))

    def preview(self, event, limit, *, include_disputed=False):
        """Use saved summaries and objections only. Group explicit comparators with the reported arm."""
        from .evidence import matches
        allowed = {"current", "disputed"} if include_disputed else {"current"}
        keys = [str(k) for k in event.get("results") or [] if self.status(k) in allowed and
                matches(self.rows[str(k)], event)]
        text = str(event.get("summary") or "") + " " + json.dumps(event.get("objections") or {})
        def rank(k):
            refs = self.citations.get(k)
            if refs:
                return (0, -max((x["t"] or x["checkpoint"] or 0) for x in refs), self.order[k])
            mention = re.search(r"(?<![\w.-])" + re.escape(k) + r"(?![\w.-])", text)
            return (1 if k in self.support else 2 if mention else 3, 0, self.order[k])
        chosen = []
        for k in sorted(keys, key=rank):
            r = self.rows[k]
            for rid in (k, r.get("baseline_id"), r.get("comparator_id"), r.get("counterexample_id")):
                if rid in keys and rid not in chosen:
                    chosen.append(rid)
                if len(chosen) == limit:
                    return chosen
        return chosen


def _group_experiments(exps):
    """A batch is not a comparison. Explorers do not belong to the coder's numbered step."""
    _mark_best_feasible(exps)
    for e in exps:
        rid, team, step = e["id"], e.get("team"), e.get("step")
        basis = [e.get(k) for k in ("run", "mode", "milestone")]
        explicit = e.pop("_comparison", False)
        if e.get("run") and explicit:
            basis = comparison_basis(e)
            prefix = "cg:"
        elif e.get("run") and team and not e.get("swarm") and isinstance(step, int) and step > 0:
            basis.extend((team, step))
            prefix = "step:"
        else:
            prefix = ""
        e["group_key"] = (prefix + hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()[:24]
                          if prefix else "exp:" + rid)
        e["key_evidence"] = e["evidence_status"] == "current" and bool(
            e["preregistered"] or e["best_feasible"] or e["is_baseline"] or e["planner_citations"]
            or any(c["status"] != "retracted" for c in e["claims"]))


def comparison_previews(experiments):
    from .comparisons import table_sample
    return {k: [r["id"] for r in table_sample(rows)] for k, rows in experiment_groups(experiments).items()
            if k.startswith("cg:") and len(rows) > 6}


def experiment_groups(experiments):
    """Newest first. Keep the same identities for filtered views, snapshots and plain words."""
    grouped = {}
    for row in experiments:
        grouped.setdefault(row.get("group_key") or "exp:" + row["id"], []).append(row)
    return grouped


def experiment_reports(p, experiments, feed, *, events=None):
    """Use a published step as context only for its complete, still-current set of results."""
    from .history import published
    events = {(e.get("run"), e.get("team"), e.get("step")): e for e in (published(p, feed) if events is None else events)
              if e["kind"] == "step" and e.get("run") and e.get("summary") and e.get("results")
              and not e.get("timeline_warning")}
    # Verify completeness against the whole step *before* grouping. A split
    # group may use that context, but a filtered or superseded step may not.
    complete = {}
    for r in experiments:
        slot = (r.get("run"), r.get("team"), r.get("step"))
        if r.get("evidence_status") == "current":
            complete.setdefault(slot, []).append(r["id"])
    reports = {}
    for r in experiments:
        step = events.get((r.get("run"), r.get("team"), r.get("step")))
        if step and not r.get("t") and r["id"] in step["results"]:
            r["t"] = step.get("t")
    for key, rows in experiment_groups(experiments).items():
        slots = {(r.get("run"), r.get("team"), r.get("step")) for r in rows}
        if len(slots) != 1 or any(r.get("evidence_status") != "current" for r in rows):
            continue
        slot = next(iter(slots))
        event = events.get(slot)
        ids = complete.get(slot, [])
        if not event or len(ids) != len(set(ids)) or set(ids) != {str(i) for i in event["results"]}:
            continue
        headline = summary_sentence(event["summary"]) or "The team recorded these measurements together."
        reports[key] = dict(headline=headline, summary=event["summary"], verdicts=event.get("verdicts", {}),
                            shared=len(ids) != len(rows), event_ref=event.get("event_ref", ""))
    return reports


def experiments_view(repo: Path, claims: dict = None, *, snapshot=None) -> list:
    """Structured list of experiments from results.jsonl, newest first, with pre-registration & claim links."""
    p = Paths(repo)
    from .evidence import EvidenceSnapshot
    snapshot = snapshot or EvidenceSnapshot(p)
    raw_results = snapshot.rows
    titles = {m["id"]: m["title"] for m in parse_milestones(read_text(p.milestones))}
    if claims is None:
        claims = {c["id"]: c for c in snapshot.claims if c.get("id")}
    claim_by_res: dict = {}
    for cid, c in claims.items():
        for e in c.get("evidence", []):
            if e.get("kind") == "result" and e.get("ref"):
                claim_by_res.setdefault(str(e["ref"]), []).append({
                    "id": cid, "status": c.get("status"), "milestone": c.get("milestone"),
                    "shows": e.get("shows", ""), "statement": c.get("statement", ""),
                })
    links = ResultLinks(p, raw_results, claims.values(), snapshot=snapshot)
    external = {rid for c in claims.values() for rid in reviewed_ids(c, "external_registration_ids")}
    sup = snapshot.sup
    out = []
    for idx, r in enumerate(raw_results):
        rid = str(r.get("id") or f"row-{idx + 1}")
        hyp = str(r.get("hypothesis") or "").strip()
        exp = str(r.get("expected") or "").strip()
        owner = snapshot.owners.get(rid) or {}
        prereg = snapshot.registered(rid, external)
        concerns = {k: v for k, v in (owner.get("objections") or {}).items()
                    if k not in (owner.get("corrections") or {})}
        metrics = r.get("metrics")
        metrics_str = json.dumps(metrics) if isinstance(metrics, (dict, list)) else str(metrics or "")
        arts = []
        for a in (r.get("artifacts") or []):
            ap = str(a)
            arts.append({
                "path": ap,
                "exists": (repo / ap).exists(),
                "image": ap.lower().endswith(cfg.IMAGE_SUFFIXES),
            })
        linked = claim_by_res.get(rid, [])
        ms = r.get("milestone") or (linked[0]["milestone"] if linked else None) or None
        cid = str(r.get("corrects_id") or "").strip()
        cfg_val = r.get("config")
        raw_hids = r.get("hypothesis_ids")
        if isinstance(raw_hids, list):
            hids = list(dict.fromkeys(norm_hypothesis_id(x) for x in raw_hids if str(x or "").strip()))
        elif r.get("hypothesis_id"):
            hids = [norm_hypothesis_id(r.get("hypothesis_id"))]
        else:
            hids = []
        out.append({
            "id": rid,
            "team": r.get("team"),
            "step": r.get("step"),
            "milestone": ms, "milestone_title": titles.get(ms, ""),
            "commit": r.get("commit"),
            "command": r.get("command"),
            "seed": r.get("seed"),
            "config": cfg_val if isinstance(cfg_val, (dict, str)) else None,
            "hypothesis": hyp,
            "declared_hypotheses": [links.aliases.get(i, i) for i in hids], "planner_citations": links.citations.get(rid, []),
            "hypothesis_ids": list(dict.fromkeys([links.aliases.get(i, i) for i in hids] + [x["id"] for x in links.citations.get(rid, [])])),
            "expected": exp,
            "mode": r.get("mode"),
            "capabilities": r.get("capabilities") if isinstance(r.get("capabilities"), list) else [],
            **({"capabilities_uses": r["capabilities_uses"]} if isinstance(r.get("capabilities_uses"), list) and r["capabilities_uses"] else {}),
            **({"result_kind": str(r.get("result_kind")).lower()} if str(r.get("result_kind") or "").lower() in ("measurement", "check") else {}),
            "directive_kind": step_directive_kind({"directive_kind": r.get("directive_kind")}),
            "run": r.get("run") or owner.get("run"),
            "registration": str(r.get("registration") or ""),
            "registration_state": "verified" if prereg else snapshot.registrations.get(rid, "none"),
            "review_status": snapshot.reviews.get(rid, "awaiting"),
            **({"review_concerns": concerns} if concerns else {}),
            **({"review_step": owner["step"]} if owner.get("step") else {}),
            **({"progress_t": owner["t"]} if owner.get("kind") == "step" and owner.get("t") else {}),
            **{k: r[k] for k in ("swarm", "swarm_round", "swarm_slot", "original_id",
                                   "agent", "model", "arm", "method", "variant", "baseline_id", "unit", "denominator",
                                   "outcome", "label", "units") if k in r},
            "t": r.get("t") if isinstance(r.get("t"), (int, float)) else None,
            "registration_verified": str(r.get("registration_verified") or ""),
            "_comparison": bool(str(r.get("comparison_group") or "").strip()),
            "comparison_group": str(r.get("comparison_group") or r.get("protocol") or ""),
            "primary_metric": str(r.get("primary_metric") or ""),
            "comparison_role": str(r.get("comparison_role") or ""),
            "paired_metrics": [k for k in (r.get("paired_metrics") or []) if isinstance(k, str)]
                              if isinstance(r.get("paired_metrics"), list) else [],
            "metric_direction": str(r.get("metric_direction") or r.get("direction") or "").lower(),
            "is_baseline": r.get("is_baseline") is True or r.get("baseline") is True,
            "feasible": r.get("feasible") if isinstance(r.get("feasible"), bool) else None,
            "constraints": r.get("constraints") if isinstance(r.get("constraints"), dict) else None,
            "retracted": bool(r.get("retracted") or str(r.get("status") or "").lower() == "retracted"),
            "preregistered": prereg,
            "metrics": metrics if isinstance(metrics, dict) else None,
            "metrics_text": metrics_str[:800],
            "raw_metrics": metrics if not isinstance(metrics, dict) else None,
            "notes": str(r.get("notes") or ""),
            "artifacts": arts,
            "claims": linked,
            "declared_claims": r.get("claims") or [],
            "corrects_id": cid,
            "superseded_by": sup["superseded_by"].get(rid, ""),
            "lineage_head": result_lineage_head(rid, sup),
            "evidence_status": sup["status"](rid),
            **{k: r.get(k) for k in ("dataset", "split", "target", "budget")},
            "is_correction": bool(cid or CORRECTION_RE.search(rid)),
        })
    _group_experiments(out)
    return list(reversed(out))


_HYP_ORDER = {"favored": 0, "active": 1, "weakened": 2, "inconclusive": 3, "falsified": 4, "abandoned": 5}


def hypothesis_aliases(ledger):
    """Only explicitly reconciled, unambiguous notebook names may stand for a ledger ID."""
    aliases = {}
    for hid, row in ledger.items():
        for a in row.get("aliases") or []:
            if isinstance(a, str) and _HYP_ID_RE.fullmatch(a) and a not in ledger:
                aliases.setdefault(a, set()).add(hid)
    return {a: next(iter(ids)) for a, ids in aliases.items() if len(ids) == 1}


def working_hypotheses(p):
    """Keep unmatched notes tentative, while the ledger owns every recognized ID."""
    from .util import section
    notes = "" if p.root.is_symlink() or p.notebook.is_symlink() else section(read_text(p.notebook), "Working hypotheses")
    ledger = {norm_hypothesis_id(x["id"]): x for x in jsonl_dicts(p.hypotheses) if x.get("id")}
    aliases = hypothesis_aliases(ledger)
    unmatched, remainder = [], []
    for line in notes.splitlines():
        match = _NOTE_HYPOTHESIS.match(line)
        if match:
            hid = norm_hypothesis_id(match[1])
            if hid in ledger or hid in aliases:
                continue
            unmatched.append(hid)
        remainder.append(line)
    if not ledger:
        return notes, unmatched
    parts, historical = [], 0
    for hid, h in ledger.items():
        tr = (h.get("transitions") or [{}])[-1]
        if tr.get("retrospective"):
            historical += 1
            continue
        evidence = ", ".join(tr.get("evidence_ids") or [])
        name = " / ".join([hid] + [a for a, key in aliases.items() if key == hid])
        parts.append(f"**{name} · {h.get('status', 'active')}** {h.get('statement', '')}"
                     + (f"  \nEvidence · {evidence}" if evidence else "")
                     + (f"  \nNext test · {h['next_test']}" if h.get("next_test") else ""))
    if historical:
        label = "hypothesis" if historical == 1 else "hypotheses"
        parts.append(f"See {historical} historical {label} in **Explorer → Hypotheses & dead ends**.")
    if unmatched or any(x.strip() and not x.lstrip().startswith("|") for x in remainder):
        parts.append("**Tentative notebook notes**\n\n" + "\n".join(remainder))
    return "\n\n".join(parts), unmatched


def hypotheses_view(repo: Path, experiments: list = None, *, snapshot=None) -> list:
    """Structured view of research/hypotheses.jsonl joined with many-to-many linked experiments."""
    p = Paths(repo)
    from .evidence import EvidenceSnapshot
    snapshot = snapshot or EvidenceSnapshot(p)
    raw = [h for h in snapshot.hypotheses if h.get("id")]
    if not raw:
        return []
    if experiments is None:
        experiments = experiments_view(repo, snapshot=snapshot)
    context = {rid: dict(assignment=e.get("assignment"), objections=e.get("objections"))
               for rid, e in snapshot.owners.items() if e["kind"] == "step"}
    exp_by_id = {e["id"]: e for e in experiments}
    exps_by_hyp: dict = {}
    for e in experiments:
        for hid in e.get("hypothesis_ids") or []:
            exps_by_hyp.setdefault(norm_hypothesis_id(hid), []).append(e["id"])
    out = []
    for h in raw:
        hid = norm_hypothesis_id(h["id"])
        transitions = [t for t in (h.get("transitions") or []) if isinstance(t, dict)]
        ev_ids = list(exps_by_hyp.get(hid, []))
        for tr in transitions:
            for eid in tr.get("evidence_ids") or []:
                s = str(eid).strip()
                if s and s not in ev_ids:
                    ev_ids.append(s)
        linked_exps = [{
            "id": eid,
            "in_registry": eid in exp_by_id,
            **context.get(eid, {}),
            "evidence_status": exp_by_id.get(eid, {}).get("evidence_status", "missing"),
            "mode": exp_by_id[eid].get("mode") if eid in exp_by_id else None,
            "metrics_text": exp_by_id[eid].get("metrics_text") if eid in exp_by_id else "",
        } for eid in ev_ids]
        st = str(h.get("status") or "active").lower()
        out.append({
            "id": hid,
            "aliases": h.get("aliases", []),
            "statement": str(h.get("statement") or ""),
            "scope": str(h.get("scope") or "project"),
            "status": st if st in cfg.HYPOTHESIS_STATUSES else "active",
            "next_test": str(h.get("next_test") or ""),
            "transitions": transitions,
            "latest_transition": transitions[-1] if transitions else None,
            "experiments": linked_exps,
        })
    out.sort(key=lambda h: (_HYP_ORDER.get(h["status"], 9), h["id"]))
    return out


_NOTE_LINK = re.compile(r"\[([^\[\]\n]+)\]\(#(claim|exp|hyp|knowledge)-([\w.:-]+)\)")


def note_prose(text):
    """Keep the label. Only the original record supplies navigation targets."""
    return _NOTE_LINK.sub(r"\1", text or "")


def _attach_progress(ms, progress):
    for m in ms:
        pr = progress.get(m["id"]) or {}
        m["stands_at"] = pr.get("stands")
        checks = pr.get("checks") or {}
        # Link decoration belongs to the view, never to the applied progress snapshot.
        m["checks"] = [dict(checks[d]) if checks.get(d) is not None else None for d in m["done_when"]]


def milestone_link_issues(p):
    """Surface invalidated citations at planning time without loading the Explorer or step history."""
    ms = parse_milestones(read_text(p.milestones))
    _attach_progress(ms, load_json(p.progress, {}))
    if not any(_NOTE_LINK.search(m["stands"]) or any(_NOTE_LINK.search((c or {}).get("why", ""))
                                                     for c in m["checks"]) for m in ms):
        return []
    from .knowledge import knowledge_view
    claims = {c["id"]: c for c in jsonl_dicts(p.claims) if c.get("id")}
    sup = result_supersession(jsonl_dicts(p.results))
    milestone_sources(ms, claims, sup, jsonl_dicts(p.hypotheses), knowledge_view(p.repo))
    return list(dict.fromkeys(
        f"{m['id']} {link['kind']} {link['id']} ({link['issue']})" for m in ms
        for row in [m["stand_sources"]] + [(check or {}).get("sources", []) for check in m["checks"]]
        for link in row if link["issue"] and link["issue"] != "proposed"))


def milestone_sources(ms, claims, sup, hypotheses, topics):
    """Resolve optional note/check citations after applying changes. Never use them for closure."""
    hyps = {h["id"]: h for h in hypotheses if h.get("id")}
    knowledge = {k["id"]: k for k in topics}

    def resolve(kind, key):
        if kind == "exp":
            status = sup["status"](key)
            return "" if status == "current" else status
        if kind == "claim":
            c = claims.get(key)
            if not c:
                return "missing"
            if c["status"] != "supported":
                return c["status"]
            return "needs review" if unsettled_results(c, sup) else ""
        if kind == "knowledge":
            state = knowledge.get(key, {}).get("state", "missing")
            return "" if state == "current" else state.replace("_", " ")
        hid, _, revision = key.partition(":")
        if hid not in hyps:
            return "missing"
        trs = hyps[hid].get("transitions") or []
        tr = next((t for t in trs if t.get("eid") == revision), None) if revision else (trs or [{}])[-1]
        if tr is None:
            return "missing"
        return "needs review" if any(sup["status"](ref) != "current" for ref in tr.get("evidence_ids", [])) else ""

    def links(text):
        return [dict(kind=k, id=i, label=label, issue=resolve(k, i))
                for label, k, i in _NOTE_LINK.findall(text or "")]

    for m in ms:
        m["stand_sources"] = links(m.get("stands"))
        for check in m.get("checks", []):
            if check:
                check["sources"] = links(check.get("why"))


def record_view(repo: Path, *, applied_only=False, snapshot=None) -> dict:
    """Everything the app's Explorer shows, from files alone (so it works whether or not a loop is running)."""
    p = Paths(repo)
    if not has_record(repo):
        try:  # a first record from the app, waiting for the running loop's next checkpoint
            held = not applied_only and any(e.get("do") in ("goals_replace", "milestones_replace")
                                            for e in json.loads(p.pending.read_text()).get("events", []))
        except (OSError, json.JSONDecodeError, AttributeError):
            held = False
        partial = {"goals": read_text(p.objective) or read_text(p.record / "GOALS.md"),
                   "capabilities_text": read_text(p.capabilities), "held": held}
        return {"on": False, "candidates": discover_goal_files(repo), **{k: v for k, v in partial.items() if v}}
    ms = parse_milestones(read_text(p.milestones))
    ids = {m["id"] for m in ms}
    from .evidence import EvidenceSnapshot
    snapshot = snapshot or EvidenceSnapshot(p)
    claims = {c["id"]: dict(c, milestone=c.get("milestone") or "",
                             evidence=[dict(e) for e in c.get("evidence", [])]) for c in snapshot.claims if c.get("id")}
    findings = {f["id"]: dict(f, milestone=f.get("milestone") or "") for f in jsonl_dicts(p.findings) if f.get("id")}
    results, res_sup, dup_result_ids = snapshot.results, snapshot.sup, snapshot.duplicates
    pend = snapshot.pending
    challenges = {c.get("claim") for c in pend if c.get("do") == "claim_status"
                  and c.get("status") in ("contested", "retracted", "refuted")}
    if applied_only:
        pend = []  # before projecting new claims, previews, decisions and nested pending changes
    st = dict(snapshot.state)
    if applied_only:
        st.pop("proposals", None)
    feed = [e for n, e in enumerate(snapshot.feed) if n not in snapshot.timeline.displaced]
    decisions = [dict(d) for d in snapshot.decisions]

    # sub-goals: each team's directive from the planner, tied to the milestone its workstream advances
    subs, order = {}, []

    def sub(key, d, tid, f):
        if key not in subs:
            subs[key] = {"id": key, "directive": d, "team": tid, "workstream": f.get("workstream"),
                         "milestone": f.get("milestone"), "since": f.get("t"), "steps": 0, "status": "scheduled",
                         "last_t": None}
            order.append(key)
        return subs[key]
    for f in feed:
        if f.get("kind") == "checkpoint":
            for tid, t in (f.get("teams") or {}).items():
                if t.get("directive"):
                    sub(f"{t['directive']}-{tid}", t["directive"], tid, dict(t, t=f.get("t")))
        elif f.get("kind") == "step" and f.get("directive"):
            s = sub(f"{f['directive']}-{f['team']}", f["directive"], f["team"], f)
            s["steps"] += 1
            s["last_t"] = f.get("t")
            s["milestone"] = s["milestone"] or f.get("milestone")
            if (f.get("status") == "DIRECTIVE_DONE" and not f.get("directive_held_back")
                    and not any(v in ("CHANGES", "OFF_TRACK") for v in (f.get("verdicts") or {}).values())):
                s["status"] = "done"
    teams = st.get("teams") or {}
    current = {f"{t.get('directive')}-{tid}" for tid, t in teams.items() if t.get("active")}
    latest = {}
    for key in order:
        latest[subs[key]["team"]] = key
    for key in order:
        s = subs[key]
        if s["status"] != "done":
            s["status"] = ("active" if key in current and st.get("phase") != "done" else
                           "replaced" if latest[s["team"]] != key else "ended")
        body = read_text(p.directives / f"{key}.md")
        s["question"] = first_line_of(body, r"Question\s*$")
        s["objective"] = first_line_of(body, "Objective")
        s["done_when"] = heading_body(body, "Done when")
        s.update(directive_plain(p.root, s["directive"], s["team"]))  # the planner's words for the human
    commits = sorted({e["ref"] for c in claims.values() for e in c.get("evidence", []) if e.get("kind") == "commit"}
                     | {str(x["ref"]) for x in pend if x.get("kind") == "commit" and x.get("ref")})
    subjects = batch_commit_subjects(repo, commits) if commits else {}

    def source(e):  # what the Explorer can show of a piece of evidence, besides its sentence
        if e.get("kind") == "result":
            e["evidence_status"] = res_sup["status"](e.get("ref"))
            if e["evidence_status"] in ("ambiguous", "missing"):
                return
            r = results[e["ref"]]
            e["result"] = {k: r[k] for k in ("mode", "hypothesis", "expected", "metrics", "commit", "step",
                                             "team", "notes") if r.get(k) not in (None, "", [], {})}
            if "metrics" in e["result"]:
                e["result"]["metrics"] = json.dumps(e["result"]["metrics"])[:600]
        elif e.get("kind") == "file":
            e["exists"] = (repo / e["ref"]).exists()
            e["image"] = e["ref"].lower().endswith(cfg.IMAGE_SUFFIXES)
        elif e.get("kind") == "commit":
            e["subject"] = subjects.get(e["ref"])

    def brief(c):  # a held change, for showing as "waiting for the next checkpoint"
        out = {k: c.get(k) for k in ("do", "line", "by", "t", "team", "step", "claim", "milestone", "capability",
                                     "status", "why", "text", "ref", "kind", "shows", "n", "state", "answer",
                                     "proposal", "qid", "finding", "claims")
               if c.get(k) is not None}
        if out.get("do") == "claim_evidence":
            source(out)
        return out

    # where a claim came from: the work (a team's directive) of the step that proposed it, or that linked its evidence
    step_work, team_steps = {}, {}
    for f in feed:
        if f.get("kind") == "step" and f.get("directive") and f.get("team"):
            key = f"{f['directive']}-{f['team']}"
            step_work[(f["team"], f.get("step"))] = key
            team_steps.setdefault(f["team"], []).append((f.get("t") or 0, key))

    def origin(c):
        works = {}
        for x in (c.get("history") or [])[:1] + c.get("evidence", []):
            tid = x.get("team")
            key = step_work.get((tid, x.get("step"))) if x.get("step") is not None else None
            if not key and tid:  # at a checkpoint: the team's work up to then
                before = [k for t, k in team_steps.get(tid, []) if t <= (x.get("t") or 0)]
                key = before[-1] if before else None
            if key in subs:
                w = works.setdefault(key, {"work": key, "title": subs[key].get("title") or subs[key].get("workstream")
                                           or subs[key]["directive"], "team": subs[key]["team"], "steps": []})
                if x.get("step") is not None and x["step"] not in w["steps"]:
                    w["steps"].append(x["step"])
        return [dict(w, steps=sorted(w["steps"])) for w in works.values()]

    for c in claims.values():
        unresolved = unsettled_results(c, res_sup)
        c["needs_review"] = bool(unresolved) or (applied_only and c["id"] in challenges)
        c["corrections"] = pending_corrections(unresolved, res_sup)
        c["evidence_problems"] = [r for r in unresolved if r not in c["corrections"]]
        c["badges"] = claim_badges(c, results, repo=repo, lineage=res_sup, snapshot=snapshot)
        for e in c.get("evidence", []):
            source(e)
        c["pending"] = [brief(x) for x in pend if x.get("claim") == c["id"] and x.get("do") != "claim_new"]
        c["origin"] = origin(c)
    new_claims = [dict(brief(x), id=x["claim"], statement=x.get("text"), status="proposed", pending_new=True)
                  for x in pend if x.get("do") == "claim_new"]
    for f in findings.values():
        f["status"] = finding_status(f, claims)
        f["provenance"] = finding_provenance(f, claims, results, sup=res_sup, dup_ids=dup_result_ids)
        f["pending"] = [brief(x) for x in pend if x.get("finding") == f["id"]]
        # Extract referenced "Done when" criterion numbers (e.g. "Criterion 2") for UI chips
        f["criteria"] = sorted({int(x) for x in re.findall(r"\bcriterion\s*(\d+)\b", f.get("why") or "", re.I)})
    new_findings = [dict(brief(x), id=x["finding"], statement=x.get("text"), status="new", pending_new=True)
                    for x in pend if x.get("do") == "finding_set" and x.get("finding") not in findings]
    _attach_progress(ms, snapshot.progress)
    caps_text = read_text(p.capabilities)
    caps = parse_capabilities(caps_text)
    from .standards import Assessment
    assessment = Assessment(snapshot, {c["id"]: c for c in snapshot.claims if c.get("id") and c["id"] not in challenges},
                            read_text(p.objective), caps_text)
    for cap in caps:
        issue = assessment.outstanding(cap["id"])
        cap["verified"] = not issue and cap["status"] == "done"
        if issue and cap["status"] == "done":
            cap["verification_issue"] = issue
        cap["pending"] = [brief(x) for x in pend if x.get("capability") == cap["id"]
                          and x.get("do") in ("capability_status", "capability_approach")]
    for m in ms:
        m["capabilities"] = [{"id": cap["id"], "name": cap["name"], "status": cap.get("status") or "planned"}
                             for cap in caps if m["id"] in (cap.get("milestones") or [])]
        m["claims"] = [c["id"] for c in claims.values() if c["milestone"] == m["id"]]
        if m["status"] == "done" and any(claims[cid]["needs_review"] for cid in m["claims"]):
            m["evidence_warning"] = "Some supporting evidence needs review. The original completion decision is preserved."
        m["new_claims"] = [c for c in new_claims if c["milestone"] == m["id"]]
        m["findings"] = [f["id"] for f in findings.values() if f["milestone"] == m["id"]]
        m["new_findings"] = [f for f in new_findings if f["milestone"] == m["id"]]
        placed = placed_claims(findings[fid] for fid in m["findings"])
        m["unplaced"] = [i for i in m["claims"] if i not in placed and claims[i]["status"] != "retracted"]
        m["subgoals"] = [k for k in order if subs[k]["milestone"] == m["id"]]
        m["now"] = [k for k in m["subgoals"] if subs[k]["status"] == "active"]  # being worked on now
        m["steps"] = sum(1 for f in feed if f.get("kind") == "step" and f.get("milestone") == m["id"])
        m["pending"] = [brief(x) for x in pend if x.get("milestone") == m["id"] and x.get("do") == "milestone_status"]
        m["decisions"] = [d for d in decisions if d.get("milestone") == m["id"]][-20:]
    linked = {e["ref"] for c in claims.values() for e in c.get("evidence", []) if e.get("kind") == "result"}
    loose_steps = [f for f in feed if f.get("kind") == "step" and not f.get("milestone")
                   and not (subs.get(f"{f.get('directive')}-{f.get('team')}") or {}).get("milestone")]
    loose_results = [r for r in results.values() if not r.get("milestone") and str(r["id"]) not in linked
                     and CORRECTION_RE.sub("", str(r["id"])) not in linked]
    # Preserve the original proposal even if an earlier decision saved only a short excerpt.
    applied = {d["proposal"]: d for d in decisions if d.get("proposal")}
    for prop in st.get("proposals", []):
        pid = prop.get("id")
        if not pid:
            continue
        d = applied.get(pid)
        if not d:
            status = prop.get("status")
            if status == "approved":
                status = "awaiting checkpoint" if any(c.get("proposal") == pid for c in pend) else "not applied"
            d = dict(kind="proposal", proposal=pid, t=prop.get("decided") or prop.get("t"),
                     status=status, why=prop.get("decision_why"))
            decisions.append(d)
        d["proposal_reason"] = prop.get("why", "")
        if d.get("why") and d["proposal_reason"].startswith(d["why"]):
            d["why"] = d["proposal_reason"]
    decisions.sort(key=lambda d: d.get("t") or 0)
    proposals = [dict(x, diff=milestones_diff(x.get("base", ""), x.get("text", "")))
                 for x in st.get("proposals", []) if x.get("status") == "pending"]
    goals_text = read_text(p.objective) or read_text(p.record / cfg.OLD_OBJECTIVE_FILE)
    exps = experiments_view(repo, claims, snapshot=snapshot)
    hyps = hypotheses_view(repo, exps, snapshot=snapshot)
    from .knowledge import knowledge_view
    topics = knowledge_view(repo, claims=claims, findings=findings, results=results, sup=res_sup,
                            dup_ids=dup_result_ids, entries=snapshot.entries)
    milestone_sources(ms, claims, res_sup, hyps, topics)
    rv = {
        "on": True, "goals": goals_text, "terms": parse_terms(goals_text),
        "capabilities_text": caps_text, "capabilities": caps,
        "objective_verified": not assessment.outstanding("objective"),
        "assessments": assessment.details(),
        "milestones_text": read_text(p.milestones), "milestones": ms,
        "claims": claims, "findings": findings, "subgoals": subs, "experiments": exps, "hypotheses": hyps,
        "knowledge": topics,
        "pending": [brief(x) for x in pend], "decisions": decisions, "proposals": proposals,
        "project": {
            "claims": [c["id"] for c in claims.values() if c["milestone"] not in ids],
            "findings": [f["id"] for f in findings.values() if f["milestone"] not in ids],
            "new_claims": [c for c in new_claims if c.get("milestone") not in ids],
            "new_findings": [f for f in new_findings if f.get("milestone") not in ids],
        },
        "unlinked": {} if not ms else {
            "steps": [dict({k: f.get(k) for k in ("team", "step", "workstream", "directive", "t")},
                           summary=clip_words(step_gist(f.get("summary")), 220))
                      for f in loose_steps[-30:]],
            "steps_total": len(loose_steps),
            "results": [{"id": str(r["id"]), "team": r.get("team"), "step": r.get("step"),
                         "what": clip_words(str(r.get("hypothesis") or r.get("notes") or r.get("command") or ""), 220)}
                        for r in loose_results[-30:]],
            "results_total": len(loose_results),
            "claims": [c["id"] for c in claims.values() if c["milestone"] not in ids],
            "findings": [f["id"] for f in findings.values() if f["milestone"] not in ids],
            "subgoals": [k for k in order if not subs[k]["milestone"]],
        },
        "run": {"id": st.get("run_id"), "phase": st.get("phase")} if st else None,
    }
    rv["experiment_reports"] = experiment_reports(p, exps, snapshot.feed, events=snapshot.events)
    from .questions import attach
    attach(p, rv, entries=snapshot.entries, events=snapshot.events)
    rv["focus"] = dict(paused=bool(st.get("paused")), waiting_checkin=bool(st.get("waiting_checkin")),
                       phase=st.get("phase"))
    rv["timeline"] = research_timeline(rv)
    rv["objective_drift"] = objective_drift(repo, rv)
    return rv


_OOS_GENERIC = frozenset({
    "GPT", "MLP", "API", "LLM", "LLMS", "CPU", "GPU", "GPUS", "CLI", "JSON", "HTML", "CSS",
    "SVG", "PDF", "CSV", "TSV", "URL", "HTTP", "HTTPS", "UTF", "MAC", "OSX", "POSIX", "RAM", "VRAM",
})
_OPS_ID_RE = re.compile(r"(?:^|[-_])(cleanup|custody|integrity|replay|help|freeze|smoke|audit|accounting|unity|checks?)$", re.I)
_OPS_METRIC_RE = re.compile(
    r"^(usd|unity_calls|reserve_reads|gpt2_forwards|allocated|archive_size|drift|prior_stamps|blocked|"
    r"frozen_files|indexes|mtime_drift|duplicate_removed|jobs_remaining|remote_files_verified|mismatches|"
    r"replayed|bytes|exit|flags|anthropic_remaining_microdollars|elapsed_s|wall_s|runtime_s|cpu|batches|"
    r"combined|discovery)$", re.I,
)
_OPS_BAD_BOOL_RE = re.compile(r"(?:^|_)(?:ok|pass|passed|valid|clean|verified|intact|consistent)(?:$|_)", re.I)
_OPS_BAD_VAL_RE = re.compile(
    r"(?:^|_)(?:exit|exit_code|returncode|fail|failed|failure|failures|error|errors|mismatches|"
    r"blocked|drift|overlaps|broken|corrupt|leaks?|invalid|violations?|missing|interrupted)(?:$|_)", re.I,
)
_OPS_BAD_OUTCOME_RE = re.compile(r"fail|error|invalid|abort|disput|reject|broken|corrupt|leak", re.I)
_REG_UNIVERSAL_RE = re.compile(
    r"(?:every|each|all)\s+experiments?\s+(?:is|are|must\s+be)\s+(?:pre-?)?registered\b[^.\n]{0,80}\bbefore", re.I,
)


def has_operational_issue(e: dict) -> bool:
    """True when an experiment/check is disputed, non-current, corrected, or shows any failure/error signal."""
    if not isinstance(e, dict):
        return False
    if e.get("review_status") == "disputed" or e.get("feasible") is False or e.get("superseded_by") or e.get("corrects_id"):
        return True
    ev_st = e.get("evidence_status")
    if ev_st and ev_st != "current":
        return True
    rc = e.get("review_concerns") or {}
    if isinstance(rc, dict) and any(bool(v) for v in rc.values()):
        return True
    if _OPS_BAD_OUTCOME_RE.search(str(e.get("outcome") or "")):
        return True
    for k, v in (e.get("metrics") or {}).items():
        if _OPS_BAD_BOOL_RE.search(str(k)) and v is False:
            return True
        if _OPS_BAD_VAL_RE.search(str(k)):
            if isinstance(v, (list, dict)):
                if len(v) > 0:
                    return True
            elif v not in (None, False, 0, "0", ""):
                return True
    return False


def is_operational_experiment(e: dict) -> bool:
    """True ONLY for positively identified, uneventful passing operational/housekeeping runs."""
    if not isinstance(e, dict):
        return False
    if (e.get("key_evidence") or e.get("comparison_group") or e.get("claims")
            or e.get("hypothesis_ids") or e.get("declared_hypotheses") or e.get("questions")
            or has_operational_issue(e)):
        return False
    rk = str(e.get("result_kind") or "").lower()
    if rk == "check":
        return True
    if rk == "measurement":
        return False
    if _OPS_ID_RE.search(str(e.get("id") or "")) or _OPS_ID_RE.search(str(e.get("original_id") or "")):
        return True
    ks = list((e.get("metrics") or {}).keys())
    return bool(ks) and all(_OPS_METRIC_RE.match(str(k)) for k in ks)


_OOS_NEG_RE = re.compile(
    r"(?i)\b(?:not|never|haven['’]t|hasn['’]t|didn['’]t|don['’]t|won['’]t|cannot|can['’]t|"
    r"without|untested|deferred?|postponed?|exclud(?:ed|ing)|outside|out of scope|wait(?:ing)? for|later test|not yet)\b"
)
_MIXED_RESTRICTION_RE = re.compile(r"(?i)(?:\band\b|\bor\b|\bplus\b|\bas well as\b|;)")


def _has_affirmative_mention(texts: list, tok: str) -> bool:
    """True only when `tok` appears in an affirmative active statement, not a negation/deferral like 'have not tried IOI'."""
    pat = re.compile(rf"\b{re.escape(tok)}\b", re.I)
    for raw in texts:
        for sent in re.split(r"[.!?\n]+", str(raw or "")):
            for m in pat.finditer(sent):
                prefix = sent[max(0, m.start() - 55):m.start()]
                suffix = sent[m.end():m.end() + 45]
                if _OOS_NEG_RE.search(prefix) or re.search(r"(?i)^\s*(?:is|are|has|have|was|were|remains?)\s+(?:not|never|still\s+out|untested|deferred)", suffix):
                    continue
                return True
    return False


def _is_single_subject_oos_line(line: str, terms: list) -> bool:
    """True only when an Out-of-scope bullet is solely about `terms` and carries no unrelated restrictions."""
    body = re.sub(r"^\s*[-*•]\s*", "", line).strip()
    if not body:
        return False
    # Strip parenthetical acronyms/glosses like "(IOI)" before testing for compound restrictions
    no_paren = re.sub(r"\([^)]*\)", "", body)
    # Check the clause before the first predicate/verb ("is", "are", "must", "remains", "will", "stays")
    subj = re.split(r"(?i)\b(?:is|are|must|remains?|will|stays?|waits?)\b", no_paren, maxsplit=1)[0]
    if _MIXED_RESTRICTION_RE.search(subj):
        return False
    # Also ensure the rest of the line doesn't bundle another distinct restricted item via "and/or/;"
    # (allow benign appositives like "the field's best-known circuit, is a later test of the method, not the goal.")
    if ";" in no_paren or re.search(r"(?i)\b(?:must wait|out of scope|excluded|forbidden|prohibited)\b", body) and _MIXED_RESTRICTION_RE.search(no_paren):
        return False
    return any(re.search(rf"\b{re.escape(tok)}\b", line) for tok in terms)


def objective_drift(repo: Path, rv: dict = None) -> list:
    """Detect concrete drift between research/OBJECTIVE.md and live research activity (read-only)."""
    p = Paths(repo)
    goals = (rv.get("goals") if isinstance(rv, dict) else None)
    if goals is None:
        goals = read_text(p.objective) or read_text(p.record / cfg.OLD_OBJECTIVE_FILE)
    if not goals or not goals.strip():
        return []
    drift = []
    # 1. Active work contradicting ## Out of scope
    oos_m = re.search(r"(?im)^##\s+Out of scope[^\n]*\n([\s\S]*?)(?=^##\s|\Z)", goals)
    oos_body = oos_m.group(1) if oos_m else ""
    if oos_body.strip():
        if isinstance(rv, dict):
            active_bits = [
                f"{s.get('title') or ''} {s.get('workstream') or ''} {s.get('objective') or ''}"
                for s in (rv.get("subgoals") or {}).values() if s.get("status") == "active"
            ] + [
                f"{m.get('title') or ''} {m.get('objective') or ''}"
                for m in (rv.get("milestones") or []) if m.get("status") == "active"
            ] + [
                str(c.get("statement") or "")
                for c in (rv.get("claims") or {}).values()
                if c.get("status") in ("supported", "proposed")
            ][-25:]
        else:
            st = load_json(p.state, {}) or {}
            active_bits = [
                f"{t.get('title') or ''} {t.get('workstream') or ''}"
                for t in (st.get("teams") or {}).values() if isinstance(t, dict) and t.get("active")
            ] + [
                f"{m.get('title') or ''} {m.get('objective') or ''}"
                for m in parse_milestones(read_text(p.milestones)) if m.get("status") == "active"
            ] + [
                str(c.get("statement") or "")
                for c in jsonl_dicts(p.claims)[-25:]
                if c.get("status") in ("supported", "proposed")
            ]
        oos_acronyms = [t for t in dict.fromkeys(re.findall(r"\b[A-Z]{2,6}\b", oos_body)) if t not in _OOS_GENERIC]
        conflicts = [tok for tok in oos_acronyms if _has_affirmative_mention(active_bits, tok)]
        if conflicts:
            drift.append({
                "kind": "out_of_scope",
                "terms": conflicts,
                "summary": f"Active work involves {', '.join(conflicts)}, which is still listed under “Out of scope” in OBJECTIVE.md.",
                "suggestion": f"Move {', '.join(conflicts)} out of Out of scope and note the expanded scope.",
            })
    # 2. Universal pre-registration statement contradicting two-speed exploration workflow
    if _REG_UNIVERSAL_RE.search(goals):
        if isinstance(rv, dict):
            unreg_expl = sum(
                1 for e in (rv.get("experiments") or [])
                if e.get("mode") == "exploration" and not e.get("preregistered")
            )
        else:
            unreg_expl = sum(
                1 for r in jsonl_dicts(p.results)
                if r.get("mode") == "exploration" and not str(r.get("registration") or "").strip()
            )
        if unreg_expl >= 10:
            drift.append({
                "kind": "registration_policy",
                "terms": [],
                "count": unreg_expl,
                "summary": (
                    f"OBJECTIVE.md states that every experiment is registered before it runs, "
                    f"but {unreg_expl} exploratory development runs follow Sloop's two-speed workflow "
                    "(pre-registration required for confirmation, optional during exploration)."
                ),
                "suggestion": "Clarify that confirmation tests are pre-registered while exploratory development runs iterate freely.",
            })
    return drift


def draft_objective_amendment(repo: Path) -> dict:
    """Build a reviewable proposed OBJECTIVE.md amendment without modifying any file on disk.
    Preserves unrelated restrictions verbatim and returns a line-level before/after diff."""
    import difflib
    p = Paths(repo)
    current = read_text(p.objective) or read_text(p.record / cfg.OLD_OBJECTIVE_FILE)
    if not current.strip():
        return {"ok": False, "msg": "No research/OBJECTIVE.md exists yet to amend."}
    drift = objective_drift(repo)
    proposed = current
    reasons = []
    preserved_mixed = []

    oos_terms = [t for d in drift if d["kind"] == "out_of_scope" for t in (d.get("terms") or [])]
    if oos_terms:
        oos_m = re.search(r"(?im)^##\s+Out of scope[^\n]*\n([\s\S]*?)(?=^##\s|\Z)", proposed)
        if oos_m:
            block = oos_m.group(1)
            kept_lines, moved_lines = [], []
            for line in block.splitlines(keepends=True):
                matched = any(re.search(rf"\b{re.escape(tok)}\b", line) for tok in oos_terms)
                if matched and _is_single_subject_oos_line(line, oos_terms):
                    moved_lines.append(line.strip())
                else:
                    if matched:
                        preserved_mixed.append(line.strip())
                    kept_lines.append(line)
            if moved_lines or preserved_mixed:
                new_block = "".join(kept_lines)
                if not new_block.strip():
                    new_block = "- (Updated — earlier deferred items are now in active scope.)\n\n"
                caveat = (
                    " (Other restrictions in the Out of scope bullet were preserved verbatim — review and edit manually if needed.)"
                    if preserved_mixed else " (previously deferred under Out of scope)."
                )
                note = (
                    f"\n## Scope update\n\n"
                    f"- Brought into active exploratory scope: {', '.join(oos_terms)}{caveat}\n"
                )
                proposed = proposed[:oos_m.start(1)] + new_block + proposed[oos_m.end(1):].rstrip() + "\n" + note
                reasons.append(f"clarified active exploratory scope for {', '.join(oos_terms)}")

    if any(d["kind"] == "registration_policy" for d in drift):
        updated, n_sub = re.subn(
            r"(?i)((?:every|each|all)\s+experiments?\s+(?:is|are|must\s+be)\s+(?:pre-?)?registered\b[^.\n]{0,120}\bbefore[^.\n]*\.?)",
            "Confirmation experiments are pre-registered before launch; exploratory development runs iterate freely without pre-registration.",
            proposed,
            count=1,
        )
        if n_sub:
            proposed = updated
            reasons.append("aligned pre-registration policy with two-speed exploration vs. confirmation")

    diff_rows = []
    if proposed != current:
        for line in difflib.unified_diff(
            current.splitlines(), proposed.splitlines(),
            fromfile="research/OBJECTIVE.md (current)", tofile="research/OBJECTIVE.md (proposed)", n=2, lineterm="",
        ):
            if line.startswith(("---", "+++")):
                continue
            kind = "hdr" if line.startswith("@@") else "add" if line.startswith("+") else "del" if line.startswith("-") else "ctx"
            diff_rows.append({"kind": kind, "text": line})

    why = ("Reconcile OBJECTIVE.md with current research: " + "; ".join(reasons) + ".") if reasons else "Review and update the scientific objective."
    return {
        "ok": True,
        "current": current,
        "proposed": proposed,
        "changed": proposed != current,
        "diff": diff_rows,
        "preserved_mixed": preserved_mixed,
        "why": why,
        "drift": drift,
    }


def record_summary_view(repo: Path) -> dict:
    """Fast lightweight summary of a project's record (<100 KB gzipped, zero full experiment scan)."""
    p = Paths(repo)
    if not has_record(repo):
        return {"on": False, "candidates": discover_goal_files(repo), "counts": {}}
    goals_text = read_text(p.objective) or read_text(p.record / cfg.OLD_OBJECTIVE_FILE)
    caps_text = read_text(p.capabilities)
    caps = parse_capabilities(caps_text)
    ms_text = read_text(p.milestones)
    ms = parse_milestones(ms_text)
    st = load_json(p.state, {}) or {}
    pend = load_json(p.pending, [])
    if not isinstance(pend, list):
        pend = []
    decisions = jsonl_dicts(p.decisions)
    claims_raw = jsonl_dicts(p.claims)
    hyps_raw = jsonl_dicts(p.hypotheses)
    res_raw = jsonl_dicts(p.results)
    know_raw = jsonl_dicts(p.knowledge)
    plain_store = load_json(p.root / "plain.json", {}) or {}
    raw_items = plain_store.get("items") or {}
    summary_plain = {
        k: {
            "plain": it.get("plain"),
            "review": {"pass": (it.get("review") or {}).get("pass"), "notes": (it.get("review") or {}).get("notes", "")},
            **({"as_of": it.get("as_of") or it.get("t")} if it.get("as_of") or it.get("t") else {}),
            **({"cited_evidence": it.get("cited_evidence")} if it.get("cited_evidence") else {}),
        }
        for k, it in raw_items.items()
        if isinstance(it, dict) and it.get("plain") and (k == "research" or k.startswith(("part:", "ms:")))
    }
    from .slides import latest_navigation
    from .plain import is_plain_busy
    return {
        "on": True,
        "summary_only": True,
        "goals": goals_text,
        "terms": parse_terms(goals_text),
        "objective_drift": objective_drift(repo),
        "capabilities": caps,
        "milestones": [{k: m.get(k) for k in ("id", "title", "status", "objective", "done_when")} for m in ms],
        "decisions_recent": decisions[-30:],
        "proposals": [dict(x, diff=milestones_diff(x.get("base", ""), x.get("text", "")))
                      for x in st.get("proposals", []) if x.get("status") == "pending"],
        "reading_links": plain_store.get("reading_links") or [],
        "slide_nav": latest_navigation(repo),
        "plain": {
            "items": summary_plain,
            "busy": is_plain_busy(repo) or None,
            "last_error": plain_store.get("last_error", ""),
        },
        "counts": {
            "experiments": len(res_raw),
            "claims": sum(1 for c in claims_raw if c.get("status") != "retracted"),
            "hypotheses": len(hyps_raw),
            "decisions": len(decisions),
            "capabilities": sum(1 for c in caps if c.get("status") != "dropped"),
            "milestones": len(ms),
            "knowledge": sum(1 for k in know_raw if not k.get("retired") and not k.get("question")),
        },
        "focus": dict(paused=bool(st.get("paused")), waiting_checkin=bool(st.get("waiting_checkin")),
                      phase=st.get("phase")),
        "run": {"id": st.get("run_id"), "phase": st.get("phase")} if st else None,
    }


def _slim_experiment(e: dict) -> dict:
    """Copy an experiment row omitting bulky raw_metrics for compact slices."""
    if "raw_metrics" not in e or e.get("raw_metrics") is None:
        return e
    return {k: v for k, v in e.items() if k != "raw_metrics"}


_STORY_EXP_KEYS = (
    "review_step", "progress_t",
    "id", "original_id", "arm", "method", "agent", "team", "step", "run", "mode", "split",
    "primary_metric", "metric_direction", "metrics", "paired_metrics", "unit", "units",
    "is_baseline", "eligible", "best_feasible", "highest_observed", "review_status",
    "evidence_status", "group_key", "key_evidence", "lineage_head", "superseded_by",
    "hypothesis", "hypothesis_ids", "claims", "milestone", "t", "result_kind", "directive_kind",
)


def _story_exp_compact(e: dict) -> dict:
    return {k: e[k] for k in _STORY_EXP_KEYS if k in e}


def slice_story(data: dict) -> dict:
    """Validated, lightweight Story -> Capabilities slice (~60-120 KB gz, zero full experiment list)."""
    if not data.get("on"):
        return {"on": False, "candidates": data.get("candidates") or []}
    all_exps = {e["id"]: e for e in (data.get("experiments") or []) if isinstance(e, dict) and e.get("id")}
    caps = data.get("capabilities") or []
    questions = data.get("questions") or []
    wanted_exp_ids = []
    seen_exp = set()

    def _add_exp(eid):
        if eid and eid in all_exps and eid not in seen_exp:
            seen_exp.add(eid)
            wanted_exp_ids.append(eid)

    for c in caps:
        if c.get("status") == "dropped":
            continue
        for eid in (c.get("comparison") or []):
            _add_exp(eid)
        for eid in (c.get("results") or [])[:20]:
            _add_exp(eid)
        # Prioritize scientific comparison groups (cg:, non-operational) before single runs
        sh_rows = [all_exps[eid] for eid in (c.get("shared_results") or []) if eid in all_exps]
        sh_ordered = (
            [r for r in sh_rows if str(r.get("group_key") or "").startswith("cg:") and not is_operational_experiment(r)]
            + [r for r in sh_rows if not str(r.get("group_key") or "").startswith("cg:") and not is_operational_experiment(r)]
        )
        seen_gk = set()
        shared_added = 0
        for r in sh_ordered:
            eid = r["id"]
            gk = r.get("group_key") or ("id:" + eid)
            if gk in seen_gk:
                continue
            seen_gk.add(gk)
            _add_exp(eid)
            shared_added += 1
            if shared_added >= 16:
                break
    for q in questions:
        if q.get("suspended"):
            continue
        for eid in (q.get("experiments") or [])[:12]:
            _add_exp(eid)

    plain_full = data.get("plain") or {}
    plain_items = {
        k: v for k, v in (plain_full.get("items") or {}).items()
        if k == "research" or k.startswith(("part:", "q:"))
    }
    plain_slice = {k: v for k, v in plain_full.items() if k != "items"}
    plain_slice["items"] = plain_items

    all_claims = data.get("claims") or {}
    wanted_claims = set()
    for it in plain_items.values():
        if isinstance(it, dict):
            for cid in (it.get("invalidated") or {}):
                if cid in all_claims:
                    wanted_claims.add(cid)
            for c_obj in (it.get("contrary_since") or []):
                if isinstance(c_obj, dict) and c_obj.get("kind") == "claim" and c_obj.get("id") in all_claims:
                    wanted_claims.add(c_obj["id"])
    for q in questions:
        for cid in (q.get("claims") or []):
            if cid in all_claims:
                wanted_claims.add(cid)
    for lk in data.get("reading_links") or []:
        if isinstance(lk, dict) and lk.get("claim") in all_claims:
            wanted_claims.add(lk["claim"])

    active_subgoals = {
        k: v for k, v in (data.get("subgoals") or {}).items()
        if isinstance(v, dict) and v.get("status") == "active"
    }
    ms_headers = [
        {k: m.get(k) for k in ("id", "title", "status")}
        for m in (data.get("milestones") or []) if isinstance(m, dict)
    ]
    wanted_hyps = {hid for q in questions for hid in (q.get("hypotheses") or [])}
    story_hyps = [
        {**h, "experiments": [
            {k: v[:120] if k == "metrics_text" and isinstance(v, str) else v for k, v in ex.items()}
            for ex in (h.get("experiments") or [])[:12]
        ]}
        for h in (data.get("hypotheses") or []) if h.get("id") in wanted_hyps
    ]
    story_claims = {}
    for cid in wanted_claims:
        c = dict(all_claims[cid])
        if c.get("evidence"):
            c["evidence"] = [
                {**ev, "result": {k: (v[:120] if k == "metrics" and isinstance(v, str) else v) for k, v in ev["result"].items()}}
                if isinstance(ev, dict) and isinstance(ev.get("result"), dict) else ev
                for ev in c["evidence"]
            ]
        story_claims[cid] = c
    return {
        "on": True,
        "slice": "story",
        "goals": data.get("goals") or "",
        "terms": data.get("terms") or [],
        "objective_drift": data.get("objective_drift") or [],
        "objective_verified": bool(data.get("objective_verified")),
        "capabilities": caps,
        "assessments": data.get("assessments") or {},
        "subgoals": active_subgoals,
        "questions": questions,
        "knowledge": data.get("knowledge") or [],
        "milestones": ms_headers,
        "reading_links": data.get("reading_links") or [],
        "slide_nav": data.get("slide_nav") or {},
        "proposals": data.get("proposals") or [],
        "has_outline": bool(data.get("has_outline")),
        "integration_results": (data.get("integration_results") or [])[:40],
        "run": data.get("run"),
        "plain": plain_slice,
        "experiments": [_story_exp_compact(all_exps[eid]) for eid in wanted_exp_ids],
        "claims": story_claims,
        "hypotheses": story_hyps,
    }


def slice_experiments(data: dict, params: dict, *, index=None) -> dict:
    """Server-side filtered, paginated Experiments slice with step-level visual grouping (preserving comparability)."""
    if not data.get("on"):
        return {"ok": True, "on": False, "candidates": data.get("candidates") or [], "experiments": [], "total": 0}
    all_exps = data.get("experiments") or []
    sections, locations = index or ([], {})
    scope = params.get("scope") or ""
    # Scope before faceting and pagination. Keep the original group size so a
    # comparison crossing a boundary is shown as partial, never silently reranked.
    def gkey(e):
        return e.get("group_key") or ("exp:" + str(e.get("id") or ""))

    complete = Counter(gkey(e) for e in all_exps)
    if scope:
        def belongs(row):
            loc = locations.get(row["id"])
            return scope in (loc["section"], loc["chapter"]) if loc else scope == "unassigned"
        all_exps = [e for e in all_exps if belongs(e)]
    reports = data.get("experiment_reports") or {}
    plain_full = data.get("plain") or {}
    plain_items = plain_full.get("items") or {}
    flt = str(params.get("filter") or "all").strip()
    mode = str(params.get("mode") or "all").strip()
    ms = str(params.get("milestone") or "all").strip()
    team = str(params.get("team") or "all").strip()
    kind = str(params.get("kind") or "all").strip()
    hyp = str(params.get("hyp") or "all").strip()
    step_s = str(params.get("step") or "").strip()
    focus_id = str(params.get("focus") or "").strip()
    ids_raw = str(params.get("ids") or "").strip()
    ids_set = {x.strip() for x in ids_raw.split(",") if x.strip()} if ids_raw else set()
    q = str(params.get("q") or "").strip().lower()
    include_ops = str(params.get("include_ops") or "").strip().lower() in ("1", "true", "yes")
    try:
        offset = max(0, int(params.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    try:
        limit = max(1, min(int(params.get("limit") or 30), 200))
    except (TypeError, ValueError):
        limit = 30

    ops_total = sum(1 for e in all_exps if is_operational_experiment(e))
    reg_counts = Counter(e.get("registration_state") for e in all_exps if e.get("registration_state"))
    facets = {
        "total_all": len(all_exps),
        "ops_count": ops_total,
        "key_count": sum(1 for e in all_exps if e.get("key_evidence")),
        "prereg_count": sum(1 for e in all_exps if e.get("preregistered")),
        "unlinked_count": sum(1 for e in all_exps if not e.get("claims")),
        "reg_counts": dict(reg_counts),
        "modes": sorted({e.get("mode") for e in all_exps if e.get("mode")}),
        "milestones": sorted({e.get("milestone") for e in all_exps if e.get("milestone")}),
        "teams": sorted({e.get("team") for e in all_exps if e.get("team")}),
        "hypotheses": sorted({hid for e in all_exps for hid in (e.get("hypothesis_ids") or [])}),
        "kinds": [k for k in ("scout", "test", "build") if any(e.get("directive_kind") == k for e in all_exps)],
    }

    scoped = []
    for e in all_exps:
        if ids_set and e.get("id") not in ids_set:
            continue
        if step_s and str(e.get("step") or "") != step_s:
            continue
        if flt == "key" and not e.get("key_evidence"):
            continue
        if flt == "prereg" and not e.get("preregistered"):
            continue
        if flt.startswith("reg-") and e.get("registration_state") != flt[4:]:
            continue
        if flt == "scouting" and e.get("questions") and e.get("directive_kind") != "scout":
            continue
        if flt == "unlinked" and e.get("claims"):
            continue
        if mode != "all" and (e.get("mode") or "") != mode:
            continue
        if ms != "all" and (e.get("milestone") or "") != ms:
            continue
        if team != "all" and (e.get("team") or "") != team:
            continue
        if kind != "all" and (e.get("directive_kind") or "") != kind:
            continue
        if hyp != "all" and hyp not in (e.get("hypothesis_ids") or []):
            continue
        scoped.append(e)

    matched_ids = []
    if q:
        direct_ids = set()
        matched_cg = set()
        for e in scoped:
            gk = gkey(e)
            hay = json.dumps([
                e.get("id"), e.get("original_id"), e.get("arm"), e.get("method"), e.get("comparison_group"),
                e.get("target"), e.get("hypothesis"), e.get("notes"), e.get("metrics_text"),
                (reports.get(gk) or {}).get("headline"),
                (plain_items.get("expgrp:" + gk) or {}).get("plain"),
            ], ensure_ascii=False).lower()
            if q in hay:
                direct_ids.add(e["id"])
                matched_ids.append(e["id"])
                if gk.startswith("cg:"):
                    matched_cg.add(gk)
        # Keep complete comparison groups (including baseline & sibling arms) whenever any member matches search.
        base = [e for e in all_exps if e["id"] in direct_ids or (matched_cg and gkey(e) in matched_cg)]
    else:
        base = scoped

    ops_hidden = 0
    if not include_ops and not step_s and not ids_set:
        sci = [e for e in base if not is_operational_experiment(e)]
        ops_hidden = len(base) - len(sci)
        filtered = sci if (sci or not ops_hidden) else base
    else:
        filtered = base

    groups_map = {}
    for e in filtered:
        groups_map.setdefault(gkey(e), []).append(e)
    ordered_keys = list(groups_map.keys())
    slice_keys = ordered_keys[offset:offset + limit]
    next_offset = offset + len(slice_keys)
    page_keys = list(slice_keys)
    if focus_id:
        f_row = next((e for e in all_exps if e.get("id") == focus_id), None)
        if f_row:
            fgk = gkey(f_row)
            if fgk not in page_keys:
                f_rows = [e for e in all_exps if gkey(e) == fgk]
                groups_map.setdefault(fgk, f_rows)
                page_keys = [fgk] + page_keys
    page_groups = []
    page_exps = []
    page_reports = {}
    page_plain = {}
    step_buckets = {}
    for gk in page_keys:
        rows = groups_map[gk]
        for row in rows:
            slim = _slim_experiment(row)
            loc = locations.get(row["id"])
            page_exps.append(dict(slim, story=loc) if loc else slim)
        first = rows[0]
        if gk in reports:
            page_reports[gk] = reports[gk]
        if "expgrp:" + gk in plain_items:
            page_plain["expgrp:" + gk] = plain_items["expgrp:" + gk]
        for r in rows:
            ek = "exp:" + str(r.get("id") or "")
            if ek in plain_items:
                page_plain[ek] = plain_items[ek]
        step_id = f"{first.get('run') or ''}:{first.get('team') or ''}:{first.get('step')}" if (gk.startswith("cg:") and first.get("step") is not None) else ""
        page_groups.append({
            "key": gk,
            "comparison": gk.startswith("cg:"),
            "total": complete[gk],
            "matched": len(rows),
            "step": first.get("step"),
            "team": first.get("team"),
            "run": first.get("run"),
            "step_bucket": step_id,
            "ids": [r["id"] for r in rows],
        })
        if step_id:
            step_buckets.setdefault(step_id, []).append(gk)

    step_groups = [
        {"bucket": bid, "groups": gks, "count": len(gks)}
        for bid, gks in step_buckets.items() if len(gks) >= 2
    ]
    plain_meta = {k: v for k, v in plain_full.items() if k != "items"}
    return {
        "ok": True,
        "on": True,
        "slice": "experiments",
        "sections": sections if not offset else [],
        "scope": scope,
        "unassigned": any(e["id"] not in locations for e in (data.get("experiments") or [])),
        "total": len(all_exps),
        "matching": len(filtered),
        "total_groups": len(ordered_keys),
        "hidden_ops": ops_hidden,
        "offset": offset,
        "next_offset": next_offset,
        "limit": limit,
        "has_more": next_offset < len(ordered_keys),
        "query": q,
        "focused_id": focus_id,
        "matched_ids": [mid for mid in matched_ids if any(e["id"] == mid for e in page_exps)],
        "facets": facets,
        "groups": page_groups,
        "step_groups": step_groups,
        "experiments": page_exps,
        "reports": page_reports,
        "plain_items": page_plain,
        "plain_meta": plain_meta,
        "run": data.get("run"),
        "milestones": [{k: m.get(k) for k in ("id", "title", "status")} for m in (data.get("milestones") or []) if isinstance(m, dict)],
    }


def slice_experiment_detail(data: dict, eid: str) -> dict:
    """Return one experiment plus its full comparison group, report, and plain summary."""
    all_exps = data.get("experiments") or []
    target = next((e for e in all_exps if e.get("id") == eid), None)
    if not target:
        return {"ok": False, "msg": "Experiment not found."}
    gk = target.get("group_key") or ("exp:" + eid)
    rows = [e for e in all_exps if (e.get("group_key") or ("exp:" + str(e.get("id") or ""))) == gk]
    plain_items = (data.get("plain") or {}).get("items") or {}
    return {
        "ok": True,
        "experiment": target,
        "group_key": gk,
        "group_rows": rows,
        "report": (data.get("experiment_reports") or {}).get(gk),
        "plain": {
            k: plain_items[k] for k in ["expgrp:" + gk, *("exp:" + str(r["id"]) for r in rows)]
            if k in plain_items
        },
    }


def slice_records(data: dict) -> dict:
    """Return formal audit records (claims, hypotheses, decisions, specs, legacy milestones/knowledge)."""
    if not data.get("on"):
        return {"on": False, "candidates": data.get("candidates") or []}
    keys = (
        "on", "goals", "terms", "objective_drift", "capabilities_text", "capabilities",
        "objective_verified", "assessments", "milestones_text", "milestones",
        "claims", "findings", "hypotheses", "knowledge", "pending", "decisions", "steering",
        "proposals", "project", "unlinked", "subgoals", "timeline", "run",
        "reading_links", "slide_nav", "questions", "has_outline",
    )
    out = {k: data.get(k) for k in keys if k in data}
    out["slice"] = "records"
    plain_full = data.get("plain") or {}
    plain_slice = {k: v for k, v in plain_full.items() if k != "items"}
    plain_slice["items"] = {
        k: v for k, v in (plain_full.get("items") or {}).items()
        if not k.startswith(("expgrp:", "exp:", "story:"))
    }
    out["plain"] = plain_slice
    return out


def research_timeline(rv):
    """Show consequential changes with their recorded reasons. Keep speculative links out."""
    events, seen = [], set()
    labels = {r["id"]: r.get("name") or r.get("title") for r in rv["capabilities"] + rv["milestones"]}
    for n, d in enumerate(rv["decisions"]):
        kind = d.get("kind")
        identity = d.get("eid") or d.get("proposal")
        if identity and identity in seen:
            continue
        label = {"milestones_changed": "Milestones revised", "goals_changed": "Objective revised",
                 "capabilities_changed": "System design revised", "capability_status": "Capability updated",
                 "capability_approach": "Method changed", "milestone_status": "Milestone updated"}.get(kind)
        if label:
            seen.add(identity)
            subject = labels.get(d.get("capability") or d.get("milestone"))
            if subject:
                label = subject + (" · " + d["status"] if d.get("status") else "")
            events.append(dict(t=d.get("t"), checkpoint=d.get("checkpoint"), milestone=d.get("milestone"),
                               part=d.get("capability"), label=label, reason=d.get("why") or d.get("text"),
                               decision=n))
    for h in rv["hypotheses"]:
        for tr in h.get("transitions", []):
            why = tr.get("interpretation") or tr.get("observation")
            if not why or not tr.get("evidence_ids") or tr.get("retrospective"):
                continue
            if tr.get("eid") and tr["eid"] in seen:
                continue
            seen.add(tr.get("eid"))
            if tr.get("previous_status") == tr.get("status") and not tr.get("interpretation"):
                continue
            events.append(dict(t=tr.get("t"), checkpoint=tr.get("checkpoint"), label=h["statement"],
                               hypothesis=h["id"], eid=tr.get("eid"), reason=why))
    return sorted(events, key=lambda e: e.get("t") or 0, reverse=True)


def search_project(repo: Path, query: str, limit: int = 40, *, include_private: bool = False) -> dict:
    """Fast substring/token search across milestones, findings, claims, experiments, decisions, feed, and slides.
    When `include_private=True` (interactive human UI search only), also searches Skill Bank, Notebook/Human constraints,
    and private Direct the Planner steering history — keeping agent recall (`include_private=False`) strictly isolated."""
    from .slides import slides_view, split_slides

    q = " ".join(str(query or "").strip().lower().split())
    if not q:
        return {"query": "", "hits": []}
    tokens = [t for t in q.split() if t]

    def score(text: str, title: str = "") -> int:
        tl, hl = str(text or "").lower(), str(title or "").lower()
        combo = hl + "\n" + tl
        if not all(tok in combo for tok in tokens):
            return 0
        sc = 1
        if q in hl:
            sc += 8
        elif q in tl:
            sc += 4
        sc += sum(2 for tok in tokens if tok in hl)
        return sc

    p = Paths(repo)
    plain_items = load_json(p.root / "plain.json", {}).get("items", {}) if include_private else {}
    hits = []
    visible_results = set()
    if has_record(repo):
        for cap in parse_capabilities(read_text(p.capabilities)):
            blob = " ".join([cap["id"], cap["name"], cap["idea"], cap["approach"], cap["success_bar"],
                             " ".join(cap["milestones"])])
            sc = score(blob, f"{cap['id']} {cap['name']}")
            if sc:
                hits.append({"kind": "capability", "id": cap["id"], "title": f"{cap['id']}: {cap['name']}",
                             "status": cap["status"] or "planned", "snippet": clip_words(cap["idea"] or cap["approach"], 160),
                             "tab": "explorer", "target": f"part:{cap['id']}" if include_private else "capabilities", "score": sc + 2})
        for m in parse_milestones(read_text(p.milestones)):
            blob = " ".join([m["id"], m["title"], m["objective"], m["stands"], " ".join(m["done_when"])])
            sc = score(blob, f"{m['id']} {m['title']}")
            if sc:
                hits.append({"kind": "milestone", "id": m["id"], "title": f"{m['id']}: {m['title']}",
                             "status": m["status"], "snippet": clip_words(m["stands"] or m["objective"], 160),
                             "tab": "explorer", "target": m["id"], "score": sc + 2})
        for f in jsonl_dicts(p.findings):
            if f.get("dropped"):
                continue
            blob = " ".join([f.get("id", ""), f.get("statement", ""), f.get("why", ""), " ".join(f.get("claims", []))])
            sc = score(blob, f.get("id", ""))
            if sc:
                hits.append({"kind": "finding", "id": f["id"], "title": f["id"],
                             "milestone": f.get("milestone"), "snippet": clip_words(f.get("statement", ""), 160),
                             "tab": "explorer", "target": f"finding:{f['id']}", "score": sc + 1})
        for c in jsonl_dicts(p.claims):
            visible_results.update(str(ev.get("ref")) for ev in c.get("evidence", []) if ev.get("kind") == "result")
            ev_txt = " ".join(f"{e.get('ref', '')} {e.get('shows', '')}" for e in c.get("evidence", []))
            blob = " ".join([c.get("id", ""), c.get("statement", ""), c.get("status", ""), ev_txt])
            sc = score(blob, c.get("id", ""))
            if sc:
                cid = c["id"]
                p_cl = ((plain_items.get("cl:" + cid) or {}).get("plain") or {}) if include_private else {}
                title = clip_words(p_cl.get("gist") or c.get("statement") or cid, 96) if include_private else cid
                ct = (c.get("history") or [{}])[-1].get("t") if c.get("history") else None
                hits.append({"kind": "claim", "id": cid, "title": title, "status": c.get("status"),
                             "milestone": c.get("milestone"), "time": ct,
                             "snippet": clip_words(p_cl.get("why") or c.get("statement", ""), 160),
                             "tab": "explorer", "target": f"claim:{cid}", "score": sc + 2})
    for h in jsonl_dicts(p.hypotheses):
        hid = norm_hypothesis_id(h.get("id"))
        if not hid:
            continue
        tr_txt = " ".join(
            " ".join(str(tr.get(k) or "") for k in ("status", "prediction", "observation", "interpretation"))
            + " " + " ".join(str(x) for x in (tr.get("evidence_ids") or []))
            for tr in (h.get("transitions") or []) if isinstance(tr, dict)
        )
        blob = " ".join([hid, str(h.get("scope") or ""), str(h.get("status") or ""),
                         str(h.get("statement") or ""), str(h.get("next_test") or ""), tr_txt])
        sc = score(blob, f"{hid} {h.get('statement') or ''}")
        if sc:
            hits.append({"kind": "hypothesis", "id": hid, "title": f"{hid}: {clip_words(h.get('statement') or hid, 72)}",
                         "status": h.get("status") or "active",
                         "snippet": clip_words(h.get("statement") or tr_txt, 180),
                         "tab": "explorer", "target": f"hyp:{hid}", "score": sc + 2})
    try:
        from .knowledge import knowledge_view, load_entries
        from .questions import outline
        if include_private:
            from .knowledge import suspended_ids
            hidden = suspended_ids(p)
            questions = {k: v for k, v in outline(load_entries(p)).items() if k not in hidden}
            for qrow in questions.values():
                p_it = plain_items.get("q:" + qrow["id"]) or {}
                p_q = (p_it.get("plain") or {}) if (p_it.get("review") or {}).get("pass") is True else {}
                display = p_q.get("title") or qrow["question"]
                snip = clip_words(p_q.get("short_answer") or p_q.get("what_we_know") or qrow["question"], 160)
                sc = score(" ".join([qrow["id"], qrow["question"], snip]), display)
                if sc:
                    hits.append(dict(kind="question", id=qrow["id"], title=display, tab="explorer",
                                     target="question:" + qrow["id"], score=sc + 3, snippet=snip))
        for kitem in knowledge_view(repo):
            if not include_private and kitem["state"] != "current":
                continue
            con_txt = " ".join(f"{c.get('id', '')} {c.get('note', '')}" for c in (kitem.get("contrasts_with") or []))
            blob = " ".join([kitem["id"], kitem["topic"], kitem["takeaway"], kitem["explanation"], kitem["limits"],
                             " ".join(kitem.get("findings") or []), " ".join(kitem.get("claims") or []), con_txt])
            sc = score(blob, f"{kitem['topic']} {kitem['takeaway']}")
            if sc:
                hits.append({"kind": "topic", "id": kitem["id"], "title": kitem["topic"],
                             "status": kitem["state"].replace("_", " "),
                             "snippet": clip_words(kitem["takeaway"] or kitem["explanation"], 180),
                             "tab": "explorer", "target": f"topic:{kitem['id']}", "score": sc + 2})
    except Exception:
        pass
    for d in jsonl_dicts(p.decisions):
        blob = " ".join([str(d.get("qid") or ""), str(d.get("question") or ""), str(d.get("answer") or ""),
                         str(d.get("why") or "")])
        sc = score(blob, str(d.get("qid") or d.get("kind") or "decision"))
        if sc:
            hits.append({"kind": "decision", "id": d.get("qid") or d.get("proposal") or d.get("kind"),
                         "title": f"Decision {d.get('qid') or d.get('kind', '')}".strip(),
                         "milestone": d.get("milestone"),
                         "snippet": clip_words(d.get("answer") or d.get("why") or d.get("question") or "", 160),
                         "tab": "explorer", "target": "decisions", "detail": blob, "score": sc})

    from .history import reviewed_history
    rows, missing = reviewed_history(p)
    visible_results.update(str(rid) for e in rows for rid in e.get("results") or [])
    finalized_swarms = {str(e.get("swarm_id")) for e in rows if e.get("kind") == "swarm" and e.get("swarm_id")}
    steps = {(e.get("run"), e.get("team"), e["step"]): e for e in rows if e["kind"] == "step"}
    experiments = jsonl_dicts(p.results)
    for r in experiments:
        if r.get("id") and r.get("swarm") and str(r.get("swarm")) in finalized_swarms:
            visible_results.add(str(r["id"]))
    occurrences = Counter(str(r.get("id")) for r in experiments)
    for r in experiments:
        rid = str(r.get("id") or "")
        if rid not in visible_results or occurrences[rid] != 1:
            continue
        blob = " ".join([rid, str(r.get("hypothesis") or ""), str(r.get("expected") or ""),
                         str(r.get("notes") or ""), str(r.get("command") or ""),
                         json.dumps(r.get("metrics") or "")])
        sc = score(blob, rid)
        if sc:
            hits.append({"kind": "experiment", "id": rid, "title": rid,
                         "milestone": r.get("milestone"),
                         "snippet": clip_words(r.get("hypothesis") or r.get("notes") or r.get("command") or "", 160),
                         "tab": "explorer", "target": f"exp:{rid}", "score": sc + 1})

    for e in reversed(rows):
        if e["kind"] == "swarm":
            sw_id = str(e.get("swarm_id") or "")
            rnd = e.get("round") or 1
            dec = str(e.get("decision") or "")
            title = f"Swarm {sw_id} r{rnd}" + (f" ({dec})" if dec else "")
            c_lines = [
                " ".join(str(c.get(k) or "") for k in ("slot", "approach", "status", "metrics", "bug_note", "science_note")).strip()
                for c in (e.get("candidates") or []) if isinstance(c, dict)
            ]
            detail = "\n".join(x for x in [e.get("goal") or "", e.get("summary") or "", *c_lines] if x)
            context = " ".join(str(e.get(k) or "") for k in ("run", "team", "workstream", "milestone", "decision", "winner"))
            sc = score(" ".join([detail, context]), title)
            if sc:
                hits.append({
                    "kind": "swarm", "id": f"{e.get('run')}:{e.get('team')}:{sw_id}:r{rnd}",
                    "title": title, "status": dec, "milestone": e.get("milestone"),
                    "run": e.get("run"), "time": e.get("t"), "detail": detail[:4000],
                    "snippet": clip_words(e.get("summary") or e.get("goal") or (c_lines[0] if c_lines else ""), 220),
                    "tab": "feed", "event_ref": e["event_ref"], "target": f"event:{e['n']}", "score": sc + 1,
                })
            continue
        step = e["kind"] == "step"
        team, run = e.get("team"), e.get("run")
        number = e.get("step" if step else "id")
        title = (f"Step {number} ({team_name(team)})" if step else f"Checkpoint c{str(number).zfill(2)}")
        content = [e.get("summary") or e.get("digest") or "", e.get("reason") or "",
                   " ".join(e.get("commits") or [])]
        status = " · ".join(f"{r} {v}" for r, v in (e.get("verdicts") or {}).items())
        context = " ".join(str(e.get(k) or "") for k in ("run", "workstream", "milestone", "status"))
        matches = []
        for role, excerpts in (e.get("objections") or {}).items():
            if e.get("verdicts", {}).get(role) != "CHANGES":
                continue
            for excerpt in excerpts:
                matches.append(f"{role} review · {excerpt}")
        has_review = bool(matches)
        matches.extend(line for line in content if line)
        detail = "\n\n".join(matches)
        sc = score(" ".join([detail, context, status, str(team or "")]), title)
        if sc and q in (str(e.get("milestone", "")).lower(), str(e.get("workstream", "")).lower()):
            sc += 1
        if sc:
            best = max(matches, key=lambda line: sum(tok in line.lower() for tok in tokens), default="")
            pos = max(0, max((best.lower().find(tok) for tok in tokens), default=0) - 70)
            sources = list(e.get("review_sources", {}).values())
            for role, corrected in e.get("corrections", {}).items():
                later = steps[(run, team, corrected)]
                detail += f"\n\n{role} reviewer marked this handled at step {corrected}.\n{later.get('summary', '')}"
            hits.append({"kind": e["kind"], "id": f"{run}:{team}:{number}", "title": title,
                         "status": status, "milestone": e.get("milestone"), "run": run, "time": e.get("t"),
                         "detail": detail, "sources": sources, "review": has_review,
                         "snippet": ("…" if pos else "") + clip_words(best[pos:], 220),
                         "tab": "feed", "event_ref": e["event_ref"], "target": f"event:{e['n']}", "score": sc})

    if include_private:
        seen_story = set()
        for key, item in plain_items.items():
            if not key.startswith("story:") or (item.get("review") or {}).get("pass") is not True:
                continue
            base_ref = key[6:]
            refs = item.get("refs") or []
            for ch in (item.get("plain") or {}).get("chapters") or []:
                if not isinstance(ch, dict):
                    continue
                start = ch.get("start") or 1
                ch_ref = refs[start - 1] if isinstance(start, int) and 0 < start <= len(refs) else base_ref
                if ch_ref in seen_story:
                    continue
                title = str(ch.get("title") or ch.get("arc") or "").strip()
                story_txt = str(ch.get("story") or "").strip()
                if not (title or story_txt):
                    continue
                blob = " ".join([title, str(ch.get("arc") or ""), str(ch.get("overview") or ""), story_txt])
                sc = score(blob, title)
                if sc:
                    seen_story.add(ch_ref)
                    hits.append({"kind": "story", "id": ch_ref, "title": title or "Timeline chapter",
                                 "time": item.get("t"), "snippet": clip_words(story_txt or ch.get("overview") or "", 180),
                                 "tab": "timeline", "target": f"story:{ch_ref}", "score": sc + 3})
    sd, rd = p.root / "slides", p.record / "slides"
    deck_candidates = [f for f in (sd / "deck.html", sd / "deck.md", rd / "deck.html", rd / "deck.md") if f.is_file()]
    deck_file = max(deck_candidates, key=lambda f: f.stat().st_mtime) if deck_candidates else None
    deck_text = read_text(deck_file) if deck_file else ""
    if deck_text:
        for i, (stitle, sbody) in enumerate(split_slides(deck_text)):
            plain = re.sub(r"<[^>]+>", " ", sbody)
            sc = score(plain, stitle)
            if sc:
                hits.append({"kind": "slide", "id": str(i + 1), "title": f"Slide {i + 1}: {stitle}",
                             "snippet": clip_words(plain, 160), "tab": "slides", "target": f"slide:{i}",
                             "score": sc + 2})

    try:
        from .viz import viz_search_hits
        hits.extend(viz_search_hits(repo, score))
    except Exception:
        pass
    try:
        from .codeview import code_search_hits
        hits.extend(code_search_hits(repo, score))
    except Exception:
        pass

    if include_private:
        try:
            from . import skills
            sview = skills.view(repo, include_drafts=False)
            raw_entries = sview.get("entries") or {}
            skill_items = raw_entries.values() if isinstance(raw_entries, dict) else raw_entries
            for e in skill_items:
                if not isinstance(e, dict):
                    continue
                eid = str(e.get("id") or "")
                blob = " ".join(str(e.get(k) or "") for k in ("id", "type", "scope", "trigger", "action", "reason", "exception", "tool"))
                sc = score(blob, f"{eid} {e.get('action') or ''}")
                if sc:
                    st = e.get("status") or e.get("type") or ""
                    hits.append({
                        "kind": "skill", "id": eid, "title": f"{eid}: {clip_words(e.get('action') or eid, 72)}",
                        "status": st,
                        "snippet": clip_words(f"{e.get('trigger', '')} — {e.get('reason') or e.get('action', '')}", 180),
                        "detail": "\n".join(x for x in (
                            f"Type: {e.get('type', '')} · Scope: {e.get('scope', '')} · Status: {st}",
                            f"When: {e.get('trigger', '')}" if e.get("trigger") else "",
                            f"Do: {e.get('action', '')}" if e.get("action") else "",
                            f"Why: {e.get('reason', '')}" if e.get("reason") else "",
                            f"Except: {e.get('exception', '')}" if e.get("exception") else "",
                        ) if x),
                        "tab": "memory", "target": f"skill:{eid}", "score": sc + 1,
                    })
        except Exception:
            pass
        from . import research_plan
        if research_plan.instructions_file_active(p):
            inst_text = research_plan.instructions(p)
            if inst_text:
                sc = score(inst_text, "Project instructions Human constraints")
                if sc:
                    pos = max(0, max((inst_text.lower().find(tok) for tok in tokens), default=0) - 60)
                    hits.append({
                        "kind": "constraint", "id": "instructions",
                        "title": "Project instructions",
                        "snippet": ("…" if pos else "") + clip_words(inst_text[pos:] or "Project instructions", 180),
                        "detail": inst_text[:3000],
                        "tab": "overview", "target": "instructions", "score": sc + 2,
                    })
        nb_text = read_text(p.notebook)
        if nb_text.strip():
            parts = re.split(r"(?m)^##[ \t]+", nb_text)
            sections = [("", parts[0])] + [(blk.splitlines()[0].strip(), "\n".join(blk.splitlines()[1:]).strip())
                                           for blk in parts[1:] if blk.strip()]
            for heading, body in sections:
                if not (heading or body):
                    continue
                sc = score(body, heading)
                if sc:
                    is_hc = heading.lower().startswith("human constraint")
                    pos = max(0, max((body.lower().find(tok) for tok in tokens), default=0) - 60)
                    hits.append({
                        "kind": "constraint" if is_hc else "notebook",
                        "id": f"nb:{heading.lower() or 'intro'}",
                        "title": f"Notebook · {heading}" if heading else "Notebook",
                        "snippet": ("…" if pos else "") + clip_words(body[pos:] or heading, 180),
                        "detail": body[:3000],
                        "tab": "memory", "target": "notebook", "score": sc + (2 if is_hc else 1),
                    })
        for idx, entry in enumerate(reversed(jsonl_dicts(p.steering, 300))):
            prompt = str(entry.get("prompt") or "")
            reply = str(entry.get("reply") or "")
            done_txt = "; ".join(str(x) for x in (entry.get("done") or []))
            eid = str(entry.get("id") or f"steer-{idx + 1}")
            blob = " ".join([eid, prompt, reply, done_txt])
            sc = score(blob, f"Direct the Planner {eid} {prompt[:80]}")
            if sc:
                detail = f"You:\n{prompt}\n"
                if entry.get("done"):
                    detail += "\nActions:\n" + "\n".join(f"- {x}" for x in entry["done"]) + "\n"
                if reply:
                    detail += f"\nPlanner:\n{reply}"
                hits.append({
                    "kind": "steering", "id": eid,
                    "title": f"Direct the Planner ({eid})",
                    "time": entry.get("t"), "run": entry.get("run"),
                    "snippet": clip_words(prompt or reply, 180),
                    "detail": detail[:4000],
                    "tab": "overview", "target": "steering", "score": sc + 1,
                })

    narrative_kinds = {"story", "slide", "question", "capability"} if include_private else set()
    curated = {"question", "hypothesis", "topic", "claim", "capability", "milestone"}
    def rank(h):
        exact = str(h.get("id")).lower() == q or h["title"].lower().split(" (")[0] == q
        kind = h["kind"]
        group = (0 if kind in narrative_kinds else 1 if kind in curated else 3 if kind == "code" else 2)
        return not exact, group, -h["score"], -(h.get("time") or 0), kind, h["title"]
    hits.sort(key=rank)
    for h in hits:
        h.pop("score", None)
    return {"query": query, "hits": hits[:max(1, min(int(limit or 40), 100))], "missing_reviews": missing}
