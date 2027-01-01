"""Group explicitly comparable observations, independently of evidence collection."""
from __future__ import annotations

import json


def _num_val(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if (v == v and abs(v) != float("inf")) else None
    return None


def _constraints_ok(metrics: dict, constraints) -> bool:
    if not isinstance(constraints, dict) or not constraints:
        return True
    if not isinstance(metrics, dict):
        return False
    for k, bound in constraints.items():
        val = _num_val(metrics.get(k))
        if val is None:
            return False
        if not isinstance(bound, dict) or not bound or set(bound) - {"min", "max"}:
            return False
        if any(_num_val(b) is None for b in bound.values()):
            return False
        if val < bound.get("min", val) or val > bound.get("max", val):
            return False
    return True

_COMPARISON_BASIS = ("run", "mode", "milestone", "comparison_group", "dataset", "split", "target", "budget",
                     "unit", "units", "denominator", "primary_metric")


def basis(e):
    direction = str(e.get("metric_direction") or "").strip().lower()
    direction = ("max" if direction in ("max", "higher", "maximize", "up") else
                 "min" if direction in ("min", "lower", "minimize", "down") else "")
    return [*[e.get(k) for k in _COMPARISON_BASIS], direction]


def _mark_best_feasible(exps):
    """Separate the best observed number from the best eligible result that cleared both reviews."""
    groups = {}
    for row in exps:
        row.update(eligible=None, best_feasible=False, highest_observed=False)
        key = basis(row)
        if row["_comparison"] and row["run"] and str(row["primary_metric"]).strip() and key[-1]:
            groups.setdefault(json.dumps(key, sort_keys=True), []).append(row)
    for group in groups.values():
        if len(group) < 2:
            continue
        limits = [r["constraints"] for r in group if r.get("constraints")]
        if limits and any(c != limits[0] for c in limits):
            for row in group:
                row["ranking_unknown"] = True
                row["limit_conflict"] = True
            continue
        # A primary score alone cannot rank a multi-measure trial. An older row
        # may be a shortcut, a diagnostic, or a candidate that missed another bar.
        multi = any(isinstance(r.get("metrics"), dict) and len(r["metrics"]) > 1 for r in group)
        direction = basis(group[0])[-1]
        scored = []
        for row in group:
            metrics = row.get("metrics") or {}
            value = _num_val(metrics.get(row["primary_metric"]))
            if value is None or row["evidence_status"] not in ("current", "disputed"):
                row["eligible"] = False
            elif row["is_baseline"]:
                row["eligible"] = "baseline"
            elif row.get("comparison_role") in ("control", "diagnostic", "broken", "accounting", "shortcut"):
                row["eligible"] = "control"
            elif row.get("comparison_role") not in ("", None, "candidate", "method"):
                row["ranking_unknown"] = True
            elif multi and not limits and row.get("feasible") is None:
                row["ranking_unknown"] = True
            elif row.get("feasible") is False or not _constraints_ok(metrics, limits[0] if limits else None):
                row["eligible"] = False
            else:
                row["eligible"] = True
                scored.append((value if direction == "max" else -value, row))
        if limits:
            for row in group:
                row["comparison_limits"] = limits[0]
        if not scored or any(r.get("ranking_unknown") for r in group):
            continue
        observed = max(v for v, _ in scored)
        best = max((v for v, r in scored if cleared(r)), default=None)
        for value, row in scored:
            row["highest_observed"] = value == observed
            row["best_feasible"] = value == best and cleared(row)


def cleared(row):
    return row.get("evidence_status") == "current" and row.get("review_status") == "reviewed"


def select(rows, limit, priority=()):
    """Keep whole examples. A question may span several comparisons with unrelated controls."""
    if not rows or limit < 1:
        return []
    chosen, seen = [], set()
    priority = set(priority)

    def take(row):
        if row and row.get("id") not in seen and len(chosen) < limit:
            chosen.append(row)
            seen.add(row["id"])

    def first(test):
        return next((r for r in rows if r.get("id") not in seen and test(r)), None)

    focus = first(lambda r: r["id"] in priority and cleared(r))
    lead = first(lambda r: r.get("best_feasible") and (not focus or basis(r) == basis(focus)))
    lead = lead or first(lambda r: r.get("best_feasible")) or focus
    take(lead)

    def matched(row):
        return not lead or basis(row) == basis(lead)

    def control(r):
        return r.get("is_baseline") and matched(r) and (
            not lead or not lead.get("baseline_id") or r["id"] == lead["baseline_id"])

    take(first(lambda r: control(r) and cleared(r)) or first(control))
    # Show a stronger challenger even if disqualified. Never declare it the reviewed winner.
    take(first(lambda r: matched(r) and r.get("review_status") == "disputed" and r.get("highest_observed"))
         or first(lambda r: matched(r) and r.get("review_status") == "disputed")
         or first(lambda r: r.get("review_status") == "disputed"))
    take(first(lambda r: matched(r) and r.get("highest_observed") and not cleared(r)))
    take(first(lambda r: matched(r) and r.get("comparison_role") in ("control", "broken", "shortcut")))
    take(first(lambda r: matched(r) and r.get("eligible") is False and cleared(r)))
    take(first(lambda r: r.get("is_correction") or r.get("corrects_id")))
    take(first(lambda r: r["id"] in priority))
    take(first(lambda r: r.get("superseded_by") or r.get("evidence_status") in ("withdrawn", "rolled_back")))
    # Old logs can lack scores or review provenance. Include both ends of long batches as context.
    if len(rows) > limit:
        take(rows[-1])
        take(rows[0])
    for test in (lambda r: r["id"] in priority, lambda r: r.get("key_evidence") and cleared(r), cleared, lambda r: True):
        for r in rows:
            if len(chosen) == limit:
                return chosen
            if test(r):
                take(r)
    return chosen


def table_sample(rows, limit=6):
    """Show extremes *and* contrary outcomes in a single unrankable group.

    Preserve reviewed controls and tied results. The sort only chooses rows
    for display. It never infers who qualified, or which examples overlapped.
    """
    if len(rows) <= limit or not any(r.get("ranking_unknown") for r in rows):
        return select(rows, limit)
    # Registry order is arbitrary. Prefer cited rows to break ties between
    # otherwise equivalent outcomes, then use a stable result identifier.
    rows = sorted(rows, key=lambda r: (not r.get("key_evidence"), str(r["id"])))
    chosen = select(rows, limit)
    metric = rows[0].get("primary_metric")
    scored = [r for r in rows if _num_val((r.get("metrics") or {}).get(metric)) is not None]
    if not scored:
        return chosen
    sign = -1 if basis(rows[0])[-1] == "min" else 1
    levels = {}
    for r in sorted(scored, key=lambda x: -sign*x["metrics"][metric]):
        levels.setdefault(r["metrics"][metric], []).append(r)
    protected = [r for r in chosen if r.get("is_baseline") or r.get("review_status") == "disputed"
                 or r.get("comparison_role") in ("broken", "control", "shortcut")]
    ends = [v for v in list(levels.values())[:2] for v in v[:2]]
    selected = {}
    other_end = [r for r in list(levels.values())[-1] if r not in protected]
    for row in protected + ends + other_end + chosen + scored:
        selected[row["id"]] = row
        if len(selected) == limit:
            break
    return list(selected.values())


def metric_facts(row, limit=12):
    """Keep required metrics together. Never silently omit a constraint value."""
    metrics = row.get("metrics")
    if not isinstance(metrics, dict):
        return {}
    limits = row.get("comparison_limits") or row.get("constraints") or {}
    required = [row.get("primary_metric")]
    if isinstance(limits, dict):
        required.extend(limits)
    paired = row.get("paired_metrics")
    if isinstance(paired, list):
        required.extend(k for k in paired if isinstance(k, str))
    numbers = {k: v for k, v in metrics.items() if _num_val(v) is not None}
    order = dict.fromkeys([k for k in required if isinstance(k, str) and k in numbers] + sorted(numbers))
    return {k: numbers[k] for k in list(order)[:max(limit, len(required))]}


def compact_arm(row):
    """Preserve zero values, review state and the primary measure ahead of optional narrative."""
    keys = ("id", "mode", "arm", "comparison_group", "primary_metric", "metric_direction", "unit", "units",
            "denominator", "is_baseline", "best_feasible", "highest_observed", "evidence_status", "review_status",
            "registration_state", "corrects_id", "superseded_by", "split", "target", "dataset", "budget")
    item = {k: str(row[k])[:75] if k != "id" and len(str(row[k])) > 75 else row[k]
            for k in keys if row.get(k) or (k in ("budget", "denominator") and row.get(k) == 0)}
    if row.get("feasible") is False or row.get("eligible") is False:
        item["eligible"] = False
    metrics = row.get("metrics")
    numeric = metric_facts(row)
    if numeric:
        item["metrics"] = numeric
        if len(numeric) < len(metrics):
            item["other_metrics"] = len(metrics) - len(numeric)
    for key in ("comparison_role", "ranking_unknown", "comparison_limits", "paired_metrics"):
        if row.get(key):
            item[key] = row[key]
    if row.get("constraints") and "comparison_limits" not in item:
        item["comparison_limits"] = row["constraints"]
    if "metrics" not in item and (metrics or row.get("raw_metrics") is not None):
        item["measures"] = str(metrics or row.get("raw_metrics"))[:200]
    if row.get("review_concerns"):
        item["review_concerns"] = str(row["review_concerns"])[:180]
    if row.get("notes"):
        item["notes"] = str(row["notes"])[:140]
    return item
