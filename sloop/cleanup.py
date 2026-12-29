"""Code cleanups: how much code there is, when to suggest a cleanup, and how a cleanup is planned.

A thorough cleanup with research paused runs in isolated worktrees (refactor.py).
Light, concurrent and non-Git cleanups use a regular workstream on team t1."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from . import config as cfg
from .util import team_name

SLUG = "cleanup"
SIZES = ("light", "thorough")
MILESTONE_GROWTH = 0.1   # a finished milestone suggests a cleanup once the code grew this much since the last one
# What counts as code: tracked source files, but not the loop's files, the record, or vendored code.
CODE_EXTS = (".py", ".pyi", ".pyx", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".c", ".cc", ".cpp",
             ".cxx", ".h", ".hpp", ".cu", ".java", ".kt", ".scala", ".swift", ".jl", ".r", ".R", ".m", ".sh", ".bash",
             ".zsh", ".sql", ".lua", ".rb", ".php")
_NOT_CODE = (f":(exclude){cfg.LOOP}", f":(exclude){cfg.RECORD_DIR}", ":(exclude,glob)**/vendor/**",
             ":(exclude,glob)**/third_party/**", ":(exclude,glob)**/node_modules/**", ":(exclude)*.min.js")
DEFAULT_BODY = ("### In plain words\nTidy up the code\nSo it's easier to read and change, and computes the same "
                "results.\n### Objective\nClean up the code as the cleanup rules below describe, most valuable first.\n"
                "### Done when\nThe steps are used, or nothing valuable is left within this cleanup's scope.")


_TEST_DIRS = frozenset({"tests", "test", "__tests__", "spec", "specs"})
_EXP_DIRS = frozenset({
    "studies", "study", "experiments", "experiment", "exp", "exps", "benchmarks", "benchmark",
    "eval", "evals", "analysis", "analyses", "scripts", "bin", "tools", "examples", "example",
    "notebooks", "artifacts", "legacy", "archive", "archived", "slides",
})
_SCRIPT_EXTS = frozenset({".sh", ".bash", ".zsh"})


def classify_code_path(path: str) -> str:
    """Classify a repo-relative code file into 'core', 'experiments' (experiments & scripts), or 'tests'."""
    parts = [p.lower() for p in Path(path).parts]
    if not parts:
        return "core"
    dirs, name = parts[:-1], parts[-1]
    stem = Path(name).stem
    ext = Path(name).suffix
    if (any(d in _TEST_DIRS for d in dirs)
            or name == "conftest.py"
            or name.startswith("test_")
            or stem.endswith("_test")
            or name.endswith((".test.js", ".test.ts", ".test.tsx", ".spec.js", ".spec.ts", ".spec.tsx"))
            or ("dev" in dirs and (name.startswith("test_") or any(d.startswith("fake") for d in dirs)))):
        return "tests"
    if any(d in _EXP_DIRS for d in dirs) or ext in _SCRIPT_EXTS:
        return "experiments"
    return "core"


def code_size(repo: Path, rev: str = None, top: int = 0) -> dict:
    """{lines, files, breakdown} of tracked code in the working tree, or at commit `rev`, plus the `top` biggest files.
    {} when git can't say (not a repository)."""
    cmd = ["git", "-C", str(repo), "grep", "-I", "-c", "", *([rev] if rev else []), "--",
           *[f"*{e}" for e in CODE_EXTS], *_NOT_CODE]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if r.returncode not in (0, 1):  # 1: no code at all
        return {}
    per = []
    breakdown = {k: {"lines": 0, "files": 0} for k in ("core", "experiments", "tests")}
    for line in r.stdout.splitlines():
        path, _, n = line.rpartition(":")
        if rev and path.startswith(rev + ":"):
            path = path[len(rev) + 1:]
        if n.isdigit() and path:
            cnt = int(n)
            per.append((cnt, path))
            cat = classify_code_path(path)
            breakdown[cat]["lines"] += cnt
            breakdown[cat]["files"] += 1
    out = {"lines": sum(n for n, _ in per), "files": len(per), "breakdown": breakdown}
    if top:
        out["biggest"] = [{"path": p, "lines": n} for n, p in sorted(per, reverse=True)[:top]]
    return out


def suggestion(now: dict, base: dict, done_milestones=()) -> dict:
    """Why to suggest a cleanup now, or None: a milestone was just marked done and the code grew since the last cleanup,
    or the code grew by CLEANUP_GROWTH. `base` is the size it's compared with ({lines, why, at})."""
    lines, before = int(now.get("lines") or 0), int(base.get("lines") or 0)
    if not cfg.CLEANUP_SUGGEST or not now or lines < cfg.CLEANUP_MIN_LINES:
        return None
    grew = (lines - before) / max(before, 1)
    if done_milestones and grew >= MILESTONE_GROWTH:
        why = "milestone"
    elif grew >= cfg.CLEANUP_GROWTH:
        why = "growth"
    else:
        return None
    return {"why": why, "milestones": list(done_milestones) if why == "milestone" else [], "lines": lines,
            "files": now.get("files"), "base_lines": before, "base_why": base.get("why") or "run",
            "base_at": base.get("at"), "at": time.time()}


def is_cleanup(slug: str) -> bool:
    return slug in (SLUG, "code-cleanup")


def plan_workstreams(ws: list, others: str, keep=()) -> tuple:
    """The plan's workstreams [(slug, name, body)] for the checkpoint that starts a cleanup: the cleanup first (team t1
    gets the first), and, when the other teams pause, only the workstreams in `keep` (teams running a swarm) besides.
    A plan without a cleanup workstream gets the standard one. Returns (workstreams, a note for the log or "")."""
    i = next((i for i, w in enumerate(ws) if is_cleanup(w[0])), None)
    notes = []
    if i is None:
        first = (SLUG, "Code cleanup", DEFAULT_BODY)
        notes.append("the plan has no cleanup workstream, so Team 1 gets the standard one")
    else:
        first, ws = ws[i], ws[:i] + ws[i + 1:]
    rest = ws if others == "keep" else [w for w in ws if w[0] in keep]
    dropped = [w[0] for w in ws if w not in rest]
    if dropped:
        notes.append("paused for the cleanup: " + ", ".join(dropped))
    return [first] + rest, "; ".join(notes)


def _n(x) -> str:
    return f"{int(x or 0):,}"


def _since(base: dict) -> str:
    return {"cleanup": "at the last cleanup", "dismissed": "when the human last put a cleanup off"}.get(
        base.get("why"), "at the start of this run")


def size_line(now: dict, base: dict) -> str:
    big = ", ".join(f"`{b['path']}` ({_n(b['lines'])})" for b in now.get("biggest") or [])
    bd = now.get("breakdown") or {}
    cats = [f"{_n(bd[k]['lines'])} {lbl}" for k, lbl in (("core", "core"), ("experiments", "experiments/scripts"), ("tests", "tests"))
            if bd.get(k, {}).get("lines")]
    bd_txt = f" — {', '.join(cats)}" if len(cats) > 1 else ""
    return (f"The code now: {_n(now.get('lines'))} lines in {_n(now.get('files'))} files{bd_txt} ({_n(base.get('lines'))} "
            f"{_since(base)})." + (f" Largest files: {big}." if big else ""))


def planner_lines(cl: dict, now: dict, base: dict, rules: str) -> list:
    """The planner's task card at the checkpoint that plans the cleanup."""
    steps = cfg.CLEANUP_STEPS.get(cl.get("size"), 2)
    L = ["### Code cleanup (the human asked for one)",
         f"The human asked for a **{cl.get('size', 'light')}** cleanup of the code"
         + (f", and noted: \"{cl['note']}\"" if cl.get("note") else "") + ". Plan it in this checkpoint:",
         f"- Name it `## Workstream: cleanup` and put it first (Team 1). It needs no `### Milestone`. Its `### Objective` "
         f"lists what to clean, most valuable first, sized for {steps} steps. You know which experiments are finished "
         "and which code is still in use, so say which is which. Sloop adds the cleanup rules below, and the files "
         "the record cites, to its directive."]
    if cl.get("others") == "keep":
        L.append("- **The other workstreams carry on.** In their directives, keep them away from the code the cleanup "
                 "will touch, so their work merges cleanly.")
    else:
        L.append("- **Pause the other workstreams:** write no other workstream, except one whose team is running a "
                 "swarm. Their teams wait until the cleanup ends at the next checkpoint, where you plan their work "
                 "again; note in the notebook where each one stood.")
    L += [f"- {size_line(now, base)}", "", "The cleanup rules (`rules/cleanup.md`):", "", rules, ""]
    return L


def planner_end_lines(cl: dict, now: dict) -> list:
    """The planner's task card at the checkpoint that ends the cleanup."""
    if cl.get("return_handoff"):
        return ["### Return to the prior check-in", "The cleanup ended. Report the outcome and remaining work, "
                "update the notebook and end with PLAN: CHECK_IN. The previous answer stays active. "
                "Do not assign new research or write PLAN.md.", cl.get("reports", ""), ""]
    if cl.get("mode") == "refactor":
        return ["### The code cleanup has ended",
                f"The integrated result passed correctness and architecture review. See `{cl['reports']}`. "
                f"Commits {cl['base']}..{cl['tip']}. Note the outcome and remaining work in the notebook. "
                "Restore research assignments and account for moved files. Do not repeat completed work.",
                cl.get("summary", ""), ""]
    if cl.get("cancelled"):
        return ["### The code cleanup was cancelled",
                f"The human cancelled {team_name(cl.get('team') or 't1')}'s cleanup early. Keep any completed safe edits, "
                "end the `cleanup` workstream, and restore normal research assignments"
                + ("" if cl.get("others") == "keep" else " (give the paused teams their work back)") + ".", ""]
    return ["### The code cleanup has ended",
            f"{team_name(cl.get('team') or 't1')}'s cleanup ran since checkpoint c{int(cl.get('cp') or 0):02d} (the code had "
            f"{_n(cl.get('lines_before'))} lines then and has {_n(now.get('lines'))} now). Note in the notebook what it "
            "did and what it left undone, then plan normal work again: end the `cleanup` workstream"
            + ("" if cl.get("others") == "keep" else ", and give the paused teams their work back") + ". If something "
            "important was left undone, say so under `## For the human`: the human can ask for another cleanup.", ""]


def directive_lines(cl: dict, now: dict, base: dict, rules: str, cited: list) -> str:
    """What Sloop adds to the cleanup's directive (read by its coder and both reviewers)."""
    steps = cfg.CLEANUP_STEPS.get(cl.get("size"), 2)
    scope = ("everything above, including step 6" if cl.get("size") == "thorough"
             else "steps 1 to 5 above; leave step 6 (merging and splitting modules) for a thorough cleanup")
    others = ("keep working on their own workstreams. Stay out of the files they are changing (listed above), and "
              "expect to resolve merge conflicts" if cl.get("others") == "keep" else
              "are paused until this cleanup ends, so the code is yours alone")
    shown = cited[:60]
    files = ", ".join(f"`{p}`" for p in shown) + (f", and {len(cited) - len(shown)} more (claims' `file` evidence in "
                                                   f"`{cfg.RECORD_DIR}/claims.jsonl`)" if len(cited) > len(shown) else "")
    L = ["", "## How to do this cleanup", "_Sloop adds this to the cleanup's directive, from `rules/cleanup.md`._", "",
         rules, "", "## This cleanup",
         f"- **How thorough:** {cl.get('size', 'light')}: {scope}.",
         f"- **Steps:** this cleanup gets {steps}. Sloop holds a checkpoint after them, and the cleanup ends there.",
         f"- **The other teams** {others}.",
         *([f"- **The human's note:** {cl['note']}"] if cl.get("note") else []),
         f"- {size_line(now, base)}",
         f"- **Files the record cites as evidence (leave them in place):** {files}." if cited else
         "- No file is cited as a claim's evidence yet."]
    return "\n".join(L) + "\n"


def cited_files(repo: Path) -> list:
    """Files a live claim cites as evidence."""
    from .codeview import _record_file_index
    return sorted(p for p, refs in _record_file_index(repo).items() if any(r["kind"] == "claim" for r in refs))
