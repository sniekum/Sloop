// The Agents tab: live terminals into each agent (herdr agent attach, over a WebSocket).
// ── agents and terminals ──
const THEME = {background: "#0E1524", foreground: "#DCE3EE", cursor: "#FFE14D", cursorAccent: "#0E1524", selectionBackground: "rgba(255,225,77,.30)",
  black: "#1B2A48", red: "#FF7B68", green: "#5FCB90", yellow: "#E3C545", blue: "#86A9FF", magenta: "#C79BFF", cyan: "#62D0E0", white: "#C9D2E0",
  brightBlack: "#5A6780", brightRed: "#FF9A8A", brightGreen: "#82DDA9", brightYellow: "#FFE14D", brightBlue: "#A9C2FF", brightMagenta: "#DAB8FF",
  brightCyan: "#8FE3EE", brightWhite: "#F4F7FB"};
const TERMS = new Map();   // "project|label" -> {term, fit, ws, el, agent, exited, used}
const RO_PREVIEWS = new Map();   // "project|file|verdict|outcome" -> {status, text}
let curTerm = null;
const enc = new TextEncoder();
const agentsNow = () => ST ? (ST.running ? ST.state.agents_info || [] : ST.setup.agents || []) : [];
const selAgent = () => store.get("agent:" + SEL, "planner");

// A shared instruction appears once. Each recipient still has a separate delivery.
function renderAgentQueue(agents, queued) {
  const box = $("#agent-queue"), groups = new Map();
  for (const item of queued) {
    const agent = agents.find(a => a.label === item.agent);
    if (!agent) continue;
    if (!groups.has(item.text)) groups.set(item.text, []);
    groups.get(item.text).push({...item, title: agentTitle(agent)});
  }
  box.hidden = !groups.size;
  if (box.hidden) box.open = false;
  $("#agent-queue-count").textContent = `(${groups.size}) · Delivered with each agent’s next task`;
  setHtml($("#agent-queue-items"), [...groups].map(([text, recipients]) =>
    `<div class="queued-note"><div class="row">${recipients.map(r =>
      `<span class="recipient">${esc(r.title)}
        <button type="button" class="quiet" data-untell="${esc(r.agent)}" data-n="${esc(r.n)}"
          aria-label="Withdraw instruction for ${esc(r.title)}">Withdraw</button></span>`).join("")}</div>
      <p>${esc(text)}</p></div>`).join(""));
  box.onclick = async e => {
    const button = e.target.closest("button[data-untell]");
    if (!button) return;
    const {untell, n} = button.dataset;
    const item = queued.find(x => x.agent === untell && String(x.n) === n);
    if (!item) return;
    button.disabled = true;
    try {
      const r = await runCmd("untell", [untell, n, item.text]);
      toast(r.ok ? "Instruction withdrawn" : "Couldn’t withdraw the instruction. Check the current queue.");
    } finally { button.disabled = false; }
  };
}

function renderAgents() {
  const roleOrder = {planner: 0, plan_critic: 1, coder: 1, explorer: 2, synthesizer: 2, bugs: 3, science: 4};
  const list = agentsNow().filter(a => a.role !== "reporter").sort((a, b) => {
    const r = (a.team ? 1 : 0) - (b.team ? 1 : 0);
    if (r) return r;
    const t = String(a.team || "").localeCompare(String(b.team || ""));
    if (t) return t;
    const ro = (roleOrder[a.role] ?? 5) - (roleOrder[b.role] ?? 5);
    return ro || String(a.label || "").localeCompare(String(b.label || ""));
  });
  renderAgentQueue(list, ST?.running ? ST.state.queued || [] : []);
  if (!list.length) {
    $("#alist").innerHTML = ""; $("#tname").textContent = "No agents yet"; $("#tact").textContent = ""; $("#tag-acts").innerHTML = "";
    $("#holdbar").innerHTML = `<span>They start with the run. Start or resume it from Command Center.</span>`; $("#holdbar").className = "holdbar";
    showTerm(null); return;
  }
  let label = selAgent();
  if (!list.some(a => a.label === label)) label = list[0].label;
  const groups = [];
  for (const a of list) {
    const g = a.team ? teamName(a.team) : (a.role === "plan_critic" ? activeRole("planner") : activeRole(a.role));
    if (!groups.length || groups[groups.length - 1][0] !== g) groups.push([g, []]);
    groups[groups.length - 1][1].push(a);
  }
  const teamWs = {}; if (ST.running) for (const t of ST.state.teams) teamWs[t.id] = t.workstream;
  $("#alist").innerHTML = groups.map(([g, as]) => `<h3>${esc(g)}${as[0].team && teamWs[as[0].team] ? " · " + esc(teamWs[as[0].team]) : ""}</h3>` + as.map(a => {
    const act = ST.running ? agentActivity(a.activity || "idle", a.team) : "", cls = !ST.running || act === "idle" ? "" : /held|waiting|blocked/.test(act) ? "waiting" : "working";
    const harness = kindName[a.kind] || a.kind || "", model = a.model || "";
    const roleLbl = a.role === "explorer"
      ? `${swarmSlotName(a.swarm_slot || (a.label || "").split("-").slice(1).join("-"))}${a.approach ? " · " + a.approach : ""}`
      : (activeRole(a.role));
    const sub = [harness, act].filter(Boolean).join(" · ");
    return `<button class="ag ${a.label === label ? "sel" : ""}" data-agent="${esc(a.label)}" title="${esc([model, harness].filter(Boolean).join(" · "))}"><span class="dot ${cls}"></span>
      <span class="an">${esc(roleLbl)}${a.held !== null && a.held !== undefined ? '<span class="tag">held</span>' : ""}</span>
      ${model ? `<span class="am">${esc(model)}</span>` : ""}
      <span class="aa">${esc(sub)}</span></button>`;
  }).join("")).join("");
  const a = list.find(x => x.label === label);
  $("#tname").textContent = agentTitle(a);
  const turnsAge = !a.headless && a.turns_since_reset > 0
    ? `${a.turns_since_reset} turn${a.turns_since_reset === 1 ? "" : "s"}` : "";
  const activity = agentActivity(a.activity, a.team);
  const roMeta = a.readonly
    ? [a.cross_provider === true ? "independent provider" : a.cross_provider === false ? "same provider as Planner" : "",
       a.turns > 0 ? `${a.turns} review${a.turns === 1 ? "" : "s"}` : "fresh per review"]
    : [turnsAge];
  const headBits = [a.model || "", kindName[a.kind] || a.kind || "",
    ST.running && activity ? `${activity}${activity === a.activity && activity !== "idle" ? ", " + a.min + " min" : ""}` : "",
    ...roMeta].filter(Boolean);
  $("#tact").textContent = headBits.join(" · ");
  $("#tact").title = turnsAge ? `${headBits.join(" · ")} (turns since last context reset)` : headBits.join(" · ");
  $("#tag-acts").innerHTML = a.readonly
    ? (!SNAP ? `<button type="button" class="tool" data-open-settings="plan-critic">Model &amp; settings</button>` : "")
    : (ST.running && !a.headless
      ? `<button class="tool" data-restart="${esc(a.label)}">Reset context</button><button class="tool" data-respawn="${esc(a.label)}">Restart process</button>` : "");
  renderHold(a);
  if (VIEW === "agents") showTerm(a);
  updateHint();
}
function updateHint() {   // when the agent's terminal uses the mouse, a plain drag goes to it, so say how to select
  const t = curTerm, el = $("#thint");
  if (!t) { el.textContent = ""; return; }
  let mouse = false; try { mouse = t.term.modes.mouseTrackingMode !== "none"; } catch (e) {}
  const copy = IS_MAC ? "⌘C" : "Ctrl+Shift+C";
  el.textContent = mouse ? `Hold ${IS_MAC ? "Option" : "Shift"} and drag to select; ${copy} copies.` : `Drag to select; ${copy} copies.`;
}
setInterval(() => { if (VIEW === "agents") updateHint(); }, 1500);
function renderHold(a) {
  const hb = $("#holdbar"), n = OV ? OV.hold_sec : 60;
  if (a.readonly) {
    if (ST.running && a.activity && a.activity !== "idle") {
      hb.className = "holdbar busy";
      hb.innerHTML = `<span>Reviewing the planner’s draft right now (read-only). The planner keeps the final decision.</span>`;
    } else {
      hb.className = "holdbar";
      hb.innerHTML = `<span>Runs as a fresh read-only review before key checkpoints, so it has no live terminal.</span>`;
    }
    return;
  }
  if (!ST.running) { hb.className = "holdbar"; hb.innerHTML = `<span>The loop isn't running, so nothing else types into this agent.</span>`; return; }
  if (a.held === "pinned") { hb.className = "holdbar held";
    hb.innerHTML = `<span class="txt">Held for you until you hand it back. The loop sends it nothing meanwhile.</span><button class="tool" data-release="${esc(a.label)}">Hand back to the loop</button>`; return; }
  if (a.held !== null && a.held !== undefined) { hb.className = "holdbar held";
    hb.innerHTML = `<span class="txt">Held while you type: the loop waits until ${n} s after your last key (${a.held} s left).</span>
      <button class="tool" data-pin="${esc(a.label)}">Keep holding</button><button class="tool" data-release="${esc(a.label)}">Hand back now</button>`; return; }
  if (a.activity && a.activity !== "idle") { hb.className = "holdbar busy";
    hb.innerHTML = `<span>Working on a loop task. What you type goes into that task.</span><button class="tool" data-pin="${esc(a.label)}">Hold its next task</button>`; return; }
  hb.className = "holdbar"; hb.innerHTML = `<span>Typing here holds this agent's next loop task until ${n} s after your last key.</span><button class="tool" data-pin="${esc(a.label)}">Hold it until I hand it back</button>`;
}
function roCritiqueOutcome(outcome) {
  return {
    approved: ["Approved", "ok"],
    revised: ["Plan revised", "ok"],
    revised_partial: ["Some objections overruled", "warn"],
    overruled: ["Planner kept the plan", "warn"],
    revising: ["Planner revising draft", "warn"],
    error_skipped: ["Review unavailable · draft kept", "bad"],
    revision_failed_kept_draft: ["Revision failed · draft kept", "bad"],
  }[outcome] || [outcome ? String(outcome).replace(/_/g, " ") : "Reviewed", ""];
}
function renderReadonlyAgent(el, a) {
  const c = a.latest_critique || null;
  const repo = SEL;
  const fileKey = c && c.file ? `${repo}|${c.file}|${c.checkpoint}|${c.outcome || ""}` : "";
  let cached = fileKey ? RO_PREVIEWS.get(fileKey) : null;
  if (fileKey && !cached && !SNAP) {
    cached = {status: "loading", text: ""};
    RO_PREVIEWS.set(fileKey, cached);
    get(`/api/preview?repo=${encodeURIComponent(repo)}&kind=file&ref=${encodeURIComponent(c.file)}`).then(r => {
      RO_PREVIEWS.set(fileKey, r && r.ok ? {status: "ok", text: String(r.text || "")} : {status: "err", text: ""});
      if (repo === SEL && VIEW === "agents" && selAgent() === a.label) {
        const cur = agentsNow().find(x => x.label === a.label);
        if (cur && !el.hidden) renderReadonlyAgent(el, cur);
      }
    }).catch(() => { RO_PREVIEWS.set(fileKey, {status: "err", text: ""}); });
  }
  const activeHtml = ST.running && a.activity && a.activity !== "idle"
    ? `<div class="ro-card ro-active">
        <div class="ro-card-head"><span class="dot working"></span><strong>${esc(a.activity.replace(/^r/, "R"))}…</strong></div>
        ${(a.active_reasons || []).length ? `<p class="hint">Triggered by: ${esc(a.active_reasons.join(", "))}</p>` : ""}
      </div>` : "";
  let latestHtml = "";
  if (c) {
    const [outLbl, outCls] = roCritiqueOutcome(c.outcome);
    const cpTag = `c${String(c.checkpoint).padStart(2, "0")}`;
    const metaBits = [
      c.model,
      c.cross_provider === false ? "same provider as Planner" : "",
      c.duration_sec != null && c.duration_sec > 0 ? `${Math.round(c.duration_sec)}s` : "",
    ].filter(Boolean).join(" · ");
    const issues = (c.objections || []).map(o => `<li>${esc(teamText(o.concern || ""))}
      ${o.reason ? `<div class="ro-dec"><strong>${o.decision === "overrule" ? "Overruled" : "Revised"}</strong> · ${esc(teamText(o.reason))}</div>` : ""}</li>`).join("");
    const reason = c.error || (!issues && c.summary);
    const reportHtml = c.file
      ? (cached?.status === "ok" && cached.text
          ? `<div class="ro-report"><div class="ro-report-head"><span class="hint">Full critique report</span><button type="button" class="quiet" data-preview-file="${esc(c.file)}">Open file</button></div><div class="prose">${md(cached.text)}</div></div>`
          : cached?.status === "loading"
            ? `<p class="hint">Loading critique report…</p>`
            : `<div class="ro-report-head"><button type="button" class="quiet" data-preview-file="${esc(c.file)}">Open critique file</button></div>`)
      : "";
    latestHtml = `<section class="ro-card">
      <div class="ro-card-head">
        <strong>Latest critique · Checkpoint ${esc(cpTag)}</strong>
        <span class="ro-badge ${outCls}">${esc(outLbl)}</span>
        ${metaBits ? `<span class="hint">${esc(metaBits)}</span>` : ""}
      </div>
      ${(c.trigger_reasons || []).length ? `<p class="hint">Prompted by ${esc(c.trigger_reasons.join(", "))}</p>` : ""}
      ${reason ? `<p class="ro-summary">${esc(teamText(reason))}</p>` : ""}
      ${issues ? `<ol class="ro-issues">${issues}</ol>` : ""}
      ${reportHtml}
    </section>`;
  } else {
    latestHtml = `<section class="ro-card ro-empty">
      <strong>No plan critiques yet</strong>
      <p class="hint">Plan Critic independently reviews the planner’s proposed direction before high-leverage checkpoints — at launch, when entering confirmation, on major shifts or challenged hypotheses, and every third research checkpoint. Its latest critique will appear here.</p>
    </section>`;
  }
  const html = activeHtml + latestHtml;
  if (el.dataset.sig !== html) {
    el.dataset.sig = html;
    el.innerHTML = html;
  }
}
function showTerm(a) {
  for (const t of TERMS.values()) t.el.hidden = true;
  $("#detached").hidden = true;
  const frame = $("#tframe"), ro = $("#agent-ro");
  if (!a) {
    if (ro) ro.hidden = true;
    if (frame) frame.hidden = false;
    curTerm = null; return;
  }
  if (a.readonly || !a.name) {
    if (frame) frame.hidden = true;
    if (ro) { ro.hidden = false; renderReadonlyAgent(ro, a); }
    curTerm = null; return;
  }
  if (ro) ro.hidden = true;
  if (frame) frame.hidden = false;
  const key = SEL + "|" + a.label + "|" + a.name;
  let t = TERMS.get(key);
  if (!t) t = makeTerm(key, a);
  t.el.hidden = false; t.used = Date.now(); curTerm = t;
  requestAnimationFrame(() => { try { t.fit.fit(); } catch (e) {} });
  if (t.exited) showDetached(t, t.exitInfo || {}); else if (t.waiting) showDetached(t, {waiting: true});
  // keep at most four terminals attached; close the oldest hidden ones
  const extra = [...TERMS.values()].filter(x => x !== t).sort((x, y) => x.used - y.used);
  while (TERMS.size > 4 && extra.length) closeTerm(extra.shift());
}
function makeTerm(key, a) {
  const el = document.createElement("div"); el.className = "xhost"; $("#tframe").appendChild(el);
  const term = new Terminal({fontFamily: getComputedStyle(document.body).getPropertyValue("--mono"), fontSize: 13, lineHeight: 1.15,
    cursorBlink: true, scrollback: 5000, theme: THEME, macOptionIsMeta: true, macOptionClickForcesSelection: true, altClickMovesCursor: false,
    allowTransparency: false});
  const fit = new FitAddon.FitAddon(); term.loadAddon(fit); term.open(el);
  try { fit.fit(); } catch (e) {}
  const t = {key, term, fit, el, agent: a, ws: null, exited: false, used: Date.now(), project: SEL, typed: 0};
  term.attachCustomKeyEventHandler(e => {
    if (e.type !== "keydown") return true;
    const k = (e.key || "").toLowerCase(), mod = IS_MAC ? e.metaKey && !e.ctrlKey && !e.altKey : e.ctrlKey && e.shiftKey;
    if (mod && k === "c" && term.hasSelection()) { e.preventDefault(); copyText(term.getSelection()); return false; }
    if (mod && k === "v" && IS_MAC && inWindow()) {   // paste from the Mac clipboard ourselves (and skip WebKit's own paste)
      e.preventDefault(); t.noPasteUntil = Date.now() + 800; human();
      readClipboard().then(text => { if (text) { human(); term.paste(text); } }); return false; }
    if (mod && k === "a") { e.preventDefault(); term.selectAll(); return false; }
    return true;
  });
  el.addEventListener("paste", ev => { if (Date.now() < (t.noPasteUntil || 0)) { ev.preventDefault(); ev.stopImmediatePropagation(); } }, true);
  term.parser.registerOscHandler(52, data => {   // a program in the terminal asking to copy text (herdr, the agent CLIs)
    const b64 = data.slice(data.indexOf(";") + 1);
    if (b64 && b64 !== "?") { try { copyText(new TextDecoder().decode(Uint8Array.from(atob(b64), c => c.charCodeAt(0)))); } catch (e) {} }
    return true;
  });
  // Only real keys and pastes count as typing (and hold the agent). The terminal also sends data by itself,
  // e.g. its answers when the program inside asks for the cursor position or colors, and mouse reports.
  const human = () => { t.humanAt = Date.now(); };
  for (const ev of ["keydown", "paste", "compositionend"]) el.addEventListener(ev, human, true);
  term.onData(d => {
    if (!t.ws || t.ws.readyState !== 1) return;
    t.ws.send(enc.encode(d));
    if (Date.now() - (t.humanAt || 0) < 400) noteTyping(t);
  });
  term.onBinary(d => { if (t.ws && t.ws.readyState === 1) t.ws.send(Uint8Array.from(d, c => c.charCodeAt(0) & 255)); });
  term.onResize(({cols, rows}) => { if (t.ws && t.ws.readyState === 1) t.ws.send(JSON.stringify({t: "resize", cols, rows})); });
  TERMS.set(key, t); connect(t, false);
  return t;
}
function connect(t, takeover) {
  t.exited = false; t.exitInfo = null; t.term.reset();
  if (curTerm === t) $("#detached").hidden = true;
  const qs = new URLSearchParams({t: TOKEN, repo: t.project, name: t.agent.name, label: t.agent.label,
    cols: t.term.cols, rows: t.term.rows, takeover: takeover ? "1" : "0"});
  const ws = new WebSocket(`ws://${location.host}/ws/term?${qs}`); ws.binaryType = "arraybuffer"; t.ws = ws;
  ws.onmessage = (e) => {
    if (typeof e.data === "string") { try { const m = JSON.parse(e.data); if (m.t === "exit") { t.exitInfo = m; } } catch (err) {} return; }
    t.term.write(new Uint8Array(e.data));
  };
  ws.onclose = () => {
    if (t.ws !== ws || t.closing) return;
    const notYet = /not.?found/i.test((t.exitInfo || {}).tail || "") && ST && ST.running && (t.retries || 0) < 20;
    if (notYet) {   // the loop is still starting this agent: try again shortly
      t.retries = (t.retries || 0) + 1; t.waiting = true;
      if (curTerm === t) showDetached(t, {waiting: true});
      setTimeout(() => { if (TERMS.get(t.key) === t && !t.closing) connect(t, false); }, 2000);
      return;
    }
    t.exited = true; t.waiting = false; if (curTerm === t) showDetached(t, t.exitInfo || {});
  };
  ws.onopen = () => setTimeout(() => {   // attached for good: drop the "waiting" overlay
    if (t.ws === ws && ws.readyState === 1 && t.waiting) { t.waiting = false; t.retries = 0; if (curTerm === t) $("#detached").hidden = true; }
  }, 1500);
}
function showDetached(t, m) {
  if (m.waiting) {
    $("#dmsg").textContent = `Waiting for ${agentTitle(t.agent)} to start in herdr…`; $("#dtail").hidden = true;
    $("#takeover").hidden = true; $("#reattach").className = ""; $("#detached").hidden = false; return;
  }
  const tailText = (m.tail || "").trim(), busy = /takeover|already|another|writable|in use/i.test(tailText);
  $("#dmsg").textContent = busy ? `Another window is attached to ${agentTitle(t.agent)}'s terminal.` :
    `Detached from ${agentTitle(t.agent)}. The agent keeps running in herdr.`;
  $("#dtail").textContent = tailText; $("#dtail").hidden = !tailText;
  $("#takeover").hidden = !busy; $("#takeover").className = busy ? "primary" : ""; $("#reattach").className = busy ? "" : "primary";
  $("#detached").hidden = false;
}
function closeTerm(t) { t.closing = true; try { t.ws && t.ws.close(); } catch (e) {} t.term.dispose(); t.el.remove(); TERMS.delete(t.key); }
function noteTyping(t) {   // tell the app (at most every 2 s), which holds the agent's next loop task
  const now = Date.now();
  if (now - (t.typingSent || 0) > 2000) { t.typingSent = now; try { t.ws.send(JSON.stringify({t: "typing"})); } catch (e) {} }
  if (now - t.typed > 10000) { t.typed = now; setTimeout(refreshProject, 700); }
}
new ResizeObserver(() => { if (curTerm && !curTerm.el.hidden) { try { curTerm.fit.fit(); } catch (e) {} } }).observe($("#tframe"));
$("#reattach").onclick = () => { if (curTerm) { $("#detached").hidden = true; connect(curTerm, false); curTerm.term.focus(); } };
$("#takeover").onclick = () => { if (curTerm) { $("#detached").hidden = true; connect(curTerm, true); curTerm.term.focus(); } };
