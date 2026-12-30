"""Opt-in recovery of skipped additions. Never execute, extract or replay a proposal."""
from __future__ import annotations

import gzip
import json
import re
import tarfile
import zlib

from . import history, skills
from .util import Paths, load_json, save_json

_LIMIT = 128000
_ARCHIVE = re.compile(r"checkpoints-c(\d+)-c(\d+)\.tar\.gz")


def _read(p, checkpoints):
    """Collect unambiguous copies only from the current run's own checkpoint paths."""
    files = {}
    for k in checkpoints:
        f = p.cp(k) / "skills-proposal.json"
        if f.parent.is_symlink() or f.parent.parent.is_symlink() or f.is_symlink():
            continue
        if f.is_file() and f.stat().st_size <= _LIMIT:
            files[k] = f.read_bytes()
    archive = p.root / "archive"
    if archive.is_symlink():
        return files
    wanted = {f"checkpoints/c{k:02d}/skills-proposal.json": k for k in checkpoints if k not in files}
    for path in sorted(archive.glob("checkpoints-*.tar.gz")):
        match = _ARCHIVE.fullmatch(path.name)
        if (not wanted or not match or path.is_symlink() or not path.is_file()
                or path.stat().st_size > history._MAX_BYTES):
            continue
        lo, hi = map(int, match.groups())
        if not any(lo <= k <= hi for k in wanted.values()):
            continue
        try:
            with gzip.open(path, "rb") as stream, tarfile.open(fileobj=history._Budget(stream), mode="r|") as tf:
                for i, m in enumerate(tf):
                    if i >= 3000:
                        break
                    k = wanted.get(m.name)
                    if k is None or not lo <= k <= hi:
                        continue
                    if k in files or not m.isfile() or m.issparse() or not 0 < m.size <= _LIMIT:
                        files[k] = b""
                        continue
                    with tf.extractfile(m) as f:
                        files[k] = f.read(_LIMIT + 1)
        except (OSError, EOFError, ValueError, tarfile.TarError, zlib.error):
            continue
    return files


def _identity(d):
    text = tuple(" ".join(d[k].casefold().split()) for k in ("type", "scope", "trigger", "action", "exception"))
    return (*text, skills.tier(d), skills.audience(d), d.get("mode", "any"))


def _preview(p, state, saved):
    versions = {c["id"]: c.get("skill_version") for c in state.get("checkpoints", [])
                if c.get("skill_error") in skills.CAPACITY_ERRORS}
    rows = skills.evidence(p)
    current = skills._snapshot(p, state.get("skill_version"))
    if not current:
        raise ValueError("Current skill snapshot unavailable.")
    used = set(saved.get("staged", []))
    existing = {_identity(d) for d in skills.history_drafts(p, rows, include_rejected=True).get("drafts", [])}
    used.update(skills.settings(p).get("rejected_drafts", []))
    existing.update(_identity(e) for e in current["entries"].values())
    files = _read(p, versions)
    duplicate = unsupported = unresolved = 0
    drafts = {}
    for k, version in versions.items():
        try:
            proposed = json.loads(files.get(k, b""))
            if (not isinstance(proposed, dict) or proposed.get("base_version") != version
                    or not isinstance(proposed.get("changes"), list) or len(proposed["changes"]) > skills._MAX_EDITS):
                raise ValueError()
            bank = skills._snapshot(p, version)
            if not bank:
                raise ValueError()
        except (TypeError, ValueError, RecursionError):
            unresolved += 1
            continue
        for item in proposed["changes"]:
            # Updates, commands, local scientific pins and dependencies need separate human inspection.
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                    or not skills._ID.fullmatch(item["id"]) or item["id"] in bank["entries"]
                    or any(f in item for f in ("tool", "claim_id", "claim_pin"))
                    or item.get("builds_on") or item.get("retire")
                    or skills._edit_problem(item, rows, {}, {})):
                unsupported += 1
                continue
            draft = {f: item[f] for f in (*skills._FIELDS, *skills.ROUTING, "sources", "comparison")
                     if f != "id" and f in item}
            draft["recovered_from"] = k
            key = skills.draft_key(draft)
            if key in used or _identity(draft) in existing:
                duplicate += 1
                continue
            existing.add(_identity(draft))
            drafts[key] = draft
    batch = list(drafts.values())[:skills.MAX_DRAFTS]
    payload = dict(drafts=batch, stamp_version=2,
                   sources={s: skills.source_stamp(rows[s]) for d in batch for s in d["sources"]})
    token = skills._fingerprint(dict(payload, run=state.get("run_id"), version=current["version"]))
    return dict(ok=True, checkpoints=len(versions), unresolved=unresolved, duplicate=duplicate, unsupported=unsupported,
                enabled=skills.settings(p).get("mode") in skills.LEARNING_MODES,
                available=len(drafts), token=token, drafts=batch), payload


def recover(repo, token=None):
    p = Paths(repo)
    root = skills._root(p)
    path = root / "recovered.json"
    if p.root.is_symlink() or root.is_symlink() or path.is_symlink() or path.with_suffix(".tmp").is_symlink():
        raise ValueError("Unexpected link in skill storage.")
    state, saved = load_json(p.state, {}), load_json(path, {})
    if saved.get("id") and saved["id"] not in (state.get("history_seen") or "").split("+"):
        if skills._read_drafts(p, skills.evidence(p), "recovered.json", False).get("drafts"):
            return dict(ok=True, pending=True)
    result, payload = _preview(p, state, saved)
    if token is None:
        return result
    with skills._WRITE_LOCK:
        if (not token or token != result["token"] or not payload["drafts"] or saved != load_json(path, {})
                or load_json(p.state, {}).get("skill_version") != state.get("skill_version")
                or skills.settings(p).get("mode") not in skills.LEARNING_MODES):
            raise ValueError("Skills or evidence changed. Refresh and preview again with learning enabled.")
        keys = set(saved.get("staged", [])) | {skills.draft_key(d) for d in payload["drafts"]}
        save_json(path, dict(payload, id="recovery-" + token[:16], staged=sorted(keys)))
    return dict(ok=True, count=len(payload["drafts"]))
