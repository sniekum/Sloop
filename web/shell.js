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
  return [p.ready ? "Ready to start" : "No run yet", ""];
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
let disconnectedRepo = null;
function headerState(snapshot = ST, disconnected = disconnectedRepo === SEL && !!SEL) {
  if (disconnected) return ["Reconnecting…", "paused"];
  if (snapshot.running) {
    const s = snapshot.state;
    if (s.starting) return ["Starting", "starting"];
    if (s.stopping) return ["Stopping", "stopping"];
    const c = s.cleanup?.now;
    if (s.paused && c?.mode === "refactor" && c.error) return ["Refactor paused", "failed"];
    if (s.waiting_checkin) return ["Ready for your next task", "paused"];
    if (s.paused) return ["Paused", "paused"];
    if ((s.review_errors || []).length) return ["Review outage", "failed"];
    if (s.pending?.length || s.requests?.length || s.blocked?.length) return ["Waiting for you", "you"];
    if (s.phase === "done") return ["Done", "running"];
    if (c?.mode === "refactor") {
      if (c.error || s.teams?.some(t => t.error)) return ["Refactor blocked", "failed"];
      if (c.stage === "complete") return ["Wrapping up refactor", "running"];
      if (c.stage === "inspect" || refactorWait(s)?.baseline) return ["Pre-refactor baselines running", "running"];
      return [c.stage === "drain" ? "Preparing to refactor" : "Code refactoring", "running"];
    }
    const teams = s.teams || [], blocked = teams.filter(t => t.error).length;
    if (blocked) return [blocked === teams.length ? "Blocked" : "Running · " + blocked + " blocked", "failed"];
    if (s.checkpoint) {
      const stage = s.checkpoint.stage;
      const work = stage === "plan_critique" ? (s.checkpoint.revising ? " · Revising plan" : " · Reviewing plan")
        : stage === "finalize_plan" ? " · Finalizing plan" : "";
      return [`Checkpoint c${String(s.checkpoint.id).padStart(2, "0")}${work}`, "checkpoint"];
    }
    if (teams.length && teams.every(t => t.phase === "wait" && t.wait)) return ["Waiting for jobs to finish", "paused"];
    return ["Running", "running"];
  }
  const u = snapshot.setup;
  if (u.old_loop) return ["Running (older version)", "paused"];
  if (u.starting) return ["Starting", "starting"];
  if (u.failed) return ["Couldn't start", "failed"];
  if (u.run && u.run.phase === "done") return ["Done", "stopped"];
  if (u.run) return ["Stopped", "stopped"];
  return [u.record ? "Ready to start" : "No run yet", "stopped"];
}
function setRecordLayout(hideMilestones) {
  const filter = $("#f-ms");
  if (filter) {
    filter.hidden = !!hideMilestones;
    if (hideMilestones) filter.value = "";
  }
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
  const state = $("#state");
  state.className = "state " + c;
  const actionable = ST.running && (c === "you" || (c === "failed" &&
    (ST.state.review_errors?.length || ST.state.teams?.some(t => t.error))));
  if (actionable) {
    if (!state.firstElementChild) {
      const jump = document.createElement("button");
      jump.className = "link";
      jump.title = "Go to Requests";
      jump.onclick = () => {
        if (VIEW !== "overview") setView("overview");
        $("#requests").scrollIntoView({block:"start"});
      };
      state.replaceChildren(jump);
    }
    state.firstElementChild.textContent = t;
  } else state.textContent = t;
  // the run's controls stay in place, greyed out when they can't act; Resume continues a paused or stopped run, or
  // a team an error stopped
  const s = ST.running ? ST.state : null, u = ST.setup || {};
  $("#sub").textContent = disconnectedRepo === SEL ? "Showing the last update" : s && s.starting ? "Setting up agents…" : "";
  const noAsk = $("#no-ask"), mode = (s || u).no_ask;
  setRecordLayout(!(s ? s.record?.milestones?.length : u.record_summary?.total));
  if (!noAsk.dataset.saving) noAsk.checked = !!mode;
  noAsk.disabled = !!noAsk.dataset.saving || u.old_loop || (!s && (!u.exists || u.starting)) || typeof mode !== "boolean";
  noAsk.parentElement.title = s && mode == null ? "Stop and resume the loop to use No-ask." :
    "All teams decide within existing permissions, including open questions. Stays on for this project until switched off.";
  const rt = $("#run-toggle");
  const canResumeLive = !!(s && (s.paused || (s.teams || []).some(t => t.error)));
  const canResumeStopped = !!(!s && u.run && u.run.phase !== "done" && !u.starting && !u.old_loop);
  if (s && canResumeLive) {
    rt.textContent = "Resume"; rt.dataset.mode = "resume"; rt.className = "primary"; rt.disabled = !!s.stopping;
    rt.title = "Continue the paused run.";
  } else if (s) {
    rt.textContent = "Pause"; rt.dataset.mode = "pause"; rt.className = ""; rt.disabled = !!s.stopping;
    rt.title = "Hold new steps and checkpoints after active turns finish. Keep steering the planner and resume instantly.";
  } else if (u.record && !u.run && u.exists && !u.old_loop) {
    rt.textContent = "Start"; rt.dataset.mode = "start"; rt.className = "primary";
    rt.disabled = u.starting || launchingProjects.has(SEL) || !u.herdr.found || u.preflight?.ok === false;
    rt.title = rt.disabled ? "Check Command Center for startup details." : "Start the first run with the settings in Command Center.";
  } else if (canResumeStopped) {
    rt.textContent = "Resume"; rt.dataset.mode = "start-resume"; rt.className = "primary"; rt.disabled = false;
    rt.title = "Restart the loop coordinator and reconnect to this run.";
  } else {
    rt.textContent = u.run ? "Resume" : "Pause"; rt.dataset.mode = ""; rt.className = ""; rt.disabled = true;
    rt.title = "";
  }
  const taskPause = $("#pause-each-task");
  taskPause.parentElement.hidden = typeof s?.checkin !== "boolean";
  if (!taskPause.disabled) taskPause.checked = !!s?.checkin;
  const sched = $("#schedmenu");
  sched.classList.toggle("off", !s || !!s.stopping);
  sched.querySelector("summary").setAttribute("aria-disabled", String(!s || !!s.stopping));
  if (!s || s.stopping) sched.open = false;
  const stopBtn = $("#stop");
  if (s && s.stopping) {
    stopBtn.textContent = "Stop now"; stopBtn.className = "danger"; stopBtn.disabled = false;
    stopBtn.title = "Exit the coordinator immediately without waiting for active turns to finish.";
  } else {
    stopBtn.textContent = "Stop run"; stopBtn.className = ""; stopBtn.disabled = !s;
    stopBtn.title = "Exit the loop coordinator after active turns finish. Agents stay alive in herdr; resume any time.";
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
      if (j.done) { refreshProject(); if (inStoryProgress()) refreshTimeline(); else if (inEvidenceActivity()) loadFeed(true); const last = (j.responses || []).slice(-1)[0] || {}; return {...last, ok: !!last.ok, msg: last.msg || ""}; }
    }
  }
  setTimeout(() => { refreshProject(); if (inStoryProgress()) refreshTimeline(); else if (inEvidenceActivity()) loadFeed(true); }, 150);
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
  if (d.msg) { fillPlannerComposer(); return; }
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
  if (d.revSkip && await ask({title: "Proceed single-reviewed once?", body: "<p>The step or checkpoint will continue without this reviewer's sign-off and will be marked <strong>Single-reviewed</strong> in Timeline and run health telemetry.</p>", ok: "Proceed single-reviewed", danger: true})) {
    const r = await runCmd("review_skip", [d.revSkip]); toast(r.ok ? "Proceeding single-reviewed" : "Couldn't skip"); return; }
  if (d.wake && await ask({title: "Stop waiting for the job?", body: "<p>The team's coder gets its next task now, without waiting for the background job to finish.</p>", ok: "Stop waiting"})) return runCmd("wake", [d.wake]);
  if (d.cancel) { const r = await runCmd("cancel", [d.cancel]); if (r.ok) toast("Trigger cancelled"); return; }
  if (d.rollback) {
    const repo = SEL, args = [d.rollback, d.run, d.eventId || ""];
    if (!ST?.running || d.run !== ST.state.run) return toast("Select a checkpoint from the current run.");
    const preview = await runCmd("rollback-preview", args);
    if (!preview.ok) return tell("Cannot roll back", `<p>${esc(preview.msg)}</p>`);
    if (!await ask({title: `Roll back to ${d.rollback}?`,
      body: `<p>${esc(preview.msg).replaceAll("\\n", "<br>")}</p><p>The planner will replan. Saved decisions require separate review.</p>`,
      ok: "Roll back", danger: true})) return;
    if (repo !== SEL || !ST?.running || d.run !== ST.state.run) return toast("The run changed. Rollback cancelled.");
    const r = await runCmd("rollback", args); await tell(r.ok ? "Rolling back" : "Couldn't roll back", `<p>${esc(r.msg)}</p>`); }
});
$("#no-ask").onchange = async ({target}) => {
  const repo = SEL, on = target.checked;
  target.dataset.saving = "1";
  target.disabled = true;
  try {
    const r = await runCmd("no-ask", [on ? "on" : "off"]);
    if (repo === SEL) {
      if (!r.ok) target.checked = !on;
      const pauses = ST.running ? ST.state?.checkin : $("#start-cadence")?.value === "on";
      if (on && r.ok && pauses) {
        toast(ST.running ? "No-ask skips questions. To keep iterating, turn off Pause after each task in Schedule."
          : "No-ask skips questions. Choose Keep iterating for automatic follow-ups.");
      } else toast(r.msg || "Couldn’t change No-ask.");
    }
  } finally {
    delete target.dataset.saving;
    await refreshProject();
  }
};
$("#pause-each-task").onchange = async ({target}) => {
  const repo = SEL, on = target.checked;
  target.disabled = true;
  try {
    const r = await runCmd("checkin", [on ? "on" : "off"]);
    if (!r.ok && repo === SEL) {
      target.checked = !on;
      toast(r.msg || "Couldn’t change task pauses.");
    }
  } finally {
    target.disabled = false;
    await refreshProject();
  }
};
$("#run-toggle").onclick = async () => {
  const rt = $("#run-toggle"), mode = rt.dataset.mode;
  if (mode === "start") {
    if (RE?.repo === SEL) return toast("Save or close the record editor before starting.");
    setView("overview");
    return startRun("new");
  }
  if (mode === "pause") return runCmd("pause");
  if (mode === "resume") return runCmd("resume");
  if (mode === "start-resume") {
    rt.disabled = true;
    toast("Resuming. This can take a minute while herdr starts the agents.");
    const r = await post("/api/start", {repo: SEL, mode: "resume"});
    if (!r.ok) tell("Couldn't resume the run", `<p>${esc(r.msg || "Something went wrong.")}</p>`);
    startSig = ""; await refreshAll();
  }
};
$("#schedmenu").querySelector("summary").addEventListener("click", (e) => { if ($("#schedmenu").classList.contains("off")) e.preventDefault(); });
$("#replan").onclick = async () => {
  $("#schedmenu").open = false;
  const r = await runCmd("checkpoint", []); toast(r.ok ? "Checkpoint scheduled" : r.msg || "Couldn't schedule checkpoint"); };
$("#stop").onclick = async () => {
  if (ST?.running && ST.state?.stopping) {
    if (await ask({title: "Stop right now?", body: "<p>Sloop exits immediately without waiting for active turns. Agents stay alive in herdr, and resuming reconciles any finished reports.</p>", ok: "Stop now", danger: true})) {
      try { await runCmd("stop", ["now"]); } catch (e) {}
    }
    return;
  }
  let immediate = false;
  const p = ask({
    title: "Stop this run?",
    body: "<p>Sloop waits for any active agent turns to finish, then exits the coordinator process. Agents stay alive in herdr, and you can resume any time (or start a new run).</p>"
      + "<p class=\"hint\">Need to exit mid-turn (e.g. a hung turn or immediate Sloop restart)? <button type=\"button\" class=\"link danger-link\" id=\"dlg-stop-now\">Stop immediately instead</button></p>",
    ok: "Stop after current turns",
  });
  const nowBtn = $("#dlg-stop-now");
  if (nowBtn) nowBtn.onclick = () => { immediate = true; $("#dlg").close("now"); };
  const ok = await p;
  if (immediate) { try { await runCmd("stop", ["now"]); } catch (e) {} return; }
  if (ok) { const r = await runCmd("stop"); if (!r.ok) toast(r.msg || "Couldn’t stop the run"); }
};
$("#reveal").onclick = () => post("/api/reveal", {repo: SEL});
// Keep advice provenance with the unsent message, even across edits and project switches.
const adviceDrafts = new Map();
function showDraftNotice() {
  const box = $("#draft-notice"), warning = adviceDrafts.get(SEL)?.warning;
  box.hidden = !warning;
  box.textContent = warning || "";
  if (!warning) return;
  const own = document.createElement("button");
  own.type = "button"; own.className = "link"; own.textContent = "Keep as my own draft";
  own.onclick = () => { adviceDrafts.delete(SEL); showDraftNotice(); $("#msg").focus(); };
  box.append(" ", own);
}
$("#composer").onsubmit = async (ev) => {
  ev.preventDefault();
  const box = $("#msg"), text = box.value.trim(), repo = SEL;
  if (!text || sending.has(repo) || !ST?.running) return;
  const advice = adviceDrafts.get(repo), original = box.value;
  if (advice?.warning) return showDraftNotice();
  adviceDrafts.delete(repo);
  const local = {client_id:crypto.randomUUID(), prompt:text, sent_at:Date.now()/1000};
  sending.set(repo,local);
  box.value = ""; recallIndex = -1; lastInstPrefill = ""; sizeComposer();
  $("#send").disabled = true; setBusy(""); transcript.follow = true; renderTranscript();
  try {
    const res = advice || ST.state.planner_status
      ? await runCmd("steer", [local.client_id, text, ...(advice ? [advice.token] : [])])
      : await runCmd("msg", ["planner", text]);
    if (res.stale_advice && advice) advice.warning = res.msg;
    if (!res.ok) throw Error(res.msg || "Could not send message.");
    Object.assign(local,{msg_id:res.msg_id,run_id:res.run_id});
    if (SEL === repo) await fetchTranscript();
  } catch (err) {
    const draft = (repo === SEL ? box.value : msgDrafts.get(repo)) || "";
    const restored = original + (draft ? "\n\n" + draft : "");
    if (advice) adviceDrafts.set(repo, advice);
    if (repo === SEL) {
      box.value = restored; sizeComposer(); showDraftNotice();
      if (advice?.warning) loadBriefing(true);
      else setBusy(err.message || "Couldn't reach the loop.");
      if ($("#instr").hidden) toast("Message failed. Your draft is in Planner.");
    } else msgDrafts.set(repo,restored);
  } finally {
    sending.delete(repo);
    if (repo === SEL) { $("#send").disabled = false; renderTranscript(); }
  }
};
$("#msg").oninput = () => {
  if (!$("#msg").value.trim()) { adviceDrafts.delete(SEL); showDraftNotice(); }
  recallIndex = -1; sizeComposer();
};
$("#msg").onkeydown = e => {
  if (e.isComposing || e.keyCode === 229) return;
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault(); if (!e.repeat) $("#composer").requestSubmit();
  } else if (["ArrowUp","ArrowDown"].includes(e.key) && (!e.target.value || recallIndex >= 0)) {
    const prompts = transcript.rows.map(m => m.prompt).reverse();
    if (!prompts.length) return;
    e.preventDefault();
    recallIndex = Math.max(-1, Math.min(prompts.length - 1, recallIndex + (e.key === "ArrowUp" ? 1 : -1)));
    e.target.value = prompts[recallIndex] || ""; sizeComposer();
  }
};

// ── Global Search (Cmd-K / Ctrl-K) ──
let searchTimer = null;
let memoryRepo = null, memoryPlain = true;
let sharingDraft = null, sharingSaved = null;
function editSharing() {
  sharingDraft = {learn: $("#memory-learn").checked, share: $("#memory-mode").value, team: $("#memory-team").value};
  sharingSaved = null;
  memoryMode();
}
const wordingJobs = new Map();
function memoryWording(data) {
  const repo = memoryRepo, {missing, stamp} = data.words;
  const memActive = !!(data.learn || (data.share && data.share !== "none") || (data.share === undefined && data.mode !== "off"));
  const note = $("#mem-words-note");
  $("#mem-plain").setAttribute("aria-pressed", String(memoryPlain));
  $("#mem-original").setAttribute("aria-pressed", String(!memoryPlain));
  $("#mem-wording").hidden = !missing && !Object.keys(data.words.items).length && !data.human_constraints && !data.notebook;
  let job = wordingJobs.get(repo);
  if (memoryPlain && missing && memActive && !data.learning.busy && !job?.busy && job?.stamp !== stamp) {
    const request = {stamp, busy: true};
    wordingJobs.set(repo, request);
    job = request;
    post("/api/skills/words", {repo, stamp}).then(result => {
      if (!result?.ok) request.error = result?.msg || "Couldn’t write summaries.";
    }).catch(() => { request.error = "Couldn’t reach Sloop."; }).finally(() => {
      request.busy = false;
      if (repo === SEL && VIEW === "memory") loadMemory(true);
      else if (repo === SEL && VIEW === "overview") refreshProject();
    });
  }

  const active = !!(job?.busy && memActive);
  if (!active && memoryPlain && missing && !job?.error && job?.stamp === stamp && memActive) {
    note.hidden = false;
    note.textContent = `${missing} more to summarize. Click Refresh to continue.`;
    return;
  }
  const failed = !!(!job?.busy && job?.error && job.error !== "Summaries stopped." && memoryPlain && missing && memActive);
  note.hidden = !active && !failed;
  if (note.hidden) return;
  if (active) {
    note.textContent = job.stopping ? "Stopping…" : "Writing plain wording…";
    if (!job.stopping) {
      const stop = document.createElement("button");
      stop.className = "quiet";
      stop.textContent = "Stop";
      stop.onclick = async () => {
        stop.disabled = job.stopping = true;
        job.error = "Summaries stopped.";
        try {
          const result = await post("/api/skills/words", {repo, op: "stop"});
          if (!result?.ok) throw Error();
        } catch {
          job.stopping = false;
          job.error = "";
          stop.disabled = false;
          toast("Couldn’t stop the update.");
        }
      };
      note.append(" ", stop);
    }
    return;
  }
  note.textContent = `${job.error} Click Refresh to retry.`;
}
function setMemoryWording(plain) {
  if (!memoryRepo || memoryRepo !== SEL) return;
  // Comparing the two views must not interrupt or restart a model call.
  store.set("memoryPlain:" + SEL, plain);
  loadMemory(true);
}
$("#mem-plain").onclick = () => setMemoryWording(true);
$("#mem-original").onclick = () => setMemoryWording(false);
function memoryMode() {
  const learn = $("#memory-learn").checked;
  const share = $("#memory-mode").value;
  $("#memory-target").hidden = share !== "pilot";
  const notes = learn ? {
    auto: "Learns skills at checkpoints; each team’s coder gets relevant skills on new assignments.",
    pilot: "Learns skills at checkpoints; only this team’s coder gets skills on new assignments.",
    inspect: "Learns skills at checkpoints for the planner only. Coders won’t receive them.",
    none: "Learns skills at checkpoints without sharing them with any agent yet.",
  } : {
    auto: "Skill learning is off (frozen bank). Each team’s coder still gets saved skills on new assignments.",
    pilot: "Skill learning is off (frozen bank). Only this team’s coder gets saved skills on new assignments.",
    inspect: "Skill learning is off (frozen bank). Saved skills stay available to the planner only.",
    none: "Sloop keeps saved skills without learning or sharing them.",
  };
  $("#memory-note").textContent = notes[share] || "";
  if (sharingSaved && sharingSaved.learn === learn && sharingSaved.share === share && sharingSaved.team === $("#memory-team").value)
    $("#memory-note").textContent = "Saved for this project. " + $("#memory-note").textContent;
}
let inviteRepo = null;
function historyFiles(sources) {
  if (!sources?.digest) return "";
  const parts = [];
  if (sources.files.length) parts.push(plural(sources.files.length, "file"));
  if (sources.commits) parts.push(plural(sources.commits, "recent commit title"));
  return `<details><summary>Sources · ${esc(parts.join(" and "))}</summary>
    <p class="hint">Check these sources for sensitive material before starting. The model receives short excerpts and commit titles.</p>
    <ul class="history-files">${sources.files.map(f => `<li>${esc(f)}</li>`).join("")}</ul></details>`;
}
function historyPreview(data, spec = data.default_model) {
  const intro = data.reviewed
    ? `The model will read excerpts from ${plural(data.reviewed, "reviewed step")}, including reviewer feedback and linked results. Chat and terminal sessions stay out.`
    : "The model will look for useful methods and mistakes in older files and Git history. The planner checks suggestions against reviewed work.";
  const picker = modelSelectHtml("HISTORY_MODEL", spec, {
    ariaLabel: "History review model", autoLabel: "Default · " + (data.default_label || data.model), deferSave: true});
  return `<p>${esc(intro)}</p>${historyFiles(data.sources)}
    <div class="row history-choice"><strong>Model for this review</strong>${picker}</div>`;
}
async function startHistory(repo, model, data) {
  const result = await post("/api/skills/learn", {repo, op: "start", model,
    memory: data.opt_in, digest: data.sources?.digest});
  if (!result?.ok) throw Error(result?.msg || "Could not start the review.");
  store.set("historyDismissed:" + repo, false);
  if (repo === SEL) $("#learn-invite").hidden = true;
}
function historyInvitation() {
  if (SNAP) return;
  const box = $("#learn-invite"), repo = SEL;
  if (inviteRepo === repo) return;
  inviteRepo = repo;
  box.hidden = true;
  box.replaceChildren();
  post("/api/skills/invite", {repo, op: "check"}).then(async data => {
    if (SEL !== repo || repo !== inviteRepo || !data?.ok || !data.offer) return;
    await ensureModels();
    if (repo !== SEL || repo !== inviteRepo) return;
    const delivery = data.opt_in === "auto"
      ? "The planner will automatically offer approved lessons to all matching teams on new assignments."
      : "Only the planner will see the suggestions.";
    box.innerHTML = `<h2 id="learn-invite-title">Learn from previous research?</h2>
      ${historyPreview(data)}
      <p class="hint">This optional review uses several model calls. ${delivery}</p>
      <div class="row"><button type="button" class="primary" data-history="start">Learn from history</button>
      <button type="button" class="quiet" data-history="later">Remind me later</button>
      <button type="button" class="quiet" data-history="skip">Skip</button></div>
      <div class="busy err" role="status"></div>`;
    box.hidden = false;
    box.onclick = async e => {
      const op = e.target.closest("[data-history]")?.dataset.history;
      if (!op || repo !== SEL) return;
      const start = op === "start";
      box.querySelectorAll("button, select").forEach(b => b.disabled = true);
      try {
        if (start) await startHistory(repo, box.querySelector(".mpick").dataset.mpickVal, data);
        else {
          const result = await post("/api/skills/invite", {repo, op});
          if (!result?.ok) throw Error(result?.msg || "Could not save the choice.");
        }
        if (repo !== SEL) return;
        box.hidden = true;
        if (start) return showMemory();
        toast(op === "later" ? "Sloop will ask again in a day." : "You can review history later in Settings → Agent Skills.");
      } catch (err) {
        if (repo !== SEL) return;
        box.querySelector(".err").textContent = err.message;
        box.querySelectorAll("button, select").forEach(b => b.disabled = false);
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
function formatMemorySource(src) {
  const s = String(src || "").trim();
  const m = s.match(/^[^/]+\/(t\d+)\/(\d+)$/i);
  if (m) return `${teamName(m[1])} · Step ${m[2]}`;
  if (s.startsWith("file:")) return s.slice(5);
  if (s.startsWith("git:")) return `commit ${s.slice(4)}`;
  return s;
}
function projectLesson(item) {
  return item.scope === "project" && item.scope_kind !== "workstream";
}
function memoryCardHtml(item, opts = {}) {
  const key = "lesson/" + item.id;
  const text = (memoryPlain && opts.words?.items[key]) || item;
  const kind = item.type === "warning" ? "Mistake to avoid" : "Method to reuse";
  const state = opts.suspended ? "Paused until you restore this lesson."
    : opts.broken?.length ? "Paused because a supporting lesson changed or is unavailable."
    : opts.missingEvidence ? "Paused because supporting evidence changed or is missing." : "";
  const defaultAudience = projectLesson(item) ? "both" : "coder";
  const audience = item.audience || defaultAudience;
  const who = audience === "planner" ? "Planner guidance only" : audience === "both" ? "Planner and coders" : "Coders only";
  const context = [item.mode === "exploration" ? "Exploration only" : item.mode === "confirmation" ? "Confirmation only" : "",
    audience === defaultAudience ? "" : who];
  const source = (s) => {
    const name = formatMemorySource(s);
    const step = s.match(/^([^/]+)\/t\d+\/\d+$/i);
    return `<li>${esc(name)}${step ? ` <span class="hint">from run ${esc(step[1])}</span>` : ""}</li>`;
  };
  const scope = projectLesson(item) ? "Entire project"
    : /^M\d+$/.test(item.scope) ? "Milestone " + item.scope : "Workstream “" + item.scope + "”";
  const canPromoteGlobal = !item.claim_id && projectLesson(item) && !opts.suspended && !opts.missingEvidence && !(opts.broken && opts.broken.length);
  const acts = `<button class="quiet" type="button" data-skill="${esc(item.id)}" data-op="${opts.suspended ? "restore" : "suspend"}">${opts.suspended ? "Restore" : "Suspend"}</button>`
    + (item.claim_id ? `<button type="button" class="link" data-xclaim="${esc(item.claim_id)}">Scientific basis · ${esc(item.claim_id)}</button>` : "")
    + (canPromoteGlobal ? `<button class="quiet" type="button" data-global-promote="${esc(item.id)}" title="Preview sanitized fields and save to your cross-project Global Skill Library">Promote to global…</button>` : "")
    + `<button class="quiet" type="button" data-steer-lesson="${esc(item.id)}">Ask planner…</button>`;
  const st = opts.stats || null;
  const statBits = [];
  if (st) {
    if (st.offered) statBits.push(`Offered ${st.offered}×`);
    for (const [k, lbl] of [["helped", "helped"], ["applied", "applied"], ["declined", "declined"], ["challenged", "challenged"], ["inconclusive", "inconclusive"]]) {
      if (st[k]) statBits.push(`${st[k]} ${lbl}`);
    }
  }
  const statLine = statBits.length ? `<div class="mem-stats" title="Mechanical offer count plus planner-assessed usefulness">${esc(statBits.join(" · "))}</div>` : "";
  const assessNotes = (st?.recent || []).length
    ? `<p><strong>Recent assessments</strong></p><ul>${st.recent.map(a => `<li><code>${esc(a.status)}</code> (${esc(formatMemorySource(a.source))})${a.note ? ` — ${esc(a.note)}` : ""}</li>`).join("")}</ul>` : "";
  return `<article class="mem-card" data-lesson="${esc(key)}" data-kind="${esc(item.type)}">
    <div class="mem-label"><div class="mem-kind">${kind}</div><span>${[projectLesson(item) ? "" : esc(item.scope), ...context].filter(Boolean).join(" · ")}</span></div>
    ${state ? `<p class="mem-state">${state}</p>` : ""}
    ${opts.stale ? '<p class="mem-state">The helper changed or is unavailable. Its usage hint is withheld.</p>' : ""}
    <div class="mem-card-title">${esc(text.action)}</div>
    ${statLine}
    <dl class="mem-kv">
      <dt>When to use it</dt><dd>${esc(text.trigger)}</dd>
      <dt>Why it matters</dt><dd>${esc(text.reason)}</dd>
      <dt>When to skip it</dt><dd>${esc(text.exception)}</dd>
    </dl>
    ${opts.dependents ? `<p class="mem-impact">Suspending this skill also pauses ${plural(opts.dependents, "related skill")}.</p>` : ""}
    <div class="mem-card-foot">
      <details class="mem-source"><summary>Sources and scope</summary>
        <p><strong>Where it applies</strong> ${esc(scope)}</p>
        <p><strong>Who can use it</strong> ${who}</p>
        ${item.tool ? `<p><strong>Helper</strong> <code>${esc(item.tool.path)}</code></p>` : ""}
        ${item.builds_on?.length ? `<p><strong>Builds on</strong> ${esc(item.builds_on.join(", "))}</p>` : ""}
        ${opts.broken?.length ? `<p class="mem-state">Check ${esc(opts.broken.join(", "))} before using this lesson.</p>` : ""}
        ${item.id ? `<p><strong>Lesson ID</strong> <code>${esc(item.id)}</code></p>` : ""}
        <p><strong>Supporting evidence</strong></p><ul>${(item.sources || []).map(source).join("")}</ul>
        ${item.comparison ? `<p><strong>Comparison result or commit</strong> <code>${esc(item.comparison)}</code></p>` : ""}
        ${assessNotes}
      </details>
      <div class="mem-acts">${acts}</div>
    </div>
  </article>`;
}
function memoryGroups(data, allEntries) {
  const available = new Set(data.eligible);
  const active = new Set(data.active_scopes);
  const children = new Map(allEntries.map(e => [e.id, e.builds_on || []]));
  const counts = new Map();
  for (const id of available) {
    // Count each affected parent once, including ancestors shared by multiple paths.
    const dependencies = new Set(children.get(id));
    for (const child of dependencies) {
      counts.set(child, (counts.get(child) || 0) + 1);
      for (const next of children.get(child) || []) dependencies.add(next);
    }
  }
  const project = [], current = [], dormant = [];
  for (const e of allEntries) {
    const group = projectLesson(e) ? project : active.has(e.scope) ? current : dormant;
    group.push(e);
  }
  const sections = [["Project-wide", project], ["Active workstreams", current],
    ["Other milestones and workstreams", dormant]];
  const card = e => memoryCardHtml(e, {
    words: data.words, suspended: data.suspended.includes(e.id), missingEvidence: !available.has(e.id),
    stale: data.stale_tools?.includes(e.id), broken: data.broken_deps?.[e.id], dependents: counts.get(e.id),
    stats: data.skill_stats?.[e.id],
  });
  function render(all, terms, page) {
    let total = 0;
    const start = page * 30;
    const html = sections.map(([title, entries], index) => {
      if (index === 2 && !all) return "";
      const cards = [];
      for (const e of entries) {
        if (terms.length) {
          const text = [e.id,e.scope,e.trigger,e.action,e.reason,e.exception,e.tool?.path,
            ...Object.values(data.words?.items?.["lesson/" + e.id] || {})].join(" ").toLowerCase();
          if (!terms.every(t => /^m\d+$/.test(t) ? e.scope.toLowerCase() === t : text.includes(t))) continue;
        }
        if (total >= start && total < start + 30) cards.push(card(e));
        total++;
      }
      return cards.length ? `<div class="mem-section"><h4>${title}</h4>
        <div class="mem-cards">${cards.join("")}</div></div>` : "";
    }).join("");
    if (page && total <= start) return render(all, terms, 0);
    return html + (total > 30 ? `<div class="row">
      <button type="button" class="link" data-sk-page="${page-1}" ${page ? "" : "disabled"}>Previous</button>
      <span class="hint">${start+1}–${Math.min(start+30,total)} of ${total}</span>
      <button type="button" class="link" data-sk-page="${page+1}" ${start+30 < total ? "" : "disabled"}>Next</button></div>` : "");
  }
  return {render, current: project.length + current.length, other: dormant.length};
}
function skillControls(groups, total) {
  if (!groups.other && total < 6) return "";
  return `<div class="mem-find">
    ${groups.other && groups.current ? `<div role="group" aria-label="Skill scope">
      <button type="button" class="link" data-skill-view="current">Current work (${groups.current})</button>
      <button type="button" class="link" data-skill-view="all">All skills (${total})</button></div>` : ""}
    <input type="search" id="skill-search" aria-label="Search all skills" placeholder="Search all skills or milestones">
    </div><p class="hint" id="skill-empty" hidden>No skills match your search.</p>`;
}
function filterSkills(view, query, groups, page=0) {
  const host = $("#memory-bank"), search = $("#skill-search"), results = $("#skill-results");
  if (search) search.value = query;
  const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const all = terms.length || view === "all" || !host.querySelector("[data-skill-view]");
  for (const b of host.querySelectorAll("[data-skill-view]"))
    b.setAttribute("aria-pressed", String(b.dataset.skillView === (all ? "all" : "current")));
  results.innerHTML = groups.render(all, terms, page);
  if ($("#skill-empty")) $("#skill-empty").hidden = !!results.childElementCount;
  for (const button of results.querySelectorAll("[data-sk-page]")) button.onclick = () => {
    filterSkills(view, query, groups, +button.dataset.skPage);
    host.scrollIntoView({block:"start"});
  };
  markTerms(results);
}
function offerSummary(offer) {
  const items = offer.offered.map(id => {
    const entry = offer.messages?.[id], trial = offer.trials?.[id];
    return `<li>${trial ? `<strong>Trial from ${esc(entry?.scope)}</strong> · ` : ""}${esc(entry?.action || id)}
      <div class="hint">${esc([trial, entry?.trigger, entry?.exception && "When to skip it — " + entry.exception].filter(Boolean).join(" · "))}</div></li>`;
  });
  const reasons = Object.entries(offer.omitted || {}).map(([id, reason]) => esc(id + " · " + reason));
  return `<p><strong>${esc(teamName(offer.team))} · Step ${esc(offer.step)}</strong>
    ${offer.trigger ? " · " + esc(offer.trigger) : ""}</p>`
    + (items.length ? `<ul>${items.join("")}</ul>` : `<p>${reasons.length ? "No advice delivered." : "No skills selected."}</p>`)
    + (reasons.length ? `<p class="hint">${reasons.join("<br>")}</p>` : "");
}
function skippedSkills(data) {
  const full = data.capacity_skips || [];
  if (!full.length && !data.skipped?.length) return "";
  const capacity = full.length ? `<p>${plural(full.length, "proposal")} exceeded the former bank limit, most recently at checkpoint ${esc(full[full.length - 1])}. Saved skills were kept.</p>
    <button type="button" class="link" data-recover-skills>Review skipped proposals</button>
    <div role="status" class="recovery-preview"></div>` : "";
  return `<details class="mem-sub"><summary>Skipped changes</summary>${capacity}${(data.skipped || []).filter(s => !full.includes(s.checkpoint)).map(s =>
    `<p>Checkpoint ${esc(s.checkpoint)}${s.reason ? " · Proposal skipped · " + esc(s.reason) : ""}</p>`
    + Object.entries(s.lessons || {}).map(([id, why]) => `<p>${esc(id)} · ${esc(why)}</p>`).join("")).join("")}</details>`;
}
function historyPanel(data) {
  clearTimeout(learnTimer);
  const serial = ++learnSerial, repo = memoryRepo;
  const current = () => serial === learnSerial && SEL === repo && VIEW === "memory";
  const box = $("#mem-history"), btn = $("#learn-run"), note = $("#learn-status"), dismiss = $("#learn-dismiss");
  const job = data.learning, interrupted = ["stopped", "error"].includes(job.phase);
  const key = "historyDismissed:" + repo;
  if (job.phase) $("#learn-invite").hidden = true;
  box.hidden = !job.busy && (!interrupted || !data.learn || store.get(key, false));
  if (box.hidden) return;
  dismiss.hidden = job.busy;
  dismiss.onclick = () => {
    store.set(key, true);
    box.hidden = true;
    toast("You can resume later in Settings → Agent Skills.");
  };
  const available = job.repository ? !!data.sources?.digest : data.reviewed > 0;
  $("#learn-files").innerHTML = !job.busy && job.repository ? historyFiles(data.sources) : "";
  btn.disabled = job.busy ? job.stopping : !available;
  btn.textContent = job.busy ? "Cancel review" : "Resume review";
  async function poll() {
    if (!current()) return;
    try {
      const state = await get("/api/skills/learn?repo=" + encodeURIComponent(repo));
      if (!current()) return;
      if (!state.busy) return loadMemory(true);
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
    note.textContent = (job.error || "Review stopped.") + saved + (available
      ? ` Resume with ${job.model} to reuse matching batches. You can change models in Settings → Agent Skills.`
      : " The available history has changed. Check the sources in Settings → Agent Skills.");
  }
  btn.onclick = async () => {
    if (!current()) return;
    btn.disabled = true;
    try {
      if (job.busy) {
        const result = await post("/api/skills/learn", {repo, op: "stop"});
        if (!result?.ok) throw Error(result?.msg || "Could not stop the review.");
      } else await startHistory(repo, job.spec, data);
      if (current()) loadMemory(true);
    } catch (err) {
      if (!current()) return;
      note.textContent = err.message;
      btn.disabled = false;
    }
  };
}
function renderNotebookPanel(data) {
  const {instructions} = data.words.items;
  if (ST && memoryRepo === SEL && typeof renderProjectInstructions === "function") {
    ST.project_instructions = {raw: (data.human_constraints || "").trim(), rules: instructions?.rules || []};
    renderProjectInstructions(ST.project_instructions, !!ST.running);
  }

  $("#mem-nb-meta").textContent = data.notebook_mtime ? `Updated ${ago(data.notebook_mtime)}` : "";
  $("#mem-nb-panel").hidden = !data.notebook.trim();
  $("#mem-notebook").innerHTML = md(data.notebook, {verbatim: true});
  markTerms($("#mem-notebook"));
  const legBox = $("#mem-legacy-box"), legEl = $("#mem-legacy-notes");
  const leg = (data.legacy_notes || "").trim();
  legBox.hidden = !leg;
  if (leg) {
    legEl.innerHTML = md(leg, {verbatim: true});
    markTerms(legEl);
  } else {
    legEl.innerHTML = "";
  }
}
function resetMemory() {
  clearTimeout(learnTimer);
  learnSerial++;
  memoryRepo = null;
  sharingDraft = sharingSaved = null;
  if ($("#v-memory")) delete $("#v-memory").dataset.ready;
  if ($("#mem-history")) $("#mem-history").hidden = true;
  if ($("#memory-bank")) $("#memory-bank").innerHTML = "";
  if ($("#mem-notebook")) $("#mem-notebook").innerHTML = "";
  if ($("#mem-nb-panel")) $("#mem-nb-panel").hidden = false;
  $("#mem-nb-panel").open = false;
  if ($("#mem-legacy-box")) $("#mem-legacy-box").hidden = true;
}
async function loadMemory(refresh = false) {
  const repo = SEL;
  if (!repo || SNAP) return;
  const serial = ++learnSerial;
  if (!refresh && $("#v-memory")) delete $("#v-memory").dataset.ready;
  const [data] = await Promise.all([get("/api/skills?repo=" + encodeURIComponent(repo)), ensureModels()]);
  if (serial !== learnSerial || (refresh && VIEW !== "memory")) return;
  if (SEL !== repo || !data?.ok) return toast("Could not load project memory.");
  const sameProject = memoryRepo === repo;
  const preview = sameProject && $("#memory-bank details[open] .recovery-preview");
  memoryRepo = repo;
  memoryPlain = store.get("memoryPlain:" + repo, true);
  memoryWording(data);
  const openSources = new Set([...document.querySelectorAll(".mem-card:has(.mem-source[open])")].map(el => el.dataset.lesson));
  // History and summary polling must not undo a selection between editing and Save.
  const sharing = sharingDraft || {learn: data.learn !== false, share: data.share || (data.mode === "off" ? "none" : data.mode || "auto"), team: data.team || "t1"};
  $("#memory-learn").checked = Boolean(sharing.learn);
  $("#memory-mode").value = sharing.share;
  $("#memory-team").innerHTML = [...new Set([...data.teams, data.team, sharing.team])].map(t =>
    `<option value="${esc(t)}">${esc(teamName(t))}</option>`).join("");
  $("#memory-team").value = sharing.team;
  memoryMode();
  historyPanel(data);
  // Stable within each group. The planner's saved order stays untouched.
  const allEntries = Object.values(data.entries || {}).sort((a, b) =>
    Number(b.type === "warning") - Number(a.type === "warning"));
  const groups = memoryGroups(data, allEntries);
  const oldSearch = $("#skill-search"), typing = oldSearch && document.activeElement === oldSearch;
  const page = Number($("#skill-results [data-sk-page]")?.dataset.skPage ?? -1) + 1;
  const showing = $("#memory-bank [data-skill-view][aria-pressed=true]")?.dataset.skillView;
  const globalBtn = data.global_library_count > 0
    ? `<button type="button" class="quiet" id="mem-import-global" title="Stage global skills as unverified drafts requiring local reviewed evidence">Import global priors (${data.global_library_count})</button>` : "";
  $("#memory-bank").innerHTML = `<section class="mem-panel">
    <div class="mem-sec-head"><h3>Skill Bank</h3><span class="hint">${allEntries.length} saved</span>${globalBtn}</div>
    ${allEntries.length ? `<p class="mem-explainer">${data.share === "none" || data.share === "inspect" ? "Sharing with coders is off." : "Coders only receive skills that fit their new assignment."}</p>` : ""}
    ${skillControls(groups, allEntries.length)}
    ${allEntries.length ? '<div id="skill-results"></div>' : '<p class="hint">No skills yet. At each full checkpoint the planner checks which ideas have enough evidence to keep.</p>'}`
    + (data.offers.length ? '<details class="mem-sub"><summary>Recent assignments (' + data.offers.length + ')</summary><p class="hint">These are the lessons each coder saw, followed by the team’s report and the reviewers’ feedback.</p>'
      + data.offers.map(o => offerSummary(o) + `
        <p>${esc(o.summary || "No reviewed summary available.")}</p><p class="hint">${esc(Object.entries(o.verdicts || {}).map(([r, v]) => r + " " + v).join(" · "))}</p>
        ${Object.values(o.objections || {}).flat().map(text => "<p>" + esc(text) + "</p>").join("")}`).join("") + "</details>" : "")
    + skippedSkills(data)
    + (data.history.length ? '<details class="mem-sub"><summary>Revision history</summary>' + data.history.map(h =>
      `<p><strong>${esc(h.version)}</strong></p>` + Object.entries(h.changes).map(([id, why]) =>
        `<p>${esc(id)} · ${esc(why)}</p>`).join("")).join("") + "</details>" : "")
    + `</section>`;
  // A live state refresh must not close a preview between reading and staging.
  const panel = $("#memory-bank .recovery-preview");
  if (panel && preview) {
    panel.closest("details").open = true;
    if (preview.dataset.version === data.version && preview.dataset.mode === data.mode) {
      panel.replaceWith(preview); // staging still checks the evidence token on the server
    }
  }
  if (panel) { panel.dataset.version = data.version; panel.dataset.mode = data.mode; }
  const search = $("#skill-search");
  if (allEntries.length) filterSkills(showing, oldSearch?.value || "", groups, page);
  if (search) {
    search.oninput = () => filterSkills("all", search.value, groups);
    for (const button of $("#memory-bank").querySelectorAll("[data-skill-view]"))
      button.onclick = () => filterSkills(button.dataset.skillView, "", groups);
    if (typing) { search.focus({preventScroll:true}); search.setSelectionRange(oldSearch.selectionStart, oldSearch.selectionEnd); }
  }
  renderNotebookPanel(data);
  for (const el of document.querySelectorAll(".mem-card")) {
    if (openSources.has(el.dataset.lesson)) el.querySelector(".mem-source").open = true;
  }
  markTerms($("#memory-body"));
  ensureGlossary(repo);
  if ($("#v-memory")) $("#v-memory").dataset.ready = "1";
}
function showMemory(refresh = false) {
  const sd = $("#search-dlg");
  if (sd && sd.open) sd.close();
  if (VIEW !== "memory") setView("memory");
  else loadMemory(refresh);
}
async function updateMemory(fields) {
  if (!memoryRepo || memoryRepo !== SEL) return;
  const repo = SEL, draft = sharingDraft;
  const result = await post("/api/skills", {repo, ...fields});
  if (repo !== SEL) return;
  if (!result?.ok) return toast(result?.msg || "Could not update project memory.");
  if (fields.op === "settings" || fields.op === "mode") {
    if (sharingDraft === draft) {
      sharingDraft = null;
      sharingSaved = {learn: fields.learn, share: fields.share, team: fields.team};
    }
    if (!fields.learn || (fields.share && fields.share !== "inspect")) $("#learn-invite").hidden = true;
  }
  await loadMemory(true);
}
$("#memory-open").onclick = () => showMemory();
$("#memory-refresh")?.addEventListener("click", () => {
  if (!wordingJobs.get(SEL)?.busy) wordingJobs.delete(SEL);
  loadMemory(true);
});
$("#memory-learn").onchange = $("#memory-mode").onchange = $("#memory-team").onchange = editSharing;
$("#memory-save").onclick = () => updateMemory({op: "settings", learn: $("#memory-learn").checked, share: $("#memory-mode").value, team: $("#memory-team").value});
$("#v-memory").addEventListener("toggle", event => {
  if (event.target.open) markTerms(event.target);
}, true);
$("#v-memory").onclick = async event => {
  const recovery = event.target.closest("[data-recover-skills]");
  if (recovery) {
    const repo = SEL, panel = recovery.closest("details").querySelector(".recovery-preview");
    const token = recovery.dataset.recoverSkills;
    recovery.disabled = true;
    const result = await post("/api/skills", {repo, token, op:token ? "recovery_stage" : "recovery_preview"}).catch(() => null);
    if (repo !== SEL || !panel.isConnected) return;
    recovery.disabled = false;
    if (!result?.ok) { panel.textContent = result?.msg || "Unable to read the proposals."; return; }
    if (result.pending || token) {
      if (token) toast("Drafts saved for the next full planner review.");
      panel.textContent = result.pending ? "Drafts are waiting for planner review." : "Drafts saved for the next full planner review.";
      panel.closest("details").querySelector("[data-recover-skills]").hidden = true;
      return;
    }
    panel.innerHTML = `<p>${plural(result.available,"possible addition")} · ${plural(result.duplicate,"repeat")} · ${result.unsupported} unsupported edits · ${result.unresolved} unavailable checkpoints</p>
      ${result.drafts.length ? `<p>These are suggestions for planner review. Previous assignments stay unchanged.</p>
      <ul>${result.drafts.map(d => `<li>${esc(d.action)} <span class="hint">Checkpoint ${esc(d.recovered_from)} · ${esc(d.scope)}</span>
      <div class="hint">${esc(d.trigger)} · ${esc(d.exception)}</div></li>`).join("")}</ul>
      ${result.enabled ? `<button type="button" class="quiet" data-recover-skills="${esc(result.token)}">Stage ${plural(result.drafts.length,"draft")} for review</button>` : "<p>Enable learning to stage drafts for review.</p>"}` : ""}`;
    return;
  }
  const imp = event.target.closest("#mem-import-global");
  if (imp) {
    imp.disabled = true;
    const r = await post("/api/skills", {repo: SEL, op: "global_import"});
    imp.disabled = false;
    toast(r?.ok ? (r.msg || "Imported global priors as unverified drafts.") : (r?.msg || "Couldn't import global priors."));
    if (r?.ok) loadMemory(true);
    return;
  }
  const gp = event.target.closest("[data-global-promote]");
  if (gp) {
    const id = gp.dataset.globalPromote;
    const prev = await post("/api/skills", {repo: SEL, op: "global_preview", id});
    if (!prev?.ok) return tell("Couldn't preview promotion", `<p>${esc(prev?.msg || "Failed.")}</p>`);
    const s = prev.sanitized || {};
    const stripped = (prev.stripped_fields || []).join(", ") || "none";
    const ok = await ask({
      title: `Promote ${id} to Global Skill Library?`,
      body: `<p>Only these sanitized fields will cross project boundaries into <code>${esc(prev.destination)}</code>. New projects receive them strictly as <strong>unverified drafts</strong> requiring local reviewed evidence.</p>
        <p class="hint">Stripped repo-local fields: ${esc(stripped)}</p>
        <pre style="white-space:pre-wrap;font-size:12px">${esc(JSON.stringify(s, null, 2))}</pre>`,
      ok: "Promote to global",
    });
    if (!ok) return;
    const res = await post("/api/skills", {repo: SEL, op: "global_promote", id});
    toast(res?.ok ? `Promoted ${id} to Global Skill Library` : (res?.msg || "Promotion failed"));
    if (res?.ok) loadMemory(true);
    return;
  }
  const btn = event.target.closest("[data-skill],[data-steer-lesson]");
  if (!btn) return;
  if (btn.dataset.skill) return updateMemory({op: btn.dataset.op, id: btn.dataset.skill});
  if (btn.dataset.steerLesson) return fillPlannerComposer(`Please review or revise lesson ${btn.dataset.steerLesson} at the next checkpoint: `);
};

function searchProse(hit, value) {
  return ["step", "checkpoint", "swarm"].includes(hit.kind) ? teamText(value) : value;
}
function openSearch() {
  if (!SEL || SNAP) return;
  const dlg = $("#search-dlg"), inp = $("#search-q"), res = $("#search-res");
  inp.value = "";
  res.innerHTML = `<div class="hint">Type to search Story, Evidence, Slides, experiments, decisions, skills, and code.</div>`;
  dlg.showModal();
  inp.focus();
}
let currentSearch = [];
async function runSearch(q) {
  const repo = SEL;
  const res = $("#search-res");
  if (!q.trim()) { res.innerHTML = `<div class="hint">Type to search across the whole project…</div>`; return; }
  res.innerHTML = `<div class="hint">Searching…</div>`;
  const r = await get(`/api/search?repo=${encodeURIComponent(SEL)}&q=${encodeURIComponent(q.trim())}`);
  if (repo !== SEL || $("#search-q").value.trim() !== q.trim()) return;
  currentSearch = (r && r.hits) || [];
  const gaps = Object.entries(r?.missing_reviews || {}).map(([team, n]) => teamName(team) + " (" + n + ")");
  const notice = gaps.length ? '<p class="hint">Some review text is unavailable for ' + esc(gaps.join(", ")) +
    '. <button type="button" class="link" id="search-import">Look in archives</button></p>' : "";
  const kindLbl = k => ({viz:"Visualization", story:"Story", topic:"Knowledge", capability:"System part", question:"Research"})[k] || k;
  res.innerHTML = notice + (currentSearch.length ? "" : `<div class="hint">No matches for “${esc(q)}”.</div>`) +
    currentSearch.map((h, i) => `<button type="button" class="s-hit" data-index="${i}" data-stab="${esc(h.tab)}" data-starget="${esc(h.target)}">
    <span class="s-kind">${esc(kindLbl(h.kind))}</span>
    <span class="s-main"><strong>${esc(h.title)}</strong>${h.time ? " · " + esc(fdWhen(h.time)) : ""}${h.status ? ` <span class="hint">(${esc(h.status)})</span>` : ""}<span class="s-snip">${esc(searchProse(h, h.snippet || ""))}</span></span>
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
    '</p><div style="white-space:pre-wrap;overflow-wrap:anywhere">' + esc(searchProse(hit, hit.detail || hit.snippet)) +
    '</div><p class="hint">' + esc((hit.sources || []).join(" · ")) + '</p>', true);
  if (hit?.kind === "decision" || hit?.kind === "steering") return excerpt();
  if (tab === "memory") {
    setView("memory");
    setTimeout(() => {
      if (!target.startsWith("skill:")) $("#mem-nb-panel").open = true;
      const search = $("#skill-search");
      if (target.startsWith("skill:") && search) {
        search.value = target.slice(6);
        search.dispatchEvent(new Event("input"));
      }
      const sel = target.startsWith("skill:") ? `#memory-bank [data-skill="${CSS.escape(target.slice(6))}"]` : "#mem-notebook";
      const el = document.querySelector(sel);
      if (el) { el.classList.add("flash"); el.scrollIntoView({block: "center", behavior: "smooth"}); }
    }, 250);
    return;
  }
  if (tab === "explorer") {
    if (target.startsWith("part:")) return readPart(target.slice(5));
    if (target.startsWith("claim:")) return openClaim(target.slice(6));
    if (target.startsWith("finding:")) return openFinding(target.slice(8));
    if (target.startsWith("question:")) return openQuestion(target.slice(9));
    if (target.startsWith("topic:")) return openTopic(target.slice(6));
    if (target.startsWith("exp:")) return openExperiment(target.slice(4));
    if (target.startsWith("hyp:")) return openHypothesis(target.slice(4));
    if (target === "decisions" || target === "capabilities" || target === "hypotheses" || target === "goals" || target === "records") return openRecords(target);
    if (target === "topics" || target === "knowledge") return openRecords("knowledge");
    if (target) return openMilestone(target);
    return showStory("how");
  }
  if (tab === "slides") {
    showStory("slides");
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
  if (tab === "timeline") {
    if (target.startsWith("story:")) {
      tlJump = null;
      return showStory("progress", target.slice(6));
    }
    return showStory("progress");
  }
  if (tab === "feed" && hit) {
    if (hit.kind === "step" && hit.event_ref) {
      tlJump = {ref:hit.event_ref, run:hit.run};
      return showStory("progress");
    }
    return openFeedEvent(hit.event_ref || target, hit.run);
  }
});
document.addEventListener("keydown", (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k" && !e.altKey) {
    e.preventDefault();
    if ($("#search-dlg").open) $("#search-dlg").close(); else openSearch();
  }
});

// ── Settings Dialog (edits herdr_loop_config.py safely; single-surface models stay inline on their tabs, while shared loop agent role models live here) ──
const MODEL_SETTING_KEYS = new Set(["BRIEFING_MODEL", "ADVISOR_MODEL", "DATAVIZ_MODEL", "DATAVIZ_REVIEW_MODEL", "PLAIN_MODEL", "PLAIN_REVIEW_MODEL", "MEMORY_MODEL", "MEMORY_REVIEW_MODEL", "REPORTER_MODEL", "SLIDES_REVIEW_MODEL"]);
const ROLE_MODEL_KEYS = ["PLANNER_MODEL", "CODER_MODEL", "BUGS_MODEL", "SCIENCE_MODEL", "PLAN_CRITIC_MODEL"];
const ROLE_MODEL_SET = new Set(ROLE_MODEL_KEYS);
const SWARM_MODEL_KEYS = [1, 2, 3, 4, 5, 6].map(i => `SWARM_EXPLORER_${i}_MODEL`).concat("SWARM_SYNTH_MODEL");
// show a picker for each explorer the swarm may have, as "Max explorers per swarm" changes
document.addEventListener("input", (e) => {
  if (!e.target.matches || !e.target.matches('#settings-body [data-setk="SWARM_MAX_EXPLORERS"]')) return;
  const n = parseInt(e.target.value, 10) || 0;
  for (const row of $("#settings-body").querySelectorAll("[data-swslot]")) row.hidden = Number(row.dataset.swslot) > Math.max(2, n);
});
const ROLE_MODEL_META = {
  PLAN_CRITIC_MODEL: ["Plan Critic", "Checks the planner’s proposed direction before teams begin. Auto prefers a different provider."],
  PLANNER_MODEL: ["Planner", "Plans workstreams, updates the notebook, and coordinates checkpoints"],
  CODER_MODEL: ["Coder", "Implements code and runs experiments across all teams"],
  BUGS_MODEL: ["Bug / code reviewer", "Checks correctness, tests, and reproducibility on every step"],
  SCIENCE_MODEL: ["Science reviewer", "Checks methodology, validity, and claims on every step"],
};
const SETTING_META = {
  PLAN_CRITIC_ENABLED: ["Review plans independently", "Ask the Plan Critic at launch, research checkpoints numbered 3, 6, 9… and on major changes or signs of trouble."],
  PLAN_CRITIC_TIMEOUT_SEC: ["Plan Critic timeout (seconds)", "Keep the validated plan if the critic takes longer than this."],
  MAX_TEAMS: ["Max parallel teams", "1–8 workstreams running in parallel worktrees"],
  AUTONOMY_MODE: ["Autonomy & check-in frequency", "High autonomy acts on best judgment and checks in only on major strategic turns, re-scoping, or hard blockers"],
  SWARM_ALLOW_SUGGESTIONS: ["Planner may suggest swarms", "Let the planner propose a swarm via Requests when stuck or at a fork (never auto-launches without your approval)"],
  SWARM_ALLOW_EARLY_BRANCHING: ["Allow early hypothesis-branching swarms", "Opt-in: allow the planner to propose bounded 2–3 way swarms early to test competing hypotheses (still requires your approval)"],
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
  BRIEFING_AFTER_CHECKPOINT: ["Automatic Project Brief and strategic advice", "Update after checkpoints and reassess important new evidence between checkpoints using the Brief model"],
  BRIEFING_STATUS_MIN: ["Current status refresh interval (minutes)", "Update only Current status while the loop runs. Default 15 minutes. Set to 0 to turn off the timer."],
  ADVISOR_TERMINALS: ["Allow the Advisor to read agent terminals", "Across all projects, the Advisor can request recent output from the current project’s planner, coders and reviewers. Excerpts go to your selected model and may contain sensitive text."],
  PLAIN_AFTER_CHECKPOINT: ["Research and Timeline summaries after checkpoints", "Summarize changes to the research record and recent Timeline reports. A second model checks the wording and evidence."],
  PLAIN_COLD_READ: ["Cold-read Milestones review", "Have the Milestones reviewer answer newcomer questions from the plain text alone before checking accuracy against the record"],
  HEADLESS_REVIEWERS: ["Headless reviewers (beta)", "Run step/checkpoint reviews via codex exec / claude -p instead of herdr panes"],
  HEADLESS_EXPLORATION_REVIEWS: ["Headless exploration step reviews (opt-in)", "Run exploration-mode step reviews headless (medium effort) while keeping full interactive reviewers for confirmation and checkpoints"],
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
// Summary preferences apply to every project. A history scan has its own one-time picker.
function addMemorySettings(body, repo, values) {
  if (SNAP) return;
  const section = document.createElement("div");
  section.id = "settings-memory";
  const rows = [
    ["MEMORY_MODEL", "Summary writer", "Explains lessons and project instructions.", "Auto (first installed)"],
    ["MEMORY_REVIEW_MODEL", "Summary reviewer", "Checks accuracy and clarity against the originals.", "Auto (other provider)"],
  ].map(([key, title, help, autoLabel]) => {
    const picker = modelSelectHtml(key, values[key], {ariaLabel: `Memory ${title.toLowerCase()}`, autoLabel, deferSave: true});
    return `<div class="set-row set-role-row" data-memory-value="${esc(values[key])}">
      <span><strong>${title}</strong><span class="hint">${help}</span></span>${picker}</div>`;
  }).join("");
  section.innerHTML = `<div class="set-group-head"><h4>Agent Skills</h4>
    <span class="hint">These models write and check new summaries for all projects. Saved summaries stay as they are.</span></div>
    ${rows}${repo ? `<details><summary>Reanalyze project history · ${esc(repo.split("/").pop())}</summary><div class="history-preview"></div></details>` : ""}`;
  body.querySelector("#phone-set").after(section);
  if (!repo) return;
  const details = section.querySelector("details"), preview = section.querySelector(".history-preview");
  details.ontoggle = async () => {
    if (!details.open || repo !== SEL) return;
    preview.textContent = "Checking available sources…";
    const data = await get("/api/skills?repo=" + encodeURIComponent(repo)).catch(() => null);
    if (!section.isConnected || repo !== SEL || !details.open) return;
    const message = text => { preview.textContent = text; };
    if (!data?.ok) return message("Could not load project memory. Reopen this section to retry.");
    const job = data.learning;
    if (job.busy) return message("A review is running. Follow its progress or cancel it in Agent Skills.");
    if (!data.learn) return message("Skill learning is off. Turn on Learn skills in the Agent Skills tab and click Apply first.");
    if (!data.reviewed && !data.sources?.digest) return message("There are no completed reviews or eligible project files to analyze yet.");
    const retry = ["stopped", "error"].includes(job.phase) && !!job.repository === !!data.sources?.digest;
    preview.innerHTML = historyPreview(data, retry ? job.spec : data.default_model)
      + `<p class="hint">This uses several model calls. ${retry ? "Keep the same model and effort to reuse matching batches. " : ""}The planner will consider suggestions at the next full checkpoint. Your sharing settings stay the same.</p>
      <button type="button" class="tool" id="history-start">${retry ? "Resume review" : "Start review"}</button>
      <span class="hint" role="status"></span>`;
    const run = preview.querySelector("button");
    run.onclick = async () => {
      if (repo !== SEL) return;
      run.disabled = true;
      try {
        await startHistory(repo, preview.querySelector(".mpick").dataset.mpickVal, data);
        preview.textContent = "Review started. You can follow progress or cancel in Agent Skills.";
        if (repo === SEL && VIEW === "memory") loadMemory(true);
      else if (repo === SEL && VIEW === "overview") refreshProject();
      } catch (err) {
        preview.querySelector("[role=status]").textContent = err.message;
        run.disabled = false;
      }
    };
  };
}

async function openSettings() {
  const repo = SEL;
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
  const renderRoleRow = (k) => {
    const [lbl, help] = ROLE_MODEL_META[k] || [k, ""];
    const autoLbl = k === "PLAN_CRITIC_MODEL" ? "Auto (prefer another provider)" : roleDefs[k] ? `Default (${roleDefs[k]})` : "Default";
    const picker = modelSelectHtml(k, r.values[k], {ariaLabel: `${lbl} model`, autoLabel: autoLbl, deferSave: true});
    return `<div class="set-row set-role-row"><span><strong>${esc(lbl)}</strong><span class="hint">${esc(help)}</span></span>${picker}</div>`;
  };
  const researchRoleRows = ["PLANNER_MODEL", "CODER_MODEL"].filter(k => k in r.values).map(renderRoleRow).join("");
  const reviewRoleRows = ["BUGS_MODEL", "SCIENCE_MODEL", "PLAN_CRITIC_MODEL"].filter(k => k in r.values).map(renderRoleRow).join("");
  const pf = r.preflight || {ok: true};
  const pfNote = !pf.ok && pf.message
    ? `<span class="err" style="display:block;font-size:12.5px;margin-top:4px">${esc(pf.message)}</span>`
    : (pf.fallback_note ? `<span class="hint" style="margin-top:2px">${esc(pf.fallback_note)}</span>` : "");
  const SWARM_KEYS = ["SWARM_ALLOW_SUGGESTIONS", "SWARM_ALLOW_EARLY_BRANCHING", "SWARM_MAX_EXPLORERS", "SWARM_MAX_ROUNDS", "SWARM_EXPLORER_MODELS"];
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
  const roleSection = (researchRoleRows || reviewRoleRows)
    ? `<div class="set-group-head"><h4>Research models</h4><span class="hint">Planner and Coder models shared across teams. Leave on Default to use each CLI's own default model.</span>${pfNote}</div>${researchRoleRows}`
      + `<div class="set-group-head"><h4>Review models</h4><span class="hint">Bug and Science check the work. The Plan Critic checks selected plans.</span></div>${reviewRoleRows}`
      + swarmSection + `<div class="set-group-head"><h4>Loop &amp; automation</h4><span class="hint">Per-surface summary, Slides, Visualization, Brief, and Advisor models are set inline on their own tabs.</span></div>`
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
  const g = r.guards;
  const guardsRows = g ? `<div class="set-group-head" id="settings-guards" data-guards-repo="${esc(g.repo)}">
    <h4>Protected paths · <span title="${esc(g.repo)}">${esc(g.repo.split("/").pop())}</span></h4>
    <span class="hint">Saved to <code>.herdr-loop/guards.json</code>. Comma-separated project-relative paths (checked before dispatch, after coding, and before merge).</span>
    ${g.error ? `<span class="err">${esc(g.error)}</span>` : ""}
    <div id="guards-iso-warn" class="set-warn"${g.warning ? "" : " hidden"}>${esc(g.warning || "Sealed paths are configured while 'Isolate Team 1 in worktree' is off. Team 1 runs in the main checkout and could see sealed files on disk; enable Team 1 isolation for new runs.")}</div>
  </div>
  <label class="set-row"><span><strong>Frozen paths</strong><span class="hint">Git-tracked files/folders agents must not edit (e.g. eval/scoring.py, protocol/locked.json)</span></span>
    <input type="text" id="guards-frozen" value="${esc((g.frozen_paths || []).join(", "))}" placeholder="e.g. eval/scoring.py"></label>
  <label class="set-row"><span><strong>Sealed paths</strong><span class="hint">Untracked held-out files kept out of isolated team worktrees (e.g. data/heldout_test)</span></span>
    <input type="text" id="guards-sealed" value="${esc((g.sealed_paths || []).join(", "))}" placeholder="e.g. data/heldout"></label>` : "";
  body.innerHTML = `<div id="phone-set">${phoneHtml(ph)}</div>` + networkRows + guardsRows + roleSection + otherRows;
  const syncGuardsWarn = () => {
    const warn = $("#guards-iso-warn"), sealed = $("#guards-sealed"), iso = body.querySelector('[data-setk="ISOLATE_LEAD_TEAM"]');
    if (!warn || !sealed) return;
    const hasSealed = sealed.value.split(/[,\n]/).some(x => x.trim());
    warn.hidden = !(hasSealed && iso && !iso.checked);
  };
  $("#guards-sealed")?.addEventListener("input", syncGuardsWarn);
  body.querySelector('[data-setk="ISOLATE_LEAD_TEAM"]')?.addEventListener("change", syncGuardsWarn);
  addMemorySettings(body, repo, r.values);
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
    + `<span class="hint">Mac only. Questions and stuck agents show up as reminders in the list “${esc(list)}” on an iPhone signed in to this Mac's iCloud account (with Reminders on in iCloud on both); tick one to answer, restart, or approve a milestone change. It stays on after you close Sloop, and keeps the Mac awake while it's on.</span>`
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
    sbd.viz ? `Visualization ${fmtBytes(sbd.viz)}` : "",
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
    ${(d.retired_teams || []).filter(r => !r.clean_safe).map(r => `<div class="st-row">
      <span class="st-cl-main"><strong>${esc(teamName(r.team))} working copy kept · ${esc(fmtBytes(r.bytes))}</strong>
        <span class="hint">${esc(r.reason)}</span></span>
      <button type="button" class="quiet" data-st-reveal="${esc(r.path)}">Show in Finder</button></div>`).join("")}
    <div class="st-sec"><h4>Free up space</h4><div class="st-list">${cleanHtml}</div>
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
    fillPlannerComposer(`Please review ${pth} (${sz}) and clean up unnecessary intermediate checkpoints, caches, or temporary files to save disk space, while keeping final results and metrics intact.`);
    return;
  }
  if (b.id === "st-clean-go") {
    const kinds = new Map(((stData && stData.cleanables) || []).map(c => [c.action, c]));
    const picks = [...document.querySelectorAll("#storage-body [data-st-opt]:checked")].map(cb => {
      const k = stKeep(cb.dataset.stOpt);
      if (cb.dataset.stOpt === "retired_teams_all") {
        const approved = Object.fromEntries((stData.retired_teams || []).filter(r => r.can_discard).map(r => [r.team, r.signature]));
        return {action: cb.dataset.stOpt, approved};
      }
      return k == null ? {action: cb.dataset.stOpt} : {action: cb.dataset.stOpt, keep: k};
    });
    if (!picks.length) return;
    const items = picks.map(p => `<li>${esc((kinds.get(p.action) || {}).label || p.action)}${p.keep != null ? `, keeping the newest ${p.keep}` : ""}</li>`).join("");
    const forced = picks.some(p => p.action === "retired_teams_all")
      ? `<p><strong>This deletes unique files and experiment outputs in these folders.</strong> Copy anything you need first.</p>${(stData.retired_teams || []).filter(r => r.can_discard).map(r =>
        `<p>${esc(teamName(r.team))} · ${esc(fmtBytes(r.untracked_bytes))} · ${esc(r.reason)}</p>`).join("")}` : "";
    if (!await ask({title: "Delete these for good?", body: `<ul>${items}</ul>${forced}<p>This can't be undone.</p>`,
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
    if (el.closest(".history-preview")) continue;
    const value = el.dataset.mpickVal || "";
    if (el.closest("[data-memory-value]")?.dataset.memoryValue === value) continue;
    if (el.closest("[data-init-value]")?.dataset.initValue === value) continue;
    values[el.dataset.mpickKey] = value;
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
  const gBox = $("#settings-guards");
  if (gBox) {
    const fr = $("#guards-frozen"), se = $("#guards-sealed");
    if ((fr && fr.value !== fr.defaultValue) || (se && se.value !== se.defaultValue)) {
      payload.repo = gBox.dataset.guardsRepo;
      payload.guards = {
        frozen_paths: fr ? fr.value.split(/[,\n]/).map(x => x.trim()).filter(Boolean) : [],
        sealed_paths: se ? se.value.split(/[,\n]/).map(x => x.trim()).filter(Boolean) : [],
      };
    }
  }
  const r = await post("/api/config", payload);
  if (r.ok) {
    if (typeof modelSaveSeq !== "undefined") modelSaveSeq++;
    if (MODEL_CAT && MODEL_CAT.values) {
      for (const k of [...ROLE_MODEL_KEYS, ...MODEL_SETTING_KEYS]) if (k in values) MODEL_CAT.values[k] = values[k];
    }
    $("#settings-dlg").close(); toast("Settings saved");
    if (VIEW === "memory" && ("MEMORY_MODEL" in values || "MEMORY_REVIEW_MODEL" in values)) loadMemory(true);
    refreshProject();
    if (VIEW === "overview") loadBriefing(true);
    if (inExplorerView()) loadExplorer(true);
    if (inStorySlides()) loadSlides(true);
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
    (r.brief || r.feed) && [r.brief && "The Project Brief", r.feed && `Timeline (${n(r.feed, "entry", "entries")}${r.feed_truncated ? " from the latest 500 events" : ""})`].filter(Boolean).join(" and "),
    rec.length && `The scientific objective, ${rec.length > 1 ? rec.slice(0, -1).join(", ") + " and " + rec[rec.length - 1] : rec[0]}, with their evidence`,
    r.slides && `The slides (${n(r.slides, "slide", "slides")}${r.versions > 1 ? `, and all ${r.versions} versions` : ""})`,
    r.charts && n(r.charts, "visualization", "visualizations"),
    (r.files || r.images) && [r.files && `Previews of ${n(r.files, "file", "files")} the record points to`, r.images && n(r.images, "image", "images")].filter(Boolean).join(", and "),
    r.commits && `The message and list of changed files of ${n(r.commits, "commit", "commits")}, not the code changes`,
  ].filter(Boolean);
  const mb = r.size >= 1e6 ? (r.size / 1e6).toFixed(1) + " MB" : Math.max(1, Math.round(r.size / 1e3)) + " KB";
  const ok = await ask({title: `Export a snapshot of ${r.name}?`, wide: true, ok: "Save to Downloads", body: `
    <p>It's one file (${mb}) that opens in any recent web browser, with nothing to install. Whoever opens it can look around but can't change or run anything.</p>
    <p><strong>It includes</strong></p><ul>${has.map(x => `<li>${x}</li>`).join("")}</ul>
    <p><strong>It leaves out</strong> pending record edits, private planner messages, the agents and their terminals, the Advisor and its conversations, the File Explorer and source code${r.code ? ` (including ${n(r.code, "file", "files")} the record points to)` : ""}, search, and this computer's file paths.</p>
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
  if (SEL === path) {
    stashChatForProject(SEL);
    msgDrafts.set(SEL, $("#msg").value);
    selectionVersion++; SEL = null; inviteRepo = null;
  }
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
    if (es !== sseSrc || repo !== SEL) return;
    window.SSE_OK = true;
    if (sseOpened && SEL === repo) refreshProject();
    sseOpened = true;
  };
  es.addEventListener("tick", (ev) => {
    if (es !== sseSrc || repo !== SEL) return;
    window.SSE_OK = true;
    let fp; try { fp = JSON.parse(ev.data); } catch (e) { return; }
    const first = !Object.keys(ssePrev).length;
    if (!first) {
      if (fp.state !== ssePrev.state) { refreshProject(); refreshAll(); }
      const changed = (...keys) => keys.some(k => fp[k] !== ssePrev[k]);
      if (changed("record", "feed", "plain") && inStoryProgress()) refreshTimeline();
      if (changed("record", "feed") && inEvidenceActivity()) loadFeed();
      if (changed("briefing", "record", "feed") && (VIEW === "overview" || inStoryHow())) loadBriefing();
      if (changed("record")) glossRepo = null;
      if (changed("record", "glossary")) ensureGlossary(SEL, true);
      if (changed("record", "plain") && inExplorerView()) loadExplorer();
      if (fp.slides !== ssePrev.slides && inStorySlides()) { loadSlides(); refreshProject(); }
      else if (inStorySlides() && ["record", "feed", "briefing", "plain", "glossary"].some(k => fp[k] !== ssePrev[k])) loadSlides();
      if (changed("record", "viz") && (VIEW === "viz" || inStoryHow()) && typeof loadViz === "function") loadViz(false);
      if (fp.memory !== ssePrev.memory && VIEW === "memory") loadMemory(true);
      if ((fp.record !== ssePrev.record || fp.feed !== ssePrev.feed) && VIEW === "code" && typeof loadCodeTree === "function") loadCodeTree(true);
      if (fp.chat !== ssePrev.chat && chOpen) loadChat();
      if (fp.storage !== ssePrev.storage && VIEW === "overview") refreshProject();
    }
    ssePrev = fp;
  });
  es.onerror = () => { if (es === sseSrc) window.SSE_OK = false; };
}

// ── views and refresh ──
const msgDrafts = new Map();
function syncWorkspaceMenu(v = VIEW) {
  const menu = $("#ws-menu"), lbl = $("#ws-label"), dot = $("#ws-dot");
  if (!menu || !lbl) return;
  const activeWs = v in WORKSPACE_VIEWS;
  menu.classList.toggle("active", activeWs);
  lbl.textContent = activeWs ? `Workspace: ${WORKSPACE_VIEWS[v]}` : "Workspace";
  for (const btn of menu.querySelectorAll("[data-ws-view]")) {
    const sel = btn.dataset.wsView === v;
    btn.classList.toggle("sel", sel);
    if (sel) btn.setAttribute("aria-current", "page"); else btn.removeAttribute("aria-current");
  }
  if (dot) {
    const attn = !SNAP && !!(ST?.running && (ST.state.blocked?.length || ST.state.teams?.some(t => t.error)));
    dot.hidden = !attn;
    dot.title = attn ? "An agent needs attention in Workspace → Agents" : "";
  }
}
function setView(v, {save = true, restore = false} = {}) {
  if (v === "timeline") { v = "story"; }
  else if (v === "slides") { storyMode = "slides"; v = "story"; }
  else if (v === "explorer") {
    if (typeof isRecordPage === "function" && isRecordPage(xpSel)) { evMode = "records"; v = "evidence"; }
    else { storyMode = "how"; v = "story"; }
  }
  if (!VALID_VIEWS.has(v)) v = "overview";
  if (SNAP) {
    if (v === "agents" || v === "memory" || v === "code") v = "overview";
    if (v === "viz" && !SNAP.tabs.includes("viz")) v = "overview";
  }
  VIEW = v;
  if (save && SEL) store.set("view:" + SEL, v);
  for (const x of PRIMARY_VIEWS) $("#tab-" + x)?.setAttribute("aria-selected", String(v === x));
  for (const x of VALID_VIEWS) { const pane = $("#v-" + x); if (pane) pane.hidden = v !== x; }
  const ws = $("#ws-menu"); if (ws) ws.open = false;
  syncWorkspaceMenu(v);
  $("#tab-" + v)?.scrollIntoView?.({inline: "nearest", block: "nearest"});
  if (v !== "memory") { clearTimeout(learnTimer); learnSerial++; }
  if (!SEL) { showTerm(null); return; }
  if (v === "story") enterStory({restore});
  if (v === "evidence") enterEvidence({restore});
  if (v === "viz" && typeof loadViz === "function") loadViz(true);
  if (v === "memory") loadMemory(false);
  if (v === "code" && typeof loadCodeTree === "function") loadCodeTree(false);
  if (v === "overview") { loadBriefing(); if (!SNAP && ST) refreshProject(); }
  if (v === "agents" && ST) renderAgents(); else showTerm(null);
}
$("#tab-overview").onclick = () => setView("overview");
$("#tab-story").onclick = () => setView("story");
$("#tab-evidence").onclick = () => setView("evidence");
for (const btn of document.querySelectorAll("#ws-menu [data-ws-view]")) {
  btn.onclick = () => setView(btn.dataset.wsView);
}
function selectProject(p) {
  if (p === SEL) return;
  if (SEL) {
    if (typeof stashChatForProject === "function") stashChatForProject(SEL);
    const oldMsg = $("#msg"); if (oldMsg) msgDrafts.set(SEL, oldMsg.value || "");
  }
  selectionVersion++; SEL = p; store.set("sel", p); ST = null; startSig = ""; firstLoad = true; seenQ = new Set(); lastCleanupActive = false; lastCleanupEnded = 0; resetTranscript(); if (typeof resetProjectInstructions === "function") resetProjectInstructions(); $("#reqs").innerHTML = ""; $("#requests").hidden = true; $("#convo").innerHTML = ""; delete $("#convo").dataset.sig;
  const newMsg = $("#msg"); if (newMsg) newMsg.value = msgDrafts.get(p) || "";
  showDraftNotice();
  $("#start").innerHTML = ""; $("#start").hidden = true; $("#dash").hidden = true; if ($("#steer-wrap")) $("#steer-wrap").hidden = true; setHtml($("#banners"), "");
  const hb = $("#health-bar"); if (hb) { hb.hidden = true; hb.innerHTML = ""; delete hb.dataset.sig; }
  $("#state").textContent = ""; $("#sub").textContent = ""; $("#pname").textContent = p.split("/").pop();
  setHtml($("#teams"), "");
  $("#run-stats").open = false;
  renderAgentQueue([], []);
  showTerm(null); resetTimeline(); resetExplorer(); resetFeed(); resetBriefing(); resetSlides(); resetMemory(); if (typeof resetViz === "function") resetViz(); if (typeof resetCode === "function") resetCode(); resetChat();
  if (typeof reSync === "function") reSync();
  glossRepo = null; glossFullRepo = null; GLOSSARY = []; GLOSS_MAP = new Map(); GLOSS_RE = null; ensureGlossary(p, true); connectEvents(p);
  if (typeof syncChatForProject === "function") syncChatForProject(p);
  setView(savedView(p), {save: false});
  renderSidebar(); refreshProject();
}
let lastCleanupActive = false, lastCleanupEnded = 0;
let lastActivityKey = "";
function renderProject() {
  if (!ST) return;
  renderHeader();
  syncWorkspaceMenu();
  const activity = JSON.stringify([SEL, ST.running, ST.state?.paused, !!ST.state?.waiting_checkin, ST.state?.phase]);
  if (lastActivityKey !== activity) {
    lastActivityKey = activity;
    if (VIEW === "overview" && BR) { updateStatusPanel(); loadBriefing(true); }
    if (inExplorerView() && XP) loadExplorer(true);
  }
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
  if ($("#steer-wrap")) $("#steer-wrap").hidden = !ST.running;
  $("#dash").hidden = !ST.running; $("#start").hidden = ST.running || !!SNAP;   // a snapshot shows the brief and the feed
  if (ST.running) { startSig = ""; renderDash(ST.state); } else { $("#requests").hidden = true; $("#reqs").innerHTML = ""; if (!SNAP) renderStart(ST.setup); }
  syncFeedState();
  if (typeof renderProjectInstructions === "function") renderProjectInstructions(ST.project_instructions, !!ST.running);
  syncPlannerDrawer();
  historyInvitation();
  if (VIEW === "agents") renderAgents();
  if (inExplorerView() && xpRepo !== SEL) loadExplorer(true);
  if (inStorySlides()) { if (slRepo !== SEL) loadSlides(true); else if (SL) renderSlides(); }
  if (VIEW === "viz" && typeof vzRepo !== "undefined" && vzRepo !== SEL) loadViz(true);
  if (clFinished && typeof invalidateCodeCache === "function") {
    invalidateCodeCache(VIEW === "code");
  } else if (VIEW === "code" && typeof cdRepo !== "undefined" && cdRepo !== SEL) loadCodeTree(true);
  else if (VIEW === "code" && typeof renderCodeTop === "function") renderCodeTop();
  if (VIEW === "overview" && brRepo !== SEL) loadBriefing(true);
}
let refreshing = false, refreshAgain = false;
async function refreshProject() {
  if (!SEL) return;
  if (refreshing) { refreshAgain = true; return; }
  refreshing = true;
  try {
    do {
      refreshAgain = false;
      const want = SEL;
      const r = await readSelected("/api/state?repo=" + encodeURIComponent(want)).catch(() => null);
      if (want !== SEL) continue;
      if (r?.state || r?.setup) {
        disconnectedRepo = null;
        ST = r;
        renderProject();
      } else if (ST && !SNAP) {
        disconnectedRepo = want;
        renderHeader();
      }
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
  if (prev !== SEL) selectionVersion++;
  if (SEL && prev !== SEL) {
    ST = null;
    resetTimeline(); resetExplorer(); resetBriefing(); resetFeed(); resetSlides(); resetViz(); resetMemory();
    showDraftNotice();
    resetTranscript();
    $("#convo").innerHTML = "";
    $("#msg").value = msgDrafts.get(SEL) || "";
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
  const hasRec = SNAP.tabs.includes("explorer");
  const hasSlides = SNAP.tabs.includes("slides");
  const hasViz = SNAP.tabs.includes("viz");
  const howBtn = $('[data-story-mode="how"]'); if (howBtn) howBtn.hidden = !hasRec;
  const slBtn = $('[data-story-mode="slides"]'); if (slBtn) slBtn.hidden = !hasSlides;
  const expBtn = $('[data-ev-mode="experiments"]'); if (expBtn) expBtn.hidden = !hasRec;
  const recBtn = $('[data-ev-mode="records"]'); if (recBtn) recBtn.hidden = !hasRec;
  if (!hasRec) evMode = "activity";
  const wsMenu = $("#ws-menu"); if (wsMenu) wsMenu.hidden = !hasViz;
  setView(VIEW, {save: false}); setDrawer("", {save: false, focus: false}); refreshAll();
} else if (PRINT.get("print") === "slides") printDeck(PRINT.get("repo") || "");
else {
  ensureModels();
  setView(VIEW, {save: false}); setDrawer(savedDrawer(SEL), {save: false, focus: false}); refreshAll();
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
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (SEL && VIEW === "overview") loadBriefing(true);
    onWake();
  });
  window.addEventListener("focus", onWake);
}
