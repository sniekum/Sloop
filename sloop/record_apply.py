"""Recover one interrupted checkpoint from its transient write set.

Only files named by the controller are eligible. A retry may see either side of a
write, never silently rebase a prepared edit on an unrelated external change.
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

from . import knowledge
from .util import save_json


def _digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def _read(path):
    if path.is_symlink() or path.parent.is_symlink():
        raise RuntimeError(f"Unexpected link at {path}")
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _check(path, old, text):
    current = _digest(_read(path))
    if current == _digest(text.encode() if text is not None else None):
        return False
    if current != old:
        raise RuntimeError(f"{path.name} changed during record application. Preserve the external edit and "
                           "restore the version from before the interruption to resume.")
    return True


def _publish(path, old, text):
    if not _check(path, old, text):
        return
    if text is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(text.encode())
            f.flush()
            os.fsync(f.fileno())
            if path.exists():
                temp.chmod(path.stat().st_mode)
            if _check(path, old, text):
                temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def read_dict(path, default):
    data = _read(path)
    if data is None:
        return default
    try:
        obj = json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise RuntimeError(f"Cannot read {path.name}. Restore the complete file before resuming.") from exc
    if not isinstance(obj, dict):
        raise RuntimeError(f"Invalid record data in {path.name}")
    return obj


def read_ledger(path, *, valid=None):
    """Readers can skip damaged lines. A writer must account for every existing entry."""
    rows = {}
    for n, line in enumerate((_read(path) or b"").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            key = row["id"]
            if not isinstance(key, str) or not key.strip() or key in rows or (valid and not valid(key)):
                raise ValueError("missing or duplicate ID")
        except (ValueError, TypeError, KeyError) as exc:
            raise RuntimeError(f"Cannot preserve {path.name} line {n}. Check the row and its ID before resuming.") from exc
        rows[key] = row
    return rows


def pending(p, *, prepare=False):
    rows = read_dict(p.pending, {"events": []}).get("events")
    if not isinstance(rows, list) or any(not isinstance(x, dict) for x in rows):
        raise RuntimeError(f"Invalid held edits in {p.pending.name}. Restore the complete file before resuming.")
    if not prepare:
        return rows
    if any(not c.get("eid") for c in rows):
        for i, c in enumerate(rows):
            if not c.get("eid"):
                c["eid"] = "legacy-" + _digest(json.dumps([i, c], sort_keys=True).encode())[:20]
        save_json(p.pending, {"events": rows})
    if len({c["eid"] for c in rows}) != len(rows):
        raise RuntimeError("Repeated held edit ID. Check record-pending.json before applying.")
    return rows


class WriteSet:
    def __init__(self, p, k, run):
        self.p, self.k, self.run = p, k, run
        self.stage = p.cp(k) / "record-staged.json"
        self.receipt = p.cp(k) / "record-applied.json"
        self.proposal = p.cp(k) / "knowledge-proposal.json"
        self.knowledge_receipt = p.cp(k) / "knowledge-applied.json"
        targets = (p.objective, p.milestones, p.claims, p.hypotheses, p.progress, p.decisions,
                   p.findings, p.capabilities, p.claims_md, p.knowledge, p.record_deck,
                   p.record_deck.with_name("deck.md"), p.record_deck.with_name("story.md"),
                   self.knowledge_receipt)
        self.paths = {str(f.relative_to(p.repo)): f for f in targets}
        self.data = read_dict(self.stage, None)
        if self.data is not None:
            if self.data.get("run") != run or self.data.get("checkpoint") != k:
                raise RuntimeError("A staged record belongs to a different checkpoint")
            return
        if p.record.is_symlink():
            raise RuntimeError("Unexpected link at the project record")
        self.before = {key: _digest(_read(f)) for key, f in self.paths.items()}

    def prepare(self, changes, targets, receipt):
        if self.proposal.is_file():
            read_ledger(self.p.knowledge, valid=knowledge._ID_RE.fullmatch)
        self.data = dict(run=self.run, checkpoint=self.k, receipt=receipt,
                         held={c["eid"]: c for c in changes}, before=self.before,
                         writes={str(path.relative_to(self.p.repo)): text for path, text in targets.items()},
                         proposal=_digest(_read(self.proposal)))
        self.stage.parent.mkdir(parents=True, exist_ok=True)
        save_json(self.stage, self.data)

    def publish(self, loop, held):
        data = self.data
        if self.p.record.is_symlink() or _digest(_read(self.proposal)) != data["proposal"]:
            raise RuntimeError("Record location or knowledge proposal changed during checkpoint recovery")
        for row in held:
            if row["eid"] in data["held"] and data["held"][row["eid"]] != row:
                raise RuntimeError(f"Held edit {row['eid']} changed during checkpoint recovery")
        writes = data["writes"]
        for key, old in data["before"].items():
            if key in writes:
                _check(self.paths[key], old, writes[key])
            elif _digest(_read(self.paths[key])) != old:
                raise RuntimeError(f"{key} changed during record application")
        for key, text in writes.items():
            _publish(self.paths[key], data["before"][key], text)
        # Knowledge pins depend on the *applied* claims. Freeze them before the first knowledge write.
        if data["proposal"] and "knowledge_ready" not in data:
            updates = {}
            def stage(entries, result):
                if entries is not None:
                    updates[self.p.knowledge] = knowledge.encode_entries(entries)
                updates[self.knowledge_receipt] = json.dumps(result, indent=2)
            knowledge.apply_proposal(loop, self.proposal, self.k, publish=stage)
            writes.update({str(f.relative_to(self.p.repo)): s for f, s in updates.items()})
            data["knowledge_ready"] = True
            save_json(self.stage, data)
            for path, text in updates.items():
                _publish(path, data["before"][str(path.relative_to(self.p.repo))], text)
        return data["receipt"]
