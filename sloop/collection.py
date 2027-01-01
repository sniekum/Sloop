"""Collect completed observations once, before review. The controller publishes to the shared registry."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections import Counter
from pathlib import Path

from . import config as cfg
from .history import result_ids
from .record import is_registration_path, registration_file_hash, step_directive_kind
from .util import jsonl_dicts


def _bytes(path):
    if path.is_symlink():
        raise RuntimeError(f"Result file is a link: {path}")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _normalized(row):
    return json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def fingerprint(row):
    # Includes run, team, source step, ID, explorer coordinates and all substantive fields.
    return _digest(_normalized(row))


def start(loop, tid):
    """The prefix, unlike a line count, detects a longer replacement registry after a restart."""
    t = loop.team(tid)
    data = _bytes(loop.team_dir(tid) / cfg.RESULTS_FILE)
    t.update(results_mark=len(data.splitlines()), results_prefix=[len(data), _digest(data)],
             result_batch=None, collection_issue=None, mode_warnings=[])
    if not loop.is_isolated(tid):
        # Isolated teams already have a local registry. Give the shared lead an equally private append target.
        t["step_results"] = str((loop.step_dir(tid, t["step"]) / "results.jsonl").relative_to(loop.repo))
    else:
        t.pop("step_results", None)


def _parse(line, path, number):
    try:
        row = json.loads(line)
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip():
            _normalized(row)
            return row
    except (ValueError, UnicodeError):
        pass
    raise RuntimeError(f"Check {path.name} line {number} for a partial or invalid result. "
                       "Fix the file and resume to retry collection without repeating the experiment.")


def _registration(loop, tid, t, row, warnings):
    reg = str(row.get("registration") or "").strip()
    if not reg or not is_registration_path(reg):
        return
    path, sha = registration_file_hash(loop.repo, reg, wd=loop.team_dir(tid))
    launches = t.get("origin_registrations") or {}
    before = (t.get("dispatch_registrations") or {}).get(path)
    prior = (t.get("directive_registrations") or {}).get(path)
    directive = t.get("step_directive", t.get("directive"))
    first_step = t.get("launch_step") or t["step"]
    earlier = (prior and prior.get("directive") == directive
               and 0 < int(prior.get("step") or 0) < int(first_step))
    if not sha:
        state = "missing"
        warnings.append(f"{row['id'][:80]} cites missing registration file '{reg}'")
    elif ((path in launches and launches[path] != sha) or (before and before != sha)
          or (earlier and prior.get("sha256") != sha)):
        state = "post_launch_modified"
    elif earlier:
        state = "prospective_prior_step"
    elif before:
        state = "prospective_dispatch"
    elif path in launches:
        state = "launch_turn_only"
        warnings.append(f"{row['id'][:80]} registration timing unverified. First captured after the launch turn.")
    else:
        state = "same_step_file"
    if state == "post_launch_modified":
        warnings.append(f"{row['id'][:80]} registration '{path}' changed or was absent at the earlier capture")
    row["registration_verified"] = state
    if sha:
        row["registration_sha256"] = sha


def _stamp(loop, tid, row, owned, warnings):
    t = loop.team(tid)
    actual = t.get("step_mode", "unknown")
    if not owned:
        actual = "unknown"
        row["collection_conflict"] = True
    elif actual == "confirmation" and row.get("mode") not in (None, "confirmation"):
        actual = "exploration" if row.get("mode") == "exploration" else "unknown"
    if not owned or row.get("mode") not in (None, t.get("step_mode")):
        warnings.append(f"{row['id'][:80]} recorded as {actual} after checking step ownership")
    row["capabilities"] = t.get("step_capabilities", []) if owned else []
    uses_caps = t.get("step_capabilities_uses", []) if owned else []
    if uses_caps:
        row["capabilities_uses"] = uses_caps
    rk = str(row.get("result_kind") or "").strip().lower()
    if rk in ("measurement", "check"):
        row["result_kind"] = rk
    elif "result_kind" in row:
        row.pop("result_kind", None)
    if owned:
        row.update(team=tid, run=loop.st["run_id"], directive_kind=step_directive_kind(t))
        if actual == "confirmation":
            _registration(loop, tid, t, row, warnings)
    row["mode"] = actual


def _replace_lines(path, original, lines):
    """Stamp team-local files and legacy direct writes. Never truncate a peer's append on replacement."""
    if b"".join(lines) == original:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        target = Path(tmp.name)
    try:
        with target.open("wb") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
        with path.open("rb") as previous:
            if previous.read() != original or not os.path.samestat(os.fstat(previous.fileno()), path.stat()):
                raise RuntimeError("Results changed during collection. Resume to retry.")
            target.chmod(path.stat().st_mode)
            target.replace(path)
            # All controller writers share loop.lock. Preserve a late append by an older external writer too.
            suffix = previous.read()
            if suffix:
                with path.open("ab") as f:
                    f.write(suffix)
    finally:
        target.unlink(missing_ok=True)


def _source(loop, tid, path, warnings, *, staged=False):
    t = loop.team(tid)
    shared = path == loop.p.results
    data = _bytes(path)
    prefix = t.get("results_prefix")
    mark = t.get("results_mark", 0) or 0
    intact = staged or (prefix and prefix[0] <= len(data) and _digest(data[:prefix[0]]) == prefix[1])
    lines = data.splitlines(keepends=True)
    if intact and not staged and 0 < prefix[0] < len(data):
        boundary = prefix[0]
        if data[boundary - 1] not in b"\r\n" and data[boundary] not in b"\r\n":
            # A valid last row need not have a final newline. Split only at the verified byte boundary.
            before = data[:boundary].splitlines(keepends=True)
            _parse(before[-1], path, len(before))
            before[-1] += b"\n"
            lines = before + data[boundary:].splitlines(keepends=True)
    # No prefix on old state. Reconcile by explicit row identity, never the retired team's old offset.
    start_at = 0 if staged or not intact else mark
    known = set()
    launched = set()
    if not intact and not shared:
        known = {fingerprint(r) for r in jsonl_dicts(loop.p.results) if r.get("id")}
        if t.get("launch_step"):
            launched = {rid for e in jsonl_dicts(loop.p.feed) if e.get("kind") == "step" and e.get("team") == tid
                        and e.get("run") == loop.st["run_id"] and e.get("step") == t["launch_step"]
                        for rid in result_ids(e)}
    if prefix and not intact:
        warnings.append("The registry changed before the step boundary. Checked individual observations.")
    rows = []
    for i in range(start_at, len(lines)):
        if not lines[i].strip():
            continue
        try:
            row = _parse(lines[i], path, i + 1)
        except RuntimeError:
            if shared and not intact and i < mark:
                continue  # unaffected historical line in an old shared registry
            raise
        step = t.get("step")
        source = row.get("step")
        this_step = bool(step) and type(source) is int and source in (step, t.get("launch_step") or step)
        same_run = row.get("run", loop.st["run_id"]) == loop.st["run_id"]
        team = row.get("team", None if shared else tid)
        if shared and (row.get("swarm") or team not in (tid, None) or not same_run):
            continue
        if not intact and (not this_step or not same_run or (shared and i < mark)):
            if not shared and fingerprint(row) not in known:
                warnings.append(f"{row['id'][:80]} predates this step or has no verified owner. Kept locally.")
            if not shared or i < mark or prefix or not source or not team:
                continue
        owned = this_step and same_run and team == tid and not row.get("swarm")
        if known and fingerprint(row) in known and (row.get("run") is None or row["id"] in launched):
            continue  # A published launch measurement belongs to the original step.
        before = dict(row)
        _stamp(loop, tid, row, owned, warnings)
        if row != before:
            lines[i] = _normalized(row) + b"\n"
        rows.append(row)
    _replace_lines(path, data, lines)
    return rows


def _central(path, ids):
    """A failed read must never be interpreted as an empty registry on retry."""
    for raw in _bytes(path).splitlines():
        try:
            row = json.loads(raw)
        except (ValueError, UnicodeError):
            continue  # Old malformed records cannot authorize a match.
        if isinstance(row, dict) and str(row.get("id")) in ids:
            yield row


def publish(path: Path, rows: list) -> tuple:
    """Idempotent even when the process stopped after append but before the phase save. Hold loop.lock."""
    if not rows:
        return [], []
    if path.is_symlink():
        raise RuntimeError("Refusing to publish through a linked registry")
    wanted = {fingerprint(r): r for r in rows}
    ids = {str(r["id"]) for r in rows}
    existing = {fingerprint(r) for r in _central(path, ids)}
    missing = [_normalized(r) + b"\n" for key, r in wanted.items() if key not in existing]
    if missing:
        path.parent.mkdir(exist_ok=True, parents=True)
        with path.open("a+b") as f:
            if f.tell():
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    lines = path.read_bytes().splitlines()
                    # A partial line could belong to someone else. Never guess the missing bytes.
                    _parse(lines[-1], path, len(lines))
                    f.write(b"\n")
            f.writelines(missing)
            f.flush()
            os.fsync(f.fileno())
    return verify(path, {key: r["id"] for key, r in wanted.items()})


def verify(path, copies):
    found = list(_central(path, set(copies.values())))
    missing = copies.keys() - {fingerprint(r) for r in found}
    if missing:
        names = ", ".join(copies[key] for key in sorted(missing)[:5])
        raise RuntimeError(f"Missing result in the project registry ({names}). Resume to retry collection.")
    counts = Counter(str(r["id"]) for r in found)
    conflicts = {str(r["id"]) for r in found if counts[str(r["id"])] > 1 or r.get("collection_conflict")}
    return [rid for rid in copies.values() if rid not in conflicts], sorted(conflicts)


def collect(loop, tid):
    t = loop.team(tid)
    warnings = []
    rows = _source(loop, tid, loop.team_dir(tid) / cfg.RESULTS_FILE, warnings)
    if t.get("step_results"):
        rows += _source(loop, tid, loop.step_dir(tid, t["step"]) / "results.jsonl", warnings, staged=True)
    copies = {fingerprint(r): r["id"] for r in rows}
    pending = t.get("pending_collection")
    if pending is not None:
        if "copies" in pending and pending["copies"] != copies:
            raise RuntimeError("The results changed during collection. Restore the original step file and resume.")
        if copies and "copies" not in pending:
            pending["copies"] = copies
            loop.save()
    verified, conflicts = publish(loop.p.results, rows)
    if conflicts:
        warnings.append("Withheld conflicting or unattributed results: " + ", ".join(conflicts[:6]))
    t.update(result_batch=dict(step=t["step"], verified=verified, conflicts=conflicts, copies=copies),
             mode_warnings=warnings, collection_issue=None)


def reviewed_ids(loop, tid):
    t = loop.team(tid)
    batch = t.get("result_batch")
    if not batch or batch["step"] != t.get("step"):
        return []
    if batch["copies"]:
        batch["verified"], batch["conflicts"] = verify(loop.p.results, batch["copies"])
    return list(batch["verified"])


def explorer_results(loop, tid, sw, slot, wd, mark):
    path = wd / cfg.RESULTS_FILE
    rows = []
    for i, line in enumerate(_bytes(path).splitlines()[mark:], mark + 1):
        if line.strip():
            obj = _parse(line, path, i)
            obj.update(team=tid, run=loop.st["run_id"], mode="exploration", swarm=sw["id"],
                       swarm_round=sw["round"], swarm_slot=slot)
            rows.append(obj)
    # Explorers choose names independently. Keep the human name and use the same URL-safe ID on retry.
    scope = [loop.st["run_id"], tid, sw["id"], sw["round"], slot]
    ids = {r["id"]: "sw-" + _digest(_normalized([*scope, r["id"]]))[:24] for r in rows}
    for r in rows:
        r["original_id"], r["id"] = r["id"], ids[r["id"]]
        for ref in ("corrects_id", "baseline_id", "comparator_id", "counterexample_id"):
            if isinstance(r.get(ref), str) and r[ref] in ids:
                r[ref] = ids[r[ref]]
    _, conflicts = publish(loop.p.results, rows)
    if conflicts:
        loop.ev("Withholding duplicate explorer result IDs: " + ", ".join(conflicts[:6]))
    return [r for r in rows if r["id"] not in conflicts]
