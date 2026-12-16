#!/usr/bin/env python3
"""Render README + book/*.md into one reading page: guide.html. Run: build_html.py [project-root].

Languages: English is the base (book/, README.md). Every extra language <lang> lives in book-<lang>/
(same file names as book/) and README.<lang>.md, for example book-ru/ and README.ru.md. All languages
go into the one self-contained guide.html with a Language dropdown in the top bar. Russian is always listed (ALWAYS_LISTED), marked
"not translated yet" until chapters exist. Optional UI texts for a language: book-<lang>/_ui.json.
Reading style: a second dropdown (Paper / Night / Clean). Each style is one CSS block [data-style="x"] plus one
entry in STYLES in the page script plus a style_x string in UI_EN and templates/ui.ru.json.
"""
import sys
import html
import json
import re
import hashlib
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
OUT = ROOT / "guide.html"

UI_EN = {
    "about": "About this book",
    "chapters": "Chapters",
    "notTranslated": "This chapter is not translated yet. You see the English version.",
    "outdated": "The English text changed after this translation was made. Details may differ.",
    "notTranslatedYet": "not translated yet",
    "language": "Language",
    "readingStyle": "Reading style",
    "style_paper": "Paper (warm light)",
    "style_night": "Night (soft dark)",
    "style_clean": "Clean (cool light)",
}
ALWAYS_LISTED = ["ru"]  # listed in the dropdown even before book-<lang>/ exists (marked "not translated yet")
NATIVE = {"en": "English", "ru": "Русский", "de": "Deutsch", "fr": "Français", "es": "Español", "uk": "Українська",
          "pl": "Polski", "pt": "Português", "it": "Italiano", "tr": "Türkçe", "zh": "中文", "ja": "日本語", "ko": "한국어"}
SRC_RE = re.compile(r"^\s*<!--\s*src-sha256:\s*([0-9a-f]{6,64})\s*-->\s*\n?")


def sha12(text_or_bytes):
    data = text_or_bytes if isinstance(text_or_bytes, bytes) else text_or_bytes.encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:12]


def h1(text, default):
    return next((l[2:].strip() for l in text.splitlines() if l.startswith("# ")), default)


def read_md(path):
    """Returns (text without the src-sha256 comment, recorded hash or None)."""
    text = path.read_text(encoding="utf-8")
    m = SRC_RE.match(text)
    return (text[m.end():], m.group(1)) if m else (text, None)


langs = ["en"]
lang_dirs = {}
for d in sorted(ROOT.glob("book-*")):
    if d.is_dir():
        lang_dirs[d.name[5:]] = d
extra_readmes = {p.name[len("README."):-len(".md")]: p for p in ROOT.glob("README.*.md")}
for code in sorted(set(lang_dirs) | set(extra_readmes) | set(ALWAYS_LISTED)):
    langs.append(code)

ui = {"en": dict(UI_EN)}
for code in langs[1:]:
    ui[code] = dict(UI_EN)
    ui_file = ROOT / f"book-{code}" / "_ui.json"
    if ui_file.exists():
        ui[code].update(json.loads(ui_file.read_text(encoding="utf-8")))

readme_en = (ROOT / "README.md").read_text(encoding="utf-8")
chapters = [{"id": "readme", "title": {"en": ui["en"]["about"]}, "md": {"en": readme_en}, "stale": {}}]
for code in langs[1:]:
    p = extra_readmes.get(code)
    if p:
        text, src = read_md(p)
        chapters[0]["md"][code] = text
        chapters[0]["title"][code] = ui[code]["about"]
        if src and src != sha12(readme_en.encode("utf-8")):
            chapters[0]["stale"][code] = True

for path in sorted((ROOT / "book").glob("[0-9][0-9]-*.md")):
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    ch = {"id": path.stem, "title": {"en": h1(text, path.stem)}, "md": {"en": text}, "stale": {}}
    for code, d in lang_dirs.items():
        tp = d / path.name
        if tp.exists():
            ttext, src = read_md(tp)
            ch["md"][code] = ttext
            ch["title"][code] = h1(ttext, ch["title"]["en"])
            if src and src != sha12(raw):
                ch["stale"][code] = True
    chapters.append(ch)

en_ids = {c["id"] for c in chapters}
for code, d in lang_dirs.items():
    for tp in sorted(d.glob("[0-9][0-9]-*.md")):
        if tp.stem not in en_ids:
            print(f"warning: {tp} has no English chapter book/{tp.name}; ignored", file=sys.stderr)

counts = {code: sum(1 for c in chapters if code in c["md"]) for code in langs}
total = len(chapters)
labels = {}
for code in langs:
    name = NATIVE.get(code, code.upper())
    if code == "en":
        labels[code] = name
    elif counts[code] == 0:
        labels[code] = f"{name} ({ui[code]['notTranslatedYet']})"
    else:
        labels[code] = f"{name} ({counts[code]}/{total})"
payload = {"langs": langs, "ui": ui, "chapters": chapters, "labels": labels}
data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
book_titles = {code: h1(c, "Guide").split(" — ")[0].strip()
               for code, c in chapters[0]["md"].items()}
book_title = book_titles["en"]

HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" id="hl-light" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github.min.css">
<link rel="stylesheet" id="hl-dark" href="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/styles/github-dark.min.css" disabled>
<script>
/* Reading styles. To add one: a [data-style="x"] CSS block, an entry here, and a style_x UI string. mode picks the code theme. */
const STYLES = [{ id:"paper", mode:"light" }, { id:"night", mode:"dark" }, { id:"clean", mode:"light" }];
(function () {
  const ids = STYLES.map(s => s.id);
  const sys = () => (window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches) ? "night" : "paper";
  let st = null, explicit = false;
  const m = location.hash.match(/(?:^#|&)style=([\w-]+)/);
  if (m && ids.includes(m[1])) { st = m[1]; explicit = true; }
  if (!st) { try { const v = localStorage.getItem("guide-style"); if (v && ids.includes(v)) { st = v; explicit = true; } } catch (e) {} }
  window.__styleExplicit = explicit;
  document.documentElement.dataset.style = st || sys();
})();
</script>
<style>
/* Default variables = Paper. Each style overrides them in its own block below. */
:root {
  color-scheme:light;
  --bg:#f5efe3; --fg:#3b3732; --muted:#6f675c; --side:#ece5d6; --line:#d9cfba; --accent:#2f5a9e; --on-accent:#fff;
  --icode-bg:#ece1cd; --icode-border:#d3c29f; --icode-fg:#8a3b1f;
  --pre-bg:#efe8d8; --pre-border:#d3c8b0;
  --quote-bg:#eee6d3; --th-bg:#ece3cf; --warn:#f3e4b8; --warnfg:#5a4300; --mermaid-bg:#fffcf5; --mermaid-line:#d9cfba;
  --font-body:Georgia, "Iowan Old Style", "Palatino Linotype", serif; --font-head:-apple-system, system-ui, "Segoe UI", sans-serif;
  --fs:18px; --lh:1.75; --measure:56ch; --para:1.15em;
}
:root[data-style="night"] {
  color-scheme:dark;
  --bg:#1d1f23; --fg:#b8bcc3; --muted:#8a909b; --side:#17191c; --line:#30343b; --accent:#8fb0e8; --on-accent:#14161a;
  --icode-bg:#2a2d33; --icode-border:#40454e; --icode-fg:#e2bd8c;
  --pre-bg:#15171a; --pre-border:#2d3137;
  --quote-bg:#23262b; --th-bg:#25282e; --warn:#38311a; --warnfg:#e3d29b; --mermaid-bg:#cdd0d5; --mermaid-line:#2d3137;
  --font-body:Georgia, "Iowan Old Style", "Palatino Linotype", serif;
  --fs:18px; --lh:1.75; --measure:56ch; --para:1.15em;
}
:root[data-style="clean"] {
  color-scheme:light;
  --bg:#f0f2f4; --fg:#2e333a; --muted:#646b75; --side:#e6e9ed; --line:#d3d8de; --accent:#2a5db0; --on-accent:#fff;
  --icode-bg:#e4e8ee; --icode-border:#c4ccd8; --icode-fg:#9a3d63;
  --pre-bg:#e8ebf0; --pre-border:#cdd3dc;
  --quote-bg:#e7eaef; --th-bg:#e4e8ee; --warn:#f6ecc6; --warnfg:#5a4300; --mermaid-bg:#fafbfc; --mermaid-line:#d3d8de;
  --font-body:-apple-system, "Segoe UI", system-ui, Roboto, "Helvetica Neue", sans-serif; --font-head:-apple-system, "Segoe UI", system-ui, sans-serif;
  --fs:17px; --lh:1.8; --measure:55ch; --para:1.2em;
}
* { box-sizing:border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:var(--fs)/var(--lh) var(--font-body); }
::selection { background:var(--accent); color:var(--on-accent); }
nav { position:fixed; top:0; left:0; bottom:0; width:300px; overflow-y:auto; background:var(--side); border-right:1px solid var(--line); padding:20px 14px; font:14px/1.4 -apple-system, system-ui, sans-serif; }
nav h1 { font-size:15px; margin:0 0 14px; color:var(--muted); text-transform:uppercase; letter-spacing:.06em; }
nav a { display:block; padding:7px 10px; border-radius:6px; color:var(--fg); text-decoration:none; }
nav a:hover { background:var(--line); }
nav a.active { background:var(--accent); color:var(--on-accent); }
nav .toc a { padding:3px 10px 3px 22px; font-size:13px; color:var(--muted); }
#top { position:fixed; top:0; left:300px; right:0; height:48px; z-index:5; display:flex; align-items:center; justify-content:flex-end; gap:10px; padding:0 20px; background:var(--bg); border-bottom:1px solid var(--line); font:14px/1 -apple-system, system-ui, sans-serif; }
#top label { color:var(--muted); }
#top select { font:600 14px/1.2 -apple-system, system-ui, sans-serif; padding:8px 12px; min-width:200px; border:2px solid var(--accent); border-radius:8px; background:var(--bg); color:var(--fg); cursor:pointer; }
#top .grp { display:flex; align-items:center; gap:8px; }
h1,h2,h3,h4 { scroll-margin-top:64px; }
.banner { background:var(--warn); color:var(--warnfg); border:1px solid var(--line); border-radius:8px; padding:10px 14px; margin:0 0 1.4em; font:14px/1.5 -apple-system, system-ui, sans-serif; }
main { margin-left:300px; padding:80px 48px 120px; }
article { max-width:var(--measure); margin:0 auto; }
h1,h2,h3,h4 { font-family:var(--font-head); line-height:1.3; font-weight:650; }
h1 { font-size:1.75em; margin:0 0 .8em; }
h2 { font-size:1.4em; margin:2.6em 0 .8em; border-bottom:1px solid var(--line); padding-bottom:.35em; }
h3 { font-size:1.15em; margin:1.9em 0 .5em; }
h4 { font-size:1em; margin:1.5em 0 .4em; }
article > :first-child { margin-top:0; }
p { margin:0 0 var(--para); }
ul, ol { margin:0 0 var(--para); padding-left:1.5em; }
li { margin:.5em 0; }
li > ul, li > ol { margin:.5em 0 0; }
a { color:var(--accent); text-underline-offset:.15em; }
hr { border:0; border-top:1px solid var(--line); margin:2.2em 0; }
code { font:.9em/1.5 ui-monospace, "SF Mono", Menlo, Consolas, monospace; }
:not(pre) > code { font-size:.9em; background:var(--icode-bg); color:var(--icode-fg); border:1px solid var(--icode-border); padding:2px 6px; border-radius:5px; box-decoration-break:clone; -webkit-box-decoration-break:clone; }
:not(pre) > code.nb { white-space:nowrap; }
pre { background:var(--pre-bg); border:1px solid var(--pre-border); padding:16px 18px; border-radius:8px; overflow-x:auto; margin:1.5em 0; font-size:14.5px; line-height:1.6; }
pre code { padding:0; background:none; border:0; color:inherit; font-size:inherit; }
pre code.hljs { background:none; padding:0; }
table { border-collapse:collapse; display:block; overflow-x:auto; font-size:.9em; line-height:1.55; margin:1.5em 0; }
th,td { border:1px solid var(--line); padding:8px 12px; vertical-align:top; }
th { background:var(--th-bg); text-align:left; font-family:var(--font-head); }
tbody tr:nth-child(even) td { background:color-mix(in srgb, var(--th-bg) 45%, transparent); }
blockquote { margin:1.5em 0; padding:.6em 1.1em; border-left:4px solid var(--accent); background:var(--quote-bg); border-radius:0 8px 8px 0; }
blockquote > :last-child { margin-bottom:0; }
details { background:var(--quote-bg); border:1px solid var(--line); border-radius:8px; padding:10px 16px; margin:1.5em 0; }
details[open] > summary { margin-bottom:.6em; }
summary { cursor:pointer; font-weight:600; font-family:var(--font-head); }
.mermaid { background:var(--mermaid-bg); border:1px solid var(--mermaid-line); color:#2a2d33; border-radius:8px; padding:16px; margin:1.5em 0; text-align:center; white-space:pre; overflow-x:auto; font-family:ui-monospace,monospace; font-size:12px; }
.mermaid svg { white-space:normal; }
@media (min-width: 1100px) { pre { margin-left:-56px; margin-right:-56px; } }
.pager { display:flex; justify-content:space-between; margin-top:60px; font-family:-apple-system, system-ui, sans-serif; }
#menu { display:none; }
@media (max-width: 900px) {
  nav { transform:translateX(-100%); transition:transform .2s; z-index:10; }
  nav.open { transform:none; }
  main { margin-left:0; padding:76px 16px 80px; }
  #top { left:0; }
  #top { gap:6px; padding-right:10px; padding-left:96px; }
  #top .grp { flex:1 1 0; min-width:0; }
  #top select { min-width:0; width:100%; padding:8px 6px; font-size:13px; }
  #top label { display:none; }
  main { padding-top:80px; }
  #menu { display:block; position:fixed; top:8px; left:10px; z-index:11; padding:6px 12px; border-radius:6px; border:1px solid var(--line); background:var(--side); color:var(--fg); }
}
</style>
</head>
<body>
<button id="menu">Chapters</button>
<header id="top"><div class="grp"><label for="style" id="stylelabel">Reading style</label><select id="style" aria-label="Reading style"></select></div><div class="grp"><label for="lang" id="langlabel">Language</label><select id="lang" aria-label="Language"></select></div></header>
<nav id="nav"><h1 id="booktitle">__TITLE__</h1><div id="links"></div></nav>
<main><article id="content"></article></main>
<script src="https://cdnjs.cloudflare.com/ajax/libs/marked/12.0.2/marked.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/highlight.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.9.0/languages/csharp.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/mermaid/10.9.1/mermaid.min.js"></script>
<script>
const BOOK = __DATA__;
const CHAPTERS = BOOK.chapters, LANGS = BOOK.langs, TITLES = __TITLES__;
let lang = "en";
const T = key => (BOOK.ui[lang] && BOOK.ui[lang][key]) || BOOK.ui.en[key];
const esc = s => s.replace(/&/g,"&amp;").replace(/</g,"&lt;");
if (window.mermaid) mermaid.initialize({ startOnLoad:false, theme:"default", securityLevel:"strict" });
const slug = s => s.toLowerCase().replace(/<[^>]+>/g,"").replace(/[^\p{L}\p{N}\s-]/gu,"").trim().replace(/\s+/g,"-");
const renderer = new marked.Renderer();
renderer.heading = (text, level, raw) => `<h${level} id="${slug(raw)}">${text}</h${level}>`;
renderer.code = (code, lang) => lang === "mermaid"
  ? `<div class="mermaid">${code.replace(/</g,"&lt;")}</div>`
  : `<pre><code class="language-${lang || "plaintext"}">${code.replace(/&/g,"&amp;").replace(/</g,"&lt;")}</code></pre>`;
renderer.link = (href, title, text) => {
  const m = href && href.match(/(?:^|\/)(\d\d-[\w-]+)\.md(#.*)?$/);
  if (m) href = "#" + m[1];
  else if (href && /(^|\/)README(\.[\w-]+)?\.md$/.test(href)) href = "#readme";
  return `<a href="${href}">${text}</a>`;
};
marked.use({ renderer, gfm:true });

function chapterTitle(c) { return c.title[lang] || c.title.en; }

function show(id) {
  const ch = CHAPTERS.find(c => c.id === id) || CHAPTERS[0];
  const i = CHAPTERS.indexOf(ch);
  const prev = CHAPTERS[i-1], next = CHAPTERS[i+1];
  const translated = lang === "en" || ch.md[lang] !== undefined;
  const banner = !translated ? `<div class="banner">${esc(T("notTranslated"))}</div>`
    : (lang !== "en" && ch.stale[lang] ? `<div class="banner">${esc(T("outdated"))}</div>` : "");
  document.getElementById("content").innerHTML = banner + marked.parse(translated ? ch.md[lang] || ch.md.en : ch.md.en) +
    `<div class="pager">${prev ? `<a href="#${prev.id}">&larr; ${esc(chapterTitle(prev))}</a>` : "<span></span>"}${next ? `<a href="#${next.id}">${esc(chapterTitle(next))} &rarr;</a>` : ""}</div>`;
  document.querySelectorAll("pre code").forEach(el => hljs.highlightElement(el));
  document.querySelectorAll("#content :not(pre) > code").forEach(el => { if (el.textContent.length <= 32) el.classList.add("nb"); });
  if (window.mermaid) mermaid.run({ querySelector: ".mermaid" }).catch(e => console.error("mermaid", e));
  const toc = [...document.querySelectorAll("#content h2")].map(h => `<a href="#${ch.id}/${h.id}">${h.textContent}</a>`).join("");
  document.getElementById("links").innerHTML = CHAPTERS.map(c =>
    `<a href="#${c.id}" class="${c.id === ch.id ? "active" : ""}">${esc(chapterTitle(c))}</a>` + (c.id === ch.id ? `<div class="toc">${toc}</div>` : "")).join("");
  document.getElementById("booktitle").textContent = TITLES[lang] || TITLES.en;
  document.getElementById("menu").textContent = T("chapters");
  document.documentElement.lang = lang;
  renderLangs();
  renderStyles();
  try { localStorage.setItem("guide-last", location.hash); } catch (e) {}
}

function renderLangs() {
  const sel = document.getElementById("lang");
  sel.innerHTML = LANGS.map(l => `<option value="${l}"${l === lang ? " selected" : ""}>${esc(BOOK.labels[l])}</option>`).join("");
  sel.onchange = () => switchLang(sel.value);
  document.getElementById("langlabel").textContent = T("language");
}

function renderStyles() {
  const sel = document.getElementById("style");
  sel.innerHTML = STYLES.map(s => `<option value="${s.id}"${s.id === curStyle ? " selected" : ""}>${esc(T("style_" + s.id))}</option>`).join("");
  sel.onchange = () => setStyle(sel.value, true);
  document.getElementById("stylelabel").textContent = T("readingStyle");
  sel.setAttribute("aria-label", T("readingStyle"));
  document.getElementById("lang").setAttribute("aria-label", T("language"));
}

let curStyle = document.documentElement.dataset.style;
function applyStyle(id) {
  const st = STYLES.find(s => s.id === id) || STYLES[0];
  curStyle = st.id;
  document.documentElement.dataset.style = st.id;
  document.getElementById("hl-light").disabled = st.mode === "dark";
  document.getElementById("hl-dark").disabled = st.mode !== "dark";
}
function setStyle(id, persist) {
  if (!STYLES.some(s => s.id === id)) return;
  const pos = persist && document.querySelector("#content h1, #content h2") ? readPosition() : null;
  applyStyle(id);
  if (pos) restorePosition(pos);
  if (persist) { window.__styleExplicit = true; try { localStorage.setItem("guide-style", id); } catch (e) {} }
}
if (window.matchMedia) matchMedia("(prefers-color-scheme: dark)").addEventListener("change", e => {
  if (!window.__styleExplicit) setStyle(e.matches ? "night" : "paper", false);
});

function currentId() { return location.hash.slice(1).split("/")[0] || "readme"; }

function readPosition() {
  const hs = [...document.querySelectorAll("#content h1, #content h2, #content h3, #content h4")];
  let idx = -1, off = 0;
  hs.forEach((h, k) => { if (h.getBoundingClientRect().top <= 80) { idx = k; off = 80 - h.getBoundingClientRect().top; } });
  return { idx, off, count: hs.length, ratio: window.scrollY / Math.max(1, document.documentElement.scrollHeight - window.innerHeight) };
}

function restorePosition(p) {
  const hs = [...document.querySelectorAll("#content h1, #content h2, #content h3, #content h4")];
  if (p.idx >= 0 && hs.length === p.count) window.scrollTo(0, hs[p.idx].getBoundingClientRect().top + window.scrollY - 80 + p.off);
  else window.scrollTo(0, p.ratio * Math.max(0, document.documentElement.scrollHeight - window.innerHeight));
}

function switchLang(next) {
  if (next === lang || !LANGS.includes(next)) return;
  const pos = readPosition();
  lang = next;
  try { localStorage.setItem("guide-lang", lang); } catch (e) {}
  history.replaceState(null, "", "#" + currentId());
  show(currentId());
  restorePosition(pos);
}

function route() {
  const [id, anchor] = location.hash.slice(1).split("/");
  show(id);
  document.getElementById("nav").classList.remove("open");
  if (anchor) document.getElementById(anchor)?.scrollIntoView(); else window.scrollTo(0, 0);
}

function applyForcedLang() {
  const m = location.hash.match(/^#((?:(?:lang|style)=[\w-]+[&\/]?)+)(.*)$/);
  if (!m) return false;
  for (const part of m[1].split(/[&\/]/)) {
    const [k, v] = part.split("=");
    if (k === "lang" && LANGS.includes(v)) { lang = v; try { localStorage.setItem("guide-lang", lang); } catch (e) {} }
    if (k === "style") setStyle(v, true);
  }
  history.replaceState(null, "", "#" + m[2]);
  return true;
}

window.addEventListener("hashchange", () => { if (applyForcedLang()) show(currentId()); else route(); });
document.getElementById("menu").onclick = () => document.getElementById("nav").classList.toggle("open");
try { const saved = localStorage.getItem("guide-lang"); if (saved && LANGS.includes(saved)) lang = saved; } catch (e) {}
setStyle(curStyle, false);
applyForcedLang();
if (!location.hash) { try { const last = localStorage.getItem("guide-last"); if (last) history.replaceState(null, "", last); } catch (e) {} }
route();
</script>
</body>
</html>
"""

titles_json = json.dumps(book_titles, ensure_ascii=False).replace("</", "<\\/")
OUT.write_text(HTML.replace("__TITLES__", titles_json).replace("__TITLE__", html.escape(book_title)).replace("__DATA__", data), encoding="utf-8")
print(f"{OUT}: {len(chapters)} sections; languages: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
