// The Code tab: read-only repository browser, syntax-highlighted code & diff viewer, and bidirectional
// traceability between project code and scientific claims, findings, experiments, milestones, and steps.
let CD = null, cdRepo = null, cdTreePromise = null, cdNavSeq = 0, cdExplicitNav = false;
let cdFile = null, cdCommit = null, cdContext = null;
let cdFilter = "", cdOpenDirs = new Set(), cdHlRanges = [], cdSelAnchor = 0;
let cdMdRaw = false, cdHistOpen = false;
let cdStats = null, cdStatsRepo = null, cdStatsAt = 0;

const DATA_FILE_RE = /\.(csv|tsv|json|jsonl|npz|npy|parquet|pkl|pt|h5)$/i;

// ── lightweight zero-dependency offline syntax highlighter (line-by-line, safe HTML) ──
const HL_KW = {
  python: new Set("and as assert async await break class continue def del elif else except False finally for from global if import in is lambda None nonlocal not or pass raise return True try while with yield".split(" ")),
  js: new Set("async await break case catch class const continue debugger default delete do else export extends false finally for from function if import in instanceof let new null of return static super switch this throw true try typeof undefined var void while with yield".split(" ")),
  c: new Set("auto bool break case catch char class const continue default delete do double else enum extern false float fn for func go if impl in int interface let long match mut namespace new nil null package pub return self short sizeof static struct switch template this throw true try type typedef typename uint unsigned use var virtual void volatile while".split(" ")),
  sh: new Set("case do done elif else esac fi for function if in local return then until while export set unset".split(" ")),
  sql: new Set("select from where join left right inner outer on group by order limit as and or not in is null count sum avg min max distinct create table insert into update delete values having union case when then else end".split(" ")),
};
const HL_RE = {
  python: /(#.*$)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(@[A-Za-z_]\w*)|(\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|(\b[A-Za-z_]\w*\b)/gm,
  js: /(\/\/.*$|\/\*[\s\S]*?\*\/)|(`(?:\\.|[^`\\])*`|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|(\b[A-Za-z_$][\w$]*\b)/gm,
  c: /(\/\/.*$|\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|(#[A-Za-z_]\w*)|(\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)|(\b[A-Za-z_]\w*\b)/gm,
  sh: /(#.*$)|("(?:\\.|[^"\\])*"|'[^']*')|(\$\{?[A-Za-z_]\w*\}?)|(\b\d+\b)|(\b[A-Za-z_]\w*\b)/gm,
  json: /("(?:\\.|[^"\\])*"(?=\s*:))|("(?:\\.|[^"\\])*")|(\b(?:true|false|null)\b)|(-?\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b)/gm,
  yaml: /(#.*$)|(^[\s-]*[A-Za-z0-9_.-]+(?=\s*:))|("(?:\\.|[^"\\])*"|'[^']*')|(\b(?:true|false|null)\b)|(\b\d+(?:\.\d+)?\b)/gm,
  toml: /(#.*$)|(^\[[^\]]+\])|("(?:\\.|[^"\\])*"|'[^']*')|(\b(?:true|false)\b)|(\b\d+(?:\.\d+)?\b)/gm,
  sql: /(--.*$)|('(?:''|[^'])*'|"(?:\\.|[^"\\])*")|(\b\d+(?:\.\d+)?\b)|(\b[A-Za-z_]\w*\b)/gm,
  css: /(\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\])*"|'[^']*')|(#[0-9a-fA-F]{3,8}\b)|(\b\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms)?\b)/gm,
  html: /(<!--[\s\S]*?-->)|(<\/?[A-Za-z][\w:-]*)|("(?:\\.|[^"\\])*"|'[^']*')/gm,
};
function hlLine(line, lang) {
  const re = HL_RE[lang];
  if (!re || !line) return esc(line || "");
  re.lastIndex = 0;
  let out = "", last = 0, m;
  const kws = HL_KW[lang];
  while ((m = re.exec(line))) {
    if (m.index > last) out += esc(line.slice(last, m.index));
    const tok = m[0];
    let cls = "";
    if (lang === "python") cls = m[1] ? "c" : m[2] ? "s" : m[3] ? "d" : m[4] ? "n" : (m[5] && kws.has(m[5]) ? "k" : "");
    else if (lang === "js") cls = m[1] ? "c" : m[2] ? "s" : m[3] ? "n" : (m[4] && kws.has(m[4]) ? "k" : "");
    else if (lang === "c") cls = m[1] ? "c" : m[2] ? "s" : m[3] ? "d" : m[4] ? "n" : (m[5] && kws.has(m[5]) ? "k" : "");
    else if (lang === "sh") cls = m[1] ? "c" : m[2] ? "s" : m[3] ? "d" : m[4] ? "n" : (m[5] && kws.has(m[5]) ? "k" : "");
    else if (lang === "json") cls = m[1] ? "d" : m[2] ? "s" : m[3] ? "k" : m[4] ? "n" : "";
    else if (lang === "yaml") cls = m[1] ? "c" : m[2] ? "d" : m[3] ? "s" : m[4] ? "k" : m[5] ? "n" : "";
    else if (lang === "toml") cls = m[1] ? "c" : m[2] ? "d" : m[3] ? "s" : m[4] ? "k" : m[5] ? "n" : "";
    else if (lang === "sql") cls = m[1] ? "c" : m[2] ? "s" : m[3] ? "n" : (m[4] && kws.has(m[4].toLowerCase()) ? "k" : "");
    else if (lang === "css") cls = m[1] ? "c" : m[2] ? "s" : m[3] ? "d" : m[4] ? "n" : "";
    else if (lang === "html") cls = m[1] ? "c" : m[2] ? "k" : m[3] ? "s" : "";
    out += cls ? `<span class="tok-${cls}">${esc(tok)}</span>` : esc(tok);
    last = m.index + tok.length;
    if (!tok.length) { re.lastIndex++; }
  }
  if (last < line.length) out += esc(line.slice(last));
  return out;
}

// ── helpers ──
function parseLineSpec(spec) {
  if (!spec) return [];
  if (Array.isArray(spec)) {
    return spec.map(r => Array.isArray(r) ? [+r[0], +(r[1] || r[0])] : [+r, +r]).filter(([a, b]) => a > 0 && b >= a);
  }
  const s = String(spec).replace(/^#?L?/i, "").trim();
  const m = /^(\d+)(?:\s*[-–:]\s*L?(\d+))?$/i.exec(s);
  if (!m) return [];
  const a = +m[1], b = m[2] ? +m[2] : a;
  return a > 0 ? [[Math.min(a, b), Math.max(a, b)]] : [];
}
function isLineHighlighted(n, ranges) {
  for (const [a, b] of ranges || []) if (n >= a && n <= b) return true;
  return false;
}
function fmtRanges(ranges) {
  if (!ranges || !ranges.length) return "";
  return ranges.map(([a, b]) => a === b ? `L${a}` : `L${a}–L${b}`).join(", ");
}
function expandParentsOf(path) {
  const parts = String(path || "").split("/");
  let acc = "";
  for (let i = 0; i < parts.length - 1; i++) {
    acc = acc ? acc + "/" + parts[i] : parts[i];
    cdOpenDirs.add(acc);
  }
}
function fmtSize(n) {
  if (!n && n !== 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function cdCurrent() {
  if (cdCommit) return {kind: "commit", sha: cdCommit.short, title: `commit ${cdCommit.short}`};
  if (cdFile) return {kind: "file", path: cdFile.path, title: cdFile.path, lines: fmtRanges(cdHlRanges)};
  return null;
}
function cdAboutDetail() {
  if (cdCommit) {
    return {
      kind: "other",
      label: `commit ${cdCommit.short} (“${cdCommit.subject || ""}”)`,
      detail: `Commit \`${cdCommit.sha}\` by ${cdCommit.author} (${cdCommit.date}): ${cdCommit.subject}\n\n`
        + (cdCommit.stat ? `Files changed:\n${cdCommit.stat}\n\n` : "")
        + "```diff\n" + String(cdCommit.patch || "").slice(0, 5500) + "\n```",
    };
  }
  if (!cdFile) return null;
  const rangeStr = fmtRanges(cdHlRanges);
  let snippet = "";
  if (cdFile.kind === "file" && cdFile.content) {
    const all = cdFile.content.split("\n");
    if (cdHlRanges.length) {
      const chunks = [];
      for (const [a, b] of cdHlRanges.slice(0, 4)) {
        const s = Math.max(1, a - 2), e = Math.min(all.length, b + 2);
        chunks.push(all.slice(s - 1, e).map((l, idx) => `${s + idx}: ${l}`).join("\n"));
      }
      snippet = chunks.join("\n...\n").slice(0, 5500);
    } else {
      snippet = all.slice(0, 120).map((l, idx) => `${idx + 1}: ${l}`).join("\n").slice(0, 5500);
    }
  }
  const refs = (cdFile.refs || []).map(r => `${r.kind} ${r.id}`).join(", ");
  return {
    kind: "other",
    label: `\`${cdFile.path}\`${rangeStr ? ` (${rangeStr})` : ""}`,
    detail: `File \`${cdFile.path}\`${rangeStr ? ` (highlighted ${rangeStr})` : ""}`
      + (refs ? `\nReferenced by: ${refs}` : "")
      + (cdContext ? `\nOpened in context of: ${cdContext.label}` : "")
      + (snippet ? `\n\n\`\`\`${cdFile.lang || ""}\n${snippet}\n\`\`\`` : ""),
  };
}

// ── unified extensible entry point (Explorer, Feed, Visualization, Markdown links, Global Search) ──
async function openCode({file = "", lines = null, commit = "", contextKind = "", contextId = ""} = {}) {
  if ($("#dlg") && $("#dlg").open) $("#dlg").close();
  if (!SEL) return;
  const seq = ++cdNavSeq;
  cdExplicitNav = true;
  try { setView("code"); } finally { cdExplicitNav = false; }
  await loadCodeTree(false, true);
  if (seq !== cdNavSeq) return;
  if (contextKind && contextId) {
    cdContext = null; cdFile = null; cdCommit = null; cdHlRanges = []; cdHistOpen = false;
    renderCode();
    try {
      const ctx = await get(`/api/code/context?repo=${encodeURIComponent(SEL)}&kind=${encodeURIComponent(contextKind)}&id=${encodeURIComponent(contextId)}`);
      if (seq !== cdNavSeq || !ctx || ctx.ok === false) return;
      cdContext = ctx;
      for (const f of ctx.files || []) expandParentsOf(f.path);
      if (file) {
        await openCodeFile(file, parseLineSpec(lines));
      } else if (ctx.primary_file) {
        await openCodeFile(ctx.primary_file, ctx.primary_lines || []);
      } else if (ctx.primary_commit) {
        await openCodeCommit(ctx.primary_commit);
      } else {
        renderCode();
      }
    } catch (e) { if (seq === cdNavSeq) renderCode(); }
    return;
  }
  if (commit) {
    await openCodeCommit(commit);
    return;
  }
  if (file) {
    await openCodeFile(file, parseLineSpec(lines));
  }
}

function resetCode() {
  cdNavSeq++; cdTreePromise = null;
  CD = null; cdRepo = null; cdFile = null; cdCommit = null; cdContext = null;
  cdFilter = ""; cdOpenDirs = new Set(); cdHlRanges = []; cdSelAnchor = 0; cdMdRaw = false; cdHistOpen = false;
  const el = $("#code"); if (el) el.innerHTML = "";
}

async function loadCodeTree(force = false, skipDefault = false) {
  if (!SEL) return;
  loadCodeStats(force);
  const noDef = skipDefault || cdExplicitNav;
  if (cdTreePromise && !force) { await cdTreePromise; return; }
  if (!force && CD && cdRepo === SEL) {
    if (!noDef && !cdFile && !cdCommit && !cdContext && CD.files.length) await openDefaultCodeFile();
    else renderCode();
    return;
  }
  const repo = SEL, startSeq = cdNavSeq;
  const p = (async () => {
    try {
      const r = await get("/api/code/tree?repo=" + encodeURIComponent(repo));
      if (repo !== SEL || !r || r.ok === false) return;
      if (cdRepo !== repo) {
        cdRepo = repo;
        if (cdNavSeq === startSeq) {
          cdFile = null; cdCommit = null; cdContext = null;
          cdOpenDirs = new Set(); cdHlRanges = []; cdFilter = "";
        }
      }
      CD = r;
      if (!noDef && cdNavSeq === startSeq && !cdFile && !cdCommit && !cdContext && CD.files.length) {
        await openDefaultCodeFile();
      } else {
        renderCode();
      }
    } catch (e) { }
  })();
  cdTreePromise = p;
  try { await p; } finally { if (cdTreePromise === p) cdTreePromise = null; }
}

async function openDefaultCodeFile() {
  if (!CD || !CD.files.length) { renderCode(); return; }
  const saved = store.get("codeFile:" + SEL, "");
  const pick = (saved && CD.files.some(f => f.path === saved) && saved)
    || (CD.files.find(f => /^readme\.md$/i.test(f.path)) || {}).path
    || (CD.files.find(f => !f.path.includes("/") && /\.(py|js|ts|rs|go|sh|md)$/i.test(f.path)) || {}).path
    || CD.files[0].path;
  await openCodeFile(pick, []);
}

async function openCodeFile(path, ranges = []) {
  if (!SEL || !path) return;
  const repo = SEL, seq = ++cdNavSeq;
  cdCommit = null; cdHistOpen = false; cdMdRaw = false;
  cdHlRanges = Array.isArray(ranges) ? ranges : parseLineSpec(ranges);
  cdSelAnchor = cdHlRanges.length ? cdHlRanges[0][0] : 0;
  expandParentsOf(path);
  try {
    const r = await get(`/api/code/file?repo=${encodeURIComponent(repo)}&path=${encodeURIComponent(path)}`);
    if (repo !== SEL || seq !== cdNavSeq) return;
    if (!r || r.ok === false) {
      cdFile = {kind: "error", path, error: (r && r.msg) || "Couldn't open file."};
    } else {
      cdFile = r;
      store.set("codeFile:" + repo, r.path);
      // If opening a file that is in the active context and no explicit ranges were passed, apply its context ranges
      if (!cdHlRanges.length && cdContext && (cdContext.files || []).length) {
        const match = cdContext.files.find(f => f.path === r.path);
        if (match && (match.ranges || []).length) cdHlRanges = match.ranges;
      }
      if (cdHlRanges.length) cdMdRaw = true;
    }
  } catch (e) {
    if (seq !== cdNavSeq) return;
    cdFile = {kind: "error", path, error: e.message || "File not found."};
  }
  renderCode();
  scrollToFirstHighlight();
}

async function openCodeCommit(sha) {
  if (!SEL || !sha) return;
  const repo = SEL, seq = ++cdNavSeq;
  cdFile = null; cdHlRanges = []; cdHistOpen = false;
  try {
    const r = await get(`/api/code/commit?repo=${encodeURIComponent(repo)}&sha=${encodeURIComponent(sha)}`);
    if (repo !== SEL || seq !== cdNavSeq) return;
    if (!r || r.ok === false) {
      cdCommit = {error: (r && r.msg) || "Commit not found.", short: sha.slice(0, 7)};
    } else {
      cdCommit = r;
    }
  } catch (e) {
    if (seq !== cdNavSeq) return;
    cdCommit = {error: e.message || "Commit not found.", short: sha.slice(0, 7)};
  }
  renderCode();
}

function scrollToFirstHighlight() {
  if (!cdHlRanges.length) return;
  const first = cdHlRanges[0][0];
  requestAnimationFrame(() => {
    const row = $(`#code tr[data-ln="${first}"]`);
    if (row) row.scrollIntoView({block: "center"});
  });
}

// ── directory tree builder ──
function buildTree(files) {
  const root = {dirs: new Map(), files: []};
  for (const f of files) {
    const parts = f.path.split("/");
    let node = root;
    for (let i = 0; i < parts.length - 1; i++) {
      const seg = parts[i];
      if (!node.dirs.has(seg)) node.dirs.set(seg, {name: seg, path: parts.slice(0, i + 1).join("/"), dirs: new Map(), files: []});
      node = node.dirs.get(seg);
    }
    node.files.push({name: parts[parts.length - 1], path: f.path});
  }
  return root;
}

function treeNodeHtml(node, ctxPaths, refsMap, filtering) {
  let h = "";
  const dirs = [...node.dirs.values()].sort((a, b) => a.name.localeCompare(b.name));
  for (const d of dirs) {
    const open = filtering || cdOpenDirs.has(d.path);
    h += `<details class="cd-dir" data-dir="${esc(d.path)}"${open ? " open" : ""}>
      <summary>${esc(d.name)}</summary>
      <div class="cd-kids">${treeNodeHtml(d, ctxPaths, refsMap, filtering)}</div>
    </details>`;
  }
  const files = [...node.files].sort((a, b) => a.name.localeCompare(b.name));
  for (const f of files) {
    const sel = cdFile && cdFile.path === f.path;
    const hl = ctxPaths.has(f.path);
    const refs = refsMap[f.path] || [];
    const tip = refs.length ? `Referenced by: ${refs.map(r => r.id).join(", ")}` : f.path;
    h += `<button type="button" class="cd-file${sel ? " sel" : ""}${hl ? " hl" : ""}" data-cd-file="${esc(f.path)}" title="${esc(tip)}">
      <span class="cd-fn">${esc(f.name)}</span>${refs.length ? `<span class="cd-refdot" aria-hidden="true"></span>` : ""}</button>`;
  }
  return h;
}

function contextRailHtml() {
  if (!cdContext) return "";
  const c = cdContext;
  const backBtn = c.kind === "claim" ? `<button type="button" class="link" data-cd-back="claim:${esc(c.id)}">Open in Research Record</button>`
    : c.kind === "experiment" ? `<button type="button" class="link" data-cd-back="exp:${esc(c.id)}">Open in Research Record</button>`
    : c.kind === "milestone" ? `<button type="button" class="link" data-cd-back="ms:${esc(c.id)}">Open in Research Record</button>`
    : c.milestone ? `<button type="button" class="link" data-cd-back="ms:${esc(c.milestone)}">${esc(c.milestone)}</button>` : "";
  const fileBtns = (c.files || []).map(f => {
    const sel = cdFile && cdFile.path === f.path;
    const lns = f.ranges && f.ranges.length ? ` · ${fmtRanges(f.ranges.slice(0, 2))}` : "";
    return `<button type="button" class="cd-ctx-item${sel ? " sel" : ""}" data-cd-ctxfile="${esc(f.path)}">
      <span class="cd-ctx-p">${esc(f.path)}</span>
      <span class="cd-ctx-r">${esc((f.role || "linked") + lns)}</span>
    </button>`;
  }).join("");
  const commitBtns = (c.commits || []).map(cm => {
    const sel = cdCommit && cdCommit.sha === cm.sha;
    return `<button type="button" class="cd-ctx-item${sel ? " sel" : ""}" data-cd-commit="${esc(cm.sha)}">
      <span class="cd-ctx-p"><code>${esc(cm.short)}</code> ${esc(cm.subject || "")}</span>
      <span class="cd-ctx-r">${esc(cm.date || "")}</span>
    </button>`;
  }).join("");
  const empty = !fileBtns && !commitBtns ? `<p class="hint" style="margin:6px 0 0">No code files or commits are linked to this item yet.</p>` : "";
  return `<div class="cd-ctx">
    <div class="cd-ctx-h"><strong>Code for ${esc(teamText(c.label))}</strong>
      <button type="button" class="quiet" id="cd-ctx-clear" title="Clear highlight" aria-label="Clear highlight">×</button></div>
    ${c.summary ? `<div class="cd-ctx-sum">${esc(teamText(c.summary))}</div>` : ""}
    ${backBtn ? `<div class="cd-ctx-back">${backBtn}</div>` : ""}
    ${fileBtns ? `<div class="cd-ctx-lbl">Files</div>${fileBtns}` : ""}
    ${commitBtns ? `<div class="cd-ctx-lbl">Commits</div>${commitBtns}` : ""}
    ${empty}
  </div>`;
}

function refChipHtml(r) {
  if (r.kind === "claim") return `<button type="button" class="link" data-cd-back="claim:${esc(r.id)}">${esc(r.id)}</button>`;
  if (r.kind === "experiment") return `<button type="button" class="link" data-cd-back="exp:${esc(r.id)}">${esc(r.id)}</button>`;
  return `<span>${esc(r.id)}</span>`;
}

function fileViewHtml(f) {
  if (!f) return `<div class="cd-empty"><p class="hint">Choose a file on the left to browse project code.</p></div>`;
  if (f.kind === "error") return `<div class="cd-empty"><p class="busy err">${esc(f.error)}</p></div>`;
  const crumb = f.path.split("/").map((seg, i, arr) => i === arr.length - 1 ? `<strong>${esc(seg)}</strong>` : `<span>${esc(seg)}</span>`).join(`<span class="cd-sep">/</span>`);
  const isData = DATA_FILE_RE.test(f.path);
  const acts = [
    f.markdown ? `<button type="button" class="tool" id="cd-md-toggle">${cdMdRaw ? "Rendered" : "Source"}</button>` : "",
    isData ? `<button type="button" class="tool" data-viz="file" data-vizid="${esc(f.path)}">Visualize</button>` : "",
    (f.commits || []).length ? `<button type="button" class="tool" id="cd-hist-btn">${cdHistOpen ? "Hide history" : `History (${f.commits.length})`}</button>` : "",
    `<button type="button" class="tool" data-ask="code" data-askid="${esc(f.path)}">Ask Advisor${cdHlRanges.length ? ` (${esc(fmtRanges(cdHlRanges.slice(0, 1)))})` : ""}</button>`,
  ].filter(Boolean).join("");

  const refsBar = (f.refs || []).length
    ? `<div class="cd-refs"><span class="hint">Referenced by:</span> ${f.refs.map(refChipHtml).join(`<span class="br-sep">·</span>`)}</div>`
    : "";
  const hlBar = cdHlRanges.length
    ? `<div class="cd-hlbar"><span>Highlighted ${esc(fmtRanges(cdHlRanges))}</span><button type="button" class="quiet" id="cd-hl-clear">Clear</button></div>`
    : "";
  const histBox = cdHistOpen && (f.commits || []).length
    ? `<div class="cd-hist">${f.commits.map(cm => `<button type="button" class="cd-hist-row" data-cd-commit="${esc(cm.sha)}">
        <code>${esc(cm.short)}</code><span class="grow">${esc(cm.subject)}</span><span class="hint">${esc(cm.date)}</span></button>`).join("")}</div>`
    : "";

  let body = "";
  if (f.kind === "image") {
    body = `<div class="cd-img-wrap"><img class="prev-img" alt="${esc(f.path)}" src="${esc(fileUrl(SEL, f.path))}"></div>`;
  } else if (f.kind === "binary") {
    body = `<div class="cd-empty"><p class="hint">Binary file (${esc(fmtSize(f.size))}) — not displayable as source text.${isData ? " Click <strong>Visualize</strong> above to inspect or plot it in Visualization." : ""}</p></div>`;
  } else if (f.markdown && !cdMdRaw) {
    const base = f.path.includes("/") ? f.path.replace(/[^/]*$/, "") : "";
    body = `<div class="cd-md prose">${md(f.content, {repo: SEL, base, verbatim: true})}</div>`;
  } else {
    const lines = String(f.content || "").split("\n");
    const lang = f.lang || "text";
    const rows = lines.map((line, i) => {
      const ln = i + 1;
      const hl = isLineHighlighted(ln, cdHlRanges);
      return `<tr data-ln="${ln}"${hl ? ' class="hl-line"' : ""}><td class="ln" data-cd-ln="${ln}">${ln}</td><td class="lc">${hlLine(line, lang)}</td></tr>`;
    }).join("");
    body = `<div class="cd-code-wrap"><table class="code-tbl"><tbody>${rows}</tbody></table></div>`
      + (f.truncated ? `<p class="hint" style="margin-top:8px">Showing the first 200 KB of this file (${esc(fmtSize(f.size))} total).</p>` : "");
  }

  return `<div class="cd-view">
    <div class="cd-head"><div class="cd-crumb">${crumb}</div><div class="cd-acts">${acts}</div></div>
    ${refsBar}${hlBar}${histBox}${body}
  </div>`;
}

function commitViewHtml(cm) {
  if (cm.error) return `<div class="cd-empty"><p class="busy err">${esc(cm.error)}</p></div>`;
  const filesHtml = (cm.files || []).length
    ? `<div class="cd-cfiles">${cm.files.map(f => `<div class="cd-cf-row">
        <button type="button" class="link" data-cd-cfile="${esc(f.path)}" data-cd-cranges="${esc(JSON.stringify(f.ranges || []))}"><code>${esc(f.path)}</code></button>
        <span class="cd-cf-stat"><span class="da">+${f.added}</span> <span class="dd">-${f.removed}</span></span>
      </div>`).join("")}</div>`
    : "";
  return `<div class="cd-view">
    <div class="cd-head">
      <div class="cd-crumb"><strong>Commit <code>${esc(cm.short)}</code></strong></div>
      <div class="cd-acts"><button type="button" class="tool" data-ask="code" data-askid="commit:${esc(cm.sha)}">Ask Advisor</button></div>
    </div>
    <p class="cd-csubj"><strong>${esc(cm.subject)}</strong> <span class="hint">· ${esc(cm.author)} · ${esc(cm.date)}</span></p>
    ${filesHtml}
    ${diffHtml(cm.patch)}
    ${cm.truncated ? `<p class="hint">Showing the first part of this diff.</p>` : ""}
  </div>`;
}

function renderCode() {
  const box = $("#code");
  if (!box) return;
  if (!SEL || !CD) { box.innerHTML = `<div class="cd-empty"><p class="hint">Loading repository files…</p></div>`; return; }

  const filterEl = $("#cd-filter");
  const hadFilterFocus = filterEl && document.activeElement === filterEl;
  const fA = hadFilterFocus ? filterEl.selectionStart : 0, fB = hadFilterFocus ? filterEl.selectionEnd : 0;

  const q = cdFilter.trim().toLowerCase();
  const list = q ? CD.files.filter(f => f.path.toLowerCase().includes(q)) : CD.files;
  const tree = buildTree(list);
  const ctxPaths = new Set(((cdContext && cdContext.files) || []).map(f => f.path));
  const treeHtml = list.length
    ? treeNodeHtml(tree, ctxPaths, CD.refs || {}, !!q)
    : `<p class="hint" style="margin:10px 8px">No files match “${esc(cdFilter)}”.</p>`;

  const mainHtml = cdCommit ? commitViewHtml(cdCommit) : fileViewHtml(cdFile);
  box.innerHTML = `<div class="cd-wrap"><div class="cd-top" id="cd-top">${codeTopHtml()}</div><div class="xp cd-layout">
    <nav class="xlist cd-rail">
      ${contextRailHtml()}
      <div class="cd-filter-wrap"><input type="search" id="cd-filter" placeholder="Filter files…" value="${esc(cdFilter)}" autocomplete="off"></div>
      <div class="cd-tree">${treeHtml}</div>
      ${CD.truncated ? `<p class="hint" style="margin:8px">Showing first ${CD.files.length} files.</p>` : ""}
    </nav>
    <div class="xdetail cd-main">${mainHtml}</div>
  </div></div>`;

  if (hadFilterFocus && $("#cd-filter")) {
    const inp = $("#cd-filter"); inp.focus();
    try { inp.setSelectionRange(fA, fB); } catch (e) {}
  }
  if (cdFile && cdFile.markdown && !cdMdRaw) {
    const mdBox = box.querySelector(".cd-md");
    if (mdBox) { markTerms(mdBox); if (mdBox.querySelector(".mmd[data-pending]")) drawDiagrams(); }
  }
}

// ── the top line: how much code and disk the project has, and the code cleanup ──
async function loadCodeStats(force = false) {
  const repo = SEL;
  if (!repo || SNAP || (!force && cdStatsRepo === repo && Date.now() - cdStatsAt < 60000)) return;
  cdStatsAt = Date.now();
  try {
    const r = await get("/api/code/stats?repo=" + encodeURIComponent(repo));
    if (repo !== SEL || !r || r.ok === false) return;
    cdStats = r; cdStatsRepo = repo;
    renderCodeTop();
  } catch (e) { cdStatsAt = 0; }
}
const fmtNum = (n) => Number(n || 0).toLocaleString();
function fmtCompact(n) {
  n = Number(n || 0);
  if (n < 1000) return String(n);
  if (n < 10000) return (n / 1000).toFixed(1).replace(/\.0$/, "") + "k";
  return Math.round(n / 1000) + "k";
}
function codeBreakdownParts(bd, exact = false) {
  if (!bd) return [];
  const rows = [
    ["core", "core", "Core"],
    ["experiments", "exp/scripts", "Experiments & scripts"],
    ["tests", "tests", "Tests"],
  ];
  return rows.filter(([k]) => bd[k] && bd[k].lines > 0).map(([k, shortLbl, fullLbl]) => (
    exact
      ? `${fullLbl}: ${fmtNum(bd[k].lines)} lines (${fmtNum(bd[k].files)} ${bd[k].files === 1 ? "file" : "files"})`
      : `${fmtCompact(bd[k].lines)} ${shortLbl}`
  ));
}
function codeTopHtml() {
  const s = cdStatsRepo === SEL ? cdStats : null, parts = [];
  if (s && s.lines != null) {
    const bdShort = codeBreakdownParts(s.breakdown, false);
    const meta = bdShort.length > 1
      ? `(${bdShort.join(" · ")})`
      : `in ${fmtNum(s.files)} ${s.files === 1 ? "file" : "files"}`;
    parts.push(`<strong>${fmtNum(s.lines)}</strong> ${s.lines === 1 ? "line" : "lines"} of code <span class="hint">${esc(meta)}</span>`);
  }
  if (s && s.bytes != null) parts.push(`<strong>${s.partial ? "over " : ""}${esc(fmtBytes(s.bytes))}</strong> on disk`);
  const bdExact = s && codeBreakdownParts(s.breakdown, true);
  const tip = (bdExact && bdExact.length ? bdExact.join(" · ") + ". " : "")
    + "Lines of code: the project's source files in git, not its data, notes, vendored libraries or Sloop's files. "
    + "On disk: everything in the project folder, including git's history and Sloop's files (Clean up storage breaks it down).";
  const stats = s ? `<span class="cd-stats" data-tip="${esc(tip)}">${parts.join(`<span class="br-sep">·</span>`)}</span>` : `<span class="hint">Measuring…</span>`;
  const storage = SNAP ? "" : `<button type="button" class="tool" data-open-storage="1">Clean up storage…</button>`;
  return `${stats}<span class="cd-top-r">${storage}${cleanupCtlHtml()}</span>`;
}
function cleanupRun() {   // how a code cleanup would run: "running", "paused" (it resumes the run), "stopped" (it starts it), or ""
  if (ST && ST.running) return ST.state.phase === "done" ? "" : ST.state.paused ? "paused" : "running";
  const u = (ST && ST.setup) || {};
  return u.run && u.run.phase !== "done" && !u.starting && !u.old_loop ? "stopped" : "";
}
function invalidateCodeCache(reloadNow = false) {
  cdStatsAt = 0; cdStatsRepo = null;
  if (reloadNow) loadCodeTree(true);
  else cdRepo = null;
}
function cleanupCtlHtml() {
  const st = ST && ST.running ? ST.state : null, now = st && st.cleanup && st.cleanup.now;
  const cancelBtn = (kind) => SNAP ? "" : `<button type="button" class="quiet" data-cleanup-cancel="${esc(kind)}">Cancel</button>`;
  if (now?.mode === "refactor") {
    if (now.cancel_requested) return `<span class="hint cd-cl-stat">Cancelling refactor…</span>`;
    const cpStage = st?.checkpoint?.stage || "";
    const full = refactorProgress(now, cpStage);
    const short = now.error ? "Refactor paused" : `Refactoring · ${refactorStages[refactorStage(now, cpStage).index] || "in progress"}`;
    const canCancel = now.stage !== "publish" && now.stage !== "complete";
    return `<span class="hint cd-cl-stat" title="${esc(full)}">${esc(short)}</span>${canCancel ? cancelBtn("refactor") : ""}`;
  }
  if (now && now.status === "running") {
    if (now.cancelled) return `<span class="hint cd-cl-stat" title="Finishing the current step, then ending the cleanup at a checkpoint.">Cancelling cleanup…</span>`;
    const tname = teamName(now.team || "t1");
    return `<span class="hint cd-cl-stat" title="${esc(`${tname} is cleaning up the code. The cleanup ends at the next checkpoint.`)}">${esc(tname)} cleaning up</span>${cancelBtn("running")}`;
  }
  if (now) return `<span class="hint cd-cl-stat" title="Code cleanup asked for: a checkpoint plans it after the teams' current steps.">Cleanup queued</span>${cancelBtn("queued")}`;
  const held = !st && ST && ST.setup && ST.setup.run && ST.setup.run.code_cleanup;
  if (held?.mode === "refactor") return `<span class="hint cd-cl-stat" title="${esc(refactorProgress(held) + ". Resume the run to continue.")}">Refactor paused</span>`;
  if (held) return `<span class="hint cd-cl-stat" title="This run has a code cleanup ${held.status === "running" ? "under way" : "asked for"}. Resume the run to carry it on.">Cleanup ${held.status === "running" ? "paused" : "queued"}</span>`;
  if (SNAP) return "";
  if (!cleanupRun()) return `<span data-tip="A cleanup needs a run that can still resume."><button type="button" class="tool" disabled>Clean up the code…</button></span>`;
  return `<button type="button" class="tool" id="cd-clean-btn">Clean up the code…</button>`;
}
function renderCodeTop() {
  const el = $("#cd-top"), html = codeTopHtml();
  if (el && el.dataset.sig !== html) { el.dataset.sig = html; el.innerHTML = html; }
}
function openCleanupDlg() {
  const how = cleanupRun();
  if (!how) return;
  const st = ST.running ? ST.state : {}, c = st.cleanup || {}, base = c.base, last = c.last, bits = [];
  const lines = cdStatsRepo === SEL && cdStats && cdStats.lines != null ? cdStats.lines : c.size && c.size.lines;
  const bd = cdStatsRepo === SEL && cdStats && cdStats.breakdown ? cdStats.breakdown : c.size && c.size.breakdown;
  const bdShort = codeBreakdownParts(bd, false);
  const since = {cleanup: "after the last cleanup", dismissed: "when you last put a cleanup off"}[base && base.why] || "when this run started";
  if (lines != null) bits.push(`The code has ${fmtNum(lines)} lines` + (bdShort.length > 1 ? ` (${bdShort.join(" · ")})` : "") + (base && base.lines != null ? ` (was ${fmtNum(base.lines)} ${since}).` : "."));
  if (last && last.lines_after != null) bits.push(`The last cleanup, on ${new Date(last.ended * 1000).toLocaleDateString()}, took it from ${fmtNum(last.lines_before)} to ${fmtNum(last.lines_after)} lines.`);
  $("#cl-size").textContent = bits.join(" ");
  $("#cl-size").hidden = !bits.length;
  $("#cleanup-form").reset();
  $("#cl-busy").textContent = "";
  const idle = how !== "running";   // a paused or stopped run: it runs for the cleanup, then pauses unless asked not to
  $("#cleanup-dlg").dataset.idle = idle ? "1" : "";
  $("#cl-after-f").hidden = !idle;
  $("#cl-was").textContent = how === "stopped" ? "The run is stopped, so Sloop starts it for the cleanup" : "The run is paused, so it resumes for the cleanup";
  $("#cl-go").textContent = idle ? "Resume and clean up" : "Start cleanup";
  $("#cleanup-dlg").showModal();
}
$("#cl-cancel")?.addEventListener("click", () => $("#cleanup-dlg").close());
$("#cleanup-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const pick = (name) => (document.querySelector(`#cleanup-form input[name="${name}"]:checked`) || {}).value;
  const idle = !!$("#cleanup-dlg").dataset.idle;   // as the dialog showed it, even if the run changed meanwhile
  const spec = {size: pick("cl-size") || "light", others: pick("cl-others") || "pause", note: $("#cl-note").value.trim()};
  if (idle) spec.after = pick("cl-after") || "pause";
  if (!(ST && ST.running)) {   // no loop to ask: start the run with the cleanup asked for
    $("#cl-busy").textContent = "Starting the run. This can take a minute while herdr starts the agents.";
    const r = await post("/api/start", {repo: SEL, mode: "resume", cleanup: spec});
    if (!r.ok) { $("#cl-busy").textContent = r.msg || "The run didn't start."; return; }
    $("#cleanup-dlg").close();
    toast("Resumed for the cleanup");
    startSig = ""; await refreshAll();
    return;
  }
  $("#cl-busy").textContent = "Asking the loop…";
  const r = await runCmd("cleanup", [JSON.stringify(spec)]);
  if (!r.ok) { $("#cl-busy").textContent = r.msg || "The loop didn't take it."; return; }
  $("#cleanup-dlg").close();
  toast(idle ? "Resumed for the cleanup" : "Cleanup asked for");
  renderCodeTop();
});
document.addEventListener("click", async (e) => {
  const b = e.target.closest("#cd-clean-btn,[data-cleanup-open],[data-cleanup-later]"); if (!b) return;
  if (b.dataset.cleanupLater) {
    const r = await runCmd("cleanup_dismiss");
    if (!r.ok) tell("Couldn't put the cleanup off", `<p>${esc(r.msg || "The loop didn't answer.")}</p>`);
    return;
  }
  openCleanupDlg();
});

// ── events ──
document.addEventListener("click", (e) => {
  // Global extensible handoff: [data-code] from Explorer, Feed, etc.
  const trigger = e.target.closest("[data-code]");
  if (trigger) {
    e.preventDefault(); e.stopPropagation();
    const kind = trigger.dataset.code, id = trigger.dataset.codeid || "";
    if (kind === "file") openCode({file: id, lines: trigger.dataset.codelines || ""});
    else if (kind === "commit") openCode({commit: id});
    else openCode({contextKind: kind, contextId: id});
    return;
  }
  // Clickable relative file links inside Markdown prose (Advisor, Feed, Brief, Explorer)
  const fileLink = e.target.closest("a.file[data-path]");
  if (fileLink) {
    e.preventDefault(); e.stopPropagation();
    openCode({file: fileLink.dataset.path, lines: fileLink.dataset.lines || ""});
    return;
  }
  if (!e.target.closest("#code")) return;

  const ln = e.target.closest("td[data-cd-ln]");
  if (ln) {
    const n = +ln.dataset.cdLn;
    if (e.shiftKey && cdSelAnchor > 0) {
      cdHlRanges = [[Math.min(cdSelAnchor, n), Math.max(cdSelAnchor, n)]];
    } else {
      cdSelAnchor = n;
      cdHlRanges = [[n, n]];
    }
    renderCode();
    return;
  }

  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.cdFile) { openCodeFile(b.dataset.cdFile, []); return; }
  if (b.dataset.cdCtxfile) {
    const match = cdContext && (cdContext.files || []).find(f => f.path === b.dataset.cdCtxfile);
    openCodeFile(b.dataset.cdCtxfile, (match && match.ranges) || []);
    return;
  }
  if (b.dataset.cdCfile) {
    let rgs = []; try { rgs = JSON.parse(b.dataset.cdCranges || "[]"); } catch (err) {}
    openCodeFile(b.dataset.cdCfile, rgs);
    return;
  }
  if (b.dataset.cdCommit) { openCodeCommit(b.dataset.cdCommit); return; }
  if (b.id === "cd-ctx-clear") { cdContext = null; cdHlRanges = []; renderCode(); return; }
  if (b.id === "cd-hl-clear") { cdHlRanges = []; cdSelAnchor = 0; renderCode(); return; }
  if (b.id === "cd-md-toggle") { cdMdRaw = !cdMdRaw; renderCode(); return; }
  if (b.id === "cd-hist-btn") { cdHistOpen = !cdHistOpen; renderCode(); return; }
  if (b.dataset.cdBack) {
    const s = b.dataset.cdBack, sep = s.indexOf(":"), k = s.slice(0, sep), id = s.slice(sep + 1);
    if (k === "claim") openClaim(id);
    else if (k === "exp") openExperiment(id);
    else if (k === "ms") openMilestone(id);
  }
});

document.addEventListener("toggle", (e) => {
  const d = e.target;
  if (d && d.classList && d.classList.contains("cd-dir") && d.dataset.dir) {
    if (d.open) cdOpenDirs.add(d.dataset.dir); else cdOpenDirs.delete(d.dataset.dir);
  }
}, true);

document.addEventListener("input", (e) => {
  if (e.target && e.target.id === "cd-filter") {
    cdFilter = e.target.value;
    renderCode();
  }
});
