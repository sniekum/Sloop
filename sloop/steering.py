"""Local, private Direct the Planner history. Never part of a snapshot or agent recall."""
from __future__ import annotations

import re

from .util import Paths, jsonl_dicts, load_json

LIMIT = 65536


def _recover(root, mid, field, original):
    """Only recover verified prefixes, and never expose instructions surrounding the human quote."""
    suffix = "task" if field == "prompt" else "reply"
    path = root / "inbox" / f"{mid}.{suffix}.md"
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return original
    try:
        with path.open(encoding="utf-8") as f:
            text = f.read(2 * LIMIT)
    except (OSError, UnicodeError):
        return original
    if field == "prompt":
        text = text.partition("\nThe human wrote:\n\n> ")[2].partition("\n\n")[0].replace("\n> ", "\n")
    else:
        text = text.strip()
    return text[:LIMIT] if text.startswith(original) else original


def _exchange(p, row, active):
    run = str(row.get("run_id") or row.get("run") or "")
    mid = str(row.get("msg_id") or row.get("id") or "")
    result = dict(run_id=run, msg_id=mid, client_id=row.get("client_id", ""),
                  to=row.get("to", "planner"), sent_at=row.get("sent_at", row.get("t")),
                  t=row.get("t"), done=row.get("done") if isinstance(row.get("done"), list) else [])
    for field in ("prompt", "reply"):
        text = str(row.get(field) or "")[:LIMIT]
        if (len(text) == 4000 and "msg_id" not in row and result["to"] == "planner"
                and re.fullmatch(r"m[0-9]+", mid) and re.fullmatch(r"[\w-]+", run)):
            root = p.root if run == active else p.archive / f"run-{run}"
            if (not root.is_symlink() and (root == p.root or not p.archive.is_symlink())
                    and not (root / "state.json").is_symlink()
                    and load_json(root / "state.json", {}).get("run_id") == run):
                text = _recover(root, mid, field, text)
        result[field] = text
    return result


def view(repo, before=None):
    """Use append offsets so a concurrent reply cannot shift an earlier page."""
    p = Paths(repo)
    if p.root.is_symlink() or p.steering.is_symlink():
        raise ValueError("Cannot read linked steering history.")
    rows = jsonl_dicts(p.steering)
    end = min(max(0, int(before)), len(rows)) if before is not None else len(rows)
    start = max(0, end - 100)
    active = load_json(p.state, {}).get("run_id") if not p.state.is_symlink() else None
    messages = [_exchange(p, r, active) for r in rows[start:end]]
    checkpoints = []
    if messages and not p.feed.is_symlink():
        lower = min(m["sent_at"] or 0 for m in messages)
        upper = rows[end].get("sent_at", rows[end].get("t")) if end < len(rows) else None
        checkpoints = [dict(t=e["t"], id=e["id"], run=e.get("run")) for e in jsonl_dicts(p.feed)
                       if e.get("kind") == "checkpoint" and isinstance(e.get("id"), int)
                       and lower <= e.get("t", 0) and (not upper or e["t"] < upper)]
    return dict(ok=True, messages=messages, earlier=start, checkpoints=checkpoints)
