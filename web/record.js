// The objective, capabilities, and milestones editor (from the Explorer): forms for capabilities & milestones, Markdown
// views, and a conversation with a model that drafts them (the chat's "record" mode in herdr_app.py). Saving goes
// through the loop when one is running (it applies the change at the next checkpoint); otherwise the files are written
// and committed.
let RE = null;   // {repo, task, goals, capPreamble, caps: [...], capRaw: null|text, preamble, ms: [...], raw: null|text, touched, problem, saved}
let RC = null, rcSig = "", rcPoll = null, reCheckT = null;
const RE_STATUS = ["planned", "active", "done", "blocked", "dropped"];
const RE_CAP_STATUS = ["planned", "partial", "done", "blocked", "dropped"];
const RE_TITLE = {setup: "Set up the objective, capabilities, and milestones", import: "Import your objective, capabilities, and milestones",
                  write: "Set up the objective, capabilities, and milestones", edit: "Edit the objective, capabilities, and milestones"};
const blankMs = (n) => ({id: "M" + n, title: "", status: n === 1 ? "active" : "planned", objective: "", done_when: "", depends_on: "", source: "", stands: "", notes: ""});
const blankCap = (n) => ({id: "C" + n, name: "", status: "planned", idea: "", approach: "", success_bar: "", milestones: "", source: "", notes: ""});
const lines = (s) => String(s || "").split("\n").map(x => x.trim()).filter(Boolean);

// ── the capabilities as Markdown (the format parse_capabilities() reads) ──
function capText() {
  if (RE.capRaw !== null) return RE.capRaw;
  if (!RE.caps.length) return "";
  const out = [(RE.capPreamble || "# Technical capabilities").trim(), ""];
  for (const c of RE.caps) {
    out.push(`## ${c.id}: ${c.name.trim().replace(/\s+/g, " ")}`, `- Status: ${c.status || "planned"}`);
    if (c.idea.trim()) out.push(`- Idea: ${c.idea.trim().replace(/\s+/g, " ")}`);
    if (c.approach.trim()) out.push(`- Approach: ${c.approach.trim().replace(/\s+/g, " ")}`);
    if (c.success_bar.trim()) out.push(`- Success bar: ${c.success_bar.trim().replace(/\s+/g, " ")}`);
    if (c.milestones.trim()) out.push(`- Milestones: ${c.milestones.trim().replace(/\s+/g, " ")}`);
    if (c.source.trim()) out.push(`- Source: ${c.source.trim()}`);
    const notes = lines(c.notes); if (notes.length) out.push("", ...notes);
    out.push("");
  }
  return out.join("\n");
}
async function reCapsFromText(text) {
  const r = await post("/api/record/parse", {repo: RE.repo, kind: "capabilities", text});
  RE.capPreamble = r.preamble || "# Technical capabilities";
  RE.caps = (r.capabilities || []).map(c => ({
    id: c.id, name: c.name, status: c.status || "planned", idea: c.idea || "", approach: c.approach || "",
    success_bar: c.success_bar || "", milestones: c.milestones_raw || (c.milestones || []).join(", "),
    source: c.source || "", notes: (c.notes || []).join("\n"),
  }));
  return r;
}

// ── the milestones as Markdown (the format parse_milestones() reads) ──
function msText() {
  if (RE.raw !== null) return RE.raw;
  const out = [(RE.preamble || "# Milestones").trim(), ""];
  for (const m of RE.ms) {
    out.push(`## ${m.id}: ${m.title.trim().replace(/\s+/g, " ")}`, `- Status: ${m.status || "planned"}`);
    if (m.kind) out.push(`- Kind: ${m.kind}`);
    if (m.objective.trim()) out.push(`- Objective: ${m.objective.trim().replace(/\s+/g, " ")}`);
    const dw = lines(m.done_when); if (dw.length) out.push("- Done when:", ...dw.map(x => "  - " + x));
    if (m.depends_on.trim()) out.push(`- Depends on: ${m.depends_on.trim()}`);
    if (m.source.trim()) out.push(`- Source: ${m.source.trim()}`);
    if (m.stands.trim()) out.push(`- Where it stands: ${m.stands.trim().replace(/\s+/g, " ")}`);
    const notes = lines(m.notes); if (notes.length) out.push("", ...notes);
    out.push("");
  }
  return out.join("\n");
}
async function reFromText(text) {   // Markdown -> the form (parsed by the app, with the same rules as the loop)
  const r = await post("/api/record/parse", {repo: RE.repo, text});
  RE.preamble = r.preamble || "# Milestones";
  RE.ms = (r.milestones || []).map(m => ({id: m.id, kind: m.kind, title: m.title, status: m.status || "planned", objective: m.objective,
    done_when: m.done_when.join("\n"), depends_on: m.depends_on, source: m.source, stands: m.stands || "", notes: m.notes.join("\n")}));
  return r;
}

function setupChoicesHtml(cands = []) {
  return `<div class="choices">
    <div class="choice"><h3>Draft with a model</h3><p class="hint">Reads the folder, asks what it needs to know, and drafts your objective, technical capabilities, and milestones. You review and edit before saving.</p>
     <button type="button" class="primary" data-resetup="setup">Draft with a model</button></div>
    <div class="choice"><h3>Import existing documents</h3><p class="hint">Turns your own planning documents into an objective, technical capabilities, and milestones, each linked back to its source.</p>
     ${cands.length ? `<ul class="plain">${cands.map(f => `<li><label><input type="checkbox" class="imp" value="${esc(f)}"> <code>${esc(f)}</code></label></li>`).join("")}</ul>` : ""}
     <input type="text" class="imp-other" placeholder="${cands.length ? "Other paths, e.g." : "Paths, e.g."} docs/plan.md">
     <button type="button" data-resetup="import">Import</button></div>
    <div class="choice"><h3>Write manually</h3><p class="hint">Start from a blank form: your objective, optional technical capabilities, and one card per milestone.</p>
     <button type="button" data-resetup="write">Open editor</button></div>
   </div>`;
}

// ── opening and closing ──
async function editTaskGoal() {
  const repo = SEL;
  const rec = await get("/api/record?repo=" + encodeURIComponent(repo));
  if (repo !== SEL || !rec.open_ended) return;
  const current = rec.goals.replace(/^# Objective\s*/i, "").trim();
  const task = await ask({title: "Edit goal", rows: 6, input: current, ok: "Continue",
    body: "<p>Refine this project’s goal. Existing evidence stays with it. For a follow-up task, use Direct the Planner.</p>"});
  if (!task?.trim() || current === task.trim()) return;
  const why = await ask({title: "Save this goal?", input: "", ok: "Save goal",
    body: "<p>Update the objective and its milestone together. The previous goal stays in the decision history. A running project applies this change at its next checkpoint.</p><p>Reason for the change (optional)</p>"});
  if (why === null) return;
  const r = await post("/api/record/save", {repo, task_goal: task, prior_goal: rec.goals, why});
  if (!r.ok) return tell("Couldn’t save the goal", esc(r.msg));
  if (repo === SEL) { toast(r.msg); startSig = ""; refreshProject(); loadExplorer(true); }
}
async function openRecordEditor(task, {splitGoal = false, files = [], start = "", returnTo = ""} = {}) {
  if (RE && RE.repo === SEL && RE.touched && !await ask({title: "Discard your unsaved changes?", body: "<p>The editor is already open with changes you haven't saved.</p>", ok: "Discard", danger: true})) return;
  const fromView = returnTo || (VIEW === "overview" ? "overview" : "");
  if (fromView === "overview") setView("explorer");
  if (!XP || xpRepo !== SEL) {
    try { const r = await get("/api/record?repo=" + encodeURIComponent(SEL)); if (r && r.ok !== false) { XP = r; xpRepo = SEL; } } catch (e) {}
  }
  const saved = {
    goals: XP?.goals || "",
    capabilities: XP?.capabilities_text || "",
    milestones: XP && XP.on ? XP.milestones_text : "",
  };
  RE = {
    repo: SEL, task, splitGoal, goals: saved.goals,
    capPreamble: "# Technical capabilities", caps: [], capRaw: null,
    preamble: "# Milestones", ms: [], raw: null,
    touched: false, problem: null, saved, returnTo: fromView,
  };
  if (saved.capabilities) await reCapsFromText(saved.capabilities);
  if (saved.milestones) await reFromText(saved.milestones);
  else if (task === "write") { RE.ms = [blankMs(1)]; RE.goals ||= "# Scientific objective\n\n## The question\n\n## Why it matters\n\n## What success looks like\n\n## Out of scope\n"; }
  if (splitGoal && RE.ms.length === 1) {
    RE.ms[0].kind = "";
    RE.ms.push(blankMs(2));
    RE.touched = true;
  }
  RC = null; rcSig = "";
  renderRecordEditor(); reSync();
  if (task !== "write") {
    await post("/api/chat", {repo: SEL, op: "open", mode: "record", thread: ""});   // a new conversation each time
    if (start) reAsk(start, files); else loadRecordChat();
  }
}
function closeRecordEditor(saved = false) {
  const ret = RE && RE.returnTo;
  RE = null; RC = null; clearTimeout(rcPoll); $("#record-ed").innerHTML = ""; reSync();
  if (ret === "overview") {
    startSig = ""; setView("overview"); refreshProject();
    if (saved) loadExplorer(true);
  } else {
    loadExplorer(true);
  }
}
function reSync() {   // the editor stays open for its project across tabs and project switches
  const on = !!(RE && RE.repo === SEL);
  $("#record-ed").hidden = !on; $("#explorer").hidden = on;
  return on;
}

// ── the editor ──
function renderRecordEditor() {
  const running = !!(ST && ST.running), conv = RE.task !== "write";
  $("#record-ed").innerHTML = `<div class="re${conv ? "" : " solo"}">
    ${conv ? `<section class="re-conv">
      <div class="chat-head"><strong>${RE.task === "import" ? "Importing, with a model" : RE.task === "edit" ? "Changing them, with a model" : "Drafting, with a model"}</strong>
       <button class="quiet" id="re-new">New conversation</button></div>
      <div id="re-model-slot" class="re-model-slot"></div>
      <div id="re-msgs" class="chat-msgs"></div>
      <form id="re-form"><textarea id="re-text" rows="3" placeholder="Answer its questions, or ask for changes to the drafts"></textarea>
       <div class="row end"><span id="re-busy" class="busy"></span><button type="submit" class="primary" id="re-send">Send</button></div></form>
     </section>` : ""}
    <section class="re-edit">
     <div class="re-head"><h2>${esc(RE_TITLE[RE.task])}</h2><span class="grow"></span>
      ${conv ? "" : `<button class="quiet" id="re-ask">Draft with a model…</button>`}
      <button id="re-cancel">Cancel</button><button class="primary" id="re-save">Save</button></div>
     <div id="re-status" class="busy"></div>
     <p class="hint">${running ? "The loop is running, so what you save goes into the record at its next checkpoint, and the planner is told."
       : "Saving writes <code>research/OBJECTIVE.md</code>, <code>research/MILESTONES.md</code> (and <code>research/CAPABILITIES.md</code> if outlined) and commits them to git."}</p>
     <h3>Scientific objective</h3>
     <div class="hint">What the project is trying to show: the question, why it matters, what success looks like, what's out of scope.</div>
     <textarea id="re-goals" rows="9"></textarea>
     <h3>Technical capabilities <span class="hint">(optional)</span> <button class="quiet" id="re-cap-mode"></button></h3>
     <div class="hint">The 3–6 conceptual pieces the approach needs. Separate each piece's stable <strong>Idea</strong> from its evolving <strong>Approach</strong> (leave unsettled methods as “Open”); Overview Slides uses these as its canonical system pieces.</div>
     <div id="re-caps"></div>
     <h3>Milestones <button class="quiet" id="re-mode"></button></h3>
     <div class="hint">The stages toward the objective. Each one's "done when" criteria should be things a reviewer could check.</div>
     <div id="re-ms"></div>
    </section></div>`;
  $("#re-goals").value = RE.goals;
  renderCapForm();
  renderMsForm();
  reCheck();
}
function renderCapForm() {
  const box = $("#re-caps");
  if (!box) return;
  $("#re-cap-mode").textContent = RE.capRaw === null ? "Edit as Markdown" : "Back to the form";
  if (RE.capRaw !== null) {
    box.innerHTML = `<textarea id="re-cap-raw" rows="16" spellcheck="false" placeholder="# Technical capabilities&#10;&#10;## C1: Short conceptual name&#10;- Status: planned&#10;- Idea: What this capability accomplishes&#10;- Approach: Current or planned method (or Open)&#10;- Milestones: M1"></textarea>`;
    $("#re-cap-raw").value = RE.capRaw;
    return;
  }
  box.innerHTML = RE.caps.map((c, i) => `<div class="cpe" data-ci="${i}">
      <div class="mse-h"><span class="mid">${esc(c.id)}</span><input type="text" data-cf="name" placeholder="Short conceptual name (e.g. Direction Finder)" aria-label="${esc(c.id)} name">
       <select data-cf="status" aria-label="${esc(c.id)} status">${RE_CAP_STATUS.map(s => `<option value="${s}">${s[0].toUpperCase() + s.slice(1)}</option>`).join("")}</select>
       <button class="quiet" data-cap-mv="-1" title="Move up" ${i ? "" : "disabled"}>↑</button><button class="quiet" data-cap-mv="1" title="Move down" ${i < RE.caps.length - 1 ? "" : "disabled"}>↓</button>
       <button class="quiet" data-cap-rm title="Remove ${esc(c.id)}">Remove</button></div>
      <label>Idea <span class="hint">(stable — what this piece must accomplish)</span><textarea data-cf="idea" rows="2" placeholder="What comes in, what this piece decides or produces, and why it's needed"></textarea></label>
      <label>Current / planned approach <span class="hint">(evolves as experiments progress — ok to write “Open”)</span><textarea data-cf="approach" rows="2" placeholder="How it is or will be implemented, or “Open — to be explored in M2”"></textarea></label>
      <label>Success bar<input type="text" data-cf="success_bar" placeholder="What counts as working vs. failing or declining"></label>
      <div class="mse-2"><label>Milestones<input type="text" data-cf="milestones" placeholder="e.g. M1, M2"></label>
       <label>Source<input type="text" data-cf="source" placeholder="where it came from, if anywhere"></label></div>
    </div>`).join("") + `<button id="re-cap-add">Add a capability</button>`;
  box.querySelectorAll(".cpe").forEach(el => { const c = RE.caps[+el.dataset.ci]; el.querySelectorAll("[data-cf]").forEach(x => { x.value = c[x.dataset.cf]; }); });
}
function renderMsForm() {
  const box = $("#re-ms");
  $("#re-mode").textContent = RE.raw === null ? "Edit as Markdown" : "Back to the form";
  if (RE.raw !== null) { box.innerHTML = `<textarea id="re-raw" rows="24" spellcheck="false"></textarea>`; $("#re-raw").value = RE.raw; return; }
  box.innerHTML = RE.ms.map((m, i) => `<div class="mse" data-i="${i}">
      <div class="mse-h"><span class="mid">${esc(m.id)}</span><input type="text" data-f="title" placeholder="A short title" aria-label="${esc(m.id)} title">
       <select data-f="status" aria-label="${esc(m.id)} status">${RE_STATUS.map(s => `<option value="${s}">${s[0].toUpperCase() + s.slice(1)}</option>`).join("")}</select>
       <button class="quiet" data-mv="-1" title="Move up" ${i ? "" : "disabled"}>↑</button><button class="quiet" data-mv="1" title="Move down" ${i < RE.ms.length - 1 ? "" : "disabled"}>↓</button>
       <button class="quiet" data-rm title="Remove ${esc(m.id)}">Remove</button></div>
      <label>Objective<input type="text" data-f="objective" placeholder="One or two sentences"></label>
      <label>Done when <span class="hint">(one criterion per line)</span><textarea data-f="done_when" rows="3"></textarea></label>
      <div class="mse-2"><label>Depends on<input type="text" data-f="depends_on" placeholder="e.g. M1"></label>
       <label>Source<input type="text" data-f="source" placeholder="where it came from, if anywhere"></label></div>
      <label>Where it stands <span class="hint">(the planner keeps this current)</span><textarea data-f="stands" rows="2"></textarea></label>
      <label>Notes<textarea data-f="notes" rows="2"></textarea></label>
    </div>`).join("") + `<button id="re-add">Add a milestone</button>`;
  box.querySelectorAll(".mse").forEach(el => { const m = RE.ms[+el.dataset.i]; el.querySelectorAll("[data-f]").forEach(x => { x.value = m[x.dataset.f]; }); });
}
function reCheck() {   // is it saveable? (debounced; the app parses it with the loop's own rules)
  clearTimeout(reCheckT);
  reCheckT = setTimeout(async () => {
    if (!RE) return;
    const st = $("#re-status");
    const untitled = RE.raw === null ? RE.ms.filter(m => !m.title.trim()).map(m => m.id) : [];
    const unnamedCaps = RE.capRaw === null ? RE.caps.filter(c => !c.name.trim()).map(c => c.id) : [];
    let problem = untitled.length ? `${untitled.join(", ")} ${untitled.length === 1 ? "needs" : "need"} a title.`
      : unnamedCaps.length ? `${unnamedCaps.join(", ")} ${unnamedCaps.length === 1 ? "needs" : "need"} a name.` : null;
    let capCount = 0, capIds = [];
    if (!problem && capText().trim()) {
      const cr = await post("/api/record/parse", {repo: RE.repo, kind: "capabilities", text: capText()});
      if (!RE) return;
      if (cr.problem) problem = `The capabilities can't be saved yet: ${cr.problem}.`;
      else { capCount = (cr.capabilities || []).length; capIds = (cr.capabilities || []).map(c => c.id); }
    }
    if (!problem) {
      const r = await post("/api/record/parse", {repo: RE.repo, text: msText()}); if (!RE) return;
      problem = r.problem ? `The milestones can't be saved yet: ${r.problem}.` : null;
      if (!problem) {
        const msMsg = `${r.milestones.length} milestone${r.milestones.length === 1 ? "" : "s"}: ${r.milestones.map(m => m.id).join(", ")}`;
        st.textContent = capCount ? `${capCount} capabilit${capCount === 1 ? "y" : "ies"} (${capIds.join(", ")}) · ${msMsg}.` : `${msMsg}.`;
      }
    }
    RE.problem = problem; if (problem) st.textContent = problem;
    st.className = "busy" + (problem ? " err" : ""); $("#re-save").disabled = !!problem;
  }, 300);
}
async function reSave() {
  if (RE.problem) return;
  const repo = RE.repo; let why = "";
  if (RE.splitGoal) {
    const preview = await post("/api/record/parse", {repo, text: msText()});
    const ms = preview.milestones || [];
    if (!ms.some(m => m.id === "M1") || ms.length < 2 || ms.some(m => !m.title.trim())) {
      tell("Keep the original goal", "<p>Retain M1 and name each new milestone before saving.</p>"); return;
    }
    if (!await ask({title: "Break this goal into milestones?", body: `<p>Existing claims, findings, experiments and skills stay linked to their current IDs. Keep the meaning of M1 intact.</p><ul>${ms.map(m => `<li>${esc(m.id)} · ${esc(m.title)}</li>`).join("")}</ul>`, ok: "Continue"})) return;
  }
  if (ST && ST.running) {
    why = await ask({title: "Save the objective and milestones?", body: "<p>The loop is running, so your changes go into the record at its next checkpoint. The planner is told about them, with your reason if you give one (optional).</p>", input: "", ok: "Save"});
    if (why === null) return;
  }
  $("#re-save").disabled = true;
  const r = await post("/api/record/save", {repo, goals: RE.goals, capabilities: capText(), milestones: msText(), why});
  if (!r.ok) { $("#re-status").className = "busy err"; $("#re-status").textContent = r.msg; $("#re-save").disabled = false; return; }
  toast(r.msg.replace(/\.$/, "").split(". ")[0]); closeRecordEditor(true);
}

// ── the conversation (the chat's "record" mode) ──
async function loadRecordChat() {
  if (!RE) return; const repo = RE.repo; clearTimeout(rcPoll);
  let r; try { r = await get("/api/chat?mode=record&repo=" + encodeURIComponent(repo)); } catch (e) { return; }
  if (!RE || RE.repo !== repo) return;
  RC = r; renderRecordChat();
  if (r.thread && r.thread.msgs.some(m => m.busy)) rcPoll = setTimeout(loadRecordChat, 1500);
}
async function reAsk(text, files = []) {
  $("#re-send").disabled = true;
  const r = await post("/api/chat", {repo: RE.repo, op: "ask", mode: "record", task: RE.task === "write" ? "setup" : RE.task, files,
    thread: (RC && RC.current) || "", text, editor: {goals: RE.goals, capabilities: capText(), milestones: RE.ms.length || RE.raw ? msText() : ""}});
  if (r.ok) { $("#re-text").value = ""; delete $("#re-msgs").dataset.seen; } else { $("#re-busy").textContent = r.msg; $("#re-send").disabled = false; }
  loadRecordChat();
}
function renderRecordChat() {
  if (!RC || !$("#re-msgs")) return;
  const mSlot = $("#re-model-slot");
  if (mSlot) {
    const mHtml = modelSelectHtml("ADVISOR_MODEL", RC.model_configured, {ariaLabel: "Drafting model"});
    if (mSlot.dataset.sig !== mHtml) { mSlot.dataset.sig = mHtml; mSlot.innerHTML = mHtml; }
  }
  const msgs = RC.thread ? RC.thread.msgs : [], busy = msgs.some(m => m.busy), last = msgs.length - 1;
  // a fresh draft goes straight into the editor, unless you've changed the editor since the last one
  if (!busy && last >= 0 && !RE.touched) (msgs[last].drafts || []).forEach((d, j) => { if (!d.sent) putDraft(last, j, true); });
  const html = (msgs.length ? "" : RE.task === "edit"
      ? `<div class="cm empty"><p>Edit the form yourself, or ask a model for help, e.g. “split M2 into two milestones” or “make the criteria for M1 checkable”. It drafts the change into the editor; you review it and save.</p></div>`
      : `<div class="cm empty"><p>The model reads the project, asks what it needs to know, and drafts the objective and milestones into the editor. It can't change the project; you edit and save.</p></div>`)
    + msgs.map((m, i) => m.who === "you"
      ? `<div class="cm me"><div class="who"><strong>You</strong> at ${esc(clock(m.t))}</div><div class="prose">${md(m.text, {verbatim: true})}</div></div>`
      : `<div class="cm"><div class="who"><strong>${esc(m.who)}</strong>${m.busy ? "" : ` at ${esc(clock(m.t))}`}</div>
         ${m.busy ? `<div class="hint thinking">Reading the project and thinking. This can take a few minutes. <button class="quiet" data-rcstop>Stop</button></div>`
           : m.text ? `<div class="prose">${md(m.text, {repo: SEL, base: ""})}</div>` : (m.drafts || []).length ? "" : `<div class="err">${esc(m.error || "No reply.")}</div>`}
         ${(m.drafts || []).map((d, j) => `<div class="draft"><div class="dhead">A draft of the ${d.kind === "goals" ? "objective" : d.kind === "capabilities" ? "capabilities" : "milestones"}</div>
           ${d.sent ? `<div class="hint">In the editor since ${esc(clock(d.sent))}. <button class="quiet" data-reput="${i}:${j}">Put it in again</button></div>`
             : `<div class="row"><button class="primary" data-reput="${i}:${j}">Put it in the editor</button><span class="hint">This replaces what's there.</span></div>`}</div>`).join("")}</div>`).join("");
  const box = $("#re-msgs");
  if (rcSig !== html) { const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60; rcSig = html; box.innerHTML = html;
    if (atBottom || !box.dataset.seen) box.scrollTop = box.scrollHeight; box.dataset.seen = "1"; }
  $("#re-send").disabled = busy || !RC.model_ok;
}
async function putDraft(i, j, auto = false) {
  const d = RC.thread.msgs[i].drafts[j];
  d.sent = Date.now() / 1000;   // shown at once; the app keeps it too
  post("/api/chat", {repo: RE.repo, op: "sent", mode: "record", thread: RC.current, i, j});
  if (d.kind === "goals") { RE.goals = d.text; $("#re-goals").value = d.text; }
  else if (d.kind === "capabilities") { const r = await reCapsFromText(d.text); RE.capRaw = r.problem ? d.text : null; renderCapForm(); }
  else { const r = await reFromText(d.text); RE.raw = r.problem ? d.text : null; renderMsForm(); }
  RE.touched = false; reCheck();
  if (!auto) { rcSig = ""; renderRecordChat(); }
}

// ── events ──
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.resetup) {
    const task = b.dataset.resetup;
    const scope = b.closest(".choices") || document;
    const ret = b.closest("#start") ? "overview" : "";
    if (task === "import") {
      const files = [...scope.querySelectorAll(".imp:checked")].map(x => x.value)
        .concat(lines((scope.querySelector(".imp-other") || {}).value.replace(/,/g, "\n")));
      if (!files.length) { tell("Choose the documents to import", "<p>Tick the ones that describe the project's objective or milestones, or type their paths.</p>"); return; }
      return openRecordEditor("import", {files, returnTo: ret, start: `Please turn these documents into the project's scientific objective and milestones: ${files.join(", ")}.`});
    }
    return openRecordEditor(task, task === "setup" ? {returnTo: ret, start: "Please read the project, then help me set up its scientific objective and milestones."} : {returnTo: ret});
  }
  if (b.dataset.taskGoal !== undefined) return editTaskGoal();
  if (b.dataset.splitGoal !== undefined) return openRecordEditor("edit", {splitGoal: true});
  if (b.dataset.reedit !== undefined) return openRecordEditor("edit", {returnTo: b.closest("#start") ? "overview" : ""});
  if (b.dataset.gosetup !== undefined) { setView("explorer"); return; }
  if (!RE || !b.closest("#record-ed")) return;
  if (b.id === "re-cancel") { if (!RE.touched || await ask({title: "Discard your changes?", body: "<p>Nothing you changed here has been saved.</p>", ok: "Discard", danger: true})) closeRecordEditor(); return; }
  if (b.id === "re-save") return reSave();
  if (b.id === "re-ask") { RE.task = RE.saved.milestones ? "edit" : "setup"; renderRecordEditor(); loadRecordChat(); return; }
  if (b.id === "re-new") { await post("/api/chat", {repo: RE.repo, op: "open", mode: "record", thread: ""}); rcSig = ""; loadRecordChat(); return; }
  if (b.id === "re-cap-add") {
    const n = Math.max(0, ...RE.caps.map(c => +c.id.slice(1) || 0)) + 1;
    RE.caps.push(blankCap(n)); RE.touched = true; renderCapForm();
    $(`#re-caps .cpe[data-ci="${RE.caps.length - 1}"] [data-cf="name"]`).focus(); reCheck(); return;
  }
  if (b.id === "re-cap-mode") {
    if (RE.capRaw === null) { RE.capRaw = capText(); renderCapForm(); return; }
    const r = await reCapsFromText(RE.capRaw);
    if (r.problem) { $("#re-status").className = "busy err"; $("#re-status").textContent = `Fix this first: ${r.problem}.`; return; }
    RE.capRaw = null; renderCapForm(); reCheck(); return;
  }
  if (b.id === "re-add") { const n = Math.max(0, ...RE.ms.map(m => +m.id.slice(1) || 0)) + 1; RE.ms.push(blankMs(n)); RE.ms[RE.ms.length - 1].status = "planned";
    RE.touched = true; renderMsForm(); $(`#re-ms .mse[data-i="${RE.ms.length - 1}"] [data-f="title"]`).focus(); reCheck(); return; }
  if (b.id === "re-mode") {
    if (RE.raw === null) { RE.raw = msText(); renderMsForm(); return; }
    const r = await reFromText(RE.raw);
    if (r.problem) { $("#re-status").className = "busy err"; $("#re-status").textContent = `Fix this first: ${r.problem}.`; return; }
    RE.raw = null; renderMsForm(); reCheck(); return;
  }
  if (b.dataset.rcstop !== undefined) { b.disabled = true; await post("/api/chat", {repo: RE.repo, op: "stop", mode: "record", thread: RC.current}); return; }
  if (b.dataset.reput) { const [i, j] = b.dataset.reput.split(":").map(Number);
    if (RE.touched && !await ask({title: "Replace what's in the editor?", body: "<p>You've changed it since the last draft.</p>", ok: "Replace"})) return;
    return putDraft(i, j); }
  const capCard = b.closest(".cpe");
  if (capCard) {
    const ci = +capCard.dataset.ci;
    if (b.dataset.capMv) { const cj = ci + +b.dataset.capMv; [RE.caps[ci], RE.caps[cj]] = [RE.caps[cj], RE.caps[ci]]; RE.touched = true; renderCapForm(); reCheck(); return; }
    if (b.dataset.capRm !== undefined) { RE.caps.splice(ci, 1); RE.touched = true; renderCapForm(); reCheck(); return; }
    return;
  }
  const card = b.closest(".mse"); if (!card) return;
  const i = +card.dataset.i;
  if (b.dataset.mv) { const j = i + +b.dataset.mv; [RE.ms[i], RE.ms[j]] = [RE.ms[j], RE.ms[i]]; RE.touched = true; renderMsForm(); reCheck(); return; }
  if (b.dataset.rm !== undefined) {
    const m = RE.ms[i], n = XP && XP.on ? Object.values(XP.claims).filter(c => c.milestone === m.id).length : 0;
    if (n && !await ask({title: `Remove ${m.id}?`, body: `<p>${n} claim${n === 1 ? " is" : "s are"} tied to it, and would be left without a milestone. Marking it <em>dropped</em> keeps its history instead.</p>`, ok: "Remove anyway", danger: true})) return;
    RE.ms.splice(i, 1); RE.touched = true; renderMsForm(); reCheck();
  }
});
document.addEventListener("input", (e) => {
  if (!RE || !e.target.closest("#record-ed")) return;
  const t = e.target;
  if (t.id === "re-goals") RE.goals = t.value;
  else if (t.id === "re-raw") RE.raw = t.value;
  else if (t.id === "re-cap-raw") RE.capRaw = t.value;
  else if (t.dataset.cf) { const ccard = t.closest(".cpe"); if (ccard) RE.caps[+ccard.dataset.ci][t.dataset.cf] = t.value; }
  else if (t.dataset.f) { const card = t.closest(".mse"); if (card) RE.ms[+card.dataset.i][t.dataset.f] = t.value; }
  else return;
  RE.touched = true; reCheck();
});
document.addEventListener("change", (e) => {
  if (!RE || !e.target.closest("#record-ed")) return;
  if (e.target.dataset.f === "status") { RE.ms[+e.target.closest(".mse").dataset.i].status = e.target.value; RE.touched = true; reCheck(); }
  else if (e.target.dataset.cf === "status") { RE.caps[+e.target.closest(".cpe").dataset.ci].status = e.target.value; RE.touched = true; reCheck(); }
});
document.addEventListener("submit", (e) => {
  if (e.target.id !== "re-form") return; e.preventDefault();
  const text = $("#re-text").value.trim(); if (text) reAsk(text);
});
document.addEventListener("keydown", (e) => {
  if (e.target.id === "re-text" && e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#re-form").requestSubmit(); }
});
