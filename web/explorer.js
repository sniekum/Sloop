// The Explorer tab: where the project stands by its scientific objective, milestones, findings, claims, and experiments.
// Data comes from /api/record (files only, so it works when no loop is running); decisions go through the loop.

let XP = null, xpSig = "", xpRepo = null, xpSel = null, xpOpen = new Set(), xpLoading = false, xpPendingForce = false,
    xpExpLimit = 30, xpExpKind = "all", xpExpHyp = "all", xpExpFilter = "all", xpExpView = "cards", xpExpMode = "all", xpExpMs = "all", xpExpTeam = "all",
    xpExpQuery = "", xpExpSort = {col: "", dir: "desc"}, xpExpCompare = [],
    xpTopQuery = "", xpTopStatus = "all", xpTopProv = "all", xpTopMs = "all";
const MS_STATUS = {planned: "Planned", active: "Active", done: "Done", blocked: "Blocked", dropped: "Dropped"};
const CAP_STATUS = {planned: "Planned", partial: "Partial", done: "Validated", blocked: "Blocked", dropped: "Dropped"};
const CL_STATUS = {proposed: "Proposed", supported: "Supported", contested: "Contested", refuted: "Refuted", retracted: "Retracted"};
const HYP_STATUS = {favored: "Favored", active: "Active", weakened: "Weakened", falsified: "Falsified", inconclusive: "Inconclusive", abandoned: "Abandoned"};
const SUB_STATUS = {scheduled: "Scheduled", active: "In progress", done: "Done", replaced: "Replaced by newer work", ended: "Ended"};
const FS = {established: "Established", emerging: "Emerging", in_question: "In question", unsupported: "No support yet", dropped: "Dropped", new: "New"};
const FS_HELP = {established: "Every claim it rests on is supported.", emerging: "Some of the claims it rests on are still only proposed.",
                 in_question: "A claim it rests on is contested or refuted.", unsupported: "No live claim under it yet."};
const BADGE_HELP = {
  "pre-registered": "An experiment behind it stated its hypothesis and expected result before running.",
  "independently reviewed": "A different agent than the one who proposed it marked it supported.",
  "replicated": "An independent science reviewer verified a concordant repeat on two distinct current experiments.",
};
const when = (t) => t ? new Date(t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}) : "";
function whoName(by) {
  if (!by || by === "human") return "You";
  if (by === "import") return "Imported from the project's documents";
  if (by === "planner") return "The planner";
  const [team, role] = by.split("-");
  return `${nice[role] || role} (${teamName(team)})`;
}
const where = (h) => h.checkpoint !== undefined && h.checkpoint !== null ? ` at checkpoint c${String(h.checkpoint).padStart(2, "0")}`
  : h.step ? ` in step ${h.step}` : "";
const pill = (cls, text, help) => `<span class="pill ${cls}"${help ? ` tabindex="0" data-tip="${esc(help)}" data-tip-title="${esc(text)}"` : ""}>${esc(text)}</span>`;
const running = () => !!(ST && ST.running);
const STATUS_ECHO_RE = /^(?:(?:status\s*:\s*)?(?:supported|contested|refuted|proposed|retracted|established|emerging|in\s+question|met|partly\s+met|partially\s+met|not\s+yet|no\s+longer\s+needed|done|active|planned|blocked))(?:\s*[:—–\-]\s*|\.\s+|\s+because\s+)/i;
const BARE_STATUS_RE = /^(?:supported|contested|refuted|proposed|retracted|established|emerging|in\s+question|met|partly\s+met|not\s+yet|no\s+longer\s+needed)\.?$/i;
function stripStatusPrefix(text) {
  const s = String(text || "").replace(/\s+/g, " ").trim();
  if (!s || BARE_STATUS_RE.test(s)) return "";
  const out = s.replace(STATUS_ECHO_RE, "").trim();
  return out && out !== s ? out[0].toUpperCase() + out.slice(1) : out;
}

async function loadExplorer(force = false) {
  if (!SEL) return;
  if (xpLoading) { if (force) xpPendingForce = true; return; }
  xpLoading = true;
  xpPendingForce = false;
  try {
    const want = SEL, seq0 = typeof modelSaveSeq !== "undefined" ? modelSaveSeq : 0;
    const r = await get("/api/record?repo=" + encodeURIComponent(SEL));
    if (want !== SEL || !r || r.ok === false) return;
    if (typeof modelSaveSeq !== "undefined" && modelSaveSeq !== seq0 && r.plain && MODEL_CAT && MODEL_CAT.values) {
      if ("PLAIN_MODEL" in MODEL_CAT.values) r.plain.model_configured = MODEL_CAT.values.PLAIN_MODEL;
      if ("PLAIN_REVIEW_MODEL" in MODEL_CAT.values) r.plain.review_configured = MODEL_CAT.values.PLAIN_REVIEW_MODEL;
      xpPendingForce = true;
    }
    if (xpRepo !== SEL) {
      xpRepo = SEL; xpSel = store.get("xp:" + SEL, null); xpOpen = new Set();
      xpExpView = xpExpFocus ? "cards" : store.get("xpExpView:" + SEL, "cards");
      xpExpLimit = 30; xpExpKind = xpExpHyp = xpExpFilter = xpExpMode = "all"; xpExpMs = "all"; xpExpTeam = "all"; xpExpQuery = "";
      xpExpSort = {col: "", dir: "desc"}; xpExpCompare = [];
      xpTopQuery = ""; xpTopStatus = "all"; xpTopProv = "all"; xpTopMs = "all";
      force = true;
    }
    const sig = JSON.stringify(r) + running();
    if (!force && sig === xpSig) return;
    xpSig = sig; XP = r;
    setRecordLayout(!XP.milestones?.length);
    if (XP.on) {
      setGlossary(SEL, XP.goals || "");
      XP.findings = XP.findings || {};
      XP.capabilities = XP.capabilities || [];
      XP.experiments = XP.experiments || [];
      XP.hypotheses = XP.hypotheses || [];
      XP.knowledge = XP.knowledge || [];
      for (const m of XP.milestones) for (const k of ["findings", "new_findings", "now"]) m[k] = m[k] || [];
      for (const m of XP.milestones) m.unplaced = m.unplaced || m.claims.filter(id => XP.claims[id].status !== "retracted");
      for (const c of Object.values(XP.claims)) c.origin = c.origin || [];
    }
    renderExplorer();
  } catch (e) { } finally {
    xpLoading = false;
    if (xpPendingForce && SEL && VIEW === "explorer") { xpPendingForce = false; loadExplorer(true); }
  }
}
function openMilestone(id) { xpSel = id; store.set("xp:" + SEL, id); setView("explorer"); }
let xpFocus = null, xpExpFocus = null, xpHypFocus = null, xpTopicFocus = null, xpFindingFocus = null;
function openClaim(id) { xpFocus = id; setView("explorer"); }
function openFinding(id) { xpFindingFocus = id; if (VIEW === "explorer" && XP) renderExplorer(); else setView("explorer"); }
function openTopic(id) { xpTopQuery = ""; xpTopStatus = xpTopProv = xpTopMs = "all"; xpSel = "topics"; xpTopicFocus = id || null; store.set("xp:" + SEL, xpSel); if (VIEW === "explorer" && XP) renderExplorer(); else setView("explorer"); }
function openExperiment(id) {
  xpExpFilter = xpExpMode = xpExpMs = xpExpTeam = xpExpKind = xpExpHyp = "all";
  xpExpQuery = ""; xpExpView = "cards"; xpSel = "experiments"; xpExpFocus = id;
  store.set("xp:" + SEL, xpSel);
  if (VIEW === "explorer" && XP) renderExplorer(); else setView("explorer");
}
function openHypothesis(id, eid) { xpSel = "hypotheses"; xpHypFocus = id ? {id, eid} : null; store.set("xp:" + SEL, xpSel); setView("explorer"); }
function resetExplorer() { XP = null; xpSig = ""; xpRepo = null; $("#explorer").innerHTML = ""; }

function renderExplorer() {
  const box = $("#explorer");
  if (!XP) { box.innerHTML = ""; return; }
  reSync();
  if (!XP.on && XP.held) {
    box.innerHTML = `<div class="start"><section><h2>Your project record is on its way</h2><p class="prose">Your changes will appear here after the next checkpoint.</p></section></div>`;
    return;
  }
  if (!XP.on) {
    const cands = XP.candidates || [];
    box.innerHTML = `<div class="start"><section><h2>Set up your project record</h2><div class="prose">
      <p>Start with a scientific objective. Sloop records findings, claims and the evidence behind them. Add milestones and technical capabilities whenever they help.</p></div>
      ${setupChoicesHtml(cands)}
      <p class="hint">The objective and any optional milestones or capabilities are saved in <code>research/</code>. A running loop applies changes at its next checkpoint.</p></section></div>`;
    return;
  }
  const ids = XP.milestones.map(m => m.id);
  const focus = xpFocus && XP.claims[xpFocus];
  if (focus) {
    xpSel = ids.includes(focus.milestone) ? focus.milestone : "unlinked"; store.set("xp:" + SEL, xpSel); xpOpen.add("claim:" + xpFocus);
    for (const f of Object.values(XP.findings)) if (f.claims.includes(xpFocus)) xpOpen.add("finding:" + f.id);
  }
  const fFocus = xpFindingFocus && XP.findings[xpFindingFocus];
  if (fFocus) {
    xpSel = ids.includes(fFocus.milestone) ? fFocus.milestone : "unlinked"; store.set("xp:" + SEL, xpSel); xpOpen.add("finding:" + xpFindingFocus);
  }
  if (xpSel === "milestones" && (ids.length || SNAP)) xpSel = null;
  if (!xpSel || !(["goals", "milestones", "capabilities", "topics", "hypotheses", "experiments", "unlinked", "decisions"].includes(xpSel) || ids.includes(xpSel)))
    xpSel = (XP.milestones.find(m => m.status === "active") || XP.milestones[0] || {id: "unlinked"}).id;
  const detail = box.querySelector(".xdetail"), scroll = detail ? detail.scrollTop : 0;
  const nav = box.querySelector(".xlist-nav"), navScroll = nav ? nav.scrollTop : 0;
  const un = XP.unlinked || {}, project = XP.project || un;
  const nUn = (un.steps_total || 0) + (un.results_total || 0) + (un.subgoals?.length || 0)
    + (project.claims?.length || 0) + (project.findings?.length || 0)
    + (project.new_claims?.length || 0) + (project.new_findings?.length || 0);
  const nExp = (XP.experiments || []).length;
  const hyps = XP.hypotheses || [];
  const nHist = hyps.filter(h => h.latest_transition?.retrospective).length;
  const nHypLive = hyps.filter(h => !h.latest_transition?.retrospective && ["favored", "active", "weakened"].includes(h.status)).length;
  const nHypClosed = hyps.length - nHist - nHypLive;
  const hypMeta = hyps.length ? [nHypLive ? `${nHypLive} active` : "", nHypClosed ? `${nHypClosed} closed` : "", nHist ? `${nHist} historical` : ""].filter(Boolean).join(" · ") : "none yet";
  const topics = XP.knowledge || [];
  const nTopCur = topics.filter(t => t.state === "current").length;
  const nTopRev = topics.filter(t => t.state === "needs_review").length;
  const nLiveF = Object.values(XP.findings || {}).filter(f => !f.dropped).length;
  const topicMeta = nTopRev
    ? `${nTopCur} current · ${nTopRev} needs review`
    : topics.length
      ? `${nTopCur} synthesis${nTopCur === 1 ? "" : "es"} · ${nLiveF} finding${nLiveF === 1 ? "" : "s"}`
      : (nLiveF ? `${nLiveF} finding${nLiveF === 1 ? "" : "s"}` : "none yet");
  const caps = XP.capabilities || [], liveCaps = caps.filter(c => c.status !== "dropped");
  const capsDone = liveCaps.filter(c => c.status === "done").length;
  const showCapsNav = !SNAP || caps.length > 0;
  const P = XP.plain, showUnlinked = ids.length && nUn > 0;
  if (ids.length && xpSel === "unlinked" && !showUnlinked) xpSel = "goals";
  const showPlainBar = (P && P.busy) || ids.includes(xpSel) || xpSel === "unlinked";
  const prevMs = box.querySelector("#xp-ms-group");
  const msOpen = prevMs && prevMs.dataset.repo === SEL ? prevMs.open : store.get("xpMsOpen:" + SEL, true);
  if (prevMs && prevMs.dataset.repo === SEL) store.set("xpMsOpen:" + SEL, msOpen);
  const msDone = XP.milestones.filter(m => m.status === "done").length;
  const msMeta = msDone ? `${XP.milestones.length} · ${msDone} done` : String(XP.milestones.length);
  const footBtns = SNAP ? "" : `<div class="xlist-foot">
      <button type="button" class="tool" data-reedit>Edit record</button>
    </div>`;
  box.innerHTML = `<div class="xp"><nav class="xlist"><div class="xlist-nav">
      <button class="xi${xpSel === "goals" ? " sel" : ""}" data-xsel="goals"><span class="xt">Scientific objective</span><span class="xs xq">${objectiveGist() || "The question, why it matters, and how it's tested"}</span></button>
      ${showCapsNav ? `<button class="xi${xpSel === "capabilities" ? " sel" : ""}" data-xsel="capabilities"><span class="xt">Technical capabilities</span><span class="xs">${liveCaps.length ? `${liveCaps.length} ${liveCaps.length === 1 ? "piece" : "pieces"} · ${capsDone} validated` : "Optional · not outlined yet"}</span></button>` : ""}
      ${!ids.length && !SNAP ? `<button class="xi${xpSel === "milestones" ? " sel" : ""}" data-xsel="milestones"><span class="xt">Milestones</span><span class="xs">Optional · none yet</span></button>` : ""}
      ${!ids.length ? `<button class="xi${xpSel === "unlinked" ? " sel" : ""}" data-xsel="unlinked"><span class="xt">Findings &amp; claims</span></button>` : `<details class="xlist-ms${ids.includes(xpSel) ? " has-sel" : ""}" id="xp-ms-group" data-repo="${esc(SEL)}"${msOpen ? " open" : ""}><summary><span class="xt">Milestones</span><span class="xs">${esc(msMeta)}</span></summary><div class="xlist-ms-items">${XP.milestones.map(msItem).join("")}</div></details>`}
      <button class="xi${xpSel === "topics" ? " sel" : ""}" data-xsel="topics"><span class="xt">Knowledge</span><span class="xs">${esc(topicMeta)}</span></button>
      <button class="xi${xpSel === "hypotheses" ? " sel" : ""}" data-xsel="hypotheses"><span class="xt">Hypotheses</span><span class="xs">${esc(hypMeta)}</span></button>
      <button class="xi${xpSel === "experiments" ? " sel" : ""}" data-xsel="experiments"><span class="xt">Experiments</span><span class="xs">${nExp ? nExp + " run" + (nExp === 1 ? "" : "s") : "none yet"}</span></button>
      ${showUnlinked ? `<button class="xi${xpSel === "unlinked" ? " sel" : ""}" data-xsel="unlinked"><span class="xt">Not tied to a milestone</span><span class="xs">${nUn ? nUn + " item" + (nUn === 1 ? "" : "s") : "nothing"}</span></button>` : ""}
      <button class="xi${xpSel === "decisions" ? " sel" : ""}" data-xsel="decisions"><span class="xt">Your decisions</span><span class="xs">${XP.decisions.length || "none yet"}</span></button>
    </div>${footBtns}</nav><div class="xdetail">${showPlainBar ? plainBar() : ""}${proposalsHtml()}${detailHtml()}</div></div>`;
  if (xpSel !== "goals") markTerms(box.querySelector(".xdetail"));
  box.querySelector(".xdetail").scrollTop = scroll;
  box.querySelector(".xlist-nav").scrollTop = navScroll;
  const msDet = box.querySelector("#xp-ms-group");
  if (msDet) msDet.ontoggle = () => store.set("xpMsOpen:" + SEL, msDet.open);
  for (const d of box.querySelectorAll("details[data-open]")) {
    if (d.open) d.dataset.termsMarked = "1";
    d.ontoggle = () => {
      d.open ? xpOpen.add(d.dataset.open) : xpOpen.delete(d.dataset.open);
      if (d.open && !d.dataset.termsMarked && xpSel !== "goals") { d.dataset.termsMarked = "1"; markTerms(d); }
      if (d.open && d.querySelector(".mmd[data-pending]")) drawDiagrams();
    };
  }
  if (focus) { const el = box.querySelector(`[data-open="claim:${CSS.escape(xpFocus)}"]`); if (el) el.closest(".claim").scrollIntoView({block: "center"}); xpFocus = null; }
  if (fFocus) { const el = box.querySelector(`.finding[data-finding="${CSS.escape(xpFindingFocus)}"]`); if (el) { el.classList.add("flash"); el.scrollIntoView({block: "center"}); } xpFindingFocus = null; }
  if (xpTopicFocus && xpSel === "topics") {
    const el = box.querySelector(`[data-topic="${CSS.escape(xpTopicFocus)}"]`);
    if (el) {
      const det = el.closest("details"); if (det) det.open = true;
      el.classList.add("flash"); el.scrollIntoView({block: "center"});
    }
    xpTopicFocus = null;
  }
  if (xpExpFocus && xpSel === "experiments") { const el = box.querySelector(`[data-exp="${CSS.escape(xpExpFocus)}"]`); if (el) { el.classList.add("flash"); el.scrollIntoView({block: "center"}); } xpExpFocus = null; }
  if (xpHypFocus && xpSel === "hypotheses") {
    const card = box.querySelector(`[data-hyp="${CSS.escape(xpHypFocus.id)}"]`);
    const el = (xpHypFocus.eid && card?.querySelector(`[data-update="${CSS.escape(xpHypFocus.eid)}"]`)) || card;
    if (el) {
      for (let node = el; node && node !== box; node = node.parentElement) {
        if (node.tagName === "DETAILS") { node.open = true; xpOpen.add(node.dataset.open); }
      }
      el.tabIndex = -1;
      el.focus({preventScroll: true});
      el.classList.add("flash"); el.scrollIntoView({block: "center"});
    }
    xpHypFocus = null;
  }
}

// ── plain words (sloop/plain.py): a model's newcomer-friendly version of each piece, reviewed by a second model ──
const plainOf = (key) => { const it = XP && XP.plain && XP.plain.items[key]; return it ? it.plain : null; };
const plainDoubt = (key) => { const it = XP && XP.plain && XP.plain.items[key]; return it && it.review && it.review.pass === false ? it.review.notes || "" : null; };
function doubtChip(key) {
  const note = plainDoubt(key);
  if (note === null) return "";
  return `<div class="pl-doubt-row"><span class="pl-doubt" tabindex="0" data-tip="${esc(note || "A second model flagged this summary as hard to follow.")}" data-tip-title="Reviewer note">Summary flagged</span></div>`;
}
function plainBar() {
  const P = XP.plain;
  if (!P || SNAP) return "";
  if (P.busy) {
    const stLbl = P.busy.stage === "fixing_lint" ? "Checking plain language"
      : P.busy.stage === "cold_reading" ? "Cold-reading"
      : P.busy.stage === "reviewing" ? "Reviewing"
      : P.busy.stage === "rewriting" ? "Revising"
      : P.busy.stage === "writing" ? "Writing" : "";
    const who = /^(comparisons|runs):/.test(P.busy.scope) ? "Summarizing experiments" : P.busy.scope ? `Rewriting ${P.busy.scope}` : "Rewriting summaries";
    const countTxt = P.busy.total ? `${P.busy.done} of ${P.busy.total} summaries` : "";
    const par = (P.busy.active_chunks || 0) > 1 ? `${P.busy.active_chunks} chunks in parallel` : "";
    const activeModel = (P.busy.stage === "cold_reading" || P.busy.stage === "reviewing") && P.busy.reviewer ? P.busy.reviewer : P.busy.model;
    const detail = [stLbl, par, activeModel].filter(Boolean).join(" · ");
    const pct = P.busy.pct != null
      ? P.busy.pct
      : (P.busy.total ? Math.max(3, Math.min(99, Math.round((P.busy.done / P.busy.total) * 100))) : 5);
    return `<div class="plbar plbar-busy">
      <div class="prog-head">
        <span class="dot working"></span>
        <span class="prog-head-title">${esc(who)}</span>
        ${countTxt ? `<span class="prog-head-count">${esc(countTxt)}</span>` : ""}
        <button type="button" class="tool" data-plain="stop">Cancel generation</button>
      </div>
      ${progressBarHtml({pct, ariaLabel: "Research Record summary progress", detail, startedAt: P.busy.started_at || P.busy.t || 0})}
    </div>`;
  }
  const hasAny = Object.keys(P.items || {}).some(k => /^(ms|fd|cl):/.test(k));
  const upTip = `Every summary matches its milestone, finding or claim.${P.auto ? " New or changed ones are written after each checkpoint." : ""}`;
  const status = !hasAny ? `<span class="plbar-note">Not written yet</span>`
    : !P.stale ? `<span class="plbar-note" data-tip="${esc(upTip)}">Up to date</span>` : "";
  const writerSel = `<span class="msel-lbl"><span>Writer</span>${modelSelectHtml("PLAIN_MODEL", P.model_configured, {ariaLabel: "Writer model"})}</span>`;
  const revSel = `<span class="msel-lbl"><span>Reviewer</span>${modelSelectHtml("PLAIN_REVIEW_MODEL", P.review_configured, {ariaLabel: "Reviewer model", autoLabel: "Auto (other provider)"})}</span>`;
  const dis = P.model_ok ? "" : " disabled";
  const curMs = (XP.milestones || []).some(m => m.id === xpSel) ? xpSel : "";
  const multiMs = (XP.milestones || []).length > 1;
  // Update writes only what's missing or out of date; Rewrite throws the summaries away and writes them again
  const nStale = `${P.stale} milestone${P.stale === 1 ? ", finding or claim that is" : "s, findings or claims that are"} new or changed`;
  const updBtn = !hasAny
    ? `<button type="button" class="tool" data-plain="refresh" data-tip="Write a plain-words summary of every milestone, finding and claim."${dis}>Write summaries</button>`
    : P.stale ? `<button type="button" class="tool" data-plain="refresh" data-tip="Write summaries only for the ${esc(nStale)} since the last summaries were written. The rest stay as they are."${dis}>Update ${P.stale} changed</button>`
    : "";
  const rwTip = (what) => `Throw away ${what} summaries and write them all again, for example after choosing a different writer.`;
  const rwBtns = !hasAny ? ""
    : curMs && multiMs
      ? `<button type="button" class="tool" data-plain="rewrite" data-plain-ms="${esc(curMs)}" data-tip="${esc(rwTip(curMs + "'s"))}"${dis}>Rewrite ${esc(curMs)} from scratch</button><button type="button" class="tool" data-plain="rewrite" data-tip="${esc(rwTip("all the"))}"${dis}>Rewrite all from scratch</button>`
      : `<button type="button" class="tool" data-plain="rewrite" data-tip="${esc(rwTip("all the"))}"${dis}>Rewrite all from scratch</button>`;
  const err = P.last_error && P.last_error !== "Stopped." ? `<div class="plbar-err">Last run issue: ${esc(clipText(P.last_error, 140))}</div>` : "";
  return `<div class="plbar">${writerSel}${revSel}<span class="plbar-acts">${status}${updBtn}${rwBtns}</span>${err}</div>`;
}

function counts(m) {
  const fs = m.findings.map(id => XP.findings[id]).filter(f => !f.dropped);
  const live = m.claims.filter(id => XP.claims[id].status !== "retracted").length, now = m.now.length;
  return [fs.length ? `${fs.length} finding${fs.length === 1 ? "" : "s"}` : "",
          live ? `${live} claim${live === 1 ? "" : "s"}` : "",
          now ? `${now === 1 ? "a team" : now + " teams"} on it now` : ""].filter(Boolean).join(" · ");
}
function objectiveGist() {
  const t = String(XP.goals || "").replace(/^\s*#\s+[^\n]*\n/, "");
  const m = t.match(/^##[ \t]*(?:the[ \t]+)?question\b[^\n]*\n+([\s\S]*?)(?=\n[ \t]*\n|\n#|$)/im) || t.match(/^(?!#)(\S[\s\S]*?)(?=\n[ \t]*\n|\n#|$)/m);
  return m && m[1].trim() ? mdInline(m[1].trim().replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")) : "";
}
function msItem(m) {
  return `<button class="xi${xpSel === m.id ? " sel" : ""}" data-xsel="${esc(m.id)}">
    <span class="xt"><span class="mid">${esc(m.id)}</span> ${esc(m.title)}</span>
    <span class="xs">${pill("ms-" + (m.status || "planned"), MS_STATUS[m.status] || "No status")}${m.pending.length ? `<span class="wait-dot" title="A change is waiting for the next checkpoint"></span>` : ""} ${esc(counts(m))}</span></button>`;
}

function proposalsHtml() {
  return XP.proposals.map(p => {
    const whyTxt = p.plain_why || p.why || "";
    const rawWhy = p.plain_why && p.why && p.plain_why.trim() !== p.why.trim()
      ? `<details class="more"><summary>Original agent wording</summary><div class="prose">${md(p.why)}</div></details>` : "";
    return `<section class="proposal"><h2>The planner proposes changing the milestones <span class="qid">${esc(p.id)}</span></h2>
    <div class="prose">${md(whyTxt)}</div>${rawWhy}
    <ul class="plain">${p.diff.map(d => `<li><strong>${esc(d.id)}</strong><span class="grow">${d.change === "added" ? "New: " : d.change === "removed" ? "Removed: " : "Changed: "}${esc(d.title)}${d.fields.length ? ` <span class="hint">(${esc(d.fields.map(f => f.replace("_", " ")).join(", "))})</span>` : ""}</span></li>`).join("") || `<li class="hint">No visible change.</li>`}</ul>
    <details><summary>The proposed milestones in full</summary><div class="prose">${md(p.text)}</div></details>
    <div class="row">${running() ? `<button class="primary" data-approve="${esc(p.id)}">Approve</button><button data-reject="${esc(p.id)}">Reject…</button>
      <span class="hint">Approved milestones take effect at the next checkpoint.</span>` : SNAP ? "" : `<span class="hint">Resume the run to approve or reject it.</span>`}</div></section>`;
  }).join("");
}
const CHECK = {met: "Met", partly: "Partly met", open: "Not yet", moot: "No longer needed"};
const CHECK_GLYPH = {met: "✓", partly: "◐", open: "○", moot: "—"};
const CHECK_TIP = {met: "Criterion met", partly: "Partly met — in progress", open: "Not yet met", moot: "No longer needed"};
const msLinks = (text) => esc(text).replace(/\bM\d+\b/g, id => XP.milestones.some(m => m.id === id) ? `<button class="link" data-xsel="${id}">${id}</button>` : id);

function expNum(v) {
  return (typeof v === "number" && Number.isFinite(v)) ? v : null;
}
function fmtExpNum(v) {
  if (v === null || v === undefined || typeof v !== "number" || !Number.isFinite(v)) return "—";
  if (Number.isInteger(v)) return String(v);
  const a = Math.abs(v);
  return a >= 100 ? v.toFixed(1) : a >= 1 ? v.toFixed(3).replace(/0+$/, "").replace(/\.$/, "") : v.toPrecision(3);
}
function expBadgesHtml(e) {
  const out = [];
  if (e.evidence_status === "withdrawn" || e.evidence_status === "ambiguous")
    out.push(`<span class="exp-badge exp-badge-warn">${e.evidence_status === "withdrawn" ? "Withdrawn" : "Duplicate ID"}</span>`);
  if (e.preregistered) out.push('<span class="exp-badge exp-badge-base">Pre-registered</span>');
  if (e.best_feasible) out.push(`<span class="exp-badge exp-badge-best" title="Best eligible run within comparison group ${esc(e.comparison_group || "")}">Best feasible</span>`);
  else if (e.is_baseline) out.push(`<span class="exp-badge exp-badge-base">Baseline</span>`);
  else if (e.evidence_status === "current" && e.eligible === false && e.comparison_group) out.push(`<span class="exp-badge exp-badge-infeas" title="Does not satisfy comparison group constraints or superseded">Infeasible</span>`);
  if (e.is_correction) out.push(`<span class="exp-badge exp-badge-corr"${e.corrects_id ? ` title="Corrects ${esc(e.corrects_id)}"` : ""}>Correction${e.corrects_id ? ` of ${esc(e.corrects_id)}` : ""}</span>`);
  if (e.superseded_by) out.push(`<button type="button" class="exp-badge exp-badge-sup" data-xexp="${esc(e.superseded_by)}">Superseded by ${esc(e.superseded_by)}</button>`);
  if (e.registration_verified === "missing" || e.registration_verified === "post_launch_modified") {
    out.push(`<span class="exp-badge exp-badge-warn" title="Registration integrity check: ${esc(e.registration_verified)}">Registration ${e.registration_verified === "missing" ? "missing" : "modified"}</span>`);
  }
  return out.join(" ");
}
function expCompareDrawerHtml(all) {
  if (xpExpCompare.length !== 2) return "";
  const a = all.find(x => x.id === xpExpCompare[0]), b = all.find(x => x.id === xpExpCompare[1]);
  if (!a || !b) return "";
  const mkeys = [...new Set([...Object.keys(a.metrics || {}), ...Object.keys(b.metrics || {})])];
  const sameBasis = a.group_key?.startsWith("cg:") && a.group_key === b.group_key;
  const rows = mkeys.map(k => {
    const va = (a.metrics || {})[k], vb = (b.metrics || {})[k];
    const na = expNum(va), nb = expNum(vb);
    let delta = "—", dcls = "";
    if (na !== null && nb !== null) {
      const d = nb - na;
      delta = d === 0 ? "0" : (d > 0 ? "+" : "") + fmtExpNum(d);
      dcls = d === 0 ? "" : "exp-delta-chg";
    } else if (JSON.stringify(va) !== JSON.stringify(vb)) {
      delta = "changed"; dcls = "exp-delta-chg";
    }
    return `<tr><th><code>${esc(k)}</code></th><td>${na !== null ? esc(fmtExpNum(na)) : esc(va === undefined ? "—" : JSON.stringify(va))}</td>
      <td>${nb !== null ? esc(fmtExpNum(nb)) : esc(vb === undefined ? "—" : JSON.stringify(vb))}</td>
      <td class="${dcls}"><code>${esc(delta)}</code></td></tr>`;
  }).join("");
  const metaRow = (label, va, vb, mono = false) => {
    const sa = va === null || va === undefined || va === "" ? "—" : (typeof va === "object" ? JSON.stringify(va) : String(va));
    const sb = vb === null || vb === undefined || vb === "" ? "—" : (typeof vb === "object" ? JSON.stringify(vb) : String(vb));
    const diff = sa !== sb;
    const fmt = (s) => mono ? `<code>${esc(s)}</code>` : esc(s);
    return `<tr class="${diff ? "exp-diff-row" : ""}"><th>${esc(label)}</th><td>${fmt(sa)}</td><td>${fmt(sb)}</td></tr>`;
  };
  return `<section class="exp-cmp-drawer" aria-label="Compare two experiments">
    <div class="exp-cmp-h">
      <strong>Comparing <code>${esc(a.id)}</code> vs <code>${esc(b.id)}</code></strong>
      ${sameBasis ? `<span class="hint">Shared group: ${esc(a.comparison_group)}</span>` : `<span class="hint">No shared comparison group — compare protocols before ranking</span>`}
      <button type="button" class="quiet" data-exp-cmp-clear style="margin-left:auto">Clear comparison</button>
    </div>
    ${mkeys.length ? `<table class="exp-cmp-tbl"><thead><tr><th>Metric</th><th><code>${esc(a.id)}</code></th><th><code>${esc(b.id)}</code></th><th>Δ (B − A)</th></tr></thead><tbody>${rows}</tbody></table>` : `<p class="hint">Neither run has structured metric keys.</p>`}
    <table class="exp-cmp-tbl exp-cmp-meta"><thead><tr><th>Field</th><th><code>${esc(a.id)}</code></th><th><code>${esc(b.id)}</code></th></tr></thead><tbody>
      ${metaRow("Mode", a.mode, b.mode)}
      ${metaRow("Milestone", a.milestone, b.milestone)}
      ${metaRow("Seed", a.seed, b.seed, true)}
      ${metaRow("Commit", a.commit ? String(a.commit).slice(0, 10) : "", b.commit ? String(b.commit).slice(0, 10) : "", true)}
      ${metaRow("Command", a.command, b.command, true)}
      ${(a.config || b.config) ? metaRow("Config", a.config, b.config, true) : ""}
      ${(a.hypothesis || b.hypothesis) ? metaRow("Hypothesis", a.hypothesis, b.hypothesis) : ""}
    </tbody></table>
  </section>`;
}
function numericMetricCols(list) {
  const counts = new Map();
  for (const e of list) {
    if (!e.metrics || typeof e.metrics !== "object") continue;
    for (const [k, v] of Object.entries(e.metrics)) {
      if (expNum(v) !== null) counts.set(k, (counts.get(k) || 0) + 1);
    }
  }
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).slice(0, 8).map(x => x[0]);
}
function sortExperiments(list) {
  const {col, dir} = xpExpSort;
  if (!col) return list;
  const mul = dir === "asc" ? 1 : -1;
  return [...list].sort((a, b) => {
    let va, vb;
    if (col.startsWith("m:")) {
      const k = col.slice(2);
      va = expNum((a.metrics || {})[k]); vb = expNum((b.metrics || {})[k]);
      if (va === null && vb === null) return 0;
      if (va === null) return 1;
      if (vb === null) return -1;
      return (va - vb) * mul;
    }
    if (col === "step" || col === "seed") {
      va = expNum(a[col]); vb = expNum(b[col]);
      if (va === null && vb === null) return 0;
      if (va === null) return 1;
      if (vb === null) return -1;
      return (va - vb) * mul;
    }
    va = String(a[col] || "").toLowerCase(); vb = String(b[col] || "").toLowerCase();
    return va.localeCompare(vb) * mul;
  });
}
function expContext(e) {
  const kind = {scout:"Scout", test:"Test", build:"Build"}[e.directive_kind];
  const mode = {exploration:"Development", confirmation:"Confirmation"}[e.mode];
  return esc([kind, mode].filter(Boolean).join(" · "));
}

function expMetricLabel(k) {
  const s = String(k || "").replaceAll("_", " ").trim();
  return s ? s[0].toUpperCase() + s.slice(1) : "";
}
function metricStrip(e) {
  const allEntries = Object.entries(e.metrics || {});
  const pairs = allEntries.filter(([, v]) => (typeof v === "number" && Number.isFinite(v)) || typeof v === "boolean");
  pairs.sort(([a, va], [b, vb]) => {
    const pa = Number(a === e.primary_metric), pb = Number(b === e.primary_metric);
    if (pa !== pb) return pb - pa;
    const na = Number(typeof va === "number"), nb = Number(typeof vb === "number");
    return nb - na;
  });
  const shown = pairs.slice(0, 4);
  const pills = shown.map(([key, value]) => {
    const fmt = typeof value === "boolean" ? (value ? "yes" : "no") : fmtExpNum(value);
    return `<span class="exp-value"><span class="exp-vk">${esc(expMetricLabel(key))}:</span> <strong>${esc(fmt)}</strong></span>`;
  }).join("");
  const extra = allEntries.length - shown.length;
  return pills + (extra > 0 ? `<span class="hint exp-more-m">+${extra} more in details</span>` : "");
}

function expChoice(id, name, values, current) {
  return values.length ? `<select id="exp-${id}" aria-label="Filter by ${name}"><option value="all">All ${name}</option>
    ${values.map(k => `<option value="${esc(k)}"${current === k ? " selected" : ""}>${esc(k)}</option>`).join("")}</select>` : "";
}

function comparisonBar() {
  const p = XP.plain, q = p?.comparisons;
  if (!q || SNAP || p.busy) return "";
  const total = q.ready + q.recent + q.older;
  if (!total) return "";
  return `<div class="exp-toolbar">
    <span class="hint">${q.ready} of ${total} groups summarized</span>
    ${q.recent && p.model_ok ? `<button class="tool" data-plain="refresh" data-plain-ms="comparisons:recent">Summarize recent &amp; key comparisons (${q.recent})</button>` : ""}
    ${q.older && p.model_ok ? `<button class="tool" data-plain="refresh" data-plain-ms="comparisons:older">Summarize next ${Math.min(q.older,20)} older comparisons (${q.older} remaining)</button>` : ""}
    ${!p.model_ok ? `<span class="hint">Choose an installed summary writer in Research Record.</span>` : ""}
    ${p.last_error ? `<span class="busy err">${esc(p.last_error)}</span>` : ""}
  </div>`;
}
function experimentsHtml() {
  const all = XP.experiments || [];
  xpExpCompare = xpExpCompare.filter(id => all.some(e => e.id === id));
  const hyps = new Map((XP.hypotheses || []).map(h => [h.id, h]));
  const hypText = id => [hyps.get(id)?.statement, hyps.get(id)?.status].filter(Boolean).join(" · ");
  const groupKey = e => e.group_key || "exp:" + e.id;
  const complete = new Map();
  for (const e of all) complete.set(groupKey(e), (complete.get(groupKey(e)) || 0) + 1);
  const preregN = all.filter(e => e.preregistered).length;
  const unlinkedN = all.filter(e => !e.claims.length).length;
  const modes = [...new Set(all.map(e => e.mode).filter(Boolean))].sort();
  const mss = [...new Set(all.map(e => e.milestone).filter(Boolean))].sort();
  const teams = [...new Set(all.map(e => e.team).filter(Boolean))].sort();
  const q = xpExpQuery.trim().toLowerCase();
  const filtered = all.filter(e => {
    if (xpExpFilter === "key" && !e.key_evidence) return false;
    if (xpExpKind !== "all" && xpExpKind !== e.directive_kind) return false;
    if (xpExpHyp !== "all" && !e.hypothesis_ids?.includes(xpExpHyp)) return false;
    if (xpExpFilter === "prereg" && !e.preregistered) return false;
    if (xpExpFilter === "unlinked" && e.claims.length) return false;
    if (xpExpMode !== "all" && (e.mode || "") !== xpExpMode) return false;
    if (xpExpMs !== "all" && (e.milestone || "") !== xpExpMs) return false;
    if (xpExpTeam !== "all" && (e.team || "") !== xpExpTeam) return false;
    if (q) {
      const hay = JSON.stringify([e, (e.hypothesis_ids || []).map(hypText),
        e.claims.map(c => plainOf("cl:" + c.id)), plainOf("expgrp:" + groupKey(e)), plainOf("exp:" + e.id)]).toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  const list = sortExperiments(filtered);
  const cmpHint = xpExpCompare.length === 0 ? "Check any 2 runs to compare"
    : xpExpCompare.length === 1 ? `1 selected (${xpExpCompare[0]}) — check 1 more to compare`
    : `Comparing 2 runs`;
  const toolbar = `${comparisonBar()}<div class="exp-toolbar">
    <div class="exp-filters">
      <button class="quiet${xpExpFilter === "all" ? " on" : ""}" data-expf="all">All (${all.length})</button>
      <button class="quiet${xpExpFilter === "key" ? " on" : ""}" data-expf="key">Key evidence (${all.filter(e => e.key_evidence).length})</button>
      <button class="quiet${xpExpFilter === "prereg" ? " on" : ""}" data-expf="prereg">Pre-registered (${preregN})</button>
      <button class="quiet${xpExpFilter === "unlinked" ? " on" : ""}" data-expf="unlinked">Not yet linked to a claim (${unlinkedN})</button>
    </div>
    <div class="exp-view-seg" role="group" aria-label="Experiment view">
      <button type="button" class="quiet${xpExpView === "cards" ? " on" : ""}" data-expv="cards">Cards</button>
      <button type="button" class="quiet${xpExpView === "table" ? " on" : ""}" data-expv="table">Table</button>
    </div>
  </div>
  <div class="exp-controls">
    ${modes.length ? `<select id="exp-mode" aria-label="Filter by mode"><option value="all">All modes</option>${modes.map(m => `<option value="${esc(m)}"${xpExpMode === m ? " selected" : ""}>${esc(m)}</option>`).join("")}</select>` : ""}
    ${mss.length > 1 ? `<select id="exp-ms" aria-label="Filter by milestone"><option value="all">All milestones</option>${mss.map(m => `<option value="${esc(m)}"${xpExpMs === m ? " selected" : ""}>${esc(m)}</option>`).join("")}</select>` : ""}
    ${teams.length > 1 ? `<select id="exp-team" aria-label="Filter by team"><option value="all">All teams</option>${teams.map(t => `<option value="${esc(t)}"${xpExpTeam === t ? " selected" : ""}>${esc(teamName(t))}</option>`).join("")}</select>` : ""}
    ${expChoice("hyp", "hypotheses", [...new Set(all.flatMap(e => e.hypothesis_ids || []))].sort(), xpExpHyp)}
    ${expChoice("kind", "kinds", ["scout","test","build"].filter(k => all.some(e => e.directive_kind === k)), xpExpKind)}
    <input type="search" id="exp-q" placeholder="Filter experiments…" value="${esc(xpExpQuery)}" aria-label="Filter experiments">
    <span class="hint exp-cmp-hint">${esc(cmpHint)}</span>
  </div>`;
  const drawer = expCompareDrawerHtml(all);
  if (!list.length) return `<h2 class="xh">Experiments</h2>${toolbar}${drawer}<p class="hint">No experiments match this filter yet.</p>`;
  if (xpExpView === "table") {
    const mcols = numericMetricCols(list);
    const arrow = (col) => xpExpSort.col === col ? (xpExpSort.dir === "asc" ? " ▲" : " ▼") : "";
    const thSort = (col, lbl) => `<th><button type="button" class="exp-sort${xpExpSort.col === col ? " on" : ""}" data-expsort="${esc(col)}">${esc(lbl)}${arrow(col)}</button></th>`;
    const body = list.map(e => {
      const checked = xpExpCompare.includes(e.id);
      const linked = (e.claims || []).map(c => `<button class="link" data-xclaim="${esc(c.id)}">${pill("cs-" + c.status, c.id)}</button>`).join(" ");
      const badges = expBadgesHtml(e);
      return `<tr class="${e.superseded_by ? "exp-row-sup" : ""}${checked ? " exp-row-sel" : ""}" data-exp="${esc(e.id)}">
        <td class="exp-td-chk"><input type="checkbox" data-exp-cmp="${esc(e.id)}"${checked ? " checked" : ""} aria-label="Compare ${esc(e.id)}"></td>
        <td><div class="exp-td-id"><code>${esc(e.id)}</code>${badges ? `<div class="exp-td-badges">${badges}</div>` : ""}</div></td>
        <td>${expContext(e) || "—"}</td>
        <td>${e.milestone ? `<button class="link" data-xsel="${esc(e.milestone)}">${esc(e.milestone)}</button>` : "—"}</td>
        <td class="exp-td-num">${esc([e.team && teamName(e.team), e.step && "step " + e.step].filter(Boolean).join(", ") || "—")}</td>
        <td class="exp-td-num">${e.seed !== null && e.seed !== undefined && e.seed !== "" ? esc(String(e.seed)) : "—"}</td>
        ${mcols.map(k => `<td class="exp-td-num">${esc(fmtExpNum(expNum((e.metrics || {})[k])))}</td>`).join("")}
        <td>${linked || `<span class="hint">—</span>`}</td>
        <td class="exp-td-acts">
          ${e.commit ? `<button class="src" data-preview-commit="${esc(e.commit)}" title="Commit ${esc(e.commit)}">${esc(String(e.commit).slice(0, 7))}</button>` : ""}
          <button type="button" class="quiet" data-code="experiment" data-codeid="${esc(e.id)}">Code</button>
          <button type="button" class="quiet" data-viz="experiment" data-vizid="${esc(e.id)}">Visualize</button>
        </td>
      </tr>`;
    }).join("");
    return `<h2 class="xh">Experiments</h2>${toolbar}${drawer}<div class="exp-table-wrap"><table class="exp-table">
      <thead><tr><th class="exp-td-chk">Cmp</th>${thSort("id", "ID")}${thSort("mode", "Mode")}${thSort("milestone", "Milestone")}${thSort("step", "Team / Step")}${thSort("seed", "Seed")}${mcols.map(k => thSort("m:" + k, k)).join("")}<th>Claims</th><th>Actions</th></tr></thead>
      <tbody>${body}</tbody></table></div>`;
  }
  function card(e) {
    const plainKey = complete.get(groupKey(e)) === 1 ? "expgrp:" + groupKey(e) : "exp:" + e.id;
    const plain = plainOf(plainKey);
    const checked = xpExpCompare.includes(e.id);
    const declHyps = e.declared_hypotheses || [];
    const linked = (e.claims || []).map(c => {
      const gist = plainOf("cl:" + c.id)?.gist || c.statement || c.id;
      return `<div class="exp-inf-row">${pill("cs-" + c.status, CL_STATUS[c.status] || c.status)} <button class="link" data-xclaim="${esc(c.id)}">${esc(gist)}</button>${c.shows ? `<div class="hint exp-inf-shows">${esc(c.shows)}</div>` : ""}</div>`;
    }).join("");
    const citations = (e.planner_citations || []).map(c => {
      const h = hyps.get(c.id);
      const stPill = h ? pill("hyp-" + h.status, HYP_STATUS[h.status] || h.status) : "";
      const stmt = h?.statement ? ` <span class="exp-inf-stmt">${esc(h.statement)}</span>` : "";
      return `<div class="exp-inf-row">${stPill} <button class="link" data-xhyp="${esc(c.id)}" data-revision="${esc(c.eid || "")}">${c.retrospective ? "Retrospective link to" : "Cited by"} ${esc(c.id)}${c.checkpoint != null ? " at c" + esc(c.checkpoint) : ""}</button>${stmt}</div>`;
    }).join("");
    const imgs = (e.artifacts || []).filter(a => a.image && a.exists).slice(0, 3)
      .map(a => `<img class="thumb" alt="" src="${esc(fileUrl(SEL, a.path))}" data-preview-file="${esc(a.path)}">`).join("");
    const files = (e.artifacts || []).filter(a => !a.image)
      .map(a => `<button class="src" data-preview-file="${esc(a.path)}" title="${esc(a.path)}">${esc(a.path.split("/").pop())}</button>`).join("");
    const badges = expBadgesHtml(e);
    const predItems = [
      e.hypothesis ? `<div><strong>Hypothesis:</strong> ${esc(e.hypothesis)}</div>` : "",
      e.expected ? `<div><strong>${e.mode === "exploration" ? "Expected (informal):" : "Expected:"}</strong> ${esc(e.expected)}</div>` : "",
      ...declHyps.map(id => {
        const h = hyps.get(id);
        return `<div class="exp-hyp-row"><button class="src" data-xhyp="${esc(id)}">Tested ${esc(id)}</button>${h?.statement ? ` <span>${esc(h.statement)}</span>` : ""}</div>`;
      }),
      e.mode === "confirmation" && !e.preregistered ? `<div class="hint">Registration timing unverified</div>` : "",
    ].filter(Boolean);
    const predCol = predItems.length
      ? `<div><span class="poe-lbl">${e.mode === "exploration" ? "At launch" : "Predicted"}</span>${predItems.join("")}</div>`
      : "";
    const mHtml = metricStrip(e);
    const claimShows = !plain ? (e.claims || []).map(c => c.shows).find(Boolean) : "";
    const showAgentNote = !plain && !claimShows && e.notes;
    const obsFallback = !mHtml && !claimShows && !showAgentNote
      ? (e.metrics_text ? `<div class="hint">Structured metrics recorded — see Technical details below.</div>`
         : !plain ? `<div class="hint">No metrics recorded</div>` : "")
      : "";
    const obsCol = (mHtml || claimShows || showAgentNote || obsFallback)
      ? `<div><span class="poe-lbl">Observed</span>
          ${claimShows ? `<div class="exp-obs-prose">${esc(claimShows)}</div>` : ""}
          ${mHtml ? `<div class="exp-values">${mHtml}</div>` : ""}
          ${showAgentNote ? `<div class="exp-agent-note"><span class="exp-note-lbl">Agent note:</span> ${esc(e.notes)}</div>` : ""}
          ${obsFallback}
        </div>`
      : "";
    const poeHtml = (predCol || obsCol)
      ? `<div class="poe-cols exp-poe${predCol && obsCol ? "" : " exp-poe-single"}">${predCol}${obsCol}</div>`
      : "";
    const techObj = {metrics: e.metrics ?? e.raw_metrics ?? null, notes: e.notes || undefined, command: e.command, seed: e.seed, config: e.config, commit: e.commit, run: e.run, comparison_group: e.comparison_group, dataset: e.dataset, split: e.split, target: e.target, budget: e.budget, constraints: e.constraints, artifacts: e.artifacts};
    return `<article class="exp-card${e.superseded_by ? " exp-card-sup" : ""}${checked ? " exp-card-sel" : ""}" data-exp="${esc(e.id)}">
      <div class="exp-h">
        <label class="exp-chk-lbl" title="Select 2 runs to compare"><input type="checkbox" aria-label="Compare ${esc(e.id)}" data-exp-cmp="${esc(e.id)}"${checked ? " checked" : ""}></label>
        <code>${esc(e.id)}</code> <span class="hint">${expContext(e)}</span>
        ${badges}
        ${e.milestone ? `<button class="link" data-xsel="${esc(e.milestone)}">${esc([e.milestone,e.milestone_title].filter(Boolean).join(" · "))}</button>` : ""}
        <span class="hint">${esc([e.team && teamName(e.team), e.step && "step " + e.step, e.seed !== null && e.seed !== undefined && e.seed !== "" && "seed " + e.seed].filter(Boolean).join(", "))}</span>
        ${e.commit ? `<button class="src" data-preview-commit="${esc(e.commit)}">commit ${esc(String(e.commit).slice(0, 7))}</button>` : ""}
        <button type="button" class="quiet" data-code="experiment" data-codeid="${esc(e.id)}" style="margin-left:auto">Code</button>
        <button type="button" class="quiet" data-viz="experiment" data-vizid="${esc(e.id)}">Visualize</button>
      </div>
      ${plain ? `<div class="exp-plain-q">${esc(plain.question)}</div><p class="exp-plain-t">${esc(plain.takeaway)}</p>${doubtChip(plainKey)}` : ""}
      ${poeHtml}
      ${linked || citations ? `<div class="exp-informed"><div class="poe-lbl">Later informed</div>${citations}${linked}</div>` : ""}
      <details class="exp-details"><summary>Technical details &amp; raw metrics</summary>
      <pre>${esc(JSON.stringify(techObj, null, 2))}</pre>
      ${files ? `<div class="exp-meta"><span class="lbl">Artifacts:</span> ${files}</div>` : ""}
      ${imgs ? `<div class="exp-imgs">${imgs}</div>` : ""}
      </details>
    </article>`;
  }
  const groups = new Map();
  for (const e of list) {
    const key = groupKey(e);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(e);
  }
  if (xpExpFocus) {
    const pos = [...groups.values()].findIndex(rows => rows.some(e => e.id === xpExpFocus));
    if (pos >= 0) {
      xpExpLimit = Math.max(xpExpLimit, pos + 1);
      xpOpen.add("group:" + [...groups.keys()][pos]);
    }
  }
  const cards = [...groups].slice(0, xpExpLimit).map(([key, rows]) => {
    const e = rows[0], total = complete.get(key);
    if (total === 1) return card(e);
    const open = xpOpen.has("group:" + key), comparison = key.startsWith("cg:");
    const plain = rows.length === total && plainOf("expgrp:" + key);
    const kinds = [...new Set(rows.map(expContext))].filter(Boolean);
    const title = comparison ? e.comparison_group : `${teamName(e.team)} · Step ${e.step}`;
    const nBase = rows.filter(r => r.is_baseline).length;
    const nClaims = new Set(rows.flatMap(r => r.claims.map(c => c.id))).size;
    const counts = [`${rows.length === total ? total : rows.length + " of " + total} runs`];
    if (nBase) counts.push(`${nBase} baseline${nBase === 1 ? "" : "s"}`);
    if (nClaims) counts.push(`${nClaims} linked claim${nClaims === 1 ? "" : "s"}`);
    const remaining = open && rows.length === total && !SNAP && XP.plain?.model_ok && !XP.plain?.busy ? rows.filter(r => !plainOf("exp:" + r.id)).length : 0;
    const changed = rows.filter(r => r.evidence_status && r.evidence_status !== "current").length;
    if (changed) counts.push(`${changed} corrected or unavailable`);
    const fallbackTakeaway = !plain
      ? (rows.flatMap(r => r.claims || []).map(c => c.shows).find(Boolean)
         || rows.flatMap(r => r.hypothesis_ids || []).map(id => hyps.get(id)?.statement).find(Boolean)
         || "")
      : "";
    return `<article class="exp-card exp-group">
      <div class="exp-h"><strong>${esc(plain?.question || title)}</strong>
       <span class="hint">${comparison ? "Comparison" : "Step batch"}${kinds.length ? ` · ${kinds.join(" / ")}` : ""}</span>
       ${e.milestone ? `<button class="link" data-xsel="${esc(e.milestone)}">${esc([e.milestone,e.milestone_title].filter(Boolean).join(" · "))}</button>` : ""}</div>
      ${plain ? `<p class="exp-plain-t">${esc(plain.takeaway)}</p>${doubtChip("expgrp:" + key)}` : (fallbackTakeaway ? `<p class="exp-plain-t hint">${esc(fallbackTakeaway)}</p>` : "")}
      <div class="hint">${counts.join(" · ")}</div>
      <button type="button" class="link" data-exp-group="${esc(key)}" aria-expanded="${open}">${open ? "Hide" : "View"} experiments (${rows.length})</button>
      ${remaining ? `<button class="quiet" data-plain="refresh" data-plain-ms="runs:${esc(key)}">Summarize individual runs (${Math.min(remaining,20)})</button>` : ""}
      ${open ? rows.map(card).join("") : ""}</article>`;
  }).join("");
  return `<h2 class="xh">Experiments</h2>${toolbar}${drawer}${cards}` +
    (groups.size > xpExpLimit ? `<button type="button" data-exp-more>Show older (${groups.size - xpExpLimit} more)</button>` : "");
}

function capabilitiesHtml() {
  const caps = XP.capabilities || [];
  let h = `<h2 class="xh">Technical capabilities <span class="xh-acts">${askBtn("capabilities", "capabilities")}</span></h2>`;
  if (!caps.length) {
    h += `<p class="prose">Technical capabilities bridge your <strong>scientific objective</strong> and your chronological <strong>milestones</strong>. Each piece separates its stable <strong>Idea</strong> (what it must accomplish) from its evolving <strong>Approach</strong> (current or planned method — ok to leave “Open” early on). Overview Slides uses them as its canonical Act 1 and Act 3 system pieces.</p>`;
    if (!SNAP) h += `<p><button type="button" data-reedit>Outline technical capabilities</button></p>`;
    return h;
  }
  const stCls = (st) => st === "partial" ? "ms-active" : `ms-${st || "planned"}`;
  h += `<p class="hint">Stable conceptual pieces (<strong>Idea</strong>) paired with their living technical implementations (<strong>Approach</strong>), kept current by the planner at checkpoints and mirrored in Overview Slides.</p>`;
  h += caps.map(c => {
    const st = c.status || "planned";
    const msChips = (c.milestones || []).map(mid => XP.milestones.some(m => m.id === mid)
      ? `<button type="button" class="src" data-xsel="${esc(mid)}">${esc(mid)}</button>`
      : `<span class="hint">${esc(mid)}</span>`).join(" ");
    const pend = (c.pending || []).map(p => `<span class="pend">waiting: ${esc(p.do === "capability_approach" ? "approach update" : (CAP_STATUS[p.status] || p.status))}</span>`).join(" ");
    return `<article class="cap-card" data-cap="${esc(c.id)}">
      <div class="cap-h"><span class="mid">${esc(c.id)}</span><strong>${esc(c.name || c.id)}</strong>${pill(stCls(st), CAP_STATUS[st] || st)}${pend}${msChips ? `<span class="cap-ms">${msChips}</span>` : ""}</div>
      ${c.idea ? `<div class="cap-row"><span class="lbl">Idea</span><div>${mdInline(c.idea)}</div></div>` : ""}
      ${c.approach ? `<div class="cap-row"><span class="lbl">Approach</span><div>${mdInline(c.approach)}</div></div>` : ""}
      ${c.success_bar ? `<div class="cap-row"><span class="lbl">Success bar</span><div>${mdInline(c.success_bar)}</div></div>` : ""}
      ${(c.notes || []).length ? `<div class="cap-notes">${md(c.notes.join("\n"))}</div>` : ""}
    </article>`;
  }).join("");
  return h;
}

function hypCardHtml(h) {
  const scopeEl = /^M\d+$/.test(h.scope) && XP.milestones.some(m => m.id === h.scope)
    ? `<button type="button" class="link" data-xsel="${esc(h.scope)}">${esc(h.scope)}</button>`
    : h.scope ? `<span class="hint">${esc(h.scope)}</span>` : "";
  const trs = h.transitions || [];
  const last = h.latest_transition;
  const exps = (h.experiments || []).map(e => e.in_registry
    ? `<button type="button" class="src" data-xexp="${esc(e.id)}" title="${esc(e.metrics_text || "")}">${esc(e.id)}</button>`
    : `<code>${esc(e.id)}</code>`).join(" ");
  const lastHtml = last && (last.prediction || last.observation || (last.interpretation && last.interpretation !== "Opened hypothesis"))
    ? `<div class="hyp-latest">
        ${last.prediction ? `<div><span class="lbl">Planner’s account of the prediction</span> ${esc(last.prediction)}</div>` : ""}
        ${last.observation ? `<div><span class="lbl">Observation</span> ${esc(last.observation)}</div>` : ""}
        ${last.interpretation ? `<div><span class="lbl">${last.retrospective ? "Historical interpretation" : "Why belief changed"}</span> ${esc(last.interpretation)}</div>` : ""}
      </div>` : "";
  const trKey = "hyp-tr:" + h.id;
  const histHtml = trs.length ? `<details class="hyp-hist" data-open="${esc(trKey)}"${xpOpen.has(trKey) ? " open" : ""}>
    <summary>Belief history (${trs.length} updates)</summary>
    <ol class="hyp-tr-list">${[...trs].reverse().map(tr => `<li data-update="${esc(tr.eid || "")}">
      ${tr.statement ? `<p>${esc(tr.statement)}</p>` : ""}
      ${tr.previous_status ? `${esc(tr.previous_status)} → ` : ""}
      <div class="hyp-tr-h">${pill("hyp-" + (tr.status || "active"), HYP_STATUS[tr.status] || tr.status)}
        <span class="hint">${esc([tr.retrospective ? "Reviewed retrospectively" : "", tr.checkpoint != null ? "c" + String(tr.checkpoint).padStart(2, "0") : "", tr.t ? when(tr.t) : ""].filter(Boolean).join(" · "))}</span></div>
      ${(tr.findings || []).map(id => `<button class="src" data-xfinding="${esc(id)}">${esc(id)}</button>`).join(" ")}
      ${tr.prediction ? `<div class="hyp-tr-line"><strong>Planner’s account of the prediction</strong> ${esc(tr.prediction)}</div>` : ""}
      ${tr.observation ? `<div class="hyp-tr-line"><strong>Observed:</strong> ${esc(tr.observation)}</div>` : ""}
      ${tr.interpretation ? `<div class="hyp-tr-line">${esc(tr.interpretation)}</div>` : ""}
      ${(tr.evidence_ids || []).map(id => {
        const evidence = (h.experiments || []).find(e => e.id === id) || {};
        const a = evidence.assignment;
        return `<div class="hyp-tr-ev"><button class="src" data-xexp="${esc(id)}">${esc(id)}</button>
          ${evidence.evidence_status !== "current" ? esc(evidence.evidence_status || "") : ""}
          ${esc(evidence.metrics_text || "")}${assignmentHtml(a)}
          ${Object.values(evidence.objections || {}).flat().map(x => `<p>Review · ${esc(x)}</p>`).join("")}</div>`;
      }).join("")}
      ${tr.next_test ? `<div>Next test · ${esc(tr.next_test)}</div>` : ""}
    </li>`).join("")}</ol></details>` : "";
  return `<article class="hyp-card hyp-st-${esc(h.status)}" data-hyp="${esc(h.id)}">
    <div class="hyp-h"><code>${esc([h.id, ...(h.aliases || [])].join(" / "))}</code>${pill("hyp-" + h.status, HYP_STATUS[h.status] || h.status)}${scopeEl}</div>
    <div class="hyp-stmt">${mdInline(h.statement)}</div>
    ${h.next_test ? `<div class="exp-meta"><span class="lbl">Next distinguishing test:</span> ${mdInline(h.next_test)}</div>` : ""}
    ${lastHtml}
    ${exps ? `<div class="exp-meta"><span class="lbl">Linked experiments:</span> ${exps}</div>` : ""}
    ${histHtml}
  </article>`;
}
function hypothesesHtml() {
  const all = XP.hypotheses || [];
  let h = `<h2 class="xh">Hypotheses &amp; dead ends</h2>`;
  if (!all.length) {
    return h + `<p class="hint">No durable hypotheses recorded yet. The planner logs competing explanations and belief updates to <code>research/hypotheses.jsonl</code> via <code>HYPOTHESIS_SET</code> and <code>HYPOTHESIS_STATUS</code> at checkpoints.</p>`;
  }
  const historical = all.filter(x => x.latest_transition?.retrospective);
  const current = all.filter(x => !x.latest_transition?.retrospective);
  const live = current.filter(x => ["favored", "active", "weakened"].includes(x.status));
  const closed = current.filter(x => !["favored", "active", "weakened"].includes(x.status));
  h += `<p class="hint">Authoritative ledger of what the team currently believes, what evidence would change its mind, and why ruled-out ideas were falsified, inconclusive, or abandoned.</p>`;
  if (live.length) {
    h += `<h3>Active &amp; contending (${live.length})</h3>` + live.map(hypCardHtml).join("");
  } else {
    h += `<p class="hint">No active hypotheses right now.</p>`;
  }
  if (closed.length) {
    const counts = ["falsified", "inconclusive", "abandoned"]
      .map(st => { const n = closed.filter(x => x.status === st).length; return n ? `${n} ${st}` : ""; })
      .filter(Boolean).join(" · ");
    const ck = "hyp-closed";
    h += `<details class="hyp-closed" data-open="${ck}"${xpOpen.has(ck) ? " open" : ""}>
      <summary>Ruled out &amp; closed (${closed.length}${counts ? ` — ${counts}` : ""})</summary>
      ${closed.map(hypCardHtml).join("")}
    </details>`;
  }
  if (historical.length) {
    h += `<h3>Historical review (${historical.length})</h3>
      <p class="hint">Reconstructed from earlier findings. Dates show when the evidence was reviewed.</p>`
      + historical.map(hypCardHtml).join("");
  }
  return h;
}
function findingProvChips(prov) {
  if (!prov) return "";
  const out = [];
  const ms = prov.mode_summary || "unknown";
  if (ms === "confirmation") {
    out.push(`<span class="prov-chip prov-conf" tabindex="0" data-tip="Every linked experiment ran in confirmation mode." data-tip-title="Confirmation evidence">Confirmation</span>`);
  } else if (ms === "exploration") {
    out.push(`<span class="prov-chip prov-dev" tabindex="0" data-tip="Every linked experiment ran in exploration / development mode." data-tip-title="Development evidence">Development</span>`);
  } else if (ms === "mixed") {
    out.push(`<span class="prov-chip prov-mixed" tabindex="0" data-tip="Backing claims combine exploration and confirmation results." data-tip-title="Mixed provenance">Mixed mode</span>`);
  } else {
    const tip = (prov.linked_results || []).length
      ? "At least one linked result lacks a unique research mode (exploration vs confirmation)."
      : "No linked experiment row directly recorded a research mode.";
    out.push(`<span class="prov-chip prov-unk" tabindex="0" data-tip="${esc(tip)}" data-tip-title="Mode unknown">Mode unknown</span>`);
  }
  if ((prov.shared_results || []).length) {
    const ids = prov.shared_results.map(s => s.id).join(", ");
    out.push(`<span class="prov-chip prov-warn" tabindex="0" data-tip="Multiple backing claims cite the same result (${esc(ids)}). Count this as one observation, not independent replication." data-tip-title="Shared result">Shared result · 1 obs</span>`);
  }
  if ((prov.superseded_results || []).length) {
    const pairs = prov.superseded_results.map(s => `${s.id} → ${s.by}`).join("; ");
    out.push(`<span class="prov-chip prov-warn" tabindex="0" data-tip="A cited result has a later correction or clarification: ${esc(pairs)}." data-tip-title="Superseded result">Superseded result</span>`);
  }
  if ((prov.missing_result_claims || []).length && (prov.linked_results || []).length) {
    out.push(`<span class="prov-chip prov-unk" tabindex="0" data-tip="Backing claims without a direct result link: ${esc(prov.missing_result_claims.join(", "))}." data-tip-title="Unlinked claim">${prov.missing_result_claims.length} without result</span>`);
  }
  return out.join("");
}

function topicCardHtml(k) {
  const needs = k.state === "needs_review", susp = k.state === "suspended";
  const prov = findingProvChips(k.provenance);
  const revMeta = [k.retrospective ? "Retrospective" : "", k.revision ? `rev ${k.revision}` : "", k.checkpoint != null ? `c${String(k.checkpoint).padStart(2, "0")}` : ""].filter(Boolean).join(" · ");
  const wordingChip = (k.wording_changed || []).length
    ? `<span class="prov-chip prov-unk" tabindex="0" data-tip="Claim text changed since publication while status and evidence links stayed identical: ${esc(k.wording_changed.join(", "))}." data-tip-title="Wording edited">Claim wording edited</span>`
    : "";
  const reviewBanner = needs && (k.needs_review_reasons || []).length
    ? `<div class="kb-review-note"><strong>Needs review (withheld from planner):</strong> ${mdInline(k.needs_review_reasons.join(" "))}</div>`
    : "";
  const sm = k.sources_meta || {};
  const srcChips = [
    ...(sm.findings || []).map(f => f.status !== "missing"
      ? `<button type="button" class="src" data-xfinding="${esc(f.id)}" title="${esc(f.statement || f.id)}">${esc(f.milestone ? `${f.milestone} · ${f.id}` : f.id)}</button>`
      : `<span class="hint"><code>${esc(f.id)}</code> (missing)</span>`),
    ...(sm.claims || []).map(c => c.status !== "missing"
      ? `<button type="button" class="src" data-xclaim="${esc(c.id)}" title="${esc(c.statement || c.id)}">${esc(c.milestone ? `${c.milestone} · ${c.id}` : c.id)}</button>`
      : `<span class="hint"><code>${esc(c.id)}</code> (missing)</span>`),
    ...((k.provenance?.linked_results || []).slice(0, 4).map(rid =>
      `<button type="button" class="src" data-xexp="${esc(rid)}">${esc(rid)}</button>`)),
  ].join("");
  const contrasts = (sm.contrasts || []).length
    ? `<div class="kb-row"><span class="lbl">Contrasts with</span><ul class="kb-contrasts">${sm.contrasts.map(c => {
        const link = c.kind === "finding"
          ? `<button type="button" class="link" data-xfinding="${esc(c.id)}"><code>${esc(c.id)}</code></button>`
          : c.kind === "claim"
            ? `<button type="button" class="link" data-xclaim="${esc(c.id)}"><code>${esc(c.id)}</code></button>`
            : `<code>${esc(c.id)}</code>`;
        return `<li>${link}${c.milestone ? ` <span class="hint">(${esc(c.milestone)})</span>` : ""} — ${esc(c.note)}</li>`;
      }).join("")}</ul></div>`
    : "";
  const acts = SNAP ? "" : `<div class="kb-acts">
    <button type="button" class="quiet" data-topic-ask="${esc(k.id)}">Question this</button>
    <button type="button" class="quiet" data-topic-op="${susp ? "restore" : "suspend"}" data-topic-id="${esc(k.id)}">${susp ? "Restore" : "Suspend"}</button>
  </div>`;
  const histKey = "kb-hist:" + k.id;
  const histHtml = (k.history || []).length
    ? `<details class="kb-hist" data-open="${esc(histKey)}"${xpOpen.has(histKey) ? " open" : ""}><summary>Revision history (${k.history.length} earlier)</summary>
        <ol class="kb-hist-list">${[...k.history].reverse().map(h => `<li><strong>rev ${esc(h.revision)}</strong>${h.checkpoint != null ? ` (c${String(h.checkpoint).padStart(2, "0")})` : ""}: ${esc(h.reason || "")}${h.takeaway ? `<div class="hint">${esc(h.takeaway)}</div>` : ""}</li>`).join("")}</ol>
      </details>`
    : "";
  return `<article class="kb-card${needs ? " kb-needs" : ""}${susp ? " kb-susp" : ""}" data-topic="${esc(k.id)}">
    <div class="kb-head">
      <strong class="kb-title">${esc(k.topic)}</strong>
      <span class="kb-badges">${needs ? pill("fs-in_question", "Needs review") : ""}${susp ? pill("hyp-abandoned", "Suspended") : ""}${prov}${wordingChip}</span>
      ${revMeta ? `<span class="hint kb-rev">${esc(revMeta)}</span>` : ""}
    </div>
    ${reviewBanner}
    <p class="kb-takeaway">${esc(k.takeaway)}</p>
    ${k.explanation ? `<p class="kb-exp">${esc(k.explanation)}</p>` : ""}
    <div class="kb-row kb-limits"><span class="lbl">Limits</span> ${esc(k.limits)}</div>
    ${contrasts}
    <div class="kb-foot">
      <div class="kb-srcs"><span class="lbl">View evidence</span> ${srcChips || `<span class="hint">None linked</span>`}</div>
      ${acts}
    </div>
    ${histHtml}
  </article>`;
}

function topicsHtml() {
  const items = XP.knowledge || [];
  const needReview = items.filter(k => k.state === "needs_review");
  const current = items.filter(k => k.state === "current");
  const suspended = items.filter(k => k.state === "suspended");

  let h = `<h2 class="xh">Knowledge &amp; cross-study findings</h2>
    <p class="hint">Planner-curated topic syntheses with pinned source checks, paired with a cross-milestone browser of every finding and its provenance.</p>`;

  if (needReview.length) {
    h += `<h3>Needs review (${needReview.length})</h3>` + needReview.map(topicCardHtml).join("");
  }
  if (current.length) {
    h += `<h3>Cross-study syntheses (${current.length})</h3>` + current.map(topicCardHtml).join("");
  } else if (!needReview.length) {
    h += `<div class="kb-empty hint">No cross-study topic syntheses saved yet. The planner can publish concise syntheses in <code>research/knowledge.jsonl</code> at full checkpoints once findings accumulate across workstreams.</div>`;
  }
  if (suspended.length && !SNAP) {
    const sk = "topics-suspended";
    h += `<details class="hyp-closed" data-open="${sk}"${xpOpen.has(sk) ? " open" : ""}>
      <summary>Suspended syntheses (${suspended.length})</summary>
      ${suspended.map(topicCardHtml).join("")}
    </details>`;
  }

  // Stage A1: All findings with mechanical provenance filters
  const allFindings = Object.values(XP.findings || {}).filter(f => !f.dropped);
  const fo = {in_question: 0, established: 1, emerging: 2, unsupported: 3};
  allFindings.sort((a, b) => (fo[a.status] ?? 9) - (fo[b.status] ?? 9) || String(a.milestone || "").localeCompare(String(b.milestone || "")) || a.id.localeCompare(b.id));
  const msIds = [...new Set(allFindings.map(f => f.milestone).filter(Boolean))];
  const q = xpTopQuery.trim().toLowerCase();
  const filtered = allFindings.filter(f => {
    if (xpTopStatus !== "all" && f.status !== xpTopStatus) return false;
    if (xpTopMs !== "all" && f.milestone !== xpTopMs) return false;
    const p = f.provenance || {};
    if (xpTopProv === "confirmation" && p.mode_summary !== "confirmation") return false;
    if (xpTopProv === "exploration" && p.mode_summary !== "exploration") return false;
    if (xpTopProv === "mixed" && p.mode_summary !== "mixed") return false;
    if (xpTopProv === "unknown" && p.mode_summary !== "unknown") return false;
    if (xpTopProv === "superseded" && !(p.superseded_results || []).length) return false;
    if (xpTopProv === "shared" && !(p.shared_results || []).length) return false;
    if (q) {
      const P = plainOf("fd:" + f.id);
      const hay = [f.id, f.milestone, f.statement, f.why, P?.gist, P?.why, ...(f.claims || []), ...(p.linked_results || [])].filter(Boolean).join(" ").toLowerCase();
      if (!q.split(/\s+/).every(tok => hay.includes(tok))) return false;
    }
    return true;
  });

  h += `<h3 class="kb-all-h">All findings <span class="hint">${filtered.length} of ${allFindings.length}</span></h3>`;
  if (!allFindings.length) {
    return h + `<p class="hint">No findings recorded yet.</p>`;
  }
  const msSelect = msIds.length > 1
    ? `<select id="top-ms" aria-label="Filter by milestone"><option value="all">All milestones</option>${msIds.map(id => `<option value="${esc(id)}"${xpTopMs === id ? " selected" : ""}>${esc(id)}</option>`).join("")}</select>`
    : "";
  h += `<div class="kb-filters">
    <input type="search" id="top-q" value="${esc(xpTopQuery)}" placeholder="Filter findings by topic, mechanism, claim or result…">
    <select id="top-status" aria-label="Filter by status">
      <option value="all"${xpTopStatus === "all" ? " selected" : ""}>All statuses</option>
      <option value="established"${xpTopStatus === "established" ? " selected" : ""}>Established</option>
      <option value="emerging"${xpTopStatus === "emerging" ? " selected" : ""}>Emerging</option>
      <option value="in_question"${xpTopStatus === "in_question" ? " selected" : ""}>In question</option>
      <option value="unsupported"${xpTopStatus === "unsupported" ? " selected" : ""}>No support yet</option>
    </select>
    <select id="top-prov" aria-label="Filter by provenance">
      <option value="all"${xpTopProv === "all" ? " selected" : ""}>All provenance</option>
      <option value="confirmation"${xpTopProv === "confirmation" ? " selected" : ""}>Confirmation</option>
      <option value="exploration"${xpTopProv === "exploration" ? " selected" : ""}>Development</option>
      <option value="mixed"${xpTopProv === "mixed" ? " selected" : ""}>Mixed mode</option>
      <option value="unknown"${xpTopProv === "unknown" ? " selected" : ""}>Mode unknown</option>
      <option value="superseded"${xpTopProv === "superseded" ? " selected" : ""}>Superseded result</option>
      <option value="shared"${xpTopProv === "shared" ? " selected" : ""}>Shared result (1 obs)</option>
    </select>
    ${msSelect}
  </div>`;

  if (!filtered.length) {
    return h + `<p class="hint">No findings match the current filter.</p>`;
  }
  h += `<div class="kb-f-list">${filtered.map(f => {
    const P = plainOf("fd:" + f.id);
    const liveCount = (f.claims || []).filter(id => XP.claims[id] && XP.claims[id].status !== "retracted").length;
    const why = stripStatusPrefix((P && P.why) || f.why);
    return `<article class="kb-f-row fs-${esc(f.status)}" data-top-finding="${esc(f.id)}">
      <div class="kb-f-h">
        <button type="button" class="src" data-xfinding="${esc(f.id)}">${esc(f.milestone || "Record")}</button>
        ${pill("fs-" + f.status, FS[f.status] || f.status, FS_HELP[f.status])}
        ${liveCount ? findingProvChips(f.provenance) : ""}
        <code class="hint kb-f-id">${esc(f.id)}</code>
        <button type="button" class="quiet kb-f-jump" data-xfinding="${esc(f.id)}">Open (${liveCount} claim${liveCount === 1 ? "" : "s"}) →</button>
      </div>
      <div class="kb-f-stmt">${mdInline(P ? P.gist : f.statement)}</div>
      ${why ? `<div class="hint kb-f-why">${mdInline(why)}</div>` : ""}
    </article>`;
  }).join("")}</div>`;
  return h;
}

function detailHtml() {
  if (xpSel === "goals") {
    const g = XP.goals.replace(/^\s*#\s+[^\n]*\n/, "");
    return `<h2 class="xh">Scientific objective ${askBtn("goals", "goals")}</h2>` + (g.trim() ? `<div class="prose">${md(g, {base: "research/", soft: true})}</div>`
      : `<p class="hint">There's no <code>research/OBJECTIVE.md</code> yet. Add one with the scientific question, why it matters, and what success looks like.</p>`);
  }
  if (xpSel === "capabilities") return capabilitiesHtml();
  if (xpSel === "milestones") return `<h2 class="xh">Milestones</h2>
    <p class="prose">You can work directly from your objective. Add a milestone when you want to track a specific goal and define what counts as done.</p>
    <p><button type="button" data-reedit="milestone">Add a milestone</button></p>`;
  if (xpSel === "topics") return topicsHtml();
  if (xpSel === "hypotheses") return hypothesesHtml();
  if (xpSel === "experiments") return experimentsHtml();
  if (xpSel === "unlinked") return unlinkedHtml();
  if (xpSel === "decisions") return `<h2 class="xh">Your decisions</h2>` + (XP.decisions.length ? decisionsHtml([...XP.decisions].reverse())
    : `<p class="hint">None yet. Your answers to the agents' questions, and the milestone changes you approve or reject, appear here.</p>`);
  const m = XP.milestones.find(x => x.id === xpSel);
  const ps = m.pending.map(c => `<span class="pend">waiting: ${esc(MS_STATUS[c.status] || c.status)}${c.why ? ", " + esc(c.why) : ""}</span>`).join(" ");
  let h = `<h2 class="xh"><span class="mid">${esc(m.id)}</span> ${esc(m.title)} ${pill("ms-" + (m.status || "planned"), MS_STATUS[m.status] || "No status")} ${ps}<span class="xh-acts">${askBtn("milestone", m.id)}</span></h2>`;
  if (m.depends_on) h += `<p class="ms-dep">Depends on ${msLinks(m.depends_on)}</p>`;
  if ((m.capabilities || []).length) h += `<p class="ms-dep">Capabilities: ${m.capabilities.map(c => `<button class="link" data-xsel="capabilities">${esc(c.id)}: ${esc(c.name)}</button>`).join(" · ")}</p>`;
  const P = plainOf("ms:" + m.id), stands = (P && P.stands) || m.stands;
  if (P) h += `<div class="pl-lead"><p class="pl-gist">${mdInline(P.gist)}</p>${P.why ? `<p class="pl-why">${mdInline(P.why)}</p>` : ""}${doubtChip("ms:" + m.id)}</div>`;
  else if (m.objective) h += `<div class="prose">${md(m.objective)}</div>`;
  const now = m.now.map(k => XP.subgoals[k]);
  if (stands || now.length) {
    const nowAsk = now.length === 1 ? askBtn("subgoal", now[0].id) : askBtn("now", m.id);
    h += `<div class="stands">${stands ? `<div class="slbl"><span>Where it stands${m.stands_at ? ` <span class="hint" title="${esc(where(m.stands_at).trim())}">updated ${esc(when(m.stands_at.t))}</span>` : ""}</span></div>
    <div class="prose">${md(stands)}</div>` : ""}${now.length ? `<div class="slbl now-lbl"><span>Being worked on now</span>${nowAsk}</div><ul class="now">${now.map(nowHtml).join("")}</ul>` : ""}</div>`;
  }
  const critList = () => `<ul class="crit">${m.done_when.map((d, i) => {
      const c = m.checks[i], st = (c && c.state) || "open";
      const pc = P && P.checks && P.checks[i] && P.checks[i].what ? P.checks[i] : null;
      const how = stripStatusPrefix(pc ? pc.how : c && c.why);
      const glyph = CHECK_GLYPH[st] || "○", lbl = CHECK[st] || "Not yet", tip = CHECK_TIP[st] || "Not yet met";
      const partlyTag = st === "partly" && !how ? ` <span class="ck-tag">Partly met</span>` : "";
      return `<li data-crit="${i + 1}" class="${st === "moot" ? "crit-moot" : ""}"><span class="ck ck-${esc(st)}" tabindex="0" data-tip="${esc(tip)}" data-tip-title="${esc(lbl)}" aria-label="${esc(lbl)}">${glyph}</span><div><span class="crit-n">#${i + 1}</span> ${mdInline(pc ? pc.what : d)}${partlyTag}${how ? `<div class="ckwhy">${mdInline(how)}</div>` : ""}</div></li>`;
    }).join("")}</ul>`;
  if (m.done_when.length) h += `<h3>Done when</h3>${critList()}`;
  if (m.notes.length) h += `<div class="ms-notes">${md(m.notes.join("\n"))}</div>`;
  return h + evidenceHtml(m);
}

function evidenceHtml(m) {
  let h = "";
  const fs = m.findings.map(id => XP.findings[id]), fo = {in_question: 0, established: 1, emerging: 2, unsupported: 3};
  const liveF = fs.filter(f => !f.dropped).sort((a, b) => (fo[a.status] ?? 9) - (fo[b.status] ?? 9)), dropped = fs.filter(f => f.dropped);
  const loose = sortClaims(m.unplaced.map(id => XP.claims[id])), gone = m.claims.map(id => XP.claims[id]).filter(c => c.status === "retracted");
  const gk = "gone:" + m.id, dk = "dropped:" + m.id;
  if (liveF.length || m.new_findings.length || dropped.length) {
    h += `<h3>Findings</h3>`
      + liveF.map(findingHtml).join("") + m.new_findings.map(newFindingHtml).join("")
      + (dropped.length ? `<details class="gone" data-open="${esc(dk)}"${xpOpen.has(dk) ? " open" : ""}><summary>${dropped.length} dropped</summary>${dropped.map(findingHtml).join("")}</details>` : "");
    if (loose.length || m.new_claims.length)
      h += `<h3>Not under a finding yet</h3>` + loose.map(claimHtml).join("") + m.new_claims.map(newClaimHtml).join("");
  } else {
    h += `<h3>Claims</h3>` + (loose.length || m.new_claims.length
      ? loose.map(claimHtml).join("") + m.new_claims.map(newClaimHtml).join("")
      : `<p class="hint">None yet.</p>`);
  }
  if (gone.length) h += `<details class="gone" data-open="${esc(gk)}"${xpOpen.has(gk) ? " open" : ""}><summary>${gone.length} claim${gone.length === 1 ? "" : "s"} withdrawn or replaced</summary>${gone.map(claimHtml).join("")}</details>`;
  return h;
}

const workTitle = (s) => s.title || s.workstream || s.directive;
const workMeta = (s) => [teamName(s.team), s.steps ? `${s.steps} step${s.steps === 1 ? "" : "s"}` : "no steps yet", s.last_t && "last " + when(s.last_t)].filter(Boolean).join(", ");
function nowHtml(s) {
  return `<li><div class="now-h"><button class="link" data-work="${esc(s.id)}">${esc(workTitle(s))}</button> <span class="hint">${esc(workMeta(s))}</span></div>
    ${s.summary ? `<div class="now-sum">${mdInline(s.summary)}</div>` : ""}</li>`;
}
function workHtml(s) {
  return `${s.summary ? `<p>${mdInline(s.summary)}</p>` : ""}<p class="row">${pill("sub-" + s.status, SUB_STATUS[s.status] || s.status)} <span class="hint">${esc(workMeta(s))}${s.milestone ? `, toward ${esc(s.milestone)}` : ""}</span>${askBtn("subgoal", s.id)}</p>
    ${s.objective ? `<div class="prose"><h4>Objective</h4>${md(s.objective)}</div>` : ""}${s.done_when ? `<div class="prose"><h4>Done when</h4>${md(s.done_when)}</div>` : ""}`;
}
function stepRange(ns) {
  const runs = [];
  for (const n of ns) { const r = runs[runs.length - 1]; if (r && n === r[1] + 1) r[1] = n; else runs.push([n, n]); }
  const parts = runs.map(([a, b]) => a === b ? `${a}` : `${a}–${b}`);
  return (ns.length === 1 ? "step " : "steps ") + (parts.length > 1 ? parts.slice(0, -1).join(", ") + " and " + parts[parts.length - 1] : parts[0]);
}
const originHtml = (c) => c.origin.length ? `<div class="corigin"><span class="lbl">From</span> ${c.origin.map(o =>
  `<button class="link" data-work="${esc(o.work)}">${esc(o.title)}</button> <span class="hint">(${esc(teamName(o.team))}${o.steps.length ? ", " + stepRange(o.steps) : ""})</span>`).join("; ")}</div>` : "";

const CL_ORDER = {contested: 0, supported: 1, proposed: 2, refuted: 3};
const sortClaims = (cs) => [...cs].sort((a, b) => (CL_ORDER[a.status] ?? 9) - (CL_ORDER[b.status] ?? 9));
function findingHtml(f) {
  const key = "finding:" + f.id, live = sortClaims(f.claims.map(id => XP.claims[id]).filter(c => c && c.status !== "retracted"));
  const pend = f.pending.length ? `<div class="cmeta"><span class="pend">waiting: ${f.pending.length === 1 ? "a change" : f.pending.length + " changes"}</span></div>` : "";
  const critChips = (f.criteria || []).map(n => `<button type="button" class="src crit-chip" data-jump-crit="${n}">Criterion ${n}</button>`).join("");
  const P = !f.dropped && plainOf("fd:" + f.id), why = stripStatusPrefix((P && P.why) || f.why);
  const whyRow = f.dropped
    ? (f.drop_why ? `<div class="cwhy"><span class="lbl">Dropped</span> ${mdInline(f.drop_why)}</div>` : "")
    : (why || critChips) ? `<div class="cwhy">${why ? `<span class="lbl">Why it matters</span> ${mdInline(why)} ` : ""}${critChips}</div>` : "";
  const provRow = !f.dropped && live.length && f.provenance ? `<div class="fprov">${findingProvChips(f.provenance)}</div>` : "";
  return `<div class="finding fs-${esc(f.status)}" data-finding="${esc(f.id)}"><div class="chead">${pill("fs-" + f.status, FS[f.status] || f.status, FS_HELP[f.status])}<span class="fstate">${mdInline(P ? P.gist : f.statement)}</span>${askBtn("finding", f.id)}</div>
    ${provRow}${whyRow}${pend}${P ? doubtChip("fd:" + f.id) : ""}
    ${live.length ? `<details data-open="${esc(key)}"${xpOpen.has(key) ? " open" : ""}><summary>${live.length} claim${live.length === 1 ? "" : "s"}</summary>${live.map(claimHtml).join("")}</details>`
      : `<p class="hint">No claims under it yet.</p>`}</div>`;
}
function newFindingHtml(f) {
  return `<div class="finding pending-new"><div class="chead">${pill("fs-new", "New")}<span class="fstate">${mdInline(f.statement)}</span></div>
    <div class="cmeta"><span class="hint">from the planner; it joins the record at the next checkpoint</span></div></div>`;
}
const clipText = (t, n) => { t = String(t || "").replace(/\s+/g, " ").trim(); return t.length <= n ? t : t.slice(0, n).replace(/\s+\S*$/, "") + "…"; };

function srcKind(e) {
  if (e.kind === "result") return "experiment";
  if (e.kind === "commit") return "commit";
  const f = String(e.ref).toLowerCase();
  if (e.image) return "figure";
  if (/(^|\/)tests?\/|(^|\/)test_[^/]*$|_test\.[a-z]+$/.test(f)) return "test";
  if (/review/.test(f)) return "review";
  if (/report/.test(f)) return "report";
  if (/\.(py|js|ts|rs|go|c|cc|cpp|h|java|jl|r|sh)$/.test(f)) return "code";
  if (/\.(json|jsonl|csv|tsv|xml|npz|npy|parquet|pkl|pt|h5)$/.test(f)) return "data";
  if (/\.(md|txt|tex|pdf|html)$/.test(f)) return "document";
  return "file";
}
const srcTag = (c, e, i) => `<button class="src" data-src="${esc(c.id)}" data-srci="${i}" title="${esc(e.ref)}">${esc(srcKind(e))}</button>`;
function evidenceList(c, P) {
  const groups = [], byText = {}, bare = [];
  c.evidence.forEach((e, i) => {
    const k = String(e.shows || "").trim();
    if (!k) return bare.push(i);
    if (!byText[k]) groups.push(byText[k] = {text: k, idx: []});
    byText[k].idx.push(i);
  });
  let h = groups.map(g => `<li>${mdInline((P && P.evidence && P.evidence[String(g.idx[0])]) || g.text)} <span class="srcs">${g.idx.map(i => srcTag(c, c.evidence[i], i)).join("")}</span></li>`).join("");
  if (bare.length) h += `<li class="bare"><span class="hint">${groups.length ? "Other sources" : "Sources"}</span> <span class="srcs">${bare.map(i => srcTag(c, c.evidence[i], i)).join("")}</span></li>`;
  return h ? `<ul class="evid">${h}</ul>` : `<p class="hint">No evidence linked yet.</p>`;
}
function sourceHtml(e, claimId = "", evIdx = -1) {
  const row = (k, v) => v ? `<div><span class="lbl">${k}</span> ${v}</div>` : "";
  const by = [e.team && esc(teamName(e.team)), e.step && "step " + esc(e.step), e.checkpoint !== undefined && e.checkpoint !== null && "checkpoint " + esc(e.checkpoint)].filter(Boolean).join(", ");
  let h = e.shows ? `<p>${mdInline(e.shows)}</p>` : "";
  if (e.kind === "result") {
    const r = e.result;
    if (e.evidence_status && e.evidence_status !== "current")
      h += `<p class="note bad">Evidence is ${esc(e.evidence_status)}. Reassess this conclusion.</p>`;
    h += row("Experiment", `<code>${esc(e.ref)}</code> <button type="button" class="quiet" data-xexp="${esc(e.ref)}">Open in Experiments</button> <button type="button" class="quiet" data-code="experiment" data-codeid="${esc(e.ref)}">Code</button> <button type="button" class="quiet" data-viz="experiment" data-vizid="${esc(e.ref)}">Open in Visualization</button>`) + (!r ? `<p class="hint">It's no longer in the experiment registry.</p>`
      : row("Research mode", esc(r.mode || "unknown")) + row("Hypothesis", esc(r.hypothesis)) + row("Expected", esc(r.expected)) + row("Measured", r.metrics && `<code>${esc(r.metrics)}</code>`)
        + row("Notes", esc(r.notes)) + row("Command", r.command && `<code>${esc(r.command)}</code>`)
        + row("Commit", r.commit && `<button type="button" class="link" data-preview-commit="${esc(String(r.commit))}"><code>${esc(String(r.commit).slice(0, 10))}</code>${SNAP ? "" : " (open diff in File Explorer)"}</button>`));
  } else if (e.kind === "commit") {
    h += row("Commit", `<code>${esc(e.ref)}</code>`) + row("Message", e.subject ? esc(e.subject) : `<span class="hint">not found in this repository</span>`)
      + (e.subject ? `<div style="margin:8px 0"><button type="button" data-preview-commit="${esc(e.ref)}">${SNAP ? "Show the commit" : "Open diff in File Explorer"}</button></div>` : "");
  } else {
    const vizAttr = claimId && evIdx >= 0 ? `data-viz="evidence" data-vizid="${esc(claimId + ":" + evIdx)}"` : `data-viz="file" data-vizid="${esc(e.ref)}"`;
    h += row("File", `<code>${esc(e.ref)}</code>${e.exists === false ? ` <span class="hint">(missing now)</span>` : ""}`)
      + (e.image && e.exists ? `<div><img class="thumb" alt="" src="${esc(fileUrl(SEL, e.ref))}"></div>`
        : e.exists !== false ? `<div class="row" style="margin:8px 0"><button type="button" data-preview-file="${esc(e.ref)}">${SNAP ? "Open" : "Open in File Explorer"}</button><button type="button" class="quiet" ${vizAttr}>Open in Visualization</button></div>` : "");
  }
  return h + row("Linked by", esc(whoName(e.by)) + (by ? ` <span class="hint">(${by})</span>` : "") + `, ${esc(when(e.t))}`);
}
const WHY_LABEL = {supported: "Basis", contested: "In doubt", refuted: "Why refuted", retracted: "Withdrawn", proposed: "Note"};
function claimWhy(c) { const h = [...c.history].reverse().find(h => h.status === c.status && h.why); return h ? h.why : ""; }
function historyHtml(c) {
  return `<ol class="trail">${[...c.history].reverse().map(h => `<li title="${esc(where(h).trim())}">${pill("cs-" + h.status, CL_STATUS[h.status] || h.status)}
    <span class="hint">${esc(whoName(h.by))}, ${esc(when(h.t))}</span>${h.why ? `<div class="hwhy">${mdInline(h.why)}</div>` : ""}</li>`).join("")}</ol>`;
}
function claimHtml(c) {
  const key = "claim:" + c.id, why = claimWhy(c);
  const evn = c.pending.filter(p => p.do === "claim_evidence").length;
  const pend = [...c.pending.filter(p => p.do === "claim_status").map(p => `<span class="pend">waiting: ${esc(CL_STATUS[p.status] || p.status)}</span>`),
                ...(evn ? [`<span class="pend">waiting: ${evn === 1 ? "a new source" : evn + " new sources"}</span>`] : [])].join(" ");
  const canChallenge = running() && !["contested", "refuted", "retracted"].includes(c.status) && !c.pending.some(p => p.status === "contested");
  const n = c.evidence.length, P = c.status !== "retracted" && plainOf("cl:" + c.id), pwhy = stripStatusPrefix((P && P.why) || why);
  const badges = c.badges.map(b => `<span class="badge" tabindex="0" data-tip="${esc(BADGE_HELP[b] || "")}" data-tip-title="${esc(b)}">${esc(b)}</span>`).join("");
  const meta = (badges || pend) ? `<div class="cmeta">${badges}${pend ? ` ${pend}` : ""}</div>` : "";
  return `<div class="claim cs-${esc(c.status)}" data-claim="${esc(c.id)}"><div class="chead">${pill("cs-" + c.status, CL_STATUS[c.status] || c.status)}<span class="cstate">${mdInline(P ? P.gist : c.statement)}</span>${askBtn("claim", c.id)}</div>
    ${pwhy ? `<div class="cwhy"><span class="lbl">${esc(WHY_LABEL[c.status] || "Why")}</span> ${mdInline(pwhy)}</div>` : ""}${meta}${P ? doubtChip("cl:" + c.id) : ""}
    <details data-open="${esc(key)}"${xpOpen.has(key) ? " open" : ""}><summary>${n ? `Evidence (${n}) &amp; history` : "History"}</summary>
      ${n ? `<h4>What it rests on</h4>${evidenceList(c, P)}` : ""}
      ${originHtml(c)}
      <h4>How it got here</h4>${historyHtml(c)}
      ${(n || c.origin.length || canChallenge) ? `<div class="row">${(n || c.origin.length) ? `<button type="button" class="quiet" data-code="claim" data-codeid="${esc(c.id)}">View code</button>` : ""}${n ? `<button type="button" class="quiet" data-viz="claim" data-vizid="${esc(c.id)}">Visualize evidence</button>` : ""}${canChallenge ? `<button data-challenge="${esc(c.id)}">Challenge this claim…</button>` : ""}</div>` : ""}
    </details></div>`;
}
function newClaimHtml(c) {
  return `<div class="claim pending-new"><div class="chead">${pill("cs-proposed", "New")}<span class="cstate">${mdInline(c.statement)}</span></div>
    <div class="cmeta"><code>${esc(c.id)}</code><span class="hint">proposed by ${esc(whoName(c.by))}; it joins the record at the next checkpoint</span></div></div>`;
}

function decisionsHtml(ds) {
  const text = (d) => d.kind === "answer" ? `You answered ${esc(d.agent ? whoIs(d.agent) : "an agent")}${d.qid ? ` (${esc(d.qid)})` : ""}: ${esc(d.answer || "")}`
    : d.kind === "milestone_status" ? `${esc(whoName(d.by))} set ${esc(d.milestone)} to ${esc(MS_STATUS[d.status] || d.status)}${d.why ? ": " + esc(d.why) : ""}`
    : d.kind === "capability_status" ? `${esc(whoName(d.by))} set ${esc(d.capability)} to ${esc(CAP_STATUS[d.status] || d.status)}${d.why ? ": " + esc(d.why) : ""}`
    : d.kind === "capabilities_changed" ? "You edited the technical capabilities" + (d.why ? ": " + esc(d.why) : "")
    : d.kind === "milestones_changed" ? (d.proposal ? `The milestones changed (proposal ${esc(d.proposal)} approved)` : "You edited the milestones") + (d.why ? ": " + esc(d.why) : "")
    : d.kind === "goals_changed" ? "You edited the scientific objective" + (d.why ? ": " + esc(d.why) : "")
      + (d.previous ? `<details><summary>Previous goal</summary>${md(d.previous)}</details>` : "")
    : d.kind === "proposal_rejected" ? `You rejected milestone proposal ${esc(d.proposal || "")}${d.why ? ": " + esc(d.why) : ""}`
    : esc(d.kind || "decision");
  return `<ul class="plain decisions">${ds.map(d => `<li><span class="grow">${text(d)}</span><span class="hint">${esc(when(d.t))}</span></li>`).join("")}</ul>`;
}

function unlinkedHtml() {
  const u = XP.unlinked || {}, project = XP.project || u;
  const findings = project.findings || [], claims = project.claims || [];
  const placed = new Set(findings.flatMap(id => XP.findings[id]?.dropped ? [] : XP.findings[id]?.claims || []));
  const title = XP.milestones.length ? "Not tied to a milestone" : "Findings &amp; claims";
  let h = `<h2 class="xh">${title}</h2>`;
  if (!XP.milestones.length || claims.length || findings.length || project.new_claims?.length || project.new_findings?.length) {
    h += evidenceHtml({id: "project", findings, claims, new_claims: project.new_claims || [],
      new_findings: project.new_findings || [],
      unplaced: claims.filter(id => !placed.has(id) && XP.claims[id].status !== "retracted")});
  }
  if (!XP.milestones.length) return h;
  if (u.subgoals.length) h += `<h3>Work without a milestone</h3><ul class="plain">` + u.subgoals.map(k => XP.subgoals[k]).map(s =>
    `<li><button class="link" data-work="${esc(s.id)}">${esc(workTitle(s))}</button> <span class="hint">${esc(workMeta(s))}</span></li>`).join("") + `</ul>`;
  if (u.steps.length) h += `<h3>Steps <span class="hint">${u.steps_total} in all${u.steps_total > u.steps.length ? `, the last ${u.steps.length} shown` : ""}</span></h3>
    <ul class="plain">${[...u.steps].reverse().map(s => `<li><strong>${esc(teamName(s.team))}</strong><span class="grow">step ${esc(s.step)}${s.workstream ? ` (${esc(s.workstream)})` : ""}${s.summary ? ": " + esc(s.summary) : ""}</span><span class="hint">${esc(when(s.t))}</span></li>`).join("")}</ul>`;
  if (u.results.length) h += `<h3>Experiments not used as evidence <span class="hint">${u.results_total} in all${u.results_total > u.results.length ? `, the last ${u.results.length} shown` : ""}</span></h3>
    <ul class="plain">${[...u.results].reverse().map(r => `<li><button class="link" data-xexp="${esc(r.id)}"><code>${esc(r.id)}</code></button><span class="grow">${esc(r.what)}</span><span class="hint">${esc([r.team && teamName(r.team), r.step && "step " + r.step].filter(Boolean).join(", "))}</span></li>`).join("")}</ul>`;
  return h;
}

// ── actions ──
document.addEventListener("click", async (e) => {   // write/rewrite summaries now, or stop writing them
  const b = e.target.closest("[data-plain]"); if (!b || !SEL) return;
  const op = b.dataset.plain, milestone = b.dataset.plainMs || "";
  b.disabled = true;
  const payload = {repo: SEL, op};
  if (milestone) payload.milestone = milestone;
  const r = await post("/api/plain", payload);
  if (!r.ok) { b.disabled = false; tell(op === "stop" ? "Couldn't cancel generation" : "Couldn't rewrite summaries", `<p>${esc(r.msg || "Something went wrong.")}</p>`); }
  else if (r.up_to_date) { b.disabled = false; toast("All summaries are already up to date."); }
  else if (op === "stop") toast("Canceling summaries…");
  else if (op === "rewrite") toast(milestone ? `Rewriting ${milestone} summaries…` : "Rewriting all milestone summaries from scratch…");
  else if (op === "refresh") toast("Updating changed summaries…");
  loadExplorer(true);
});
document.addEventListener("change", (e) => {
  const t = e.target;
  if (t.matches && t.matches("[data-exp-cmp]")) {
    const id = t.dataset.expCmp;
    if (t.checked) {
      if (!xpExpCompare.includes(id)) xpExpCompare = [...xpExpCompare.slice(-1), id];
    } else {
      xpExpCompare = xpExpCompare.filter(x => x !== id);
    }
    renderExplorer();
    return;
  }
  if (t.id === "exp-hyp") { xpExpHyp = t.value; renderExplorer(); return; }
  if (t.id === "exp-kind") { xpExpKind = t.value; renderExplorer(); return; }
  if (t.id === "exp-mode") { xpExpMode = t.value; renderExplorer(); return; }
  if (t.id === "exp-ms") { xpExpMs = t.value; renderExplorer(); return; }
  if (t.id === "exp-team") { xpExpTeam = t.value; renderExplorer(); return; }
  if (t.id === "top-status") { xpTopStatus = t.value; renderExplorer(); return; }
  if (t.id === "top-prov") { xpTopProv = t.value; renderExplorer(); return; }
  if (t.id === "top-ms") { xpTopMs = t.value; renderExplorer(); return; }
});
document.addEventListener("input", (e) => {
  if (e.target && e.target.id === "exp-q") {
    xpExpQuery = e.target.value;
    const pos = e.target.selectionStart;
    renderExplorer();
    const inp = $("#exp-q");
    if (inp) { inp.focus(); try { inp.setSelectionRange(pos, pos); } catch (_) {} }
  }
  if (e.target && e.target.id === "top-q") {
    xpTopQuery = e.target.value;
    const pos = e.target.selectionStart;
    renderExplorer();
    const inp = $("#top-q");
    if (inp) { inp.focus(); try { inp.setSelectionRange(pos, pos); } catch (_) {} }
  }
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-exp-more],[data-exp-group],[data-xsel],[data-xclaim],[data-xfinding],[data-xexp],[data-xknowledge],[data-xhyp],[data-topic-ask],[data-topic-op],[data-expf],[data-expv],[data-expsort],[data-exp-cmp-clear],[data-jump-crit],[data-src],[data-work],[data-challenge],[data-approve],[data-reject]"); if (!b) return;
  const d = b.dataset;
  if (d.topicAsk) {
    const k = (XP?.knowledge || []).find(x => x.id === d.topicAsk);
    const label = k ? `“${k.topic}” (\`${k.id}\`)` : `\`${d.topicAsk}\``;
    fillPlannerComposer(`Regarding the topic synthesis ${label}: `);
    return;
  }
  if (d.topicOp && d.topicId) {
    b.disabled = true;
    const r = await post("/api/knowledge", {repo: SEL, op: d.topicOp, id: d.topicId});
    if (!r.ok) { b.disabled = false; toast(r.msg || "Couldn't update topic synthesis"); return; }
    toast(d.topicOp === "suspend" ? "Synthesis suspended" : "Synthesis restored");
    loadExplorer(true);
    return;
  }
  if (d.xfinding) { if ($("#dlg").open) $("#dlg").close(); openFinding(d.xfinding); return; }
  if (d.jumpCrit) {
    const li = $("#explorer")?.querySelector(`.crit li[data-crit="${CSS.escape(d.jumpCrit)}"]`);
    if (li) { li.classList.remove("flash"); void li.offsetWidth; li.classList.add("flash"); li.scrollIntoView({block: "center", behavior: "smooth"}); }
    return;
  }
  if (d.expMore !== undefined) { xpExpLimit += 30; renderExplorer(); return; }
  if (d.expGroup) {
    const key = "group:" + d.expGroup;
    xpOpen.has(key) ? xpOpen.delete(key) : xpOpen.add(key);
    renderExplorer();
    return;
  }
  if (d.expf) { xpExpFilter = d.expf; renderExplorer(); return; }
  if (d.expv) { xpExpView = d.expv; store.set("xpExpView:" + SEL, xpExpView); renderExplorer(); return; }
  if (d.expsort) {
    xpExpSort = xpExpSort.col === d.expsort ? {col: d.expsort, dir: xpExpSort.dir === "desc" ? "asc" : "desc"} : {col: d.expsort, dir: "desc"};
    renderExplorer(); return;
  }
  if (d.expCmpClear !== undefined) { xpExpCompare = []; renderExplorer(); return; }
  if (d.xknowledge) { if ($("#dlg").open) $("#dlg").close(); openTopic(d.xknowledge); return; }
  if (d.xhyp !== undefined) { if ($("#dlg").open) $("#dlg").close(); openHypothesis(d.xhyp, d.revision); return; }
  if (d.xexp) { if ($("#dlg").open) $("#dlg").close(); openExperiment(d.xexp); return; }
  if (d.work) { const s = XP && XP.subgoals[d.work]; if (s) tell(workTitle(s), workHtml(s)); return; }
  if (d.src) { const ev = XP && XP.claims[d.src] && XP.claims[d.src].evidence[+d.srci]; if (ev) tell(`The ${srcKind(ev)} behind it`, sourceHtml(ev, d.src, +d.srci)); return; }
  if (d.xclaim && b.closest("#explorer")) { xpFocus = d.xclaim; renderExplorer(); return; }
  if (d.xsel) { xpSel = d.xsel; store.set("xp:" + SEL, xpSel); renderExplorer(); $("#explorer .xdetail").scrollTop = 0; return; }
  if (d.challenge) {
    const why = await ask({title: "Challenge this claim?", body: `<p>It's marked <strong>contested</strong> at the next checkpoint, and the planner is told why, so the teams can work out what would settle it.</p><p>What makes you doubt it?</p>`, input: "", ok: "Challenge"});
    if (why === null || !why.trim()) return;
    const r = await runCmd("record_change", [JSON.stringify({do: "claim_status", claim: d.challenge, status: "contested", why: why.trim()})]);
    toast(r.ok ? "Challenged" : "Couldn't challenge it"); if (!r.ok) tell("Couldn't challenge it", `<p>${esc(r.msg)}</p>`);
    loadExplorer(true); return;
  }
  if (d.approve) {
    if (!await ask({title: "Approve the new milestones?", body: "<p>They replace the current milestones at the next checkpoint. Statuses changed since the planner wrote them are kept.</p>", ok: "Approve"})) return;
    const r = await runCmd("approve", [d.approve]); toast(r.ok ? "Approved" : "Couldn't approve it"); if (!r.ok) tell("Couldn't approve it", `<p>${esc(r.msg)}</p>`);
    loadExplorer(true); return;
  }
  if (d.reject) {
    const why = await ask({title: "Reject the proposal?", body: "<p>The milestones stay as they are, and the planner is told why.</p><p>Why?</p>", input: "", ok: "Reject"});
    if (why === null) return;
    const r = await runCmd("reject", [d.reject, why.trim()]); toast(r.ok ? "Rejected" : "Couldn't reject it"); if (!r.ok) tell("Couldn't reject it", `<p>${esc(r.msg)}</p>`);
    loadExplorer(true);
  }
});
setInterval(() => { if (VIEW === "explorer" && (!window.SSE_OK || (XP && XP.plain && XP.plain.busy))) loadExplorer(); }, 3000);
