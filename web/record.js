// The objective and capabilities editor (from the Explorer): forms for capabilities & milestones, Markdown
// views, and a conversation with a model that drafts them (the chat's "record" mode in herdr_app.py). Saving goes
// through the loop when one is running (it applies the change at the next checkpoint); otherwise the files are written
// and committed.
let RE = null;   // {repo, task, goals, capPreamble, caps: [...], capRaw: null|text, preamble, ms: [...], raw: null|text, touched, problem, saved}
let RC = null, rcSig = "", rcPoll = null, reCheckT = null;
const RE_STATUS = ["planned", "active", "done", "blocked", "dropped"];
const RE_CAP_STATUS = ["planned", "partial", "done", "blocked", "dropped"];
const RE_TITLE = {setup: "Set up the objective and capabilities", import: "Import your objective and capabilities",
                  write: "Set up the objective and capabilities", edit: "Edit the objective and capabilities"};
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

function setupChoicesHtml(cands = []) {
  return `<div class="choices">
    <div class="choice"><h3>Draft with a model</h3><p class="hint">Reads the folder, asks what it needs to know, and drafts your objective and technical capabilities. You review and edit before saving.</p>
     <button type="button" class="primary" data-resetup="setup">Draft with a model</button></div>
    <div class="choice"><h3>Import existing documents</h3><p class="hint">Turns your own planning documents into an objective and technical capabilities, each linked back to its source.</p>
     ${cands.length ? `<ul class="plain">${cands.map(f => `<li><label><input type="checkbox" class="imp" value="${esc(f)}"> <code>${esc(f)}</code></label></li>`).join("")}</ul>` : ""}
     <input type="text" class="imp-other" placeholder="${cands.length ? "Other paths, e.g." : "Paths, e.g."} docs/plan.md">
     <button type="button" data-resetup="import">Import</button></div>
    <div class="choice"><h3>Write manually</h3><p class="hint">Enter your objective. Add technical capabilities if useful.</p>
     <button type="button" data-resetup="write">Open editor</button></div>
   </div>`;
}

// ── opening and closing ──
async function openRecordEditor(task, {files = [], start = "", returnTo = ""} = {}) {
  if (RE && RE.repo === SEL && RE.touched && !await ask({title: "Discard your unsaved changes?", body: "<p>The editor is already open with changes you haven't saved.</p>", ok: "Discard", danger: true})) return;
  const fromView = returnTo || (VIEW === "overview" ? "overview" : "");
  if (fromView === "overview") openRecords("goals");
  const repo = SEL;
  const rec = await get("/api/record?editor=1&repo=" + encodeURIComponent(repo));
  if (repo !== SEL || !rec || rec.ok === false) return;
  const saved = {
    goals: rec.goals || "",
    capabilities: rec.capabilities_text || "",
  };
  RE = {
    repo: SEL, task, goals: saved.goals,
    capPreamble: "# Technical capabilities", caps: [], capRaw: null,
    touched: false, problem: null, saved, initial: !rec.on, returnTo: fromView,
  };
  if (saved.capabilities) await reCapsFromText(saved.capabilities);
  RC = null; rcSig = "";
  renderRecordEditor(); reSync();
  if (task !== "write") {
    await post("/api/chat", {repo: SEL, op: "open", mode: "record", thread: ""});   // a new conversation each time
    if (start) reAsk(start, files); else loadRecordChat();
  }
}
function closeRecordEditor(saved = false) {
  const toOverview = RE?.returnTo === "overview" || (saved && RE?.initial && !ST?.running);
  RE = null; RC = null; clearTimeout(rcPoll); $("#record-ed").innerHTML = ""; reSync();
  if (toOverview) {
    startSig = ""; setView("overview"); refreshProject();
    if (saved) loadExplorer(true);
  } else {
    loadExplorer(true);
  }
}
function reSync() {   // the editor stays open for its project across tabs and project switches
  const on = !!(RE && RE.repo === SEL);
  $("#record-ed").hidden = !on; $("#explorer").hidden = on && !inEvidenceExperiments();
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
       : "Saving writes your objective and capabilities to <code>research/</code> and commits them if you use Git. Saving does not start the run."}</p>
     <h3>Scientific objective</h3>
     <div class="hint">What the project is trying to show: the question, why it matters, what success looks like, what's out of scope. List formal checks under <code>## Success criteria</code>. Prefix a check with <code>[confirmation]</code> for registered verification.</div>
     <textarea id="re-goals" rows="9" placeholder="What should the project achieve, and how will you know?"></textarea>
     <h3>Technical capabilities <span class="hint">(optional)</span> <button class="quiet" id="re-cap-mode"></button></h3>
     <div class="hint">The 3–6 conceptual pieces the approach needs. Separate each piece's stable <strong>Idea</strong> from its evolving <strong>Approach</strong> (leave unsettled methods as “Open”); Overview Slides uses these as its canonical system pieces.</div>
     <div id="re-caps"></div>
    </section></div>`;
  $("#re-goals").value = RE.goals;
  renderCapForm();
  reCheck();
}
function renderCapForm() {
  const box = $("#re-caps");
  if (!box) return;
  $("#re-cap-mode").textContent = RE.capRaw === null ? "Edit as Markdown" : "Back to the form";
  if (RE.capRaw !== null) {
    box.innerHTML = `<textarea id="re-cap-raw" rows="16" spellcheck="false" placeholder="# Technical capabilities&#10;&#10;## C1: Short conceptual name&#10;- Status: planned&#10;- Idea: What this capability accomplishes&#10;- Approach: Current or planned method (or Open)"></textarea>`;
    $("#re-cap-raw").value = RE.capRaw;
    return;
  }
  box.innerHTML = RE.caps.map((c, i) => `<div class="cpe" data-ci="${i}">
      <div class="mse-h"><span class="mid">${esc(c.id)}</span><input type="text" data-cf="name" placeholder="Short conceptual name (e.g. Direction Finder)" aria-label="${esc(c.id)} name">
       <select data-cf="status" aria-label="${esc(c.id)} status">${RE_CAP_STATUS.map(s => `<option value="${s}">${s[0].toUpperCase() + s.slice(1)}</option>`).join("")}</select>
       <button class="quiet" data-cap-mv="-1" title="Move up" ${i ? "" : "disabled"}>↑</button><button class="quiet" data-cap-mv="1" title="Move down" ${i < RE.caps.length - 1 ? "" : "disabled"}>↓</button>
       <button class="quiet" data-cap-rm title="Remove ${esc(c.id)}">Remove</button></div>
      <label>Idea <span class="hint">(stable — what this piece must accomplish)</span><textarea data-cf="idea" rows="2" placeholder="What comes in, what this piece decides or produces, and why it's needed"></textarea></label>
      <label>Current / planned approach <span class="hint">(evolves as experiments progress — ok to write “Open”)</span><textarea data-cf="approach" rows="2" placeholder="How it is or will be implemented, or “Open — to be explored”"></textarea></label>
      <label>Success bar<input type="text" data-cf="success_bar" placeholder="What counts as working vs. failing or declining"></label>
      <div class="mse-2">
       <label>Source<input type="text" data-cf="source" placeholder="where it came from, if anywhere"></label></div>
    </div>`).join("") + `<button id="re-cap-add">Add a capability</button>`;
  box.querySelectorAll(".cpe").forEach(el => { const c = RE.caps[+el.dataset.ci]; el.querySelectorAll("[data-cf]").forEach(x => { x.value = c[x.dataset.cf]; }); });
}
function reCheck() {   // is it saveable? (debounced; the app parses it with the loop's own rules)
  clearTimeout(reCheckT);
  reCheckT = setTimeout(async () => {
    if (!RE) return;
    const st = $("#re-status");
    const unnamedCaps = RE.capRaw === null ? RE.caps.filter(c => !c.name.trim()).map(c => c.id) : [];
    let problem = !RE.goals.trim() ? "Enter a scientific objective."
      : unnamedCaps.length ? `${unnamedCaps.join(", ")} ${unnamedCaps.length === 1 ? "needs" : "need"} a name.` : null;
    let capCount = 0, capIds = [];
    if (!problem && capText().trim()) {
      const cr = await post("/api/record/parse", {repo: RE.repo, kind: "capabilities", text: capText()});
      if (!RE) return;
      if (cr.problem) problem = `The capabilities can't be saved yet: ${cr.problem}.`;
      else { capCount = (cr.capabilities || []).length; capIds = (cr.capabilities || []).map(c => c.id); }
    }
    if (!problem) st.textContent = capCount ? `${capCount} capabilit${capCount === 1 ? "y" : "ies"} (${capIds.join(", ")})` : "Objective ready.";
    RE.problem = problem; if (problem) st.textContent = problem;
    st.className = "busy" + (problem ? " err" : ""); $("#re-save").disabled = !!problem;
  }, 300);
}
async function reSave() {
  if (RE.problem) return;
  const repo = RE.repo; let why = "";
  if (!RE.goals.trim()) { $("#re-goals").focus(); return; }
  const before = RE.saved;
  const after = capText();
  if (before.goals && (before.goals.trim() !== RE.goals.trim() || before.capabilities.trim() !== after.trim())) {
    const delta = (old, value) => old.trim() === value.trim() ? "" :
      `<details><summary>Before</summary><pre>${esc(old)}</pre></details><pre>${esc(value)}</pre>`;
    const preview = await post("/api/record/assessments", {repo, goals:RE.goals, capabilities:after});
    if (!preview.ok) return tell("Couldn’t check existing assessments", esc(preview.msg));
    const losses = preview.losses.map(r => `<p><strong>${esc(r.owner)} · ${esc(fdWhen(r.date))}</strong><br>
      ${esc(r.text)}<br>${esc(r.reason)} ${r.previous ? "Earlier assessment — " + esc(r.previous) : ""}</p>`).join("");
    if (!await ask({title:"Review the revised project", body:(losses ?
        "<p>These sign-offs will need fresh independent review.</p>" + losses : "<p>No current sign-off will be lost.</p>") +
        delta(before.goals,RE.goals) + delta(before.capabilities,after), ok:"Keep these changes"})) return;
  }
  if (ST && ST.running) {
    why = await ask({title: "Save the project record?", body: "<p>The loop is running, so your changes go into the record at its next checkpoint. The planner is told about them, with your reason if you give one (optional).</p>", input: "", ok: "Save"});
    if (why === null) return;
  }
  $("#re-save").disabled = true;
  const r = await post("/api/record/save", {repo, goals: RE.goals, capabilities: capText(), expected_goals: before.goals, expected_capabilities: before.capabilities, why});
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
    thread: (RC && RC.current) || "", text, editor: {goals: RE.goals, capabilities: capText()}});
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
      ? `<div class="cm empty"><p>Edit the form yourself, or ask a model for help, e.g. “separate the two methods” or “make the success criteria checkable”. It drafts the change into the editor; you review it and save.</p></div>`
      : `<div class="cm empty"><p>The model reads the project, asks what it needs to know, and drafts the objective and capabilities into the editor. It can't change the project; you edit and save.</p></div>`)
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
      if (!files.length) { tell("Choose the documents to import", "<p>Tick the ones that describe the project's objective or capabilities, or type their paths.</p>"); return; }
      return openRecordEditor("import", {files, returnTo: ret, start: `Please turn these documents into the project's scientific objective and capabilities: ${files.join(", ")}.`});
    }
    return openRecordEditor(task, task === "setup" ? {returnTo: ret, start: "Please read the project, then help me set up its scientific objective and capabilities."} : {returnTo: ret});
  }
  if (b.dataset.reedit !== undefined) return openRecordEditor("edit", {returnTo: b.closest("#start") ? "overview" : ""});
  if (b.dataset.gosetup !== undefined) { openRecords("goals"); return; }
  if (!RE || !b.closest("#record-ed")) return;
  if (b.id === "re-cancel") { if (!RE.touched || await ask({title: "Discard your changes?", body: "<p>Nothing you changed here has been saved.</p>", ok: "Discard", danger: true})) closeRecordEditor(); return; }
  if (b.id === "re-save") return reSave();
  if (b.id === "re-ask") { RE.task = RE.saved.goals ? "edit" : "setup"; renderRecordEditor(); loadRecordChat(); return; }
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
});
document.addEventListener("input", (e) => {
  if (!RE || !e.target.closest("#record-ed")) return;
  const t = e.target;
  if (t.id === "re-goals") RE.goals = t.value;
  else if (t.id === "re-cap-raw") RE.capRaw = t.value;
  else if (t.dataset.cf) { const ccard = t.closest(".cpe"); if (ccard) RE.caps[+ccard.dataset.ci][t.dataset.cf] = t.value; }
  else return;
  RE.touched = true; reCheck();
});
document.addEventListener("change", (e) => {
  if (!RE || !e.target.closest("#record-ed")) return;
  if (e.target.dataset.cf === "status") { RE.caps[+e.target.closest(".cpe").dataset.ci].status = e.target.value; RE.touched = true; reCheck(); }
});
document.addEventListener("submit", (e) => {
  if (e.target.id !== "re-form") return; e.preventDefault();
  const text = $("#re-text").value.trim(); if (text) reAsk(text);
});
document.addEventListener("keydown", (e) => {
  if (e.target.id === "re-text" && e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#re-form").requestSubmit(); }
});
