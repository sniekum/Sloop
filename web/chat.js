// The Research Advisor (read-only chat drawer): ask a model about the project, red-team claims, walk through
// decisions, toggle Plain vs Technical depth, and optionally draft messages for the Planner or Reporter.
const chDrafts = new Map();   // repo -> {text, about}
// One right-hand drawer per project. Honor the old Advisor preference on upgrade.
function savedDrawer(repo) {
  if (SNAP || !repo) return "";
  return store.get("drawer:" + repo, store.get("chatOpen:" + repo, false) ? "advisor" : "");
}
let drawer = "";
const savedChatDepth = (repo = SEL) => (repo ? store.get("chatDepth:" + repo, "plain") : "plain") === "technical" ? "technical" : "plain";
let CH = null, chRepo = null, chSig = "", chPoll = null, chOpen = false, chAbout = null;
let chDepth = savedChatDepth(SEL);
const chSending = new Set();

function chatLooking() {
  if (inStorySlides() && SL && SL.on) {
    const s = slList(SL), x = s[Math.min(slIdx, s.length - 1)];
    const old = SL.versions && SL.versions.length && SL.v && SL.v !== SL.versions[0].v ? `, in version ${SL.v} (not the latest)` : "";
    return x ? `Story · Slides, slide ${slIdx + 1} of ${s.length} (“${x.title}”)${old}` : "Story · Slides";
  }
  if (inStoryProgress()) return "Story · Progress — " + ($("#tl-story h2")?.textContent || "latest");
  if (inStoryHow() && XP && XP.on) {
    const part = XP.capabilities?.find(c => "part:" + c.id === xpSel);
    if (part) return `Story · How it works — ${part.id} (“${part.name}”)`;
    return `Story · How it works (${xpSel === "synthesis" ? "Putting it together" : "Overview"})`;
  }
  if (inEvidenceExperiments()) return "Evidence · Experiments";
  if (inEvidenceActivity()) return "Evidence · Activity";
  if (inEvidenceRecords() && XP && XP.on) {
    const m = (XP.milestones || []).find(m => m.id === xpSel);
    return m ? `Evidence · Records, milestone ${m.id} (“${m.title}”)` : `Evidence · Records (${xpSel || "records"})`;
  }
  if (VIEW === "viz" && typeof vzCurrent === "function" && vzCurrent()) {
    const v = vzCurrent();
    return `Visualizations, viewing “${v.title}”`;
  }
  if (VIEW === "viz") return "Visualizations";
  if (VIEW === "memory") return "Agent Skills (approved lessons and the planner's notebook)";
  if (VIEW === "code" && typeof cdCurrent === "function" && cdCurrent()) {
    const c = cdCurrent();
    return `File Explorer, ${c.title}${c.lines ? ` (${c.lines})` : ""}`;
  }
  if (VIEW === "code") return "File Explorer";
  if (VIEW === "agents") return `Agents, ${whoIs(selAgent())}'s terminal`;
  return "Overview: requests, status, next steps, independent assessment, teams, and steering";
}

// ── asking about one thing: an Ask button on an item, or text selected anywhere ──
const ABOUT_MAX = 8000;
const clip = (t, n) => (t = String(t || "").replace(/\s+/g, " ").trim()).length > n ? t.slice(0, n - 1) + "…" : t;
function aboutItem(kind, id) {
  const L = [];
  if (kind === "research" && XP) {
    const q = XP.questions?.find(x => x.id === id);
    if (!q) return null;
    const a = answerFor(q);
    L.push(q.question, ...q.issues, a.what_we_know, a.why_uncertain, a.whats_next,
      "Check these underlying records before relying on the summary.",
      ...["claims", "hypotheses", "experiments", "milestones"].map(k => k + " " + q[k].join(", ")));
    return {kind, label:q.question, detail:L.filter(Boolean).join("\n")};
  }
  if (kind === "claim" && XP && XP.claims[id]) {
    const c = XP.claims[id], m = XP.milestones.find(x => x.id === c.milestone);
    L.push(`Claim \`${c.id}\`${m ? ` under milestone ${m.id} (“${m.title}”)` : " in the project record"}. Status: ${c.status}.`, `Statement: ${c.statement}`);
    if (c.evidence.length) L.push("Evidence:", ...c.evidence.map(e => `- ${e.kind} \`${e.ref}\`${e.shows ? `: ${e.shows}` : ""}`));
    L.push("History:", ...c.history.map(h => `- ${h.status}, by ${whoName(h.by)}${where(h)}, ${when(h.t)}${h.why ? `: ${h.why}` : ""}`));
    if ((c.origin || []).length) L.push("It came from:", ...c.origin.map(o => `- “${o.title}” (${teamName(o.team)}'s work, directive file .herdr-loop/directives/${o.work}.md${o.steps.length ? `, steps ${o.steps.join(", ")}` : ""})`));
    return {kind, label: `the claim “${clip(c.statement, 70)}”`, detail: L.join("\n")};
  }
  if (kind === "finding" && XP && (XP.findings || {})[id]) {
    const f = XP.findings[id], m = XP.milestones.find(x => x.id === f.milestone);
    L.push(`Finding \`${f.id}\`${m ? ` under milestone ${m.id} (“${m.title}”)` : " in the project record"}: what the project has learned, written by the planner. Status: ${f.status} (it follows from its claims).`,
      `Statement: ${f.statement}`);
    if (f.why) L.push(`Why it matters: ${f.why}`);
    if (f.dropped) L.push(`Dropped: ${f.drop_why || ""}`);
    L.push("The claims it rests on:", ...f.claims.map(k => XP.claims[k] ? `- \`${k}\` [${XP.claims[k].status}] ${XP.claims[k].statement}` : `- \`${k}\``));
    return {kind, label: `the finding “${clip(f.statement, 70)}”`, detail: L.join("\n")};
  }
  if (kind === "milestone" && XP) {
    const m = XP.milestones.find(x => x.id === id); if (!m) return null;
    L.push(`Milestone ${m.id}, “${m.title}”. Status: ${m.status || "none"}.`);
    if (m.objective) L.push(`Objective: ${m.objective}`);
    if (m.stands) L.push(`Where it stands: ${m.stands}`);
    if (m.done_when.length) L.push("Done when:", ...m.done_when.map((d, i) => `- ${d}${m.checks && m.checks[i] ? ` [${m.checks[i].state}: ${m.checks[i].why}]` : ""}`));
    if (m.depends_on) L.push(`Depends on: ${m.depends_on}`);
    if (m.notes.length) L.push("Notes:", ...m.notes);
    const important = m.claims.map(k => XP.claims[k]).filter(c => c.status === "contested" || c.needs_review
      || [m.stands, ...m.checks.map(x => x?.why)].some(text => text?.includes("#claim-" + c.id + ")")));
    if (important.length) L.push("Cited or disputed claims:", ...important.map(c => `- \`${c.id}\` [${c.status}] ${c.statement}`));
    L.push("Other claims and evidence are in research/CLAIMS.md.");
    if ((m.now || []).length) L.push("Being worked on now (the teams' directives, in .herdr-loop/directives/):", ...m.now.map(k => { const s = XP.subgoals[k]; return `- ${k}: ${s.title || s.workstream || ""}${s.summary ? ` — ${s.summary}` : ""}`; }));
    return {kind, label: `milestone ${m.id}, “${clip(m.title, 60)}”`, detail: L.join("\n")};
  }
  if (kind === "goals" && XP) return {kind, label: "the project's scientific objective", detail: "The scientific objective, from research/OBJECTIVE.md:\n\n" + XP.goals};
  if (kind === "capabilities" && XP) return {kind, label: "the project's technical capabilities", detail: "Technical capabilities, from research/CAPABILITIES.md:\n\n" + (XP.capabilities_text || "(none outlined yet)")};
  if (kind === "subgoal" && XP && XP.subgoals[id]) {
    const s = XP.subgoals[id];
    L.push(`A piece of the teams' work: ${teamName(s.team)}'s directive ${s.directive} (workstream \`${s.workstream || "?"}\`) toward milestone ${s.milestone || "none"}. Status: ${s.status}; ${s.steps} steps so far.`,
      `The directive is in .herdr-loop/directives/${s.id}.md.`);
    if (s.summary) L.push(`In plain words: ${s.summary}`);
    if (s.objective) L.push(`Objective: ${s.objective}`);
    if (s.done_when) L.push(`Done when:\n${s.done_when}`);
    return {kind, label: `the work “${clip(s.title || s.workstream || s.directive, 60)}”`, detail: L.join("\n")};
  }
  if (kind === "now" && XP) {
    const m = XP.milestones.find(x => x.id === id);
    if (!m || !(m.now || []).length) return null;
    L.push(`Active work right now toward milestone ${m.id} (“${m.title}”):`);
    for (const k of m.now) {
      const s = XP.subgoals[k]; if (!s) continue;
      L.push(`- ${teamName(s.team)} — ${s.title || s.workstream || s.directive} (${s.steps} steps; .herdr-loop/directives/${s.id}.md)${s.summary ? `: ${s.summary}` : ""}`);
      if (s.objective) L.push(`  Objective: ${s.objective}`);
    }
    return {kind: "subgoal", label: `current work on ${m.id}`, detail: L.join("\n")};
  }
  if (kind === "slide" && SL) {
    const sl = slList(SL), x = sl[+id]; if (!x) return null;
    const text = x.sec ? x.sec.textContent : x.text;
    return {kind, label: `slide ${+id + 1}, “${clip(x.title, 60)}”`, detail: `Slide ${+id + 1} of ${sl.length} in the deck (.herdr-loop/slides/), “${x.title}”. Its text:\n\n${clip(text, 4000)}`};
  }
  if (kind === "step" && FD) {
    const e = FD.entries.find(x => String(x.n) === String(id)); if (!e) return null;
    L.push(`Step ${e.step} of ${teamName(e.team)} (workstream \`${e.workstream || "?"}\`${e.milestone ? `, toward ${e.milestone}` : ""}), ${when(e.t)}. Status: ${e.status || "?"}.`,
      `Its reports are in .herdr-loop/steps/ (or archived). Summary:\n\n${e.summary || ""}`);
    if ((e.commits || []).length) L.push("Commits:", ...e.commits.map(c => "- " + c));
    if ((e.results || []).length) L.push("Experiments:", ...e.results.map(r => `- ${typeof r === "string" ? r : r.id}`));
    return {kind, label: `step ${e.step} of ${teamName(e.team)}`, detail: L.join("\n")};
  }
  if (kind === "swarm" && FD) {
    const e = FD.entries.find(x => String(x.n) === String(id)); if (!e) return null;
    L.push(`Swarm ${e.swarm_id || ""} round ${e.round || 1}/${e.max_rounds || 1} on ${teamName(e.team)} (goal: ${e.goal || e.workstream || "?"}), ${when(e.t)}. Decision: ${e.decision || "?"}${e.winner ? ` (${e.winner})` : ""}.`,
      `Artifacts are in .herdr-loop/swarms/${e.swarm_id || ""}/.`);
    if (e.summary) L.push(`Summary:\n\n${e.summary}`);
    if ((e.candidates || []).length) {
      L.push("Candidates:", ...e.candidates.map(c => `- ${c.slot} (${c.approach || ""}, ${c.model || ""}, ${c.status || ""}): ${c.metrics || ""}${c.bug_note ? ` | Bugs: ${c.bug_note}` : ""}${c.science_note ? ` | Science: ${c.science_note}` : ""}`));
    }
    return {kind: "step", label: `swarm round ${e.round || 1} of ${teamName(e.team)}`, detail: L.join("\n")};
  }
  if (kind === "checkpoint") {
    const event = FD && feedRows().find(x => x.kind === "checkpoint" && "event:" + x.n === id);
    const c = event ? checkpointData(event) : ST?.state?.checkpoint_list?.find(x => String(x.id) === String(id));
    if (!c) return null;
    const cid = "c" + String(c.id).padStart(2, "0");
    L.push(`Checkpoint ${cid}${c.reason ? ` (${c.reason})` : ""}${c.plan ? `, planner decision: ${c.plan}` : ""}${c.at || c.t ? `, ${when(c.at || c.t)}` : ""}.`);
    if (c.commit) L.push(`Git commit: ${c.commit}${c.tag ? ` (tag ${c.tag})` : ""}.`);
    if (c.planner_file) L.push(`Full planner report: ${c.planner_file}`);
    if (c.digest) L.push(`Planner summary:\n\n${c.digest}`);
    const teams = Array.isArray(c.teams)
      ? c.teams
      : Object.entries(c.teams || {}).map(([tid, w]) => ({id: tid, ...(typeof w === "object" ? w : {workstream: w})}));
    if (teams.length) {
      L.push("Assigned teams:", ...teams.map(t => `- ${teamName(t.id)}: ${t.plain || t.workstream || "?"}${t.milestone ? ` (milestone ${t.milestone})` : ""}`));
    }
    if ((c.experiments || []).length) L.push(`Experiments leading into ${cid}: ${c.experiments.join(", ")}`);
    if ((c.reviews || []).length) L.push("Checkpoint reviews:", ...c.reviews.map(r => `- ${teamName(r.team)} ${nice[r.role] || r.role}: ${r.verdict || "written"}${r.file ? ` (${r.file})` : ""}`));
    if ((c.record || []).length) L.push("Record updates applied:", ...c.record.map(r => `- ${r}`));
    if ((c.merge_notes || []).length) L.push("Merge notes:", ...c.merge_notes.map(n => `- ${n}`));
    return {kind: "checkpoint", id: cid, label: `checkpoint ${cid}`, detail: L.join("\n")};
  }
  if (kind === "briefing" && BR && BR.brief && BR.brief.text) {
    const full = BR.brief.text;
    const text = BR.status?.text ? BR.status.text + "\n\n" + full.slice(briefSections(full).lead.length).trim() : full;
    return {kind: "other", label: "the Project Brief",
            detail: `The current Project Brief (written by ${BR.brief.model || "the briefing model"}):\n\n${clip(text, 6000)}`
              + (BR.assessment?.text ? "\n\nIndependent assessment (advisory only):\n" + BR.assessment.text : "")};
  }
  if (kind === "viz" && typeof vzAboutDetail === "function") {
    return vzAboutDetail(id);
  }
  if (kind === "code" && typeof cdAboutDetail === "function") {
    return cdAboutDetail();
  }
  if (kind === "request" && ST && ST.running) {
    const q = (ST.state.requests || []).find(x => x.id === id); if (!q) return null;
    L.push(`A question to the researcher from ${whoIs(q.agent)} (${q.id}), still waiting for an answer.`);
    if (q.team) L.push(`${teamName(q.team)} is working on \`${q.workstream || "its directive"}\`${q.milestone ? ` toward ${q.milestone}` : ""}${q.step ? `, step ${q.step}` : ""}.`);
    if (q.objective) L.push(`Its directive: ${q.objective}`);
    L.push(`The question:\n\n${q.question}`);
    if (q.report && q.report.trim() !== q.question.trim()) L.push(`Its report so far:\n\n${clip(q.report, 3000)}`);
    return {kind, id: q.id, label: `${whoIs(q.agent)}'s question ${q.id}`, detail: L.join("\n")};
  }
  return null;
}

function renderDepth() {
  $("#depth-plain")?.setAttribute("aria-pressed", chDepth === "plain");
  $("#depth-tech")?.setAttribute("aria-pressed", chDepth === "technical");
}

function askAbout(a) {
  if (!a) return;
  chAbout = {kind: a.kind || "other", id: a.id || "", label: a.label, detail: String(a.detail || "").slice(0, ABOUT_MAX)};
  renderAbout(); setDrawer("advisor");
}
// A filtered card may omit the control. Ask from the full comparison and
// identify the specific arm or step the reader clicked, even after paging.
function experimentAbout(data, scope, siblings) {
  const e = data.experiment, rows = data.group_rows || [e];
  const which = scope === "step" ? `the distinct comparisons in step ${e.step}` :
    scope === "comparison" ? `the comparison including ${e.id}` : `the run ${e.id}`;
  const lines = [`Focus on ${which}. Run ${e.run || "unknown"}, team ${e.team || "unknown"}, step ${e.step ?? "unknown"}.`,
    `Selected experiment ID: ${e.id}`, `Comparison group: ${data.group_key} (${rows.length} runs).`];
  if (scope === "step") lines.push(`Look up each separate comparison from this step. One ID per displayed group: ${clip(siblings.join(", "), 1300)}`);
  if (data.report?.headline) lines.push(clip(data.report.headline, 450));
  if (e.hypothesis || e.expected) lines.push(clip([e.hypothesis, e.expected].filter(Boolean).join(" "), 450));
  lines.push("Selected group excerpt. Check the original records for missing values, corrections, controls and objections.");
  const ordered = [e, ...rows.filter(r => r.id !== e.id).sort((a,b) => Number(!!b.is_baseline) - Number(!!a.is_baseline))];
  for (const r of ordered.slice(0, 12)) {
    const fields = Object.fromEntries(["id","arm","is_baseline","mode","split","review_status","evidence_status",
      "superseded_by","primary_metric","metric_direction","denominator","unit","constraints","budget"].map(k => [k, r[k]]));
    if (r.primary_metric) fields.value = r.metrics?.[r.primary_metric];
    lines.push(clip(JSON.stringify({...fields,metrics:r.metrics}), 900));
  }
  return {kind:"experiment", id:e.id, label:clip(which, 190), detail:lines.join("\n").slice(0, ABOUT_MAX)};
}
const explaining = new Set();
document.addEventListener("click", async ev => {
  const b = ev.target.closest("[data-explain-exp]");
  if (!b || SNAP || !SEL) return;
  const repo = SEL, id = b.dataset.explainExp, scope = b.dataset.explainScope;
  if (explaining.has(repo)) return;
  const siblings = [...(b.closest(".exp-step-group")?.querySelectorAll('[data-explain-scope="comparison"]') || [])]
    .map(x => x.dataset.explainExp);
  explaining.add(repo);
  b.disabled = true;
  b.textContent = "Asking Advisor…";
  try {
    const data = await readSelected("/api/record/experiment?" + new URLSearchParams({repo, id}));
    if (!data || repo !== SEL) return;
    if (!data.ok || data.experiment?.id !== id) throw new Error(data.msg || "Experiment unavailable.");
    const about = experimentAbout(data, scope, siblings);
    const text = "Explain this experiment in plain language. Why did we run it, how did it work, and what did we learn? Walk me through the decisive numbers and baseline, what remains uncertain, and how this affects the larger goal. Keep distinct comparisons separate. If a chart would help, suggest one using a VIZ: draft with the exact experiment IDs.";
    // Use a separate thread. Never submit or clear a draft in the composer.
    const r = await post("/api/chat", {repo, op:"ask", thread:"", depth:"plain", text, about, looking:"Evidence · Experiments"});
    if (repo !== SEL) return;
    setDrawer("advisor", {focus:false});
    if (!r.ok) throw new Error(r.msg || "Could not ask the Advisor.");
    delete $("#chat-msgs").dataset.seen;
  } catch (err) {
    if (repo === SEL) toast(err.message);
  } finally {
    explaining.delete(repo);
    b.disabled = false;
    b.textContent = "Explain this experiment";
  }
});
function renderAbout() {
  const box = $("#chat-about"), ta = $("#chat-text");
  box.hidden = !chAbout;
  box.innerHTML = chAbout ? `<span class="grow">About ${esc(chAbout.label)}</span><button type="button" class="quiet" id="chat-about-x" aria-label="Don't attach it" title="Don't attach it">✕</button>` : "";
  ta.placeholder = chAbout ? "Your question about it" : "Ask anything about the project, red-team a claim, or draft a change";
  if (chAbout) $("#chat-about-x").onclick = () => { chAbout = null; renderAbout(); ta.focus(); };
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-ask]"); if (!b) return;
  e.preventDefault(); e.stopPropagation();
  askAbout(aboutItem(b.dataset.ask, b.dataset.askid));
}, true);

// selected text: a small button next to it
const selAsk = document.createElement("button");
selAsk.className = "selask"; selAsk.type = "button"; selAsk.textContent = "Ask Advisor"; selAsk.hidden = true;
document.body.append(selAsk);
function selectionToAsk() {
  const s = window.getSelection(), text = s && !s.isCollapsed ? s.toString().trim() : "";
  if (text.length < 3 || !s.rangeCount) return null;
  const n = s.getRangeAt(0).commonAncestorContainer, el = n.nodeType === 1 ? n : n.parentElement;
  if (!el || !el.closest(".view, #instr, #dlg") || el.closest("input, textarea, select, .xterm, #chat")) return null;
  return {text, rect: s.getRangeAt(0).getBoundingClientRect()};
}
document.addEventListener("mouseup", (e) => {
  if (e.target === selAsk) return;
  setTimeout(() => {
    const ep = $("#explain-pill");
    if (ep && !ep.hidden) { selAsk.hidden = true; return; }
    const x = selectionToAsk();
    if (!x) { selAsk.hidden = true; return; }
    selAsk.style.left = Math.max(8, Math.min(window.innerWidth - 130, x.rect.right - 60)) + "px";
    selAsk.style.top = Math.max(8, Math.min(window.innerHeight - 40, x.rect.bottom + 8)) + "px";
    selAsk.dataset.text = x.text.slice(0, 3000); selAsk.hidden = false;
  }, 0);
});
document.addEventListener("mousedown", (e) => { if (e.target !== selAsk) selAsk.hidden = true; });
document.addEventListener("scroll", () => { selAsk.hidden = true; }, true);
selAsk.onmousedown = (e) => e.preventDefault();
selAsk.onclick = () => {
  const t = selAsk.dataset.text; selAsk.hidden = true;
  askAbout({kind: "other", label: `“${clip(t, 60)}”`, detail: `Text they selected in the app, on ${chatLooking()}:\n\n${t.split("\n").map(x => "> " + x).join("\n")}`});
};

// The two panels share one width preference. Clamping it for a smaller window is temporary.
function initDrawerResize() {
  const host = $(".pbody"), grips = document.querySelectorAll(".drawer-grip");
  let preferred = store.get("drawerWidth", null), min, max, normal, current;
  function show(width) {
    const px = Math.round(Math.max(min, Math.min(max, Number.isFinite(width) ? width : normal)));
    if (px === current) return;
    const msgs = $("#chat-msgs");
    const follow = chOpen && msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight < 60;
    current = px;
    host.style.setProperty("--drawer-width", px + "px");
    for (const grip of grips) {
      grip.setAttribute("aria-valuenow", px);
      grip.setAttribute("aria-valuetext", px + " pixels");
    }
    if (follow) msgs.scrollTop = msgs.scrollHeight;
  }
  function save(width) {
    show(width);
    preferred = width === null ? null : current;
    store.set("drawerWidth", preferred);
  }
  new ResizeObserver(() => {
    const space = host.clientWidth;
    if (!space) return;
    const overlay = getComputedStyle($("#chat")).position === "absolute";
    min = Math.min(320, space);
    max = overlay ? space : Math.max(min, space - 480);
    normal = overlay || space > 1000 ? 400 : 350;
    for (const grip of grips) {
      grip.setAttribute("aria-valuemin", min);
      grip.setAttribute("aria-valuemax", max);
    }
    show(preferred);
  }).observe(host);
  new ResizeObserver(sizeComposer).observe($("#instr"));
  for (const grip of grips) {
    grip.title = "Drag or use the left and right arrows to resize. Double-click to reset.";
    let drag;
    grip.onpointerdown = e => {
      if (!e.isPrimary || e.button !== 0) return;
      grip.setPointerCapture(e.pointerId);
      drag = {id: e.pointerId, x: e.clientX, width: current};
    };
    grip.onpointermove = e => {
      if (drag?.id === e.pointerId) show(drag.width + drag.x - e.clientX);
    };
    grip.onpointerup = e => {
      if (drag?.id === e.pointerId && current !== drag.width) save(current);
    };
    grip.onlostpointercapture = () => { drag = null; show(preferred); };
    grip.ondblclick = () => save(null);
    grip.onkeydown = e => {
      if (e.altKey || e.metaKey || e.ctrlKey) return;
      const step = e.shiftKey ? 64 : 16;
      const widths = {ArrowLeft: current + step, ArrowRight: current - step, Home: min, End: max, Enter: null};
      if (!Object.hasOwn(widths, e.key)) return;
      e.preventDefault();
      e.stopPropagation();  // Keep slide navigation from consuming these keys.
      save(widths[e.key]);
    };
  }
}
if (!SNAP) initDrawerResize();

function syncPlannerDrawer() {
  const enabled = !!ST?.running && !SNAP;
  const open = enabled && drawer === "planner";
  const toggle = $("#planner-toggle"), pane = $("#instr");
  toggle.disabled = !enabled;
  toggle.setAttribute("aria-pressed", open);
  const opening = open && pane.hidden;
  pane.hidden = !open;
  if (opening) {
    sizeComposer();
    if (transcript.follow) latestChat();
    else $("#convo").scrollTop = transcript.top || 0;
  }
  plannerReplyNotice();
}

function setDrawer(name, {save = true, focus = true} = {}) {
  drawer = SNAP ? "" : name;
  if (save && SEL && !SNAP) store.set("drawer:" + SEL, drawer);
  // Switching to Planner keeps the attached item with the Advisor draft.
  if (chOpen && !drawer && save && chAbout && !$("#chat-text").value.trim()) {
    chAbout = null; renderAbout();
  }
  chOpen = drawer === "advisor";
  $("#chat").hidden = !chOpen;
  $("#chat-toggle").setAttribute("aria-pressed", chOpen);
  syncPlannerDrawer();
  if (chOpen) {
    renderDepth(); loadChat();
    if (focus) $("#chat-text").focus();
  } else {
    clearTimeout(chPoll);
    if (focus && !$("#instr").hidden) $("#msg").focus();
  }
}

function stashChatForProject(repo) {
  if (!repo) return;
  chDrafts.set(repo, {text: ($("#chat-text") && $("#chat-text").value) || "", about: chAbout});
}
function syncChatForProject(repo) {
  chDepth = savedChatDepth(repo);
  const d = repo ? chDrafts.get(repo) : null;
  const ta = $("#chat-text"); if (ta) ta.value = (d && d.text) || "";
  chAbout = (d && d.about) || null;
  renderAbout();
  setDrawer(savedDrawer(repo), {save: false, focus: false});
}
function resetChat() { CH = null; chRepo = null; chSig = ""; chAbout = null; renderAbout(); chSending.clear(); clearTimeout(chPoll); $("#chat-msgs").innerHTML = ""; }

async function loadChat() {
  if (!SEL || !chOpen) return;
  const repo = SEL; clearTimeout(chPoll);
  let r; try { r = await get("/api/chat?repo=" + encodeURIComponent(repo)); } catch (e) { return; }
  if (repo !== SEL || !chOpen) return;
  chRepo = repo; CH = r; renderChat();
  if (r.thread && r.thread.msgs.some(m => m.busy)) chPoll = setTimeout(loadChat, 1500);
}

function openRequests() {
  return (ST && ST.running && ST.state && ST.state.requests) || [];
}
function openReqById(qid) {
  if (!qid) return null;
  const want = String(qid).toLowerCase();
  return openRequests().find(q => String(q.id || "").toLowerCase() === want) || null;
}
function threadOpenRequest(th) {
  const reqs = openRequests();
  if (!reqs.length || !th) return null;
  const msgs = th.msgs || [];
  for (let i = msgs.length - 1; i >= 0; i--) {
    const ab = msgs[i].about;
    if (!ab) continue;
    if (ab.kind === "request" && ab.id) { const r = openReqById(ab.id); if (r) return r; }
    const m = /\bquestion\s+(q\d+)\b/i.exec(ab.label || "");
    if (m) { const r = openReqById(m[1]); if (r) return r; }
  }
  for (let i = msgs.length - 1; i >= 0; i--) {
    if (msgs[i].who !== "you") continue;
    const ms = String(msgs[i].text || "").match(/\bq\d+\b/gi) || [];
    for (const qid of ms) { const r = openReqById(qid); if (r) return r; }
  }
  return null;
}

function draftHtml(d, i, j) {
  const slides = d.kind === "slides", viz = d.kind === "viz", ans = d.kind === "answer", key = `${i}:${j}`;
  if (viz) {
    return `<div class="draft"><div class="dhead">Suggested visualization</div>
      <div class="dtext">${esc(d.text)}</div>
      <div class="row"><button type="button" class="primary" data-chviz="${key}">Open in Visualization</button></div></div>`;
  }
  const running = !!(ST && ST.running), recordOn = !!(ST && (ST.running ? ST.state?.record?.on : ST.setup?.record));
  const thReq = threadOpenRequest(CH && CH.thread);
  if (ans) {
    const reqs = openRequests();
    const qid = d.answered_qid || d.qid || (thReq && thReq.id) || (reqs.length === 1 ? reqs[0].id : "");
    const liveQ = openReqById(qid);
    const head = liveQ ? `Draft answer to ${whoIs(liveQ.agent)}'s question ${liveQ.id}`
      : qid ? `Draft answer to question ${qid}` : "Draft answer to open question";
    const why = !running ? "Start or resume the loop to send it."
      : !qid ? "No open question found to answer."
      : !liveQ ? `Question ${qid} is already answered.` : "";
    const foot = d.sent ? `<div class="hint">Answered ${esc(d.answered_qid || qid || "the question")} at ${esc(clock(d.sent))}.</div>`
      : chSending.has(key) ? `<div class="hint">Sending answer to ${esc(qid)}…</div>`
      : `<div class="row"><button type="button" class="primary" data-chans="${key}" data-qid="${esc(qid)}" ${why ? "disabled" : ""}>Send answer to ${esc(qid || "question")}</button>
         <button type="button" class="quiet" data-chedit-ans="${key}" data-qid="${esc(qid)}" ${why ? "disabled" : ""}>Edit and send…</button>${why ? `<span class="hint">${esc(why)}</span>` : ""}</div>`;
    return `<div class="draft"><div class="dhead">${esc(head)}</div><div class="dtext">${esc(d.text)}</div>${foot}</div>`;
  }
  // Safety net: if the Advisor drafted PLANNER: during a conversation about a still-open question,
  // make answering that open question the primary one-click action so it actually clears the blockage.
  if (!slides && d.sent && d.answered_qid) {
    return `<div class="draft"><div class="dhead">Draft answer to question ${esc(d.answered_qid)}</div>
      <div class="dtext">${esc(d.text)}</div><div class="hint">Answered ${esc(d.answered_qid)} at ${esc(clock(d.sent))}.</div></div>`;
  }
  if (!slides && !d.sent && thReq) {
    const foot = chSending.has(key) ? `<div class="hint">Sending…</div>`
      : `<div class="hint" style="color:var(--wait);margin:0 0 6px">Question ${esc(thReq.id)} is still waiting for an answer — sending a regular Planner message won't clear it.</div>
         <div class="row"><button type="button" class="primary" data-chans="${key}" data-qid="${esc(thReq.id)}">Send as answer to ${esc(thReq.id)}</button>
         <button type="button" class="quiet" data-chedit-ans="${key}" data-qid="${esc(thReq.id)}">Edit &amp; answer ${esc(thReq.id)}…</button>
         <button type="button" class="quiet" data-chsend="${key}">Send to planner instead</button></div>`;
    return `<div class="draft"><div class="dhead">Draft response (open question ${esc(thReq.id)})</div>
      <div class="dtext">${esc(d.text)}</div>${foot}</div>`;
  }
  const why = slides
    ? (!recordOn ? "Overview Slides need a project record." : "")
    : (!running ? "Start or resume the loop to send it." : "");
  const foot = d.sent ? `<div class="hint">Sent at ${esc(clock(d.sent))}${slides ? "" : ". Open Planner to see the reply."}</div>`
    : chSending.has(key) ? `<div class="hint">${slides ? "Sending…" : "Sent. Waiting for the planner's reply…"}</div>`
    : `<div class="row"><button class="primary" data-chsend="${key}" ${why ? "disabled" : ""}>Send to the ${slides ? "reporter" : "planner"}</button>
       <button class="quiet" data-chedit="${key}" ${why ? "disabled" : ""}>Edit and send…</button>${why ? `<span class="hint">${esc(why)}</span>` : ""}</div>`;
  return `<div class="draft"><div class="dhead">${slides ? "Draft change to the slides (for the reporter)" : "Draft instruction for the live Planner"}</div>
    <div class="dtext">${esc(d.text)}</div>${foot}</div>`;
}

function renderChat() {
  if (!CH) return;
  renderDepth();
  const mSlot = $("#chat-model-slot");
  if (mSlot) {
    const mHtml = modelSelectHtml("ADVISOR_MODEL", CH.model_configured, {ariaLabel: "Research Advisor model"});
    if (mSlot.dataset.sig !== mHtml) { mSlot.dataset.sig = mHtml; mSlot.innerHTML = mHtml; }
  }
  const th = CH.thread, msgs = th ? th.msgs : [], busy = msgs.some(m => m.busy);
  const ts = $("#chat-thread"), opts = `<option value="">New conversation</option>` + CH.threads.map(t =>
    `<option value="${esc(t.id)}">${esc(new Date(t.t * 1000).toLocaleString([], {month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"}))}: ${esc(t.title)}</option>`).join("");
  if (ts.dataset.sig !== opts) { ts.dataset.sig = opts; ts.innerHTML = opts; }
  ts.value = CH.current || "";
  const intro = `<div class="cm empty"><p><strong>Read-only Research Advisor.</strong> Ask what a claim rests on, red-team an assumption, walk through a decision, or test an idea.</p>
    <p class="hint">It reads project files${CH.guard ? "" : " using the tool’s read-only setting"} and can draft changes for you to send.
    ${CH.terminals ? "For live questions, it can send short terminal excerpts to the selected model. You can turn this off in Settings." : "Terminal access is off."}</p></div>`;
  const html = intro + msgs.map((m, i) => m.who === "you"
      ? `<div class="cm me"><div class="who"><strong>You</strong> at ${esc(clock(m.t))}${m.depth ? ` · <span class="hint">${esc(m.depth)}</span>` : ""}</div>${m.about ? `<div class="about-tag">About ${esc(m.about.label)}</div>` : ""}<div class="prose">${md(m.text, {verbatim: true})}</div></div>`
      : `<div class="cm"><div class="who"><strong>${esc(m.who)}</strong>${m.busy ? "" : ` at ${esc(clock(m.t))}`}</div>
         ${(m.terminal_sources || []).map(s => `<div class="hint">Provisional terminal output from ${esc(s.agent)} at ${esc(clock(s.t))}</div>`).join("")}
         ${m.busy ? `<div class="hint thinking">Reading the project and thinking. This can take a minute. <button class="quiet" data-chstop>Stop</button></div>`
           : m.text ? `<div class="prose">${md(m.text, {repo: SEL, base: ""})}</div>` : `<div class="err">${esc(m.error || "No reply.")}</div>`}
         ${(m.drafts || []).map((d, j) => draftHtml(d, i, j)).join("")}
         ${m.text && !m.busy && msgs[i-1]?.about?.kind === "experiment" && !m.drafts?.some(d => d.kind === "viz")
           ? `<button class="quiet" data-experiment-chart="${i-1}">Visualize this experiment</button>` : ""}</div>`).join("");
  const box = $("#chat-msgs");
  if (chSig !== html) {
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    chSig = html; setHtml(box, html); markTerms(box);
    if (atBottom || !box.dataset.seen) box.scrollTop = box.scrollHeight;
    box.dataset.seen = "1";
  }
  $("#chat-send").disabled = busy || !CH.model_ok;
  $("#chat-busy").textContent = !CH.model_ok ? `${CH.model_effective || "Selected model"} isn't installed — pick another above.` : "";
}

async function sendDraft(i, j, text, {asAnswerQid = ""} = {}) {
  const d = CH.thread.msgs[i].drafts[j], tid = CH.current, key = `${i}:${j}`, repo = SEL;
  chSending.add(key); chSig = ""; renderChat();
  let r;
  if (asAnswerQid) {
    r = await runCmd("say", ["#" + asAnswerQid + " " + text]);
    if (r.ok) await post("/api/chat", {repo, op: "sent", thread: tid, i, j, text, answered_qid: asAnswerQid});
  } else if (d.kind === "slides") {
    r = await post("/api/slides", {repo, op: "change", request: text});
    if (r.ok) await post("/api/chat", {repo, op: "sent", thread: tid, i, j, text});
  } else {
    r = await runCmd("msg", ["planner", text]);
    if (r.ok) await post("/api/chat", {repo, op: "sent", thread: tid, i, j, text});
  }
  chSending.delete(key); chSig = "";
  if (!r.ok) tell("Couldn't send it", `<p>${esc(r.msg)}</p>`);
  else toast(asAnswerQid ? `Answer sent to ${asAnswerQid}` : d.kind === "slides" ? "Sent to the reporter" : "The planner replied");
  if (repo === SEL) { loadChat(); refreshProject(); }
}

$("#planner-toggle").onclick = () => setDrawer(drawer === "planner" ? "" : "planner");
$("#chat-toggle").onclick = () => setDrawer(chOpen ? "" : "advisor");
$("#planner-close").onclick = () => { setDrawer(""); $("#planner-toggle").focus(); };
$("#chat-close").onclick = () => { setDrawer(""); $("#chat-toggle").focus(); };
$("#chat-thread").onchange = async () => { await post("/api/chat", {repo: SEL, op: "open", thread: $("#chat-thread").value}); chSig = ""; loadChat(); $("#chat-text").focus(); };
$("#chat-new").onclick = async () => { await post("/api/chat", {repo: SEL, op: "open", thread: ""}); chSig = ""; loadChat(); $("#chat-text").focus(); };
$("#depth-plain")?.addEventListener("click", () => { chDepth = "plain"; if (SEL) store.set("chatDepth:" + SEL, chDepth); renderDepth(); });
$("#depth-tech")?.addEventListener("click", () => { chDepth = "technical"; if (SEL) store.set("chatDepth:" + SEL, chDepth); renderDepth(); });
$("#chat-form").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#chat-text").value.trim(); if (!text || !SEL) return;
  if (CH && !CH.model_ok) { $("#chat-busy").textContent = "Choose an installed model above."; return; }
  $("#chat-send").disabled = true;
  const r = await post("/api/chat", {repo: SEL, op: "ask", thread: (CH && chRepo === SEL && CH.current) || "", text, depth: chDepth, looking: chatLooking(), about: chAbout});
  if (r.ok) { $("#chat-text").value = ""; chAbout = null; renderAbout(); delete $("#chat-msgs").dataset.seen; loadChat(); }
  else { $("#chat-send").disabled = false; $("#chat-busy").textContent = r.msg; }
};
$("#chat-text").onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#chat-form").requestSubmit(); } };
$("#chat-msgs").addEventListener("click", async (e) => {
  const b = e.target.closest("button"); if (!b || !CH) return;
  if (b.dataset.chstop !== undefined) { b.disabled = true; await post("/api/chat", {repo: SEL, op: "stop", thread: CH.current}); return; }
  if (b.dataset.chviz || b.hasAttribute("data-experiment-chart")) {
    const [i, j] = b.dataset.chviz ? b.dataset.chviz.split(":").map(Number) : [+b.dataset.experimentChart + 1];
    const about = CH.thread.msgs[i-1]?.about, draft = CH.thread.msgs[i]?.drafts?.[j];
    const ref = about?.kind === "experiment" ? {
      kind:"experiment", id:about.id, label:about.label, detail:about.detail, files:[".herdr-loop/results.jsonl"]
    } : null;
    const prompt = draft?.text || (ref && `Explain ${about.label} (${about.id}) visually. Show the main outcome and matched controls. Keep separate comparisons in separate panels.`);
    if (prompt && typeof openVisualization === "function") openVisualization({ref, prompt});
    return;
  }
  if (b.dataset.chans || b.dataset.cheditAns) {
    const k = b.dataset.chans || b.dataset.cheditAns, qid = b.dataset.qid || "";
    const [i, j] = k.split(":").map(Number), d = CH.thread.msgs[i].drafts[j];
    let text = d.text;
    if (b.dataset.cheditAns) {
      text = await ask({title: `Edit your answer to ${qid || "the question"}`, input: d.text, ok: `Send answer to ${qid || "question"}`});
      if (text === null || !text.trim()) return; text = text.trim();
    }
    return sendDraft(i, j, text, {asAnswerQid: qid});
  }
  const k = b.dataset.chsend || b.dataset.chedit; if (!k) return;
  const [i, j] = k.split(":").map(Number), d = CH.thread.msgs[i].drafts[j];
  let text = d.text;
  if (b.dataset.chedit) {
    text = await ask({title: d.kind === "slides" ? "Edit the request to the reporter" : "Edit the message to the planner", input: d.text,
                      ok: d.kind === "slides" ? "Send to the reporter" : "Send to the planner"});
    if (text === null || !text.trim()) return; text = text.trim();
  }
  sendDraft(i, j, text);
});
renderDepth();
