// Command Center tab: running dashboard, Welcome-Back Delta briefing, run health, triggers, Direct the Planner, and start/resume panel.
// ── overview: running dashboard ──
const whoIs = (label) => {
  if (!label || label === "planner") return refactorNow() ? "The lead architect" : "The planner";
  if (label === "reporter") return "The reporter";
  const [t, r] = label.split("-");
  if (r && /^s\d+$/i.test(r)) return `${swarmSlotName(r)} (${teamName(t)})`;
  if (r === "synth") return `Synthesizer (${teamName(t)})`;
  return `${activeRole(r)} (${teamName(t)})`;
};
const ago = (t) => { const m = Math.round(((SNAP ? SNAP.taken : Date.now() / 1000) - t) / 60); return m < 1 ? "just now" : m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`; };
const clock = (t) => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
const sigOf = (v) => JSON.stringify(v);
function setHtml(el, html) { if (el.dataset.sig !== html) { el.dataset.sig = html; el.innerHTML = html; return true; } return false; }

// ── Independent Project Brief (synthesized progress, sticking points, overruled concerns, coming next) ──
let BR = null, brSig = "", brRepo = null, brLastT = 0, brLoading = false, brPendingForce = false, brPoll = null;
let visitRepo = null, visitSince = 0;
function beginVisit(repo) {
  visitRepo = repo;
  visitSince = !SNAP && repo ? Number(store.get("lastOverview:" + repo, 0)) || 0 : 0;
}
function rememberVisit() {
  if (SEL && SEL === visitRepo && VIEW === "overview" && !document.hidden && !SNAP)
    store.set("lastOverview:" + SEL, Date.now()/1000);
}
async function loadBriefing(force = false) {
  if (!SEL) return;
  if (brLoading) { if (force) brPendingForce = true; return; }
  brLoading = true;
  brPendingForce = false;
  clearTimeout(brPoll);
  try {
    const want = SEL, seq0 = typeof modelSaveSeq !== "undefined" ? modelSaveSeq : 0;
    if (brRepo !== SEL) { brRepo = SEL; brSig = ""; brLastT = 0; force = true; }
    if (visitRepo !== SEL) beginVisit(SEL);
    const boundary = visitSince;
    const r = await get(`/api/briefing?repo=${encodeURIComponent(SEL)}${boundary ? "&since=" + boundary : ""}`);
    if (boundary !== visitSince) { brPendingForce = true; return; }
    if (want !== SEL || !r) return;
    rememberVisit();
    if (typeof modelSaveSeq !== "undefined" && modelSaveSeq !== seq0 && MODEL_CAT && MODEL_CAT.values) {
      if ("BRIEFING_MODEL" in MODEL_CAT.values) r.model_configured = MODEL_CAT.values.BRIEFING_MODEL;
      brPendingForce = true;
    }
    const bt = (r.brief && r.brief.t) || 0;
    const briefUpdated = bt && bt !== brLastT;
    if (briefUpdated) brLastT = bt;
    const sig = JSON.stringify(r);
    if (force || sig !== brSig) {
      // Keep the other panels, selections and model picker in place during a status-only refresh.
      const onlyStatus = BR && sig !== brSig && JSON.stringify({...BR, status: r.status, status_busy: r.status_busy}) === sig;
      brSig = sig; BR = r;
      if (!onlyStatus || !updateStatusPanel()) renderBriefing();
    }
    if (briefUpdated) ensureGlossary(SEL, true);
    if ((r.busy || r.status_busy) && VIEW === "overview") brPoll = setTimeout(() => loadBriefing(false), 1500);
  } catch (e) {} finally {
    brLoading = false;
    if (brPendingForce && SEL && VIEW === "overview") { brPendingForce = false; loadBriefing(true); }
  }
}
function resetBriefing() {
  clearTimeout(brPoll); BR = null; brSig = ""; brRepo = null; brLastT = 0;
  const st = $("#status-slot"); if (st) st.innerHTML = "";
  const el = $("#briefing-slot"); if (el) el.innerHTML = "";
}
function briefSections(text) {   // the lead (before any heading), then each "### Heading" with its body, in order
  const s = String(text || "").trim();
  const heads = [], re = /(^|\n)#{2,3}[ \t]+([^\n]+)(?:\n|$)/g;
  let m;
  while ((m = re.exec(s))) heads.push({title: m[2].trim(), start: m.index + m[1].length, body: m.index + m[0].length});
  return {
    lead: (heads.length ? s.slice(0, heads[0].start) : s).trim(),
    secs: heads.map((h, i) => ({title: h.title, body: s.slice(h.body, i + 1 < heads.length ? heads[i + 1].start : s.length).trim()})),
  };
}
function briefKind(title) {
  const t = title.toLowerCase();
  return /big picture/.test(t) ? "big" : /recent (progress|discoveries|changes)/.test(t) ? "done"
    : /sticking/.test(t) ? "stuck" : /coming next|next steps|what.s next/.test(t) ? "next" : "other";
}
function bigPicCols(bp, ctx) {   // [{label, html}] from the brief's "**Label:** text" paragraphs, or null if they aren't
  const cols = [];
  for (const para of String(bp || "").split(/\n\s*\n/).map(x => x.trim()).filter(Boolean)) {
    const m = /^\*\*([^*:]+):?\*\*:?\s*([\s\S]*)$/.exec(para);
    if (!m) return null;
    if (/^(current subgoal|subgoal progress|current work)\b/i.test(m[1])) continue;   // older briefs put the teams' work here
    cols.push({label: m[1].trim(), html: md(m[2])});
  }
  if (cols.length && !cols.some(c => /^(scientific )?goal$/i.test(c.label)) && ctx.question)
    cols.unshift({label: "Scientific goal", html: md(/[.!?…]$/.test(ctx.question) ? ctx.question : ctx.question + ".")});
  return cols.length ? cols : null;
}
function contextCols(ctx) {   // the Big picture from the record, until the brief's model writes it
  if (!ctx) return [];
  if (ctx.open_ended) return [{label: "Goal", html: md(ctx.question || "")},
    {label: "Current focus", html: md(ctx.focus || ctx.milestones?.[0]?.title || "Planning the first test.")}];
  const msLink = (id) => `<button class="link" data-xms="${esc(id)}">${esc(id)}</button>`;
  const end = (t) => /[.!?…]$/.test(t) ? t : t + ".";
  const done = ctx.done || [];
  const cols = [];
  if (ctx.question) cols.push({label: "Scientific goal", html: `<p>${mdInline(end(ctx.question))}</p>`});
  (ctx.milestones || []).forEach((m) => {
    const where = m.n && ctx.total ? ` It's milestone ${m.n} of ${ctx.total}${done.length ? ` (${done.map(msLink).join(", ")} ${done.length === 1 ? "is" : "are"} done)` : ""}.` : "";
    cols.push({label: "Current milestone", html: `<p>${msLink(m.id)}${m.title ? " " + esc(m.title) : ""}${m.objective ? ": " + mdInline(end(m.objective)) : "."}${where}</p>`});
  });
  return cols;
}
function briefSecHtml(kind, title, inner, extra = "") {
  return `<div class="br-sec br-${kind}${extra}"><h4 class="br-h">${esc(title)}</h4>${inner}</div>`;
}
function bigPicHtml(cols, note = "") {
  if (!cols.length) return "";
  const inner = `<div class="br-cols">${cols.map(c => `<div class="br-col"><div class="br-k">${esc(c.label)}</div><div class="prose br-md">${c.html}</div></div>`).join("")}</div>`;
  return briefSecHtml("big", "Big picture", inner + note);
}
function statusPanelHtml(lead) {
  const s = BR.status || {}, t = s.t || (lead && BR.brief?.t);
  const when = t ? new Date(t * 1000) : null;
  const stamp = when ? `<time title="${esc(when.toLocaleString())}">${esc(when.toDateString() === new Date().toDateString() ? clock(t) : when.toLocaleDateString())}</time>` : "";
  const action = SNAP ? "" : BR.status_busy ? `<span role="status">Updating…</span>`
    : `<button type="button" data-status-refresh title="Refresh current status" aria-label="Refresh current status"${BR.busy || !BR.model_ok ? " disabled" : ""}>↻</button>`;
  const text = s.text || lead;
  const summary = text ? `<div class="prose br-md br-lead">${md(text)}</div>`
    : `<p class="br-dig">${esc(teamText(BR.latest_digest || "No status yet."))}</p>`;
  return `<section class="br-now" aria-labelledby="status-title">
    <div class="br-now-head"><h2 class="br-title" id="status-title">Current Status</h2>${stamp}${action}</div>
    ${summary}${s.error && !SNAP ? `<div class="hint br-err">${esc(s.error)}</div>` : ""}</section>`;
}
function updateStatusPanel() {
  const slot = $("#status-slot"), panel = slot?.querySelector(".br-now");
  if (!panel) return false;
  panel.outerHTML = statusPanelHtml(briefSections(BR.brief?.text).lead);
  markTerms($("#status-slot .br-now"));
  return true;
}
function renderBriefing() {
  const slot = $("#briefing-slot"), statusSlot = $("#status-slot");
  if (!slot) return;
  const b = BR && BR.brief;
  const hasText = !!(b && b.text);
  if (!BR || (!BR.has_activity && !hasText && !BR.busy && !BR.status?.text && !BR.status_busy)) {
    if (statusSlot) statusSlot.innerHTML = "";
    slot.innerHTML = "";
    return;
  }
  const open = store.get("briefOpen:" + SEL, true);
  const modelLbl = BR.busy ? (BR.busy_model || BR.model_effective || "model")
    : (hasText ? (b.model || BR.model_effective || "") : (BR.model_effective || ""));
  const metaBits = [];
  if (BR.busy) {
    metaBits.push(`<span class="dot working"></span><span>Updating with <strong>${esc(modelLbl)}</strong>…</span>`);
  } else if (hasText) {
    metaBits.push(`<span>${esc(modelLbl)}</span>`);
    if (b.t) metaBits.push(`<span>${esc(ago(b.t))}</span>`);
    if (b.checkpoint) metaBits.push(`<span>as of ${esc(b.checkpoint)}</span>`);

  } else {
    metaBits.push(`<span>${esc(modelLbl || "No model available")}</span>`);
    if (BR.latest_cp) metaBits.push(`<span>latest ${esc(BR.latest_cp)}</span>`);
  }
  const updates = (BR.steps || 0) + (BR.checkpoints || 0);
  const visit = !SNAP && visitSince && BR.since === visitSince && updates
    ? `<button class="link" data-visit-feed title="${BR.steps || 0} steps and ${BR.checkpoints || 0} checkpoints">${updates} ${updates === 1 ? "update" : "updates"} since last visit →</button>` : "";
  const modelSel = !SNAP && !BR.busy ? modelSelectHtml("BRIEFING_MODEL", BR.model_configured, {ariaLabel: "Project Brief model"}) : "";
  const actions = BR.busy
    ? `<button type="button" class="tool" data-brief-stop="1">Stop</button>`
    : `${modelSel}<button type="button" class="tool" data-brief-refresh="1"${BR.model_ok ? "" : " disabled"}>${hasText ? "Refresh" : "Generate brief"}</button>`
      + (hasText ? `<button type="button" class="tool" data-ask="briefing" data-askid="briefing">Ask Advisor</button>` : "");
  const errNote = (b && (b.last_error || b.error)) ? `<div class="hint br-err">Last update issue: ${esc(b.last_error || b.error)}</div>` : "";
  const ctx = BR.context || {};
  const {lead, secs} = briefSections(b?.text);
  let bodyHtml;
  if (hasText) {
    const tiles = [];
    const big = secs.find(x => briefKind(x.title) === "big");
    const structured = big && (ctx.open_ended ? /current focus/i : /current milestone/i).test(big.body);
    const cols = structured && bigPicCols(big.body, ctx);
    if (cols) tiles.push(bigPicHtml(cols));
    else if (structured) tiles.push(briefSecHtml("big", "Big picture", `<div class="prose br-md">${md(big.body)}</div>`));
    else tiles.push(bigPicHtml(contextCols(ctx), SNAP ? ""   // an older brief's isn't structured yet: the record's, for now
      : `<p class="hint">Click <strong>Refresh</strong> to have these described in plain words.</p>`));
    const rest = secs.filter(x => x !== big);
    const pair = rest.some(x => briefKind(x.title) === "done") && rest.some(x => briefKind(x.title) === "stuck");
    for (const x of rest) {
      const kind = briefKind(x.title);
      const half = pair && (kind === "done" || kind === "stuck") ? " br-half" : "";
      const steer = kind === "next" && ST?.running && !SNAP ? '<button class="link" data-brief-steer>Direct the Planner</button>' : "";
      tiles.push(briefSecHtml(kind, x.title, `<div class="prose br-md">${md(x.body)}</div>${steer}`, half));
    }
    bodyHtml = `<div class="br-grid">${tiles.join("")}</div>${errNote}`;
  } else if (BR.busy) {
    bodyHtml = `<p class="hint">Synthesizing recent progress, sticking points, overruled reviewer concerns, and next steps with <strong>${esc(modelLbl)}</strong>…</p>`;
  } else {
    bodyHtml = `<div class="br-grid">${bigPicHtml(contextCols(ctx))}</div>
      ${SNAP ? "" : `<p class="hint">No synthesized brief yet. Click <strong>Generate brief</strong> for a candid summary of recent progress, sticking points, overruled reviewer concerns, and what's coming next${BR.auto_refresh ? " (auto-refreshes after each checkpoint)" : ""}.</p>`}${errNote}`;
  }
  if (statusSlot) {
    statusSlot.innerHTML = statusPanelHtml(lead);
    markTerms(statusSlot);
  }
  slot.innerHTML = `<section class="briefing">
    <div class="br-head">
      <button type="button" class="br-toggle" id="br-toggle" aria-controls="br-body" aria-expanded="${open}">
        <span class="br-caret" aria-hidden="true">${open ? "▾" : "▸"}</span>
        <span class="br-title">Project Brief</span>
        <span class="br-meta">${metaBits.join('<span class="br-sep">·</span>')}</span>
      </button>
      <span class="br-acts">${visit}${actions}</span>
    </div>
    <div class="br-body" id="br-body"${open ? "" : " hidden"}>${bodyHtml}</div></section>`;
  const steer = slot.querySelector("[data-brief-steer]");
  if (steer) steer.onclick = () => fillPlannerComposer("About the next steps in the Project Brief, ");
  const jump = slot.querySelector("[data-visit-feed]");
  if (jump) jump.onclick = async () => {
    const repo = SEL;
    for (const id of ["#f-team","#f-ms","#f-kind"]) $(id).value = "";
    fdSeen = visitSince;
    fdLimit = Math.min(500, Math.max(fdLimit, updates + 20));
    await loadFeed(true);
    if (repo === SEL) $("#feedsec").scrollIntoView({block:"start"});
  };
  const tog = $("#br-toggle"), body = $("#br-body");
  if (tog && body) {
    if (open) body.dataset.termsMarked = "1";
    tog.onclick = () => {
      const nowOpen = body.hidden;
      body.hidden = !nowOpen;
      tog.setAttribute("aria-expanded", String(nowOpen));
      const caret = tog.querySelector(".br-caret");
      if (caret) caret.textContent = nowOpen ? "▾" : "▸";
      store.set("briefOpen:" + SEL, nowOpen);
      if (nowOpen && !body.dataset.termsMarked) { body.dataset.termsMarked = "1"; markTerms(body); }
    };
  }
  markTerms(slot);
}

// ── Run Health & Storage warnings (hidden unless there is a problem) ──
function renderHealth(s, extraDiskAlerts = null) {
  const bar = $("#health-bar"); if (!bar) return;
  const h = s && s.health;
  const items = [];
  const progress = $("#exploration-progress"), stats = h && h.exploration;
  if (progress) {
    progress.hidden = !stats;
    if (stats) {
      progress.textContent = `Exploration · ${stats.measurement} of the last ${plural(stats.total, "step")} tested a question`
        + (stats.reviews == null ? "" : ` · ${Math.round(stats.reviews / 6) / 10} min per review round`);
      progress.title = `${stats.measurement} measurements, ${stats.launch} launches, ${stats.preparation} preparation, ${stats.blocked} blocked, ${stats.unclassified} unclassified. Review time counts parallel reviews once.`;
    }
  }
  const tStrip = $("#telemetry-strip"), tel = s && s.telemetry;
  if (tStrip) {
    const showTel = !!(tel && (tel.has_intervals || tel.steps_total > 0));
    tStrip.hidden = !showTel;
    if (showTel) {
      const fmtDur = (sec) => {
        if (sec == null) return "";
        if (sec < 60) return `${Math.round(sec)}s`;
        const m = Math.round(sec / 60);
        return m >= 60 ? `${Math.floor(m / 60)}h ${m % 60}m` : `${m}m`;
      };
      const parts = [];
      if (tel.has_intervals && tel.wall_sec != null) {
        const ph = tel.phases || {};
        const bk = [["coding", "coding"], ["review", "review"], ["checkpoint", "cp"]]
          .filter(([k]) => (ph[k] || 0) > 0).map(([k, lbl]) => `${lbl} ${fmtDur(ph[k])}`).join(" · ");
        parts.push(`Wall ${fmtDur(tel.wall_sec)} · Agent ${fmtDur(tel.agent_sec)}` + (bk ? ` (${bk})` : ""));
        if ((ph.wait || 0) >= 60) parts.push(`wait ${fmtDur(ph.wait)}`);
      }
      if (tel.steps_total > 0) {
        const okTxt = tel.dual_ok_rate != null ? ` (${Math.round(tel.dual_ok_rate * 100)}% dual-OK)` : "";
        parts.push(`${plural(tel.steps_total, "step")}${okTxt}`);
      }
      tStrip.textContent = parts.join(" · ");
      tStrip.title = tel.has_intervals
        ? "Elapsed wall time merges overlapping parallel teams; cumulative agent time sums active coding, review, and checkpoint intervals."
        : "Step counts from this run (phase intervals are recorded going forward).";
    }
  }
  if (h) {
    for (const [tid, count] of Object.entries(h.preparing || {})) {
      items.push(`<span class="hpill warn" title="The team has been asked to prioritize a real test. No action needed.">${esc(teamName(tid))} · ${esc(count)} preparation steps without a measurement</span>`);
    }
    if (h.single_reviewed > 0) {
      items.push(`<span class="hpill bad" title="Steps that proceeded without both bug and science reviewers signing off">${h.single_reviewed} single-reviewed step${h.single_reviewed === 1 ? "" : "s"} (${h.dual_reviewed}/${h.steps_total} dual-reviewed)</span>`);
    }
    if (h.deferred_checkpoint && !s.checkpoint) {
      const dc = h.deferred_checkpoint;
      items.push(`<span class="hpill warn" title="${esc(teamText(dc.reason || "Routine checkpoint waiting on peer work"))}">Routine checkpoint deferred (${dc.due_min}m${dc.stalled ? " · independent teams continuing" : ""})</span>`);
    }
    for (const w of h.checkpoint_waiters || []) {
      const kindLbl = w.kind === "error" ? "error" : w.kind === "question" ? "needs answer" : w.kind === "terminal" ? "terminal prompt" : w.phase;
      const act = w.action ? ` — ${w.action}` : "";
      const cls = w.kind === "error" ? "bad" : "warn";
      items.push(`<span class="hpill ${cls}"${w.action ? ` title="${esc(w.action)}"` : ""}>Checkpoint waiting on <strong>${esc(teamName(w.team))}</strong> (${esc(kindLbl)}${w.step ? ` step ${w.step}` : ""}, ${w.min}m${esc(act)})</span>`);
    }
    for (const lt of h.long_turns || []) {
      items.push(`<span class="hpill warn">Long turn: <strong>${esc(whoIs(lt.agent))}</strong> (${esc(lt.activity)}, ${lt.min}m)</span>`);
    }
  }
  const dAlerts = (h && h.disk_alerts) || extraDiskAlerts || [];
  for (const a of dAlerts) {
    items.push(`<button type="button" class="hpill hpill-btn ${a.level === "bad" ? "bad" : "warn"}" data-open-storage="1" title="${esc(a.detail || "")}">${esc(a.title)} · Inspect</button>`);
  }
  bar.hidden = !items.length;
  setHtml(bar, items.join(""));
}

// ── Active Scheduled Triggers & Watchpoints pill bar ──
const TRIG_ICON = {pause: "⏸", stop: "🛑", checkpoint: "↻", notify: "🔔"};
const TRIG_VERB = {pause: "Pause", stop: "Stop", checkpoint: "Re-plan", notify: "Notify"};
function triggerLabel(o) {
  const verb = TRIG_VERB[o.then] || o.then || "Act";
  if (o.when) return `${verb} if: ${o.when}`;
  if (o.event === "next_checkpoint") return `${verb} after next checkpoint`;
  if (o.event === "step_done") return `${verb} after next step`;
  if (o.event === "directive_done") return `${verb} when a team finishes its assignment`;
  if (o.event === "milestone_done") return `${verb} when ${o.milestone || "milestone"} is done`;
  return (o.text || "").replace(" → ", ", then ");
}
function renderTriggers(s) {
  const bar = $("#triggers-bar"); if (!bar) return;
  const active = (s.orders_view && s.orders_view.active) || [];
  bar.hidden = !active.length;
  if (!active.length) { setHtml(bar, ""); return; }
  const html = `<span class="trig-lbl">Scheduled</span>` + active.map(o => `<span class="trig-pill trig-${esc(o.then || "notify")}" data-oid="${esc(o.id)}">
    <span class="trig-ic" aria-hidden="true">${TRIG_ICON[o.then] || "•"}</span>
    <span class="trig-txt">${esc(triggerLabel(o))}</span>
    <button type="button" class="trig-x" data-cancel="${esc(o.id)}" title="Cancel trigger" aria-label="Cancel trigger">×</button>
  </span>`).join("");
  setHtml(bar, html);
}

function queuedHtml(items, forPlanner = false) {
  if (!items.length) return "";
  return `<div class="team-queued">${items.map(x => {
    const role = forPlanner ? "planner" : (x.agent.split("-").slice(1).join("-") || x.agent);
    return `<span class="qchip-tell"><span class="qt-lbl">Next ${esc(activeRole(role))}:</span> ${esc(x.text)}<button type="button" class="trig-x" data-untell="${esc(x.agent)}" data-n="${x.n}" title="Withdraw queued message" aria-label="Withdraw queued message">×</button></span>`;
  }).join("")}</div>`;
}

function refactorJob({baseline, label, t, p}) {
  const suite = baseline ? "Baseline suite" : label === "integrated tests" ? "Integrated tests" : p.suite === "full" ? "Full suite" : p.suite;
  const title = suite || "Waiting for " + label;
  const pct = Number.isInteger(p.percent) ? ` · ${p.percent}%` : "";
  const age = p.age_sec ?? t.wait_log?.age_sec;
  // a test log that only shows progress isn't worth opening; show it once it has a failure or an error
  const log = p.suite && !p.log_useful ? "" : p.path || t.wait_log?.path;
  const elapsed = fmtProgElapsed(t.wait?.since);
  const details = [teamName(t.id), t.step && "Step " + t.step, elapsed && elapsed + " elapsed",
    age != null && ("Log updated " + (age < 60 ? "just now" : ago(Date.now() / 1000 - age) + " ago"))].filter(Boolean);
  const report = p.link_report;
  const failures = (p.failures || []).filter(name => !report || !name.startsWith("links (exit "));
  const links = report ? `<div class="note">${baseline ? "The baseline check" : "The link checker"} found ${esc(report.broken)} broken documentation link${report.broken === 1 ? "" : "s"}${baseline ? " before edits" : ""}.
    <button class="link" data-cp-report="${esc(report.path)}">View report</button></div>` : "";
  const runner = t.wait_log?.path;
  const issues = failures.length ? `<div class="note">${baseline ? "Baseline checks" : "Checks"} with issues · ${esc(failures.join(", "))}
    ${runner && runner !== log ? ` · <button class="link" data-cp-report="${esc(runner)}">View check log</button>` : ""}</div>` : "";
  const failed = p.failed_so_far ? ` · <span class="job-fails">${p.failed_so_far} failed so far</span>` : "";
  return `<div class="job-top"><span><strong>${esc(title + pct)}</strong>${failed}
    ${log ? ` · <button class="link" data-cp-report="${esc(log)}" title="${esc(log)}">View log</button>` : ""}</span>
    <span class="hint">${esc(details.join(" · "))}</span></div>
    ${links}${issues}`;
}

// A check's exit code describes that check. Only the loop knows whether it needs the user.
function refactorNotice(s, wait) {
  const c = s.cleanup.now;
  if (s.starting || s.stopping || s.phase === "done") return "";
  if (c.error) {
    const reason = c.baseline_report
      ? `Sloop could not run a usable baseline. <button class="link" data-cp-report="${esc(c.baseline_report)}">View inspection report</button>`
      : esc(c.error);
    const acceptBtn = c.baseline_report
      ? `<div class="row" style="margin-top:8px"><button type="button" class="quiet" data-refactor-accept-baseline="1">Continue with recorded baseline anyway</button></div>`
      : "";
    return `<div class="note bad"><strong>Refactor paused.</strong> ${reason}</div>
      <div>${c.baseline_report ? "Check the missing or failing tests, then choose <strong>Resume</strong> to retry this stage." : "Resolve the issue, then choose <strong>Resume</strong> to retry this stage."}</div>${acceptBtn}`;
  }
  if (s.review_errors?.length) return '<div class="note bad">A review needs attention. Check the output in <strong>Requests</strong> below and retry the review.</div>';
  if (s.teams?.some(t => t.error)) return '<div class="note bad">A team stopped. Follow the steps in <strong>Requests</strong> below before resuming.</div>';
  if (s.pending?.length || s.blocked?.length) return '<div class="note">An agent needs your input. Respond in <strong>Requests</strong> below.</div>';
  if (s.health?.disk_alerts?.some(a => a.code === "low_disk_critical"))
    return `<div class="note bad">Disk space is critically low. Free up space${s.paused ? ", then choose <strong>Resume</strong>" : " to avoid a pause"}.</div>`;
  if (s.paused) return '<div class="note">Refactor paused. Choose <strong>Resume</strong> when you’re ready to continue.</div>';
  const knownWarn = c.baseline_accepted && c.stage !== "complete"
    ? `<div class="note">Baseline recorded with pre-existing failures${c.baseline_report ? ` · <button class="link" data-cp-report="${esc(c.baseline_report)}">View report</button>` : ""} — validation will enforce zero new failures.</div>`
    : "";
  return knownWarn + (wait ? '<div class="job-status"><strong>No action needed now.</strong> Sloop is monitoring the job and will review the results when it finishes.</div>' : "");
}

function refactorActiveWorkers(s) {
  const c = s.cleanup?.now || {};
  const parts = [];
  const [pa, pm] = s.planner || [];
  if (pa && pa !== "idle") {
    const pRole = c.stage === "complete" ? "Planner" : "Lead architect";
    parts.push(`${pRole} working${pm ? ` (${pm}m)` : ""}`);
  }
  const teams = s.teams || [];
  const workingTeams = [];
  for (const t of teams) {
    const entries = Object.entries(t.agents || {}).filter(([, v]) => v && v[0] && v[0] !== "idle");
    if (!entries.length) continue;
    const revOnly = entries.every(([r]) => r !== "coder");
    const mins = Math.max(...entries.map(([, v]) => Number(v[1]) || 0));
    const verb = revOnly ? "reviewing" : c.stage === "validate" ? "testing" : "working";
    workingTeams.push(`${teamName(t.id)} ${verb}${mins ? ` (${mins}m)` : ""}`);
  }
  if (c.stage === "inspect" && teams.length > 1 && workingTeams.length && workingTeams.length < teams.length) {
    const done = teams.length - workingTeams.length;
    parts.push(`${done} of ${teams.length} teams done`);
  }
  parts.push(...workingTeams);
  return parts.join(" · ");
}

function refactorBanner(s) {
  const c = s.cleanup.now, wait = refactorWait(s);
  const {index, fraction, detail} = refactorStage(c, s.checkpoint?.stage);
  const n = refactorStages.length;
  const stage = `Stage ${Math.min(index + 1, n)} of ${n}`;
  const description = [stage, refactorStages[index], fraction ? detail : ""].filter(Boolean).join(" · ");
  const held = !!(c.error || s.paused || s.starting || s.stopping || s.phase === "done"
    || s.pending?.length || s.blocked?.length || s.review_errors?.length || s.teams?.some(t => t.error));
  const active = !held;
  const bars = refactorStages.map((name, i) => {
    const cls = i < index ? "done" : i === index ? (active ? "current active" : "current") : "";
    return `<span class="${cls}">${name}</span>`;
  }).join("");
  const live = active && !wait?.baseline ? refactorActiveWorkers(s) : "";
  const statusRow = !wait?.baseline && !c.error && !s.paused
    ? `<div class="refactor-live"><span class="refactor-live-l">${active ? `<span class="dot working rf-pulse" aria-hidden="true"></span>` : ""}<span>${esc(detail)}${active ? "…" : ""}</span></span>${live ? `<span class="hint">${esc(live)}</span>` : ""}</div>`
    : "";
  const canCancel = !SNAP && c.stage !== "publish" && c.stage !== "complete" && !c.cancel_requested;
  const cancelAct = c.cancel_requested
    ? `<span class="hint">Cancelling…</span>`
    : canCancel ? `<button type="button" class="quiet" data-cleanup-cancel="refactor">Cancel refactor</button>` : "";
  return `<div class="banner refactor">
    <div class="job-top"><strong>Refactor progress</strong><span class="row" style="margin:0;gap:10px"><span class="hint">${stage}</span>${cancelAct}</span></div>
    <div class="refactor-bar" role="progressbar" aria-label="Refactor progress" aria-valuemin="0"
      aria-valuemax="${n}" aria-valuenow="${index + fraction}" aria-valuetext="${esc(description)}"
      style="--merged:${fraction * 100}%">${bars}</div>
    ${statusRow}
    ${wait ? refactorJob(wait) : ""}
    ${refactorNotice(s, wait)}</div>`;
}

function cleanupBanner(s) {
  const c = s.cleanup?.now;
  if (!c) return "";
  const tid = c.team || "t1";
  const t = (s.teams || []).find(x => x.id === tid);
  const tname = teamName(tid);
  const sizeLbl = c.size === "thorough" ? "Thorough cleanup" : "Light cleanup";
  const othersLbl = c.others === "keep" ? "other teams working" : "other teams paused";
  const queued = c.status !== "running";
  const cancelling = !!c.cancelled;
  const total = Math.max(1, Number(c.steps || (c.size === "thorough" ? 4 : 2)));
  const done = queued ? 0 : Math.min(total, Number(t?.steps_since_cp || 0));
  const held = !!(s.paused || s.starting || s.stopping || s.phase === "done" || s.pending?.length || s.blocked?.length || s.review_errors?.length || t?.error);
  const active = !held;
  const segments = queued
    ? ["Queued", `${total} cleanup steps`, "Wrap up"]
    : [...Array.from({length: total}, (_, i) => `Step ${i + 1}`), "Wrap up"];
  const curIdx = queued ? 0 : (cancelling || done >= total ? segments.length - 1 : done);
  const bars = segments.map((name, i) => {
    const cls = i < curIdx ? "done" : i === curIdx ? (active ? "current active" : "current") : "";
    return `<span class="${cls}">${esc(name)}</span>`;
  }).join("");
  const rightLbl = queued
    ? "Queued"
    : cancelling ? "Cancelling" : done >= total ? "Wrapping up" : `Step ${Math.min(done + 1, total)} of ${total}`;
  const cancelAct = cancelling
    ? `<span class="hint">Cancelling…</span>`
    : SNAP ? "" : `<button type="button" class="quiet" data-cleanup-cancel="${queued ? "queued" : "running"}">Cancel cleanup</button>`;
  let liveTxt = "";
  if (queued) {
    liveTxt = "Starts at the next checkpoint after active steps finish";
  } else if (cancelling) {
    liveTxt = `${tname} is wrapping up its current step before ending the cleanup`;
  } else if (done >= total) {
    const [pa, pm] = s.planner || [];
    const cpStage = s.checkpoint?.stage || "";
    if (pa && pa !== "idle") liveTxt = `Planner restoring research assignments${pm ? ` (${pm}m)` : ""}`;
    else if (cpStage === "reviews") liveTxt = "Running post-cleanup checkpoint reviews";
    else if (cpStage === "apply") liveTxt = "Applying restored research plan";
    else liveTxt = "Wrapping up cleanup and restoring research assignments";
  } else if (t) {
    const busy = Object.entries(t.agents || {}).filter(([, v]) => v && v[0] && v[0] !== "idle");
    const mins = busy.length ? Math.max(...busy.map(([, v]) => Number(v[1]) || 0)) : 0;
    const phase = phaseText[t.phase] || t.phase || "working";
    liveTxt = `${tname} ${phase}${t.step ? ` (step ${t.step}${mins ? ` · ${mins}m` : ""})` : (mins ? ` (${mins}m)` : "")}`;
  } else {
    liveTxt = `${tname} cleaning up`;
  }
  const notice = s.paused
    ? `<div class="note">Cleanup paused. Choose <strong>Resume</strong> when you’re ready to continue.</div>`
    : (s.pending?.length || s.blocked?.length)
    ? `<div class="note">An agent needs your input. Respond in <strong>Requests</strong> below.</div>`
    : "";
  return `<div class="banner refactor cleanup-banner">
    <div class="job-top"><span><strong>${esc(sizeLbl)}</strong> <span class="hint">· ${esc(othersLbl)}</span></span><span class="row" style="margin:0;gap:10px"><span class="hint">${esc(rightLbl)}</span>${cancelAct}</span></div>
    <div class="refactor-bar" role="progressbar" aria-label="Code cleanup progress" aria-valuemin="0"
      aria-valuemax="${segments.length}" aria-valuenow="${curIdx}" style="--merged:0%">${bars}</div>
    <div class="refactor-live"><span class="refactor-live-l">${active ? `<span class="dot working rf-pulse" aria-hidden="true"></span>` : ""}<span>${esc(liveTxt)}${active ? "…" : ""}</span></span></div>
    ${notice}</div>`;
}

function teamActivity(t) {
  const activity = {scout:"Scout", test:"Test", build:"Build"}[t.directive_kind];
  const mode = {exploration:"dev", confirmation:"confirm"}[t.mode] || t.mode;
  return activity ? `${activity} · ${mode}` : t.mode;
}
function renderDash(s) {
  renderRequests(s);
  renderHealth(s);
  renderTriggers(s);
  const queued = s.queued || [];
  const [pa, pm] = s.planner;
  const cleanup = s.cleanup?.now;
  const plannerAct = agentActivity(pa);
  const plannerWait = plannerAct !== pa;
  $("#planner").innerHTML = `<button type="button" class="ag-row" data-term="planner" title="Open Planner in Agents"><span class="dot ${plannerAct === "idle" ? "" : /held|waiting|blocked|failed/.test(plannerAct) ? "waiting" : "working"}"></span><strong>${activeRole("planner")}</strong>
    <span class="act">${plannerWait || pa === "idle" ? esc(plannerAct) : esc(pa) + ", " + pm + " min"}</span></button>`;
  setHtml($("#planner-queued"), queuedHtml(queued.filter(x => x.agent === "planner"), true));
  const swarmStageLabel = {
    brainstorm: "Proposing ideas independently",
    charter: "Choosing distinct approaches",
    explore: "Exploring in parallel",
    review: "Comparative review",
    decide: "Choosing winner",
    synthesize: "Synthesizing top 2",
    synth_review: "Reviewing synthesis",
  };
  $("#teams").innerHTML = externalJobNotes(s.detached_jobs) + s.teams.map(t => {
    const sw = t.swarm;
    const agents = Object.entries(t.agents).filter(([r]) => !(sw && r === "coder")).map(([r, [act, min]]) => {
      const activity = agentActivity(act, t.id);
      const cls = activity === "idle" ? "" : /failed/.test(activity) ? "bad" : /held|waiting|blocked/.test(activity) ? "waiting" : "working";
      const label = `${t.id}-${r}`;
      return `<li><button type="button" class="ag-row" data-term="${label}" title="Open in Agents"><span class="dot ${cls}"></span><span class="role">${activeRole(r)}</span>
        <span class="act">${activity !== act || act === "idle" ? esc(activity) : esc(act) + ", " + min + " min"}</span></button></li>`;
    }).join("");
    let swarmBlock = "";
    if (sw) {
      const stgTxt = swarmStageLabel[sw.stage] || sw.stage || "";
      const expRows = (sw.explorers || []).map(e => {
        const cls = e.status === "ready" ? "good" : (e.status === "error" || e.status === "abandoned") ? "bad"
          : (e.heavy === "waiting" || /waiting|held|blocked/.test(e.activity || "")) ? "waiting"
          : (e.status === "running" || (e.activity && e.activity !== "idle")) ? "working" : "";
        const heavyCue = e.heavy === "waiting" ? "waiting for heavy local slot" : e.heavy === "running" ? "heavy local run" : "";
        const actBits = [
          e.model || kindName[e.kind] || e.kind || "",
          heavyCue || (e.status === "ready" ? `ready${e.commits ? ` · ${e.commits} commit${e.commits === 1 ? "" : "s"}` : ""}`
            : e.status === "abandoned" ? "abandoned"
            : e.status === "error" ? "error"
            : e.wait ? "background job running"
            : (e.activity && e.activity !== "idle" ? `${e.activity}, ${e.min} min` : e.status || "pending")),
        ].filter(Boolean);
        return `<li><button type="button" class="ag-row swarm-row" data-term="${esc(e.label)}" title="Open ${esc(swarmSlotName(e.slot))} in Agents"><span class="dot ${cls}"></span><span class="role">${esc(swarmSlotName(e.slot))}</span><span class="sw-app">${esc(e.approach || "")}</span>
          <span class="act">${esc(actBits.join(" · "))}</span></button></li>`;
      }).join("");
      let synthRow = "";
      if (sw.synthesizer) {
        const sy = sw.synthesizer;
        const cls = sy.status === "ready" ? "good" : sy.status === "error" ? "bad" : sy.heavy === "waiting" ? "waiting" : "working";
        const fromTxt = (sy.from_slots || []).map(swarmSlotName).join(" + ");
        const actBits = [sy.model || kindName[sy.kind] || "", sy.heavy === "waiting" ? "waiting for heavy local slot" : (sy.activity || sy.status)].filter(Boolean);
        synthRow = `<li><button type="button" class="ag-row swarm-row" data-term="${esc(sy.label)}" title="Open Synthesizer in Agents"><span class="dot ${cls}"></span><span class="role">Synthesizer</span><span class="sw-app">${esc(fromTxt)}</span>
          <span class="act">${esc(actBits.join(" · "))}</span></button></li>`;
      }
      swarmBlock = `<div class="swarm-box"><div class="swarm-head"><strong>Swarm · Round ${esc(sw.round)} of ${esc(sw.max_rounds)}</strong><span class="hint">${esc(stgTxt)}</span></div>
        ${(expRows || synthRow) ? `<ul class="agents swarm-agents">${expRows}${synthRow}</ul>` : ""}</div>`;
    } else if (t.pending_swarm || s.swarm_auth?.team === t.id) {
      const grant = t.pending_swarm || s.swarm_auth;
      swarmBlock = `<div class="note">Swarm ${t.pending_swarm ? "queued" : "approved"} · ${esc(grant.goal)}
        <button class="small" data-cancel-swarm="${esc(t.id)}">Cancel swarm</button></div>`;
    }
    const teamWait = refactorWait(s, t.id);
    let waitNote = "";
    if (t.wait) {
      const wl = t.wait_log;
      const open = $(`#teams .team[data-team="${CSS.escape(t.id)}"] .wlog`)?.open;
      const tailBox = wl && wl.tail ? `<details class="wlog"${open ? " open" : ""}><summary>Job log: <code>${esc(wl.path)}</code> <span class="hint">(updated ${wl.age_sec < 60 ? wl.age_sec + "s" : Math.round(wl.age_sec / 60) + "m"} ago)</span></summary><pre class="wlog-pre">${esc(wl.tail)}</pre></details>` : "";
      waitNote = teamWait
        ? `<details class="wlog job-details"${open ? " open" : ""}><summary>Background job details</summary>
          Waiting for <code>${esc(t.wait.target)}</code>
          ${wl?.tail ? `<div>Runner log <code>${esc(wl.path)}</code></div><pre class="wlog-pre">${esc(wl.tail)}</pre>` : ""}</details>`
        : `<div class="note">Waiting on background job (<code>${esc(t.wait.target || "")}</code>). ${cleanup?.mode === "refactor" ? "" : `<button class="quiet" data-wake="${t.id}">Stop waiting</button>`}${tailBox}</div>`;
    }
    const tQueued = queuedHtml(queued.filter(x => x.agent.startsWith(t.id + "-")));
    const notes = (t.assessments || []).map(x => `<div class="note">${esc(teamText(x))}</div>`).join("") + (t.error ? `<div class="note bad">Stopped by an error: ${esc(teamText(t.error))}. Check its agents' terminals, then press Resume.</div>` : "") + waitNote;
    const job = cleanup?.waves?.[cleanup.wave]?.[t.id];
    if (refactorNow() && job) swarmBlock += `<div class="note">${esc(job.task)}<br><code>${esc(job.paths.join(", "))}</code></div>`;
    const stepRight = teamWait ? (t.step ? "step " + t.step : "") : refactorNow() ? (cleanup.pending?.includes(t.id) ? "assigned" : "") : sw
      ? `swarm round ${sw.round}/${sw.max_rounds}`
      : `${t.step ? "step " + t.step + ", " : ""}${t.parked ? "holding" : phaseText[t.phase] || t.phase}`;
    return `<div class="team" data-team="${esc(t.id)}"><div class="thead"><strong>${esc(teamName(t.id))}</strong><span class="ws" title="${esc(t.workstream || "")}">${esc(teamText(t.plain || t.workstream || "no workstream yet"))}</span>
      <span class="tstep">${!cleanup && t.mode ? esc(teamActivity(t)) + " · " : ""}${esc(stepRight)}</span></div>
      ${swarmBlock}<ul class="agents">${agents}</ul>${tQueued}${notes}</div>`;
  }).join("") || `<div class="team">No teams yet; the planner sets them up at the first checkpoint.</div>`;
  renderCheckpoints(s);
  renderHypothesesSummary(s);
  renderInstructions(s);
  firstLoad = false;
}
const cpOpen = new Set();
let cpSig = "", cpRepo = null;
const CP_ASSESS = {
  ON_TRACK: ["on track", "ok"],
  DRIFTING: ["drifting", "warn"],
  STUCK: ["stuck", "bad"],
  OFF_TRACK: ["off track", "bad"],
  NEEDS_HUMAN: ["asked you", "warn"],
  UNAVAILABLE: ["unavailable", "bad"],
  SKIPPED: ["skipped", "bad"],
};
function cpWhen(t) {
  if (!t) return "";
  const d = new Date(t * 1000), now = new Date();
  if (d.toDateString() === now.toDateString()) return clock(t);
  return d.toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});
}
function externalJobNotes(jobs) {
  return (jobs || []).map(j => `<div class="note">External job from ${esc(teamName(j.team))} · ${esc(j.wait?.directive || j.directive)}.
    Sloop stopped monitoring it. It may still be running. Check <code>${esc(j.wait?.target)}</code>.</div>`).join("");
}
function renderHypothesesSummary(s) {
  const sec = $("#hyp-sec"); if (!sec) return;
  const h = s && s.record && s.record.hypotheses;
  if (!h || !h.total) { sec.hidden = true; return; }
  sec.hidden = false;
  const closed = (h.counts?.falsified || 0) + (h.counts?.inconclusive || 0) + (h.counts?.abandoned || 0);
  const meta = [`${h.active_count ?? (h.active || []).length} active`, closed ? `${closed} closed` : "",
    h.historical ? `${h.historical} historical` : ""].filter(Boolean).join(" · ");
  const change = h.latest;
  const latest = change ? `<p><strong>${esc(change.id)} · ${esc(change.status)}</strong> ${esc(change.why)}
    <button class="link" data-xhyp="${esc(change.id)}" data-revision="${esc(change.eid || "")}">See the comparison</button></p>` : "";
  const items = (h.active || []).map(x => `<li><button type="button" class="link" data-xhyp="${esc(x.id)}"><code>${esc(x.id)}</code></button> <span class="pill hyp-${esc(x.status)}">${esc(x.status)}</span> <span class="hyp-mini-stmt">${esc(x.statement)}</span></li>`).join("");
  const html = `<div class="sec-head"><strong>Working hypotheses</strong><span class="hint">${esc(meta)}</span><button type="button" class="quiet" data-xhyp="" style="margin-left:auto">Open ledger</button></div>`
    + latest + (items ? `<ul class="hyp-mini-list">${items}</ul>` : `<p class="hint">No active hypotheses. Open the ledger to see earlier work.</p>`);
  if (setHtml(sec, html)) markTerms(sec);
}
function critiqueHtml(info, file = "", compact = false) {
  if (!info || info.outcome === "skipped") return "";
  const result = {approved: "Approved", revised: "Plan revised", revised_partial: "Some objections overruled",
    overruled: "Planner kept the plan", error_skipped: "Review unavailable · draft kept",
    revision_failed_kept_draft: "Revision failed · draft kept"}[info.outcome];
  if (!result) return "";
  const title = `Plan Critic · ${result}`;
  if (compact) return `<div class="hint">${title}</div>`;
  const source = [info.model, info.cross_provider === false ? "same provider as planner" : "",
    info.duration_sec != null ? `${Math.round(info.duration_sec)}s` : ""].filter(Boolean).join(" · ");
  const link = file ? `<button type="button" class="cp-rev-pill" data-cp-report="${esc(file)}">Open critique</button>` : "";
  const issues = (info.objections || []).map(o => `<li>${esc(teamText(o.concern))}
    ${o.reason ? `<div><strong>${o.decision === "overrule" ? "Overruled" : "Revised"}</strong> · ${esc(teamText(o.reason))}</div>` : ""}</li>`).join("");
  const reason = info.error || (!issues && info.summary);
  const triggers = (info.trigger_reasons || []).join(", ");
  return `<div class="cp-sec"><div class="cp-sec-h">${title}</div>
    <div class="hint">${esc(source)} ${link}</div>
    ${triggers ? `<div class="hint">Review prompted by ${esc(triggers)}</div>` : ""}
    ${reason ? `<div>${esc(teamText(reason))}</div>` : ""}${issues ? `<ol>${issues}</ol>` : ""}</div>`;
}
function renderCheckpoints(s) {
  const box = $("#cps"), cnt = $("#cps-count"), outer = $("#cps-box");
  if (!box) return;
  if (cpRepo !== SEL) {
    cpRepo = SEL;
    cpSig = "";
    if (outer) outer.open = !!store.get("cpsBoxOpen:" + SEL, false);
  }
  const list = s.checkpoint_list || [];
  const total = Number(s.checkpoints_total || list.length);
  if (cnt) {
    if (!list.length) cnt.textContent = "";
    else {
      const latest = list[list.length - 1];
      const lid = "c" + String(latest.id).padStart(2, "0");
      const whenTxt = cpWhen(latest.at);
      const countLbl = total > list.length ? `latest ${list.length} of ${total}` : String(total);
      cnt.textContent = `(${countLbl} · ${lid}${whenTxt ? " · " + whenTxt : ""})`;
    }
  }
  const sig = sigOf([SEL, list, total]);
  if (sig === cpSig) return;
  cpSig = sig;
  if (!list.length) {
    box.innerHTML = `<div class="hint">None yet.</div>`;
    return;
  }
  const fmtRec = (l) => typeof recordLineText === "function" ? recordLineText(l) : String(l);
  const pl = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  box.innerHTML = `<div class="cp-list-wrap">${[...list].reverse().map(c => {
    const id = "c" + String(c.id).padStart(2, "0");
    const openKey = SEL + ":" + id;
    const isOpen = cpOpen.has(openKey);
    const teams = Array.isArray(c.teams) ? c.teams : [];
    const rec = Array.isArray(c.record) ? c.record : [];
    const revs = Array.isArray(c.reviews) ? c.reviews : [];
    const exps = Array.isArray(c.experiments) ? c.experiments : [];
    const merges = Array.isArray(c.merge_notes) ? c.merge_notes : [];
    const whenTxt = cpWhen(c.at);
    const sumBits = [
      c.steps ? pl(c.steps, "step") : "",
      exps.length ? pl(exps.length, "experiment") : "",
      rec.length ? pl(rec.length, "record update") : "",
    ].filter(Boolean).join(" · ");
    const actBits = [
      c.steps ? pl(c.steps, "step") : "",
      c.commits ? pl(c.commits, "commit") : "",
      c.swarms ? pl(c.swarms, "swarm round") : "",
    ].filter(Boolean).join(" · ");
    const multiRevTeams = new Set(revs.map(r => r.team).filter(Boolean)).size > 1;
    const revHtml = revs.length ? `<div class="cp-sec"><div class="cp-sec-h">Reviews</div><div class="cp-revs">${revs.map(r => {
      const [vTxt, vCls] = CP_ASSESS[r.verdict] || [r.verdict ? String(r.verdict).toLowerCase() : "report", ""];
      const lbl = `${multiRevTeams && r.team ? teamName(r.team) + " " : ""}${nice[r.role] || r.role}: ${vTxt}`;
      return r.file
        ? `<button type="button" class="cp-rev-pill ${vCls}" data-cp-report="${esc(r.file)}" title="Open ${esc(r.file)}">${esc(lbl)}</button>`
        : `<span class="cp-rev-pill ${vCls}">${esc(lbl)}</span>`;
    }).join("")}</div></div>` : "";
    const actHtml = (actBits || exps.length) ? `<div class="cp-sec"><div class="cp-sec-h">Activity leading in</div><div class="cp-act-line">
      ${actBits ? `<span>${esc(actBits)}</span>` : ""}
      ${exps.length ? `<span class="cp-exps">${actBits ? "· " : ""}Experiments: ${exps.map(eid => `<button type="button" class="link" data-xexp="${esc(eid)}"><code>${esc(eid)}</code></button>`).join(" ")}</span>` : ""}
    </div></div>` : "";
    const teamsHtml = teams.length ? `<div class="cp-sec"><div class="cp-sec-h">Plan set at ${id}</div><ul class="cp-list">${teams.map(t => {
      const ms = t.milestone ? `<button type="button" class="link mschip" data-xms="${esc(t.milestone)}" title="${esc(t.milestone_title || "")}">${esc(t.milestone)}${t.milestone_title ? " " + esc(t.milestone_title) : ""}</button>` : "";
      const nw = t.new_directive ? `<span class="cp-tag">new directive</span>` : "";
      return `<li><span class="fteam">${esc(teamName(t.id))}</span> <span title="${esc(t.workstream || "")}">${esc(teamText(t.plain || t.workstream || "no workstream"))}</span> ${ms} ${nw}</li>`;
    }).join("")}</ul></div>` : "";
    const recHtml = skippedEdits(c) + (rec.length ? `<div class="cp-sec"><div class="cp-sec-h">Record updates (${rec.length})</div><ul class="cp-list cp-rec">${rec.map(l => `<li>${esc(fmtRec(l))}</li>`).join("")}</ul></div>` : "");
    const mergeHtml = merges.length ? `<div class="cp-sec"><div class="cp-sec-h">Merge notes</div><ul class="cp-list hint">${merges.map(n => `<li>${esc(teamText(n))}</li>`).join("")}</ul></div>` : "";
    const reportBtn = c.planner_file ? `<button type="button" class="quiet" data-cp-report="${esc(c.planner_file)}" title="Open ${esc(c.planner_file)}">Planner report</button>` : "";
    return `<details class="cp-item" data-cp="${id}"${isOpen ? " open" : ""}>
      <summary class="cp-sum">
        <span class="cp-sum-main">
          <span class="cp-sum-top">
            <strong class="cp-id">${id}</strong>
            ${c.plan === "COMPLETE" ? `<span class="spill good">Objective met</span>` : ""}
            ${c.reason ? `<span class="cp-reason">${esc(teamText(c.reason))}</span>` : ""}
            <span class="grow"></span>
            ${whenTxt ? `<span class="cp-time" title="${esc(new Date(c.at * 1000).toLocaleString())}">${esc(whenTxt)}</span>` : ""}
          </span>
          ${(c.headline || sumBits) ? `<span class="cp-sum-sub">
            ${c.headline ? `<span class="cp-head-txt">${esc(teamText(c.headline))}</span>` : ""}
            ${sumBits ? `<span class="cp-sum-meta">${esc(sumBits)}</span>` : ""}
          </span>` : ""}
        </span>
      </summary>
      <div class="cp-body">
        ${c.digest ? `<div class="prose cp-digest">${md(c.digest)}</div>` : `<p class="hint cp-empty">No planner summary was recorded for this checkpoint.</p>`}
        ${actHtml}${critiqueHtml(c.plan_critique, c.critique_file)}${revHtml}${teamsHtml}${recHtml}${mergeHtml}
        <div class="cp-acts">
          <div class="cp-acts-l">
            <button type="button" class="quiet" data-cp-feed="${esc(c.id)}">View in Feed</button>
            ${reportBtn}
            <button type="button" class="quiet" data-ask="checkpoint" data-askid="${esc(c.id)}">Ask Advisor</button>
          </div>
          ${c.tag ? `<button type="button" class="quiet cp-rb" data-rollback="${id}" title="Git tag: ${esc(c.tag)}">Roll back to here</button>` : ""}
        </div>
      </div>
    </details>`;
  }).join("")}</div>`;
  markTerms(box);
  for (const d of box.querySelectorAll("details.cp-item")) {
    d.ontoggle = () => {
      const k = SEL + ":" + d.dataset.cp;
      if (d.open) cpOpen.add(k); else cpOpen.delete(k);
    };
  }
}
async function jumpToFeedCheckpoint(cid) {
  const sel = `[data-cp-key="${CSS.escape(String(cid))}"]`;
  const flashEl = (el) => {
    el.classList.remove("flash");
    void el.offsetWidth;
    el.classList.add("flash");
    el.scrollIntoView({block: "center", behavior: "smooth"});
  };
  let el = $("#feed")?.querySelector(sel);
  if (el) { flashEl(el); return; }
  if (typeof loadFeed === "function") {
    if ($("#f-kind")) $("#f-kind").value = "";
    if ($("#f-team")) $("#f-team").value = "";
    if ($("#f-ms")) $("#f-ms").value = "";
    if (typeof fdLimit !== "undefined" && fdLimit < 200) fdLimit = 200;
    await loadFeed(true);
    el = $("#feed")?.querySelector(sel);
    if (el) { flashEl(el); return; }
  }
  toast("Checkpoint isn't in the loaded feed entries yet");
}
$("#cps-box")?.addEventListener("toggle", () => {
  const el = $("#cps-box");
  el.dataset.userSet = "1";
  if (SEL) store.set("cpsBoxOpen:" + SEL, !!el.open);
});

// ── requests: everything that needs the human, from any agent (including fail-closed review outages) ──
// Keep drafts only in this window. A restarted coordinator can reuse a question number in a new run.
const requestDrafts = new Map();
function renderRequests(s) {
  const box = $("#reqs"), want = [];
  // Fail-closed review outages appear at the very top so they are never missed
  for (const re of s.review_errors || []) {
    const whereTxt = re.scope === "refactor" ? "refactoring" : re.scope === "checkpoint" ? `checkpoint c${String(re.checkpoint ?? 0).padStart(2, "0")}` : `step ${re.step ?? "?"}`;
    const crashTag = re.fast_crash ? `<span class="spill bad">exited in ${esc(re.elapsed)}s — possible CLI/auth/quota outage</span>` : `<span class="hint">${esc(re.elapsed)}s</span>`;
    want.push(["re:" + re.id, `<div class="rhead"><mark class="bad">${esc(whoIs(re.agent))} review failed (${esc(whereTxt)})</mark><span class="qid">${esc(re.id)}</span>${crashTag}</div>
      <p>The loop paused this review instead of auto-approving it. No valid <code>${esc(re.key)}</code> marker was written to <code>${esc(re.file)}</code>.</p>
      ${re.tail ? `<details class="more" open><summary>Terminal / CLI output tail</summary><pre class="rev-tail">${esc(re.tail)}</pre></details>` : ""}
      <div class="row end rev-acts">
        ${!re.headless ? `<button class="quiet" data-term="${esc(re.agent)}">Open terminal</button>` : ""}
        <button class="primary" data-rev-retry="${esc(re.id)}">Retry review</button>
        ${!re.headless ? `<button data-rev-respawn="${esc(re.id)}">Restart agent &amp; retry</button>` : ""}
        ${re.scope === "refactor" ? "" : `<button class="danger" data-rev-skip="${esc(re.id)}">Proceed single-reviewed once</button>`}
      </div>`]);
  }
  for (const q of s.requests || []) want.push([JSON.stringify([SEL, s.run, q.id]), null, q]);
  for (const p of (s.record && s.record.proposals) || []) {
    const whyTxt = p.plain_why || p.why || "";
    const rawWhy = p.plain_why && p.why && p.plain_why.trim() !== p.why.trim()
      ? `<details class="more"><summary>Original agent wording</summary><div class="prose">${md(p.why, {verbatim: true})}</div></details>` : "";
    want.push(["p:" + p.id, `<div class="rhead"><mark>The planner proposes changing the milestones</mark><span class="qid">${esc(p.id)}</span></div>
      <div class="prose">${md(whyTxt)}</div>${rawWhy}
      <div class="row end"><span class="hint">Approved changes take effect at the next checkpoint.</span><button class="primary" data-xopen="proposal">Review it in Research Record</button></div>`]);
  }
  for (const o of (s.orders_view && s.orders_view.fired) || []) {
    const then = {pause: "The loop pauses after the current turns; press Resume in the header to go on.",
      stop: "The loop stops after the current turns.", checkpoint: "A checkpoint runs after the teams' current steps.",
      notify: "That's all it does: this is your notice."}[o.then] || "";
    want.push(["o:" + o.id, `<div class="rhead"><mark>Standing order ${esc(o.id)} fired</mark><span class="hint">${o.fired ? esc(clock(o.fired.t)) : ""}</span></div>
      <p>${esc(o.text.replace(" → ", ", then "))}</p>${o.fired && o.fired.why ? `<p class="hint">Why: ${esc(o.fired.why)}</p>` : ""}<p>${esc(then)}</p>
      <div class="row end"><button class="primary" data-ack="${esc(o.id)}">OK</button></div>`]);
  }
  const asks = new Map((s.blocked_info || []).map(i => [i.agent, i]));
  for (const b of s.blocked || []) {
    // what its terminal asks, read by the loop: a plain sentence, the question as shown, and the menu's options
    const i = asks.get(b) || {}, opts = i.options || [];
    const exact = i.question && !["trust", "update"].includes(i.kind);
    want.push(["b:" + b, `<div class="rhead"><mark>${esc(whoIs(b))} is waiting in its terminal</mark></div>
      <p>${esc(i.plain || "It may need you to approve a command or answer a prompt there. The loop waits until it's done.")}</p>
      ${exact ? `<pre class="term-q">${esc(i.question)}</pre>` : ""}
      ${opts.length ? `<div class="term-opts">${opts.map((o, n) => `<button data-tpick="${esc(b)}" data-ti="${n}" data-tsig="${esc(i.sig)}">${esc(o)}</button>`).join("")}</div>` : ""}
      ${i.screen ? `<details class="more"${opts.length ? "" : " open"}><summary>What its terminal shows</summary><pre class="rev-tail">${esc(i.screen)}</pre></details>` : ""}
      <div class="row end"><button class="${opts.length ? "quiet" : "primary"}" data-term="${esc(b)}">Open its terminal</button></div>`]);
  }
  for (const t of s.teams.filter(t => t.error))
    want.push(["e:" + t.id, `<div class="rhead"><mark>${esc(teamName(t.id))} stopped because of an error</mark></div>
      <p>${esc(teamText(t.error))}</p><p class="hint">Check its agents' terminals, then resume.</p>
      <div class="row end"><button class="primary" data-resume="1">Resume</button></div>`]);
  // least urgent last: a suggested code cleanup (Sloop's own, not an agent's)
  const cs = s.cleanup && s.cleanup.suggest;
  if (cs) {
    const ms = cs.milestones || [], n = (x) => Number(x || 0).toLocaleString();
    const msTxt = !ms.length ? "" : ms.length === 1 ? `Milestone ${ms[0]} is done, so the code behind it is settled. `
      : `Milestones ${ms.slice(0, -1).join(", ")} and ${ms[ms.length - 1]} are done, so the code behind them is settled. `;
    const since = {cleanup: "since the last cleanup", dismissed: "since you last put a cleanup off"}[cs.base_why] || "since this run started";
    want.push(["cl:" + Math.round(cs.at || 0), `<div class="rhead"><mark>Clean up the code?</mark></div>
      <p>${esc(msTxt)}The code has grown from ${n(cs.base_lines)} to ${n(cs.lines)} lines ${since}.</p>
      <p class="hint">A cleanup deletes code nothing uses, retires old versions and finished experiments, and makes the code easier to read, without changing what it computes. It takes a few hours of agent time.</p>
      <div class="row end"><button data-cleanup-later="1">Not now</button><button class="primary" data-cleanup-open="1">Choose options…</button></div>`]);
  }
  const keys = new Set(want.map(w => w[0]));
  for (const el of [...box.children]) if (!keys.has(el.dataset.key)) el.remove();
  let prev = null;
  for (const [key, html, q] of want) {
    let el = box.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (!el) { el = document.createElement("div"); el.className = "req q" + (firstLoad || seenQ.has(key) ? "" : " new"); el.dataset.key = key;
      if (q) buildQuestion(el, q); seenQ.add(key); }
    if (q) updateQuestion(el, q); else if (setHtml(el, html)) markTerms(el);
    if (el.previousElementSibling !== prev || el.parentNode !== box) box.insertBefore(el, prev ? prev.nextSibling : box.firstChild);
    prev = el;
  }
  $("#requests").hidden = !want.length;
  $("#req-count").textContent = want.length ? `${want.length} waiting` : "";
}

function buildQuestion(el, q) {
  el.classList.add("rq");
  el.innerHTML = `<div class="rhead"><mark>${esc(whoIs(q.agent))} needs you</mark><span class="qid">${esc(q.id)}</span><span class="hint since"></span>${askBtn("request", q.id)}</div>
    <div class="ctx"></div>
    <div class="opt-cards" hidden></div>
    <div class="prose qtext"></div>
    <details class="more raw-req-box" hidden><summary>Original agent wording</summary><div class="prose raw-req"></div></details>
    <details class="more rep-box"><summary>Its report so far</summary><div class="prose rep"></div></details>
    <details class="more dir-box" hidden><summary>Its directive, as the planner wrote it for the team</summary><div class="prose dir"></div></details>
    <details class="more last-box"><summary></summary><div class="prose last"></div></details>
    <div class="thread"></div>
    <textarea rows="2" placeholder="Your answer, or a question about it (or click an option above)"></textarea>
    <div class="row end"><span class="hint">A follow-up gets a reply without ending the wait. Or talk it through in its <button class="quiet" data-term="${esc(q.agent)}" style="padding:0">terminal</button>.</span>
      <button data-fu>Ask a follow-up</button><button class="primary" data-ans>Send answer</button></div>`;
  const ta = el.querySelector("textarea"), ans = el.querySelector("[data-ans]"), fu = el.querySelector("[data-fu]");
  const key = el.dataset.key;
  ta.value = requestDrafts.get(key) || "";
  ta.oninput = () => {
    if (!key) return;
    if (ta.value) requestDrafts.set(key, ta.value);
    else requestDrafts.delete(key);
  };
  const submit = async follow => {
    const draft = ta.value, text = draft.trim();
    if (!text || ans.disabled || fu.disabled) return;
    ans.disabled = fu.disabled = true;
    const r = await (follow ? runCmd("followup", [q.id, text]) : runCmd("say", ["#" + q.id + " " + text]))
      .catch(() => ({ok: false, msg: "Connection lost. Check whether your message arrived before sending again."}));
    fu.disabled = ans.disabled = false;
    if (!r.ok) { tell(follow ? "Couldn't ask it" : "Couldn't send it", `<p>${esc(r.msg)}</p>`); return; }
    if (requestDrafts.get(key) === draft) requestDrafts.delete(key);
    if (follow && ta.value === draft) ta.value = "";
    if (!follow) ans.disabled = true;
  };
  const send = () => submit(false);
  ans.onclick = send; fu.onclick = () => submit(true);
  ta.onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) send(); };
  // Clickable structured option cards pre-fill the answer so user can confirm or add a note
  const optBox = el.querySelector(".opt-cards");
  const pickCard = (card, sendNow) => {
    for (const c of el.querySelectorAll(".opt-card")) c.classList.toggle("sel", c === card);
    const val = card.dataset.optval || "";
    ta.value = val;
    ta.oninput();
    if (sendNow) send(); else ta.focus();
  };
  optBox.addEventListener("click", (e) => {
    const card = e.target.closest(".opt-card"); if (!card) return;
    pickCard(card, !!e.target.closest("[data-optsend]"));
  });
  optBox.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const card = e.target.closest(".opt-card"); if (!card || e.target.closest("button")) return;
    e.preventDefault();
    pickCard(card, false);
  });
}

function updateQuestion(el, q) {
  el.querySelector(".since").textContent = "waiting " + ago(q.since);
  const displayQ = q.plain_question || q.question || "";
  const parsed = q.parsed || {}, candidates = parsed.options || [];
  // Older coordinators can still send duplicate choices. Show the full brief without ambiguous buttons.
  const opts = new Set(candidates.map(o => o.key)).size === candidates.length ? candidates : [];
  const ms = q.milestone ? ` toward <button class="link" data-xms="${esc(q.milestone)}">${esc(q.milestone)}${q.milestone_title ? " " + esc(q.milestone_title) : ""}</button>` : "";
  const ctxEl = el.querySelector(".ctx");
  // a plain rewrite opens with what happened, so the agent's own one-line reason would only repeat it less clearly
  const showReason = !q.plain_question && q.reason && q.reason.trim() !== displayQ.trim() && q.reason.trim() !== (parsed.crux || "").trim();
  if (setHtml(ctxEl, q.team ? `<strong>Context:</strong> ${esc(teamName(q.team))} is working on <strong>${esc(q.plain_title || q.workstream || "its directive")}</strong>${ms}${q.step ? `, step ${esc(q.step)}` : ""}.
      ${q.plain_summary ? `<div class="hint">${mdInline(q.plain_summary)}</div>` : ""}${showReason ? `<div class="hint">Why it's asking: ${esc(teamText(q.reason))}</div>` : ""}`
    : `<strong>Context:</strong> the planner is asking, at a checkpoint.${showReason ? ` <span class="hint">${esc(teamText(q.reason))}</span>` : ""}`)) markTerms(ctxEl);
  // Single complete copy: structured clickable brief when options exist, plain markdown otherwise (never both!)
  const optBox = el.querySelector(".opt-cards"), qtextEl = el.querySelector(".qtext");
  optBox.hidden = !opts.length;
  qtextEl.hidden = !!opts.length;
  if (opts.length) {
    const parts = [];
    if (parsed.preamble) parts.push(`<div class="prose opt-pre">${md(parsed.preamble)}</div>`);
    if (parsed.crux) parts.push(`<div class="opt-crux"><div class="opt-lbl">The crux</div><div class="prose">${md(parsed.crux)}</div></div>`);
    if (parsed.options_intro) parts.push(`<div class="prose opt-pre">${md(parsed.options_intro)}</div>`);
    const cards = opts.map(o => {
      const val = o.original || `${o.label}: ${o.title}`;
      return `<div class="opt-card${o.recommended ? " rec" : ""}" data-optval="${esc(val)}" role="button" tabindex="0">
        <div class="oc-h"><strong>${esc(o.label)}</strong> · <span class="oc-t">${mdInline(o.title)}</span>${o.recommended ? `<span class="spill good">Recommended</span>` : ""}</div>
        ${o.detail ? `<div class="oc-d prose">${md(o.detail)}</div>` : ""}
        <div class="oc-a"><span class="hint">Click to select</span><button type="button" class="quiet" data-optsend="1">Choose &amp; send</button></div>
      </div>`;
    }).join("");
    parts.push(`<div class="opt-grid">${cards}</div>`);
    if (parsed.team_stance) parts.push(`<div class="opt-sec"><div class="opt-lbl">Where the team stands</div><div class="prose">${md(parsed.team_stance)}</div></div>`);
    if (parsed.recommendation) parts.push(`<div class="opt-sec opt-rec"><div class="opt-lbl">Recommendation</div><div class="prose">${md(parsed.recommendation)}</div></div>`);
    if (parsed.extra) parts.push(`<div class="prose opt-extra">${md(parsed.extra)}</div>`);
    if (setHtml(optBox, parts.join(""))) markTerms(optBox);
  } else {
    setHtml(optBox, "");
    if (setHtml(qtextEl, md(displayQ))) markTerms(qtextEl);
  }
  const rawBox = el.querySelector(".raw-req-box");
  const hasRaw = !!(q.plain_question && q.question && q.plain_question.trim() !== q.question.trim());
  rawBox.hidden = !hasRaw;
  if (hasRaw && setHtml(el.querySelector(".raw-req"), md(q.question, {verbatim: true}))) markTerms(el.querySelector(".raw-req"));
  const repBox = el.querySelector(".rep-box"); repBox.hidden = !q.report || q.report.trim() === (q.question || "").trim();
  if (setHtml(el.querySelector(".rep"), md(q.report || "", {repo: SEL, base: (q.file || "").replace(/[^/]*$/, "")}))) markTerms(el.querySelector(".rep"));
  el.querySelector(".dir-box").hidden = !q.objective;
  if (setHtml(el.querySelector(".dir"), md(q.objective || ""))) markTerms(el.querySelector(".dir"));
  const last = el.querySelector(".last-box"); last.hidden = !q.last_summary;
  last.querySelector("summary").textContent = `What the team did last (step ${q.last_step || "?"})`;
  if (setHtml(el.querySelector(".last"), md(q.last_summary || ""))) markTerms(el.querySelector(".last"));
  const th = q.thread || [], waiting = th.length && th[th.length - 1].who === "you";
  setHtml(el.querySelector(".thread"), th.map(m => `<div class="m ${m.who === "you" ? "me" : ""}"><div class="who"><strong>${m.who === "you" ? "You" : esc(whoIs(m.who))}</strong> at ${esc(clock(m.t))}</div><div class="prose">${md(m.text, {verbatim: m.who === "you"})}</div></div>`).join("")
    + (waiting ? `<div class="hint">Waiting for ${esc(whoIs(q.agent))} to reply…</div>` : ""));
}

// ── Direct the Planner ──
let instBoxOpen = false, instExactOpen = false, instRepo = null, lastInstPrefill = "";

function resetProjectInstructions() {
  instBoxOpen = false;
  instExactOpen = false;
  instRepo = null;
  lastInstPrefill = "";
  const live = $("#proj-inst-slot"), stopped = $("#start-inst-slot");
  if (live) { live.innerHTML = ""; delete live.dataset.sig; }
  if (stopped) { stopped.innerHTML = ""; stopped.hidden = true; delete stopped.dataset.sig; }
}

function fillPlannerComposer(prefill = "") {
  const msg = $("#msg");
  if (SNAP) return;
  if (!ST?.running) return toast("Start or resume the run to direct the planner.");
  setDrawer("planner");
  const cur = msg.value;
  if (prefill && (!cur.trim() || cur === lastInstPrefill)) {
    msg.value = prefill;
    lastInstPrefill = prefill;
    sizeComposer();
  } else if (prefill) toast("Your unsent Planner draft is still here. Send or clear it to start a new message.");
  msg.setSelectionRange(msg.value.length, msg.value.length);
}

function inferRuleScope(text, explicit) {
  const e = String(explicit || "").trim().toLowerCase();
  if (e === "confirmation-only" || e === "always") return e;
  if (/\[confirmation[- ]?only\]|\bconfirmation[- ]only\b|\bonly during confirmation\b|\bfor confirmation runs? only\b/i.test(String(text || ""))) {
    return "confirmation-only";
  }
  return "always";
}

function stripScopeTags(s) {
  return String(s || "").replace(/\s*`?\[(?:always|confirmation[- ]?only)\]`?\s*/gi, " ").replace(/\s+/g, " ").trim();
}

function parseRawConstraints(raw) {
  const lines = String(raw || "").split(/\r?\n/);
  const items = [];
  let heading = "", cur = null;
  const pushCur = () => {
    if (!cur) return;
    const scope = inferRuleScope([cur.heading, cur.head, ...cur.subs].join(" "), "");
    const cleanHead = stripScopeTags(cur.head);
    const cleanSubs = cur.subs.map(stripScopeTags).filter(Boolean);
    let topic = stripScopeTags(cur.heading), text = "";
    const bm = cleanHead.match(/^\*\*([^*]+?)\*\*[:\s—–-]*(.*)$/);
    if (bm) {
      topic = bm[1].replace(/\s*:\s*$/, "").replace(/`/g, "").trim();
      text = [bm[2].trim(), ...cleanSubs].filter(Boolean).join(" ");
    } else if (topic) {
      text = [cleanHead, ...cleanSubs].filter(Boolean).join(" ");
    } else {
      const cm = cleanHead.match(/^([^:]{2,44}):\s+(.+)$/);
      if (cm) {
        topic = cm[1].replace(/^\*\*|\*\*$/g, "").replace(/`/g, "").trim();
        text = [cm[2].trim(), ...cleanSubs].filter(Boolean).join(" ");
      } else {
        text = [cleanHead, ...cleanSubs].filter(Boolean).join(" ");
        const words = text.replace(/[`*_]/g, "").split(/\s+/).filter(Boolean);
        topic = words.length > 6 ? words.slice(0, 5).join(" ") + "…" : (words.join(" ") || `Instruction ${items.length + 1}`);
      }
    }
    if (text || topic) items.push({topic: topic || `Instruction ${items.length + 1}`, text: text || topic, scope});
    cur = null;
  };
  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) continue;
    const hm = trimmed.match(/^#{2,4}\s+(.+)$/);
    if (hm) {
      pushCur();
      const h = hm[1].trim();
      if (!/^human constraints$/i.test(h)) heading = h;
      continue;
    }
    if (/^\s+[-*+]\s+/.test(rawLine) || /^\s+\d+\.\s+/.test(rawLine)) {
      const sub = trimmed.replace(/^(?:[-*+]|\d+\.)\s+/, "");
      if (cur) cur.subs.push(sub);
      else cur = {heading, head: sub, subs: []};
      continue;
    }
    if (/^[-*+]\s+/.test(trimmed) || /^\d+\.\s+/.test(trimmed)) {
      pushCur();
      cur = {heading, head: trimmed.replace(/^(?:[-*+]|\d+\.)\s+/, ""), subs: []};
      continue;
    }
    if (/^\s+/.test(rawLine) && cur) {
      cur.subs.push(trimmed);
    } else if (cur && !cur.subs.length) {
      cur.head += " " + trimmed;
    } else {
      pushCur();
      cur = {heading, head: trimmed, subs: []};
    }
  }
  pushCur();
  return items;
}

function projectInstructionsItems(pi) {
  const raw = String(pi?.raw || "").trim();
  const plainRules = Array.isArray(pi?.rules) ? pi.rules.filter(r => r && r.topic && r.text) : [];
  if (plainRules.length) {
    return {
      raw,
      plain: true,
      items: plainRules.map(r => ({
        topic: String(r.topic).trim(),
        text: String(r.text).trim(),
        scope: inferRuleScope(`${r.topic} ${r.text}`, r.scope),
      })),
    };
  }
  return {raw, plain: false, items: raw ? parseRawConstraints(raw) : []};
}

function renderProjectInstructions(pi, canSteer = true) {
  const live = $("#proj-inst-slot"), stopped = $("#start-inst-slot");
  if (SNAP) {
    if (live) { live.innerHTML = ""; delete live.dataset.sig; }
    if (stopped) { stopped.innerHTML = ""; stopped.hidden = true; delete stopped.dataset.sig; }
    return;
  }
  if (instRepo !== SEL) {
    instRepo = SEL;
    instBoxOpen = false;
    instExactOpen = false;
  }
  const {raw, plain, items} = projectInstructionsItems(pi);
  const slot = canSteer ? live : stopped;
  const other = canSteer ? stopped : live;
  if (other) {
    other.innerHTML = "";
    delete other.dataset.sig;
    if (other === stopped) other.hidden = true;
  }
  if (!slot) return;
  if (!canSteer && !items.length) {
    slot.innerHTML = "";
    delete slot.dataset.sig;
    slot.hidden = true;
    return;
  }
  if (slot === stopped) slot.hidden = false;
  const confCount = items.filter(it => it.scope === "confirmation-only").length;
  const countText = items.length
    ? `${items.length} active${confCount ? ` · ${confCount} confirmation-only` : ""}`
    : "None yet";
  const explainer = canSteer
    ? "Planner-maintained in NOTEBOOK.md and carried into applicable team directives. Agents follow these by compliance — for hard file blocks, use Settings → Protected paths."
    : "Planner-maintained in NOTEBOOK.md and carried into applicable team directives. Resume the run to add, revise, or retire instructions via the planner.";
  const addBar = canSteer
    ? `<div class="inst-bar"><span class="hint">${plain ? "Plain summary" : items.length ? "From NOTEBOOK.md" : ""}</span><button type="button" class="quiet" data-inst-add="1">+ Add instruction…</button></div>`
    : (plain ? `<div class="inst-bar"><span class="hint">Plain summary</span></div>` : "");
  const listHtml = items.length
    ? `<ul class="inst-list">${items.map(it => {
        const isConf = it.scope === "confirmation-only";
        const badge = isConf
          ? `<span class="pill inst-scope inst-scope-conf" title="Applies only during formal confirmation runs">Confirmation only</span>`
          : `<span class="pill inst-scope inst-scope-always" title="Applies across exploration and confirmation">Always</span>`;
        const acts = canSteer
          ? `<span class="inst-acts"><button type="button" class="quiet" data-inst-revise="${esc(it.topic)}">Revise</button><button type="button" class="quiet" data-inst-retire="${esc(it.topic)}">Retire</button></span>`
          : "";
        return `<li class="inst-item">
          <div class="inst-item-h"><strong class="inst-topic">${esc(it.topic)}</strong>${badge}${acts}</div>
          <div class="inst-text">${esc(it.text)}</div>
        </li>`;
      }).join("")}</ul>`
    : `<p class="hint inst-empty">No project instructions saved yet. Tell the planner any budget caps, data boundaries, or constraints to remember across assignments.</p>`;
  const exactHtml = raw
    ? `<details id="proj-inst-exact" class="inst-exact"${instExactOpen ? " open" : ""}><summary>Read exact wording</summary><div class="prose mem-nb">${md(raw, {verbatim: true})}</div></details>`
    : "";
  const html = `<details id="proj-inst-box" class="proj-inst-box${canSteer ? "" : " proj-inst-ro"}"${instBoxOpen ? " open" : ""}>
    <summary><span class="inst-sum-title">Project instructions</span><span class="hint inst-sum-count">${esc(countText)}</span></summary>
    <div class="inst-body">
      <p class="hint inst-explainer">${esc(explainer)}</p>
      ${addBar}${listHtml}${exactHtml}
    </div>
  </details>`;
  if (setHtml(slot, html)) {
    slot.querySelector("#proj-inst-box")?.addEventListener("toggle", ev => { instBoxOpen = ev.target.open; });
    slot.querySelector("#proj-inst-exact")?.addEventListener("toggle", ev => { instExactOpen = ev.target.open; });
  }
}

// The durable log is private to this project. Poll only the small controller revision.
let transcript = {}, recallIndex = -1;
const sending = new Map();
function resetTranscript() {
  // Baseline the first visit so imported history never looks like a new reply.
  const key = "plannerSeen:" + SEL;
  const seen = store.get(key, null) ?? Date.now()/1000;
  if (SEL && !SNAP) store.set(key, seen);
  transcript = {repo: SEL, rows: [], checkpoints: [], earlier: 0, follow: true, rev: null, request: 0, seen, newest: 0};
  $("#planner-note").textContent = "";
  recallIndex = -1;
  $("#convo-latest").hidden = true;
  $("#send").disabled = sending.has(SEL);
  setBusy("");
}
function chatKey(m) { return m.run_id + "/" + m.msg_id; }
function plannerReplyNotice() {
  const button = $("#planner-toggle"), note = $("#planner-note");
  let unread = !button.disabled && transcript.repo === SEL && transcript.newest > transcript.seen;
  if (unread && transcript.follow && !document.hidden && $("#convo").clientHeight) {
    // A live reply can appear just before its durable timestamp arrives.
    transcript.seen = Math.max(transcript.newest, Date.now()/1000);
    store.set("plannerSeen:" + SEL, transcript.seen);
    unread = false;
  }
  const label = unread ? " · New reply" : "";
  if (note.textContent !== label) note.textContent = label;
  button.title = button.disabled ? "Start or resume the run to direct the planner"
    : unread ? "New reply from the planner" : "Direct the Planner";
}
document.addEventListener("visibilitychange", plannerReplyNotice);
function latestChat() {
  const el = $("#convo");
  transcript.follow = true;
  $("#convo-latest").hidden = true;
  el.scrollTop = el.scrollHeight;
  plannerReplyNotice();
}
$("#convo-latest").onclick = latestChat;
$("#convo").onscroll = () => {
  const el = $("#convo");
  if (!el.clientHeight) return;
  transcript.follow = el.scrollHeight - el.scrollTop - el.clientHeight < 36;
  $("#convo-latest").hidden = transcript.follow;
  transcript.top = el.scrollTop;
  plannerReplyNotice();
};
// Keep a pinned conversation at the bottom when the composer or instructions resize.
new ResizeObserver(() => {
  if (transcript.follow && $("#convo").clientHeight) latestChat();
}).observe($("#convo"));
function chatTime(t) {
  return t ? new Date(t*1000).toLocaleString([], {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"}) : "";
}
function exchangeHtml(m) {
  const actions = (m.done || []).map(a => `<li>${esc(teamText(a))}</li>`).join("");
  return `<div class="exch m" data-exchange="${esc(chatKey(m))}">
    <div class="exch-who">You · ${esc(chatTime(m.sent_at))}</div>
    <div class="exch-q">${esc(m.prompt)}</div>
    ${m.reply != null ? `<div class="exch-rep"><div class="exch-who">${esc(whoIs(m.to || "planner"))} · ${esc(chatTime(m.t))}</div>
    <div class="prose exch-prose">${md(m.reply)}</div>
    ${actions ? `<ul class="receipt">${actions}</ul>` : ""}
    ${m.saved === false ? '<div class="hint">Could not save this reply to history.</div>' : ""}</div>`
    : '<div class="hint">Waiting for reply…</div>'}</div>`;
}
function renderTranscript(earlier = false) {
  if (transcript.repo !== SEL || !ST?.running) return;
  const rows = new Map(transcript.rows.map(m => [chatKey(m), m]));
  for (const c of ST.state.convo || []) {
    if (c.kind !== "msg" || !c.msg_id) continue;
    const key = chatKey(c);
    if (c.who === "you" && !rows.has(key)) rows.set(key, {...c, prompt:c.text});
    if (c.who !== "you" && rows.has(key) && rows.get(key).reply == null)
      rows.set(key, {...rows.get(key), reply:c.reply || c.text, done:c.done, saved:c.saved});
  }
  const list = [...rows.values()], local = sending.get(SEL);
  if (local && !list.some(m => m.client_id === local.client_id || (local.msg_id && chatKey(m) === chatKey(local)))) list.push(local);
  for (const m of list) {
    if (m.reply != null && (!m.to || m.to === "planner"))
      transcript.newest = Math.max(transcript.newest, Number(m.t) || m.sent_at || 0);
  }
  const el = $("#convo"), top = el.clientHeight ? el.scrollTop : transcript.top || 0, height = el.scrollHeight;
  const items = list.concat(transcript.checkpoints).sort((a,b) => (a.sent_at || a.t) - (b.sent_at || b.t));
  el.innerHTML = (transcript.earlier ? '<button class="quiet" data-earlier>Load earlier messages</button>' : "")
    + items.map(m => m.msg_id || m.client_id ? exchangeHtml(m) :
      `<div class="exch-cp">── Checkpoint c${esc(m.id)} · ${esc(chatTime(m.t))} ──</div>`).join("");
  markTerms(el);
  if (earlier) el.scrollTop = top + el.scrollHeight - height;
  else if (transcript.follow) latestChat();
  else { el.scrollTop = top; $("#convo-latest").hidden = false; plannerReplyNotice(); }
}
async function fetchTranscript(earlier = false) {
  const ctx = transcript, request = ++ctx.request;
  const page = await get("/api/steering?repo=" + encodeURIComponent(SEL) + (earlier ? "&before=" + ctx.earlier : "")).catch(() => null);
  if (ctx !== transcript || request !== ctx.request) return;
  if (!page?.ok) {
    $("#planner-availability").textContent = "Earlier messages are unavailable. Showing live messages.";
    ctx.error = true;
    renderTranscript();
    return;
  }
  ctx.error = false;
  const merge = (old, incoming, key) => [...new Map([...old, ...incoming].map(m => [key(m), m])).values()];
  ctx.rows = merge(ctx.rows, page.messages, chatKey).sort((a,b) => a.sent_at - b.sent_at);
  ctx.checkpoints = merge(ctx.checkpoints, page.checkpoints, c => c.run+"/"+c.id);
  if (earlier || !ctx.loaded) ctx.earlier = page.earlier;
  ctx.loaded = true;
  renderTranscript(earlier);
}
$("#convo").onclick = ev => { if (ev.target.closest("[data-earlier]")) fetchTranscript(true); };
function sizeComposer() {
  const box = $("#msg");
  if (!box.clientWidth) return;
  box.style.height = "auto";
  const style = getComputedStyle(box);
  const max = parseFloat(style.lineHeight)*5 + parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
  box.style.height = Math.ceil(Math.min(max, box.scrollHeight) + box.offsetHeight - box.clientHeight) + "px";
}
function renderInstructions(s) {
  const hand = s.waiting_checkin;
  if (setHtml($("#handoff"), hand ? `<div class="task-answer" data-handoff="${esc(hand.id)}">
      <strong>Ready for your next task</strong>
      <div class="prose">${md(hand.text)}</div>
      <p class="hint">Research paused. Resume replans within your existing limits. Any automatic slide or status refresh may wait.</p>
      <button type="button" class="tool" data-direct-planner>Direct the Planner</button>
      ${s.suggested_task ? `<p>${esc(s.suggested_task)}</p><button type="button" class="primary" data-start-task>Start this task</button>` : ""}
      ${s.record?.open_ended && s.record.milestones[0]?.status === "done" ? '<button class="tool" data-finish-task>Conclude project</button>' : ""}
    </div>` : "") && hand) markTerms($("#handoff"));
  if (transcript.repo !== SEL) resetTranscript();
  const ps = s.planner_status || {}, rev = JSON.stringify([ps.run_id,ps.revision,s.checkpoint_list?.[0]?.id,
    ps.msg_seq, s.convo?.length, s.convo?.at(-1)?.who]);
  $("#planner-availability").textContent = transcript.error ? "Earlier messages are unavailable. Showing live messages."
    : ps.busy ? `Planner is busy${ps.activity ? " ("+ps.activity+")" : ""}. New messages will wait.`
    : s.paused ? "Run paused. You can still steer the planner before resuming." : "";
  if (transcript.rev !== rev && !SNAP) {
    transcript.rev = rev;
    renderTranscript();
    fetchTranscript();
  }
}

// ── Watchpoint modal & Command Center actions ──
$("#watch-add")?.addEventListener("click", () => {
  $("#schedmenu").open = false;
  $("#wf-when").value = ""; $("#wf-then").value = "pause"; $("#wf-busy").textContent = "";
  $("#watch-dlg").showModal(); $("#wf-when").focus();
});
$("#wf-cancel")?.addEventListener("click", () => $("#watch-dlg").close());
$("#watch-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const when = $("#wf-when").value.trim(), then = $("#wf-then").value;
  if (!when) { $("#wf-busy").className = "busy err"; $("#wf-busy").textContent = "Describe the condition."; return; }
  const r = await runCmd("order", [JSON.stringify({when, then})]);
  if (r.ok) { $("#watch-dlg").close(); toast("Watchpoint added"); }
  else { $("#wf-busy").className = "busy err"; $("#wf-busy").textContent = r.msg; }
});

document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-inst-add],[data-inst-revise],[data-inst-retire],[data-sched],[data-ack],[data-untell],[data-xms],[data-xclaim],[data-xopen],[data-resume],[data-status-refresh],[data-brief-refresh],[data-brief-stop],[data-cp-feed],[data-cp-report]"); if (!b) return;
  const d = b.dataset;
  if (d.instAdd) {
    fillPlannerComposer("Please remember this project instruction: ");
    return;
  }
  if (d.instRevise) {
    fillPlannerComposer(`Please revise the project instruction “${d.instRevise}”: `);
    return;
  }
  if (d.instRetire) {
    fillPlannerComposer(`Please retire the project instruction “${d.instRetire}” if it is no longer needed, and let me know if any active team or confirmation test still depends on it.`);
    return;
  }
  if (d.statusRefresh !== undefined) {
    const repo = SEL;
    b.disabled = true;
    const r = await post("/api/briefing", {repo, op: "status"});
    if (repo !== SEL) return;
    b.disabled = false;
    if (!r.ok) tell("Couldn't refresh current status", `<p>${esc(r.msg || "Failed.")}</p>`);
    else loadBriefing(true);
    return;
  }
  if (d.briefRefresh) {
    e.preventDefault(); e.stopPropagation();
    const r = await post("/api/briefing", {repo: SEL, op: "refresh"});
    if (!r.ok) tell("Couldn't refresh Project Brief", `<p>${esc(r.msg || "Failed.")}</p>`);
    else { toast(`Updating brief with ${r.model || "model"}…`); loadBriefing(true); }
    return;
  }
  if (d.briefStop) {
    e.preventDefault(); e.stopPropagation();
    await post("/api/briefing", {repo: SEL, op: "stop"});
    toast("Stopping brief update"); loadBriefing(true);
    return;
  }
  if (d.sched) {
    $("#schedmenu").open = false;
    const [ev, then] = d.sched.split(":");
    const r = await runCmd("order", [JSON.stringify({event: ev, then})]);
    toast(r.ok ? "Scheduled" : "Couldn't schedule");
    if (!r.ok) tell("Couldn't schedule it", `<p>${esc(r.msg)}</p>`);
    return;
  }
  if (d.ack) { await runCmd("ack", [d.ack]); return; }
  if (d.untell) { const r = await runCmd("untell", [d.untell, d.n]); toast(r.ok ? "Withdrawn" : "Couldn't withdraw it"); return; }
  if (d.xms) { openMilestone(d.xms); return; }
  if (d.xclaim) { openClaim(d.xclaim); return; }
  if (d.xopen) { setView("explorer"); return; }
  if (d.cpFeed) { jumpToFeedCheckpoint(d.cpFeed); return; }
  if (d.cpReport) { openPreview("file", d.cpReport); return; }
  if (d.cancelSwarm) { await runCmd("cancel-swarm", [d.cancelSwarm]); return; }
  if (d.resume) { await runCmd("resume"); return; }
});
function setBusy(text, isErr = true) { const b = $("#busy"); b.textContent = text; b.className = "busy" + (isErr ? " err" : ""); }

// ── overview: start or resume ──
function priorWorkSummary(pw) {
  if (!pw || !pw.has_prior_work) return "";
  const bits = [];
  if (pw.commits > 1) bits.push(`${pw.commits} commits`);
  if ((pw.agent_docs || []).length) bits.push(pw.agent_docs.join(", "));
  if ((pw.result_dirs || []).length) bits.push(pw.result_dirs.slice(0, 3).map(d => d + "/").join(", "));
  return bits.length ? ` (${bits.join(" · ")})` : "";
}
$("#handoff").onclick = async e => {
  if (e.target.closest("[data-direct-planner]")) return fillPlannerComposer();
  const start = e.target.closest("[data-start-task]"), finish = e.target.closest("[data-finish-task]");
  if (!start && !finish) return;
  (start || finish).disabled = true;
  const reply = await runCmd(start ? "resume" : "checkin", start ? [] : ["finish"]);
  toast(reply.msg);
  await refreshProject();
};
function launchFormHtml(u, {exploratory = false, quick = false} = {}) {
  const rs = u.record_summary || {};
  const activeMs = (rs.active || []).map(m => `${m.id}: ${m.title}`).join(", ") || (rs.first ? `${rs.first.id}: ${rs.first.title}` : "");
  const capMeta = rs.capabilities ? `${rs.capabilities} capabilit${rs.capabilities === 1 ? "y" : "ies"} · ` : "";
  const recStrip = u.record ? `<div class="start-rec">
      <div class="start-rec-h"><strong>${u.open_ended ? "Goal ready" : "Objective &amp; milestones ready"}</strong>
       <span class="hint"${u.open_ended ? " hidden" : ""}>${capMeta}${rs.total || 0} milestone${rs.total === 1 ? "" : "s"}${rs.done ? ` (${rs.done} done)` : ""}${activeMs ? ` · ${esc(activeMs)}` : ""}</span>
       <button type="button" class="quiet" ${u.open_ended ? "data-task-goal" : "data-reedit"}>Edit</button></div>
      ${rs.objective_gist ? `<p class="start-rec-gist">${mdInline(rs.objective_gist)}</p>` : ""}
      ${u.prior_work && u.prior_work.needs_backfill ? `<p class="hint">Existing work detected${esc(priorWorkSummary(u.prior_work))} — the starting assessment will inspect prior commits and results and backfill claims, findings, and experiments.</p>` : ""}
    </div>` : "";
  const goals = (u.goal_files || []).map(g => `<li><label><input type="checkbox" class="goal" value="${esc(g)}"${exploratory ? " checked" : ""}> <code>${esc(g)}</code></label></li>`).join("");
  const extraDocs = `<div class="field"><label>${exploratory ? "Planning documents" : "Extra reference files"} <span class="hint">(optional)</span></label>
      <div class="hint">${exploratory ? "Files that describe what the project is trying to find out." : "Background papers or specs beyond research/OBJECTIVE.md and MILESTONES.md."}</div>
      <ul class="goals" id="goals">${goals || `<li class="hint">None found.</li>`}</ul>
      <div class="row"><input type="text" id="goal-add" placeholder="docs/spec.md" style="flex:1;min-width:200px"><button type="button" id="goal-add-btn">Add file</button></div></div>`;
  const pf = u.preflight || {ok: true};
  const blocked = !u.herdr.found || !pf.ok;
  return recStrip
    + `<div class="field"><label for="kick">${quick ? "What would you like Sloop to work on?" : "Starting note for the planner (optional)"}</label>
      <textarea id="kick" rows="${quick ? 3 : 2}" placeholder="${quick || u.open_ended ? "Find a faster configuration without losing accuracy, or investigate where the model makes mistakes…" : "e.g. Focus on M2 first. Leave blank to start from your milestones."}"></textarea></div>
      <div class="cadence-choice">
       <label for="start-cadence">Run behavior</label>
       <select id="start-cadence"><option value="on">One task at a time</option>
        <option value="off"${quick || u.open_ended ? "" : " selected"}>Keep iterating</option></select>
      </div>`
    + (quick ? `<p class="hint">Your request becomes the project goal in research/. ${u.git ? (u.branch ? "Sloop commits it on the selected branch." : "Create a first commit to use branches.") : "Without Git, one team runs with no rollback."} Agents send context to their model providers and may use authorized compute. Include your limits.</p>` : "")
    + (u.dirty ? `<div class="field note">You have uncommitted changes. Agents can see and may commit them.</div>` : "")
    + `<details class="field"><summary>More options</summary>`
    + (u.git ? `<div class="field"><label class="check"><input type="checkbox" id="branch"${u.branch ? " checked" : " disabled"}><span><strong>Work on a new branch</strong><br><span class="hint">A new <code>loop/…</code> branch from <code>${esc(u.branch || "HEAD")}</code>. Parallel teams need a branch to merge into.</span></span></label></div>`
            : `<div class="field hint">This folder isn't a git repo, so the run uses a single team and can't roll back to checkpoints.</div>`)
    + (!u.run ? `<div class="field" id="new-memory-field" hidden><label class="check"><input type="checkbox" id="new-memory" checked><span><strong>Learn from completed reviews</strong><br><span class="hint">The planner saves lessons at research checkpoints and automatically shares approved advice with all matching teams on new assignments.</span></span></label></div>` : "")
    + `
      <div class="field"><label for="every">Checkpoint every</label><input type="number" id="every" min="1" max="50" value="${u.defaults.checkpoint_every}" style="width:80px"> steps per team</div>
      <div class="field"><label for="aname">Agent name prefix</label><input type="text" id="aname" value="${esc(u.defaults.name)}" style="width:220px">
        <div class="hint">Agents are named like <code>${esc(u.defaults.name)}-t1-coder</code> in herdr.</div></div>
      ${extraDocs}
    </details>
    <div class="row"><button type="button" class="primary" id="new-btn"${blocked ? " disabled" : ""}>${quick ? "Start" : "Start run"}</button><span class="busy" id="new-busy"></span></div>`
    + (pf.ok && pf.fallback_note ? `<p class="hint" style="margin:8px 0 0">${esc(pf.fallback_note)}</p>` : "");
}
function renderStart(u) {
  renderHealth(null, u.disk_alerts || []);
  const pf = u.preflight || {ok: true};
  const blocked = !u.herdr.found || !pf.ok;
  const sig = JSON.stringify([SEL, u.exists, u.git, u.branch, !!u.dirty, u.goal_files, u.record, u.quick_available, u.record_summary, u.prior_work, pf, u.run && [u.run.id, u.run.phase], !!u.starting, !!u.old_loop, !!u.failed]);
  if (sig === startSig) { const o = $("#lastout"); if (o) o.textContent = u.output || ""; return; }
  startSig = sig;
  const el = $("#start"), r = u.run, resumable = r && r.phase !== "done";
  let html = "";
  if (!u.exists) {
    el.innerHTML = `<section><h2>This folder is gone</h2><p class="prose">Nothing is at <code>${esc(u.path)}</code> any more. Remove it from the list, or add it again from where it moved.</p></section>`;
    return;
  }
  if (u.old_loop) {
    el.innerHTML = `<section><h2>A loop from an older version is running here</h2>
      <p class="prose">It was started from a terminal by an earlier version of herdr_loop.py, so this window can't show or steer it. Stop it, then resume it here: nothing is lost, and the same agents carry on.</p>
      <div class="row"><button class="primary" id="old-stop">Stop it after the current turns</button><button class="danger" id="old-stopnow">Stop it now</button><span class="busy" id="old-busy"></span></div></section>`;
    const go = async (now) => { const r = await post("/api/cmd", {repo: SEL, cmd: "stop", args: now ? ["now"] : []});
      $("#old-busy").textContent = ((r.responses || []).slice(-1)[0] || {}).msg || r.msg || ""; startSig = ""; };
    $("#old-stop").onclick = () => go(false); $("#old-stopnow").onclick = () => go(true);
    return;
  }
  if (resumable) {
    const teams = r.teams.map(t => `${teamName(t.id)} (${esc(t.workstream || "no workstream yet")})`).join(", ");
    const sw = r.branch && u.branch && r.branch !== u.branch && r.branch !== "HEAD";
    html += `<section><h2>Resume this run</h2>${externalJobNotes(r.detached_jobs)}
      ${(r.jobs || []).map(j => `<p>External job on ${esc(teamName(j.team))} may still be running. Resume to check <code>${esc(j.wait.target)}</code>.</p>`).join("")}<ul class="facts">
      <li>Started ${esc(r.id.replace(/^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})$/, "$1-$2-$3 at $4:$5"))}; plan ${esc(r.plan)} after ${r.checkpoints} checkpoint${r.checkpoints === 1 ? "" : "s"}.</li>
      <li>Teams: ${teams || "none yet (the planner sets them up at the first checkpoint)"}.</li>
      ${r.code_cleanup?.mode === "refactor" ? `<li>${esc(refactorProgress(r.code_cleanup))}. Resume to continue from saved work.</li>` :
        r.code_cleanup?.size === "thorough" && r.code_cleanup.others === "pause" && r.branch && r.branch !== "HEAD"
        ? "<li>Resume keeps the cleanup’s work, waits for outstanding jobs and uses isolated teams for remaining changes.</li>" : ""}
      ${r.paused ? "<li>It was paused; it stays paused until you press Resume in the header.</li>" : ""}
      ${sw ? `<li>It works on the branch <code>${esc(r.branch)}</code>; you're on <code>${esc(u.branch)}</code>, so resuming switches back to it.</li>` : ""}
      ${r.version < 3 ? "<li>It was made by an older version; resuming upgrades it (Team 1 takes over your coder and reviewers).</li>" : ""}
      </ul><div class="row"><button class="primary" id="resume-btn"${blocked ? " disabled" : ""}>Resume run</button><span class="busy" id="resume-busy"></span></div>${pf.ok && pf.fallback_note ? `<p class="hint" style="margin:8px 0 0">${esc(pf.fallback_note)}</p>` : ""}</section>`;
    html += `<section><details><summary><strong>Start a new run instead</strong></summary>
      <p class="hint">The current run is archived inside the project; the planner can still read it.</p>${launchFormHtml(u, {exploratory: !u.record})}</details></section>`;
  } else if (!u.record) {
    const priorNote = u.prior_work && u.prior_work.has_prior_work
      ? `<div class="field note">Existing work detected${esc(priorWorkSummary(u.prior_work))}. Sloop will inspect what's already done, mark finished milestones, and backfill prior claims and experiments at the starting checkpoint.</div>`
      : "";
    if (u.quick_available) {
      html += `<section class="onboard-step quick-start">${launchFormHtml(u, {quick: true})}</section>`;
    }
    html += `<section class="onboard-step"><h2>${u.quick_available ? "Set up a structured research project" : "Finish setting up this project"}</h2>
      ${priorNote}${setupChoicesHtml(u.goal_files || [])}</section>`;
  } else {
    html += `<section><h2>${r && r.phase === "done" ? "Start a new run (the last one finished)" : "Start a run"}</h2>${launchFormHtml(u, {exploratory: false})}</section>`;
  }
  if (!pf.ok && pf.message) {
    const canFix = (pf.installed_clis || []).length > 0;
    html = `<div class="banner bad" style="margin:0 0 20px">${esc(pf.message)}${canFix ? ` <button type="button" class="quiet" data-open-settings="1" style="margin-left:8px">Open Settings</button>` : ""}</div>` + html;
  }
  if (!u.herdr.found) html = `<div class="banner bad" style="margin:0 0 20px">herdr isn't installed or isn't on PATH, so runs can't start. Install it from herdr.dev, then reopen the app.</div>` + html;
  else if (u.herdr.warn) html = `<div class="banner wait" style="margin:0 0 20px">${esc(u.herdr.warn)}</div>` + html;
  if (u.output || u.failed) html += `<section><details ${u.failed ? "open" : ""}><summary><strong>Output from the last start</strong></summary><pre class="out" id="lastout">${esc(u.output || "")}</pre></details></section>`;
  el.innerHTML = html;
  const add = $("#goal-add-btn");
  if (add) add.onclick = (e) => { e.preventDefault(); const v = $("#goal-add").value.trim(); if (!v) return;
    const li = document.createElement("li"); li.innerHTML = `<label><input type="checkbox" class="goal" value="${esc(v)}" checked> <code>${esc(v)}</code></label>`;
    const ul = $("#goals"); if (ul.querySelector(".hint")) ul.innerHTML = ""; ul.appendChild(li); $("#goal-add").value = ""; };
  if ($("#resume-btn")) $("#resume-btn").onclick = () => startRun("resume");
  if ($("#new-btn")) $("#new-btn").onclick = () => startRun("new");
}
async function startRun(mode) {
  if (!ST || ST.running) return;
  const btn = $(mode === "resume" ? "#resume-btn" : "#new-btn"), busy = $(mode === "resume" ? "#resume-busy" : "#new-busy");
  const body = {repo: SEL, mode};
  if (mode === "new") {
    if (ST.setup.run && ST.setup.run.phase !== "done" &&
        !await ask({title: "Start a new run?", body: "<p>The current run is archived inside the project, and a new planner and teams start from your objective and milestones. The planner can still read the old run.</p>", ok: "Start new run"})) return;
    if ($("#new-memory-field") && !$("#new-memory-field").hidden && $("#new-memory").checked) body.memory = "auto";
    body.quick_task = !!ST.setup.quick_available && !ST.setup.record && !ST.setup.run;
    body.checkin = $("#start-cadence").value === "on";
    if (body.quick_task && !$("#kick").value.trim()) {
      busy.className = "busy err"; busy.textContent = "Enter a task to start."; $("#kick").focus(); return;
    }
    Object.assign(body, {prompt: $("#kick").value, goal_files: [...document.querySelectorAll(".goal:checked")].map(x => x.value),
      branch: $("#branch") ? $("#branch").checked : false, checkpoint_every: +$("#every").value || 0, name: $("#aname").value});
  }
  btn.disabled = true; busy.className = "busy"; busy.textContent = "Starting. This can take a minute while herdr starts the agents.";
  const r = await post("/api/start", body);
  btn.disabled = false;
  if (!r.ok) { busy.className = "busy err"; busy.textContent = r.msg || "Couldn't start.";
    if (r.output) { const o = $("#lastout"); if (o) { o.textContent = r.output; o.closest("details").open = true; } } return; }
  busy.textContent = r.msg; startSig = ""; await refreshAll();
}
