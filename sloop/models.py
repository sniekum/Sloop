"""CLI model discovery, effort parsing, flag manipulation, and human-readable model labels."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

_MODEL_CAT_LOCK = threading.Lock()
_MODEL_CAT_CACHE: dict = {"key": None, "t": 0.0, "data": None}
_MODEL_CAT_TTL = 600.0
_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,120}$")
EFFORT_ORDER = ("persistent", "ultra", "max", "xhigh", "high", "medium", "low")
EFFORT_LABELS = {
    "persistent": "Persistent",
    "ultra": "Ultra",
    "max": "Max",
    "xhigh": "XHigh",
    "high": "High",
    "medium": "Medium",
    "low": "Low",
}
_EFFORT_SUFFIX_RE = re.compile(r"-(persistent|ultra|max|xhigh|high|medium|low)$", re.I)
_EFFORT_DISP_RE = re.compile(r"\s*\((persistent|ultra|max|xhigh|high|medium|low)\)\s*$", re.I)
_CLAUDE_EFFORTS = ["max", "xhigh", "high", "medium", "low"]
_CODEX_DEFAULT_EFFORTS = ["max", "xhigh", "high", "medium", "low"]
_CLAUDE_ALIASES = (
    ("opus", "Claude Opus"),
    ("sonnet", "Claude Sonnet"),
    ("haiku", "Claude Haiku"),
    ("fable", "Claude Fable"),
)
_CLAUDE_FAMILY_ORDER = {"opus": 0, "sonnet": 1, "haiku": 2, "fable": 3}

# Permission flags only one CLI takes. AGENT_ARGS are per role, so they outlive a change of the role's CLI
# (e.g. agy's --mode=auto left on a coder that is now codex, which then won't start).
_CLI_ONLY_FLAGS = {
    "agy": ("--mode",),
    "codex": ("--ask-for-approval", "--full-auto", "--dangerously-bypass-approvals-and-sandbox"),
    "claude": ("--permission-mode", "--dangerously-skip-permissions"),
}
_CLAUDE_SESS_CACHE: dict = {}


def _sort_efforts(levels) -> list:
    want = {str(x or "").strip().lower() for x in (levels or [])}
    return [e for e in EFFORT_ORDER if e in want]


def split_model_spec(spec: str) -> tuple:
    """Split '<base>@<effort>' into (base, effort). Returns (spec, '') if no valid effort suffix."""
    s = str(spec or "").strip()
    if "@" in s:
        base, eff = s.rsplit("@", 1)
        eff_l = eff.strip().lower()
        if eff_l in EFFORT_LABELS:
            return base.strip(), eff_l
    return s, ""


def _flags_fit(kind: str, args: list) -> bool:
    """False when `args` carry a flag that only another CLI takes."""
    other = {f for k, fl in _CLI_ONLY_FLAGS.items() if k != kind for f in fl}
    return not any(str(a).split("=", 1)[0] in other for a in (args or []))


def _strip_model_and_effort_flags(args: list) -> list:
    out, i = [], 0
    items = [str(a) for a in (args or [])]
    while i < len(items):
        s = items[i]
        if s in ("--model", "-m", "--effort"):
            i += 2
            continue
        if s.startswith(("--model=", "--effort=")) or (s.startswith("-m") and len(s) > 2):
            i += 1
            continue
        if s in ("-c", "--config") and i + 1 < len(items) and "model_reasoning_effort" in items[i + 1]:
            i += 2
            continue
        if s.startswith(("-c=", "--config=")) and "model_reasoning_effort" in s:
            i += 1
            continue
        out.append(s)
        i += 1
    return out


def _claude_catalog_models() -> list:
    """Read versioned Claude models from the newest Claude Code local model-catalog cache, if present."""
    cat_dir = Path.home() / ".claude" / "cache" / "model-catalog"
    best_data, best_key = None, (-1, -1.0)
    try:
        if not cat_dir.is_dir():
            return []
        candidates = [f for f in cat_dir.glob("*-cc.json") if f.is_file() and not f.name.endswith(".badges.json")]
    except OSError:
        return []
    for fp in candidates:
        try:
            mt = fp.stat().st_mtime
            data = json.loads(fp.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        fetched = int(data.get("fetchedAt") or 0)
        key = (fetched, mt)
        if key > best_key:
            best_key = key
            best_data = data
    if not best_data:
        return []
    raw = ((best_data.get("catalog") or {}).get("config") or {}).get("models") or []
    return [m for m in raw if isinstance(m, dict) and isinstance(m.get("id"), str)]


def _claude_model_sort_key(m: dict) -> tuple:
    slug = str(m.get("id") or "").strip().lower()
    sec_rank = 0 if str(m.get("section") or "").strip().lower() == "main" else 1
    fam = str((m.get("runtime") or {}).get("family") or "").strip().lower()
    if not fam:
        fm = re.match(r"^claude-([a-z]+)-", slug)
        fam = fm.group(1) if fm else ""
    fam_rank = _CLAUDE_FAMILY_ORDER.get(fam, 9)
    vm = re.match(r"^claude-[a-z]+-(\d+)(?:-(\d+))?(?:-\d{6,})?$", slug)
    maj = int(vm.group(1)) if vm else 0
    minor = int(vm.group(2)) if (vm and vm.group(2) is not None) else 0
    return (sec_rank, fam_rank, -maj, -minor, slug)


def _claude_model_efforts(m: dict) -> list:
    rt = m.get("runtime") if isinstance(m.get("runtime"), dict) else {}
    if "effort_levels" in rt:
        lvls = rt.get("effort_levels")
        if isinstance(lvls, list):
            return _sort_efforts(lvls)
        if lvls is None:
            th = m.get("thinking") if isinstance(m.get("thinking"), dict) else {}
            if th.get("type") == "effort" and isinstance(th.get("effort_options"), list):
                return _sort_efforts([o.get("id") for o in th["effort_options"] if isinstance(o, dict)])
            return []
    th = m.get("thinking") if isinstance(m.get("thinking"), dict) else {}
    if th.get("type") == "effort" and isinstance(th.get("effort_options"), list):
        return _sort_efforts([o.get("id") for o in th["effort_options"] if isinstance(o, dict)])
    return list(_CLAUDE_EFFORTS)


def _model_cache_stamp() -> tuple:
    """Cheap stat stamp of local CLI model-catalog caches so new model releases appear immediately."""
    def _sig(p: Path) -> str:
        try:
            st = p.stat()
            return f"{int(st.st_mtime_ns)}:{st.st_size}"
        except OSError:
            return ""
    home = Path.home()
    cat_dir = home / ".claude" / "cache" / "model-catalog"
    cc_sig = ""
    try:
        if cat_dir.is_dir():
            files = [f for f in cat_dir.glob("*-cc.json") if f.is_file() and not f.name.endswith(".badges.json")]
            if files:
                newest = max(files, key=lambda f: f.stat().st_mtime_ns)
                cc_sig = f"{newest.name}:{_sig(newest)}"
    except OSError:
        pass
    return (_sig(home / ".codex" / "models_cache.json"), _sig(home / ".claude" / "settings.json"), cc_sig)


def _format_claude_model(mid: str) -> str:
    s = str(mid or "").strip()
    low = s.lower()
    for alias, lbl in _CLAUDE_ALIASES:
        if low == alias:
            return lbl
    m = re.match(r"^claude-([a-z]+)-(\d+)-(\d+)(?:-\d{6,})?$", low)
    if m:
        return f"Claude {m.group(1).title()} {m.group(2)}.{m.group(3)}"
    m2 = re.match(r"^claude-([a-z]+)-(\d+)$", low)
    if m2:
        return f"Claude {m2.group(1).title()} {m2.group(2)}"
    return s


def _discover_cli_models(kind: str) -> tuple:
    """Discover base selectable models + ordered effort levels for a CLI backend.
    Returns (items_list, agy_variants_dict, extra_labels_dict).
    """
    items, agy_variants, extra_labels = [], {}, {}
    seen = set()

    if kind == "agy":
        if shutil.which("agy"):
            try:
                p = subprocess.run(
                    ["agy", "models"],
                    stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=6,
                )
                if p.returncode == 0:
                    grouped: dict = {}  # base_slug -> {"label": str, "variants": {effort: full_slug}}
                    order = []
                    for raw in (p.stdout or "").splitlines():
                        line = raw.strip()
                        if not line or "\t" not in line:
                            continue
                        slug, disp = line.split("\t", 1)
                        slug, disp = slug.strip(), disp.strip()
                        if not _MODEL_ID_RE.match(slug) or not disp or slug.lower() in ("id", "model", "name"):
                            continue
                        extra_labels[f"agy:{slug}"] = disp
                        extra_labels[slug] = disp
                        # Antigravity dropdown: Gemini models only (skip Claude duplicates & Orchestrators)
                        if not slug.lower().startswith("gemini-") or "orchestrator" in slug.lower() \
                                or disp.lower().startswith("orchestrator"):
                            continue
                        em = _EFFORT_SUFFIX_RE.search(slug)
                        if em:
                            eff = em.group(1).lower()
                            base_slug = slug[:em.start()]
                            base_disp = _EFFORT_DISP_RE.sub("", disp).strip() or base_slug
                        else:
                            eff = ""
                            base_slug, base_disp = slug, disp
                        if base_slug not in grouped:
                            grouped[base_slug] = {"label": base_disp, "variants": {}}
                            order.append(base_slug)
                        if eff:
                            grouped[base_slug]["variants"][eff] = slug
                    for base_slug in order:
                        info = grouped[base_slug]
                        effs = _sort_efforts(info["variants"].keys())
                        def_eff = "high" if "high" in info["variants"] else (
                            "medium" if "medium" in info["variants"] else (effs[0] if effs else "")
                        )
                        if info["variants"]:
                            agy_variants[base_slug] = {"variants": dict(info["variants"]), "default": def_eff}
                        items.append({
                            "value": f"agy:{base_slug}",
                            "label": info["label"],
                            "model": base_slug,
                            "kind": "agy",
                            "efforts": effs,
                            "default_effort": def_eff,
                        })
            except (OSError, subprocess.SubprocessError):
                pass
    elif kind == "codex":
        try:
            cf = Path.home() / ".codex" / "models_cache.json"
            if cf.is_file():
                data = json.loads(cf.read_text(encoding="utf-8", errors="replace"))
                rows = [m for m in (data.get("models") or []) if isinstance(m, dict) and m.get("visibility") == "list"]
                rows.sort(key=lambda m: (int(m.get("priority") if m.get("priority") is not None else 999), str(m.get("slug") or "")))
                for m in rows:
                    slug = str(m.get("slug") or "").strip()
                    if not slug or not _MODEL_ID_RE.match(slug) or slug in seen:
                        continue
                    seen.add(slug)
                    disp = str(m.get("display_name") or slug).strip()
                    lvls = [x.get("effort") for x in (m.get("supported_reasoning_levels") or []) if isinstance(x, dict)]
                    effs = _sort_efforts(lvls) or list(_CODEX_DEFAULT_EFFORTS)
                    def_eff = str(m.get("default_reasoning_level") or "").strip().lower()
                    if def_eff not in EFFORT_LABELS:
                        def_eff = ""
                    extra_labels[slug] = disp
                    items.append({
                        "value": f"codex:{slug}",
                        "label": disp,
                        "model": slug,
                        "kind": "codex",
                        "efforts": effs,
                        "default_effort": def_eff,
                    })
        except (OSError, ValueError, TypeError):
            pass
    elif kind == "claude":
        for slug, label in _CLAUDE_ALIASES:
            seen.add(slug)
            items.append({
                "value": f"claude:{slug}",
                "label": label,
                "model": slug,
                "kind": "claude",
                "efforts": list(_CLAUDE_EFFORTS),
                "default_effort": "",
            })
        for m in sorted(_claude_catalog_models(), key=_claude_model_sort_key):
            slug = str(m.get("id") or "").strip()
            if not slug or slug in seen or not _MODEL_ID_RE.match(slug):
                continue
            seen.add(slug)
            raw_name = str(m.get("name") or "").strip()
            if raw_name:
                label = raw_name if raw_name.lower().startswith("claude ") else f"Claude {raw_name}"
            else:
                label = _format_claude_model(slug)
            extra_labels[slug] = label
            items.append({
                "value": f"claude:{slug}",
                "label": label,
                "model": slug,
                "kind": "claude",
                "efforts": _claude_model_efforts(m),
                "default_effort": "",
            })
        try:
            sf = Path.home() / ".claude" / "settings.json"
            if sf.is_file():
                data = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
                cur = str(data.get("model") or "").strip()
                if cur and cur not in seen and _MODEL_ID_RE.match(cur):
                    seen.add(cur)
                    items.append({
                        "value": f"claude:{cur}",
                        "label": _format_claude_model(cur),
                        "model": cur,
                        "kind": "claude",
                        "efforts": list(_CLAUDE_EFFORTS),
                        "default_effort": "",
                    })
        except (OSError, ValueError, TypeError):
            pass
    return items, agy_variants, extra_labels


def build_model_catalog(chat_models: list, force: bool = False) -> dict:
    """Grouped base-model + ordered thinking-effort catalog across `chat_models` backends (cached per PATH/HOME)."""
    chat_models = list(chat_models or [])
    cache_key = (
        os.environ.get("PATH", ""),
        str(Path.home()),
        tuple((str(m.get("kind") or ""), str(m.get("name") or "")) for m in chat_models),
        _model_cache_stamp(),
    )
    now = time.time()
    with _MODEL_CAT_LOCK:
        if not force and _MODEL_CAT_CACHE["data"] is not None and _MODEL_CAT_CACHE["key"] == cache_key \
                and (now - _MODEL_CAT_CACHE["t"]) < _MODEL_CAT_TTL:
            return _MODEL_CAT_CACHE["data"]

    groups, labels, agy_variants, agy_reverse = [], {}, {}, {}
    seen_kinds = set()
    for m in chat_models:
        kind = str(m.get("kind") or "")
        name = str(m.get("name") or kind)
        ok = kind in ("claude", "codex", "agy") and bool(shutil.which(kind))
        labels[name] = name
        labels[kind] = name
        def_effs = list(_CLAUDE_EFFORTS) if kind == "claude" else (list(_CODEX_DEFAULT_EFFORTS) if kind == "codex" else [])
        opts = [{"value": name, "label": f"{name} (default)", "efforts": def_effs, "default_effort": "", "ok": ok}]
        if kind in ("claude", "codex", "agy") and kind not in seen_kinds:
            seen_kinds.add(kind)
            found, av, ex_lbls = _discover_cli_models(kind)
            labels.update(ex_lbls)
            agy_variants.update(av)
            for base_slug, info in av.items():
                for eff, full_slug in info["variants"].items():
                    agy_reverse[f"agy:{full_slug}"] = f"agy:{base_slug}@{eff}"
            for cm in found:
                opts.append({
                    "value": cm["value"],
                    "label": cm["label"],
                    "efforts": cm.get("efforts") or [],
                    "default_effort": cm.get("default_effort") or "",
                    "ok": ok,
                })
                labels[cm["value"]] = cm["label"]
        groups.append({"kind": kind, "label": name, "ok": ok, "options": opts})

    data = {
        "groups": groups,
        "efforts": dict(EFFORT_LABELS),
        "effort_order": list(EFFORT_ORDER),
        "labels": labels,
        "agy_variants": agy_variants,
        "agy_reverse": agy_reverse,
    }
    with _MODEL_CAT_LOCK:
        _MODEL_CAT_CACHE.update(key=cache_key, t=now, data=data)
    return data


def format_model_display_name(spec: str, cat: dict, fallback: str = "") -> str:
    """Human-readable label for a model spec ('agy:gemini-4-neon@xhigh', 'claude:opus@high', 'Codex', etc.)."""
    s = str(spec or "").strip()
    if not s:
        return fallback or "Auto"
    base, eff = split_model_spec(s)
    lbl = cat["labels"].get(base)
    if not lbl:
        if ":" in base:
            kind, mid = base.split(":", 1)
            k, m = kind.strip().lower(), mid.strip()
            if k == "claude":
                lbl = _format_claude_model(m)
            else:
                lbl = cat["labels"].get(m) or m
        else:
            lbl = fallback or base
    if eff and eff in EFFORT_LABELS and f"({EFFORT_LABELS[eff].lower()})" not in lbl.lower():
        return f"{lbl} ({EFFORT_LABELS[eff]})"
    return lbl


def _claude_session_model(session_id: str) -> str:
    """Read the last model name recorded in a live Claude Code session JSONL, cached by mtime."""
    sid = str(session_id or "").strip()
    if not sid or not re.fullmatch(r"[A-Za-z0-9_-]{8,80}", sid):
        return ""
    proj_root = Path.home() / ".claude" / "projects"
    try:
        if not proj_root.is_dir():
            return ""
        hit = _CLAUDE_SESS_CACHE.get(sid)
        fp = None
        if hit and hit[0] and hit[0].is_file():
            fp = hit[0]
        else:
            for cand in proj_root.glob(f"*/{sid}.jsonl"):
                fp = cand
                break
    except OSError:
        return ""
    if not fp:
        return ""
    try:
        mt = fp.stat().st_mtime
        if hit and hit[0] == fp and hit[1] == mt:
            return hit[2]
        with open(fp, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 65536))
            chunk = f.read().decode("utf-8", "replace")
        found = ""
        for line in reversed(chunk.splitlines()):
            if '"model"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            m = (d.get("message") or {}).get("model") if isinstance(d.get("message"), dict) else None
            m = m or d.get("model")
            if isinstance(m, str) and m.strip():
                found = m.strip()
                break
        _CLAUDE_SESS_CACHE[sid] = (fp, mt, found)
        return found
    except OSError:
        return ""


def _parse_args_model_effort(args: list) -> tuple:
    """Extract explicit (model_id, effort) from CLI args list."""
    model_id, effort = "", ""
    items = [str(a) for a in (args or [])]
    i = 0
    while i < len(items):
        s = items[i]
        if s in ("--model", "-m") and i + 1 < len(items):
            model_id = items[i + 1].strip()
            i += 2
            continue
        if s.startswith("--model="):
            model_id = s.split("=", 1)[1].strip()
        elif s.startswith("-m") and len(s) > 2:
            model_id = s[2:].strip()
        elif s == "--effort" and i + 1 < len(items):
            effort = items[i + 1].strip().lower()
            i += 2
            continue
        elif s.startswith("--effort="):
            effort = s.split("=", 1)[1].strip().lower()
        elif s in ("-c", "--config") and i + 1 < len(items) and "model_reasoning_effort" in items[i + 1]:
            m = re.search(r'model_reasoning_effort\s*=\s*["\']?([a-zA-Z0-9_-]+)', items[i + 1])
            if m:
                effort = m.group(1).lower()
            i += 2
            continue
        i += 1
    return model_id, effort


def _cli_default_model_effort(kind: str, session_id: str = "") -> tuple:
    """Read the harness's configured default (model_label_or_id, effort) from local CLI config files."""
    kind = str(kind or "").lower()
    if kind == "agy":
        try:
            sf = Path.home() / ".gemini" / "antigravity-cli" / "settings.json"
            if sf.is_file():
                d = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
                m = str(d.get("model") or "").strip()
                if m:
                    return m, ""
        except (OSError, ValueError, TypeError):
            pass
    elif kind == "codex":
        try:
            cf = Path.home() / ".codex" / "config.toml"
            if cf.is_file():
                mod, eff = "", ""
                for line in cf.read_text(encoding="utf-8", errors="replace").splitlines():
                    st = line.strip()
                    if not st or st.startswith("#"):
                        continue
                    if st.startswith("["):
                        break  # stop at first [section] header
                    mm = re.match(r'^model\s*=\s*["\']([^"\']+)["\']', st)
                    if mm:
                        mod = mm.group(1).strip()
                    em = re.match(r'^model_reasoning_effort\s*=\s*["\']([^"\']+)["\']', st)
                    if em:
                        eff = em.group(1).strip().lower()
                if mod or eff:
                    return mod, eff
        except OSError:
            pass
    elif kind == "claude":
        live_mod = _claude_session_model(session_id) if session_id else ""
        try:
            sf = Path.home() / ".claude" / "settings.json"
            if sf.is_file():
                d = json.loads(sf.read_text(encoding="utf-8", errors="replace"))
                mod = live_mod or str(d.get("model") or "").strip()
                eff = ""
                ms = d.get("modelSettings") if isinstance(d.get("modelSettings"), dict) else {}
                if live_mod and isinstance(ms.get(live_mod), dict) and ms[live_mod].get("effortLevel"):
                    eff = str(ms[live_mod]["effortLevel"]).strip().lower()
                elif not eff and d.get("effortLevel"):
                    eff = str(d["effortLevel"]).strip().lower()
                if mod or eff:
                    return mod, eff
        except (OSError, ValueError, TypeError):
            pass
        if live_mod:
            return live_mod, ""
    return "", ""


def format_agent_model_label(
    kind: str,
    args: list,
    *,
    session_id: str = "",
    get_catalog=None,
) -> str:
    """Format human-readable active model (+ effort) label from CLI args or local CLI defaults."""
    kind = str(kind or "").lower()
    mod, eff = _parse_args_model_effort(args or [])
    if not mod or not eff:
        dmod, deff = _cli_default_model_effort(kind, session_id=session_id)
        mod = mod or dmod
        eff = eff or deff
    if not mod:
        return ""
    if kind == "agy":
        cat = get_catalog() if get_catalog else {"labels": {}}
        lbl = cat["labels"].get(f"agy:{mod}") or cat["labels"].get(mod) or mod
    elif kind == "claude":
        lbl = _format_claude_model(mod)
    elif kind == "codex":
        cat = get_catalog() if get_catalog else {"labels": {}}
        lbl = cat["labels"].get(f"codex:{mod}") or cat["labels"].get(mod) or mod
    else:
        lbl = mod
    if eff and eff in EFFORT_LABELS and f"({EFFORT_LABELS[eff].lower()})" not in lbl.lower():
        return f"{lbl} ({EFFORT_LABELS[eff]})"
    return lbl
