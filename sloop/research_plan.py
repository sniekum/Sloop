"""Standing project instructions (INSTRUCTIONS.md, with legacy NOTEBOOK.md fallback) and public research plan."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import tempfile
from pathlib import Path

from .util import read_text, section
from .prompts import NoAskBlocked
from .summary_util import summary_sentence

_PLAN = re.compile(r"^##[ \t]+Research plan[ \t]*\n(.*?)(?=^#{1,2}[ \t]|\Z)", re.I | re.M | re.S)
_CONSTRAINTS = re.compile(r"(?ims)^##[ \t]+Human constraints[ \t]*(?:\n.*?)?(?=^#{1,2}[ \t]|\Z)")
_INST_HEADING = re.compile(r"(?i)^#{1,2}[ \t]+(?:Project instructions|Human constraints)[ \t]*(?:\n+|\Z)")


def _strip_instructions_header(text: str) -> str:
    return _INST_HEADING.sub("", (text or "").strip(), count=1).strip()


def _format_instructions(body: str) -> str:
    clean = _strip_instructions_header(body)
    return f"# Project instructions\n\n{clean}\n" if clean else ""


def instructions_file_active(p) -> bool:
    return not p.root.is_symlink() and not p.instructions.is_symlink() and p.instructions.is_file()


def instructions(p) -> str:
    if instructions_file_active(p):
        return _strip_instructions_header(read_text(p.instructions))
    if not p.root.is_symlink() and not p.notebook.is_symlink():
        return section(read_text(p.notebook), "Human constraints")
    return ""


def instructions_source(p) -> str:
    if instructions_file_active(p):
        return "INSTRUCTIONS.md"
    if not p.root.is_symlink() and not p.notebook.is_symlink() and section(read_text(p.notebook), "Human constraints"):
        return "NOTEBOOK.md"
    return "INSTRUCTIONS.md"


def migrate_instructions(p) -> bool:
    """Move legacy ## Human constraints out of NOTEBOOK.md into dedicated INSTRUCTIONS.md once."""
    if (p.root.is_symlink() or p.instructions.is_symlink() or p.instructions.exists()
            or p.notebook.is_symlink() or not p.notebook.is_file()):
        return False
    nb = read_text(p.notebook)
    body = section(nb, "Human constraints")
    if not body.strip():
        return False
    _publish_file(p, p.instructions, None, _format_instructions(body))
    cleaned = _CONSTRAINTS.sub("", nb, count=1)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    cleaned = (cleaned + "\n") if cleaned else ""
    try:
        _publish_file(p, p.notebook, nb, cleaned)
    except ValueError:
        pass  # INSTRUCTIONS.md is already authoritative even if NOTEBOOK.md changed concurrently.
    return True


INSTRUCTION_HOLD = ("Project instructions changed during planning. Review the change in Overview or "
                    "correct it in Direct the Planner before resuming.")


def _instruction_diff(before: str, current: str) -> list:
    out = []
    for line in difflib.unified_diff(before.splitlines(), current.splitlines(), lineterm="", n=1):
        if line.startswith(("---", "+++")):
            continue
        if line.startswith("@@"):
            if out:
                out.append({"op": "sep", "text": "…"})
        elif line.startswith("-"):
            out.append({"op": "del", "text": line[1:]})
        elif line.startswith("+"):
            out.append({"op": "add", "text": line[1:]})
        elif line.startswith(" "):
            out.append({"op": "ctx", "text": line[1:]})
    return out


def instruction_review(p, cp, current):
    """Describe a paused checkpoint's instruction diff and emit an exact content-bound token when resolvable."""
    before = cp.get("protected_instructions")
    if before is None or before == current:
        return None
    shorter, longer = sorted((before.splitlines(), current.splitlines()), key=len)
    start = next((i for i, pair in enumerate(zip(shorter, longer)) if pair[0] != pair[1]), len(shorter))
    end = start + len(longer) - len(shorter)
    change = "\n".join(longer[start:end])
    pure_block = bool(change.strip()) and longer[end:] == shorter[start:]
    removed = len(before.splitlines()) > len(current.splitlines())
    kind = ("removed" if removed else "addition") if pure_block else "modified"
    source = instructions_source(p)
    diff = _instruction_diff(before, current)
    stage = cp.get("stage")
    can_act = (
        not p.root.is_symlink()
        and not p.instructions.is_symlink()
        and not p.notebook.is_symlink()
        and (
            (stage == "planner" and cp.get("plan_value") in ("CONTINUE", "CHECK_IN")
             and cp.get("planned_instructions") == before)
            or (stage in ("merge", "reviews") and not cp.get("plan_value"))
        )
    )
    out = {"kind": kind, "diff": diff, "source": source}
    if kind == "addition":
        out["addition"] = change
    elif kind == "removed":
        out["removed"] = change
    else:
        out["reason"] = (f"Existing project instructions changed in {source}. Review the diff below, "
                         "then restore the approved wording or accept the updated wording to resume.")
    if can_act:
        identity = [cp["id"], cp.get("at"), before, current]
        out["token"] = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        out["can_restore"] = True
        out["can_approve"] = True
    elif "reason" not in out:
        out["reason"] = (f"Project instructions changed in {source}. Restore the approved wording "
                         "or correct it in Direct the Planner, then resume.")
    return out


def restore_instructions(p, current, approved):
    """Restore approved instructions without clobbering unrelated notebook edits."""
    if p.root.is_symlink() or p.instructions.is_symlink() or p.notebook.is_symlink():
        raise ValueError("Refusing linked instruction files.")
    if instructions(p) != current:
        raise ValueError("The instructions changed. Check the current instructions before resuming.")
    clean_approved = _strip_instructions_header(approved)
    if instructions_file_active(p):
        before = read_text(p.instructions)
        after = _format_instructions(clean_approved)
        _publish_file(p, p.instructions, before, after)
        if instructions(p) != clean_approved:
            raise ValueError("Cannot safely restore the instructions. Check INSTRUCTIONS.md.")
        return
    before = read_text(p.notebook)
    if clean_approved:
        if _CONSTRAINTS.search(before):
            def _repl(m):
                sep = "\n\n" if m.group(0).endswith("\n\n") else "\n"
                return f"## Human constraints\n{clean_approved}{sep}"
            after = _CONSTRAINTS.sub(_repl, before, count=1)
        else:
            after = f"## Human constraints\n{clean_approved}\n\n" + before.lstrip()
    else:
        after = _CONSTRAINTS.sub("", before, count=1)
    if section(after, "Human constraints") != clean_approved:
        raise ValueError("Cannot safely restore the instructions. Check NOTEBOOK.md.")
    _publish_file(p, p.notebook, before, after)


def protect_instructions(p, cp):
    """Only explicit human steering can replace the persisted baseline during a checkpoint.

    Rewriting the shared file here would lose an intervening human edit.
    Preserve both versions and hold the assignment until they agree, even after
    a crash between the planner's write and validation.
    """
    current = instructions(p)
    if cp.setdefault("protected_instructions", current) != current:
        raise NoAskBlocked(INSTRUCTION_HOLD)


def excerpt(p):
    match = _PLAN.search(read_text(p.notebook))
    return match[1].strip() if match else ""


def restore(p, text):
    """Replace only the planner's section. Other notebook edits may have arrived during critique."""
    if text == excerpt(p):
        return
    before = read_text(p.notebook)
    block = "## Research plan\n" + text.strip() + "\n\n" if text else ""
    after = (_PLAN.sub(lambda _: block, before, count=1) if _PLAN.search(before)
             else before.rstrip() + "\n\n" + block)
    _publish_file(p, p.notebook, before, after)


def _publish_file(p, path: Path, before, after: str):
    if p.root.is_symlink() or path.is_symlink():
        raise ValueError(f"Refusing a linked {path.name}")
    p.root.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=p.root, delete=False) as tmp:
        tmp.write(after)
    existed = path.exists()
    if (before is None and existed) or (before is not None and read_text(path) != before):
        Path(tmp.name).unlink()
        raise ValueError(f"{path.name} changed while updating. Retry at a safe checkpoint.")
    Path(tmp.name).replace(path)


def _publish(p, before, after):
    _publish_file(p, p.notebook, before, after)


def discard(loop, cp):
    if "previous_strategy" in cp:
        restore(loop.p, cp["previous_strategy"])
        cp.pop("previous_strategy")
        cp.pop("next_strategy", None)


def adopt(loop, cp, entry):
    old = loop.st.get("research_plan", {})
    proposed = cp.get("next_strategy")
    if proposed and not cp.get("keep_assignments") and not loop.st.get("code_cleanup"):
        if proposed != old.get("text"):
            report = read_text(loop.p.cp(entry["id"]) / "planner.md")
            account = summary_sentence(section(report, "For the human"))
            old = dict(text=proposed, checkpoint=entry["id"], at=entry["at"], trigger=entry["reason"],
                       reason=account or "No explanation was recorded for this change.")
            loop.st["research_plan"] = old
    elif "previous_strategy" in cp:
        restore(loop.p, cp["previous_strategy"])
    if old:
        entry["research_plan"] = old


def agenda(teams):
    """Only a switch of purpose, subject or verification scope should trigger a due rotation."""
    return {(i, t.get("mode"), t.get("directive_kind")) for t in teams
            for i in (t.get("capabilities") or ["objective"]) if t.get("directive_kind") != "build"}
