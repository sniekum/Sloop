"""Small shared helpers, state storage, Paths, and Agent."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import config as cfg

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")


def communicate_generation(proc, timeout, is_stopped):
    """Poll cancellation even when a parallel CLI or extractor is silent. Each owns its process group."""
    if not is_stopped:
        return proc.communicate(timeout=timeout)
    deadline = time.monotonic() + timeout
    while True:
        if is_stopped():
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    return proc.communicate(timeout=0.75)
                except subprocess.TimeoutExpired:
                    pass
            return proc.communicate()
        try:
            return proc.communicate(timeout=min(0.3, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            if time.monotonic() >= deadline:
                raise


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text or "")


def notify_os(msg: str) -> None:
    print("\a", end="", flush=True)
    if cfg.NOTIFY_MACOS and shutil.which("osascript"):
        subprocess.run(["osascript", "-e", "on run argv", "-e",
                        "display notification (item 1 of argv) with title (item 2 of argv)",
                        "-e", "end run", msg[:250], cfg.APP_TITLE], capture_output=True)


def mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def read_text(p: Path) -> str:
    try:
        return p.read_text(errors="replace")
    except OSError:
        return ""


def read_marker(path: Path, key: str, since=None):
    """(VALUE, detail) from the last `KEY: VALUE[: detail]` line, or None if missing, stale or invalid."""
    if since is not None and mtime(path) < since - 1:
        return None
    report = read_text(path).strip()
    line = report.rsplit("\n", 1)[-1].strip().replace("**", "").replace("`", "")
    m = re.fullmatch(rf"{key}\s*:\s*([A-Z_]+)(?:\s*:\s*(.+))?", line)
    if not m or m[1] not in cfg.MARKERS[key] or re.search(rf"\b{key}\s*:", m[2] or ""):
        return None
    if any(re.match(rf"^{key}\s*:", x.strip().replace("**", "").replace("`", ""))
           for x in report.splitlines()[:-1]):
        return None
    if key == "VERDICT" and m[1] == "OK":
        from .history import must_fix_items
        if must_fix_items(report):
            return None
    return m[1], (m[2] or "").strip()


def strip_markers(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not re.match(
        r"^\W*(LESSON_CANDIDATE|PROGRESS|STATUS|VERDICT|ASSESSMENT|PLAN|EXPLORER|SWARM_REVIEW|SWARM_DECISION|ORDER_MET|WAIT_FOR|WAIT_LOG|QUESTION_SCOPE|"
        r"CLAIM_NEW|CLAIM_EVIDENCE|CLAIM_STATUS|HYPOTHESIS_SET|HYPOTHESIS_STATUS|REQUEST_CRITIQUE|"
        r"MILESTONE_STATUS|MILESTONE_NOTE|MILESTONE_CHECK|FINDING_SET|FINDING_WHY|FINDING_CLAIMS|FINDING_DROP|"
        r"CAPABILITY_STATUS|CAPABILITY_APPROACH)\s*:",
        l)).strip()


def section(text: str, title: str) -> str:
    """The body of a `## <title>` section (case-insensitive prefix match), or ''."""
    out, on = [], False
    for line in text.splitlines():
        m = re.match(r"^#{1,3}\s+(.*)$", line)
        if m:
            if on and line.startswith("## "):
                break
            if line.startswith("## ") and m.group(1).strip().lower().startswith(title.lower()):
                on = True
                continue
        if on:
            out.append(line)
    return "\n".join(out).strip()


def _wait_field(text: str, key: str) -> str:
    # The final declaration wins, including an empty one. Never borrow the next line.
    for line in reversed(text.replace("`", "").splitlines()):
        match = re.match(rf"^\W*{key}\s*:\s*(.*)$", line, re.I)
        if match:
            return match[1].strip()
    return ""


def parse_wait_for(text: str):
    found = _wait_field(text, "WAIT_FOR")
    parts = found.split(maxsplit=1)
    if len(parts) != 2 or parts[0].lower() not in ("file", "cmd"):
        return None
    res = {"kind": parts[0].lower(), "target": parts[1]}
    log_path = parse_wait_log(text)
    if log_path:
        res["log"] = log_path
    return res


def parse_wait_log(text: str):
    """Optional `WAIT_LOG: <path>` line naming a background job's log file."""
    return _wait_field(text, "WAIT_LOG") or None


def slugify(name: str) -> str:
    return (re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:28]) or "work"


def parse_plan(text: str) -> list:
    """[(slug, name, body)] for each `## Workstream: <name>` section."""
    ws, cur = [], None
    for line in text.splitlines():
        m = re.match(r"^##\s+Workstream\s*:\s*(.+?)\s*$", line, re.I)
        if m:
            cur = {"name": m.group(1).strip().strip("`*"), "lines": []}
            ws.append(cur)
            continue
        if re.match(r"^#{1,2}\s", line):
            cur = None
            continue
        if cur is not None:
            cur["lines"].append(line)
    out, seen = [], set()
    for w in ws:
        s = slugify(w["name"])
        while s in seen:
            s += "-2"
        seen.add(s)
        out.append((s, w["name"], "\n".join(w["lines"]).strip()))
    return out


def first_line_of(body: str, heading: str) -> str:
    on = False
    for line in body.splitlines():
        if re.match(rf"^#+\s*{heading}", line, re.I):
            on = True
            continue
        if on:
            if line.startswith("#"):
                break
            if line.strip():
                return line.strip().lstrip("-* ")
    return ""


def heading_body(body: str, heading: str) -> str:
    """The text under a `### <heading>` line (any level), up to the next heading."""
    out, on = [], False
    for line in body.splitlines():
        if re.match(r"^#+\s", line):
            if on:
                break
            on = bool(re.match(rf"^#+\s*{re.escape(heading)}\b", line, re.I))
            continue
        if on:
            out.append(line)
    return "\n".join(out).strip()


# Numeric labels (H2a) and scoped notebook labels (H-CA2n). Suffixes are case-sensitive.
HYPOTHESIS_ID = r"H(?:-[A-Za-z][A-Za-z_-]{0,15})?\d+[a-zA-Z0-9_-]{0,24}"
_PREDICTS = re.compile(rf"(?<![\w-])({HYPOTHESIS_ID})\s+(?:predicts|expects)\s+(.+)", re.I)
_CONDITIONAL = re.compile(r"(?i)\bif\b.{1,210}?\botherwise\b[\s,:]+.{1,210}$")


def _prediction(block):
    """Recognize the two short forms we teach. Leave other wording available as context."""
    for line in block.splitlines():
        match = _CONDITIONAL.search(line)
        if match and re.search(r"\b(will|would|should|expect)\b", match[0], re.I):
            return match[0]
    forecasts = {}
    for clause in re.split(r"\n+|(?<=[.!?;])\s+", block):
        match = _PREDICTS.search(clause)
        if match and len(match[0]) <= 245:
            outcome = match[2].casefold().strip(" ;,.!")
            key = match[1][1:]
            for other, (value, text) in forecasts.items():
                if key != other and outcome != value:
                    return text + " " + match[0]
            forecasts[key] = (outcome, match[0])
    return ""


def pin_assignment(p, run, tid, team):
    """An assignment is evidence of context at dispatch, never of formal registration."""
    label = team.get("step_directive")
    path = p.directives / f"{label}-{tid}.md"
    if not label or path.is_symlink() or path.parent.is_symlink():
        return None
    text = read_text(path)
    test = heading_body(text, "Hypotheses & test")
    block = test or heading_body(text, "Objective")
    if not block:
        return None
    prediction = _prediction(test) if test else ""
    excerpt = prediction or clip_words(block, 500)[:500]
    return dict(run=run, team=tid, step=team["step"], directive=label, mode=team["step_mode"],
                file=path.name, sha256=hashlib.sha256(text.encode()).hexdigest(),
                kind="expected" if prediction and "…" not in prediction else "context", excerpt=excerpt)


def assignment_source(repo, filename, digest):
    if not re.fullmatch(r"[\w.-]+-t\d+\.md", filename):
        return {}
    path = Paths(repo).directives / filename
    if path.is_symlink() or path.parent.is_symlink():
        return {}
    text = read_text(path)
    if not text or hashlib.sha256(text.encode()).hexdigest() != digest:
        return {}
    return {"text": text}


def directive_plain(loop_dir: Path, directive, team) -> dict:
    """The planner's words for the human about a team's directive (its `### In plain words` section): a title and
    a summary, or {} if it has none."""
    if not directive or not team:
        return {}
    return directive_plain_text(read_text(loop_dir / "directives" / f"{directive}-{team}.md"))


def directive_plain_text(body: str) -> dict:
    plain = [x.strip().lstrip("-* ").strip() for x in heading_body(body, "In plain words").splitlines() if x.strip()]
    return {"title": plain[0].rstrip(".:"), "summary": " ".join(plain[1:])} if plain else {}


def clip_words(text: str, n: int) -> str:
    """Text cut to about n characters at a word, with an ellipsis if it was cut."""
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def step_gist(summary) -> str:
    """One line on what a step was for, from its summary: its Headline / "What this step is for" line, or else the
    first line after its Context section."""
    lines = [x.strip() for x in str(summary or "").splitlines()]

    def clean(x):
        return re.sub(r"\*\*|__|`", "", x.lstrip("-*> ")).strip()
    for x in lines:
        m = re.match(r"^(?:[-*]\s*)?\*\*(?:Headline|What this step (?:is|was) for):?\*\*:?\s*(.*)$", x, re.I)
        if m and clean(m.group(1)):
            return clean(m.group(1))
    ctx = False
    for x in lines:
        if x.startswith("#"):
            ctx = bool(re.match(r"^#+\s*Context\b", x, re.I))
        elif x and not ctx:
            return clean(x)
    return next((clean(x) for x in lines if x and not x.startswith("#")), "")


def jsonl_dicts(p: Path, last: int = 0) -> list:
    lines = read_text(p).splitlines()
    out = []
    for line in lines[-last:] if last else lines:
        try:
            v = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(v, dict):
            out.append(v)
    return out


def team_name(tid: str) -> str:
    """Display a team ID without changing the key used by the controller."""
    label = str(tid or "A team").strip()
    match = re.fullmatch(r"(?:team\s+)?t(\d+)", label, re.I)
    return f"Team {match[1]}" if match else label


def team_of(who) -> str:
    """'t2' for 't2-science', 'planner', 'human'."""
    return str(who or "").split("-")[0]


def newest(*paths: Path):
    """The most recently written of these files, or None."""
    have = [p for p in paths if p.exists()]
    return max(have, key=mtime) if have else None


def state_dir() -> Path:
    d = Path(os.environ.get("XDG_STATE_HOME") or "~/.local/state").expanduser() / "herdr-loop"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def loop_key(repo: Path) -> str:
    return hashlib.sha1(str(repo).encode()).hexdigest()[:12]


def sock_path(repo: Path) -> Path:
    return state_dir() / f"{loop_key(repo)}.sock"


def load_json(path: Path, default: dict) -> dict:
    try:
        d = json.loads(path.read_text())
        return d if isinstance(d, dict) else default
    except (OSError, ValueError):
        return default


def save_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(path)


def rel(path: Path, base: Path) -> str:
    try:
        return str(Path(path).relative_to(base))
    except ValueError:
        return os.path.relpath(str(path), str(base))


# ── what an agent stuck in its terminal is asking (Command Center's request card, Loop.term_pick) ──
_MENU_CURSOR = re.compile(r"^(\s*)[›❯>▶→●]\s+(\S.*)$")  # the highlighted option: "> Yes", "› 1. Yes", "❯ 1. Yes"
_BOX_SIDE = "│┃║"
_RULE = re.compile(r"^\s*[╭╰┌└├]?[─━═┄┈-]{3,}[╮╯┐┘┤]?\s*$")  # a box's top or bottom, or a horizontal rule
_TRANSCRIPT = ("•", "⏺", "└", "⎿")  # the agent's own transcript (Codex, Claude Code) above a question
_KEY_HINT = re.compile(r"\s*\((?:[a-z]|esc|enter|tab|shift\+tab|ctrl\+[a-z])\)$", re.I)


def parse_terminal_prompt(screen: str) -> dict:
    """Read a menu from the bottom of a terminal screen, the way Claude Code, Codex and Antigravity draw them: one
    option highlighted with a marker (>, ›, ❯), the others under it at the same indent. Returns {question: the lines
    above it, options: their labels, cursor: the highlighted one's index, sig: a fingerprint of both}, with no options
    when nothing on screen reads as a menu."""
    lines = []
    for raw in strip_ansi(screen).splitlines():
        ln = raw.rstrip()
        if ln.strip() and _RULE.match(ln):
            lines.append(None)  # a separator: what's above it isn't part of the question
            continue
        if ln.lstrip()[:1] in _BOX_SIDE:  # a box's left side: keep the columns, drop the line
            i = len(ln) - len(ln.lstrip())
            ln = ln[:i] + " " + ln[i + 1:]
        lines.append(ln.rstrip(" " + _BOX_SIDE))
    indent = lambda s: len(s) - len(s.lstrip())  # noqa: E731
    best = None
    for i in range(len(lines) - 1, -1, -1):
        m = lines[i] is not None and _MENU_CURSOR.match(lines[i])
        if not m:
            continue
        col = len(lines[i]) - len(m.group(2))
        top = i
        while top > 0 and lines[top - 1] and lines[top - 1].strip() and indent(lines[top - 1]) == col:
            top -= 1
        opts, cursor, j = [], 0, top
        while j < len(lines) and lines[j] and lines[j].strip():
            ln = lines[j]
            c = _MENU_CURSOR.match(ln)
            if j == i or (not c and indent(ln) == col):
                if j == i:
                    cursor = len(opts)
                opts.append(ln[col:].strip())
            elif not c and indent(ln) > col and opts:  # a long option wrapped onto the next line
                opts[-1] += " " + ln.strip()
            else:
                break
            j += 1
        if len(opts) >= 2:
            best = (top, opts, cursor)
            break
    if not best:
        return {"question": "", "options": [], "cursor": 0, "sig": ""}
    top, opts, cursor = best
    above, blank = [], 0
    for ln in reversed(lines[max(0, top - 14):top]):
        if ln is None:
            break
        blank = blank + 1 if not ln.strip() else 0
        if blank >= 2:
            break
        above.append(ln)
    above = [ln for ln in reversed(above)]
    while above and (not above[0].strip() or above[0].strip().startswith(_TRANSCRIPT)):
        drop = above[0].strip().startswith(_TRANSCRIPT)
        above.pop(0)
        while drop and above and above[0].strip():  # the rest of that transcript paragraph
            above.pop(0)
    while above and not above[-1].strip():
        above.pop()
    pad = min((indent(ln) for ln in above if ln.strip()), default=0)
    question = "\n".join(ln[pad:] for ln in above)
    labels = [_KEY_HINT.sub("", re.sub(r"^\d+[.)]\s+", "", o)).strip() for o in opts]
    sig = hashlib.sha1((question + "\n\0" + "\n".join(labels)).encode()).hexdigest()[:12]
    return {"question": question, "options": labels, "cursor": cursor, "sig": sig}


def prompt_kind(question: str, options: list) -> str:
    """trust, update, approval or question (what a parsed terminal menu is about), or unknown with no menu."""
    if not options:
        return "unknown"
    q, o = question.lower(), " ".join(options).lower()
    if "trust" in q and re.search(r"folder|project|directory|files", q):
        return "trust"
    if re.search(r"update available|new version|upgrade", q) or re.search(r"\bupdate now\b", o):
        return "update"
    if re.search(r"proceed|allow|approv|permission|run the following|do you want to|grant", q + " " + o):
        return "approval"
    return "question"


def tail_file(path: Path, lines: int = 20, max_bytes: int = 16_000) -> str:
    """Read the last `lines` lines of a text file safely (ANSI-stripped)."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - max_bytes))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(strip_ansi(text).splitlines()[-lines:]).strip()


def new_health() -> dict:
    return {
        "no_commit_streak": 0,
        "both_changes_streak": 0,
        "changes_streak": {},
        "malformed_streak": {},
        "malformed_since_cp": {},
    }


def objective_file(record: Path) -> Path:
    """research/OBJECTIVE.md; GOALS.md in a project from before the rename that no loop has started in since."""
    new, old = record / cfg.OBJECTIVE_FILE, record / cfg.OLD_OBJECTIVE_FILE
    return old if old.exists() and not new.exists() else new


def _note_summary_fields(content: str) -> tuple:
    """Derive (title, body, collapsible) for clean Standing Rule card rendering."""
    content = content.strip()
    lines = content.splitlines()
    first = lines[0].strip() if lines else ""
    rest = "\n".join(lines[1:]).strip()
    # Pattern 1: bold title lead-in, e.g. "**Unity cluster (2026-12-13):** Details..." or "**Title**: Details"
    m = re.match(r"^\*\*(.+?)\*\*\s*(?:[:—–-]\s*)?(.*)$", first)
    if m and (m.group(1).endswith(":") or re.match(r"^\*\*(.+?)\*\*\s*[:—–-]", first)):
        title = m.group(1).rstrip(":—–- ").strip()
        tail = m.group(2).strip()
        body = "\n".join(x for x in (tail, rest) if x).strip()
        return title, body, bool(body and (len(body) > 120 or "\n" in body))
    # Pattern 2: multi-line item with short first line
    if rest and len(first) <= 130:
        return first, rest, True
    # Pattern 3: long single-line note (e.g. legacy flattened paragraph)
    if len(content) > 150:
        sent = re.match(r"^(.{30,120}?[.!?])(?:\s+|$)", first)
        title = sent.group(1).strip() if sent else clip_words(first, 110)
        return title, content, True
    return "", content, False


def parse_notes_blocks(text: str) -> list:
    """Parse NOTES.md into item dicts with line spans (start, end) so edit/remove preserve multi-line rules."""
    lines = (text or "").splitlines()
    out, i, n = [], 0, len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if not stripped or re.match(r"^#{1,6}\s+", line):
            i += 1
            continue
        is_bullet = bool(re.match(r"^[-*]\s+", line))
        start = i
        item_lines = [line]
        i += 1
        if is_bullet:
            while i < n:
                nxt = lines[i]
                if nxt.startswith(("  ", "\t")):
                    item_lines.append(nxt)
                    i += 1
                elif not nxt.strip() and i + 1 < n and lines[i + 1].startswith(("  ", "\t")):
                    item_lines.append("")
                    i += 1
                else:
                    break
        else:
            while i < n and lines[i].strip() and not re.match(r"^(?:[-*]\s+|#{1,6}\s+)", lines[i]):
                item_lines.append(lines[i])
                i += 1
        first_raw = re.sub(r"^[-*]\s+", "", item_lines[0], count=1)
        cont = [ln[2:] if ln.startswith("  ") else (ln[1:] if ln.startswith("\t") else ln) for ln in item_lines[1:]]
        raw = "\n".join([first_raw] + cont).rstrip()
        date, by, content = "", "", raw
        dm = re.match(r"^\((\d{4}-\d{2}-\d{2})(, through the planner)?\)\s*(.*)$", raw, re.S)
        if dm:
            date = dm.group(1)
            by = "planner" if dm.group(2) else "you"
            content = dm.group(3).strip()
        title, body, collapsible = _note_summary_fields(content)
        out.append({
            "n": len(out) + 1, "start": start, "end": i,
            "date": date, "by": by, "text": content,
            "title": title, "body": body, "collapsible": collapsible, "active": True,
        })
    return out


def parse_notes_items(text: str) -> list:
    """Public structured view of NOTES.md items (without line spans)."""
    return [{k: v for k, v in b.items() if k not in ("start", "end")} for b in parse_notes_blocks(text)]


def split_note_input(text: str) -> list:
    """Split user/planner note input into separate rules when multiple top-level `- ` / `* ` bullets are provided."""
    lines = (text or "").strip().splitlines()
    if not lines:
        return []
    top_bullets = [idx for idx, ln in enumerate(lines) if re.match(r"^[-*]\s+\S", ln)]
    if len(top_bullets) >= 2 and top_bullets[0] == 0:
        groups = []
        for pos, start in enumerate(top_bullets):
            end = top_bullets[pos + 1] if pos + 1 < len(top_bullets) else len(lines)
            first = re.sub(r"^[-*]\s+", "", lines[start], count=1).strip()
            rest = [ln[2:] if ln.startswith("  ") else (ln[1:] if ln.startswith("\t") else ln.rstrip())
                    for ln in lines[start + 1:end]]
            block = "\n".join([first] + rest).strip()
            if block:
                groups.append(block)
        return groups
    cleaned = re.sub(r"^[-*]\s+", "", "\n".join(ln.rstrip() for ln in lines), count=1).strip()
    return [cleaned] if cleaned else []


def format_note_block(text: str, date: str = "", by: str = "you") -> str:
    """Format one Standing Rule as a clean multi-line Markdown bullet for NOTES.md."""
    lines = [ln.rstrip() for ln in (text or "").strip().splitlines()]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines:
        raise ValueError("empty note")
    first = re.sub(r"^[-*]\s+", "", lines[0], count=1).strip()
    if date:
        via = ", through the planner" if by == "planner" else ""
        head = f"- ({date}{via}) {first}"
    else:
        head = f"- {first}"
    rest = [("  " + ln if ln.strip() else "") for ln in lines[1:]]
    return "\n".join([head] + rest)


class Paths:
    def __init__(self, repo: Path):
        self.repo = repo
        self.root = repo / cfg.LOOP
        self.state = self.root / "state.json"
        self.protocol = self.root / "PROTOCOL.md"
        self.notes = self.root / "NOTES.md"
        self.instructions = self.root / "INSTRUCTIONS.md"
        self.notebook = self.root / "NOTEBOOK.md"
        self.plan = self.root / "PLAN.md"
        self.kickoff = self.root / "KICKOFF.md"
        self.status_md = self.root / "STATUS.md"
        self.results = repo / cfg.RESULTS_FILE
        self.cps = self.root / "checkpoints"
        self.directives = self.root / "directives"
        self.archive = self.root / "archive"
        self.logs = self.root / "logs"
        self.record = repo / cfg.RECORD_DIR             # in the repository; only the loop writes it, at checkpoints
        self.capabilities = self.record / cfg.CAPABILITIES_FILE
        self.milestones = self.record / "MILESTONES.md"
        self.claims = self.record / "claims.jsonl"
        self.claims_md = self.record / "CLAIMS.md"
        self.findings = self.record / "findings.jsonl"  # the planner's findings, each over the claims that support it
        self.hypotheses = self.record / "hypotheses.jsonl"  # durable competing explanations, transitions & dead ends
        self.knowledge = self.record / "knowledge.jsonl"  # planner-curated cross-finding topic syntheses (with source pins)
        self.knowledge_state = self.root / "knowledge-state.json"  # UI-only suspensions (never dirties Git)
        self.decisions = self.record / "decisions.jsonl"
        self.progress = self.record / "progress.json"  # the planner's marks: where each milestone stands, its criteria
        self.pending = self.root / "record-pending.json"  # record changes held for the next checkpoint
        self.feed = self.root / "feed.jsonl"              # one line per step, checkpoint, question and answer
        self.telemetry = self.root / "telemetry.jsonl"    # phase start/end intervals for wall vs. agent time accounting
        self.steering = self.root / "steering.jsonl"      # private human <-> planner Direct the Planner history (never exported in snapshots)
        self.slides = self.root / "slides"                # the reporter's deck, its versions and its task cards
        self.deck = self.slides / "deck.html"
        self.deck_md = self.slides / "deck.md"            # the Markdown deck from before decks were HTML
        self.deck_versions = self.slides / "versions.jsonl"
        self.record_deck = self.record / "slides" / "deck.html"  # the copy committed with the record

    @property
    def no_ask(self) -> bool:
        """A project preference that survives stop, rollback and starting another run."""
        return (self.root / "no-ask").is_file()

    def set_no_ask(self, args: list) -> str:
        if args not in (["on"], ["off"]):
            raise ValueError("usage: no-ask on|off")
        flag = self.root / "no-ask"
        if args == ["on"]:
            self.root.mkdir(parents=True, exist_ok=True)
            if not self.no_ask:
                flag.touch(exist_ok=False)
            return "No-ask is on. Agents will decide within existing permissions."
        flag.unlink(missing_ok=True)
        return "No-ask is off. Agents can ask questions again."

    @property
    def objective(self) -> Path:  # the scientific objective (GOALS.md, the old name, until the loop next starts)
        return objective_file(self.record)

    def cp(self, k: int) -> Path:
        return self.cps / f"c{k:02d}"


class Agent:
    def __init__(self, aid: str, kind: str, role: str, team, name: str, cwd: Path):
        self.id, self.kind, self.role, self.team, self.name, self.cwd = aid, kind, role, team, name, cwd
        self.lock = threading.Lock()
        self.activity = "idle"
        self.since = time.time()

    def set(self, activity: str) -> None:
        self.activity, self.since = activity, time.time()

    @property
    def label(self) -> str:
        if self.team is None:
            return self.role
        if self.role in ("explorer", "synthesizer"):  # several per team: t1-s1, t1-s2, t1-synth
            return self.id.replace(".", "-")
        return f"{self.team}-{self.role}"
