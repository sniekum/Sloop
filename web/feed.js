// All activity in Timeline: every step, checkpoint, question and decision, newest first, from
// .herdr-loop/feed.jsonl (through /api/feed, so it works when no loop is running). Entries since you last looked are
// marked new; pre-registered experiments show compact Predict -> Observe cards.

let FD = null, fdSig = "", fdRepo = null, fdSeen = 0, fdOpen = new Set(), fdLoading = false, fdAgain = false;
let fdPage = "", fdJump = null;
let fdState = "";
const STEP_STATUS = {DIRECTIVE_DONE: "Assignment done", WAITING: "Started a background job", NEEDS_HUMAN: "Asked you"};
const VERDICT = {
  OK: ["fine", "ok"],
  CHANGES: ["asked for changes", "warn"],
  OFF_TRACK: ["says it's off track", "bad"],
  NEEDS_HUMAN: ["asked you", "warn"],
  SKIPPED: ["skipped (single-reviewed)", "bad"],
  MISSING: ["missing", "bad"],
  UNAVAILABLE: ["unavailable", "bad"],
};
const fdWhen = (t) => t ? new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
const cpName = (k) => "c" + String(k).padStart(2, "0");

async function loadFeed(force = false) {
  if (!SEL) return;
  if (fdLoading) { fdAgain = !!(fdAgain || force); return; }
  fdAgain = null;
  fdLoading = true;
  try {
    const want = SEL;
    if (fdRepo !== SEL) {
      fdRepo = SEL; fdPage = ""; fdOpen = new Set();
      fdSeen = SNAP ? null : store.get("feedSeen:" + SEL, null);
      for (const f of ["#f-team", "#f-ms"]) { $(f).innerHTML = ""; delete $(f).dataset.sig; }
      $("#f-query").value = $("#f-kind").value = ""; showFilters(false); force = true;
    }
    const q = `repo=${encodeURIComponent(SEL)}&team=${encodeURIComponent($("#f-team").value || "")}&kind=${encodeURIComponent($("#f-kind").value)}`
      + `&milestone=${encodeURIComponent($("#f-ms").value || "")}&query=${encodeURIComponent($("#f-query").value.trim())}&limit=60${fdPage}`
      + (Number.isFinite(fdSeen) ? "&since=" + fdSeen : "");
    const r = await readSelected("/api/feed?" + q);
    if (want !== SEL || fdAgain || !r || !r.entries) return;
    const newest = r.newest || r.entries[0]?.t || 0;
    if (!Number.isFinite(fdSeen)) { fdSeen = newest; if (!SNAP) store.set("feedSeen:" + SEL, newest); }
    const sig = JSON.stringify([r.revision, r.total, r.offset, sigOf(r.entries), fdSeen, q]);
    if (!force && sig === fdSig) return;
    fdSig = sig; FD = r; renderFeed();
    if (fdJump) finishFeedJump();
  } catch (e) {
    if (fdJump && !fdAgain) { fdJump = null; toast("Couldn’t load that part of Activity."); }
  } finally { fdLoading = false; if (fdAgain !== null && SEL && inEvidenceActivity()) return loadFeed(fdAgain); }
}
function resetFeed() { FD = null; fdSig = ""; fdRepo = null; fdPage = ""; fdJump = null; $("#feed").innerHTML = ""; $("#feedsec").hidden = true; }

function showFeedPage(direction, ref, run) {
  fdPage = "&" + direction + "=" + encodeURIComponent(ref);
  fdJump = direction === "around" ? {ref, run} : {};
  loadFeed(true);
}
function openFeedEvent(ref, run) {
  showEvidence("activity");
  $("#f-query").value = $("#f-team").value = $("#f-kind").value = $("#f-ms").value = "";
  showFilters(false);
  showFeedPage("around", ref, run);
}
function finishFeedJump() {
  const {ref, run} = fdJump;
  fdJump = null;
  if (!inEvidenceActivity()) return;
  const entry = ref && FD.entries.find(e => e.event_ref === ref || "event:" + e.n === ref);
  const card = entry && (!run || run === entry.run) && $("#feed").querySelector(`[data-event="event:${entry.n}"]`);
  if (ref && !card) toast(SNAP ? "This entry isn’t included in the snapshot." : "This Feed entry is unavailable.");
  if (card) {
    const details = card.querySelector("details[data-open]");
    if (details) { details.open = true; fdOpen.add(details.dataset.open); }
    card.classList.add("flash");
  }
  const target = card || $("#feedsec");
  target.tabIndex = -1;
  target.focus({preventScroll:true});
  target.scrollIntoView({block:"start"});
}

function fillSelect(sel, first, items) {
  const html = `<option value="">${first}</option>` + items.map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join("");
  if (sel.dataset.sig !== html) { const cur = sel.value; sel.dataset.sig = html; sel.innerHTML = html; sel.value = items.some(([v]) => v === cur) ? cur : ""; }
  sel.hidden = !items.length;
}

// Live checkpoint data and request state can change independently of feed.jsonl.
function feedStateKey() {
  const s = ST?.running && ST.state;
  return sigOf([s?.run, s?.pending?.map(x => x.id), s?.checkpoint_list]);
}
function syncFeedState() {
  if (FD && fdRepo === SEL && fdState !== feedStateKey()) renderFeed();
}
function feedRows() {
  const rows = FD.entries;
  if (fdPage || $("#f-query").value.trim() || !ST?.running || !["", "checkpoints"].includes($("#f-kind").value)) return rows;
  // A saved checkpoint can predate the feed or be saved just before the feed append.
  const missing = (ST.state.checkpoint_list || []).filter(c => c.feed_n === null &&
    !rows.some(e => e.kind === "checkpoint" && e.run === ST.state.run && e.id === c.id));
  if (!missing.length) return rows;
  const merged = rows.slice();
  for (const c of missing) {
    const index = merged.findIndex(e => e.t < c.at);
    if (index < 0 && FD.more) continue;
    merged.splice(index < 0 ? merged.length : index, 0, {kind:"checkpoint", id:c.id, t:c.at, run:ST.state.run, n:"saved-" + c.id});
  }
  return merged;
}
function renderFeed() {
  fdState = feedStateKey();
  const sec = $("#feedsec"), box = $("#feed");
  sec.hidden = false;
  fillSelect($("#f-team"), "All teams", FD.teams.map(t => [t, teamName(t)]));
  setRecordLayout(!Object.keys(FD.milestones).length);
  fillSelect($("#f-ms"), "All milestones", Object.entries(FD.milestones).map(([id, t]) => [id, `${id} ${t}`]));
  const count = SNAP ? 0 : FD.new_count ?? FD.entries.filter(e => e.t > fdSeen).length;
  const badge = $("#feed-new");
  badge.hidden = !count;
  badge.textContent = count ? `${count} new` : "";
  $("#feed-read").hidden = !count;
  const scroller = $("#ev-activity"), top = scroller.scrollTop;
  const checkpoints = $("#f-kind").value === "checkpoints";
  $("#feed-checkpoints").setAttribute("aria-pressed", String(checkpoints));
  $("#feed-checkpoints").title = checkpoints ? "Return to all activity" : "Show checkpoints and rollbacks";
  const selected = ["#f-team","#f-kind","#f-ms"].map(id => $(id)).filter(el => el.value);
  const filtered = selected.length > 0;
  $("#feed-clear").hidden = !filtered;
  $("#feed-filter").textContent = filtered && !(checkpoints && selected.length === 1)
    ? "Filter · " + selected.map(el => el.value === $("#f-ms").value ? el.value : el.selectedOptions[0]?.textContent).join(" · ") : "Filter";
  const visible = feedRows();
  box.innerHTML = FD.cursor_missing ? '<p class="hint">This entry is no longer in the available history.</p>' :
    visible.length ? visible.map(entryHtml).join("")
    : `<div class="hint">${FD.total ? "Nothing matches these filters." : "Nothing yet. Each step, checkpoint, question and decision appears here as it happens."}</div>`;
  if (SNAP) box.insertAdjacentHTML("afterbegin",
    `<div class="hint">This snapshot includes ${FD.total} public entries${FD.truncated ? " from the latest 500 events" : ""}.</div>`);
  if (FD.matching > FD.entries.length && FD.entries.length) {
    box.insertAdjacentHTML("afterbegin", `<div class="row feed-controls"><span class="hint">${FD.offset+1}–${FD.offset+FD.entries.length} of ${FD.matching}</span>
      ${FD.newer ? '<button type="button" class="link" data-feed-newer>Show newer</button>' : ""}</div>`);
  }
  if (FD.timeline_warning) box.insertAdjacentHTML("afterbegin", `<p class="note">${esc(FD.timeline_warning)}</p>`);
  markTerms(box);
  syncAdviceLinks(box);
  scroller.scrollTop = top;
  const more = $("#feed-more");
  more.hidden = !FD.more || !FD.entries.length;
  more.textContent = "Show older";
  $("#feed-less").hidden = !fdPage;
  $("#feed-less").textContent = "Back to latest";
  for (const d of box.querySelectorAll("details[data-open]")) d.ontoggle = () => { d.open ? fdOpen.add(d.dataset.open) : fdOpen.delete(d.dataset.open); };
}

const msChip = (id) => id ? `<button class="link mschip" data-xms="${esc(id)}" title="${esc(FD?.milestones?.[id] || id)}">${esc(id)}</button>` : "";
const det = (key, summary, body) => `<details data-open="${esc(key)}"${fdOpen.has(key) ? " open" : ""}><summary>${summary}</summary>${body}</details>`;
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
function longProse(key, text, opts) {
  if (!text) return "";
  const long = text.length > 700 || text.split("\n").length > 12;
  return `<div class="prose fsum${long && !fdOpen.has(key) ? " clamp" : ""}">${md(text, opts)}</div>`
    + (long ? `<button class="quiet more-btn" data-fmore="${esc(key)}">${fdOpen.has(key) ? "Show less" : "Show all"}</button>` : "");
}
function recordLineText(line) {
  const m = /^(CLAIM_NEW|CLAIM_EVIDENCE|CLAIM_STATUS|MILESTONE_STATUS|MILESTONE_NOTE|MILESTONE_CHECK|FINDING_SET|FINDING_WHY|FINDING_CLAIMS|FINDING_DROP|CAPABILITY_STATUS|CAPABILITY_APPROACH)\s*:\s*(.*)$/.exec(String(line).trim());
  if (!m) return line;
  const k = m[1], p = m[2].split(/\s*:\s*/);
  if (k === "CLAIM_NEW") return `New claim for ${p[0]}: ${p.slice(2).join(": ")}`;
  if (k === "CLAIM_EVIDENCE") return `Evidence for ${p[0]}: ${p.length > 2 ? `${p.slice(2).join(": ")} (${p[1]})` : p[1]}`;
  if (k === "CLAIM_STATUS") return `Mark ${p[0]} ${p[1] || ""}${p.length > 2 ? ": " + p.slice(2).join(": ") : ""}`;
  if (k === "MILESTONE_NOTE") return `Note on ${p[0]}: ${p.slice(1).join(": ")}`;
  if (k === "MILESTONE_CHECK") return `${p[0]} criterion #${p[1]} → ${p[2] || ""}${p.length > 3 ? ": " + p.slice(3).join(": ") : ""}`;
  if (k === "FINDING_SET") return `Finding ${p[1]} (${p[0]}): ${p.slice(2).join(": ")}`;
  if (k === "FINDING_WHY") return `Why ${p[0]} matters: ${p.slice(1).join(": ")}`;
  if (k === "FINDING_CLAIMS") return `Link ${p[0]} to claims ${p.slice(1).join(": ")}`;
  if (k === "FINDING_DROP") return `Drop finding ${p[0]}: ${p.slice(1).join(": ")}`;
  if (k === "CAPABILITY_STATUS") return `Capability ${p[0]} → ${p[1] || ""}${p.length > 2 ? ": " + p.slice(2).join(": ") : ""}`;
  if (k === "CAPABILITY_APPROACH") return `Capability ${p[0]} approach: ${p.slice(1).join(": ")}`;
  return `Set ${p[0]} to ${p[1] || ""}${p.length > 2 ? ": " + p.slice(2).join(": ") : ""}`;
}
function assignmentHtml(a) {
  if (!a) return "";
  const label = a.kind === "expected" ? "Expected before this step" : "Assignment context";
  return `<h4>${label}</h4><p>${esc(teamText(a.excerpt))}</p>
    ${SNAP ? "" : `<button class="link" data-assignment="${esc(a.file)}" data-sha="${esc(a.sha256)}" aria-expanded="false">Original assignment</button>`}`;
}
document.addEventListener("click", async e => {
  const b = e.target.closest("[data-assignment]");
  if (!b) return;
  if (b.getAttribute("aria-expanded") === "true") {
    b.nextElementSibling?.remove(); b.setAttribute("aria-expanded", "false"); return;
  }
  const repo = SEL;
  b.disabled = true;
  const source = await get("/api/assignment?" + new URLSearchParams({repo, file: b.dataset.assignment, sha256: b.dataset.sha})).catch(() => null);
  b.disabled = false;
  if (SEL !== repo || !b.isConnected) return;
  b.setAttribute("aria-expanded","true");
  const contents = source?.text ? md(source.text, {verbatim:true}) : "<p>The original is unavailable. Only the saved excerpt remains.</p>";
  b.insertAdjacentHTML("afterend", `<div class="prose x-inline">${contents}</div>`);
});

function poeMiniHtml(poe) {
  if (!poe || !poe.length) return "";
  return `<div class="poe-strip">${poe.map(p => `<div class="poe-card">
    <div class="poe-id"><button class="link" data-xexp="${esc(p.id)}"><code>${esc(p.id)}</code></button></div>
    ${p.review_status === "disputed" ? '<div class="note">A reviewer challenged this measurement.</div>' : ""}
    ${(p.planner_citations || []).map(c => `<button class="link" data-xhyp="${esc(c.id)}" data-revision="${esc(c.eid || "")}">${c.retrospective ? "Retrospective link to" : "Cited by"} ${esc(c.id)}${c.checkpoint != null ? " at c" + esc(c.checkpoint) : ""}</button>`).join(" ")}
    <div class="poe-cols">
      ${p.hypothesis ? `<div><span class="poe-lbl">Working hypothesis</span><div>${esc(p.hypothesis)}</div></div>` : ""}
      ${p.expected ? `<div><span class="poe-lbl">${p.mode === "exploration" ? "Expected (informal)" : "Predicted"}</span><div>${esc(p.expected)}</div></div>` : ""}
      ${p.metrics || p.notes ? `<div><span class="poe-lbl">Observed</span><div>${p.metrics ? `<code>${esc(p.metrics)}</code>` : ""}${p.notes ? ` ${esc(p.notes)}` : ""}</div></div>` : ""}
    </div></div>`).join("")}</div>`;
}

function receiptLabel(r) {
  if (!r) return "outcome unavailable";
  if (r.outcome === "pending") return "pending";
  return r.outcome + " at c" + r.checkpoint + (r.reason ? " · " + r.reason : "");
}
function skippedEdits(e) {
  return (e.outcomes || []).filter(o => o.outcome === "skipped").map(o =>
    `<p class="note">Skipped ${esc(recordLineText(o.line))} · ${esc(o.reason)}</p>`).join("");
}
const CP_ASSESS = {
  ON_TRACK: ["on track", "ok"],
  DRIFTING: ["drifting", "warn"],
  STUCK: ["stuck", "bad"],
  OFF_TRACK: ["off track", "bad"],
  NEEDS_HUMAN: ["asked you", "warn"],
  UNAVAILABLE: ["unavailable", "bad"],
  SKIPPED: ["skipped", "bad"],
};
function critiqueHtml(info, file = "") {
  if (!info || info.outcome === "skipped") return "";
  const result = {approved: "Approved", revised: "Plan revised", revised_partial: "Some objections overruled",
    overruled: "Planner kept the plan", error_skipped: "Review unavailable · draft kept",
    revision_failed_kept_draft: "Revision failed · draft kept"}[info.outcome];
  if (!result) return "";
  const title = `Plan Critic · ${result}`;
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

// Only a matching event in the current controller's checkpoint list can supply live files and actions.
function liveCheckpoint(e) {
  if (e.rolled_back || !ST?.running || ST.state.run !== e.run) return null;
  return ST.state.checkpoint_list?.find(c => c.id === e.id && (c.feed_n ?? "saved-" + c.id) === e.n);
}
function checkpointData(e, live = liveCheckpoint(e)) {
  const teams = Object.entries(e.teams || {}).map(([id, w]) => ({id, ...(typeof w === "string" ? {workstream: w} : w),
    milestone_title: FD?.milestones?.[w?.milestone]}));
  const reviews = Object.entries(e.assessments || {}).map(([k, verdict]) => {
    const [team, role] = k.includes(".") ? k.split(".") : ["t1", k];
    return {team, role, verdict};
  });
  return {...e, ...live, digest: e.digest || live?.digest, teams: live?.teams?.length ? live.teams : teams,
    reviews: live?.reviews?.length ? live.reviews : reviews, record: e.record?.length ? e.record : live?.record,
    merge_notes: e.merge_notes?.length ? e.merge_notes : live?.merge_notes};
}
async function toggleCheckpointReport(button) {
  const cp = button.closest(".cp-body"), repo = SEL;
  const previous = cp.querySelector(".cp-report");
  const closing = button.getAttribute("aria-expanded") === "true";
  previous?.remove();
  cp.querySelectorAll("[data-cp-report]").forEach(b => b.setAttribute("aria-expanded", "false"));
  if (closing) return;
  const ref = button.dataset.cpReport;
  button.setAttribute("aria-expanded","true");
  const block = document.createElement("div");
  block.className = "cp-report x-inline";
  block.textContent = "Loading report…";
  (button.closest(".cp-acts,.cp-sec") || button).after(block);
  const r = await get("/api/preview?" + new URLSearchParams({repo, kind:"file", ref})).catch(() => null);
  if (repo !== SEL || !block.isConnected) return;
  if (!r?.content) { block.textContent = "This report is unavailable."; return; }
  block.innerHTML = `<div class="hint">${esc(ref.split("/").pop())}</div>`
    + (r.markdown ? `<div class="prose">${md(r.content, {repo, base:ref.replace(/[^/]*$/, ""), verbatim:true})}</div>`
       : `<pre>${esc(r.content)}</pre>`)
    + (r.truncated ? '<p class="hint">Showing the first 60 KB.</p>' : "");
}
function checkpointHtml(e, isNew, key, time) {
  const live = liveCheckpoint(e), c = checkpointData(e, live), id = cpName(c.id);
  const {teams, reviews: revs, record: rec = [], experiments: exps = [], merge_notes: merges = []} = c;
  const headline = c.headline || (c.digest || "").split("\n").find(l => l.trim() && !l.startsWith("#"))?.replace(/[*_`]/g, "");
  const sumBits = [
    c.steps ? plural(c.steps, "step") : "",
    exps.length ? plural(exps.length, "experiment") : "",
    rec.length ? plural(rec.length, "record update") : "",
  ].filter(Boolean).join(" · ");
  const actBits = [
    c.steps ? plural(c.steps, "step") : "",
    c.commits ? plural(c.commits, "commit") : "",
    c.swarms ? plural(c.swarms, "swarm round") : "",
  ].filter(Boolean).join(" · ");
  const multiRevTeams = new Set(revs.map(r => r.team).filter(Boolean)).size > 1;
  const revHtml = revs.length ? `<div class="cp-sec"><div class="cp-sec-h">Reviews</div><div class="cp-revs">${revs.map(r => {
    const [vTxt, vCls] = CP_ASSESS[r.verdict] || [r.verdict ? String(r.verdict).toLowerCase() : "report", ""];
    const lbl = `${(multiRevTeams || r.team !== "t1") && r.team ? teamName(r.team) + " " : ""}${nice[r.role] || r.role}: ${vTxt}`;
    return r.file
      ? `<button type="button" class="cp-rev-pill ${vCls}" data-cp-report="${esc(r.file)}" title="Open ${esc(r.file)}">${esc(lbl)}</button>`
      : `<span class="cp-rev-pill ${vCls}">${esc(lbl)}</span>`;
  }).join("")}</div></div>` : "";
  const actHtml = (actBits || exps.length) ? `<div class="cp-sec"><div class="cp-sec-h">Activity leading in</div><div class="cp-act-line">
    ${actBits ? `<span>${esc(actBits)}</span>` : ""}
    ${exps.length ? `<span class="cp-exps">${actBits ? "· " : ""}Experiments: ${exps.map(eid => `<button type="button" class="link" data-xexp="${esc(eid)}"><code>${esc(eid)}</code></button>`).join(" ")}</span>` : ""}
  </div></div>` : "";
  const teamsHtml = teams.length ? `<div class="cp-sec"><div class="cp-sec-h">Plan set at ${esc(id)}</div><ul class="cp-list">${teams.map(t => {
    const ms = t.milestone ? `<button type="button" class="link mschip" data-xms="${esc(t.milestone)}" title="${esc(t.milestone_title || "")}">${esc(t.milestone)}${t.milestone_title ? " " + esc(t.milestone_title) : ""}</button>` : "";
    const nw = t.new_directive ? `<span class="cp-tag">new directive</span>` : "";
    return `<li><span class="fteam">${esc(teamName(t.id))}</span> <span title="${esc(t.workstream || "")}">${esc(teamText(t.plain || t.workstream || "no workstream"))}</span> ${ms} ${nw}</li>`;
  }).join("")}</ul></div>` : "";
  const recHtml = skippedEdits(c) + (rec.length ? `<div class="cp-sec"><div class="cp-sec-h">Record updates · ${rec.length} ${c.outcomes?.length ? "applied" : "reported"}</div><ul class="cp-list cp-rec">${rec.map(l => `<li>${esc(recordLineText(l))}</li>`).join("")}</ul></div>` : "");
  const mergeHtml = merges.length ? `<div class="cp-sec"><div class="cp-sec-h">Merge notes</div><ul class="cp-list hint">${merges.map(n => `<li>${esc(teamText(n))}</li>`).join("")}</ul></div>` : "";
  const reportBtn = live?.planner_file ? `<button type="button" class="quiet" data-cp-report="${esc(live?.planner_file)}" title="Open ${esc(live?.planner_file)}">Planner report</button>` : "";
  return `<article class="fe cp${isNew}" data-event="event:${esc(e.n)}" data-run="${esc(e.run || "")}" data-cp-key="${esc(e.id)}">
    <details class="cp-item" data-cp="${esc(id)}" data-open="${esc(key)}"${fdOpen.has(key) ? " open" : ""}>
    <summary class="cp-sum">
      <span class="cp-sum-main">
        <span class="cp-sum-top">
          <strong class="cp-id">Checkpoint ${esc(id)}</strong>
          ${revs.some(r => ["STUCK","OFF_TRACK","DRIFTING"].includes(r.verdict)) ? '<span class="vpill warn">Review concern</span>' : ""}
          ${!e.rolled_back && c.plan === "COMPLETE" ? `<span class="spill good">Objective met</span>` : ""}
          <span class="grow"></span>
          ${time}
        </span>
        ${(headline || sumBits) ? `<span class="cp-sum-sub">
          ${headline ? `<span class="cp-head-txt">${esc(teamText(headline))}</span>` : ""}
          ${!headline && sumBits ? `<span class="cp-sum-meta">${esc(sumBits)}</span>` : ""}
        </span>` : ""}
      </span>
    </summary>
    <div class="cp-body">
      ${c.reason ? `<span class="cp-reason">${esc(teamText(c.reason))}</span>` : ""}
      ${e.strategy_changed ? '<strong>Why the research plan changed</strong>' : ""}
      ${c.digest ? `<div class="prose cp-digest">${md(c.digest)}</div>` : `<p class="hint cp-empty">No planner summary was recorded for this checkpoint.</p>`}
      ${e.rolled_back ? "" : adviceLink(`cp:${e.run}:${c.id}`)}
      ${actHtml}${critiqueHtml(c.plan_critique, live?.critique_file)}${revHtml}${teamsHtml}${recHtml}${mergeHtml}
      <div class="cp-acts">
        <div class="cp-acts-l">
          ${reportBtn}
          <button type="button" class="quiet" data-ask="checkpoint" data-askid="event:${esc(e.n)}">Ask Advisor</button>
        </div>
        ${live?.tag && !SNAP ? (live.rollback_eligible && (live.event_id || "") === (e.event_id || "") ?
          `<button type="button" class="quiet cp-rb" data-rollback="${esc(id)}" data-run="${esc(e.run)}" data-event-id="${esc(e.event_id || "")}" title="Git tag: ${esc(c.tag)}">Roll back to here</button>` :
          `<span class="hint">${esc(live.rollback_problem || "Review the checkpoint in the current run.")}</span>`) : ""}
      </div>
    </div>
  </details></article>`;
}

function entryHtml(e, inStory = false) {
  const isNew = inStory !== true && e.t > fdSeen ? " new" : "", key = "e" + (e.event_ref || e.n);
  const time = (e.rolled_back ? '<span class="hint">Rolled back</span>' : "")
    + `<span class="ftime">${esc(fdWhen(e.t))}</span>`;
  switch (e.kind) {
    case "step": {
      const st = STEP_STATUS[e.status] || "";
      const progress = ({measurement: "Measured", preparation: "Preparation", launch: "Experiment launched",
        blocked: "Blocked", unclassified: "Unclassified"})[e.exploration_progress];
      const v = Object.entries(e.verdicts || {}).filter(([, x]) => x && x !== "OK").map(([r, x]) => {
        const [w, c] = VERDICT[x] || [String(x).toLowerCase(), ""]; return `<span class="vpill ${c}">${esc(nice[r] || r)}: ${esc(w)}</span>`; }).join("");
      const single = e.single_reviewed || Object.values(e.verdicts || {}).some(x => ["SKIPPED", "MISSING", "UNAVAILABLE"].includes(x));
      if (e.in_story && !e.rolled_back && inStory !== true) {
        const title = e.plain || e.workstream;
        const gist = String(e.summary || st || "").replace(/^\s*---+\s*|\s*---+\s*$/g, "").replace(/\s*\n\s*/g, " ");
        return `<article class="fe step${isNew}" data-event="event:${e.n}" data-run="${esc(e.run || "")}" data-step-key="${esc(e.team)}:${esc(e.step)}">
          <div class="fhead"><button class="link" data-story-step="${esc(e.event_ref)}" data-from-activity>Step ${esc(e.step)}</button>
          <span class="fteam">${esc(teamName(e.team))}</span><span class="ws">${esc(teamText(title || ""))}</span>${time}</div>
          ${v || single || e.result_conflicts?.length ? `<div class="f-alert">${v || "Review incomplete or measurements in dispute"}</div>` : ""}
          <div class="activity-gist">${mdInline(gist)}</div></article>`;
      }
      const res = e.results || [], com = e.commits || [], rec = e.record || [];
      const bits = [com.length && plural(com.length, "commit"), res.length && plural(res.length, "experiment"), rec.length && plural(rec.length, "change") + " to the record"].filter(Boolean);
      const reviews = Object.entries(e.objections || {}).filter(([, items]) => items.length).map(([role, items]) =>
        `<h4>${esc(nice[role] || role)} review${e.corrections?.[role] ? " · resolved at step " + esc(e.corrections[role]) : ""}</h4><ul class="flist">${items.map(s => `<li>${esc(s)}</li>`).join("")}</ul>`).join("");
      const title = teamText(e.plain || e.workstream || "");
      const meta = [e.mode, progress, st].filter(Boolean);
      const shown = new Set((e.poe || []).map(p => p.id));
      const other = res.filter(r => !shown.has(typeof r === "string" ? r : r.id));
      const detail = [
        meta.length ? `<div class="hint">${esc(meta.join(" · "))}</div>` : "",
        reviews, assignmentHtml(e.assignment),
        e.poe?.length ? `<h4>Predictions and measurements</h4>${poeMiniHtml(e.poe)}` : "",
        bits.length ? `<h4>${bits.join(" · ")}</h4>
          ${com.length ? `<ul class="flist">${com.map(c => { const sha = c.slice(0, 7); return `<li><button class="link" data-preview-commit="${esc(sha)}"><code>${esc(sha)}</code></button> ${esc(c.slice(8))}</li>`; }).join("")}</ul>` : ""}
          ${other.length ? `<ul class="flist">${other.map(r => { const id = typeof r === "string" ? r : r.id; return `<li>Experiment <button class="link" data-xexp="${esc(id)}"><code>${esc(id)}</code></button>${r && r.hypothesis ? ` <span class="hint">hypothesis:</span> ${esc(r.hypothesis)}` : ""}${r && r.metrics ? ` <span class="hint">measured:</span> <code>${esc(typeof r.metrics === "string" ? r.metrics : JSON.stringify(r.metrics))}</code>` : ""}</li>`; }).join("")}</ul>` : ""}
          ${rec.length ? `<ul class="flist">${rec.map((l,i) => `<li>${esc(recordLineText(l))} <span class="hint">(${esc(receiptLabel(e.receipts?.[i]))})</span></li>`).join("")}</ul>` : ""}
          ${!e.rolled_back && (com.length || res.length) ? `<div style="margin-top:4px"><button type="button" class="quiet" data-code="step" data-codeid="${esc(e.team + ":" + e.step)}">View step code</button></div>` : ""}` : ""
      ].join("");
      return `<article class="fe step${isNew}" data-event="event:${e.n}" data-run="${esc(e.run || "")}" data-step-key="${esc(e.team)}:${esc(e.step)}">
        <div class="fhead"><strong>Step ${esc(e.step)}</strong><span class="fteam">${esc(teamName(e.team))}</span>
          ${title && e.summary && title !== e.summary ? `<span class="ws">${esc(title)}</span>` : ""}
          ${msChip(e.milestone)}${e.status === "WAITING" ? '<span class="hint">Job launched</span>' : ""}${time}</div>
        ${single || v ? `<div class="f-alert">${v || "Only one review completed"}</div>` : ""}
        ${e.result_conflicts?.length ? `<div class="f-alert">Unclear ownership or conflicting measurements. Withheld ${esc(e.result_conflicts.join(", "))} from this step’s results.</div>` : ""}
        ${inStory === true ? `<div class="prose fsum">${md(e.summary || title)}</div>` : longProse(key, e.summary || title)}
        ${e.science_note ? `<div class="f-science"><strong>Science review</strong> ${md(e.science_note)}</div>` : ""}
        ${e.rolled_back ? "" : adviceLink(`step:${e.run}:${e.team}:${e.step}`)}
        ${detail || !SNAP ? det(key + "d", "Step details", `<div class="feed-detail">${detail}${askBtn("step", e.n)}</div>`) : ""}
      </article>`;
    }
    case "checkpoint": return checkpointHtml(e, isNew, key, time);
    case "question": {
      const open = ST && ST.running && ST.state.run === e.run && (ST.state.pending || []).some(q => q.id === e.id);
      const th = e.thread || [];
      return `<article class="fe ask${isNew}"><div class="fhead"><strong>${esc(whoIs(e.agent))} asked you</strong><span class="qid">${esc(e.id)}</span>${msChip(e.milestone)}${time}</div>
        ${longProse(key, e.question)}
        ${th.length ? det(key + "t", plural(th.filter(m => m.who === "you").length, "follow-up"), th.map(m => `<div class="m ${m.who === "you" ? "me" : ""}"><div class="who"><strong>${m.who === "you" ? "You" : esc(whoIs(m.who))}</strong></div><div class="prose">${md(m.text, {verbatim: m.who === "you"})}</div></div>`).join("")) : ""}
        ${e.answer !== undefined ? `<div class="fanswer"><strong>You answered</strong> <span class="hint">${esc(fdWhen(e.answered_t))}</span><div class="prose">${md(e.answer, {verbatim: true})}</div></div>`
          : e.returned_to_agent ? `<div class="hint">No-ask returned this decision to the agent.</div>`
          : open ? `<div class="hint">Waiting for your answer, in Command Center.</div>` : `<div class="hint">Settled in its terminal, or the run stopped first.</div>`}
      </article>`;
    }
    case "answer":
      return `<article class="fe ask${isNew}"><div class="fhead"><strong>You answered ${esc(e.id)}</strong> <span class="hint">to ${esc(whoIs(e.agent))}</span>${time}</div><div class="prose">${md(e.answer, {verbatim: true})}</div></article>`;
    case "proposal":
      return `<article class="fe dec${isNew}"><div class="fhead"><strong>The planner proposed changing the milestones</strong><span class="qid">${esc(e.id)}</span>${time}</div>${longProse(key, e.why)}</article>`;
    case "proposal_decided":
      return `<article class="fe dec${isNew}"><div class="fhead"><strong>You ${e.approved ? "approved" : "rejected"} milestone proposal ${esc(e.id)}</strong> ${esc(receiptLabel(e.receipts?.[0]))}${time}</div>${e.why ? `<p>${esc(e.why)}</p>` : ""}</article>`;
    case "human_change":
      return `<article class="fe dec${isNew}"><div class="fhead"><strong>You requested a record change</strong>${time}</div><p>${esc(recordLineText(e.line))} <span class="hint">(${esc(receiptLabel(e.receipts?.[0]))})</span></p></article>`;
    case "order_fired":
      return `<article class="fe dec${isNew}"><div class="fhead"><strong>Watchpoint ${esc(e.id)} fired</strong>${time}</div><p>${esc(String(e.text || "").replace(" → ", ", then "))}${e.why ? ` <span class="hint">Why: ${esc(e.why)}</span>` : ""}</p></article>`;
    case "slides": {
      const bc = e.belief_changes || [];
      const parts = [
        bc.length && `${bc.length} belief${bc.length === 1 ? "" : "s"} changed`,
        (e.added || []).length && `new: ${e.added.join(", ")}`,
        !bc.length && (e.changed || []).length && `changed ${e.changed.join(", ")}`,
        (e.removed || []).length && `removed ${e.removed.join(", ")}`,
      ].filter(Boolean);
      const bList = bc.length
        ? `<ul class="flist">${bc.map(b => `<li><span class="sl-was">${esc(b.was || "")}</span> → <strong>${esc(b.now || "")}</strong></li>`).join("")}</ul>`
        : "";
      return `<article class="fe dec${isNew}"><div class="fhead"><button class="link" data-slopen="${esc(e.v)}">Slides updated</button><span class="hint">Version ${esc(e.v)}</span>${time}</div>
        ${(e.requests || []).length ? `<p><span class="hint">You asked:</span> ${e.requests.map(esc).join("; ")}</p>` : ""}
        ${bList}
        ${parts.length ? `<p class="hint">${esc(parts.join("; "))}</p>` : ""}</article>`;
    }
    case "swarm": {
      const dec = String(e.decision || "").toUpperCase();
      const decLabel = dec === "PROMOTE"
        ? (e.winner === "synth" && (e.synthesized_from || []).length
          ? `Promoted hybrid (${e.synthesized_from.map(swarmSlotName).join(" + ")})`
          : `Promoted ${swarmSlotName(e.winner)}`)
        : dec === "SYNTHESIZE" ? `Synthesizing ${(e.synthesized_from || []).map(swarmSlotName).join(" + ")}`
        : dec === "NEXT_ROUND" ? `Advancing to round ${(Number(e.round) || 1) + 1}`
        : dec === "NO_WINNER" ? "No winner"
        : dec || "Completed";
      const decCls = dec === "PROMOTE" ? "good" : dec === "NO_WINNER" ? "warn" : "";
      const cands = e.candidates || [];
      const tbl = cands.length ? `<table class="swarm-tbl"><thead><tr><th>Approach</th><th>Model</th><th>Result</th><th>Review</th></tr></thead><tbody>${cands.map(c => {
        const revBits = [c.bug_note ? `Bugs: ${c.bug_note}` : "", c.science_note ? `Science: ${c.science_note}` : ""].filter(Boolean).join(" · ");
        const resBits = [c.status && c.status !== "ready" ? c.status : "", c.metrics || ""].filter(Boolean).join(" — ");
        return `<tr class="${c.chosen ? "chosen" : ""}">
          <td><strong>${esc(swarmSlotName(c.slot))}</strong>${c.approach ? ` <span class="hint">${esc(c.approach)}</span>` : ""}</td>
          <td class="hint">${esc(c.model || "")}</td>
          <td>${esc(resBits || "—")}</td>
          <td class="hint">${esc(revBits || "—")}</td>
        </tr>`;
      }).join("")}</tbody></table>` : "";
      const commitBtn = e.promoted_commit
        ? `<button class="link" data-preview-commit="${esc(e.promoted_commit)}"><code>${esc(e.promoted_commit.slice(0, 7))}</code></button>`
        : "";
      return `<article class="fe swarm${isNew}" data-event="event:${esc(e.n)}" data-swarm-key="${esc(e.swarm_id || "")}:${esc(e.round || 1)}"><div class="fhead"><span class="fteam">${esc(teamName(e.team))}</span><strong>Swarm Round ${esc(e.round || 1)}/${esc(e.max_rounds || 1)}</strong>
          <span class="ws" title="${esc(e.workstream || "")}">${esc(e.goal || e.workstream || "")}</span>${msChip(e.milestone)}<span class="spill ${decCls}">${esc(decLabel)}</span>${commitBtn}${time}${askBtn("swarm", e.n)}</div>
        ${longProse(key, e.summary)}
        ${tbl}
      </article>`;
    }
    case "rollback":
      return `<article data-event="event:${esc(e.n)}" class="fe cp${isNew}"><div class="fhead"><span class="cpmark">Rolled back to ${esc(cpName(e.to))}</span><span class="hint">the work after it is kept under git tags</span>${e.recovery ? `<span>${esc(e.displaced)} decisions saved in <code>${esc(e.recovery)}</code>. ${esc(e.jobs)} external jobs may still be running.</span>` : ""}${time}</div></article>`;
  }
  return "";
}

function showFilters(open) {
  $("#feed-filters").hidden = !open;
  $("#feed-filter").setAttribute("aria-expanded", String(open));
}
$("#feed-filter").onclick = () => showFilters($("#feed-filters").hidden);
$("#feed-clear").onclick = () => {
  $("#f-team").value = $("#f-kind").value = $("#f-ms").value = "";
  $("#f-query").value = "";
  filterFeed();
};
let activityTimer;
$("#f-query").oninput = () => { clearTimeout(activityTimer); activityTimer = setTimeout(filterFeed, 180); };
function filterFeed() { fdPage = ""; fdJump = null; loadFeed(true); }
for (const id of ["#f-team", "#f-kind", "#f-ms"]) $(id).onchange = filterFeed;
$("#feed-checkpoints").onclick = () => {
  showFilters(false);
  $("#f-team").value = $("#f-ms").value = "";
  $("#f-kind").value = $("#f-kind").value === "checkpoints" ? "" : "checkpoints";
  filterFeed();
};
$("#feed-more").onclick = () => { if (FD?.more) showFeedPage("before", FD.entries.at(-1).event_ref); };
$("#feed-less").onclick = () => { filterFeed(); $("#ev-activity").scrollTop = 0; };
$("#feed-read").onclick = () => { if (FD && FD.entries.length) { fdSeen = Math.max(fdSeen, FD.newest || FD.entries[0].t); store.set("feedSeen:" + SEL, fdSeen); } loadFeed(true); };
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-feed-newer]")) return showFeedPage("after", FD.entries[0].event_ref);
  const ref = e.target.closest("[data-feed-ref]")?.dataset.feedRef;
  if (ref) return openFeedEvent(ref);
  const o = e.target.closest("[data-slopen]"); if (o) { setView("slides"); return; }
  const b = e.target.closest("[data-fmore]"); if (!b) return;
  const k = b.dataset.fmore; fdOpen.has(k) ? fdOpen.delete(k) : fdOpen.add(k); renderFeed();
});
setInterval(() => { if ((inStoryProgress() || inEvidenceActivity()) && !window.SSE_OK && !SNAP) refreshTimeline(); }, 4000);
