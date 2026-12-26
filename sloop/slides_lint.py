"""Checks on an Overview Slides deck that don't depend on a model (SLIDES_PLAN.md, Phases 0–3).

`lint_deck()` measures each slide against the deck's rules:
- Failures (blocking in the pipeline after Phase 3 tuning): structure (cover first, `data-section` everywhere,
  divider at category changes on multi-section decks, unique titles & `data-slide-id` matching `storyline.json`),
  section-aware hard word cap (>215 normally, >270 in Technical Explanations / Appendix), raw stat dumps (>10 numbers)
  in Main Story and Technical Explanations, internal IDs, undefined acronyms/hyphenated compounds in Main Story and
  Technical Explanations, and concept teaching order.
- Warnings (advisory): sparse or wordy slides (outside 65–165 normally, 90–220 in Technical Explanations), >6 numbers,
  >2 claim links, undefined terms outside the first two sections, untraced numbers, unqualified proposed/contested
  headlines, filler/AI-tell phrases, and wording-only churn (>1/3 of changed slides).

Thresholds, allowed terms/acronyms, and filler phrases can be edited in `rules/slides-lint.md`.
`deck_text()` is the deck as plain text, slide by slide, for the cold reader and accuracy reviewer."""
from __future__ import annotations

import html as _html
import re
import statistics
from html.parser import HTMLParser
from pathlib import Path

from .prompts import rules_dir
from .util import heading_body, read_text

WORDS_LOW, WORDS_HIGH, WORDS_CAP = 65, 165, 215               # Implementation/Status/Main/Progress/Upcoming content slides
METHOD_WORDS_LOW, METHOD_WORDS_HIGH, METHOD_WORDS_CAP = 90, 220, 270   # Conceptual System & Technical Explanations (richer detail)
HEADLINE_WORDS_WARN, HEADLINE_WORDS_CAP = 11, 15              # Keep titles pithy, intuitive, and conceptual (details go in <p class="sub">)
NUMBERS_MAX, NUMBERS_FAIL_MAX = 6, 10                         # warn above 6; block raw stat dumps (>10) in system/main/method
CLAIM_LINKS_MAX = 2                                           # rules/reporter.md: at most 1–2 claim links per slide
EM_DASHES_MAX = 3
DIVIDER_MIN_SLIDES = 8                                        # small starter decks (<8 slides) warn rather than fail on dividers
MAX_WARNINGS = 25                                             # kept per version in versions.jsonl

SECTION_RE = re.compile(r"<section\b([^>]*)>(.*?)</section\s*>", re.S | re.I)
_ATTR_RE = r"""\b{}\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))"""
# The same names web/deck.js accepts for data-section, so a slide's category is read the way the app reads it.
SECTION_KEYS = {"system", "implementation", "status", "main", "method", "progress", "upcoming", "appendix"}
SECTION_ALIAS = {
    "architecture": "system", "concept": "system", "conceptual": "system",
    "milestones": "implementation", "chronological": "implementation", "impl": "implementation",
    "status-board": "status", "board": "status", "scorecard": "status",
    "story": "main", "overview": "main", "intro": "main", "summary": "main",
    "technical": "method", "tech": "method", "approach": "method", "background": "method",
    "experiments": "progress", "results": "progress", "evidence": "progress", "findings": "progress",
    "future": "upcoming", "roadmap": "upcoming", "next": "upcoming", "plan": "upcoming",
    "extra": "appendix", "backup": "appendix",
}
SECTION_LABELS = {
    "system": "Conceptual System",
    "implementation": "Implementation & Milestones",
    "status": "System Status",
    "main": "Main Story",
    "method": "Technical Explanations",
    "progress": "Progress & Experiments",
    "upcoming": "Upcoming Work",
    "appendix": "Appendix",
}
_CONTINUED_RE = re.compile(r"(?:,\s*continued\b|\(\s*cont(?:inued|\.)?\s*\)|\bpart\s+[2-9]\b)", re.I)

_MATH_RE = re.compile(r"\$\$.*?\$\$|\$[^$\n]+\$|\\\(.*?\\\)|\\\[.*?\\\]", re.S)
_DATE_RE = re.compile(
    r"\b(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{1,2}(?:,\s*\d{4})?\b",
    re.I,
)
# Numbers that only name a part of the deck or the project ("Step 2", "Milestone 6", "Criteria 1–3") aren't data.
_LABEL_RE = re.compile(
    r"\b(?:steps?|pieces?|milestones?|criteri(?:on|a)|phases?|parts?|pivots?|options?|versions?|slides?|teams?|stages?|"
    r"rounds?|figures?|fig\.|tables?|sections?|chapters?|levels?|layers?|gates?|pools?|ranks?)\s+\d+"
    r"(?:\s*(?:[–—-]|to|and|&)\s*\d+)?\b",
    re.I,
)
# Quoted running-example strings (e.g. "The war lasted from 1732 to 17__") carry example years, not data dumps.
_QUOTED_EXAMPLE_YEAR_RE = re.compile(r'["“][^"”\n]{0,80}\b1[0-9]{3}\b[^"”\n]{0,80}["”]')
# A number as a reader sees it: 97%, 1,172, 3.01, 4.4×, 3.36M, "17 of 18", "20/20". Digits inside a name (GPT-2,
# M6, t1, run3) don't count.
_INT = r"(?:\d{1,3}(?:,\d{3})+|\d+)"
_NUM_RE = re.compile(
    rf"(?<![\w.\-/]){_INT}(?:\.\d+)?(?:\s?%|×|[kKMB](?!\w))?(?:\s*(?:of|out of|/)\s*{_INT}(?:\.\d+)?%?)?(?!\w)")
ID_PATTERNS = [
    ("team label", re.compile(r"\bt[1-9]\d?\b")),
    ("directive id", re.compile(r"\b[Dd]\d{3}\b")),
    ("plan id", re.compile(r"\bP\d{3}\b")),
    ("checkpoint id", re.compile(r"\bc\d{2,3}\b")),
    ("question id", re.compile(r"\bq\d{1,3}\b")),
    ("proposal id", re.compile(r"\bmp\d{1,3}\b")),
    ("step number", re.compile(r"\bstep\s*#?\d{3,4}\b", re.I)),
    ("file name", re.compile(r"(?:\b[\w.-]+/)+[\w.-]+\.[A-Za-z]\w{0,4}\b|\b[\w-]+\.(?:py|jsonl?|md|csv|tsv|ya?ml|sh|"
                             r"ipynb|pt|pth|npz|npy|pkl|ckpt|log|toml|cfg)\b")),
    ("commit hash", re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b")),
    ("code name", re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b")),
    ("record id", re.compile(r"\b(?=[a-z0-9-]*\d)[a-z0-9]+(?:-[a-z0-9]+){3,}\b")),
]
_BLOCK = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "div", "tr", "br", "figcaption", "table", "ul", "ol",
          "blockquote", "pre", "dl", "dt", "dd", "figure", "header", "footer", "article"}

_DEFAULT_ACRONYMS = {
    "ai", "ml", "nlp", "llm", "llms", "mlp", "mlps", "gpu", "gpus", "cpu", "cpus", "tpu", "api", "cli", "os", "ui", "ux",
    "html", "css", "svg", "pdf", "png", "jpg", "json", "csv", "tsv", "yaml", "url", "http", "https", "ssh", "pid", "id",
    "ids", "ram", "vram", "gb", "mb", "kb", "tb", "ms", "sec", "fps", "hz", "khz", "mhz", "ghz", "sd", "se", "ci", "iqr",
    "roc", "auc", "mse", "mae", "rmse", "kl", "pca", "svd", "sgd", "adam", "relu", "gelu", "rope", "lora", "gpt", "bert",
    "pytorch", "numpy", "scipy", "huggingface", "qa", "cv", "ok", "vs", "usa", "uk", "eu", "mit",
}
_COMMON_CAPS_WORDS = {
    "in", "of", "to", "on", "at", "by", "or", "as", "is", "it", "no", "so", "if", "an", "we", "up", "do", "be", "go",
    "the", "and", "for", "not", "but", "all", "are", "was", "now", "new", "one", "two", "why", "how", "what", "who",
    "ii", "iii", "iv", "vi", "vii", "viii", "ix", "xi", "xii",
}
_DEFAULT_HYPHENS = {
    "held-out", "out-of-distribution", "in-distribution", "in-range", "out-of-range", "full-range", "full-span",
    "end-to-end", "side-by-side", "step-by-step", "one-by-one", "point-by-point", "byte-for-byte", "head-to-head",
    "from-scratch", "up-to-date", "out-of-date", "built-in", "opt-in", "opt-out", "plug-in", "stand-in", "read-only",
    "pre-registered", "pre-registration", "pre-launch", "pre-trained", "post-hoc", "cross-validated", "cross-validation",
    "low-rank", "high-rank", "full-rank", "single-token", "multi-token", "multi-task", "multi-step", "multi-layer",
    "multi-round", "multi-seed", "non-linear", "non-trivial", "non-overlapping", "non-interventional", "non-blocking",
    "non-zero", "real-world", "real-time", "small-scale", "large-scale", "fine-tuned", "fine-tuning", "zero-shot",
    "few-shot", "one-shot", "one-line", "two-stage", "three-stage", "four-box", "single-file", "two-sided", "one-sided",
    "left-to-right", "top-down", "bottom-up", "high-level", "low-level", "short-term", "long-term", "near-term",
    "well-known", "well-tested", "self-contained", "self-deception", "trade-off", "trade-offs", "follow-up", "follow-ups",
    "subject-verb", "greater-than", "country-capital", "high-to-low", "low-to-high", "lower-confidence", "higher-confidence",
    "opposite-gender", "same-gender", "object-clause", "decision-margin", "direct-path", "later-layer", "frozen-layer",
    "frozen-mlp", "random-direction", "answer-copying", "initially-correct", "feed-forward", "plain-language",
    "plain-words", "title-only", "cold-read", "knife-edge", "rule-fitting", "effect-size", "wording-only",
    "task-specific", "model-level", "code-level", "claim-pill", "high-value", "near-duplicate", "brand-new",
    "hard-coded", "sub-goal", "sub-goals", "mid-run", "mid-way", "re-run", "re-analysis", "re-plan", "fail-closed",
    "single-reviewed", "dual-reviewed", "first-pass", "second-pass", "pure-cpu",
    "late-start", "early-start", "hand-tuned", "small-data", "dual-engine", "no-change", "nothing-changes",
    "same-answer", "near-miss", "near-misses", "stress-tested", "many-valued", "single-valued", "os-level",
}
_DEFAULT_FILLER = [
    "here's the thing", "here's what", "here's why", "the uncomfortable truth is", "it turns out", "let me be clear",
    "the truth is", "i'll say it again", "i'm going to be honest", "full stop", "let that sink in", "make no mistake",
    "at its core", "it's worth noting", "at the end of the day", "when it comes to", "in a world where", "in today's",
    "the reality is", "game-changer", "deep dive", "delve into", "delve deeper", "rich tapestry", "testament to",
    "in this section we'll", "let me walk you through", "plot twist", "spoiler alert",
    "the implications are significant", "the stakes are high", "the reasons are structural",
]
_ANTITHESIS_RE = re.compile(r"\bnot\s+(?:just|only|merely)\s+[^.!?\n]{2,45},\s*but\b", re.I)
_QUALIFIER_RE = re.compile(
    r"\b(?:early|initial|preliminary|proposed|contested|open|unverified|unchecked|candidate|pending|diagnostic|"
    r"hypothesis|hypotheses|awaiting|risk|uncertain|unresolved|could|may|might|needs?|check|under\s+review|"
    r"not\s+yet|tentative|why|whether|still)\b|\?",
    re.I,
)
_ACRONYM_RE = re.compile(r"\b([A-Z]{2,6})s?\b")
_HYPHEN_RE = re.compile(r"\b([A-Za-z]{2,}(?:-[A-Za-z]{2,}){1,3})\b")
_INTRO_ACRONYM_RE = re.compile(r"[A-Za-z][A-Za-z0-9\s–-]{3,65}\(\s*([A-Z][A-Z0-9]{1,6})s?\s*\)")


def load_lint_rules() -> dict:
    """Load editable thresholds, allowed terms/acronyms, and filler phrases from `rules/slides-lint.md`."""
    cfg_d = {
        "words_low": WORDS_LOW, "words_high": WORDS_HIGH, "words_cap": WORDS_CAP,
        "method_words_low": METHOD_WORDS_LOW, "method_words_high": METHOD_WORDS_HIGH, "method_words_cap": METHOD_WORDS_CAP,
        "headline_words_warn": HEADLINE_WORDS_WARN, "headline_words_cap": HEADLINE_WORDS_CAP,
        "numbers_max": NUMBERS_MAX, "numbers_fail_max": NUMBERS_FAIL_MAX, "claim_links_max": CLAIM_LINKS_MAX,
        "em_dashes_max": EM_DASHES_MAX, "divider_min_slides": DIVIDER_MIN_SLIDES,
        "acronyms": set(_DEFAULT_ACRONYMS),
        "hyphens": set(_DEFAULT_HYPHENS),
        "filler": list(_DEFAULT_FILLER),
    }
    raw = read_text(rules_dir() / "slides-lint.md")
    if not raw.strip():
        return cfg_d
    raw = re.sub(r"<!--.*?-->", "", raw, flags=re.S)
    th = heading_body(raw, "Thresholds")
    for ln in th.splitlines():
        m = re.match(r"^\s*[-*]\s*([a-z_]+)\s*:\s*(\d+)\s*$", ln.strip(), re.I)
        if m and m.group(1).lower() in cfg_d:
            cfg_d[m.group(1).lower()] = int(m.group(2))
    ac = heading_body(raw, "Allowed acronyms")
    if ac.strip():
        parsed_ac = set()
        for ln in ac.splitlines():
            s = re.sub(r"^\s*[-*]\s*", "", ln).strip()
            for tok in re.split(r"[,;]+", s):
                t = tok.strip().rstrip(".").lower()
                if t:
                    parsed_ac.add(t)
        if parsed_ac:
            cfg_d["acronyms"] = parsed_ac
    hy = heading_body(raw, "Allowed hyphenated words")
    if hy.strip():
        parsed_hy = set()
        for ln in hy.splitlines():
            s = re.sub(r"^\s*[-*]\s*", "", ln).strip()
            for tok in re.split(r"[,;]+", s):
                t = tok.strip().lower()
                if t:
                    parsed_hy.add(t)
        if parsed_hy:
            cfg_d["hyphens"] = parsed_hy
    fl = heading_body(raw, "Filler phrases")
    if fl.strip():
        parsed_fl = []
        for ln in fl.splitlines():
            s = re.sub(r"^\s*[-*]\s*", "", ln).strip().strip('"').strip("'").lower()
            if s:
                parsed_fl.append(s)
        if parsed_fl:
            cfg_d["filler"] = parsed_fl
    return cfg_d


def _attr(attrs: str, name: str) -> str:
    m = re.search(_ATTR_RE.format(re.escape(name)), attrs or "", re.I)
    return _html.unescape(next((g for g in m.groups() if g is not None), "")) if m else ""


def section_key(raw: str) -> str:
    """A slide's category as web/deck.js reads its data-section: 'main', 'method', … or a custom slug ('' if none)."""
    s = str(raw or "").strip()
    if not s:
        return ""
    slug = re.sub(r"[^a-z0-9]+", "-", s.split(":", 1)[0].strip().lower()).strip("-")
    return slug if slug in SECTION_KEYS else SECTION_ALIAS.get(slug, slug or "other")


def section_label(raw: str) -> str:
    s = str(raw or "").strip()
    if ":" in s and s.split(":", 1)[1].strip():
        return s.split(":", 1)[1].strip()
    k = section_key(s)
    return SECTION_LABELS.get(k, k)


class _SlideText(HTMLParser):
    """One slide's visible text: its title (first h1/h2), subtitle (p.sub), body lines, the labels inside its
    drawings, its images and its claim links."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title, self.sub, self.lines, self.labels, self.images = "", "", [], [], []
        self.claim_links, self.links = 0, []
        self._buf, self._cap, self._svg, self._skip, self._svgtext = [], None, 0, 0, None
        self._title_done = False

    def _flush(self):
        line = " ".join("".join(self._buf).split())
        self._buf = []
        if not line:
            return
        if self._cap == "title" and not self._title_done:
            self.title, self._title_done = line, True
        elif self._cap == "sub" and not self.sub:
            self.sub = line
        else:
            self.lines.append(line)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("script", "style"):
            self._skip += 1
            return
        if tag == "svg":
            self._svg += 1
            return
        if self._svg:
            if tag in ("text", "tspan") and self._svgtext is None:
                self._svgtext = []
            return
        if tag in _BLOCK:
            self._flush()
            self._cap = None
            if tag in ("h1", "h2") and not self._title_done:
                self._cap = "title"
            elif tag == "p" and "sub" in (a.get("class") or "").split() and not self.sub:
                self._cap = "sub"
            elif tag in ("h3", "h4"):
                self._buf.append("### ")
            elif tag == "li":
                self._buf.append("- ")
        elif tag in ("td", "th"):
            self._buf.append(" | ")
        elif tag == "img":
            self.images.append(a.get("src") or "")
        if tag == "a":
            href = a.get("href") or ""
            if href.startswith("#claim-"):
                self.claim_links += 1
            if href.startswith("#"):
                self.links.append(href[1:])
        if tag in ("span", "b", "strong", "em", "i", "code", "small", "a"):
            self._buf.append(" ")   # a label set off by styling ("Running example") isn't glued to the next word

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        if tag == "svg":
            self._svg = max(0, self._svg - 1)
            return
        if self._svg:
            if tag == "text" and self._svgtext is not None:
                lab = " ".join("".join(self._svgtext).split())
                if lab:
                    self.labels.append(lab)
                self._svgtext = None
            return
        if tag in _BLOCK:
            self._flush()
            self._cap = None
        elif tag in ("span", "b", "strong", "em", "i", "code", "small", "a"):
            self._buf.append(" ")

    def handle_data(self, data):
        if self._skip:
            return
        if self._svg:
            if self._svgtext is not None:
                self._svgtext.append(data)
            return
        self._buf.append(data)

    def close(self):
        super().close()
        self._flush()


_STEPS_RE = re.compile(r"<div\b[^>]*\bclass\s*=\s*[\"'][^\"']*\bsteps\b[^\"']*[\"'][^>]*>(.*?)</div\s*>", re.S | re.I)


def parse_slides(deck_html: str) -> list:
    """The deck's slides: [{n, id, title, section, kind, text parts…}], in order. Titles follow
    split_slides() (the first h1/h2, else "Slide N")."""
    out = []
    for i, m in enumerate(SECTION_RE.finditer(str(deck_html or "")), 1):
        attrs, inner = m.group(1), m.group(2)
        classes = _attr(attrs, "class").split()
        steps = []   # the kit's steps strip ("1. Screen sites", "2. Find directions"): words, but not data

        def _steps(sm):
            sp = _SlideText()
            sp.feed(sm.group(1).replace("</span>", "</span> · "))
            sp.close()
            steps.append(" ".join([*sp.lines, sp.title, sp.sub]).strip(" ·"))
            return ""
        inner = _STEPS_RE.sub(_steps, inner)
        p = _SlideText()
        p.feed(inner)
        p.close()
        kind = "cover" if "cover" in classes else "divider" if "divider" in classes else "content"
        sid = re.sub(r"[^a-z0-9_-]", "", _attr(attrs, "data-slide-id").strip().lower())[:64]
        out.append({
            "n": i, "id": sid, "title": p.title or f"Slide {i}", "has_title": bool(p.title),
            "section_raw": _attr(attrs, "data-section"), "kind": kind,
            "sub": p.sub, "lines": p.lines, "steps": [s for s in steps if s], "labels": p.labels, "images": p.images,
            "claim_links": p.claim_links, "links": p.links,
        })
    return out


def _visible(s: dict) -> str:
    return " ".join([s["title"] if s["has_title"] else "", s["sub"], *s["lines"]])


def count_words(text: str) -> int:
    return len([w for w in re.sub(r"[|#-]+(?=\s)", " ", text).split() if re.search(r"\w", w)])


def find_numbers(text: str) -> list:
    t = _QUOTED_EXAMPLE_YEAR_RE.sub(" ", text)
    t = _DATE_RE.sub(" ", t)
    t = _LABEL_RE.sub(" ", _MATH_RE.sub(" ", t))
    return [" ".join(x.split()) for x in _NUM_RE.findall(t)]


def find_ids(text: str) -> list:
    """Internal names a reader shouldn't meet: [(kind, example)], one per distinct example."""
    t = _MATH_RE.sub(" ", text)
    out, seen = [], set()
    for kind, rx in ID_PATTERNS:
        for x in rx.findall(t):
            x = x if isinstance(x, str) else x[0]
            if x and x not in seen:
                seen.add(x)
                out.append((kind, x))
    return out


def _ex(items: list, k: int = 3) -> str:
    items = [str(x) for x in items]
    return ", ".join(items[:k]) + (f" (+{len(items) - k} more)" if len(items) > k else "")


def _known_term_sets(rules: dict, glossary=None, storyline: dict = None, story_text: str = "",
                     extra_terms: str = "") -> tuple:
    """Build (known_acronyms_lower, known_hyphens_lower) from lint rules, glossary, story.md, OBJECTIVE.md Terms, and storyline."""
    ac = set(rules["acronyms"]) | set(_COMMON_CAPS_WORDS)
    hy = set(rules["hyphens"])
    texts = []
    if isinstance(glossary, dict):
        for t in glossary.get("terms") or []:
            if isinstance(t, dict) and t.get("term"):
                texts.append(str(t["term"]))
                texts.append(str(t.get("definition") or ""))
    elif isinstance(glossary, (list, tuple, set)):
        for t in glossary:
            if isinstance(t, dict) and t.get("term"):
                texts.append(str(t["term"]))
                texts.append(str(t.get("definition") or ""))
            elif isinstance(t, str):
                texts.append(t)
    if story_text:
        texts.append(heading_body(story_text, "Terms"))
    if extra_terms:
        texts.append(extra_terms)
    if isinstance(storyline, dict):
        for c in storyline.get("concepts") or []:
            if isinstance(c, dict):
                if c.get("id"):
                    hy.add(str(c["id"]).strip().lower())
                if c.get("label"):
                    texts.append(str(c["label"]))
    for txt in texts:
        low = txt.lower()
        for m in _ACRONYM_RE.findall(txt):
            ac.add(m.lower())
        for m in _HYPHEN_RE.findall(low):
            hy.add(m)
            hy.add(m.rstrip("s"))
        # Single-word glossary entries also authorize compound forms containing that exact lowercase phrase
        clean = low.strip()
        if "-" in clean and " " not in clean:
            hy.add(clean)
    return ac, hy


def _find_undefined_terms(slides: list, rules: dict, glossary=None, storyline: dict = None, story_text: str = "",
                          extra_terms: str = "") -> list:
    """Flag acronyms and hyphenated compounds not in the glossary/rules or taught earlier in the deck.
    Returns [{n, slide, check: 'terms', level: 'fail'|'warn', detail}]."""
    known_ac, known_hy = _known_term_sets(rules, glossary=glossary, storyline=storyline, story_text=story_text,
                                          extra_terms=extra_terms)
    taught_ac, taught_hy = set(), set()
    # Concepts taught on each slide in storyline.json
    sl_teaches = {}
    if isinstance(storyline, dict):
        c_labels = {str(c.get("id") or ""): str(c.get("label") or "") for c in (storyline.get("concepts") or []) if isinstance(c, dict)}
        for idx, s in enumerate(storyline.get("slides") or [], 1):
            if isinstance(s, dict):
                sl_teaches[str(s.get("id") or "")] = [c_labels.get(str(x), str(x)) for x in (s.get("teaches") or [])]
                sl_teaches[idx] = sl_teaches[str(s.get("id") or "")]

    out = []
    for s in slides:
        sec = section_key(s["section_raw"])
        text = _MATH_RE.sub(" ", _visible(s))
        # Register concepts taught by storyline on this slide
        for lbl in (sl_teaches.get(s.get("id") or "") or sl_teaches.get(s["n"]) or []):
            for a in _ACRONYM_RE.findall(lbl):
                taught_ac.add(a.lower())
            for h in _HYPHEN_RE.findall(lbl.lower()):
                taught_hy.add(h)
        # Register acronyms explicitly introduced with their expansion: "Full Name (FN)"
        for a in _INTRO_ACRONYM_RE.findall(text):
            taught_ac.add(a.lower())
        # Register hyphenated terms explicitly defined in prose ("term: ..." or "term — ..." or "called term")
        for line in [s["sub"], *s["lines"]]:
            for hm in re.finditer(r"(?:^|[.;]\s+|called\s+|termed\s+)([A-Za-z]{2,}(?:-[A-Za-z]{2,}){1,3})(?:\s*[:—–]|\s+means\b)", line, re.I):
                taught_hy.add(hm.group(1).lower())

        if s["kind"] != "content":
            continue
        bad = []
        # Skip ALL-CAPS lines (like section badges) when looking for acronyms
        for piece in [s["title"], s["sub"], *s["lines"]]:
            if not piece or piece.isupper():
                continue
            for a in _ACRONYM_RE.findall(piece):
                al = a.lower()
                if al in known_ac or al in taught_ac or re.fullmatch(r"m\d+", al):
                    continue
                if a not in bad:
                    bad.append(a)
        for h in _HYPHEN_RE.findall(text):
            hl = h.lower()
            if hl in known_hy or hl in taught_hy or hl.rstrip("s") in known_hy or hl.rstrip("s") in taught_hy:
                continue
            # Ignore proper-name hyphenations like "GPT-2" (already excluded by alpha-only regex) or "Author-Year"
            parts = hl.split("-")
            # Ignore standard English prefix hyphenations (non-, pre-, post-, multi-, ...) and productive plain suffixes (-free, -only, -based, -valued, -level)
            if parts[0] in ("non", "pre", "post", "multi", "anti", "self", "sub", "semi", "counter", "inter", "intra",
                            "over", "under", "cross", "well", "half", "zero", "one", "two", "three", "four", "five", "six",
                            "single", "double", "mid", "un", "de", "co", "re"):
                continue
            orig_parts = h.split("-")
            if len(parts) == 2 and parts[1] in ("free", "only", "based", "valued", "level"):
                if not orig_parts[0].isupper() or parts[0] in known_ac or parts[0] in taught_ac:
                    continue
            if h not in bad:
                bad.append(h)
        if bad:
            lvl = "fail" if sec in ("system", "main", "method") else "warn"
            out.append({
                "n": s["n"], "slide": s["title"], "check": "terms", "level": lvl,
                "detail": f"Undefined acronym or coined compound (define, replace with plain words, or add to glossary): {_ex(bad, 4)}.",
            })
    return out


def _find_firmness_warnings(slides: list, storyline: dict, rv: dict) -> list:
    """Warn when a slide outside Upcoming/Appendix states a proposed or contested claim without qualification."""
    if not slides or not isinstance(rv, dict) or not rv.get("on"):
        return []
    claims = rv.get("claims") or {}
    findings = rv.get("findings") or {}
    sl_by_id = {}
    if isinstance(storyline, dict):
        for s in storyline.get("slides") or []:
            if isinstance(s, dict) and s.get("id"):
                sl_by_id[str(s["id"]).strip().lower()] = s
    out = []
    for s in slides:
        if s["kind"] != "content":
            continue
        sec = section_key(s["section_raw"])
        if sec in ("upcoming", "appendix"):
            continue
        sl_e = sl_by_id.get(s.get("id") or "")
        refs = list((sl_e or {}).get("evidence") or [])
        for lnk in s.get("links") or []:
            if lnk.startswith("claim-"):
                refs.append("claim:" + lnk[len("claim-"):])
        if not refs:
            continue
        statuses = set()
        for ref in refs:
            rs = str(ref or "").strip()
            if rs.startswith("finding:"):
                f = findings.get(rs.split(":", 1)[1].strip())
                if f:
                    for cid in f.get("claims") or []:
                        if cid in claims and claims[cid].get("status") != "retracted":
                            statuses.add(str(claims[cid].get("status") or "proposed"))
            elif rs.startswith("claim:"):
                c = claims.get(rs.split(":", 1)[1].strip())
                if c and c.get("status") != "retracted":
                    statuses.add(str(c.get("status") or "proposed"))
        if statuses and "supported" not in statuses and statuses <= {"proposed", "contested"}:
            head_and_sub = f"{s['title']} {s['sub']}"
            if not _QUALIFIER_RE.search(head_and_sub):
                st_lbl = "/".join(sorted(statuses))
                out.append({
                    "n": s["n"], "slide": s["title"], "check": "firmness", "level": "warn",
                    "detail": f"Headline rests only on {st_lbl} claim(s) without a qualifier (e.g., 'early', 'contested', 'open').",
                })
    return out


def _find_filler_warnings(slides: list, rules: dict) -> list:
    """Warn on AI-tell phrases, 'not just X, but Y' crutches, and heavy em-dash overuse."""
    phrases = rules.get("filler") or []
    em_max = int(rules.get("em_dashes_max") or EM_DASHES_MAX)
    out = []
    for s in slides:
        if s["kind"] != "content":
            continue
        text = _visible(s)
        low = text.lower()
        hits = []
        for ph in phrases:
            if ph and re.search(rf"(?<!\w){re.escape(ph)}(?!\w)", low):
                hits.append(f'"{ph}"')
        if _ANTITHESIS_RE.search(text):
            hits.append('"not just X, but Y" pattern')
        em_cnt = text.count("—")
        if em_cnt >= em_max:
            hits.append(f"{em_cnt} em dashes")
        if hits:
            out.append({
                "n": s["n"], "slide": s["title"], "check": "filler", "level": "warn",
                "detail": f"Filler or AI-tell phrasing to tighten: {_ex(hits, 3)}.",
            })
    return out


def lint_deck(
    deck_html: str,
    storyline: dict = None,
    diff: dict = None,
    rv: dict = None,
    glossary=None,
    results: list = None,
    story_text: str = "",
    extra_terms: str = "",
) -> dict:
    """Checks on a deck, with severity (`fail` vs `warn`) and counts:
    `{"v": 2, "counts": {...}, "failures": [...], "warnings": [...], "total": N}`
    (`warnings` holds all items sorted failures-first for backward compatibility; `failures` holds blocking items)."""
    from .slides_story import (
        canonical_capabilities_problems,
        capability_title_problems,
        concept_order_problems,
        objective_opening_problems,
        piece_slides_problems,
        trace_numbers,
    )

    rules = load_lint_rules()
    w_low, w_high, w_cap = rules["words_low"], rules["words_high"], rules["words_cap"]
    mw_low, mw_high, mw_cap = rules["method_words_low"], rules["method_words_high"], rules["method_words_cap"]
    hw_warn, hw_cap = rules["headline_words_warn"], rules["headline_words_cap"]
    n_max, n_fail_max = rules["numbers_max"], rules["numbers_fail_max"]
    c_max, div_min = rules["claim_links_max"], rules["divider_min_slides"]

    slides = parse_slides(deck_html)
    items, stats = [], []

    def add(s, check: str, detail: str, level: str = "warn"):
        items.append({
            "n": s["n"] if s else 0,
            "slide": s["title"] if s else "Deck",
            "check": check,
            "level": level,
            "detail": detail,
        })

    if not slides:
        add(None, "structure", "The deck has no <section> slides.", "fail")
    elif slides[0]["kind"] != "cover":
        add(slides[0], "structure", "The first slide isn't the cover (class \"slide cover\").", "fail")

    strict_dividers = len(slides) >= div_min or any(s["kind"] == "divider" for s in slides)
    titles, seen_sids, prev = {}, {}, ""
    for s in slides:
        key = section_key(s["section_raw"])
        if not key:
            add(s, "structure", "No category (data-section).", "fail")
        elif prev and key != prev and s["kind"] != "divider":
            add(s, "structure", f"The category changes to {section_label(s['section_raw'])} without a divider slide.",
                "fail" if strict_dividers else "warn")
        prev = key or prev
        if s.get("id"):
            if s["id"] in seen_sids:
                add(s, "structure", f"Duplicate slide id '{s['id']}' (same as slide {seen_sids[s['id']]}).", "fail")
            else:
                seen_sids[s["id"]] = s["n"]
        if s["kind"] == "content":
            if not s["has_title"]:
                add(s, "structure", "No <h2> title.", "fail")
            elif s["title"] in titles:
                add(s, "structure", f"Same title as slide {titles[s['title']]}: each slide needs a distinct title.", "fail")
            titles.setdefault(s["title"], s["n"])
        if s["has_title"] and s["kind"] in ("cover", "content"):
            tw = count_words(s["title"])
            if tw > hw_cap:
                add(s, "headline", f"Title has {tw} words (over {hw_cap}-word cap): tighten to a pithy conceptual title (3–9 words) and move the detailed claim into <p class=\"sub\">.", "fail")
            elif tw > hw_warn:
                add(s, "headline", f"Title has {tw} words (aim for 3–9 crisp conceptual words; put nuance or caveats in <p class=\"sub\">).", "warn")
            if ";" in s["title"]:
                add(s, "headline", "Avoid semicolons in slide titles; use one pithy conceptual title and put secondary clauses in <p class=\"sub\">.", "warn")
            if _CONTINUED_RE.search(s["title"]):
                add(s, "headline", "Give this slide its own conceptual title instead of 'Continued' / 'Part N'.", "warn")
        text = _visible(s)
        words, nums = count_words(" ".join([text, *s["steps"]])), find_numbers(text)
        ids = find_ids(" ".join([text, *s["steps"], *s["labels"]]))
        if key == "method":
            s_low, s_high, s_cap = mw_low, mw_high, mw_cap
        elif key in ("system", "appendix"):
            s_low, s_high, s_cap = w_low, mw_high, mw_cap
        else:
            s_low, s_high, s_cap = w_low, w_high, w_cap
        stats.append({
            "words": words, "numbers": len(nums), "kind": s["kind"],
            "over_cap": bool(s["kind"] == "content" and words > s_cap),
        })
        if s["kind"] == "content":
            drawn = bool(s["labels"] or s["images"])
            if words > s_cap:
                add(s, "words", f"{words} words, over the {s_cap}-word cap: split it into two slides.", "fail")
            elif words > s_high:
                add(s, "words", f"{words} words (aim for {s_low}–{s_high}).", "warn")
            elif words < s_low and not drawn:
                if key == "method":
                    add(s, "words", f"Only {words} words on a Technical Explanations slide (aim for {s_low}–{s_high} "
                        "so definitions, mechanism, and pass/fail checks are clear).", "warn")
                else:
                    add(s, "words", f"Only {words} words and no drawing or figure (aim for {s_low}–{s_high}; "
                        "flesh out key definitions or why it matters).", "warn")
            if len(nums) > n_fail_max and key in ("system", "main", "method"):
                add(s, "numbers", f"{len(nums)} numbers (stat dump; keep the decisive ones with baselines): "
                    f"{_ex(nums, 5)}.", "fail")
            elif len(nums) > n_max:
                add(s, "numbers", f"{len(nums)} numbers (aim for ≤{n_max} decisive ones, each with its baseline): "
                    f"{_ex(nums, 5)}.", "warn")
        if s["claim_links"] > c_max:
            add(s, "claims", f"{s['claim_links']} claim links (at most {c_max}; the Explorer holds the rest).", "warn")
        if ids:
            add(s, "ids", "Internal names a reader won't know: " + _ex([f"{x} ({k})" for k, x in ids]) + ".", "fail")

    # Storyline id alignment + concept teaching order
    if isinstance(storyline, dict) and storyline.get("slides"):
        if any(s.get("id") for s in slides):
            want_ids = [str(x.get("id") or "").strip().lower() for x in storyline["slides"] if isinstance(x, dict) and x.get("id")]
            have_ids = {s["id"] for s in slides if s.get("id")}
            missing = [x for x in want_ids if x not in have_ids]
            if missing:
                add(None, "structure", f"Slide id(s) from storyline.json missing in HTML: {_ex(missing, 4)}.", "fail")
        for prob in concept_order_problems(storyline):
            add(None, "teaching", prob, "fail")
        obj_errs, obj_warns = objective_opening_problems(storyline)
        for prob in obj_errs:
            add(None, "structure", prob, "fail")
        for prob in obj_warns:
            add(None, "structure", prob, "warn")
        for prob in canonical_capabilities_problems(storyline, rv):
            add(None, "structure", prob, "fail")
        for prob in piece_slides_problems(storyline):
            add(None, "structure", prob, "fail")

    # A slide about one technical capability starts its title with the capability's number (C1, C2, ...)
    beats = {}
    if isinstance(storyline, dict):
        for x in storyline.get("slides") or []:
            if isinstance(x, dict) and x.get("id"):
                beats[str(x["id"]).strip().lower()] = str(x.get("beat") or "")
    cap_slides = [{"id": s["id"], "kind": s["kind"], "beat": beats.get(s["id"], ""),
                   "title": s["title"] if s["has_title"] else ""} for s in slides]
    for i, prob in capability_title_problems(cap_slides, storyline, rv):
        add(slides[i], "headline", prob, "fail")

    # Phase 3 checks: undefined terms, untraced numbers, status firmness, filler/AI tells
    items.extend(_find_undefined_terms(slides, rules, glossary=glossary, storyline=storyline, story_text=story_text,
                                       extra_terms=extra_terms))
    if rv is not None:
        items.extend(trace_numbers(slides, storyline, rv, results=results))
        items.extend(_find_firmness_warnings(slides, storyline, rv))
    items.extend(_find_filler_warnings(slides, rules))

    # Wording-only churn check
    if isinstance(diff, dict):
        all_ch = diff.get("changes") or []
        edited = [c for c in all_ch if c.get("kind") in ("belief", "evidence", "wording")]
        wording = [c for c in edited if c.get("kind") == "wording"]
        if len(edited) >= 3 and len(wording) * 3 > len(edited):
            add(None, "churn", f"{len(wording)} of {len(edited)} changed slides were wording-only edits; leave unchanged slides untouched.", "warn")

    content = [x for x in stats if x["kind"] == "content"]
    checks_all = ("structure", "ids", "teaching", "terms", "headline", "numbers", "words", "claims", "untraced", "firmness", "filler", "churn")
    per = {c: len({w["n"] for w in items if w["check"] == c}) for c in checks_all}
    failures = [w for w in items if w.get("level") == "fail"]
    counts = {
        "slides": len(slides), "content": len(content),
        "failures": len(failures),
        "over_numbers": per["numbers"], "words": per["words"],
        "headline": per["headline"],
        "over_cap": sum(1 for x in content if x.get("over_cap")),
        "ids": per["ids"], "claims": per["claims"],
        "terms": per["terms"], "teaching": len([w for w in items if w["check"] == "teaching"]),
        "untraced": per["untraced"], "firmness": per["firmness"], "filler": per["filler"],
        "churn": len([w for w in items if w["check"] == "churn"]),
        "structure": len([w for w in items if w["check"] == "structure"]),
        "median_words": round(statistics.median([x["words"] for x in content])) if content else 0,
        "median_numbers": round(statistics.median([x["numbers"] for x in content])) if content else 0,
        "max_numbers": max([x["numbers"] for x in content] or [0]),
    }
    order = {"structure": 0, "ids": 1, "teaching": 2, "terms": 3, "headline": 4, "numbers": 5, "words": 6, "firmness": 7,
             "untraced": 8, "claims": 9, "filler": 10, "churn": 11}
    items.sort(key=lambda w: (0 if w.get("level") == "fail" else 1, order.get(w["check"], 99), w["n"]))
    failures = [w for w in items if w.get("level") == "fail"]
    return {"v": 2, "counts": counts, "failures": failures, "warnings": items, "total": len(items)}


def compact_lint(lint: dict) -> dict:
    """What a version's line in versions.jsonl keeps: the counts and the first warnings."""
    if not isinstance(lint, dict):
        return {}
    return {"v": lint.get("v", 2), "counts": lint.get("counts") or {}, "total": lint.get("total", 0),
            "summary": lint_summary(lint),
            "warnings": [dict(w, detail=str(w.get("detail", ""))[:220]) for w in (lint.get("warnings") or [])][:MAX_WARNINGS]}


def lint_summary(lint: dict) -> str:
    """One plain line: "24 slides with more than 4 numbers · 3 with internal names" ('' when nothing's flagged)."""
    c = (lint or {}).get("counts") or {}
    parts = []

    def add(n, one, many):
        if n:
            parts.append(f"{n} {one if n == 1 else many}")
    add(c.get("structure"), "structure problem", "structure problems")
    add(c.get("teaching"), "teaching-order issue", "teaching-order issues")
    add(c.get("ids"), "slide with internal names", "slides with internal names")
    add(c.get("terms"), "slide with undefined terms", "slides with undefined terms")
    add(c.get("headline"), "slide with verbose or clunky title", "slides with verbose or clunky titles")
    add(c.get("over_numbers"), f"slide with more than {NUMBERS_MAX} numbers", f"slides with more than {NUMBERS_MAX} numbers")
    add(c.get("over_cap"), "slide over the word cap", "slides over the word cap")
    add(c.get("firmness"), "slide overstating a proposed/contested claim", "slides overstating proposed/contested claims")
    add(c.get("untraced"), "slide with untraced numbers", "slides with untraced numbers")
    add(c.get("claims"), "slide with too many claim links", "slides with too many claim links")
    add(c.get("filler"), "slide with filler phrasing", "slides with filler phrasing")
    return " · ".join(parts)


def format_lint_feedback(lint: dict, heading: str = "## Automatic checks on the deck", limit: int = 12,
                         only_failures: bool = False) -> str:
    """The checks as a short list for the reporter (or the reviewer). '' when there are none."""
    ws = (lint or {}).get("failures" if only_failures else "warnings") or []
    if not ws:
        return ""
    intro = ("Fix these blocking issues before review:" if only_failures else
             "Code checked the deck against rules you already have (structure, teaching order, undefined terms, "
             "words and decisive numbers per slide, claim links, internal names, and filler). Fix every blocking "
             "item (`[fix]`), and address warnings where the fix makes the slide clearer.")
    L = [heading, intro, ""]
    for w in ws[:limit]:
        where = f"Slide {w['n']} “{w['slide']}”" if w.get("n") else "Deck"
        tag = "[fix] " if w.get("level") == "fail" else ""
        L.append(f"- {tag}**{where}:** {w['detail']}")
    if len(ws) > limit:
        L.append(f"- …and {len(ws) - limit} more of the same kinds.")
    return "\n".join(L)


def deck_headlines(deck_html: str) -> str:
    """Numbered list of slide headlines only, for the cold reader's title-only test."""
    slides = parse_slides(deck_html)
    L = []
    for s in slides:
        sec = section_label(s["section_raw"]) or "Other"
        L.append(f"{s['n']}. [{sec} · {s['kind']}] {s['title']}")
    return "\n".join(L)


def deck_text(deck_html: str, pages=None) -> str:
    """The deck as text, slide by slide: number, category, kind, title, subtitle, body lines, drawing labels,
    images and a count of claim links. The cold reader and reviewer read this instead of raw HTML."""
    slides = parse_slides(deck_html)
    L = []
    for s in slides:
        sec = section_label(s["section_raw"]) or "no category"
        sid_txt = f" · id={s['id']}" if s.get("id") else ""
        L.append(f"--- Slide {s['n']} of {len(slides)} · {sec} · {s['kind']}{sid_txt} ---")
        L.append(f"Title: {s['title']}" if s["has_title"] else "Title: (none)")
        if s["sub"]:
            L.append(f"Subtitle: {s['sub']}")
        if pages is not None and s["n"] not in pages:
            continue
        L += [f"[Steps strip: {x}]" for x in s["steps"]]
        L += s["lines"]
        if s["labels"]:
            L.append("[Drawing; its labels: " + " · ".join(s["labels"][:40]) + "]")
        for src in s["images"][:6]:
            L.append(f"[Figure: {src}]")
        if s["claim_links"]:
            L.append(f"[{s['claim_links']} claim link{'s' if s['claim_links'] != 1 else ''}]")
        L.append("")
    return "\n".join(L).strip() + "\n" if L else ""


def lint_repo_deck(repo: Path, deck_html: str, storyline: dict = None, diff: dict = None) -> dict:
    """Convenience helper running full `lint_deck()` with the project's record, glossary, results, OBJECTIVE Terms, and story.md."""
    from .glossary import glossary_view
    from .record import record_view
    from .slides_story import read_story
    from .util import Paths, jsonl_dicts

    root = Path(repo)
    p = Paths(root)
    rv = record_view(root)
    gloss = glossary_view(root)
    results = jsonl_dicts(p.results)
    obj_terms = heading_body(read_text(p.objective), "Terms")
    return lint_deck(deck_html, storyline=storyline, diff=diff, rv=rv, glossary=gloss, results=results,
                     story_text=read_story(root), extra_terms=obj_terms)
