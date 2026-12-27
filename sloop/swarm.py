"""Swarm exploration engine: isolated parallel coder worktrees, comparative Bug/Science review, and convergence."""
from __future__ import annotations

import json
import re
import shutil
import signal
import subprocess
import tempfile
import time
import traceback
from pathlib import Path

from . import config as cfg, guards
from .briefing import _kill_group, run_readonly_turn
from .gitops import (
    dirty,
    fetch_team_branch,
    git,
    git_head,
    git_ok,
    is_git,
    is_worktree,
    setup_team_checkout,
)
from .feed import parse_question_options
from .heavy_lock import heavy_lock_command, read_heavy_lock_state
from .herdr import AgentGone, HerdrError, StopLoop, herdr
from .util import (
    Agent,
    clip_words,
    first_line_of,
    heading_body,
    jsonl_dicts,
    load_json,
    save_json,
    parse_wait_for,
    read_marker,
    read_text,
    rel,
    section,
    strip_markers,
)


_SWARM_TERM_RE = re.compile(
    r"\b(?:swarms?|explorers?|parallel\s+(?:explor(?:ation|ers?)|approaches|branches|candidates|workers|agents))\b",
    re.I,
)
_SWARM_REJECT_RE = re.compile(
    r"\b(?:"
    r"no\s+(?:swarms?|explorers?)"
    r"|(?:don['’]?t|do\s+not|never|not\s+to)\s+(?:run|start|launch|use|do|trigger|queue)\s+"
    r"(?:a\s+|the\s+|any\s+)?(?:swarms?|explorers?)(?!\s+(?:yet|until|before|first)\b)"
    r"|(?:skip|cancel|abort|revoke|drop|decline|reject)\s+(?:the\s+|a\s+|any\s+)?(?:swarms?|explorers?)"
    r"|(?:without|instead\s+of|rather\s+than)\s+(?:a\s+|the\s+|any\s+)?(?:swarms?|explorers?)"
    r"|single[- ]path(?:\s+only)?"
    r")\b",
    re.I,
)
_SWARM_QUESTION_ONLY_RE = re.compile(
    r"^\s*(?:should|would|could|can|do\s+you\s+think|what\s+about|why|when|is\s+it|are\s+we)\b.*\?\s*$",
    re.I | re.S,
)
_SWARM_NEG_REPLY_RE = re.compile(
    r"^\s*(?:no\b|nope\b|nah\b|decline\b|reject\b|don['’]?t\b|do\s+not\b|skip\b|cancel\b|pass\b|not\s+now\b|hold\s+off\b)",
    re.I,
)


def _match_selected_option(reply: str, options: list):
    """Return the option dict from `parse_question_options` selected by `reply`, or None."""
    if not options:
        return None
    s = str(reply or "").strip()
    if not s:
        return None
    by_key = {str(o.get("key") or "").strip().upper(): o for o in options if o.get("key")}
    want = None
    for pat in (
        r"\b(?:option|answer|choice)\s+([A-H1-9])\b",
        r"^\s*([A-H1-9])\s*(?:$|[.:)\-–—])",
        r"\b(?:go\s+with|pick|choose|select|use|approve)\s+(?:option\s+)?([A-H1-9])\b",
    ):
        m = re.search(pat, s, re.I)
        if m:
            want = m.group(1).upper()
            break
    if want:
        if want in by_key:
            return by_key[want]
        # Map 1..9 <-> A..I when user types a number for lettered options (or vice versa)
        idx = (int(want) - 1) if want.isdigit() else (ord(want) - ord("A"))
        if 0 <= idx < len(options):
            return options[idx]
    if re.search(r"\b(?:recommend(?:ed|ation)?|your\s+pick)\b", s, re.I):
        rec = next((o for o in options if o.get("recommended")), None)
        if rec is not None:
            return rec
    return None


def eval_swarm_approval(reply: str, *, question: str = "", reason: str = "") -> str:
    """Inspect a human message/reply (and optional question context) for swarm authorization.
    Returns 'grant', 'revoke', or ''."""
    rep = str(reply or "").strip()
    if not rep:
        return ""
    if _SWARM_REJECT_RE.search(rep):
        return "revoke"
    if _SWARM_TERM_RE.search(rep):
        if not question and _SWARM_QUESTION_ONLY_RE.match(rep):
            return ""
        return "grant"
    q_all = f"{reason or ''}\n{question or ''}".strip()
    if q_all and _SWARM_TERM_RE.search(q_all):
        opts = parse_question_options(question).get("options") or []
        picked = _match_selected_option(rep, opts)
        if picked is not None:
            ptxt = f"{picked.get('title') or ''}\n{picked.get('detail') or ''}"
            if _SWARM_TERM_RE.search(ptxt) and not _SWARM_REJECT_RE.search(ptxt):
                return "grant"
            return ""
        if _SWARM_NEG_REPLY_RE.match(rep):
            return "revoke"
        return "grant"
    return ""


# ─────────────────────────── pure parsing & formatting ───────────────────────────

def _clean_approach_line(raw: str) -> tuple:
    """Parse `- s1: Name — charter` or `- Name: charter` into (slot_or_none, name, charter)."""
    s = re.sub(r"^\s*[-*•]\s*", "", str(raw or "").strip())
    s = re.sub(r"^\d+[.)]\s*", "", s).strip()
    if not s:
        return None, "", ""
    slot = None
    m_slot = re.match(r"^(?:\*\*)?(s\d+)(?:\*\*)?\s*[:—–-]\s*(.+)$", s, re.I)
    if m_slot:
        slot = m_slot.group(1).lower()
        s = m_slot.group(2).strip()
    # Split short name vs charter on em-dash / colon / bold title
    m_bold = re.match(r"^\*\*(.+?)\*\*\s*[:—–-]?\s*(.*)$", s)
    if m_bold:
        name = m_bold.group(1).strip().rstrip(":—–- ")
        charter = m_bold.group(2).strip() or name
        return slot, name, charter
    for sep in (" — ", " – ", " - ", ": "):
        if sep in s:
            left, right = s.split(sep, 1)
            if 2 <= len(left.strip()) <= 64 and right.strip():
                return slot, left.strip().strip("*`"), right.strip()
    return slot, clip_words(s, 48), s


def parse_swarm_approaches(text: str, max_explorers: int = 3) -> list:
    """Parse K orthogonal approach charters from either `### s1: <name>` sections or bullet lists.
    Supports optional `Seed: s1` metadata for round > 1 warm-start elites.
    Returns [{"slot": "s1", "name": ..., "charter": ..., "seed": None|"s1"}, ...]."""
    cap = max(1, int(max_explorers or 3))
    lines = str(text or "").splitlines()
    approaches = []
    cur = None
    for line in lines:
        mh = re.match(r"^#{3,4}\s+(?:(s\d+)\s*[:—–-]\s*)?(.+?)\s*$", line, re.I)
        if mh:
            raw_slot = (mh.group(1) or "").lower()
            raw_title = mh.group(2).strip().strip("*`")
            # Skip non-approach subheadings
            if raw_title.lower() in ("objective", "frozen dev evaluation", "dev evaluation",
                                     "locked held-out boundary", "held-out boundary", "approaches",
                                     "notes", "context", "rationale"):
                cur = None
                continue
            cur = {"slot": raw_slot or None, "name": raw_title, "lines": [], "seed": None}
            approaches.append(cur)
            continue
        if re.match(r"^#{1,2}\s+", line):
            cur = None
            continue
        if cur is not None:
            ms = re.match(r"^\s*[-*]?\s*(?:\*\*)?seed(?:\*\*)?\s*[:=]\s*(s\d+)\b", line, re.I)
            if ms:
                cur["seed"] = ms.group(1).lower()
            else:
                cur["lines"].append(line)
    out = []
    if approaches:
        for i, a in enumerate(approaches[:cap], 1):
            body = "\n".join(a["lines"]).strip()
            name = a["name"]
            seed = a["seed"]
            if not seed:
                ms = re.search(r"\(seed\s*:\s*(s\d+)\)", name, re.I)
                if ms:
                    seed = ms.group(1).lower()
                    name = re.sub(r"\s*\(seed\s*:\s*s\d+\)\s*", "", name, flags=re.I).strip()
            out.append({
                "slot": f"s{i}",
                "name": clip_words(name, 56) or f"Approach {i}",
                "charter": body or name,
                "seed": seed,
            })
        return out

    # Fallback: bullet/numbered list of approaches
    for line in lines:
        if not re.match(r"^\s*(?:[-*•]|\d+[.)])\s+\S", line):
            continue
        if re.match(r"^\s*[-*•]\s*(?:\*\*)?(?:explorers|max[_\s-]*rounds|models|eval|dev[_\s-]*eval|held[_\s-]*out|goal)\s*(?:\*\*)?:", line, re.I):
            continue
        _, name, charter = _clean_approach_line(line)
        if not name:
            continue
        seed = None
        ms = re.search(r"\bseed\s*[:=]\s*(s\d+)\b", charter, re.I)
        if ms:
            seed = ms.group(1).lower()
        out.append({
            "slot": f"s{len(out) + 1}",
            "name": clip_words(name, 56),
            "charter": charter,
            "seed": seed,
        })
        if len(out) >= cap:
            break
    return out


def parse_max_local_heavy(raw):
    """Parse Planner's per-swarm heavy-local concurrency limit: 0 (unlimited) or 1..8, or None if unset."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return max(0, min(8, raw))
    s = str(raw).strip().lower()
    if not s:
        return None
    if re.search(r"\b(?:unlimited|none|parallel|all|unbounded|no\s+limit)\b", s):
        return 0
    m = re.search(r"\d+", s)
    if m:
        return max(0, min(8, int(m.group(0))))
    return None


def parse_max_local_heavy_line(text: str):
    """Extract optional `Local heavy max: <N|unlimited>` from a Planner charter or directive."""
    for line in str(text or "").splitlines():
        m = re.match(
            r"^\s*[-*]?\s*(?:\*\*)?(?:local\s+heavy\s+max|heavy\s+local\s+max|max\s+local\s+heavy|local\s+concurrency)(?:\*\*)?\s*:\s*(.+)$",
            line, re.I,
        )
        if m:
            val = parse_max_local_heavy(m.group(1))
            if val is not None:
                return val
    return None


def parse_swarm_spec(workstream_body: str, default_explorers: int = None, default_rounds: int = None) -> dict:
    """Parse an optional `### Swarm` block inside a `PLAN.md` workstream. Returns dict or None."""
    body = heading_body(workstream_body or "", "Swarm")
    if not body:
        return None
    max_exp = int(default_explorers or cfg.SWARM_MAX_EXPLORERS)
    max_rnd = int(default_rounds or cfg.SWARM_MAX_ROUNDS)
    spec = {
        "goal": "",
        "explorers": max_exp,
        "max_rounds": max_rnd,
        "models": cfg.SWARM_EXPLORER_MODELS,
        "max_local_heavy": None,
        "dev_eval": "",
        "held_out": "",
        "approaches": [],
    }
    assignments = []
    for line in body.splitlines():
        m = re.match(r"^\s*[-*]?\s*(?:\*\*)?([A-Za-z][A-Za-z0-9 _-]{0,24})(?:\*\*)?\s*:\s*(.+)$", line)
        if not m:
            assignments.append(line)
            continue
        k = re.sub(r"[\s-]+", "_", m.group(1).strip().lower())
        v = m.group(2).strip()
        if k in ("explorers", "k", "count", "max_explorers"):
            try:
                spec["explorers"] = max(2, min(cfg.SWARM_MAX_EXPLORERS, int(re.search(r"\d+", v).group(0))))
            except (AttributeError, ValueError):
                pass
        elif k in ("rounds", "max_rounds"):
            try:
                spec["max_rounds"] = max(1, min(cfg.SWARM_MAX_ROUNDS, int(re.search(r"\d+", v).group(0))))
            except (AttributeError, ValueError):
                pass
        elif k in ("models", "model_strategy"):
            low = v.lower()
            if "same" in low or "self" in low:
                spec["models"] = "same"
            elif "diverse" in low or "frontier" in low:
                spec["models"] = "diverse_frontier"
        elif k in ("local_heavy_max", "heavy_local_max", "max_local_heavy", "local_concurrency", "heavy_max", "local_heavy"):
            mlh = parse_max_local_heavy(v)
            if mlh is not None:
                spec["max_local_heavy"] = mlh
        elif k in ("eval", "dev_eval", "benchmark", "dev_benchmark"):
            spec["dev_eval"] = v
        elif k in ("held_out", "heldout", "locked", "confirmatory"):
            spec["held_out"] = v
        elif k in ("goal", "objective"):
            spec["goal"] = v
        else:
            assignments.append(line)
    spec["approaches"] = parse_swarm_approaches("\n".join(assignments), max_explorers=spec["explorers"])
    return spec


def parse_swarm_contract(text: str, max_explorers: int = 3) -> dict:
    """Parse a `SWARM.md` contract into {objective, dev_eval, held_out, approaches}."""
    obj = section(text, "Objective") or heading_body(text, "Objective")
    dev_eval = (section(text, "Frozen dev evaluation") or section(text, "Dev evaluation")
                or heading_body(text, "Frozen dev evaluation") or heading_body(text, "Dev evaluation"))
    held_out = (section(text, "Locked held-out") or section(text, "Held-out")
                or heading_body(text, "Locked held-out") or heading_body(text, "Held-out"))
    app_sec = section(text, "Approaches") or text
    approaches = parse_swarm_approaches(app_sec, max_explorers=max_explorers)
    return {
        "objective": obj.strip(),
        "dev_eval": dev_eval.strip(),
        "held_out": held_out.strip(),
        "approaches": approaches,
    }


def render_swarm_contract(
    sw_id: str,
    goal: str,
    dev_eval: str,
    held_out: str,
    approaches: list,
    team_id: str,
    milestone: str = "",
    workstream: str = "",
) -> str:
    """Render a canonical `SWARM.md` frozen evaluation contract."""
    meta = [f"Team `{team_id}`"]
    if workstream:
        meta.append(f"workstream `{workstream}`")
    if milestone:
        meta.append(f"milestone `{milestone}`")
    lines = [
        f"# Swarm Contract `{sw_id}`",
        f"_{' · '.join(meta)}_",
        "",
        "## Objective",
        goal.strip() or "Explore distinct approaches to the active directive and converge on the strongest verified solution.",
        "",
        "## Frozen dev evaluation",
        dev_eval.strip() or "Evaluate every candidate with the same reproducible dev benchmark, baseline, and unit tests from the team directive. Report exact commands and metrics.",
        "",
        "## Locked held-out boundary",
        held_out.strip() or "Do NOT inspect, tune on, or fit to any locked held-out evaluation split or confirmatory test set during swarm exploration. Held-out confirmation runs only AFTER convergence on the single promoted winner.",
        "",
        "## Approaches",
    ]
    for i, a in enumerate(approaches or [], 1):
        slot = a.get("slot") or f"s{i}"
        name = a.get("name") or f"Approach {i}"
        charter = a.get("charter") or name
        lines += [f"### {slot}: {name}", charter, ""]
    return "\n".join(lines).rstrip() + "\n"


def _idea_key(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _idea_pool(fixed: list, batches: list) -> dict:
    """Stable anonymous IDs. Keep prescribed/seeded assignments first, collapse exact repeats."""
    ideas = {}
    names, bodies = set(), set()
    proposed = sorted((a for batch in batches for a in batch), key=lambda a: (a["name"], a["charter"]))
    for i, a in enumerate(fixed + proposed):
        name, body = _idea_key(a["name"]), _idea_key(a["charter"])
        if not name or not body or name in names or body in bodies:
            if i < len(fixed):
                raise ValueError("Repeated or empty required swarm approach")
            continue
        names.add(name)
        bodies.add(body)
        ideas[f"P{len(ideas) + 1}"] = a
    return ideas


def select_swarm_ideas(text: str, pool: dict, count: int, fixed: int) -> list:
    """Validate a partition of the submitted ideas and one representative per selected mechanism."""
    seen, families, picks = set(), set(), []
    for line in section(text, "Mechanism groups").splitlines():
        if not line.strip():
            continue
        parts = [s.strip().strip("*`") for s in line.strip().lstrip("-* ").split("|", 3)]
        if len(parts) != 4 or not parts[3] or not _idea_key(parts[1]):
            raise ValueError("Use one bullet per group: IDs | mechanism | chosen ID or - | reason")
        ids, family, pick, _ = parts
        family = _idea_key(family)
        if family in families:
            raise ValueError("Combine groups with the same mechanism")
        families.add(family)
        group = [s.strip().upper() for s in ids.split(",")]
        for pid in group:
            if pid not in pool or pid in seen:
                raise ValueError(f"Unknown or repeated proposal {pid}. Group each proposal exactly once")
            seen.add(pid)
        if pick != "-":
            if pick.upper() not in group:
                raise ValueError(f"Choose one ID within its own group or use - to skip it ({pick})")
            picks.append(pick.upper())
    if seen != set(pool):
        raise ValueError(f"Missing proposals: {', '.join(sorted(set(pool) - seen))}")
    if len(picks) != count or picks[:fixed] != list(pool)[:fixed]:
        raise ValueError(f"Select exactly {count} different groups, with required IDs first in order")
    return [dict(pool[pid], slot=f"s{i}") for i, pid in enumerate(picks, 1)]


def parse_swarm_decision(action: str, detail: str, valid_slots: list) -> dict:
    """Parse Planner's SWARM_DECISION marker detail into structured convergence instructions."""
    act = str(action or "").strip().upper()
    det = str(detail or "").strip()
    valid = [s.lower() for s in (valid_slots or [])]
    # Find slot references like s1, s2, Explorer 2
    found = []
    for m in re.finditer(r"\b(?:s|explorer\s*)(\d+)\b", det, re.I):
        cand = f"s{m.group(1)}"
        if cand in valid and cand not in found:
            found.append(cand)
    if act == "PROMOTE":
        return {"action": "PROMOTE", "slot": found[0] if found else None, "reason": det}
    if act == "SYNTHESIZE":
        return {"action": "SYNTHESIZE", "slots": found[:2], "reason": det}
    if act == "NEXT_ROUND":
        return {"action": "NEXT_ROUND", "reason": det}
    if act == "NO_WINNER":
        return {"action": "NO_WINNER", "reason": det}
    return {"action": act, "reason": det}


def parse_candidate_packet(text: str) -> dict:
    """Extract structured display fields from an explorer's CANDIDATE.md."""
    clean = strip_markers(text or "")
    approach = section(clean, "Approach")
    dev_eval = section(clean, "Dev evaluation") or section(clean, "Results")
    tradeoffs = section(clean, "Trade-offs") or section(clean, "Limitations")
    headline = ""
    for blk in (approach, clean):
        for ln in blk.splitlines():
            s = re.sub(r"\*\*|__|`", "", ln.strip().lstrip("-*# ")).strip()
            if s:
                headline = clip_words(s, 180)
                break
        if headline:
            break
    metrics_line = ""
    for ln in dev_eval.splitlines():
        s = re.sub(r"\*\*|__|`", "", ln.strip().lstrip("-* ")).strip()
        if s:
            metrics_line = clip_words(s, 180)
            break
    return {
        "headline": headline,
        "metrics": metrics_line,
        "tradeoffs": clip_words(tradeoffs, 200) if tradeoffs else "",
        "body": clean,
    }


def parse_comparative_notes(text: str, slots: list) -> dict:
    """Extract per-slot concise reviewer line (status/rank) from comparative Bug/Science review text."""
    out = {}
    clean = strip_markers(text or "")
    for slot in slots:
        # Match lines mentioning the slot like `- **s1**: VALID — ...` or `| s1 | ... |`
        pat = re.compile(rf"^\s*(?:[-*•|]\s*)?(?:\*\*)?{re.escape(slot)}\b(?:\*\*)?\s*[:|—–-]\s*(.+)$", re.I | re.M)
        m = pat.search(clean)
        if m:
            line = re.sub(r"\*\*|__|`|^\s*\|\s*|\s*\|\s*$", "", m.group(1)).strip()
            line = re.sub(r"\s*\|\s*", " · ", line)
            out[slot] = clip_words(line, 120)
    return out


# ─────────────────────────── git / worktree helpers ───────────────────────────

def diff_summary(repo: Path, base_head: str, cand_head: str) -> tuple:
    """Return (commit_count, diff_stat_text) between base_head and cand_head."""
    if not base_head or not cand_head or base_head == cand_head:
        return 0, ""
    try:
        cnt = int(git(repo, "rev-list", "--count", f"{base_head}..{cand_head}") or "0")
    except (RuntimeError, ValueError):
        cnt = 0
    try:
        stat = git(repo, "diff", "--stat", f"{base_head}..{cand_head}")
    except RuntimeError:
        stat = ""
    return cnt, stat


def remove_swarm_worktree(repo: Path, wd: Path, branch: str = "") -> None:
    """Cleanly remove a swarm explorer worktree/clone and delete its temporary branch."""
    if wd:
        cfg.untrust_folder(wd)  # the loop added it to Antigravity's trusted folders when an agent started there
    if wd and wd.exists():
        if is_git(repo) and is_worktree(wd):
            subprocess.run(["git", "worktree", "remove", "--force", str(wd)], cwd=repo, capture_output=True)
        if wd.exists():
            shutil.rmtree(wd, ignore_errors=True)
    if is_git(repo):
        subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True)
        if branch:
            subprocess.run(["git", "branch", "-D", branch], cwd=repo, capture_output=True)


def consume_swarm_auth(loop, cp: dict = None) -> str:
    """Consume one unit of human swarm authorization (caller holds `loop.lock`).
    Returns the authorization source string if authorized, else ''."""
    auth = loop.st.get("swarm_auth")
    if isinstance(auth, dict) and int(auth.get("remaining") or 0) > 0:
        src = str(auth.get("source") or "human")
        rem = int(auth.get("remaining") or 0) - 1
        loop.st["swarm_auth"] = dict(auth, remaining=rem) if rem > 0 else None
        return f"human:{src}"
    if isinstance(cp, dict) and cp.get("swarm_authorized"):
        cp["swarm_authorized"] = False
        return "human_checkpoint"
    return ""


def queue_authorized_swarm(loop, tid: str, name: str, body: str, *, cp: dict = None, label: str = "") -> bool:
    """Parse an optional `### Swarm` block in `body` and queue `pending_swarm` if human-authorized.
    Caller holds `loop.lock`. Returns True if a swarm was queued."""
    t = loop.team(tid)
    sw_spec = parse_swarm_spec(body)
    if not sw_spec or t.get("swarm") or t.get("pending_swarm"):
        return False
    if t.get("mode") == "confirmation":
        loop.ev(f"{tid}: swarms require exploration. Keeping authorization for a development directive.")
        return False
    auth_by = consume_swarm_auth(loop, cp)
    if auth_by:
        t["pending_swarm"] = {
            "goal": sw_spec.get("goal") or first_line_of(body, "Objective") or name,
            "explorers": sw_spec.get("explorers"),
            "max_rounds": sw_spec.get("max_rounds"),
            "model_strategy": sw_spec.get("models"),
            "max_local_heavy": sw_spec.get("max_local_heavy"),
            "approaches": sw_spec.get("approaches") or [],
            "dev_eval": sw_spec.get("dev_eval") or "",
            "held_out": sw_spec.get("held_out") or "",
            "authorized_by": auth_by,
        }
        where = f" from {label}" if label else ""
        loop.ev(f"{tid}: authorized swarm queued{where} ({auth_by})")
        return True
    loop.ev(f"{tid}: ignored unprompted ### Swarm block in PLAN.md (swarms require human request or approval)")
    return False


# ─────────────────────────── SwarmMixin (mixed into Loop) ───────────────────────────

_PROMOTION_NOTE = ("- Promotion establishes a development result only. Keep protected data closed. "
                   "Run the **locked held-out confirmatory check** only under a separate, explicit "
                   "confirmation directive with a frozen candidate and pre-registration.")


class SwarmMixin:
    """Coder-swarm execution inside a team: isolated explorer worktrees, comparative reviews, convergence."""

    def swarm_dir(self, sw_id: str) -> Path:
        return self.p.root / "swarms" / sw_id

    def swarm_auth_remaining(self) -> int:
        auth = self.st.get("swarm_auth")
        if not isinstance(auth, dict):
            return 0
        try:
            return max(0, int(auth.get("remaining") or 0))
        except (TypeError, ValueError):
            return 0

    def grant_swarm_auth(self, source: str, detail: str = "", count: int = 1) -> None:
        """Persist human swarm authorization across checkpoints until consumed by a swarm launch or revoked."""
        n = max(1, int(count or 1))
        with self.lock:
            cur = self.st.get("swarm_auth") if isinstance(self.st.get("swarm_auth"), dict) else {}
            rem = max(n, int(cur.get("remaining") or 0))
            self.st["swarm_auth"] = {
                "remaining": rem,
                "source": str(source or "human"),
                "detail": clip_words(str(detail or "").strip(), 160),
                "at": time.time(),
            }
            cp = self.st.get("checkpoint")
            if isinstance(cp, dict):
                cp["swarm_authorized"] = True
            self.save()
        self.ev(f"swarm authorization recorded ({source}; persists across checkpoints until launched)")

    def clear_swarm_auth(self, reason: str = "") -> None:
        """Clear any pending swarm authorization (e.g. when the human declines or cancels a swarm)."""
        changed = False
        with self.lock:
            if self.st.get("swarm_auth"):
                self.st["swarm_auth"] = None
                changed = True
            cp = self.st.get("checkpoint")
            if isinstance(cp, dict) and cp.get("swarm_authorized"):
                cp["swarm_authorized"] = False
                changed = True
            if changed:
                self.save()
        if changed and reason:
            self.ev(f"swarm authorization cleared ({reason})")

    def _consume_swarm_auth(self, cp: dict = None) -> str:
        return consume_swarm_auth(self, cp)

    def _queue_authorized_swarm(self, tid: str, name: str, body: str, *, cp: dict = None, label: str = "") -> bool:
        return queue_authorized_swarm(self, tid, name, body, cp=cp, label=label)

    def start_swarm(
        self,
        tid: str,
        goal: str,
        *,
        explorers: int = None,
        max_rounds: int = None,
        model_strategy: str = None,
        max_local_heavy: int = None,
        approaches: list = None,
        dev_eval: str = "",
        held_out: str = "",
        authorized_by: str = "human",
    ) -> dict:
        """Initialize a coder swarm on active team `tid`. Never auto-called without human authorization."""
        if not self.can_parallel():
            raise ValueError("swarm exploration requires a git repository with at least one commit on a branch")
        if tid not in self.st["teams"] or not self.team(tid).get("active"):
            raise ValueError(f"team {tid} is not active")
        t = self.team(tid)
        if t.get("mode") == "confirmation":
            raise ValueError(f"team {tid} has a frozen candidate. Assign exploration before launching a swarm.")
        if t.get("swarm"):
            raise ValueError(f"team {tid} is already running swarm {t['swarm']['id']}")
        k = max(2, min(cfg.SWARM_MAX_EXPLORERS, int(explorers or cfg.SWARM_MAX_EXPLORERS)))
        mr = max(1, min(cfg.SWARM_MAX_ROUNDS, int(max_rounds or cfg.SWARM_MAX_ROUNDS)))
        strat = str(model_strategy or cfg.SWARM_EXPLORER_MODELS or "diverse_frontier").strip().lower()
        if strat not in cfg.SWARM_MODEL_STRATEGIES:
            strat = cfg.SWARM_EXPLORER_MODELS
        wd = self.team_dir(tid)
        if self.is_isolated(tid):
            self.ensure_clone(tid)
        base_head = git_head(wd)
        if not base_head:
            raise ValueError(f"team {tid}'s working directory has no git HEAD commit")
        base_branch = t.get("branch") or self.st.get("branch")

        # Normalize supplied approaches (list of strings or dicts)
        norm_approaches = []
        for item in (approaches or []):
            if isinstance(item, dict) and (item.get("name") or item.get("charter")):
                norm_approaches.append({
                    "slot": f"s{len(norm_approaches) + 1}",
                    "name": clip_words(str(item.get("name") or item.get("charter")), 56),
                    "charter": str(item.get("charter") or item.get("name")).strip(),
                    "seed": item.get("seed"),
                })
            elif isinstance(item, str) and item.strip():
                _, nm, ch = _clean_approach_line(item)
                norm_approaches.append({
                    "slot": f"s{len(norm_approaches) + 1}",
                    "name": clip_words(nm, 56),
                    "charter": ch,
                    "seed": None,
                })
            if len(norm_approaches) >= k:
                break

        _idea_pool(norm_approaches, [])  # reject duplicate fixed assignments before opening a swarm
        with self.lock:
            seq = int(self.st.get("swarm_seq", 0) or 0) + 1
            self.st["swarm_seq"] = seq
            sw_id = f"sw{seq:03d}"
            sdir = self.swarm_dir(sw_id)
            sdir.mkdir(parents=True, exist_ok=True)
            contract_path = sdir / "SWARM.md"
            # An explicit full list needs no generation. With a requested count, fill any open slots.
            if explorers is None and len(norm_approaches) >= 2:
                k = len(norm_approaches)
            stage = "explore" if len(norm_approaches) == k else "brainstorm"
            if stage == "explore":
                contract_path.write_text(render_swarm_contract(
                    sw_id, goal, dev_eval, held_out, norm_approaches, tid,
                    milestone=t.get("milestone") or "", workstream=t.get("workstream") or "",
                ))
            sw = {
                "id": sw_id,
                "team": tid,
                "goal": (goal or "").strip() or (t.get("title") or t.get("workstream") or "Swarm exploration"),
                "milestone": t.get("milestone"),
                "workstream": t.get("workstream"),
                "authorized_by": authorized_by,
                "round": 1,
                "max_rounds": mr,
                "max_explorers": k,
                "model_strategy": strat,
                "max_local_heavy": parse_max_local_heavy(max_local_heavy),
                "base_head": base_head,
                "base_branch": base_branch,
                "stage": stage,
                "started_at": time.time(),
                "contract_file": rel(contract_path, self.repo),
                "dev_eval": dev_eval.strip(),
                "held_out": held_out.strip(),
                "approaches": norm_approaches,
                "explorers": {},
                "synthesizer": None,
                "reviews": {},
                "decision": None,
                "history": [],
                "outcome": None,
            }
            t["swarm"] = sw
            t["phase"] = "swarm"
            t["phase_started"] = time.time()
            t["step"] = None
            t["wait"] = None
            self.save()
        self.ev(f"{tid}: started swarm {sw_id} ({sw['max_explorers']} explorers, up to {mr} round(s), {strat}) — {clip_words(sw['goal'], 90)}")
        return sw

    def swarm_status(self, tid: str):
        """Compact live swarm status for `status()`, Command Center, and Agents."""
        t = self.st["teams"].get(tid) or {}
        sw = t.get("swarm")
        if not sw:
            return None
        hl = read_heavy_lock_state(self.repo)
        by_holder = hl.get("by_holder") or {}
        now = time.time()
        exps = []
        for slot in sorted((sw.get("explorers") or {}).keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
            e = sw["explorers"][slot]
            aid = e.get("agent_id")
            ag = self.agents.get(aid)
            act = ag.activity if ag else e.get("status", "pending")
            since = ag.since if ag else (e.get("started_at") or now)
            label = f"{tid}-{slot}"
            exps.append({
                "slot": slot,
                "label": label,
                "approach": e.get("approach") or slot,
                "kind": e.get("kind") or "",
                "model": e.get("model") or "",
                "status": e.get("status") or "pending",
                "activity": act,
                "min": max(0, int((now - since) / 60)),
                "commits": int(e.get("commits") or 0),
                "heavy": by_holder.get(label),
                "wait": bool(e.get("wait")),
            })
        synth = None
        if sw.get("synthesizer"):
            sy = sw["synthesizer"]
            ag = self.agents.get(sy.get("agent_id"))
            label = f"{tid}-synth"
            synth = {
                "label": label,
                "from_slots": list(sy.get("from_slots") or []),
                "kind": sy.get("kind") or "",
                "model": sy.get("model") or "",
                "status": sy.get("status") or "pending",
                "activity": ag.activity if ag else sy.get("status", "pending"),
                "min": max(0, int((now - (ag.since if ag else now)) / 60)),
                "heavy": by_holder.get(label),
            }
        return {
            "id": sw["id"],
            "goal": sw.get("goal") or "",
            "round": int(sw.get("round") or 1),
            "max_rounds": int(sw.get("max_rounds") or 1),
            "stage": sw.get("stage") or "charter",
            "model_strategy": sw.get("model_strategy") or "diverse_frontier",
            "heavy_lock": {"running": len(hl.get("running") or []), "waiting": len(hl.get("waiting") or [])},
            "explorers": exps,
            "synthesizer": synth,
        }

    # ── agent & worktree lifecycle for explorers ──

    def _register_swarm_agent(self, tid: str, slot: str, role: str, spec: dict, wd: Path, approach: str = "") -> Agent:
        aid = f"{tid}.{slot}"
        name = f"{self.st['prefix']}-{tid}-{slot}"
        kind = spec["kind"]
        args = list(spec.get("args") or [])
        model = spec.get("model") or cfg.agent_model_label(kind, args=args)
        with self.lock:
            self.st["agents"][aid] = {
                "name": name,
                "kind": kind,
                "role": role,
                "team": tid,
                "workdir": rel(wd, self.repo),
                "args": args,
                "model": model,
                "swarm_slot": slot,
                "approach": approach,
                "fresh": True,
                "compact": False,
                "turns": 0,
                "turns_since_reset": 0,
                "turns_since_compact": 0,
                "pane": None,
            }
            self.save()
        a = Agent(aid, kind, role, tid, name, wd)
        self.agents[aid] = a
        return a

    def _ensure_swarm_agent_pane(self, a: Agent, sw_id: str, slot: str) -> None:
        if self.agent_alive(a):
            return
        label = f"loop:{self.st['prefix']}:{sw_id}:{slot}"
        pane = self.new_workspace(label, a.cwd)
        time.sleep(0.5 if cfg.CLEAR_WAIT_SEC == 0 else 1.5)
        self.start_agent(a, pane)

    def _close_swarm_agents(self, tid: str, sw: dict, slots=None) -> None:
        """Close explorer/synthesizer herdr panes and remove their transient registrations."""
        targets = []
        if slots is None:
            for e in (sw.get("explorers") or {}).values():
                if e.get("agent_id"):
                    targets.append(e["agent_id"])
            sy = sw.get("synthesizer")
            if sy and sy.get("agent_id"):
                targets.append(sy["agent_id"])
        else:
            for s in slots:
                targets.append(f"{tid}.{s}")
        for aid in targets:
            ast = self.st["agents"].get(aid)
            pane = ast.get("pane") if isinstance(ast, dict) else None
            if pane:
                try:
                    herdr("pane", "close", str(pane))
                except HerdrError:
                    pass
            with self.lock:
                self.st["agents"].pop(aid, None)
                self.holds.pop(aid, None)
                self.st.get("tells", {}).pop(aid, None)
            self.agents.pop(aid, None)
        with self.lock:
            self.save()

    def _mirror_into_explorer(self, tid: str, sw: dict, wd: Path) -> None:
        dst = wd / cfg.LOOP
        dst.mkdir(parents=True, exist_ok=True)
        for name in cfg.SHARED_FILES:
            s = self.p.root / name
            if s.exists():
                shutil.copy2(s, dst / name)
        t_dir = self.loop_dir(tid) / "DIRECTIVE.md"
        if t_dir.exists():
            shutil.copy2(t_dir, dst / "DIRECTIVE.md")
        cf = self.repo / sw["contract_file"]
        if cf.exists():
            shutil.copy2(cf, dst / "SWARM.md")

    def _collect_explorer_results(self, tid: str, sw: dict, slot: str, wd: Path, mark: int) -> list:
        """Append any new experiment registry entries from an explorer into the main results.jsonl,
        tagged with swarm metadata so pruned/negative experiments stay auditable."""
        src = wd / cfg.RESULTS_FILE
        lines = read_text(src).splitlines()
        new_lines = [ln for ln in lines[mark:] if ln.strip()]
        added = []
        if not new_lines:
            return added
        with self.lock:
            self.p.results.parent.mkdir(parents=True, exist_ok=True)
            with self.p.results.open("a", encoding="utf-8") as f:
                for raw in new_lines:
                    try:
                        obj = json.loads(raw)
                        if isinstance(obj, dict):
                            obj.setdefault("team", tid)
                            obj["mode"] = "exploration"
                            obj["swarm"] = sw["id"]
                            obj["swarm_round"] = sw["round"]
                            obj["swarm_slot"] = slot
                            f.write(json.dumps(obj) + "\n")
                            added.append(obj)
                    except json.JSONDecodeError:
                        continue
        return added

    def _cleanup_round_worktrees(self, sw: dict, round_no: int = None, keep_branches=()) -> None:
        keep = set(keep_branches or ())
        entries = list((sw.get("explorers") or {}).values()) if round_no is None else [
            e for e in (sw.get("explorers") or {}).values()
        ]
        for e in entries:
            br = e.get("branch") or ""
            if br in keep:
                continue
            wd = self.repo / e["workdir"] if e.get("workdir") else None
            remove_swarm_worktree(self.repo, wd, branch=br)
        # Also clean historical archived worktrees if requested on final cleanup
        if round_no is None:
            for h in sw.get("history") or []:
                for e in (h.get("explorers") or {}).values():
                    br = e.get("branch") or ""
                    if br in keep:
                        continue
                    wd = self.repo / e["workdir"] if e.get("workdir") else None
                    remove_swarm_worktree(self.repo, wd, branch=br)
            sy = sw.get("synthesizer")
            if sy:
                br = sy.get("branch") or ""
                if br not in keep:
                    wd = self.repo / sy["workdir"] if sy.get("workdir") else None
                    remove_swarm_worktree(self.repo, wd, branch=br)

    # ── stage execution ──

    def phase_swarm(self, tid: str) -> None:
        t = self.team(tid)
        sw = t.get("swarm")
        if not sw:
            return self.set_team_phase(tid, "coder")
        if self.check_disk_guard():
            return
        stage = sw.get("stage", "charter")
        if stage == "brainstorm" or (stage == "charter" and "idea_pool" not in sw):
            self._swarm_stage_brainstorm(tid, sw)
        elif stage == "charter":
            self._swarm_stage_charter(tid, sw)
        elif stage == "explore":
            self._swarm_stage_explore(tid, sw)
        elif stage == "review":
            self._swarm_stage_review(tid, sw)
        elif stage == "decide":
            self._swarm_stage_decide(tid, sw)
        elif stage == "synthesize":
            self._swarm_stage_synthesize(tid, sw)
        elif stage == "synth_review":
            self._swarm_stage_synth_review(tid, sw)
        else:
            self._finish_swarm(tid, sw, outcome={"decision": "NO_WINNER", "reason": f"unknown swarm stage {stage}"})

    def stop_brainstorming(self) -> None:
        for proc in self.idea_procs.copy():
            if proc.poll() is None:
                _kill_group(proc, signal.SIGTERM)

    def _brainstorm_slot(self, spec: dict, prompt: str, path: Path) -> list:
        """One fresh, read-only call. Never pass a coding agent's write or permission flags."""
        cached = load_json(path, {}).get("ideas")
        if cached:
            return cached
        if self.stop_req.is_set() or self.exiting.is_set():
            return []
        kind = spec["kind"]
        model, effort = cfg._parse_args_model_effort(spec["args"])
        args = ["--model", model] if model else []
        if effort and kind == "claude":
            args += ["--effort", effort]
        if effort and kind == "codex":
            args += ["-c", f'model_reasoning_effort="{effort}"']
        running = None

        def track(proc):
            nonlocal running
            running = proc
            with self.lock:
                self.idea_procs.add(proc)

        try:
            with tempfile.TemporaryDirectory(prefix="sloop-ideas-") as tmp:
                text, _, err = run_readonly_turn(
                    {"kind": kind, "args": args}, prompt, Path(tmp), no_tools=True,
                    on_proc=track, is_stopped=self.exiting.is_set, what="Swarm brainstorming",
                )
        except OSError as exc:
            text, err = "", str(exc)
        finally:
            with self.lock:
                self.idea_procs.discard(running)
        # Only the Planner can seed a branch. An idea is data, never an instruction to the loop.
        ideas = [{"name": a["name"], "charter": " ".join(a["charter"].split())[:1800]}
                 for a in parse_swarm_approaches(text) if a["charter"] != a["name"]]
        if err or len(_idea_pool([], [ideas])) < 2:
            self.ev(f"{path.parent.parent.name} {spec['slot']} brainstorming failed: "
                    + (err or "fewer than two distinct proposals"))
            return []
        save_json(path, {"model": spec["model"], "ideas": ideas})
        return ideas

    def _swarm_stage_brainstorm(self, tid: str, sw: dict) -> None:
        k = sw["max_explorers"]
        rdir = self.swarm_dir(sw["id"]) / f"r{sw['round']}"
        rdir.mkdir(parents=True, exist_ok=True)
        brief = rdir / "brief.md"
        if not brief.exists():
            brief.write_text(self.swarm_idea_brief(tid, sw))
        cfg.reload_if_changed()
        specs = cfg.resolve_swarm_explorer_specs(k, strategy=sw["model_strategy"])
        self.ev(f"{tid} swarm {sw['id']}: gathering independent ideas from {k} explorers")
        common = read_text(brief)
        batches = self.parallel([(self._brainstorm_slot, spec, self.swarm_idea_prompt(common, i),
                                  rdir / f"ideas-{spec['slot']}.json") for i, spec in enumerate(specs)])
        if self.stop_req.is_set() or self.exiting.is_set():
            raise StopLoop("stopped during swarm brainstorming")
        pool = _idea_pool(sw["approaches"], batches)
        if sum(bool(b) for b in batches) < 2:
            raise RuntimeError("Fewer than two explorers returned ideas. Check the activity log and resume to retry")
        if len(pool) < k:
            # Successful but identical batches would otherwise be reused forever on resume.
            for spec in specs:
                path = rdir / f"ideas-{spec['slot']}.json"
                if path.exists():
                    path.replace(path.with_suffix(".previous.json"))
            raise RuntimeError(f"Only {len(pool)} distinct ideas for {k} slots. Resume to brainstorm again")
        fixed = len(sw["approaches"])
        lines = ["# Independent proposals", ""]
        for i, (pid, app) in enumerate(pool.items()):
            label = " (required)" if i < fixed else ""
            lines += [f"### {pid}{label} — {app['name']}", app["charter"], ""]
        (rdir / "ideas.md").write_text("\n".join(lines))
        with self.lock:
            sw["idea_pool"] = pool
            sw["stage"] = "charter"
            self.save()

    def _swarm_stage_charter(self, tid: str, sw: dict) -> None:
        """The Planner groups ideas. Only submitted representatives can become explorer assignments."""
        a = self.agents["planner"]
        rdir = self.swarm_dir(sw["id"]) / f"r{sw['round']}"
        card, out = rdir / "charter.task.md", rdir / "charter.md"
        v, det, bad = self.marker_turn(
            a, card, lambda f: self.swarm_charter_card(tid, sw, rdir / "ideas.md", out, f),
            out, "PLAN", "CONTINUE", f"swarm {sw['id']} charter",
        )
        if bad and self.stop_req.is_set():
            raise StopLoop("stopped during swarm charter")
        for attempt in range(2):
            v, det = self.resolve_human(a, card, out, "PLAN", v, det, "CONTINUE")
            text = read_text(out)
            try:
                if v != "CONTINUE" or not read_marker(out, "PLAN"):
                    raise ValueError("Finish the selection with PLAN: CONTINUE")
                approaches = select_swarm_ideas(text, sw["idea_pool"], sw["max_explorers"], len(sw["approaches"]))
                dev = sw["dev_eval"] or section(text, "Frozen dev evaluation")
                held = sw["held_out"] or section(text, "Locked held-out")
                if not dev or not held:
                    raise ValueError("Include the dev benchmark and the locked held-out boundary")
                break
            except ValueError as exc:
                if attempt:
                    raise RuntimeError(f"Invalid swarm selection: {exc}. Correct {self.R(a, out)} and resume")
                self.followup(a, f"{exc}. Correct `{self.R(a, out)}` per `{self.R(a, card)}` and stop.")
                v, det = read_marker(out, "PLAN") or ("CONTINUE", "")
        chosen_mlh = parse_max_local_heavy_line(text)
        contract = self.swarm_dir(sw["id"]) / "SWARM.md" if sw["round"] == 1 else rdir / "SWARM.md"
        contract.write_text(render_swarm_contract(
            sw["id"], sw["goal"], dev, held, approaches, tid,
            milestone=sw.get("milestone") or "", workstream=sw.get("workstream") or "",
        ))
        with self.lock:
            sw.update(approaches=approaches, dev_eval=dev, held_out=held,
                      contract_file=rel(contract, self.repo), stage="explore",
                      **({"max_local_heavy": chosen_mlh} if chosen_mlh is not None else {}))
            del sw["idea_pool"]
            self.save()
        names = ", ".join(f"{x['slot']}={x['name']}" for x in approaches)
        self.ev(f"{tid} swarm {sw['id']}: charter ready ({names})")

    def _run_explorer_slot(self, tid: str, sw: dict, slot: str) -> None:
        """Run one isolated explorer in its own git worktree, supporting parallel external WAIT_FOR jobs."""
        rnd = sw["round"]
        e = sw["explorers"][slot]
        if e.get("status") in ("ready", "abandoned", "error"):
            return
        wd = self.repo / e["workdir"]
        a = self.agents[e["agent_id"]]
        rdir = self.swarm_dir(sw["id"]) / f"r{rnd}"
        rdir.mkdir(parents=True, exist_ok=True)
        card = wd / cfg.LOOP / "explorer.task.md"
        out = wd / cfg.LOOP / "CANDIDATE.md"
        mirror_out = rdir / f"{slot}-candidate.md"
        results_mark = int(e.get("results_mark") or 0)
        with self.lock:
            e["status"] = "running"
            e["started_at"] = e.get("started_at") or time.time()
            self.save()
        try:
            self._ensure_swarm_agent_pane(a, sw["id"], slot)
            v, det, bad = self.marker_turn(
                a, card, lambda f: self.swarm_explorer_card(tid, sw, slot, out, f),
                out, "EXPLORER", "ABANDONED", f"swarm {sw['id']} {slot}",
            )
            if bad and self.stop_req.is_set():
                raise StopLoop(f"stopped during swarm {sw['id']} {slot}")
            v, det = self.resolve_human(a, card, out, "EXPLORER", v, det, "ABANDONED")

            # Support per-explorer WAITING (e.g. external Unity / SLURM cluster jobs running in parallel!)
            if v == "WAITING":
                w = parse_wait_for(read_text(out))
                if w and (w["kind"] != "cmd" or cfg.ALLOW_WAIT_COMMANDS):
                    w["since"] = time.time()
                    with self.lock:
                        e["status"] = "waiting"
                        e["wait"] = w
                        self.save()
                    a.set(f"background job running ({slot})")
                    wait_res = "timeout"
                    try:
                        while True:
                            if w["kind"] == "file":
                                met = (wd / w["target"]).exists()
                            else:
                                try:
                                    met = subprocess.run(w["target"], shell=True, cwd=wd, capture_output=True, timeout=60).returncode == 0
                                except subprocess.TimeoutExpired:
                                    met = False
                            if met:
                                wait_res = "finished"
                                break
                            if time.time() > w["since"] + cfg.WAIT_MAX_HOURS * 3600:
                                wait_res = "timeout"
                                break
                            for _ in range(max(1, self.wait_poll)):
                                if self.stop_req.is_set() or self.exiting.is_set():
                                    raise StopLoop(f"stopped while swarm {slot} waited on job")
                                time.sleep(1)
                    finally:
                        a.set("idle")
                    with self.lock:
                        e["wait"] = None
                        e["status"] = "running"
                        self.save()
                    self.ev(f"{tid} swarm {sw['id']} {slot}: external job {wait_res}; collecting final candidate")
                    card2 = wd / cfg.LOOP / "explorer-finish.task.md"
                    v, det, bad = self.marker_turn(
                        a, card2, lambda f: self.swarm_explorer_finish_card(tid, sw, slot, out, wait_res, w, f),
                        out, "EXPLORER", "CANDIDATE_READY", f"swarm {sw['id']} {slot} finish",
                    )
                    v, det = self.resolve_human(a, card2, out, "EXPLORER", v, det, "ABANDONED")
                else:
                    v = "CANDIDATE_READY"

            # Mirror CANDIDATE.md into shared swarm round folder so comparative reviewers & feed can read it directly
            cand_text = read_text(out)
            if cand_text:
                mirror_out.write_text(cand_text)
            fetch_team_branch(self.repo, wd, e["branch"])
            rules = guards.load(self.repo)
            if rules:
                guards.check(self.repo, wd, rules, base=e.get("base_head") or sw["base_head"])
                guards.check_branch(self.repo, e["branch"], rules, merging=True)
            cand_head = git_head(wd)
            commits, stat = diff_summary(self.repo, e.get("base_head") or sw["base_head"], cand_head or "")
            self._collect_explorer_results(tid, sw, slot, wd, results_mark)
            pkt = parse_candidate_packet(cand_text)
            status = "abandoned" if v == "ABANDONED" else "ready"
            with self.lock:
                e.update(
                    status=status,
                    marker=v,
                    detail=det,
                    head=cand_head,
                    commits=commits,
                    diff_stat=stat,
                    candidate_file=rel(mirror_out, self.repo) if mirror_out.exists() else rel(out, self.repo),
                    summary=pkt["headline"],
                    metrics=pkt["metrics"],
                    tradeoffs=pkt["tradeoffs"],
                    finished_at=time.time(),
                )
                self.save()
            self.ev(f"{tid} swarm {sw['id']} r{rnd} {slot} ({e['approach']}): {status} ({commits} commit(s))")
        except StopLoop:
            raise
        except (AgentGone, HerdrError, Exception) as exc:
            cfg.log.warning("swarm %s %s failed: %s\n%s", sw["id"], slot, exc, traceback.format_exc())
            with self.lock:
                e.update(status="error", error=str(exc)[:240], finished_at=time.time())
                self.save()
            self.ev(f"{tid} swarm {sw['id']} r{rnd} {slot}: error ({str(exc)[:120]}) — continuing with peer explorers")

    def _swarm_stage_explore(self, tid: str, sw: dict) -> None:
        """Phase 1: Create K isolated explorer worktrees and run all K explorers in parallel with zero cross-talk."""
        rnd = sw["round"]
        approaches = list(sw.get("approaches") or [])
        if not approaches:
            sw["stage"] = "charter"
            self.save()
            return
        cfg.reload_if_changed()  # explorer models picked in Settings since the run started
        specs = cfg.resolve_swarm_explorer_specs(len(approaches), strategy=sw.get("model_strategy"))
        sdir = self.swarm_dir(sw["id"])
        rdir = sdir / f"r{rnd}"
        rdir.mkdir(parents=True, exist_ok=True)
        prev_branches = {}
        if sw.get("history"):
            for slot_k, prev_e in (sw["history"][-1].get("explorers") or {}).items():
                if prev_e.get("branch"):
                    prev_branches[slot_k] = prev_e["branch"]

        # Create worktrees & register explorer agents (idempotent on resume!)
        for app, spec in zip(approaches, specs):
            slot = app["slot"]
            if slot in sw.get("explorers", {}) and (self.repo / sw["explorers"][slot]["workdir"] / ".git").exists():
                e = sw["explorers"][slot]
                wd = self.repo / e["workdir"]
                if f"{tid}.{slot}" not in self.agents:  # resumed: the model it runs, not today's settings
                    self._register_swarm_agent(tid, slot, "explorer", {"kind": e.get("kind") or spec["kind"],
                                               "args": list(e["args"]) if e.get("args") is not None else spec["args"],
                                               "model": e.get("model") or spec["model"]}, wd, approach=app["name"])
                continue
            wd = sdir / f"r{rnd}-{slot}"
            branch = f"loop/{self.st['run_id']}-{sw['id']}-r{rnd}-{slot}"
            seed_slot = app.get("seed")
            start_ref = prev_branches.get(seed_slot) if seed_slot else None
            if not start_ref or not git_ok(self.repo, "rev-parse", "--verify", start_ref):
                start_ref = sw["base_head"]
            mode, linked = setup_team_checkout(self.repo, wd, start_ref, branch)
            self._mirror_into_explorer(tid, sw, wd)
            base_head = git_head(wd) or sw["base_head"]
            mark = len(read_text(wd / cfg.RESULTS_FILE).splitlines())
            a = self._register_swarm_agent(tid, slot, "explorer", spec, wd, approach=app["name"])
            with self.lock:
                sw.setdefault("explorers", {})[slot] = {
                    "slot": slot,
                    "agent_id": a.id,
                    "name": a.name,
                    "kind": spec["kind"],
                    "args": list(spec["args"]),
                    "model": spec["model"],
                    "approach": app["name"],
                    "charter": app["charter"],
                    "seed": seed_slot,
                    "workdir": rel(wd, self.repo),
                    "branch": branch,
                    "base_head": base_head,
                    "results_mark": mark,
                    "status": "pending",
                    "wait": None,
                    "head": base_head,
                    "commits": 0,
                    "diff_stat": "",
                    "candidate_file": "",
                    "summary": "",
                    "metrics": "",
                    "tradeoffs": "",
                    "error": None,
                    "started_at": None,
                    "finished_at": None,
                }
                self.save()
            self.ev(f"{tid} swarm {sw['id']} r{rnd} {slot}: created {mode} ({spec['model'] or spec['kind']})"
                    + (f", seeded from {seed_slot}" if seed_slot else ""))

        # Run all explorers in parallel (zero cross-talk during the round)
        slots = [a["slot"] for a in approaches]
        jobs = [(self._run_explorer_slot, tid, sw, slot) for slot in slots]
        self.parallel(jobs)

        if self.stop_req.is_set():
            raise StopLoop("stopped during swarm exploration round")

        # Write compact side-by-side comparison packet for shared Bug + Science reviewers
        compare_path = rdir / "compare.md"
        compare_path.write_text(self._build_compare_packet(tid, sw))
        with self.lock:
            sw["compare_file"] = rel(compare_path, self.repo)
            sw["stage"] = "review"
            self.save()
        ready_n = sum(1 for e in sw["explorers"].values() if e.get("status") == "ready")
        self.ev(f"{tid} swarm {sw['id']} r{rnd}: exploration complete ({ready_n}/{len(slots)} ready); starting comparative review")

    def _build_compare_packet(self, tid: str, sw: dict) -> str:
        """Build `.herdr-loop/swarms/<sw_id>/r<N>/compare.md` summarizing all K candidates side-by-side."""
        rnd = sw["round"]
        lines = [
            f"# Swarm `{sw['id']}` — Round {rnd}/{sw['max_rounds']} Comparative Candidate Packet",
            f"_Team `{tid}` · Goal: {sw.get('goal') or ''}_",
            "",
            "## Summary table",
            "| Slot | Approach | Model | Status | Commits | Worktree (read-only) | Key dev metrics |",
            "|---|---|---|---|---:|---|---|",
        ]
        exps = sw.get("explorers") or {}
        for slot in sorted(exps.keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
            e = exps[slot]
            metrics = (e.get("metrics") or e.get("error") or e.get("summary") or "—").replace("|", "/")
            lines.append(
                f"| `{slot}` | {e.get('approach', slot).replace('|', '/')} | {(e.get('model') or e.get('kind') or '').replace('|', '/')} "
                f"| `{e.get('status')}` | {e.get('commits', 0)} | `{e.get('workdir', '')}` | {clip_words(metrics, 100)} |"
            )
        lines.append("")
        for slot in sorted(exps.keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
            e = exps[slot]
            lines += [
                f"## Candidate `{slot}`: {e.get('approach', slot)}",
                f"- **Model:** {e.get('model') or e.get('kind')} · **Status:** `{e.get('status')}` · **Branch:** `{e.get('branch')}` · **Worktree:** `{e.get('workdir')}`",
                f"- **Charter:** {e.get('charter', '')}",
            ]
            if e.get("diff_stat"):
                lines += ["- **Diff stat vs base:**", "```", e["diff_stat"], "```"]
            if e.get("error"):
                lines.append(f"- **Error:** {e['error']}")
            cfile = self.repo / e["candidate_file"] if e.get("candidate_file") else None
            body = strip_markers(read_text(cfile)) if cfile and cfile.exists() else ""
            if body:
                lines += ["", body, ""]
            else:
                lines += ["", "_No CANDIDATE.md written._", ""]
        return "\n".join(lines).rstrip() + "\n"

    def _swarm_stage_review(self, tid: str, sw: dict) -> None:
        """Phase 2: Team's shared Bug Reviewer and Science Reviewer audit all K candidates side-by-side (fail-closed)."""
        rnd = sw["round"]
        rdir = self.swarm_dir(sw["id"]) / f"r{rnd}"
        rdir.mkdir(parents=True, exist_ok=True)
        jobs = []
        for role in cfg.REVIEW_ROLES:
            a = self.agent_of(tid, role)
            card = rdir / f"review-{role}.task.md"
            out = rdir / f"review-{role}.md"
            jobs.append((
                self.review_turn, a, card,
                (lambda f, role=role, out=out: self.swarm_review_card(tid, sw, role, out, f)),
                out, "SWARM_REVIEW", f"swarm {sw['id']} r{rnd} review", "swarm", None, None,
            ))
        results = self.parallel(jobs)
        slots = sorted((sw.get("explorers") or {}).keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0))
        reviews = {}
        for role, (v, det, skipped) in zip(cfg.REVIEW_ROLES, results):
            a = self.agent_of(tid, role)
            out = rdir / f"review-{role}.md"
            if not skipped:
                v, det = self.resolve_human(a, rdir / f"review-{role}.task.md", out, "SWARM_REVIEW", v, det, "REVIEWED")
                self.scan_record(a, out, {"team": tid, "swarm": sw["id"], "round": rnd})
            txt = read_text(out)
            reviews[role] = {
                "verdict": v,
                "skipped": bool(skipped),
                "file": rel(out, self.repo),
                "notes_by_slot": parse_comparative_notes(txt, slots),
                "summary": clip_words(strip_markers(section(txt, "For the human") or txt), 400),
            }
        with self.lock:
            sw["reviews"] = reviews
            sw["stage"] = "decide"
            self.save()
        self.ev(f"{tid} swarm {sw['id']} r{rnd}: comparative review done ("
                + ", ".join(f"{r} {reviews[r]['verdict']}" for r in cfg.REVIEW_ROLES) + ")")

    def _swarm_stage_decide(self, tid: str, sw: dict) -> None:
        """Phase 3: Planner picks PROMOTE, SYNTHESIZE, NEXT_ROUND (if round < max_rounds), or NO_WINNER."""
        rnd = sw["round"]
        is_final = rnd >= sw["max_rounds"]
        a = self.agents["planner"]
        rdir = self.swarm_dir(sw["id"]) / f"r{rnd}"
        next_dir = self.swarm_dir(sw["id"]) / f"r{rnd + 1}"
        next_app_file = next_dir / "approaches.md"
        card = rdir / "decide.task.md"
        out = rdir / "decide.md"

        v, det, bad = self.marker_turn(
            a, card, lambda f: self.swarm_decide_card(tid, sw, out, next_app_file, f),
            out, "SWARM_DECISION", "NO_WINNER", f"swarm {sw['id']} r{rnd} decision",
        )
        if bad and self.stop_req.is_set():
            raise StopLoop("stopped during swarm decision")
        v, det = self.resolve_human(a, card, out, "SWARM_DECISION", v, det, "NO_WINNER")
        self.scan_record(a, out, {"team": tid, "swarm": sw["id"], "round": rnd})

        slots = sorted((sw.get("explorers") or {}).keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0))
        ready_slots = [s for s in slots if sw["explorers"][s].get("status") == "ready"]
        bug_notes = ((sw.get("reviews") or {}).get("bugs") or {}).get("notes_by_slot") or {}
        disqualified = {
            s for s in slots
            if re.search(r"\bDISQUALIFIED\b", str(bug_notes.get(s) or ""), re.I)
            and not re.search(r"\b(?:not|never|none)\s+disqualified\b", str(bug_notes.get(s) or ""), re.I)
        }
        valid_ready = [s for s in ready_slots if s not in disqualified]
        dec = parse_swarm_decision(v, det, slots)

        # Enforce hard convergence guarantee on final round + valid (non-disqualified, ready) slot choices
        def _decision_problem(d: dict) -> str:
            if d["action"] == "NEXT_ROUND" and is_final:
                return (f"This is the final allowed round ({rnd}/{sw['max_rounds']}), so `NEXT_ROUND` is not allowed. "
                        f"Choose `SWARM_DECISION: PROMOTE: <slot>`, `SWARM_DECISION: SYNTHESIZE: <s_i>, <s_j>`, or `SWARM_DECISION: NO_WINNER: <reason>`.")
            if d["action"] == "PROMOTE":
                slot = d.get("slot")
                if not slot or slot not in valid_ready:
                    why = f"`{slot}` was DISQUALIFIED by the Bug Reviewer" if slot in disqualified else f"`{slot}` is not a valid ready candidate" if slot else "no slot was named"
                    opts = f"valid ready slots ({', '.join(valid_ready)})" if valid_ready else "none available — use `NO_WINNER`"
                    return f"`PROMOTE` cannot use `{slot or ''}` ({why}); choose from {opts}."
            if d["action"] == "SYNTHESIZE":
                chosen = d.get("slots") or []
                bad_slots = [s for s in chosen if s not in valid_ready]
                if len(chosen) < 2 or bad_slots:
                    opts = ", ".join(valid_ready) if len(valid_ready) >= 2 else "none (fewer than two valid ready slots — use PROMOTE or NO_WINNER)"
                    return f"`SYNTHESIZE` requires two distinct valid (non-disqualified, ready) slots ({opts})."
            return ""

        need_fix = _decision_problem(dec)
        if need_fix:
            self.followup(a, need_fix + f" Update `{self.R(a, out)}` and stop.")
            m = read_marker(out, "SWARM_DECISION")
            if m:
                v, det = m
                dec = parse_swarm_decision(v, det, slots)
            if _decision_problem(dec):
                if dec["action"] == "NEXT_ROUND" and is_final:
                    dec = {"action": "PROMOTE", "slot": valid_ready[0], "reason": "final round fallback to top valid ready candidate"} if valid_ready else {"action": "NO_WINNER", "reason": "final round reached without a valid (non-disqualified) winner"}
                elif dec["action"] == "PROMOTE":
                    dec = {"action": "PROMOTE", "slot": valid_ready[0], "reason": det} if valid_ready else {"action": "NO_WINNER", "reason": det or "no valid (non-disqualified) slot available"}
                elif dec["action"] == "SYNTHESIZE":
                    kept = [s for s in (dec.get("slots") or []) if s in valid_ready]
                    if len(kept) >= 2:
                        dec["slots"] = kept[:2]
                    elif len(valid_ready) >= 2:
                        dec["slots"] = valid_ready[:2]
                    elif valid_ready:
                        dec = {"action": "PROMOTE", "slot": valid_ready[0], "reason": det}
                    else:
                        dec = {"action": "NO_WINNER", "reason": det or "fewer than two valid (non-disqualified) candidates to synthesize"}

        human_summary = strip_markers(section(read_text(out), "For the human") or read_text(out))
        act = dec["action"]

        if act == "PROMOTE":
            win_slot = dec["slot"]
            win_e = sw["explorers"][win_slot]
            self._close_swarm_agents(tid, sw)
            promoted_sha = self._promote_branch(tid, sw, win_e["branch"], win_slot, win_e.get("approach") or win_slot)
            self._emit_swarm_feed(
                tid, sw, "PROMOTE", winner_slot=win_slot, promoted_commit=promoted_sha,
                summary=human_summary,
            )
            self._cleanup_round_worktrees(sw)
            handoff = (
                f"Swarm `{sw['id']}` (round {rnd}/{sw['max_rounds']}) promoted **{win_slot}: {win_e.get('approach')}** "
                f"({win_e.get('model') or win_e.get('kind')}) to this branch (`{promoted_sha[:7] if promoted_sha else 'merged'}`).\n"
                f"{_PROMOTION_NOTE}\n"
                f"- **Do NOT re-explore pruned approaches** from this swarm ({', '.join(s for s in slots if s != win_slot)}): "
                f"their outcomes and negative lessons are archived in `{sw['contract_file']}` / `.herdr-loop/swarms/{sw['id']}/`."
            )
            self._finish_swarm(tid, sw, outcome={
                "decision": "PROMOTE", "winner": win_slot, "approach": win_e.get("approach"),
                "commit": promoted_sha, "rounds": rnd,
            }, handoff=handoff)
            return

        if act == "SYNTHESIZE":
            s_i, s_j = dec["slots"][:2]
            e_i, e_j = sw["explorers"][s_i], sw["explorers"][s_j]
            # Close round explorer panes; keep ONLY s_i and s_j worktrees read-only during synthesis!
            self._close_swarm_agents(tid, sw)
            self._cleanup_round_worktrees(sw, round_no=rnd, keep_branches=(e_i["branch"], e_j["branch"]))
            self._emit_swarm_feed(
                tid, sw, "SYNTHESIZE", synth_from=[s_i, s_j], summary=human_summary,
            )
            synth_wd = self.swarm_dir(sw["id"]) / "synth"
            synth_branch = f"loop/{self.st['run_id']}-{sw['id']}-synth"
            setup_team_checkout(self.repo, synth_wd, e_i["branch"], synth_branch)
            self._mirror_into_explorer(tid, sw, synth_wd)
            base_head = git_head(synth_wd) or e_i.get("head") or sw["base_head"]
            cfg.reload_if_changed()
            spec = cfg.resolve_swarm_synth_spec()
            sa = self._register_swarm_agent(
                tid, "synth", "synthesizer", spec, synth_wd,
                approach=f"Synthesize {s_i} + {s_j}",
            )
            with self.lock:
                sw["decision"] = dec
                sw["synthesizer"] = {
                    "agent_id": sa.id,
                    "name": sa.name,
                    "kind": spec["kind"],
                    "args": list(spec["args"]),
                    "model": spec["model"],
                    "from_slots": [s_i, s_j],
                    "instructions": strip_markers(read_text(out)),
                    "workdir": rel(synth_wd, self.repo),
                    "branch": synth_branch,
                    "base_head": base_head,
                    "results_mark": len(read_text(synth_wd / cfg.RESULTS_FILE).splitlines()),
                    "status": "pending",
                    "head": base_head,
                    "commits": 0,
                    "candidate_file": "",
                    "summary": "",
                    "metrics": "",
                }
                sw["stage"] = "synthesize"
                self.save()
            self.ev(f"{tid} swarm {sw['id']} r{rnd}: synthesizing {s_i} + {s_j} in 1 convergence round")
            return

        if act == "NEXT_ROUND":
            # Retain explicit warm starts, leaving at least one place for a fresh mechanism.
            next_approaches = []
            for app in parse_swarm_approaches(read_text(next_app_file), max_explorers=sw["max_explorers"]):
                if app.get("seed") in ready_slots and not any(a["seed"] == app["seed"] for a in next_approaches):
                    next_approaches.append(app)
                    if len(next_approaches) >= sw["max_explorers"] - 1:
                        break
            # Fully prescribed first rounds also keep their original evaluation on later rounds.
            previous = parse_swarm_contract(read_text(self.repo / sw["contract_file"]))
            seed_branches = {
                sw["explorers"][a["seed"]]["branch"]
                for a in next_approaches
                if a.get("seed") and a["seed"] in sw["explorers"]
            }
            self._emit_swarm_feed(tid, sw, "NEXT_ROUND", summary=human_summary)
            self._close_swarm_agents(tid, sw)
            # Archive round r before starting round r+1
            hist_entry = {
                "round": rnd,
                "explorers": dict(sw["explorers"]),
                "reviews": dict(sw.get("reviews") or {}),
                "decision": dec,
            }
            # Remove unseeded worktrees immediately; seeded branches stay until round r+1 creates worktrees from them
            self._cleanup_round_worktrees(sw, round_no=rnd, keep_branches=seed_branches)
            with self.lock:
                sw.setdefault("history", []).append(hist_entry)
                sw["round"] = rnd + 1
                sw["approaches"] = next_approaches
                sw["dev_eval"] = sw["dev_eval"] or previous["dev_eval"]
                sw["held_out"] = sw["held_out"] or previous["held_out"]
                sw["explorers"] = {}
                sw["reviews"] = {}
                sw["decision"] = dec
                sw["stage"] = "brainstorm"
                self.save()
            self.ev(f"{tid} swarm {sw['id']}: advancing to round {rnd + 1}/{sw['max_rounds']} ({len(next_approaches)} seeded)")
            return

        # NO_WINNER: archive negative evidence cleanly, remove worktrees/panes, request checkpoint so Planner re-plans
        self._close_swarm_agents(tid, sw)
        self._emit_swarm_feed(tid, sw, "NO_WINNER", summary=human_summary)
        self._cleanup_round_worktrees(sw)
        handoff = (
            f"Swarm `{sw['id']}` concluded with **NO_WINNER** after {rnd} round(s): {dec.get('reason') or 'no candidate cleared the bar'}.\n"
            f"All attempted approaches and negative evidence are preserved in `.herdr-loop/swarms/{sw['id']}/` and `{cfg.RESULTS_FILE}`."
        )
        self._finish_swarm(tid, sw, outcome={
            "decision": "NO_WINNER", "reason": dec.get("reason") or "", "rounds": rnd,
        }, handoff=handoff, request_cp=f"team {tid}: swarm {sw['id']} found no winner; re-plan needed")

    def _swarm_stage_synthesize(self, tid: str, sw: dict) -> None:
        """Run the single convergence coder combining the top 2 complementary candidates."""
        sy = sw.get("synthesizer")
        if not sy:
            sw["stage"] = "decide"
            self.save()
            return
        wd = self.repo / sy["workdir"]
        a = self.agents.get(sy["agent_id"])
        if a is None:
            a = self._register_swarm_agent(
                tid, "synth", "synthesizer",
                {"kind": sy["kind"], "args": sy.get("args") or [], "model": sy.get("model") or ""},
                wd, approach=f"Synthesize {' + '.join(sy.get('from_slots') or [])}",
            )
        sdir = self.swarm_dir(sw["id"])
        card = wd / cfg.LOOP / "synthesize.task.md"
        out = wd / cfg.LOOP / "CANDIDATE.md"
        mirror_out = sdir / "synth-candidate.md"
        with self.lock:
            sy["status"] = "running"
            self.save()
        try:
            self._ensure_swarm_agent_pane(a, sw["id"], "synth")
            v, det, bad = self.marker_turn(
                a, card, lambda f: self.swarm_synthesize_card(tid, sw, out, f),
                out, "EXPLORER", "ABANDONED", f"swarm {sw['id']} synthesize",
            )
            if bad and self.stop_req.is_set():
                raise StopLoop("stopped during swarm synthesis")
            v, det = self.resolve_human(a, card, out, "EXPLORER", v, det, "ABANDONED")
            cand_text = read_text(out)
            if cand_text:
                mirror_out.write_text(cand_text)
            fetch_team_branch(self.repo, wd, sy["branch"])
            rules = guards.load(self.repo)
            if rules:
                guards.check(self.repo, wd, rules, base=sw["base_head"])
                guards.check_branch(self.repo, sy["branch"], rules, merging=True)
            head = git_head(wd)
            commits, stat = diff_summary(self.repo, sw["base_head"], head or "")
            self._collect_explorer_results(tid, sw, "synth", wd, int(sy.get("results_mark") or 0))
            pkt = parse_candidate_packet(cand_text)
            with self.lock:
                sy.update(
                    status="abandoned" if v == "ABANDONED" else "ready",
                    head=head,
                    commits=commits,
                    diff_stat=stat,
                    candidate_file=rel(mirror_out, self.repo) if mirror_out.exists() else rel(out, self.repo),
                    summary=pkt["headline"],
                    metrics=pkt["metrics"],
                )
                sw["stage"] = "synth_review"
                self.save()
        except StopLoop:
            raise
        except Exception as exc:
            cfg.log.warning("swarm %s synthesis failed: %s", sw["id"], exc)
            with self.lock:
                sy.update(status="error", error=str(exc)[:240])
                sw["stage"] = "synth_review"
                self.save()

    def _swarm_stage_synth_review(self, tid: str, sw: dict) -> None:
        """Shared Bug + Science review gate on the synthesized convergence branch, then promote & finish."""
        sy = sw.get("synthesizer") or {}
        from_slots = list(sy.get("from_slots") or [])
        primary_slot = from_slots[0] if from_slots else None
        sdir = self.swarm_dir(sw["id"])
        synth_ok = sy.get("status") == "ready"
        verdicts = {}
        if synth_ok:
            jobs = []
            for role in cfg.REVIEW_ROLES:
                a = self.agent_of(tid, role)
                card = sdir / f"synth-review-{role}.task.md"
                out = sdir / f"synth-review-{role}.md"
                jobs.append((
                    self.review_turn, a, card,
                    (lambda f, role=role, out=out: self.swarm_synth_review_card(tid, sw, role, out, f)),
                    out, "VERDICT", f"swarm {sw['id']} synthesis review", "swarm", None, None,
                ))
            for role, (v, det, skipped) in zip(cfg.REVIEW_ROLES, self.parallel(jobs)):
                a = self.agent_of(tid, role)
                out = sdir / f"synth-review-{role}.md"
                if not skipped:
                    v, det = self.resolve_human(a, sdir / f"synth-review-{role}.task.md", out, "VERDICT", v, det, "OK")
                    self.scan_record(a, out, {"team": tid, "swarm": sw["id"], "slot": "synth"})
                verdicts[role] = v
            synth_ok = all(v in ("OK", "SKIPPED") for v in verdicts.values())

        self._close_swarm_agents(tid, sw)
        if synth_ok:
            promoted_sha = self._promote_branch(
                tid, sw, sy["branch"], "synth", f"Synthesized {' + '.join(from_slots)}",
            )
            summary = f"Synthesized candidate combining {' and '.join(from_slots)} cleared comparative Bug & Science review and was promoted."
            self._emit_swarm_feed(
                tid, sw, "PROMOTE", winner_slot="synth", promoted_commit=promoted_sha,
                synth_from=from_slots, summary=summary, synth_verdicts=verdicts,
            )
            self._cleanup_round_worktrees(sw)
            handoff = (
                f"Swarm `{sw['id']}` synthesized **{' + '.join(from_slots)}**, passed Bug & Science review, and promoted "
                f"the hybrid branch (`{promoted_sha[:7] if promoted_sha else 'merged'}`).\n"
                f"{_PROMOTION_NOTE}"
            )
            self._finish_swarm(tid, sw, outcome={
                "decision": "PROMOTE", "winner": "synth", "synthesized_from": from_slots,
                "commit": promoted_sha, "rounds": sw["round"],
            }, handoff=handoff)
            return

        # Synthesis didn't pass — fall back cleanly to primary candidate if it was ready and not disqualified, else NO_WINNER
        bug_notes = ((sw.get("reviews") or {}).get("bugs") or {}).get("notes_by_slot") or {}
        primary_disq = bool(
            primary_slot and re.search(r"\bDISQUALIFIED\b", str(bug_notes.get(primary_slot) or ""), re.I)
            and not re.search(r"\b(?:not|never|none)\s+disqualified\b", str(bug_notes.get(primary_slot) or ""), re.I)
        )
        if primary_slot and not primary_disq and primary_slot in (sw.get("explorers") or {}) and sw["explorers"][primary_slot].get("status") == "ready":
            pe = sw["explorers"][primary_slot]
            promoted_sha = self._promote_branch(tid, sw, pe["branch"], primary_slot, pe.get("approach") or primary_slot)
            summary = (f"Synthesis of {' + '.join(from_slots)} did not pass final review "
                       f"({', '.join(f'{r}: {v}' for r, v in verdicts.items()) or sy.get('status')}); "
                       f"fell back to primary verified candidate {primary_slot} ({pe.get('approach')}).")
            self._emit_swarm_feed(
                tid, sw, "PROMOTE", winner_slot=primary_slot, promoted_commit=promoted_sha, summary=summary,
            )
            self._cleanup_round_worktrees(sw)
            handoff = (
                f"Swarm `{sw['id']}` synthesis did not clear review; promoted verified primary candidate "
                f"**{primary_slot}: {pe.get('approach')}** (`{promoted_sha[:7] if promoted_sha else 'merged'}`).\n"
                f"{_PROMOTION_NOTE}"
            )
            self._finish_swarm(tid, sw, outcome={
                "decision": "PROMOTE", "winner": primary_slot, "approach": pe.get("approach"),
                "commit": promoted_sha, "rounds": sw["round"], "synthesis_fallback": True,
            }, handoff=handoff)
        else:
            self._emit_swarm_feed(tid, sw, "NO_WINNER", summary="Synthesis failed and no fallback candidate was ready.")
            self._cleanup_round_worktrees(sw)
            self._finish_swarm(
                tid, sw, outcome={"decision": "NO_WINNER", "reason": "synthesis failed", "rounds": sw["round"]},
                request_cp=f"team {tid}: swarm {sw['id']} synthesis failed; re-plan needed",
            )

    def _promote_branch(self, tid: str, sw: dict, branch: str, slot: str, approach: str) -> str:
        """Merge ONLY the single winning explorer/synthesizer branch into team `tid`'s checkout."""
        wd = self.team_dir(tid)
        if not branch or not git_ok(self.repo, "rev-parse", "--verify", branch):
            raise RuntimeError(f"cannot promote swarm branch {branch!r}: branch not found")
        if wd != self.repo and not is_worktree(wd):
            git(wd, "fetch", "--quiet", str(self.repo), f"+refs/heads/{branch}:refs/heads/{branch}")
        guards.check_branch(wd, branch, guards.load(self.repo), merging=True)
        # Check if branch has any commits ahead of team HEAD
        if git_ok(wd, "merge-base", "--is-ancestor", branch, "HEAD"):
            return git_head(wd) or ""
        if dirty(wd, untracked=False):
            # Commit or fail safely? Stash would hide edits; leave clear alert and fail instead of faking promotion
            msg = f"team {tid}: cannot promote swarm branch {branch} because {rel(wd, self.repo)} has uncommitted edits"
            self.alert(msg)
            raise RuntimeError(msg)
        try:
            git(wd, "merge", "--no-ff", "--no-edit", "-m",
                f"loop: swarm {sw['id']} promote {slot} ({clip_words(approach, 60)})", branch)
        except RuntimeError as e:
            subprocess.run(["git", "merge", "--abort"], cwd=wd, capture_output=True)
            raise RuntimeError(f"couldn't promote swarm branch {branch}: {e}") from e
        sha = git_head(wd) or ""
        self.ev(f"{tid} swarm {sw['id']}: promoted {slot} ({approach}) -> {sha[:7]}")
        return sha

    def _emit_swarm_feed(
        self,
        tid: str,
        sw: dict,
        decision: str,
        *,
        winner_slot: str = None,
        promoted_commit: str = "",
        synth_from: list = None,
        summary: str = "",
        synth_verdicts: dict = None,
    ) -> None:
        """Emit ONE synthesized Swarm Comparison card to `.herdr-loop/feed.jsonl`."""
        exps = sw.get("explorers") or {}
        rev = sw.get("reviews") or {}
        bug_notes = (rev.get("bugs") or {}).get("notes_by_slot") or {}
        sci_notes = (rev.get("science") or {}).get("notes_by_slot") or {}
        candidates = []
        for slot in sorted(exps.keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0)):
            e = exps[slot]
            candidates.append({
                "slot": slot,
                "approach": e.get("approach") or slot,
                "model": e.get("model") or e.get("kind") or "",
                "status": e.get("status") or "",
                "commits": int(e.get("commits") or 0),
                "metrics": e.get("metrics") or e.get("summary") or e.get("error") or "",
                "bug_note": bug_notes.get(slot, ""),
                "science_note": sci_notes.get(slot, ""),
                "chosen": (slot == winner_slot) or (bool(synth_from) and slot in synth_from),
            })
        if winner_slot == "synth" and sw.get("synthesizer"):
            sy = sw["synthesizer"]
            candidates.append({
                "slot": "synth",
                "approach": f"Synthesized ({' + '.join(synth_from or [])})",
                "model": sy.get("model") or sy.get("kind") or "",
                "status": sy.get("status") or "ready",
                "commits": int(sy.get("commits") or 0),
                "metrics": sy.get("metrics") or sy.get("summary") or "",
                "bug_note": (synth_verdicts or {}).get("bugs", ""),
                "science_note": (synth_verdicts or {}).get("science", ""),
                "chosen": True,
            })
        disq = sorted(s for s, n in bug_notes.items() if "DISQUALIFIED" in str(n or "").upper())
        both_reviewed = bool(rev.get("bugs") and rev.get("science"))
        if winner_slot == "synth" and synth_verdicts is not None:
            both_reviewed = both_reviewed and (
                synth_verdicts.get("bugs") == "OK" and synth_verdicts.get("science") == "OK"
            )
        sw_results = [str(r["id"]) for r in jsonl_dicts(self.p.results)
                      if r.get("id") and r.get("swarm") == sw["id"]]
        self.feed_add({
            "kind": "swarm",
            "swarm_id": sw["id"],
            "team": tid,
            "workstream": sw.get("workstream"),
            "milestone": sw.get("milestone"),
            "goal": sw.get("goal") or "",
            "round": int(sw.get("round") or 1),
            "max_rounds": int(sw.get("max_rounds") or 1),
            "model_strategy": sw.get("model_strategy") or "diverse_frontier",
            "decision": decision,
            "winner": winner_slot,
            "synthesized_from": list(synth_from or []),
            "promoted_commit": promoted_commit[:12] if promoted_commit else "",
            "candidates": candidates,
            "reviewed": both_reviewed,
            "disqualified": disq,
            "results": sw_results,
            "finalized": True,
            "summary": summary[:3000],
        })

    def _finish_swarm(self, tid: str, sw: dict, outcome: dict, handoff: str = "", request_cp: str = "") -> None:
        t = self.team(tid)
        with self.lock:
            sw["outcome"] = outcome
            sw["finished_at"] = time.time()
            sw["stage"] = "done"
            self.st.setdefault("swarm_history", []).append({
                "id": sw["id"],
                "team": tid,
                "goal": sw.get("goal"),
                "rounds": sw.get("round"),
                "model_strategy": sw.get("model_strategy"),
                "outcome": outcome,
                "finished_at": sw["finished_at"],
            })
            self.st["swarm_history"] = self.st["swarm_history"][-30:]
            t["swarm"] = None
            if handoff:
                t["swarm_handoff"] = handoff
            t["phase"] = "coder"
            t["phase_started"] = time.time()
            self.save()
        if request_cp:
            self.request_checkpoint(request_cp)
        self.ev(f"{tid} swarm {sw['id']} finished -> {outcome.get('decision')}"
                + (f" ({outcome.get('winner')})" if outcome.get("winner") else ""))

    def heavy_lock_hint(self, tid: str, slot: str, max_slots=None) -> str:
        """Concise explorer prompt guidance on parallel coding/remote vs serialized heavy local runs."""
        parsed = parse_max_local_heavy(max_slots)
        n = 1 if parsed is None else parsed
        if n <= 0:
            return (
                "- **Compute concurrency:** The planner cleared concurrent local runs for this swarm — you may run "
                "local checks, tests, and external cluster jobs (e.g., Unity/SLURM) in parallel."
            )
        prefix = heavy_lock_command(self.repo, f"{tid}-{slot}", max_slots=n)
        return (
            "- **Compute concurrency (important):**\n"
            "  - Code edits, unit tests, and **lightweight local checks** run directly in parallel.\n"
            "  - **External / cluster jobs** (e.g., Unity / SLURM / remote hosts) submit and run directly in parallel "
            "(use `EXPLORER: WAITING` + `WAIT_FOR: file <done_marker>` while waiting so you don't sit idle in a turn).\n"
            f"  - **Heavy local runs** (local GPU training/inference, RAM-saturating sweeps) MUST queue through Sloop's local lock "
            f"(at most {n} concurrent heavy local run{'s' if n != 1 else ''}, chosen by the planner for this machine & job) "
            "by prefixing the command with:\n"
            f"    `{prefix} <your heavy command>`"
        )
