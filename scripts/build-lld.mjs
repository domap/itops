#!/usr/bin/env node
// Build a shareable, self-contained HTML page and a PDF from a Markdown design doc.
//
//   node scripts/build-lld.mjs [docs/low-level-design.md]
//
// - Mermaid blocks are rendered to SVG with mermaid-cli and inlined (no network needed to view).
// - Code blocks are syntax-highlighted; the page has a sticky table of contents, a cover block,
//   light and dark themes, and print styles (cover page, contents page, page numbers in the PDF).
// - Tooling lives in build/tools (git-ignored). First run:
//     mkdir -p build/tools && cd build/tools && echo '{"private":true}' > package.json \
//       && npm i marked@14.1.4 highlight.js@11.10.0 puppeteer@23.11.1
// Output: docs/<name>.html and docs/<name>.pdf

import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { basename, join, resolve } from "node:path";

const root = resolve(new URL("..", import.meta.url).pathname);
const require = createRequire(join(root, "build/tools/package.json"));
const { Marked } = require("marked");
const hljs = require("highlight.js");
const puppeteer = require("puppeteer");

const src = resolve(root, process.argv[2] ?? "docs/low-level-design.md");
const name = basename(src, ".md");
const work = join(root, "build/docs", name);
rmSync(work, { recursive: true, force: true });
mkdirSync(work, { recursive: true });
// Wrap long sequence messages so wide diagrams grow down, not sideways, and stay readable when scaled.
const mermaidConfig = join(work, "mermaid-config.json");
writeFileSync(mermaidConfig, JSON.stringify({
  theme: "neutral",
  themeVariables: { fontSize: "16px", fontFamily: "Inter, -apple-system, Segoe UI, sans-serif" },
  sequence: { wrap: true, width: 130, actorMargin: 24, boxMargin: 6, messageMargin: 28,
    messageFontSize: 15, actorFontSize: 15, noteFontSize: 14, mirrorActors: false },
  flowchart: { htmlLabels: true, curve: "basis" },
}));

// ---------- front matter
let md = readFileSync(src, "utf8");
const meta = {};
const fm = md.match(/^---\n([\s\S]*?)\n---\n/);
if (fm) {
  for (const line of fm[1].split("\n")) {
    const m = line.match(/^(\w+):\s*(.+)$/);
    if (m) meta[m[1]] = m[2].trim();
  }
  md = md.slice(fm[0].length);
}
const title = (meta.title ?? name).replace(/\s+-\s+/, ": ");

// ---------- mermaid -> inline SVG
let n = 0;
const diagrams = [];
md = md.replace(/```mermaid\n([\s\S]*?)```/g, (_, code) => {
  const i = n++;
  const input = join(work, `diagram-${i}.mmd`);
  const output = join(work, `diagram-${i}.svg`);
  writeFileSync(input, code);
  execFileSync("npx", ["-y", "@mermaid-js/mermaid-cli@11.4.2", "-i", input, "-o", output, "-b", "white", "-c", mermaidConfig, "-q"],
    { stdio: "inherit" });
  diagrams.push(readFileSync(output, "utf8").replace(/<\?xml[^>]*>/, ""));
  return `\n<!--DIAGRAM:${i}-->\n`;
});

// ---------- markdown -> HTML
const slug = (t) => t.toLowerCase().replace(/<[^>]+>/g, "").replace(/[`*]/g, "")
  .replace(/[^a-z0-9\s.-]/g, "").trim().replace(/[\s.]+/g, "-");
const toc = [];
const seen = new Map();
const marked = new Marked({ gfm: true });
marked.use({
  renderer: {
    heading({ tokens, depth }) {
      const text = this.parser.parseInline(tokens);
      let id = slug(text) || "section";
      const count = seen.get(id) ?? 0;
      seen.set(id, count + 1);
      if (count) id += `-${count}`;
      if (depth === 2 || depth === 3) toc.push({ depth, id, text: text.replace(/\s*\([^()]*<code>[^()]*\)\s*$/, "") });
      return `<h${depth} id="${id}"><a class="anchor" href="#${id}" aria-hidden="true">#</a>${text}</h${depth}>\n`;
    },
    code({ text, lang }) {
      const language = (lang ?? "").split(/\s/)[0];
      const html = language && hljs.getLanguage(language)
        ? hljs.highlight(text, { language, ignoreIllegals: true }).value
        : hljs.highlightAuto(text, ["json", "bash", "python", "typescript", "yaml"]).value;
      return `<pre class="code"><code class="hljs">${html}</code></pre>\n`;
    },
    table(token) {
      const head = token.header.map((c) => `<th>${this.parser.parseInline(c.tokens)}</th>`).join("");
      const rows = token.rows.map((r) => `<tr>${r.map((c) => `<td>${this.parser.parseInline(c.tokens)}</td>`).join("")}</tr>`).join("\n");
      return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div>\n`;
    },
  },
});
let body = marked.parse(md);
body = body.replace(/<!--DIAGRAM:(\d+)-->/g, (_, i) => {
  const svg = diagrams[Number(i)];
  const vb = svg.match(/viewBox="[-\d.]+ [-\d.]+ ([\d.]+) ([\d.]+)"/);
  const wide = vb && Number(vb[1]) > 1600;  // would shrink below readable size: scroll instead
  const landscape = wide && Number(vb[1]) / Number(vb[2]) > 1.3;  // wide and short: own landscape page in print
  const tall = vb && Number(vb[2]) > 1400;  // taller than a page: scaled to fit one page in print
  const cls = `${landscape ? " landscape" : ""}${tall ? " tall" : ""}`;
  return wide
    ? `<figure class="diagram wide${cls}">${svg}<span class="hint">Wide diagram: scroll sideways to see all of it.</span></figure>`
    : `<figure class="diagram${cls}">${svg}</figure>`;
});
// A section heading followed directly by a landscape diagram shares its landscape page in print.
body = body.replace(/(<h2[^>]*>[\s\S]*?<\/h2>\n)(<figure class="diagram wide landscape">[\s\S]*?<\/figure>)/g,
  '<section class="landscape-page">$1$2</section>');
// The H1 becomes the cover; drop it from the body.
body = body.replace(/<h1[^>]*>[\s\S]*?<\/h1>\n?/, "");

const tocHtml = toc.map((t) => `<li class="toc-${t.depth}"><a href="#${t.id}">${t.text}</a></li>`).join("\n");
const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");

const css = `
:root {
  --bg: #ffffff; --surface: #f6f7f9; --surface-2: #eef1f5; --text: #1d2330; --muted: #5b6475;
  --border: #dde2ea; --accent: #2f5bd3; --accent-soft: #e8eefc; --code-bg: #f4f6fa;
  --kw: #a626a4; --str: #0b7a3e; --num: #b45309; --attr: #2f5bd3; --comment: #7a8394;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #12151b; --surface: #191d25; --surface-2: #20252f; --text: #e4e7ee; --muted: #9aa3b4;
    --border: #2c3340; --accent: #8aa8ff; --accent-soft: #1f2a44; --code-bg: #171b22;
    --kw: #d38fd6; --str: #7fd19b; --num: #f0b46a; --attr: #8aa8ff; --comment: #7f8899;
  }
}
:root[data-theme="dark"] {
  --bg: #12151b; --surface: #191d25; --surface-2: #20252f; --text: #e4e7ee; --muted: #9aa3b4;
  --border: #2c3340; --accent: #8aa8ff; --accent-soft: #1f2a44; --code-bg: #171b22;
  --kw: #d38fd6; --str: #7fd19b; --num: #f0b46a; --attr: #8aa8ff; --comment: #7f8899;
}
* { box-sizing: border-box; }
html { scroll-padding-top: 16px; }
@media (prefers-reduced-motion: no-preference) { html { scroll-behavior: smooth; } }
body { margin: 0; background: var(--bg); color: var(--text);
  font: 15px/1.6 Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
.layout { display: grid; grid-template-columns: 290px minmax(0, 1fr); max-width: 1320px; margin: 0 auto; }
nav.toc { position: sticky; top: 0; height: 100vh; overflow-y: auto; padding: 28px 18px 40px 24px;
  border-right: 1px solid var(--border); font-size: 13px; }
nav.toc .toc-title { font-weight: 700; text-transform: uppercase; letter-spacing: .06em; font-size: 11px;
  color: var(--muted); margin: 0 0 10px; }
nav.toc ul { list-style: none; margin: 0; padding: 0; }
nav.toc li { margin: 2px 0; }
nav.toc li.toc-3 { padding-left: 14px; font-size: 12.5px; }
nav.toc a { color: var(--muted); text-decoration: none; display: block; padding: 3px 8px; border-radius: 6px; }
nav.toc a:hover, nav.toc a.active { color: var(--accent); background: var(--accent-soft); }
main { padding: 36px 56px 80px; min-width: 0; }
.cover { border: 1px solid var(--border); border-radius: 16px; padding: 32px 36px; margin-bottom: 36px;
  background: linear-gradient(135deg, var(--accent-soft), var(--surface)); }
.cover .eyebrow { color: var(--accent); font-weight: 700; font-size: 12px; letter-spacing: .08em; text-transform: uppercase; }
.cover h1 { margin: 8px 0 14px; font-size: 32px; line-height: 1.2; letter-spacing: -.01em; }
.cover .meta { display: flex; flex-wrap: wrap; gap: 8px; }
.chip { display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 12px;
  background: var(--bg); border: 1px solid var(--border); color: var(--muted); }
.chip b { color: var(--text); font-weight: 600; }
h2 { font-size: 23px; margin: 48px 0 14px; padding-bottom: 8px; border-bottom: 2px solid var(--border); letter-spacing: -.005em; }
h3 { font-size: 18px; margin: 32px 0 10px; }
h4 { font-size: 15.5px; margin: 24px 0 8px; color: var(--accent); }
h2, h3, h4 { position: relative; }
.anchor { position: absolute; left: -20px; color: var(--muted); opacity: 0; text-decoration: none; font-weight: 400; }
h2:hover .anchor, h3:hover .anchor, h4:hover .anchor { opacity: .6; }
a { color: var(--accent); }
p, li { max-width: 80ch; }
code { overflow-wrap: anywhere; font-family: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: .86em;
  background: var(--code-bg); border: 1px solid var(--border); border-radius: 5px; padding: 1px 5px; }
pre.code { background: var(--code-bg); border: 1px solid var(--border); border-radius: 10px;
  padding: 14px 16px; overflow-x: auto; line-height: 1.5; }
pre.code code { border: 0; padding: 0; background: none; font-size: 12.5px; overflow-wrap: normal; }
.hljs-keyword, .hljs-literal, .hljs-built_in { color: var(--kw); }
.hljs-string { color: var(--str); }
.hljs-number { color: var(--num); }
.hljs-attr, .hljs-property, .hljs-title { color: var(--attr); }
.hljs-comment, .hljs-meta { color: var(--comment); font-style: italic; }
.table-wrap { overflow-x: auto; margin: 14px 0 20px; border: 1px solid var(--border); border-radius: 10px; }
table { border-collapse: collapse; width: 100%; font-size: 13.5px; }
th { background: var(--surface-2); text-align: left; font-weight: 600; }
th, td { padding: 8px 12px; border-bottom: 1px solid var(--border); vertical-align: top; }
tr:last-child td { border-bottom: 0; }
tbody tr:nth-child(even) td { background: var(--surface); }
figure.diagram { margin: 18px 0 26px; padding: 18px; background: #fff; border: 1px solid var(--border);
  border-radius: 12px; overflow-x: auto; text-align: center; }
figure.diagram svg { max-width: 100%; height: auto; }
figure.diagram.wide svg { max-width: none !important; width: 1500px; }
figure.diagram .hint { display: block; margin-top: 8px; font-size: 12px; color: #5b6475; }
blockquote { margin: 16px 0; padding: 10px 16px; border-left: 4px solid var(--accent);
  background: var(--accent-soft); border-radius: 0 8px 8px 0; }
hr { border: 0; border-top: 1px solid var(--border); margin: 32px 0; }
.theme-toggle { position: fixed; top: 14px; right: 16px; z-index: 5; border: 1px solid var(--border);
  background: var(--surface); color: var(--text); border-radius: 999px; padding: 6px 12px; font-size: 12px; cursor: pointer; }
.print-only { display: none; }
footer.doc-footer { margin-top: 56px; color: var(--muted); font-size: 12.5px; border-top: 1px solid var(--border); padding-top: 14px; }
@media (max-width: 900px) {
  .layout { display: block; }
  nav.toc { position: static; height: auto; border-right: 0; border-bottom: 1px solid var(--border); padding: 18px 16px; }
  main { padding: 24px 16px 60px; }
  .cover { padding: 22px 18px; }
  .cover h1 { font-size: 25px; }
  .anchor { display: none; }
  .theme-toggle { position: absolute; }
  figure.diagram.wide svg { width: 1100px; }
}
@media print {
  @page { size: A4; margin: 18mm 14mm 18mm 14mm; }
  :root { --bg: #fff; --surface: #f6f7f9; --surface-2: #eef1f5; --text: #1d2330; --muted: #5b6475;
    --border: #dde2ea; --accent: #2f5bd3; --accent-soft: #e8eefc; --code-bg: #f4f6fa; }
  body { font-size: 10.5pt; }
  .layout { display: block; max-width: none; }
  nav.toc, .theme-toggle, .anchor { display: none; }
  main { padding: 0; }
  .print-only { display: block; }
  .cover { min-height: 240mm; display: flex; flex-direction: column; justify-content: center;
    background: none; border: 0; border-left: 6px solid var(--accent); border-radius: 0; padding: 0 0 0 12mm; break-after: page; }
  .cover h1 { font-size: 30pt; }
  .print-toc { break-after: page; }
  .print-toc h2 { border: 0; }
  .print-toc ul { list-style: none; padding: 0; columns: 2; column-gap: 10mm; font-size: 9.5pt; }
  .print-toc li.toc-3 { padding-left: 12px; color: var(--muted); }
  .print-toc a { color: inherit; text-decoration: none; }
  h2 { break-before: page; margin-top: 0; }
  h2, h3, h4 { break-after: avoid; }
  pre.code, figure.diagram, tr { break-inside: avoid; }
  figure.diagram { overflow: visible; }
  figure.diagram.wide svg { width: 100%; }
  @page landscape { size: A4 landscape; margin: 14mm; }
  .landscape-page, figure.diagram.landscape { page: landscape; }
  figure.diagram.landscape { border: 0; padding: 0; margin: 0; }
  figure.diagram.landscape svg { width: auto; max-width: 100%; max-height: 150mm; }
  figure.diagram.tall { border: 0; padding: 0; }
  figure.diagram.tall svg { width: auto !important; max-width: 100%; max-height: 228mm; }
  figure.diagram .hint { display: none; }
  pre.code { white-space: pre-wrap; word-break: break-word; }
  pre.code code { font-size: 8pt; }
  table { font-size: 8.5pt; }
  .table-wrap { overflow: visible; }
  p, li { max-width: none; }
  a { color: inherit; text-decoration: none; }
}`;

const js = `
(function () {
  var root = document.documentElement, btn = document.querySelector(".theme-toggle");
  function label() { btn.textContent = (root.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark" ? "Light mode" : "Dark mode"; }
  try { var t = localStorage.getItem("lld-theme"); if (t) root.dataset.theme = t; } catch (e) {}
  label();
  btn.addEventListener("click", function () {
    var dark = (root.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")) === "dark";
    root.dataset.theme = dark ? "light" : "dark"; label();
    try { localStorage.setItem("lld-theme", root.dataset.theme); } catch (e) {}
  });
  var links = Array.prototype.slice.call(document.querySelectorAll("nav.toc a"));
  var map = {}; links.forEach(function (a) { map[a.getAttribute("href").slice(1)] = a; });
  var obs = new IntersectionObserver(function (es) {
    es.forEach(function (e) {
      if (e.isIntersecting && map[e.target.id]) {
        links.forEach(function (a) { a.classList.remove("active"); });
        map[e.target.id].classList.add("active");
      }
    });
  }, { rootMargin: "0px 0px -75% 0px" });
  document.querySelectorAll("main h2[id], main h3[id]").forEach(function (h) { obs.observe(h); });
})();`;

const built = new Date().toISOString().slice(0, 10);
const html = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(title)}</title>
<style>${css}</style>
</head>
<body>
<button class="theme-toggle" type="button">Dark mode</button>
<div class="layout">
<nav class="toc" aria-label="Contents">
<p class="toc-title">Contents</p>
<ul>${tocHtml}</ul>
</nav>
<main>
<header class="cover">
  <div class="eyebrow">${esc(meta.project ?? "")} · Low-level design</div>
  <h1>${esc(title)}</h1>
  <div class="meta">
    <span class="chip">Version <b>${esc(meta.version ?? "-")}</b></span>
    <span class="chip">Date <b>${esc(meta.date ?? "-")}</b></span>
    <span class="chip">Status <b>${esc(meta.status ?? "-")}</b></span>
  </div>
</header>
<section class="print-toc print-only"><h2>Contents</h2><ul>${tocHtml}</ul></section>
${body}
<footer class="doc-footer">Generated ${built} from <code>${esc(basename(src))}</code>.</footer>
</main>
</div>
<script>${js}</script>
</body>
</html>`;

const htmlOut = join(root, "docs", `${name}.html`);
writeFileSync(htmlOut, html);
console.log(`HTML written to ${htmlOut}`);

// ---------- PDF (headless Chrome)
const chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const browser = await puppeteer.launch({ headless: true, ...(existsSync(chrome) ? { executablePath: chrome } : {}) });
const page = await browser.newPage();
await page.goto(`file://${htmlOut}`, { waitUntil: "load" });
await page.emulateMediaType("print");
const small = "font-size:8px;color:#7a8394;width:100%;padding:0 14mm;font-family:-apple-system,Segoe UI,sans-serif;";
const pdfOut = join(root, "docs", `${name}.pdf`);
await page.pdf({
  path: pdfOut, format: "A4", printBackground: true, preferCSSPageSize: true, displayHeaderFooter: true,
  headerTemplate: `<div style="${small}display:flex;justify-content:space-between"><span>${esc(title)}</span><span>v${esc(meta.version ?? "")}</span></div>`,
  footerTemplate: `<div style="${small}text-align:right">Page <span class="pageNumber"></span> of <span class="totalPages"></span></div>`,
});
await browser.close();
console.log(`PDF written to ${pdfOut}`);
