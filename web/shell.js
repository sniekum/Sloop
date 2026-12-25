// The frame around the tabs: project list, header, commands, SSE live ticks, Global Search (Cmd-K), Settings, views.
// ── sidebar ──
function projState(p) {
  if (!p.exists) return ["Folder missing", "bad"];
  if (p.starting) return ["Starting", "waiting"];
  if (p.running) {
    if (p.review_errors) return [`<mark>Review outage · ${p.review_errors}</mark>`, "bad"];
    if (p.pending) return [`<mark>Needs you · ${p.pending}</mark>`, "waiting"];
    if (p.stopping) return ["Stopping", "waiting"];
    if (p.paused) return ["Paused", "waiting"];
    if (p.phase === "done") return ["Done", "good"];
    return ["Running" + (p.teams.length > 1 ? ` · ${p.teams.length} teams` : ""), "working"];
  }
  if (p.failed) return ["Couldn't start", "bad"];
  if (p.phase === "done") return ["Done", ""];
  if (p.run) return ["Stopped", ""];
  return ["No run yet", ""];
}
function renderSidebar() {
  if (SNAP) return;   // a snapshot has no project list
  const ul = $("#projects");
  ul.innerHTML = OV.projects.map(p => {
    const [txt, cls] = projState(p);
    return `<li><button class="proj ${p.path === SEL ? "sel" : ""}" data-proj="${esc(p.path)}" title="${esc(p.path)}">
      <span class="pn">${esc(p.name)}</span><span class="ps"><span class="dot ${cls}"></span>${txt}</span></button>
      <button class="quiet rm" data-rm="${esc(p.path)}" title="Close this project" aria-label="Close ${esc(p.name)}">×</button></li>`;
  }).join("");
  const closed = OV.closed || [];
  $("#recent").hidden = !closed.length;
  setHtml($("#recent-list"), closed.map(c => `<li><button class="quiet rc" data-reopen="${esc(c.path)}" title="Open ${esc(c.path)} again">${esc(c.name)}</button></li>`).join(""));
  const h = OV.herdr, ok = h.state === "running" || h.state === "started", warn = h.found && h.warn;
  $("#herdr").innerHTML = `<span class="dot ${!h.found ? "bad" : warn ? "waiting" : ok ? "good" : ""}"></span><span>${
    !h.found ? "herdr isn't installed or isn't on PATH" : warn ? (/^Sloop was tested/.test(h.warn) ? "herdr: not the tested version" : "herdr: needs attention")
    : h.state === "started" ? "herdr: started in the background" : ok ? "herdr: running" : "herdr: not checked yet"}</span>`;
  $("#herdr").classList.toggle("warned", !!warn);
  $("#herdr").onclick = warn ? () => tell("herdr", `<p>${esc(h.warn)}</p>`) : null;
  const waiting = OV.projects.reduce((n, p) => n + (p.pending || 0), 0);
  document.title = (waiting ? `(${waiting}) ` : "") + "Sloop";
  const badge = $("#side-badge");
  badge.textContent = waiting; badge.hidden = !waiting;
  badge.title = `${waiting} request${waiting === 1 ? "" : "s"} waiting for you`;
  $("#herdr").title = warn ? h.warn : $("#herdr").textContent;
}
function setSide(off) {
  $(".app").classList.toggle("side-off", off); store.set("sideOff", off);
  const b = $("#side-toggle"), t = off ? "Show the project list" : "Hide the project list";
  b.textContent = off ? "»" : "«"; b.title = t; b.setAttribute("aria-label", t);
  requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
}
$("#side-toggle").onclick = () => setSide(!$(".app").classList.contains("side-off"));
setSide(store.get("sideOff", false));

// ── header ──
function headerState() {
  if (ST.running) {
    const s = ST.state;
    if (s.starting) return ["Starting", "starting"];
    if (s.stopping) return ["Stopping", "stopping"];
    const c = s.cleanup?.now;
    if (s.paused && c?.mode === "refactor" && c.error) return ["Refactor paused", "failed"];
    if (s.paused) return ["Paused", "paused"];
    if ((s.review_errors || []).length) return ["Review outage", "failed"];
    if (s.pending.length) return ["Waiting for you", "you"];
    if (s.phase === "done") return ["Done", "running"];
    if (c?.mode === "refactor") {
      if (c.error || s.teams?.some(t => t.error)) return ["Refactor blocked", "failed"];
      if (s.blocked?.length) return ["Waiting for you", "you"];
      if (c.stage === "complete") return ["Wrapping up refactor", "running"];
      if (c.stage === "inspect" || refactorWait(s)?.baseline) return ["Pre-refactor baselines running", "running"];
      return [c.stage === "drain" ? "Preparing to refactor" : "Code refactoring", "running"];
    }
    if (s.checkpoint) return [`Checkpoint c${String(s.checkpoint.id).padStart(2, "0")}`, "checkpoint"];
    return ["Running", "running"];
  }
  const u = ST.setup;
  if (u.old_loop) return ["Running (older version)", "paused"];
  if (u.starting) return ["Starting", "starting"];
  if (u.failed) return ["Couldn't start", "failed"];
  if (u.run && u.run.phase === "done") return ["Done", "stopped"];
  if (u.run) return ["Stopped", "stopped"];
  return ["No run yet", "stopped"];
}
function renderHeader() {
  const p = OV.projects.find(x => x.path === SEL);
  $("#pname").textContent = p ? p.name : SEL.split("/").pop();
  if (SNAP) {
    $("#state").textContent = "Read-only snapshot"; $("#state").className = "state stopped";
    $("#sub").textContent = "taken " + new Date(SNAP.taken * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
    return;
  }
  const [t, c] = headerState();
  $("#state").textContent = t; $("#state").className = "state " + c;
  // the run's controls stay in place, greyed out when they can't act; Resume continues a paused or stopped run, or
  // a team an error stopped
  const s = ST.running ? ST.state : null, u = ST.setup || {};
  $("#sub").textContent = s && s.starting ? "Setting up agents…" : "";
  const noAsk = $("#no-ask"), mode = (s || u).no_ask;
  if (!noAsk.dataset.saving) noAsk.checked = !!mode;
  noAsk.disabled = !!noAsk.dataset.saving || u.old_loop || (!s && (!u.exists || u.starting)) || typeof mode !== "boolean";
  noAsk.parentElement.title = s && mode == null ? "Stop and resume the loop to use No-ask." :
    "All teams decide within existing permissions, including open questions. Stays on for this project until switched off.";
  $("#pause").disabled = !s || !!s.paused;
  $("#resume").disabled = s ? !(s.paused || (s.teams || []).some(t => t.error)) : !(u.run && u.run.phase !== "done" && !u.starting && !u.old_loop);
  for (const m of [$("#schedmenu"), $("#stopmenu")]) {
    m.classList.toggle("off", !s); m.querySelector("summary").setAttribute("aria-disabled", String(!s));
    if (!s) m.open = false;
  }
  $("#controls").hidden = false; $("#controls-off").hidden = false;
  $("#reveal").textContent = navigator.platform.startsWith("Mac") ? "Show in Finder" : "Open folder";
}

// ── commands ──
async function runCmd(cmd, args = []) {
  const r = await post("/api/cmd", {repo: SEL, cmd, args});
  if (r.job) {
    while (true) {
      await new Promise(res => setTimeout(res, 1000));
      const j = await get("/api/job?id=" + r.job);
      if (j.done) { refreshProject(); if (VIEW === "overview") loadFeed(); const last = (j.responses || []).slice(-1)[0] || {}; return {ok: !!last.ok, msg: last.msg || ""}; }
    }
  }
  setTimeout(() => { refreshProject(); if (VIEW === "overview") loadFeed(); }, 150);
  const last = (r.responses || []).slice(-1)[0] || {};
  return {ok: !!r.ok, msg: last.msg || r.msg || ""};
}
function openAgent(label) { store.set("agent:" + SEL, label); setView("agents"); renderAgents(); if (curTerm) curTerm.term.focus(); }
document.addEventListener("click", (e) => {
  for (const m of document.querySelectorAll("details.menu[open]")) if (!m.contains(e.target)) m.open = false;
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("button,[data-preview-file],[data-preview-commit]"); if (!b) return;
  const d = b.dataset;
  if (d.previewFile) {   // a snapshot has no Code tab: its previews are the text the record points to
    if ($("#dlg").open) $("#dlg").close();
    if (SNAP || /\.(png|jpe?g|gif|webp|svg)$/i.test(d.previewFile) || typeof openCode !== "function") openPreview("file", d.previewFile);
    else openCode({file: d.previewFile});
    return;
  }
  if (d.previewCommit) {
    if ($("#dlg").open) $("#dlg").close();
    if (typeof openCode === "function" && !SNAP) openCode({commit: d.previewCommit});
    else openPreview("commit", d.previewCommit);
    return;
  }
  if (b.tagName !== "BUTTON") return;
  if (d.proj) { selectProject(d.proj); return; }
  if (d.rm) { closeProject(d.rm); return; }
  if (d.reopen) { const r = await post("/api/projects/add", {path: d.reopen});
    if (!r.ok) return tell("Couldn't open it", `<p>${esc(r.msg)}</p>`);
    await refreshAll(); selectProject(r.path); return; }
  if (d.agent) { openAgent(d.agent); return; }
  if (d.term) { openAgent(d.term); return; }
  if (d.pin) { await runCmd("hold", [d.pin, "0"]); return; }
  if (d.release) { await runCmd("release", [d.release]); return; }
  if (d.msg) { $("#msg").focus(); return; }
  if (d.restart && await ask({title: `Reset ${d.restart}'s context?`, body: "<p>Before its next task it starts fresh and re-reads the notebook and its directive.</p>", ok: "Reset"})) return runCmd("restart", [d.restart]);
  if (d.respawn && await ask({title: `Restart ${d.respawn}'s process?`, body: "<p>This closes its herdr pane and launches a fresh agent process. Useful after a CLI crash or auth refresh.</p>", ok: "Restart process", danger: true})) {
    const r = await runCmd("respawn", [d.respawn]); toast(r.ok ? "Restarted" : "Restart failed"); if (!r.ok) tell("Couldn't restart it", `<p>${esc(r.msg)}</p>`); return; }
  if (d.tpick) {  // an option of the menu in an agent's terminal; one that quits its CLI asks first
    if (/\b(exit|quit)\b/i.test(b.textContent) && !await ask({title: `${b.textContent}?`, body: `<p>This closes ${esc(whoIs(d.tpick))}'s program, so it stops working until it's restarted.</p>`, ok: b.textContent, danger: true})) return;
    b.disabled = true;
    const r = await runCmd("term_pick", [d.tpick, d.ti, d.tsig]);
    if (r.ok) toast(r.msg || "Done"); else { b.disabled = false; tell("Nothing was chosen", `<p>${esc(r.msg)}</p>`); }
    return; }
  if (d.revRetry) { const r = await runCmd("review_retry", [d.revRetry]); toast(r.ok ? "Retrying review" : "Couldn't retry"); return; }
  if (d.cleanupCancel) {
    const kind = d.cleanupCancel;
    const title = kind === "refactor" ? "Cancel this refactor?" : kind === "queued" ? "Cancel the queued cleanup?" : "Cancel the running cleanup?";
    const body = kind === "refactor"
      ? "<p>Your branch stays untouched at the pre-refactor commit, disposable refactor worktrees are discarded, and your research sessions resume.</p>"
      : kind === "queued"
      ? "<p>The queued code cleanup will be removed immediately so you can continue research or start a new cleanup with different options.</p>"
      : "<p>Team 1 will wrap up its current step, then a checkpoint will end the cleanup so you can resume research or start a new one.</p>";
    if (await ask({title, body, ok: kind === "refactor" ? "Cancel refactor" : "Cancel cleanup", danger: kind === "refactor"})) {
      const r = await runCmd("cleanup_cancel");
      toast(r.ok ? (kind === "queued" ? "Cleanup cancelled" : "Cancelling…") : "Couldn't cancel");
      if (!r.ok) tell("Couldn't cancel", `<p>${esc(r.msg)}</p>`);
    }
    return;
  }
  if (d.refactorAcceptBaseline && await ask({
    title: "Accept baseline with known pre-existing failures?",
    body: "<p>Sloop will move straight to refactor planning using the recorded inspection reports without re-running the baseline. Post-refactor validation will still require <strong>zero new failures</strong> compared to this baseline.</p>",
    ok: "Accept & continue",
  })) {
    const r = await runCmd("refactor_accept_baseline");
    toast(r.ok ? "Baseline accepted; moving to planning" : "Couldn't accept baseline");
    if (!r.ok) tell("Couldn't accept baseline", `<p>${esc(r.msg)}</p>`);
    return;
  }
  if (d.revRespawn && await ask({title: "Restart agent and retry review?", body: "<p>Closes the reviewer's pane, starts a fresh process, and re-runs this review.</p>", ok: "Restart & retry"})) {
    const r = await runCmd("review_respawn", [d.revRespawn]); toast(r.ok ? "Restarting & retrying" : "Couldn't restart"); return; }
  if (d.revSkip && await ask({title: "Proceed single-reviewed once?", body: "<p>The step or checkpoint will continue without this reviewer's sign-off and will be marked <strong>Single-reviewed</strong> in the Research Feed and run health telemetry.</p>", ok: "Proceed single-reviewed", danger: true})) {
    const r = await runCmd("review_skip", [d.revSkip]); toast(r.ok ? "Proceeding single-reviewed" : "Couldn't skip"); return; }
  if (d.wake && await ask({title: "Stop waiting for the job?", body: "<p>The team's coder gets its next task now, without waiting for the background job to finish.</p>", ok: "Stop waiting"})) return runCmd("wake", [d.wake]);
  if (d.cancel) { const r = await runCmd("cancel", [d.cancel]); if (r.ok) toast("Trigger cancelled"); return; }
  if (d.rollback && await ask({title: `Roll back to ${d.rollback}?`, body: "<p>Everything returns to that checkpoint. Work after it is kept under git tags, and the planner re-plans.</p>", ok: "Roll back", danger: true})) {
    const r = await runCmd("rollback", [d.rollback]); await tell(r.ok ? "Rolling back" : "Couldn't roll back", `<p>${esc(r.msg)}</p>`); }
});
$("#no-ask").onchange = async ({target}) => {
  const repo = SEL, on = target.checked;
  target.dataset.saving = "1";
  target.disabled = true;
  try {
    const r = await runCmd("no-ask", [on ? "on" : "off"]);
    if (repo === SEL) {
      if (!r.ok) target.checked = !on;
      toast(r.msg || "Couldn’t change No-ask.");
    }
  } finally {
    delete target.dataset.saving;
    await refreshProject();
  }
};
$("#pause").onclick = () => runCmd("pause");
$("#resume").onclick = async () => {   // a paused run carries on; a stopped one starts again, as Command Center's Resume run
  if (ST && ST.running) return runCmd("resume");
  $("#resume").disabled = true;
  toast("Resuming. This can take a minute while herdr starts the agents.");
  const r = await post("/api/start", {repo: SEL, mode: "resume"});
  if (!r.ok) tell("Couldn't resume the run", `<p>${esc(r.msg || "Something went wrong.")}</p>`);
  startSig = ""; await refreshAll();
};
for (const m of [$("#schedmenu"), $("#stopmenu")])   // greyed out while no run is going
  m.querySelector("summary").addEventListener("click", (e) => { if (m.classList.contains("off")) e.preventDefault(); });
$("#replan").onclick = async () => {
  $("#schedmenu").open = false;
  const r = await runCmd("checkpoint", []); setBusy(r.msg, !r.ok); toast(r.ok ? "Checkpoint scheduled" : "Couldn't schedule checkpoint"); };
$("#stop").onclick = async () => { $("#stopmenu").open = false;
  if (await ask({title: "Stop after the current turns?", body: "<p>The agents finish what they're doing, then the loop stops. The agents stay up in herdr, and you can resume any time.</p>", ok: "Stop"})) { const r = await runCmd("stop"); setBusy(r.msg, !r.ok); } };
$("#stopnow").onclick = async () => { $("#stopmenu").open = false;
  if (await ask({title: "Stop right now?", body: "<p>Sloop stops coordinating now. Agents can keep working in herdr. When you resume, Sloop checks for finished reports and asks agents to continue unfinished steps.</p>", ok: "Stop now", danger: true})) { try { await runCmd("stop", ["now"]); } catch (e) {} } };
$("#reveal").onclick = () => post("/api/reveal", {repo: SEL});
$("#composer").onsubmit = async (e) => {
  e.preventDefault();
  const text = $("#msg").value.trim(); if (!text) return;
  $("#send").disabled = true; setBusy("Waiting for the planner to reply. This can take a minute.", false);
  try { const r = await runCmd("msg", ["planner", text]);
        if (r.ok) { $("#msg").value = ""; setBusy("", false); } else setBusy(r.msg); }
  catch (err) { setBusy("Couldn't reach the loop."); }
  $("#send").disabled = false;
};
$("#msg").onkeydown = (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) $("#composer").requestSubmit(); };

// ── Global Search (Cmd-K / Ctrl-K) ──
let searchTimer = null;
let memoryRepo = null;
function memoryMode() {
  const mode = $("#memory-mode").value;
  $("#memory-target").hidden = mode !== "pilot";
  $("#memory-note").textContent = {
    auto: "Each team’s coder gets relevant, approved lessons at the start of a new assignment. No manual approval needed.",
    pilot: "Only the selected team’s coder gets relevant lessons on new assignments.",
    inspect: "The planner can save lessons. Switch to Automatic to share them with all matching teams.",
    off: "Learning and delivery stop. Existing lessons and search stay available."
  }[mode];
}
let inviteRepo = null, firstRunMemory = false;
function historyFiles(sources) {
  if (!sources?.digest) return "";
  const parts = [];
  if (sources.files.length) parts.push(plural(sources.files.length, "file"));
  if (sources.commits) parts.push(plural(sources.commits, "recent commit subject"));
  return `<details><summary>Sources · ${esc(parts.join(" and "))}</summary>
    <p class="hint">Sloop sends short excerpts from these files and recent Git commit subjects. Suggestions need independent evidence before publication.</p>
    <ul class="history-files">${sources.files.map(f => `<li>${esc(f)}</li>`).join("")}</ul></details>`;
}
function historyInvitation() {
  if (SNAP) return;
  const box = $("#learn-invite"), repo = SEL;
  const updateFresh = () => {
    const field = $("#new-memory-field");
    if (field) field.hidden = !firstRunMemory;
  };
  if (inviteRepo === repo) return updateFresh();
  inviteRepo = repo;
  firstRunMemory = false;
  box.hidden = true;
  box.replaceChildren();
  post("/api/skills/invite", {repo, op: "check"}).then(data => {
    if (SEL !== repo || repo !== inviteRepo || !data?.ok) return;
    firstRunMemory = !!data.fresh;
    updateFresh();
    if (!data.offer) return;
    const intro = data.reviewed ? `Sloop found ${plural(data.reviewed, "reviewed step")}. It can recover archived objections and look for reusable methods and mistakes.`
      : "Sloop can look for reusable methods and mistakes in earlier project work. These suggestions start out unverified.";
    const delivery = data.opt_in === "auto"
      ? "The planner will automatically offer approved lessons to all matching teams on new assignments."
      : "Your Inspect setting keeps suggestions with the planner.";
    box.innerHTML = `<h2 id="learn-invite-title">Learn from previous research?</h2>
      <p>${esc(intro)}</p>${historyFiles(data.sources)}
      <p class="hint">Uses multiple calls to ${esc(data.model)} in the background. ${delivery}</p>
      <div class="row"><button type="button" class="primary" data-history="start">Learn from history</button>
      <button type="button" class="quiet" data-history="later">Remind me later</button>
      <button type="button" class="quiet" data-history="skip">Skip</button></div>
      <div class="busy err" role="status"></div>`;
    box.hidden = false;
    box.onclick = async e => {
      const op = e.target.closest("[data-history]")?.dataset.history;
      if (!op || repo !== SEL) return;
      const start = op === "start";
      box.querySelectorAll("button").forEach(b => b.disabled = true);
      try {
        const result = await post(start ? "/api/skills/learn" : "/api/skills/invite",
          {repo, op, memory: data.opt_in, digest: data.sources.digest});
        if (repo !== SEL) return;
        if (!result?.ok) throw Error(result?.msg || "Could not save the choice.");
        box.hidden = true;
        if (start) return showMemory();
        toast(op === "later" ? "Sloop will ask again in a day." : "You can still start a review in Project memory.");
      } catch (err) {
        if (repo !== SEL) return;
        box.querySelector(".err").textContent = err.message;
        box.querySelectorAll("button").forEach(b => b.disabled = false);
      }
    };
  }).catch(() => { if (inviteRepo === repo) inviteRepo = null; });
}
let learnTimer = null, learnSerial = 0;
function historyProgress(j) {
  const elapsed = !j.stopping && fmtProgElapsed(j.call_started);
  const unit = j.repository ? "source" : "step";
  const stage = j.stopping ? "Stopping…" : j.phase === "archives"
    ? j.repository ? "Reading project sources…" : "Recovering archived reviews…"
    : j.phase === "ranking" ? "Comparing and ranking lessons…"
    : j.batch ? `Batch ${j.batch} of ${j.batches} · Reviewing ${plural(j.batch_size, unit)}` : "Preparing batches…";
  const retry = j.stopping || !j.retry_part ? "" : j.retry_parts === 1 ? " · Retrying once"
    : ` · Retry part ${j.retry_part} of ${j.retry_parts}`;
  const slow = elapsed && Date.now() / 1000 - j.call_started >= 15 * 60 ? " · Taking longer than usual" : "";
  const limit = j.timeout % 3600 === 0 ? `${j.timeout / 3600}h` : `${Math.ceil(j.timeout / 60)} min`;
  const timing = elapsed ? ` · ${elapsed} elapsed (limit ${limit} per call)` : "";
  const total = j.total ? ` · ${j.done} of ${plural(j.total, unit)} complete` : "";
  return `${stage}${retry}${slow}${timing}${total} · ${j.model}`;
}
function historyPanel(data) {
  clearTimeout(learnTimer);
  const serial = ++learnSerial, repo = memoryRepo;
  const btn = $("#learn-run"), note = $("#learn-status");
  const job = data.learning, seed = data.learned, active = data.mode !== "off";
  const retry = ["stopped", "error"].includes(job.phase);
  const enabled = active && (data.reviewed > 0 || !!data.sources?.digest);
  $("#learn-files").innerHTML = job.busy ? "" : historyFiles(data.sources);
  if (job.phase || seed.id) $("#learn-invite").hidden = true;
  const current = () => serial === learnSerial && SEL === repo && $("#memory-dlg").open;
  const hint = seed.id && seed.drafts.length
    ? data.seen ? "The planner reviewed these suggestions. Accepted lessons appear below."
      : active ? "Drafts will go to the planner automatically at the next full research checkpoint."
        : "Enable learning to send drafts to the planner."
    : "";
  $("#learn-drafts").innerHTML = !seed.id ? "" : `<details>
    <summary>History review · ${esc(plural(seed.reviewed, seed.repository ? "source" : "step"))} · ${plural(seed.drafts.length, "draft")}</summary>
    <p class="hint">${esc(seed.model)} · ${esc(new Date(seed.finished * 1000).toLocaleString())}</p>
    ${seed.repository ? "<p>Unverified suggestions from project files and Git history. Publication requires evidence from reviewed steps.</p>" : ""}
    ${seed.missing ? `<p>Missing objection text for ${esc(plural(seed.missing, "review"))}. Verdicts alone cannot support a warning.</p>` : ""}
    ${seed.missing_results ? `<p>Missing or ambiguous records for ${esc(plural(seed.missing_results, "result ID"))}.</p>` : ""}
    ${seed.rejected ? `<p>${esc(plural(seed.rejected, "suggestion"))} lacked sufficient evidence.</p>` : ""}
    ${seed.stale ? `<p>${esc(plural(seed.stale, "draft"))} hidden because the evidence changed.</p>` : ""}
    ${seed.drafts.map(d => `<details><summary>${esc(d.trigger)}</summary>
      <p class="hint">${esc(d.type)} · ${esc(d.scope)}</p>
      <p>${esc(d.action)}</p><p>Exception — ${esc(d.exception)}</p><p>${esc(d.reason)}</p>
      <p class="hint">${esc(d.sources.join(", "))}${d.comparison ? " · " + esc(d.comparison) : ""}</p></details>`).join("")}
    </details>`;
  $("#learn-model").innerHTML = enabled && !job.busy ? modelSelectHtml("HISTORY_MODEL", job.spec || "", {
    ariaLabel: "History review model", autoLabel: "Use Project Brief model", deferSave: true}) : "";
  btn.disabled = job.busy ? job.stopping : !enabled;
  btn.textContent = job.busy ? "Cancel review" : retry ? "Resume review" : seed.id ? "Review history again" : "Learn from history";
  async function poll() {
    if (!current()) return;
    try {
      const state = await get("/api/skills/learn?repo=" + encodeURIComponent(repo));
      if (!current()) return;
      if (!state.busy) return showMemory(true);
      note.textContent = historyProgress(state);
      btn.disabled = state.stopping;
    } catch { note.textContent = "Reconnecting to history review…"; }
    learnTimer = setTimeout(poll, 1200);
  }
  if (job.busy) {
    note.textContent = historyProgress(job);
    learnTimer = setTimeout(poll, 800);
  } else {
    const saved = job.total ? ` ${job.done} of ${plural(job.total, job.repository ? "source" : "step")} complete.` : "";
    const info = !active ? "Choose Automatic and click Apply to learn and share lessons, or Inspect for the planner alone."
      : !enabled ? "Available after the first reviewed step."
      : retry ? (job.error || "Review stopped.") + saved + " Resume with the same model and effort to reuse matching batches."
      : seed.id ? hint || "No new drafts to send to the planner."
      : data.sources?.digest ? "Review project sources for unverified ideas. This uses multiple model calls."
      : `Review ${plural(data.reviewed, "step")} and recover archived objections. This uses multiple model calls.`;
    note.textContent = info;
  }
  btn.onclick = async () => {
    if (!current()) return;
    btn.disabled = true;
    const model = $("#learn-model .mpick")?.dataset.mpickVal || "";
    try {
      const result = await post("/api/skills/learn", {repo, op: job.busy ? "stop" : "start", model, digest: data.sources?.digest});
      if (!current()) return;
      if (result?.ok) return showMemory(true);
      note.textContent = result?.msg || "Could not update history review.";
    } catch { note.textContent = "Could not connect. Reopen project memory to check progress."; }
    btn.disabled = false;
  };
}
$("#memory-dlg").onclose = () => { clearTimeout(learnTimer); learnSerial++; };
async function showMemory(refresh = false) {
  const repo = SEL;
  const serial = ++learnSerial;
  const [data] = await Promise.all([get("/api/skills?repo=" + encodeURIComponent(repo)), ensureModels()]);
  if (serial !== learnSerial || (refresh && !$("#memory-dlg").open)) return;
  if (SEL !== repo || !data?.ok) return toast("Could not load project memory.");
  memoryRepo = repo;
  $("#memory-mode").value = data.mode;
  $("#memory-team").innerHTML = [...new Set([...data.teams, data.team])].map(t =>
    `<option value="${esc(t)}">${esc(teamName(t))}</option>`).join("");
  $("#memory-team").value = data.team;
  memoryMode();
  historyPanel(data);
  const entries = Object.values(data.entries).map(e => {
    const suspended = data.suspended.includes(e.id);
    const label = suspended ? " · suspended" : data.eligible.includes(e.id) ? "" : " · missing evidence";
    return `<details><summary>${esc(e.trigger)}${label}</summary>
      <p class="hint">${esc(e.id)} · ${esc(e.type)} · ${esc(e.scope)}</p>
      <p>${esc(e.action)}</p><p>Exception — ${esc(e.exception)}</p><p>${esc(e.reason)}</p>
      <p class="hint">${esc(e.sources.join(", "))}</p>
      <button class="quiet" type="button" data-skill="${esc(e.id)}" data-op="${suspended ? "restore" : "suspend"}">${suspended ? "Restore" : "Suspend"}</button></details>`;
  });
  $("#memory-bank").innerHTML = "<h4>Published lessons</h4>" + (entries.join("") || '<p class="hint">No published lessons yet.</p>') +
    (data.skipped?.length ? '<details><summary>Skipped lessons and proposals</summary>' + data.skipped.map(s =>
      `<p>Checkpoint ${esc(s.checkpoint)}${s.reason ? " · Whole proposal skipped · " + esc(s.reason) : ""}</p>` +
      Object.entries(s.lessons || {}).map(([id, why]) =>
        `<p>${esc(id)} · ${esc(why)}</p>`).join("")).join("") + "</details>" : "") +
    (data.history.length ? '<details><summary>Revision history</summary>' + data.history.map(h =>
      `<p><strong>${esc(h.version)}</strong></p>` + Object.entries(h.changes).map(([id, why]) =>
        `<p>${esc(id)} · ${esc(why)}</p>`).join("")).join("") + "</details>" : "") +
    (data.offers.length ? '<details><summary>Recent assignments</summary><p class="hint">An offer records what the coder saw. The report and reviews describe what followed.</p>' +
      data.offers.map(o => `<p><strong>${esc(teamName(o.team))} · Step ${esc(o.step)}</strong> · ${esc(o.offered.join(", ") || "No advice")} <span class="hint">${esc(o.version)}</span></p>
        <p>${esc(o.summary || "No reviewed summary available.")}</p><p class="hint">${esc(Object.entries(o.verdicts || {}).map(([r, v]) => r + " " + v).join(" · "))}</p>
        ${Object.values(o.objections || {}).flat().map(text => "<p>" + esc(text) + "</p>").join("")}`).join("") + "</details>" : "");
  if (!$("#memory-dlg").open) $("#memory-dlg").showModal();
}
async function updateMemory(fields) {
  if (!memoryRepo || memoryRepo !== SEL) return;
  const result = await post("/api/skills", {repo: SEL, ...fields});
  if (!result?.ok) return toast(result?.msg || "Could not update project memory.");
  if (fields.op === "mode") {
    firstRunMemory = false;
    if ($("#new-memory-field")) $("#new-memory-field").hidden = true;
    if (fields.mode !== "inspect") $("#learn-invite").hidden = true;
  }
  await showMemory(true);
  $("#memory-note").textContent = "Saved for this project. " + $("#memory-note").textContent;
}
$("#memory-open").onclick = () => showMemory();
$("#memory-mode").onchange = memoryMode;
$("#memory-save").onclick = () => updateMemory({op: "mode", mode: $("#memory-mode").value, team: $("#memory-team").value});
$("#memory-body").onclick = event => {
  const btn = event.target.closest("[data-skill]");
  if (btn) updateMemory({op: btn.dataset.op, id: btn.dataset.skill});
};

function openSearch() {
  if (!SEL || SNAP) return;
  const dlg = $("#search-dlg"), inp = $("#search-q"), res = $("#search-res");
  inp.value = "";
  res.innerHTML = `<div class="hint">Type to search milestones, findings, claims, experiments, decisions, feed entries, and slides.</div>`;
  dlg.showModal();
  inp.focus();
}
let currentSearch = [];
async function runSearch(q) {
  const repo = SEL;
  const res = $("#search-res");
  if (!q.trim()) { res.innerHTML = `<div class="hint">Type to search across the whole project…</div>`; return; }
  const r = await get(`/api/search?repo=${encodeURIComponent(SEL)}&q=${encodeURIComponent(q.trim())}`);
  if (repo !== SEL || $("#search-q").value.trim() !== q.trim()) return;
  currentSearch = (r && r.hits) || [];
  const gaps = Object.entries(r?.missing_reviews || {}).map(([team, n]) => teamName(team) + " (" + n + ")");
  const notice = gaps.length ? '<p class="hint">Some review text is unavailable for ' + esc(gaps.join(", ")) +
    '. <button type="button" class="link" id="search-import">Look in archives</button></p>' : "";
  res.innerHTML = notice + (currentSearch.length ? "" : `<div class="hint">No matches for “${esc(q)}”.</div>`) +
    currentSearch.map((h, i) => `<button type="button" class="s-hit" data-index="${i}" data-stab="${esc(h.tab)}" data-starget="${esc(h.target)}">
    <span class="s-kind">${esc(h.kind)}</span>
    <span class="s-main"><strong>${esc(h.title)}</strong>${h.time ? " · " + esc(fdWhen(h.time)) : ""}${h.status ? ` <span class="hint">(${esc(h.status)})</span>` : ""}<span class="s-snip">${esc(h.snippet || "")}</span></span>
  </button>`).join("");
}
$("#search-btn")?.addEventListener("click", openSearch);
$("#search-q")?.addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  const v = e.target.value;
  searchTimer = setTimeout(() => runSearch(v), 150);
});
$("#search-res")?.addEventListener("click", async (e) => {
  if (e.target.id === "search-import") {
    const repo = SEL, btn = e.target;
    btn.disabled = true;
    btn.textContent = "Checking archives…";
    let missed = 0;
    try {
      while (repo === SEL && btn.isConnected && $("#search-dlg").open) {
        const r = await post("/api/history/import", {repo});
        if (!r.ok) return toast(r.msg || "Could not read historical reviews.");
        missed += r.skipped;
        if (!r.more) {
          if (repo === SEL) await runSearch($("#search-q").value);
          toast(missed ? "Some archives could not be read." : "Checked all available review archives.");
          break;
        }
      }
    } finally { btn.disabled = false; btn.textContent = "Look in archives"; }
    return;
  }
  const b = e.target.closest(".s-hit"); if (!b) return;
  $("#search-dlg").close();
  const tab = b.dataset.stab, target = b.dataset.starget || "";
  const hit = currentSearch[+b.dataset.index];
  const excerpt = () => tell(hit.title, '<p class="hint">' +
    esc([hit.run, fdWhen(hit.time), hit.status].filter(Boolean).join(" · ")) +
    '</p><div style="white-space:pre-wrap;overflow-wrap:anywhere">' + esc(hit.detail || hit.snippet) +
    '</div><p class="hint">' + esc((hit.sources || []).join(" · ")) + '</p>', true);
  if (hit?.kind === "decision") return excerpt();
  if (tab === "explorer") {
    if (target.startsWith("claim:")) return openClaim(target.slice(6));
    if (target.startsWith("exp:")) return openExperiment(target.slice(4));
    if (target === "decisions" || target === "capabilities") { xpSel = target; store.set("xp:" + SEL, xpSel); setView("explorer"); return; }
    if (target) return openMilestone(target);
    return setView("explorer");
  }
  if (tab === "slides") {
    setView("slides");
    if (target.startsWith("slide:")) setTimeout(() => goSlide(+target.slice(6)), 250);
    return;
  }
  if (tab === "viz") {
    if (target.startsWith("viz:") && typeof openVizItem === "function") return openVizItem(target.slice(4));
    return setView("viz");
  }
  if (tab === "code") {
    if (target.startsWith("file:") && typeof openCode === "function") return openCode({file: target.slice(5)});
    return setView("code");
  }
  if (tab === "feed" && hit) {
    const el = $("#feed")?.querySelector(`[data-event="${CSS.escape(target)}"][data-run="${CSS.escape(hit.run || "")}"]`);
    if (!el || hit.review) return excerpt();
    setView("overview");
    el.classList.add("flash");
    el.scrollIntoView({block: "center", behavior: "smooth"});
  }
});
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k" && !e.altKey) {
    e.preventDefault();
    if ($("#search-dlg").open) $("#search-dlg").close(); else openSearch();
  }
});

// ── Settings Dialog (edits herdr_loop_config.py safely; single-surface models stay inline on their tabs, while shared loop agent role models live here) ──
const MODEL_SETTING_KEYS = new Set(["BRIEFING_MODEL", "ADVISOR_MODEL", "DATAVIZ_MODEL", "DATAVIZ_REVIEW_MODEL", "PLAIN_MODEL", "PLAIN_REVIEW_MODEL", "REPORTER_MODEL", "SLIDES_REVIEW_MODEL"]);
const ROLE_MODEL_KEYS = ["PLANNER_MODEL", "CODER_MODEL", "BUGS_MODEL", "SCIENCE_MODEL"];
const ROLE_MODEL_SET = new Set(ROLE_MODEL_KEYS);
const SWARM_MODEL_KEYS = [1, 2, 3, 4, 5, 6].map(i => `SWARM_EXPLORER_${i}_MODEL`).concat("SWARM_SYNTH_MODEL");
// show a picker for each explorer the swarm may have, as "Max explorers per swarm" changes
document.addEventListener("input", (e) => {
  if (!e.target.matches || !e.target.matches('#settings-body [data-setk="SWARM_MAX_EXPLORERS"]')) return;
  const n = parseInt(e.target.value, 10) || 0;
  for (const row of $("#settings-body").querySelectorAll("[data-swslot]")) row.hidden = Number(row.dataset.swslot) > Math.max(2, n);
});
const ROLE_MODEL_META = {
  PLANNER_MODEL: ["Planner", "Plans workstreams, updates the notebook, and coordinates checkpoints"],
  CODER_MODEL: ["Coder", "Implements code and runs experiments across all teams"],
  BUGS_MODEL: ["Bug / code reviewer", "Checks correctness, tests, and reproducibility on every step"],
  SCIENCE_MODEL: ["Science reviewer", "Checks methodology, validity, and claims on every step"],
};
const SETTING_META = {
  MAX_TEAMS: ["Max parallel teams", "1–8 workstreams running in parallel worktrees"],
  AUTONOMY_MODE: ["Autonomy & check-in frequency", "High autonomy acts on best judgment and checks in only on major strategic turns, re-scoping, or hard blockers"],
  SWARM_ALLOW_SUGGESTIONS: ["Planner may suggest swarms", "Let the planner propose a swarm via Requests when stuck or at a fork (never auto-launches without your approval)"],
  SWARM_MAX_EXPLORERS: ["Max explorers per swarm", "2–6 isolated parallel explorers exploring distinct approaches inside a team"],
  SWARM_MAX_ROUNDS: ["Max swarm rounds", "1–4 exploration rounds before forced convergence on a winner or clean stop"],
  SWARM_EXPLORER_MODELS: ["Explorer models", "Round-robin across your installed frontier CLIs (recommended) or use Coder on every explorer"],
  CHECKPOINT_EVERY: ["Steps per checkpoint", "Steps per team between scheduled checkpoints"],
  TRIGGER_SINGLE_REVIEWER_CHANGES: ["Single-reviewer churn trigger", "Consecutive CHANGES from one reviewer before calling an early checkpoint"],
  PLANNER_COMPACT_CHECKPOINTS: ["Planner compaction (checkpoints)", "Compact at this interval after a reset where supported. Only full checkpoints count. 0 disables scheduled compaction."],
  PLANNER_RESET_CHECKPOINTS: ["Planner reset threshold (checkpoints)", "After this many full checkpoints, reset when all teams move on to new milestones. Reset by twice this count. 0 disables scheduled resets."],
  CODER_COMPACT_TURNS: ["Coder soft-compact (turns)", "Run /compact on coders after this many turns where supported (0 = off; Antigravity auto-compacts natively)"],
  CODER_RESET_TURNS: ["Coder reset threshold (turns)", "After this many turns, wait for a directive change or up to twice this count. If compaction is off, unavailable or failing, reset at this count. 0 disables scheduled resets."],
  REVIEWER_RESET_TURNS: ["Reviewer reset threshold (turns)", "After this many turns, keep reviewing fixes until the directive is accepted or the workstream changes. Reset by twice this count. 0 disables scheduled resets."],
  SLIDES_AFTER_CHECKPOINT: ["Update slides after checkpoints", "Run the reporter automatically after every checkpoint"],
  SLIDES_STORY: ["Plan slides from a story contract", "Keep a stable story contract (story.md) and headlines-only storyline before writing slide HTML"],
  SLIDES_COLD_READ: ["Cold-read slide review", "Have the slides reviewer answer newcomer and operator questions from the deck alone before checking accuracy against the record"],
  BRIEFING_AFTER_CHECKPOINT: ["Auto-refresh Project Brief after checkpoints", "Synthesize recent progress, sticking points, and next steps after each checkpoint"],
  BRIEFING_STATUS_MIN: ["Current status refresh interval (minutes)", "Update only Current status while the loop runs. Default 15 minutes. Set to 0 to turn off the timer."],
  PLAIN_AFTER_CHECKPOINT: ["Plain words in Milestones after checkpoints", "After each checkpoint, rewrite the parts of the record that changed in plain words, and have a second model check them"],
  PLAIN_COLD_READ: ["Cold-read Milestones review", "Have the Milestones reviewer answer newcomer questions from the plain text alone before checking accuracy against the record"],
  HEADLESS_REVIEWERS: ["Headless reviewers (beta)", "Run step/checkpoint reviews via codex exec / claude -p instead of herdr panes"],
  ISOLATE_LEAD_TEAM: ["Isolate Team 1 in worktree", "Keep your main checkout clean by giving Team 1 its own worktree too (new runs)"],
  CLEANUP_SUGGEST: ["Suggest code cleanups", "Ask in Requests whether to clean up the code when a milestone is done, or when the code has grown by half since the last cleanup"],
  CLEANUP_BASELINE_MAX_MIN: ["Refactor baseline time budget (min)", "Target max minutes for pre/post-refactor verification suites; asks you before launching slower runs (0 = unlimited)"],
  TEAM_LOCAL_REPLAN: ["Local replan for finished teams", "Replan a finished team immediately while another team is on a long wait/turn"],
  DEFER_ROUTINE_CHECKPOINT: ["Defer routine checkpoints on peer stalls (opt-in)", "Allow limited extra steps on assignments the planner marks independent while an original peer step is stalled. Shared or unclear dependencies require a full checkpoint."],
  WAKE_ON_WAIT_OBJECTION: ["Wake coder on WAITING review objections (opt-in)", "Ask the coder to investigate new blocking issues on a running job. Repeats from the same reviewer are grouped by issue text."],
  SHARE_INTO_TEAMS: ["Shared folders / globs", "Comma-separated top-level folders or globs linked into team worktrees (e.g. data, .venv*, models)"],
  TYPING_HOLD_SEC: ["Terminal typing hold (sec)", "Pause loop tasks for an agent this long after you type in its terminal"],
  TURN_NOTIFY_MIN: ["Long-turn alert (min)", "Warn when a single agent turn exceeds this many minutes"],
  DISK_WARN_FREE_GB: ["Low disk warning (GB)", "Warn in Command Center when free disk space drops below this (0 = off)"],
  DISK_PAUSE_FREE_GB: ["Auto-pause low disk (GB)", "Automatically pause the loop when free disk space drops below this (0 = off)"],
  DISK_SPIKE_GB: ["Checkpoint growth alert (GB)", "Warn when a single checkpoint grows the project by more than this (0 = off)"],
  LARGE_FILE_WARN_MB: ["Large git file alert (MB)", "Flag git-tracked files or commits larger than this in MB (0 = off)"],
  NOTIFY_MACOS: ["macOS notifications", "Show system notifications when agents need you"],
};
async function openSettings() {
  const dlg = $("#settings-dlg"), body = $("#settings-body"), busy = $("#settings-busy");
  busy.textContent = ""; body.innerHTML = `<div class="hint">Loading settings…</div>`;
  dlg.showModal();
  const [r, ph] = await Promise.all([
    get("/api/config" + (SEL && !SNAP ? "?repo=" + encodeURIComponent(SEL) : "")).catch(() => null),
    typeof ensureModels === "function" ? ensureModels(true).catch(() => null) : Promise.resolve(null),
    get("/api/phone").catch(() => null),
  ]).then(([c, , p]) => [c, p]);
  if (!r || !r.values) { body.innerHTML = `<div class="hint">Couldn't load settings.</div>`; return; }
  $("#settings-path").innerHTML = `Saved to <code>${esc(r.file)}</code>. When you change a loop agent's model, a running loop restarts that agent with it before its next task. No need to stop the loop.`;
  const choices = r.choices || {}, roleDefs = r.role_defaults || {};
  const roleRows = ROLE_MODEL_KEYS.filter(k => k in r.values).map(k => {
    const [lbl, help] = ROLE_MODEL_META[k] || [k, ""];
    const autoLbl = roleDefs[k] ? `Default (${roleDefs[k]})` : "Default";
    const picker = modelSelectHtml(k, r.values[k], {ariaLabel: `${lbl} model`, autoLabel: autoLbl, deferSave: true});
    return `<div class="set-row set-role-row"><span><strong>${esc(lbl)}</strong><span class="hint">${esc(help)}</span></span>${picker}</div>`;
  }).join("");
  const pf = r.preflight || {ok: true};
  const pfNote = !pf.ok && pf.message
    ? `<span class="err" style="display:block;font-size:12.5px;margin-top:4px">${esc(pf.message)}</span>`
    : (pf.fallback_note ? `<span class="hint" style="margin-top:2px">${esc(pf.fallback_note)}</span>` : "");
  const SWARM_KEYS = ["SWARM_ALLOW_SUGGESTIONS", "SWARM_MAX_EXPLORERS", "SWARM_MAX_ROUNDS", "SWARM_EXPLORER_MODELS"];
  const SWARM_SET = new Set(SWARM_KEYS);
  const renderRow = ([k, v]) => {
    const [lbl, help] = SETTING_META[k] || [k, ""];
    if (choices[k]) {
      const opts = choices[k].map(c => `<option value="${esc(c.value)}"${c.value === v ? " selected" : ""}${c.ok === false && c.value !== v ? " disabled" : ""}>${esc(c.label)}</option>`).join("");
      return `<label class="set-row"><span><strong>${esc(lbl)}</strong><span class="hint">${esc(help)}</span></span><select data-setk="${esc(k)}">${opts}</select></label>`;
    }
    if (typeof v === "boolean") {
      return `<label class="set-row set-bool"><input type="checkbox" data-setk="${esc(k)}"${v ? " checked" : ""}><span><strong>${esc(lbl)}</strong><span class="hint">${esc(help)}</span></span></label>`;
    }
    if (Array.isArray(v)) {
      return `<label class="set-row"><span><strong>${esc(lbl)}</strong><span class="hint">${esc(help)}</span></span><input type="text" data-setk="${esc(k)}" data-settype="list" value="${esc(v.join(", "))}"></label>`;
    }
    return `<label class="set-row"><span><strong>${esc(lbl)}</strong><span class="hint">${esc(help)}</span></span><input type="number" data-setk="${esc(k)}" data-settype="int" value="${esc(v)}"></label>`;
  };
  const swAuto = r.swarm_auto || {}, maxExp = Number(r.values.SWARM_MAX_EXPLORERS) || 3;
  const swarmModelRows = SWARM_MODEL_KEYS.filter(k => k in r.values).map(k => {
    const n = (/^SWARM_EXPLORER_(\d)_MODEL$/.exec(k) || [])[1];
    const lbl = n ? `Explorer ${n}` : "Synthesizer";
    const help = n ? "" : "Combines the two best explorers' work when the planner asks for it";
    const picker = modelSelectHtml(k, r.values[k], {ariaLabel: `${lbl} model`, autoLabel: swAuto[k] ? `Auto: ${swAuto[k]}` : "Auto", deferSave: true});
    return `<div class="set-row set-role-row"${n ? ` data-swslot="${n}"${Number(n) > maxExp ? " hidden" : ""}` : ""}><span><strong>${esc(lbl)}</strong>${help ? `<span class="hint">${esc(help)}</span>` : ""}</span>${picker}</div>`;
  }).join("");
  const swarmRows = SWARM_KEYS.filter(k => k in r.values).map(k => renderRow([k, r.values[k]])).join("")
    + (swarmModelRows ? `<div class="set-sub hint">Models for each explorer and the synthesizer. Auto follows “Explorer models” above and the loop agents' models. Changes apply from the next swarm round.</div>${swarmModelRows}` : "");
  const swarmSection = swarmRows
    ? `<div class="set-group-head"><h4>Swarm exploration</h4><span class="hint">Opt-in parallel exploration inside a team. Request one via Direct the Planner or approve a Planner suggestion.</span></div>${swarmRows}`
    : "";
  const roleSection = roleRows
    ? `<div class="set-group-head"><h4>Loop agent models</h4><span class="hint">Shared across all teams. Leave on Default to use each CLI's own default model.</span>${pfNote}</div>${roleRows}${swarmSection}<div class="set-group-head"><h4>Loop &amp; automation</h4></div>`
    : swarmSection;
  const otherRows = Object.entries(r.values).filter(([k]) => !MODEL_SETTING_KEYS.has(k) && !ROLE_MODEL_SET.has(k) && !SWARM_SET.has(k) && !SWARM_MODEL_KEYS.includes(k)).map(renderRow).join("");
  PHONE = ph;
  const net = r.network;
  const roles = {coder: "Coders", planner: "Planner", reviewer: "Bug and science reviewers", swarm: "Swarm explorers and synthesizers"};
  const networkRows = net ? `<div class="set-group-head">
    <h4>Network access · <span title="${esc(net.repo)}">${esc(net.repo.split("/").pop())}</span></h4>
    <span class="hint">Allow outbound connections for these roles across all teams. Saving a change restarts affected agents before their next task.</span>
    <span class="hint">Codex enforces this for workspace-write commands. Claude Code, Antigravity and custom sandboxes may still connect when off or block connections when on.</span>
  </div>` + Object.entries(roles).map(([key, label]) =>
    `<label class="set-row"><strong>${label}</strong>
      <input type="checkbox" role="switch" class="switch" aria-label="${label} network access"
        data-network-role="${key}" data-network-repo="${esc(net.repo)}"${net.enabled[key] ? " checked" : ""}>
    </label>`).join("") : "";
  body.innerHTML = `<div id="phone-set">${phoneHtml(ph)}</div>` + networkRows + roleSection + otherRows;
  if (ph && ph.state === "starting") phoneTimer = setTimeout(refreshPhone, 2000);
}

// ── Phone remote switch (sloop/phone.py), at the top of Settings. It acts at once rather than on Save, and the remote
// keeps running after the app closes, like a loop. ──
let PHONE = null, phoneTimer = null;
function phoneHtml(p, o = {}) {
  const list = (p && p.list) || "Sloop";
  const known = !!(p && p.state);
  const on = known && p.state === "on", starting = known && p.state === "starting", off = known && !on && !starting;
  const unsupported = known && p.supported === false ? "The phone remote works only on a Mac." : "";
  let msg = "", cls = "hint";
  if (!known) [msg, cls] = [(p && p.msg) || "Couldn't check the phone remote.", "err"];
  else if (o.busy) [msg, cls] = [o.busy, "hint phone-busy"];
  else if (o.msg) [msg, cls] = [o.msg, o.err ? "err" : "hint"];
  else if (off && p.error) [msg, cls] = [p.error, "err"];
  else if (starting) [msg, cls] = ["Starting. If macOS asks to let Sloop control Reminders, allow it.", "hint phone-busy"];
  else if (unsupported) msg = unsupported;
  const checked = o.busy ? o.busy === "Turning on…" : (on || starting);
  return `<div class="set-row phone-row"><span><strong>Phone remote</strong>`
    + `<span class="hint">Mac only. Questions, stuck agents and milestone proposals show up as reminders in the list “${esc(list)}” on an iPhone signed in to this Mac's iCloud account (with Reminders on in iCloud on both); tick one to answer, restart, or approve a milestone change. It stays on after you close Sloop, and keeps the Mac awake while it's on.</span>`
    + (msg ? `<span class="${cls}">${esc(msg)}</span>` : "") + `</span>`
    + `<input type="checkbox" role="switch" class="switch" data-phone-toggle aria-label="Phone remote"${checked ? " checked" : ""}${!known || o.busy || (off && unsupported) ? " disabled" : ""}></div>`;
}
function renderPhone(p, o) { const box = $("#phone-set"); if (box) box.innerHTML = phoneHtml(p, o); }
async function refreshPhone() {
  clearTimeout(phoneTimer);
  if (!$("#settings-dlg").open || !$("#phone-set")) return;
  const p = await get("/api/phone").catch(() => null);
  if (!$("#settings-dlg").open) return;
  if (p && p.state) PHONE = p;
  renderPhone(p);
  if (p && p.state === "starting") phoneTimer = setTimeout(refreshPhone, 2000);
}
document.addEventListener("change", async (e) => {
  const t = e.target.closest("[data-phone-toggle]");
  if (!t) return;
  const op = t.checked ? "start" : "stop";
  clearTimeout(phoneTimer);
  renderPhone(PHONE, {busy: op === "start" ? "Turning on…" : "Turning off…"});
  const r = await post("/api/phone", {op});
  if (r && r.state) PHONE = r;
  renderPhone(r && r.state ? r : PHONE, {msg: (r && r.msg) || "", err: !(r && r.ok)});
  if (r && r.ok && r.state === "on") toast("Phone remote on");
  else if (r && r.ok && r.state === "off") toast("Phone remote off");
  if (r && r.state === "starting") phoneTimer = setTimeout(refreshPhone, 2000);
});
$("#settings-btn")?.addEventListener("click", openSettings);
document.addEventListener("click", (e) => {
  if (e.target.closest("[data-open-settings]")) openSettings();
});
$("#settings-cancel")?.addEventListener("click", () => $("#settings-dlg").close());

// ── Storage Inspector modal (3-bucket breakdown, per-project soft budget, safe Sloop cleanups) ──
function fmtBytes(n) {
  n = Math.max(0, Number(n) || 0);
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(1) + " GB";
  if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(1) + " MB";
  if (n >= 1024) return Math.round(n / 1024) + " KB";
  return n + " B";
}
async function openStorageModal(refresh = false) {
  if (!SEL || SNAP) return;
  const dlg = $("#storage-dlg"), body = $("#storage-body"), busy = $("#storage-busy");
  if (!dlg || !body) return;
  busy.className = "busy"; busy.textContent = "";
  if (!dlg.open) { body.innerHTML = `<div class="hint">Scanning project storage…</div>`; dlg.showModal(); }
  else busy.textContent = "Refreshing…";
  const r = await get(`/api/storage?repo=${encodeURIComponent(SEL)}${refresh ? "&refresh=1" : ""}`).catch(() => null);
  busy.textContent = "";
  if (!r || !r.ok) { body.innerHTML = `<div class="err">Couldn't scan storage${r && r.msg ? ": " + esc(r.msg) : "."}</div>`; return; }
  renderStorageModal(r);
}
function renderStorageModal(d) {
  const body = $("#storage-body"); if (!body) return;
  const v = d.volume || {}, b = d.buckets || {}, tot = Math.max(1, b.total_bytes || 0);
  const pct = (x) => Math.max(x > 0 ? 2 : 0, Math.round((100 * (x || 0)) / tot));
  const alertsHtml = (d.alerts || []).length ? `<div class="st-alerts">${d.alerts.map(a =>
    `<div class="st-alert ${a.level === "bad" ? "bad" : "warn"}"><strong>${esc(a.title)}</strong><span>${esc(a.detail)}</span></div>`
  ).join("")}</div>` : "";
  const isRun = !!(ST && ST.running);
  const topHtml = (d.top_entries || []).length ? `<div class="st-list">${d.top_entries.map(e => {
    const rev = e.reveal || e.path;
    return `<div class="st-row"><code class="st-path">${esc(e.path)}</code><span class="st-sz">${esc(fmtBytes(e.bytes))}</span>
      <span class="st-acts">
        <button type="button" class="quiet" data-st-reveal="${esc(rev)}">Show in Finder</button>
        ${isRun ? `<button type="button" class="quiet" data-st-ask-clean="${esc(rev)}" data-st-sz="${esc(fmtBytes(e.bytes))}">Ask Planner</button>` : ""}
      </span></div>`;
  }).join("")}</div>` : `<div class="hint">No files measured yet.</div>`;
  stData = d;
  const cleanHtml = (d.cleanables || []).map(c => {
    const active = c.items ? c.items.length > (c.keep_min || 0) : (c.count > 0 || c.bytes > 0);
    const on = active && !c.danger && !c.opt_in && (c.items ? stFrees(c, c.keep) > 0 : true);
    const keepHtml = c.items ? `<span class="st-keep">Keep the newest <input type="number" min="${c.keep_min || 0}" max="999" value="${esc(c.keep)}" data-st-keep="${esc(c.action)}"${active ? "" : " disabled"}> ${esc(c.keep_noun || "")}</span>` : "";
    return `<label class="st-row st-opt${c.danger ? " danger" : ""}"><input type="checkbox" data-st-opt="${esc(c.action)}"${on ? " checked" : ""}${active ? "" : " disabled"}>
      <span class="st-cl-main"><strong>${esc(c.label)}</strong><span class="hint">${esc(c.detail)}</span>${keepHtml}</span>
      <span class="st-sz" data-st-szof="${esc(c.action)}"></span></label>`;
  }).join("");
  const sbd = b.sloop_breakdown || {};
  const sBits = [
    sbd.teams ? `teams ${fmtBytes(sbd.teams)}` : "",
    sbd.archive ? `archives ${fmtBytes(sbd.archive)}` : "",
    sbd.slides ? `slides ${fmtBytes(sbd.slides)}` : "",
    sbd.viz ? `DataViz ${fmtBytes(sbd.viz)}` : "",
    sbd.chat ? `Advisor ${fmtBytes(sbd.chat)}` : "",
    sbd.logs || sbd.runs_log ? `logs ${fmtBytes((sbd.logs || 0) + (sbd.runs_log || 0))}` : "",
  ].filter(Boolean).join(" · ");
  body.innerHTML = `${alertsHtml}
    <div class="st-summary">
      <div class="st-kpis">
        <div class="st-kpi"><span class="hint">Project total</span><strong>${esc(fmtBytes(b.total_bytes))}</strong></div>
        <div class="st-kpi"><span class="hint">Volume free</span><strong class="${v.critical ? "err" : v.warn ? "warn-txt" : ""}">${esc(fmtBytes(v.free_bytes))}</strong><span class="hint">${v.free_pct != null ? `${v.free_pct}% of ${fmtBytes(v.total_bytes)}` : ""}</span></div>
      </div>
      <div class="st-bar" aria-label="Storage breakdown">
        <span class="st-seg st-seg-proj" style="width:${pct(b.project_bytes)}%" title="Project files: ${esc(fmtBytes(b.project_bytes))}"></span>
        <span class="st-seg st-seg-git" style="width:${pct(b.git_bytes)}%" title=".git history: ${esc(fmtBytes(b.git_bytes))}"></span>
        <span class="st-seg st-seg-sloop" style="width:${pct(b.sloop_total_bytes)}%" title="Sloop overhead: ${esc(fmtBytes(b.sloop_total_bytes))}"></span>
      </div>
      <div class="st-legend">
        <span><i class="st-dot st-seg-proj"></i>Project files: <strong>${esc(fmtBytes(b.project_bytes))}</strong></span>
        <span><i class="st-dot st-seg-git"></i>.git: <strong>${esc(fmtBytes(b.git_bytes))}</strong></span>
        <span><i class="st-dot st-seg-sloop"></i>Sloop overhead: <strong>${esc(fmtBytes(b.sloop_total_bytes))}</strong></span>
      </div>
      ${sBits ? `<div class="hint st-sbd">Sloop breakdown: ${esc(sBits)}</div>` : ""}
      ${d.truncated ? `<div class="hint">Note: very large folder tree — scan capped for speed.</div>` : ""}
    </div>
    <div class="st-sec"><h4>Free up space <span class="hint">(Sloop's own files: never your project's files or experiment outputs)</span></h4><div class="st-list">${cleanHtml}</div>
      <div class="row end st-go"><span class="hint" id="st-clean-sum"></span><button type="button" class="primary" id="st-clean-go">Delete selected</button></div></div>
    <div class="st-sec"><h4>Largest items in this project</h4>${topHtml}</div>
    <div class="st-budget">
      <label for="st-budget-in"><strong>Soft disk budget for this project</strong> <span class="hint">(GB; 0 = adaptive spike alerts only)</span></label>
      <div class="row"><input type="number" id="st-budget-in" min="0" max="100000" step="any" value="${esc(d.budget_gb || 0)}" style="width:100px">
        <button type="button" id="st-budget-save">Save budget</button></div>
    </div>`;
  stUpdate();
}
// What the storage dialog's choices would free. Archives and slide versions price any "keep the newest N" from their sizes
// (oldest first); a kept archive that isn't compressed yet is compressed, which frees about half of it.
let stData = null;
function stFrees(c, keep) {
  if (!c.items) return c.bytes || 0;
  const n = Math.max(0, c.items.length - Math.max(c.keep_min || 0, keep));
  return c.items.slice(0, n).reduce((a, it) => a + (it.bytes || 0), 0) + c.items.slice(n).reduce((a, it) => a + (it.compress || 0), 0);
}
function stKeep(action) {
  const c = ((stData && stData.cleanables) || []).find(x => x.action === action) || {}, el = $(`[data-st-keep="${action}"]`);
  return el ? Math.max(c.keep_min || 0, parseInt(el.value, 10) || 0) : null;
}
function stUpdate() {
  let tot = 0, n = 0;
  for (const c of (stData && stData.cleanables) || []) {
    const cb = $(`[data-st-opt="${c.action}"]`), cell = $(`[data-st-szof="${c.action}"]`);
    if (!cb || !cell) continue;
    const b = stFrees(c, stKeep(c.action));
    cell.textContent = b > 0 ? fmtBytes(b) : c.action === "git_gc" ? (c.count ? "compacts" : "nothing") : "nothing";
    if (cb.checked) { tot += b; n++; }
  }
  const sum = $("#st-clean-sum"), go = $("#st-clean-go");
  if (sum) sum.textContent = n ? `${n} selected · frees about ${fmtBytes(tot)}` : "Nothing selected";
  if (go) go.disabled = !n;
}
document.addEventListener("input", (e) => { if (e.target.closest && e.target.closest("#storage-body [data-st-opt], #storage-body [data-st-keep]")) stUpdate(); });
document.addEventListener("change", (e) => { if (e.target.closest && e.target.closest("#storage-body [data-st-opt]")) stUpdate(); });
$("#storage-refresh")?.addEventListener("click", () => openStorageModal(true));
$("#storage-close")?.addEventListener("click", () => $("#storage-dlg").close());
document.addEventListener("click", async (e) => {
  const b = e.target.closest("[data-open-storage],#st-clean-go,[data-st-reveal],[data-st-ask-clean],#st-budget-save");
  if (!b) return;
  if (b.dataset.openStorage) { openStorageModal(false); return; }
  if (b.id === "st-budget-save") {
    const val = parseFloat(($("#st-budget-in") || {}).value || "0") || 0;
    const busy = $("#storage-busy"); busy.className = "busy"; busy.textContent = "Saving…";
    const r = await post("/api/storage", {repo: SEL, op: "set_budget", budget_gb: val});
    if (r.ok && r.storage) { renderStorageModal(r.storage); busy.textContent = ""; toast("Project disk budget saved"); refreshProject(); }
    else { busy.className = "busy err"; busy.textContent = r.msg || "Couldn't save budget."; }
    return;
  }
  if (b.dataset.stReveal) {
    await post("/api/storage", {repo: SEL, op: "reveal", path: b.dataset.stReveal});
    return;
  }
  if (b.dataset.stAskClean) {
    const pth = b.dataset.stAskClean, sz = b.dataset.stSz || "";
    $("#storage-dlg").close();
    setView("overview");
    const msg = $("#msg");
    if (msg) {
      msg.value = `Please review ${pth} (${sz}) and clean up unnecessary intermediate checkpoints, caches, or temporary files to save disk space, while keeping final results and metrics intact.`;
      msg.focus();
      toast("Drafted cleanup message for the Planner — press Send when ready");
    }
    return;
  }
  if (b.id === "st-clean-go") {
    const kinds = new Map(((stData && stData.cleanables) || []).map(c => [c.action, c]));
    const picks = [...document.querySelectorAll("#storage-body [data-st-opt]:checked")].map(cb => {
      const k = stKeep(cb.dataset.stOpt);
      return k == null ? {action: cb.dataset.stOpt} : {action: cb.dataset.stOpt, keep: k};
    });
    if (!picks.length) return;
    const items = picks.map(p => `<li>${esc((kinds.get(p.action) || {}).label || p.action)}${p.keep != null ? `, keeping the newest ${p.keep}` : ""}</li>`).join("");
    const forced = picks.some(p => (kinds.get(p.action) || {}).danger)
      ? "<p><strong>Retired checkouts with files of their own:</strong> their step reports are archived first, but anything else only in those folders is deleted.</p>" : "";
    if (!await ask({title: "Delete these for good?", body: `<ul>${items}</ul>${forced}<p>This can't be undone. Your project's own files and experiment outputs aren't touched.</p>`,
      ok: "Delete", danger: true})) return;
    b.disabled = true;
    const busy = $("#storage-busy"); busy.className = "busy"; busy.textContent = "Deleting…";
    const r = await post("/api/storage", {repo: SEL, op: "clean_many", picks});
    if (r.ok && r.storage) {
      renderStorageModal(r.storage);
      const errs = r.errors || [];
      busy.className = errs.length ? "busy err" : "busy"; busy.textContent = errs.join(" ");
      if (r.freed_bytes || !errs.length) toast(r.freed_bytes ? `Freed ${fmtBytes(r.freed_bytes)}` : "Done");
      refreshProject(); if (typeof loadCodeStats === "function") loadCodeStats(true);
    }
    else { b.disabled = false; busy.className = "busy err"; busy.textContent = r.msg || "Couldn't delete them."; }
  }
});
$("#settings-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const values = {}, busy = $("#settings-busy");
  for (const el of $("#settings-body").querySelectorAll(".mpick[data-mpick-key][data-defer-save='1']")) {
    values[el.dataset.mpickKey] = el.dataset.mpickVal || "";
  }
  for (const el of $("#settings-body").querySelectorAll("[data-setk]")) {
    const k = el.dataset.setk;
    if (el.type === "checkbox") values[k] = el.checked;
    else if (el.dataset.settype === "int") values[k] = parseInt(el.value, 10);
    else values[k] = el.value;
  }
  busy.className = "busy"; busy.textContent = "Saving…";
  const payload = {values};
  for (const net of $("#settings-body").querySelectorAll("[data-network-role]")) {
    if (net.checked === net.defaultChecked) continue;
    payload.repo = net.dataset.networkRepo;
    values.NETWORK_ACCESS ||= {};
    values.NETWORK_ACCESS[net.dataset.networkRole] = net.checked;
  }
  const r = await post("/api/config", payload);
  if (r.ok) {
    if (typeof modelSaveSeq !== "undefined") modelSaveSeq++;
    if (MODEL_CAT && MODEL_CAT.values) {
      for (const k of ROLE_MODEL_KEYS) if (k in values) MODEL_CAT.values[k] = values[k];
    }
    $("#settings-dlg").close(); toast("Settings saved");
    refreshProject();
    if (VIEW === "overview") loadBriefing(true);
    if (VIEW === "explorer") loadExplorer(true);
    if (VIEW === "viz" && typeof loadViz === "function") loadViz(true);
    if (chOpen) loadChat();
    if (typeof RE !== "undefined" && RE) loadRecordChat();
  }
  else { busy.className = "busy err"; busy.textContent = r.msg || "Couldn't save."; }
});

// ── Export snapshot: a read-only copy of the project in one file, to send (the snapshot section of herdr_app.py) ──
async function exportSnapshot() {
  const repo = SEL, btn = $("#snapshot-btn");
  if (!repo || btn.disabled) return;
  btn.disabled = true; toast("Building the snapshot…");
  let r = null;
  try { r = await get("/api/snapshot?repo=" + encodeURIComponent(repo)); } catch (e) {} finally { btn.disabled = false; }
  if (!r || !r.ok) return tell("Couldn't build the snapshot", `<p>${esc((r && r.msg) || "Something went wrong while building it.")}</p>`);
  const n = (x, one, many) => `${x} ${x === 1 ? one : many}`;
  const rec = [r.capabilities && n(r.capabilities, "capability", "capabilities"), r.milestones && n(r.milestones, "milestone", "milestones"),
               r.findings && n(r.findings, "finding", "findings"), r.claims && n(r.claims, "claim", "claims"),
               r.experiments && n(r.experiments, "experiment", "experiments")].filter(Boolean);
  const has = [
    (r.brief || r.feed) && [r.brief && "The Project Brief", r.feed && `the Research Feed (${n(r.feed, "entry", "entries")})`].filter(Boolean).join(" and "),
    rec.length && `The scientific objective, ${rec.length > 1 ? rec.slice(0, -1).join(", ") + " and " + rec[rec.length - 1] : rec[0]}, with their evidence`,
    r.slides && `The slides (${n(r.slides, "slide", "slides")}${r.versions > 1 ? `, and all ${r.versions} versions` : ""})`,
    r.charts && n(r.charts, "DataViz chart", "DataViz charts"),
    (r.files || r.images) && [r.files && `Previews of ${n(r.files, "file", "files")} the record points to`, r.images && n(r.images, "image", "images")].filter(Boolean).join(", and "),
    r.commits && `The message and list of changed files of ${n(r.commits, "commit", "commits")}, not the code changes`,
  ].filter(Boolean);
  const mb = r.size >= 1e6 ? (r.size / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(r.size / 1e3)) + " KB";
  const ok = await ask({title: `Export a snapshot of ${r.name}?`, wide: true, ok: "Save to Downloads", body: `
    <p>It's one file (${mb}) that opens in any recent web browser, with nothing to install. Whoever opens it can look around but can't change or run anything.</p>
    <p><strong>It includes</strong></p><ul>${has.map(x => `<li>${x}</li>`).join("")}</ul>
    <p><strong>It leaves out</strong> the agents and their terminals, the Advisor and its conversations, the File Explorer and source code${r.code ? ` (including ${n(r.code, "file", "files")} the record points to)` : ""}, search, and this computer's file paths.</p>
    ${r.images_left ? `<p>${n(r.images_left, "image was", "images were")} left out because the images together would be too big.</p>` : ""}
    ${r.size > 20e6 ? `<p>That's bigger than many email services accept (often 20 to 25 MB), so you may need to share it another way.</p>` : ""}
    <p class="hint">Anyone who gets the file can read all of this and pass it on. Once it's sent, you can't take it back.</p>`});
  if (!ok) return;
  const s = await post("/api/snapshot", {repo, op: "save"});
  if (!s.ok) return tell("Couldn't save the snapshot", `<p>${esc(s.msg || "Something went wrong while saving it.")}</p>`);
  const mac = navigator.platform.startsWith("Mac");
  if (await ask({title: "Snapshot saved", ok: mac ? "Show in Finder" : "Open the folder", cancel: "Close",
                 body: `<p>It's in your ${s.folder === "Downloads" ? "Downloads" : "home"} folder as <code>${esc(s.name)}</code>. Attach it to an email, or share it however you like.</p>`}))
    post("/api/snapshot", {repo, op: "reveal"});
}
$("#snapshot-btn").onclick = exportSnapshot;

async function closeProject(path) {   // off the list and onto Recently closed; a live run stops first
  const p = (OV.projects || []).find(x => x.path === path) || {name: path};
  if (p.running && !await ask({title: `Stop the run and close ${p.name}?`, ok: "Stop and close",
      body: "<p>The agents finish what they're doing, then the run stops. They stay up in herdr, and nothing in the folder changes. The project moves to <strong>Recently closed</strong> at the bottom of the list, where one click opens it again, ready to resume.</p>"})) return;
  const r = await post("/api/projects/remove", {path});
  if (!r.ok) return tell("Couldn't close it", `<p>${esc(r.msg)}</p>`);
  if (SEL === path) { SEL = null; inviteRepo = null; }
  refreshAll();
}
async function addProject() {
  let path = null;
  if (inWindow()) path = await window.pywebview.api.pick_folder();
  else { const r = await post("/api/pick-folder", {}); path = r.path; if (!path && !r.supported) path = (await ask({title: "Add a project", body: "<p>The full path of the project folder:</p>", input: "", ok: "Add"})) || null; }
  if (!path) return;
  const r = await post("/api/projects/add", {path: path.trim()});
  if (!r.ok) return tell("Couldn't add it", `<p>${esc(r.msg)}</p>`);
  await refreshAll();
  selectProject(r.path);
}
$("#addp").onclick = addProject; $("#addp2").onclick = addProject;

// ── SSE live change stream (with graceful polling fallback) ──
let sseSrc = null, sseRepo = null, ssePrev = {}, sseOpened = false;
window.SSE_OK = false;
function connectEvents(repo) {
  if (SNAP) { window.SSE_OK = true; return; }   // nothing changes in a snapshot, so nothing polls either
  if (sseRepo === repo && sseSrc && sseSrc.readyState !== 2) return;
  if (sseSrc) { try { sseSrc.close(); } catch (e) {} sseSrc = null; }
  window.SSE_OK = false; sseRepo = repo; ssePrev = {}; sseOpened = false;
  if (!repo || typeof EventSource === "undefined") return;
  const es = new EventSource(withT("/api/events?repo=" + encodeURIComponent(repo)));
  sseSrc = es;
  es.onopen = () => {
    window.SSE_OK = true;
    if (sseOpened && SEL === repo) refreshProject();
    sseOpened = true;
  };
  es.addEventListener("tick", (ev) => {
    window.SSE_OK = true;
    let fp; try { fp = JSON.parse(ev.data); } catch (e) { return; }
    const first = !Object.keys(ssePrev).length;
    if (!first) {
      if (fp.state !== ssePrev.state) { refreshProject(); refreshAll(); }
      if (fp.feed !== ssePrev.feed && VIEW === "overview") { loadFeed(); loadBriefing(); }
      if (fp.briefing !== ssePrev.briefing && VIEW === "overview") loadBriefing();
      if (fp.glossary !== ssePrev.glossary) ensureGlossary(SEL, true);
      if (fp.plain !== ssePrev.plain && VIEW === "explorer") loadExplorer();
      if (fp.record !== ssePrev.record) { glossRepo = null; ensureGlossary(SEL, true); if (VIEW === "explorer") loadExplorer(); if (VIEW === "overview") loadBriefing(); }
      if (fp.slides !== ssePrev.slides && VIEW === "slides") { loadSlides(); refreshProject(); }
      if (fp.viz !== ssePrev.viz && VIEW === "viz" && typeof loadViz === "function") loadViz(false);
      if ((fp.record !== ssePrev.record || fp.feed !== ssePrev.feed) && VIEW === "code" && typeof loadCodeTree === "function") loadCodeTree(true);
      if (fp.chat !== ssePrev.chat && chOpen) loadChat();
      if (fp.storage !== ssePrev.storage && VIEW === "overview") refreshProject();
    }
    ssePrev = fp;
  });
  es.onerror = () => { window.SSE_OK = false; };
}

// ── views and refresh ──
const msgDrafts = new Map();
function setView(v, {save = true} = {}) {
  if (!VALID_VIEWS.has(v)) v = "overview";
  if (SNAP && !SNAP.tabs.includes(v)) v = "overview";
  VIEW = v;
  if (save && SEL) store.set("view:" + SEL, v);
  for (const x of ["overview", "explorer", "slides", "viz", "code", "agents"]) { $("#tab-" + x).setAttribute("aria-selected", v === x); $("#v-" + x).hidden = v !== x; }
  if (!SEL) { showTerm(null); return; }
  if (v === "explorer") loadExplorer(true);
  if (v === "slides") loadSlides(true);
  if (v === "viz" && typeof loadViz === "function") loadViz(true);
  if (v === "code" && typeof loadCodeTree === "function") loadCodeTree(false);
  if (v === "overview") { loadFeed(true); loadBriefing(); }
  if (v === "agents" && ST) renderAgents(); else showTerm(null);
}
$("#tab-overview").onclick = () => setView("overview");
$("#tab-agents").onclick = () => setView("agents");
$("#tab-explorer").onclick = () => setView("explorer");
$("#tab-slides").onclick = () => setView("slides");
$("#tab-viz").onclick = () => setView("viz");
$("#tab-code").onclick = () => setView("code");
function selectProject(p) {
  if (p === SEL) return;
  if (SEL) {
    if (typeof stashChatForProject === "function") stashChatForProject(SEL);
    const oldMsg = $("#msg"); if (oldMsg) msgDrafts.set(SEL, oldMsg.value || "");
  }
  SEL = p; store.set("sel", p); ST = null; startSig = ""; firstLoad = true; seenQ = new Set(); lastCleanupActive = false; lastCleanupEnded = 0; $("#reqs").innerHTML = ""; $("#requests").hidden = true; $("#convo").innerHTML = ""; delete $("#convo").dataset.sig;
  const newMsg = $("#msg"); if (newMsg) newMsg.value = msgDrafts.get(p) || "";
  $("#start").innerHTML = ""; $("#start").hidden = true; $("#dash").hidden = true; setHtml($("#banners"), "");
  const hb = $("#health-bar"); if (hb) { hb.hidden = true; hb.innerHTML = ""; delete hb.dataset.sig; }
  $("#state").textContent = ""; $("#sub").textContent = ""; $("#pname").textContent = p.split("/").pop();
  showTerm(null); resetExplorer(); resetFeed(); resetBriefing(); resetSlides(); if (typeof resetViz === "function") resetViz(); if (typeof resetCode === "function") resetCode(); resetChat();
  if (typeof reSync === "function") reSync();
  glossRepo = null; glossFullRepo = null; GLOSSARY = []; GLOSS_MAP = new Map(); GLOSS_RE = null; ensureGlossary(p, true); connectEvents(p);
  if (typeof syncChatForProject === "function") syncChatForProject(p);
  setView(savedView(p), {save: false});
  renderSidebar(); refreshProject();
}
let lastCleanupActive = false, lastCleanupEnded = 0;
function renderProject() {
  if (!ST) return;
  renderHeader();
  if (chOpen && CH) renderChat();
  const clNow = ST.running ? ST.state.cleanup?.now : null;
  const clEnded = ST.running ? Number(ST.state.cleanup?.last?.ended || 0) : 0;
  const clFinished = (lastCleanupActive && !clNow) || (lastCleanupEnded > 0 && clEnded > lastCleanupEnded);
  lastCleanupActive = !!clNow;
  if (clEnded > 0) lastCleanupEnded = clEnded;
  const banners = [];
  if (ST.running && ST.state.starting) banners.push(`<div class="banner wait">Starting the agents in herdr. This takes a minute the first time.</div>`);
  if (clNow) {
    banners.push(clNow.mode === "refactor" ? refactorBanner(ST.state) : cleanupBanner(ST.state));
  }
  setHtml($("#banners"), banners.join(""));
  $("#dash").hidden = !ST.running; $("#start").hidden = ST.running || !!SNAP;   // a snapshot shows the brief and the feed
  if (ST.running) { startSig = ""; renderDash(ST.state); } else { $("#requests").hidden = true; $("#reqs").innerHTML = ""; if (!SNAP) renderStart(ST.setup); }
  historyInvitation();
  if (VIEW === "agents") renderAgents();
  if (VIEW === "explorer" && xpRepo !== SEL) loadExplorer(true);
  if (VIEW === "slides") { if (slRepo !== SEL) loadSlides(true); else if (SL) renderSlides(); }
  if (VIEW === "viz" && typeof vzRepo !== "undefined" && vzRepo !== SEL) loadViz(true);
  if (clFinished && typeof invalidateCodeCache === "function") {
    invalidateCodeCache(VIEW === "code");
  } else if (VIEW === "code" && typeof cdRepo !== "undefined" && cdRepo !== SEL) loadCodeTree(true);
  else if (VIEW === "code" && typeof renderCodeTop === "function") renderCodeTop();
  if (VIEW === "overview" && fdRepo !== SEL) { loadFeed(true); loadBriefing(true); }
}
let refreshing = false, refreshAgain = false;
async function refreshProject() {
  if (!SEL) return;
  if (refreshing) { refreshAgain = true; return; }
  refreshing = true;
  try {
    do {
      refreshAgain = false;
      const want = SEL, r = await get("/api/state?repo=" + encodeURIComponent(want));
      if (want === SEL && r && (r.state || r.setup)) { ST = r; renderProject(); }
    } while (refreshAgain && SEL);
  } catch (e) { } finally { refreshing = false; }
}
async function refreshAll() {
  try { OV = await get("/api/overview"); } catch (e) { return; }
  const prev = SEL;
  if (SEL && !OV.projects.some(p => p.path === SEL)) SEL = null;
  if (!SEL && OV.projects.length) SEL = OV.projects[0].path;
  store.set("sel", SEL);
  renderSidebar();
  $("#empty").hidden = !!SEL; $("#project").hidden = !SEL; $("#project").style.display = SEL ? "flex" : "none";
  if (SEL && prev !== SEL) {
    if (typeof resetChat === "function") resetChat();
    if (typeof syncChatForProject === "function") syncChatForProject(SEL);
    setView(savedView(SEL), {save: false});
  }
  if (SEL) { ensureGlossary(SEL); connectEvents(SEL); await refreshProject(); }
}
const PRINT = new URLSearchParams(location.search);
if (SNAP && typeof DecompressionStream === "undefined") {   // the snapshot's data is gzip'd (web/snapshot.js)
  document.body.classList.add("snap"); $("#pname").textContent = SNAP.name;
  $("#project").hidden = false; $("#project").style.display = "flex"; $(".tabs").hidden = true;
  $(".pbody").innerHTML = `<div class="empty-state"><h2>This browser can't open the snapshot</h2>
    <p class="prose">Open the file in a recent version of Chrome, Safari, Edge or Firefox.</p></div>`;
} else if (SNAP) {
  document.body.classList.add("snap");
  for (const x of ["explorer", "slides", "viz"]) $("#tab-" + x).hidden = !SNAP.tabs.includes(x);
  setView(VIEW, {save: false}); setChatOpen(false, {save: false, focus: false}); refreshAll();
} else if (PRINT.get("print") === "slides") printDeck(PRINT.get("repo") || "");
else {
  ensureModels();
  setView(VIEW, {save: false}); setChatOpen(chOpen, {save: false, focus: false}); refreshAll();
  setInterval(() => { if (!window.SSE_OK) refreshAll(); }, 3000);
  setInterval(() => { if (!window.SSE_OK) refreshProject(); }, 2000);
  setInterval(() => { if (ST?.running && ST.state?.cleanup?.now) refreshProject(); }, 4000);   // keep active cleanup/refactor progress & completion live
  setInterval(refreshAll, 12000);   // light background heartbeat for sidebar multi-project badges
  let lastWake = 0;
  const onWake = () => {
    const now = Date.now();
    if (!SEL || now - lastWake < 1500) return;
    lastWake = now;
    if (!sseSrc || sseSrc.readyState === 2) connectEvents(SEL);
    refreshProject();
  };
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") onWake(); });
  window.addEventListener("focus", onWake);
}
