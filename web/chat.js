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
    if (part) return `Story · Capabilities — ${part.id} (“${part.name}”)`;
    return `Story · Capabilities (${xpSel === "synthesis" ? "Putting it together" : "Overview"})`;
  }
  if (inStoryExperiments()) return "Story · Experiments" + (xpExpScope ? " — " + experimentScopeTitle() : "");
  if (inActivity()) return "Story · Activity";
  if (inRecords() && XP && XP.on) {
    const m = (XP.milestones || []).find(m => m.id === xpSel);
    return m ? `Story · Records, milestone ${m.id} (“${m.title}”)` : `Story · Records (${xpSel || "records"})`;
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

// Explicit Advisor context from a text selection or an experiment.
const ABOUT_MAX = 8000;
const clip = (t, n) => (t = String(t || "").replace(/\s+/g, " ").trim()).length > n ? t.slice(0, n - 1) + "…" : t;
function renderDepth() {
  $("#depth-plain")?.setAttribute("aria-pressed", chDepth === "plain");
  $("#depth-tech")?.setAttribute("aria-pressed", chDepth === "technical");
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
  const siblings = [...(b.closest(".exp-step-group")?.querySelectorAll("[data-representative]") || [])]
    .map(x => x.dataset.representative);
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
    const r = await post("/api/chat", {repo, op:"ask", thread:"", depth:"plain", text, about, looking:"Story · Experiments"});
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
function selectionToAsk() {
  const s = window.getSelection(), text = s && !s.isCollapsed ? s.toString().trim() : "";
  if (text.length < 3 || !s.rangeCount) return null;
  const n = s.getRangeAt(0).commonAncestorContainer, el = n.nodeType === 1 ? n : n.parentElement;
  if (!el || !el.closest(".view, #instr, #dlg") || el.closest("input, textarea, select, .xterm, #chat")) return null;
  const request = openReqById(el.closest(".rq")?.querySelector(".qid")?.textContent);
  return {kind:request ? "request" : "other", id:request?.id || "",
    label:request ? "question " + request.id : "“" + clip(text, 60) + "”",
    detail:"Text selected in " + chatLooking() + ":\n\n" + text.slice(0, 3000)};
}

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
// Keep the selection through the click. Opening the drawer never sends a message.
$("#chat-toggle").onmousedown = e => { if (!chOpen && selectionToAsk()) e.preventDefault(); };
$("#chat-toggle").onclick = () => {
  const selected = !chOpen && !chAbout && !$("#chat-text").value.trim() && selectionToAsk();
  if (selected) {
    chAbout = selected;
    renderAbout();
    window.getSelection().removeAllRanges();
  }
  setDrawer(chOpen ? "" : "advisor");
};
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
