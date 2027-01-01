"""The planner owns one public notebook paragraph. Publish it at checkpoint adoption only."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from .util import read_text, section
from .prompts import NoAskBlocked
from .summary_util import summary_sentence

_PLAN = re.compile(r"^##[ \t]+Research plan[ \t]*\n(.*?)(?=^#{1,2}[ \t]|\Z)", re.I | re.M | re.S)


def instructions(p):
    return section(read_text(p.notebook), "Human constraints")


def protect_instructions(p, cp):
    """Only Direct the Planner can replace the persisted baseline during a checkpoint.

    Rewriting the shared notebook here would lose an intervening human edit.
    Preserve both versions and hold the assignment until they agree, even after
    a crash between the planner's write and validation.
    """
    current = instructions(p)
    if cp.setdefault("protected_instructions", current) != current:
        raise NoAskBlocked("Human constraints changed during planning. Restore the approved instructions "
                           "in NOTEBOOK.md or revise them in Direct the Planner, then resume.")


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
    _publish(p, before, after)


def _publish(p, before, after):
    if p.notebook.is_symlink():
        raise ValueError("Refusing a linked notebook")
    with tempfile.NamedTemporaryFile(mode="w", dir=p.root, delete=False) as tmp:
        tmp.write(after)
    if read_text(p.notebook) != before:
        Path(tmp.name).unlink()
        raise ValueError("Notebook changed while restoring the plan or instructions. Retry at a safe checkpoint.")
    Path(tmp.name).replace(p.notebook)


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
