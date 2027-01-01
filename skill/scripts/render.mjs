#!/usr/bin/env node
// render: DOM after JS, hidden text, overlays and mobile facts for the SEO audit (DESIGN-v3: render.*, spam.hidden_rendered,
// spam.back_button, ux.interstitial). Reports facts only; the audit decides what is a violation.
//
// Usage: node render.mjs --in urls.json --out DIR [--concurrency 3] [--timeout 20000] [--allow-hosts a.com,b.com:8080] [--allow-private]
//        urls.json = [{"key": "file-safe-key", "url": "https://..."}]
// Writes DIR/<key>.html (DOM after JS) and DIR/<key>.json. Exit: 0 all rendered, 3 some failed, 2 bad arguments / no runtime /
// browser cannot start, 130 or 143 stopped by a signal.
// The allow list holds host:port. Input URLs are always on it (a default port opens both 80 and 443 of the host); --allow-hosts adds
// more (a host without a port = 80 and 443). Addresses that are not public are refused unless --allow-private is given.
// A local filtering proxy enforces both (render-net.mjs), so redirects, websockets and a changed DNS answer cannot escape it.
// No clicks, no typing, no form submits, and scripts may only read: any method but GET, HEAD and OPTIONS is blocked.
// A value cut at LIMITS is named in "truncated"; a page whose DOM or facts are too large ends with an "error".
// Playwright comes from the package.json of this skill (run `npm install` there), or from SEO_PLAYWRIGHT_RUNTIME.

import { createRequire } from 'node:module';
import { statSync, existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { buildAllowList, hostAllowed, makeResolver, SAFE_METHODS, startProxy } from './render-net.mjs';
import { linesFrom, MATCH_MS } from './render-match.mjs';
import { layerKind, pageDom, probe, sameLayer } from './render-probe.mjs';

const SANDBOX_HELPERS = ['/opt/google/chrome/chrome-sandbox', '/usr/lib/chromium/chrome-sandbox'];
const RUNTIME = process.env.SEO_PLAYWRIGHT_RUNTIME || join(import.meta.dirname, '../package.json');
const VIEWPORT = { width: 412, height: 915 };
const NARROW = 360; // common small Android width
const WIDE = 1280;
const IDLE_MS = 5000;
const SCROLL_BUDGET_MS = 15000;
const CLOSE_MS = 5000;
// html, facts, text, string, body: characters; the rest: entries
const SITE_CHARS = 200_000_000; // HTML and facts of all pages together
const LIMITS = { html: 5_000_000, facts: 5_000_000, text: 200_000, string: 2000, body: 300_000, links: 3000, images: 500, hidden: 200, covered: 100, list: 100 };
const PARTS = new Set(['stylesheet', 'script', 'fetch', 'xhr', 'eventsource', 'websocket']);
const KEY_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$/;

class UsageError extends Error {}

function parseArgs(argv) {
  const o = { in: null, out: null, concurrency: 3, timeout: 20000, allow: [], allowPrivate: false };
  for (let i = 0; i < argv.length; i += 2) {
    const flag = argv[i];
    if (flag === '--allow-private') { o.allowPrivate = true; i -= 1; continue; }
    const v = argv[i + 1];
    if (v === undefined || v.startsWith('--')) throw new UsageError(`${flag} needs a value`);
    if (flag === '--in') o.in = v;
    else if (flag === '--out') o.out = v;
    else if (flag === '--concurrency') o.concurrency = Number(v);
    else if (flag === '--timeout') o.timeout = Number(v);
    else if (flag === '--allow-hosts') o.allow = v.split(',').map((s) => s.trim().toLowerCase()).filter(Boolean);
    else throw new UsageError(`unknown argument ${flag}`);
  }
  if (!o.in || !o.out) throw new UsageError('--in and --out are required');
  if (!Number.isInteger(o.concurrency) || o.concurrency < 1 || o.concurrency > 8) throw new UsageError('--concurrency must be 1..8');
  if (!Number.isInteger(o.timeout) || o.timeout < 500) throw new UsageError('--timeout must be >= 500 ms');
  return o;
}

function readUrls(file) {
  let list;
  try { list = JSON.parse(readFileSync(file, 'utf8')); } catch (e) { throw new UsageError(`cannot read ${file}: ${e.message}`); }
  if (!Array.isArray(list) || !list.length) throw new UsageError('urls file must be a non-empty array');
  const seen = new Set();
  for (const item of list) {
    if (!item || typeof item.key !== 'string' || !KEY_RE.test(item.key)) throw new UsageError(`bad key: ${JSON.stringify(item?.key)}`);
    if (seen.has(item.key.toLowerCase())) throw new UsageError(`duplicate key: ${item.key}`);
    seen.add(item.key.toLowerCase());
    let u;
    try { u = new URL(item.url); } catch { throw new UsageError(`bad url for ${item.key}`); }
    if (u.protocol !== 'http:' && u.protocol !== 'https:') throw new UsageError(`only http/https: ${item.url}`);
  }
  return list;
}

/* global prop, ask */ // pageDom() in render-probe.mjs; every function that runs in the page has them
const WORLD = 'seo-by-the-rules';

// Runs in every frame before page scripts, among them: only there can it see what they do with the history. A page could forge these three flags.
function initScript() {
  const m = { pushed: false, popstate: false, replaced: false };
  Object.defineProperty(window, '__seo', { value: m });
  const wrap = (name, flag) => {
    const orig = history[name];
    history[name] = function (...a) { m[flag] = true; return orig.apply(this, a); };
  };
  wrap('pushState', 'pushed');
  wrap('replaceState', 'replaced');
  const add = window.addEventListener;
  window.addEventListener = function (type, ...a) { if (type === 'popstate') m.popstate = true; return add.call(this, type, ...a); };
  delete window.SharedWorker; // request routing does not see its requests; Chrome on Android has long gone without it
  HTMLFormElement.prototype.submit = function () {};
  HTMLFormElement.prototype.requestSubmit = function () {};
  add.call(window, 'submit', (e) => e.preventDefault(), true);
}

// Runs before page scripts in our own world: the page cannot reach these numbers.
function measure() {
  const m = { lcp: null, cls: 0, hold: false };
  window.__seo = m;
  try {
    new PerformanceObserver((l) => { for (const e of l.getEntries()) m.lcp = Math.round(e.startTime); })
      .observe({ type: 'largest-contentful-paint', buffered: true });
    let session = 0; let first = 0; let last = 0;
    new PerformanceObserver((l) => {
      for (const e of l.getEntries()) {
        if (e.hadRecentInput || m.hold) continue;
        if (e.startTime - last > 1000 || e.startTime - first > 5000) { session = 0; first = e.startTime; }
        last = e.startTime;
        session += e.value;
        m.cls = Math.max(m.cls, session);
      }
    }).observe({ type: 'layout-shift', buffered: true });
  } catch { /* metrics stay empty */ }
}

// Runs in the page after the window was narrowed: does the page scroll sideways, and which element causes it?
// Goes down from <body>: at each level every child is measured with its siblings hidden, the widest one is the cause.
function widest(width) {
  const root = prop(document, 'documentElement');
  const total = prop(root, 'scrollWidth');
  if (total <= width + 1) return { width, scroll_width: total, element: '' };
  const wide = new Set();
  for (const e of prop(document, 'body').querySelectorAll('*')) {
    if (ask(e, 'getBoundingClientRect').right <= width + 1 && prop(e, 'scrollWidth') <= prop(e, 'clientWidth') + 1) continue;
    for (let up = e; up && up !== prop(document, 'body') && !wide.has(up); up = prop(up, 'parentElement')) wide.add(up);
  }
  const OFF = 'data-seo-off';
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`[${OFF}] { display: none !important; }`);
  prop(document, 'adoptedStyleSheets').push(sheet);
  let budget = 400;
  const alone = (e, siblings) => {
    budget -= 1;
    for (const s of siblings) if (s !== e) ask(s, 'setAttribute', OFF, '');
    const w = prop(root, 'scrollWidth');
    for (const s of siblings) ask(s, 'removeAttribute', OFF);
    return w;
  };
  let node = prop(document, 'body');
  while (budget > 0 && prop(node, 'tagName') !== 'TABLE') { // the columns of a table are wide together
    const siblings = [...prop(node, 'children')];
    let next = null;
    for (const e of siblings) {
      if (!wide.has(e) || budget <= 0) continue;
      const w = alone(e, siblings);
      if (w > width + 1 && (!next || w > next.w)) next = { w, e };
    }
    if (!next) break; // no child is too wide on its own: this element is
    node = next.e;
  }
  const sheets = prop(document, 'adoptedStyleSheets');
  sheets.splice(sheets.indexOf(sheet), 1);
  const cls = [...prop(node, 'classList')].slice(0, 2).map((c) => `.${c}`).join('');
  return { width, scroll_width: total, element: `${prop(node, 'tagName').toLowerCase()}${cls}: ${(prop(node, 'textContent') || '').replace(/\s+/g, ' ').trim().slice(0, 60)}` };
}

// Runs in the page at desktop width: remember every element that shows text of its own.
function rememberShown() {
  const own = (e) => [...prop(e, 'childNodes')].filter((n) => n.nodeType === 3).map((n) => n.data).join(' ').replace(/\s+/g, ' ').trim();
  window.__seoShown = [...prop(document, 'body').querySelectorAll('*')].slice(0, 20000)
    .filter((e) => !['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'OPTION'].includes(prop(e, 'tagName')) && own(e) && ask(e, 'checkVisibility', { visibilityProperty: true }))
    .map((e) => ({ e, text: own(e) }));
}

// Runs in the page at phone width: text of the content that was shown on a desktop and is now switched off, with no copy and no button that opens it.
function goneOnPhone() {
  const flat = (t) => t.replace(/\s+/g, ' ').trim().toLowerCase();
  const now = flat(prop(document, 'body').innerText || '');
  const roots = new Map();
  for (const { e, text } of window.__seoShown || []) {
    if (!prop(e, 'isConnected') || ask(e, 'checkVisibility', { visibilityProperty: true }) || now.includes(flat(text))) continue;
    if (ask(e, 'closest', 'nav, header, footer, aside, dialog, details, [role=navigation], [role=tabpanel], [role=dialog], [aria-hidden=true]')) continue;
    let root = e;
    while (prop(root, 'parentElement') && !ask(prop(root, 'parentElement'), 'checkVisibility', { visibilityProperty: true })) root = prop(root, 'parentElement');
    if (!roots.has(root)) roots.set(root, []);
    roots.get(root).push(text);
  }
  const opener = (r) => { const before = prop(r, 'previousElementSibling'); return before && ask(before, 'matches', '[aria-expanded], :has([aria-expanded])'); };
  const opens = (r) => (prop(r, 'id') && ask(document, 'querySelector', `[aria-controls~="${CSS.escape(prop(r, 'id'))}"]`)) || opener(r);
  return [...roots].filter(([r]) => !opens(r)).slice(0, 101).map(([r, texts]) => {
    const text = texts.join(' ');
    const cls = [...prop(r, 'classList')].slice(0, 2).map((c) => `.${c}`).join('');
    return { selector: `${prop(r, 'tagName').toLowerCase()}${cls}`, tag: ask(r, 'matches', 'table') || ask(r, 'querySelector', 'table') ? 'table' : prop(r, 'tagName').toLowerCase(), words: text.split(' ').length, text: text.slice(0, 300) };
  });
}

// Runs in the page: pictures that still have no address of their own, only one kept in a data attribute.
function withoutSrc() {
  const PICTURE = /\.(png|jpe?g|webp|avif|gif|svg)([?#]|$)/i;
  return [...prop(document, 'images')].flatMap((i) => {
    const src = i.getAttribute('src') || '';
    if ((src && !src.startsWith('data:')) || i.getAttribute('srcset') || i.closest('picture')?.querySelector('source[srcset]')) return [];
    const kept = Object.values(i.dataset).find((v) => PICTURE.test(v));
    const r = i.getBoundingClientRect();
    const size = (name, seen) => Number(i.getAttribute(name)) || Math.round(seen);
    const [width, height] = [size('width', r.width), size('height', r.height)];
    if (!kept || (width && width < 50) || (height && height < 50)) return [];
    return [{ data_src: kept.slice(0, 500), alt: i.getAttribute('alt') || '', width, height, chrome: !!i.closest('nav, header, footer'),
      selector: `img${[...i.classList].slice(0, 2).map((c) => `.${c}`).join('')}` }];
  }).slice(0, 101);
}

// Google does not scroll: it opens the page in a very tall window. What still has no address there is never seen.
async function neverLoaded(page, inPage) {
  if (!(await inPage(withoutSrc)).length) return [];
  const hold = (on) => inPage((v) => { if (window.__seo) window.__seo.hold = v; }, on); // layout shifts made here are not the visitor's
  await hold(true);
  const height = await inPage(() => Math.min(prop(document, 'documentElement').scrollHeight + 200, 12000));
  await page.setViewportSize({ width: VIEWPORT.width, height });
  await page.waitForTimeout(600);
  const left = await inPage(withoutSrc);
  await page.setViewportSize(VIEWPORT);
  await page.waitForTimeout(150);
  await hold(false);
  return left;
}

async function scrollThrough(budget) {
  const pause = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const started = Date.now();
  const go = (y) => window.scrollTo({ top: y, behavior: 'instant' });
  let y = 0;
  while (y + innerHeight < prop(document, 'documentElement').scrollHeight && y < 40000 && Date.now() - started < budget) {
    y += Math.round(innerHeight * 0.6);
    go(y);
    await pause(100);
  }
  while (y > 0) { y = Math.max(0, y - innerHeight * 2); go(y); await pause(50); }
  await pause(700);
}

/** Cuts values to LIMITS and remembers in `names` which facts are not complete. */
function cutter() {
  const names = new Set();
  const text = (name, value, max = LIMITS.string) => {
    if (typeof value !== 'string' || value.length <= max) return value;
    names.add(name);
    return value.slice(0, max);
  };
  const entry = (name, v) => (v && typeof v === 'object' ? Object.fromEntries(Object.entries(v).map(([k, x]) => [k, text(name, x)])) : text(name, v));
  const list = (name, values, max = LIMITS.list) => {
    if (values.length > max) names.add(name);
    return values.slice(0, max).map((v) => entry(name, v));
  };
  return { names, text, list };
}

function limitFacts(data, cut) {
  for (const [name, value] of Object.entries(data)) {
    if (name === 'hidden_text') continue; // two lists in one, cut where they are joined
    if (Array.isArray(value)) data[name] = cut.list(name, value, LIMITS[name]);
    else if (name !== 'error') data[name] = cut.text(name, value, name === 'main_text' ? LIMITS.text : LIMITS.string);
  }
  data.truncated = [...cut.names].sort();
  if (JSON.stringify(data).length <= LIMITS.facts) return data;
  return { url: data.url, final_url: data.final_url, status: data.status, truncated: ['facts'], error: `facts of the page are larger than ${LIMITS.facts} characters` };
}

// Runs in the page, in our own world.
function domText(max) {
  const doctype = prop(document, 'doctype') ? new XMLSerializer().serializeToString(prop(document, 'doctype')) : '';
  const top = prop(document, 'documentElement');
  const body = top?.outerHTML || '';
  if (top && !body) return { html: '', length: 2 ** 29 }; // longer than a string can be: the browser answers with nothing
  return { html: (doctype + body).slice(0, max), length: doctype.length + body.length };
}

/** A way to run our functions in a world of their own: scripts of the page cannot replace what these functions call there. */
async function ownWorld(context, page) {
  const cdp = await context.newCDPSession(page);
  await cdp.send('Page.enable');
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${measure})()`, worldName: WORLD });
  const inPage = async (what, arg) => {
    const { frameTree } = await cdp.send('Page.getFrameTree');
    const { executionContextId } = await cdp.send('Page.createIsolatedWorld', { frameId: frameTree.frame.id, worldName: WORLD }); // the same world for the same name
    const call = typeof what === 'string' ? what : `(${what})(${JSON.stringify(arg)})`;
    const expression = `(() => { const { prop, ask } = (${pageDom})(); return ${call}; })()`;
    const { result, exceptionDetails } = await cdp.send('Runtime.evaluate', { contextId: executionContextId, returnByValue: true, awaitPromise: true, expression });
    if (exceptionDetails) throw new Error(`cannot measure the page: ${exceptionDetails.exception?.description || exceptionDetails.text}`);
    return result.value;
  };
  return { inPage, unseenWords: () => unseenWords(cdp, page.url()), shadowLayers: (at, seen) => shadowLayers(cdp, at, seen) };
}

const SPARE_WORDS = 30;

/** Words our functions do not reach: in shadow roots (also closed ones), in drawings (svg), long spare texts of films and objects, and in frames of the same site or built by the page. They are counted so that the report can say so.
 * The snapshot is a flat list: the nested tree of DOM.getDocument cannot be sent for a page of some 150 elements inside each other. null = not counted. */
async function unseenWords(cdp, address) {
  const shot = await cdp.send('DOMSnapshot.captureSnapshot', { computedStyles: [] }).catch((error) => {
    console.error(`unseen words not counted on ${address}: ${error.message.slice(0, 200)}`);
    return null;
  });
  if (!shot) return null;
  const host = new URL(address).host;
  const ours = (url) => /^(about|blob|data):/.test(url) || // built by the page itself
     (URL.canParse(url) && new URL(url).host === host);
  // a drawing is not looked at by textNodes() in render-probe.mjs
  const SILENT = /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|HEAD)$/i;
  const ICON_NAME = /^(TITLE|DESC|METADATA)$/i; // never drawn in a drawing; anywhere else a style can show them
  // words for a browser that cannot show the film or drawing: one sentence is usual, a long text is not
  const SPARE = /^(OBJECT|CANVAS|VIDEO|AUDIO)$/i;
  let words = 0;
  shot.documents.forEach(({ nodes, layout, documentURL }, n) => {
    if (n && !ours(shot.strings[documentURL] || 'about:blank')) return;
    const shadow = new Map(nodes.shadowRootType.index.map((i, k) => [i, shot.strings[nodes.shadowRootType.value[k]]]));
    const drawn = new Set(layout.nodeIndex);
    const quiet = []; // per node: silent by its name; a style can still draw its words
    const spare = new Map(); // element with such words -> how many
    const drawing = []; // per node: does it stand in an <svg>, outside its html parts (foreignObject)
    const unseen = []; // per node: does its text count (true, or the element it is spare text of); a parent always stands before its children
    nodes.nodeType.forEach((type, i) => {
      const parent = nodes.parentIndex[i];
      const above = parent < 0 ? n > 0 : unseen[parent];
      const name = shot.strings[nodes.nodeName[i]] || '';
      drawing[i] = /^svg$/i.test(name) || (Boolean(drawing[parent]) && !/^foreignObject$/i.test(name));
      const inner = shadow.get(i) === 'user-agent' || (above === null && !quiet[parent]);
      quiet[i] = !inner && (Boolean(quiet[parent]) || SILENT.test(name) || Boolean(drawing[parent] && ICON_NAME.test(name)));
      const silent = inner || quiet[i];
      unseen[i] = silent ? null : above || shadow.has(i) || /^svg$/i.test(name) || (SPARE.test(name) && i);
      if (type !== 3 || !(unseen[i] || (quiet[i] && drawn.has(i)))) return;
      const here = ((shot.strings[nodes.nodeValue[i]] || '').match(/[\p{L}\p{N}]+/gu) || []).length;
      if (quiet[i] || unseen[i] === true) words += here;
      else spare.set(unseen[i], (spare.get(unseen[i]) || 0) + here);
    });
    for (const n of spare.values()) if (n >= SPARE_WORDS) words += n;
  });
  return words;
}

const LAYER_STYLES = ['position', 'z-index', 'visibility', 'opacity', 'pointer-events', 'background-color', 'background-image', 'backdrop-filter'];
const MAX_LAYERS = 20; // looked at closely, the widest first

const emptySum = () => ({ area: 0, box: null, hidden: false, length: 0, main: false, h1: false, password: false, slot: false });
const addSum = (to, from) => {
  if (from.area > to.area) Object.assign(to, { area: from.area, box: from.box, hidden: from.hidden });
  to.length += from.length;
  for (const sign of ['main', 'h1', 'password']) to[sign] ||= from[sign];
};

/** What part of the window a box covers, 0-1. */
const shareOf = (view) => ([x, y, w, h]) => {
  const [left, top] = [x - view.pageX, y - view.pageY];
  return (Math.max(0, Math.min(left + w, view.clientWidth) - Math.max(left, 0)) * Math.max(0, Math.min(top + h, view.clientHeight) - Math.max(top, 0))) / (view.clientWidth * view.clientHeight);
};

/** Every node of the page with its place, style and shadow root, a parent before its children. */
function shadowTree(shot, kinds) {
  const { nodes, layout } = shot.documents[0];
  const str = (n) => shot.strings[n] || '';
  const drawn = new Map();
  layout.nodeIndex.forEach((i, k) => { if (!drawn.has(i)) drawn.set(i, { style: layout.styles[k].map(str), box: layout.bounds[k], text: str(layout.text[k]) }); });
  const all = nodes.nodeName.map((name, i) => {
    const pairs = nodes.attributes[i] || [];
    const attrs = new Map();
    for (let k = 0; k < pairs.length; k += 2) attrs.set(str(pairs[k]), str(pairs[k + 1]));
    const parent = nodes.parentIndex[i];
    const kind = kinds.get(i);
    return { i, parent, name: str(name).toUpperCase(), attrs, kind, ...drawn.get(i), enters: kind !== undefined && (parent < 0 || kinds.get(parent) === undefined || str(name) === '#document-fragment') };
  });
  for (const n of all) { // a parent always stands before its children
    const above = all[n.parent];
    n.hidden = n.kind === 'user-agent' || Boolean(above?.hidden);
    n.inShadow = !n.hidden && (n.kind !== undefined || Boolean(above?.inShadow));
    n.host = n.enters ? above : above?.host; // the element that holds the shadow root this node stands in
    n.sum = emptySum();
    n.light = emptySum(); // only what the page itself put into a host, without its shadow root
  }
  return all;
}

/** Frame element -> the documents drawn in it, frames in frames too. */
function framedDocuments(shot) {
  const framesOf = (doc) => (doc?.nodes.contentDocumentIndex?.index || []).map((i, k) => [i, doc.nodes.contentDocumentIndex.value[k]]);
  const inside = (k) => [shot.documents[k], ...framesOf(shot.documents[k]).flatMap(([, below]) => inside(below))].filter(Boolean); // a frame and the frames in it
  return new Map(framesOf(shot.documents[0]).map(([i, k]) => [i, inside(k)]));
}

/** Adds up, from the leaves to the top, what each element paints and holds. */
function addUp(all, framed, shot, share) {
  const str = (n) => shot.strings[n] || '';
  for (const n of all.toReversed()) {
    if (n.hidden) continue;
    const [, , visibility, , , colour, image, filter] = n.style || [];
    const alpha = /(?:\/ ?|rgba\([^)]*, ?)([\d.]+)\)$/.exec(colour || '')?.[1];
    n.painted = Boolean(n.style) && visibility === 'visible' && (Number(alpha ?? 1) > 0.15 || image !== 'none' || filter !== 'none' || n.name === 'IMG' || n.name === 'IFRAME');
    if (framed.has(n.i)) n.text = framed.get(n.i).flatMap((doc) => doc.layout.text || []).map(str).join(' ').trim(); // frames of the same site only
    addSum(n.sum, { ...emptySum(), ...(n.painted && { area: share(n.box), box: n.box, hidden: n.inShadow }), length: n.text?.length || 0,
      main: n.name === 'MAIN' || n.attrs.get('role') === 'main', h1: n.name === 'H1', password: n.name === 'INPUT' && n.attrs.get('type') === 'password' });
    n.slot ||= n.name === 'SLOT';
    const above = all[n.parent];
    if (!above) continue;
    addSum(above.sum, n.sum);
    if (!n.enters) {
      addSum(above.light, n.sum);
      above.slot ||= n.slot;
    }
  }
}

/** Elements that lie over the page and are drawn in a shadow root, without those that hold the page itself. */
function layersOver(all, share) {
  const pageLength = all[0].sum.length || 1;
  const layers = [];
  for (const n of all) {
    if (!n.style || n.hidden) continue;
    const [position, z, visibility, opacity, pointer] = n.style;
    const layered = ['fixed', 'sticky'].includes(position) || (position === 'absolute' && Number(z) >= 10) || (n.name === 'DIALOG' && n.attrs.has('open'));
    if (!layered || visibility !== 'visible' || Number(opacity) < 0.1 || pointer === 'none') continue;
    const best = n.painted ? { box: n.box, hidden: n.inShadow } : n.sum;
    if (!best.box || !(n.inShadow || best.hidden) || share(best.box) < 0.25) continue; // the rest is the work of findOverlays()
    const sum = { ...n.sum };
    const holder = n.slot && n.host ? n.host : null; // the words come from the page and are shown in the slot
    if (holder) addSum(sum, holder.light);
    if (sum.main || (sum.h1 && sum.length / pageLength > 0.6)) continue; // it holds the page itself
    layers.push({ n, holder, best, sum, covers: share(best.box) });
  }
  return layers;
}

/** Is node i the element `top` or inside it? */
const isWithin = (all) => (i, top) => { for (let n = all[i]; n; n = all[n.parent]) if (n === top) return true; return false; };

/** How many of nine points of a layer really show it: another element may lie on top. */
async function pointsHit(cdp, best, view, byBackend, belongs) {
  const [left, top] = [Math.max(best.box[0] - view.pageX, 0), Math.max(best.box[1] - view.pageY, 0)];
  const [right, bottom] = [Math.min(best.box[0] + best.box[2] - view.pageX, view.clientWidth), Math.min(best.box[1] + best.box[3] - view.pageY, view.clientHeight)];
  let hits = 0;
  for (const fx of [0.25, 0.5, 0.75]) {
    for (const fy of [0.25, 0.5, 0.75]) {
      const hit = await cdp.send('DOM.getNodeForLocation', { x: Math.round(left + (right - left) * fx + view.pageX), y: Math.round(top + (bottom - top) * fy + view.pageY) }).catch(() => null);
      const i = byBackend.get(hit?.backendNodeId);
      if (i !== undefined && belongs(i)) hits++;
    }
  }
  return hits;
}

function describeLayer({ n, sum, covers }, all, within, belongs, at) {
  const words = all.filter((t) => t.text && !t.hidden && belongs(t.i)).map((t) => t.text).join(' ').replace(/\s+/g, ' ').trim();
  const host = n.inShadow ? n.host : n;
  const frames = all.filter((e) => e.name === 'IFRAME' && within(e.i, n));
  const names = [...[n, host].flatMap((e) => [e.attrs.get('id'), e.attrs.get('class')]), ...frames.flatMap((e) => [e.attrs.get('id'), e.attrs.get('title'), e.attrs.get('src')])].filter(Boolean).join(' ');
  const id = host.attrs.get('id');
  return { selector: `${host.name.toLowerCase()}${id ? `#${id}` : ''}${n.inShadow ? ' (shadow root)' : ''}`.slice(0, 200), coverage: Math.round(covers * 100) / 100, text: words.slice(0, 300), at, looks_like: layerKind(`${names} ${words}`, sum.password) };
}

/** Layers over the page that are drawn in a shadow root, also a closed one: no script of ours reaches them, so their place and style come from the browser's own snapshot. The same signs as findOverlays() in render-probe.mjs. */
async function shadowLayers(cdp, at, seen) {
  const shot = await cdp.send('DOMSnapshot.captureSnapshot', { computedStyles: LAYER_STYLES });
  const { nodes } = shot.documents[0];
  const { cssLayoutViewport: view } = await cdp.send('Page.getLayoutMetrics');
  const kinds = new Map(nodes.shadowRootType.index.map((i, k) => [i, shot.strings[nodes.shadowRootType.value[k]]]));
  if (![...kinds.values()].some((kind) => kind !== 'user-agent')) return [];
  const all = shadowTree(shot, kinds);
  const framed = framedDocuments(shot);
  const share = shareOf(view);
  addUp(all, framed, shot, share);
  const byBackend = new Map(nodes.backendNodeId.map((id, i) => [id, i]));
  for (const [i, docs] of framed) for (const id of docs.flatMap((doc) => doc.nodes.backendNodeId)) byBackend.set(id, i); // a point inside a frame belongs to the frame
  const within = isWithin(all);
  const inner = [];
  const found = [];
  for (const candidate of layersOver(all, share).toSorted((a, b) => b.covers - a.covers).slice(0, MAX_LAYERS)) {
    const { n, holder } = candidate;
    const belongs = (i) => within(i, n) || Boolean(holder && within(i, holder));
    if (await pointsHit(cdp, candidate.best, view, byBackend, belongs) < 5) continue;
    const layer = describeLayer(candidate, all, within, belongs, at);
    if (found.some((f) => within(n.i, f.n))) inner.push({ n, out: layer }); // part of a layer already named, and known from now on
    else if (!sameLayer(seen.get(nodes.backendNodeId[n.i]), layer)) found.push({ n, out: layer });
  }
  for (const f of [...found, ...inner]) seen.set(nodes.backendNodeId[f.n.i], f.out);
  return found.map((f) => f.out);
}

/** What the page did with the browser history; the only facts taken from the world of the page. */
async function historyFlags(page) {
  const said = await page.evaluate(() => [window.__seo?.pushed, window.__seo?.popstate || !!window.onpopstate, window.__seo?.replaced]);
  const [pushed, popstate, replaced] = [0, 1, 2].map((n) => said?.[n] === true);
  return { pushed_on_load: pushed, popstate_handler: popstate, replaced };
}

/** Only allowed hosts and reading methods leave the browser. */
async function guardRequests(context, allow, data, push, seen) {
  await context.addInitScript(initScript);
  await context.route('**/*', (route) => {
    const req = route.request();
    const url = req.url();
    if (/^https?:/.test(url) && !hostAllowed(allow, url)) return route.abort('blockedbyclient');
    if (!SAFE_METHODS.has(req.method())) {
      if (!seen.left) push(data.blocked_requests, { url, method: req.method() });
      return route.abort('aborted');
    }
    return route.continue();
  });
}

/** What the page says and asks for while it runs; `seen` = blocked hosts and answers of its data requests. */
function watchPage(context, page, { allow, data, push, cut, seen }) {
  const { blocked, answers } = seen;
  // what the next page asks for, after this one led to it, says nothing about this one
  const foreign = new WeakSet();
  page.on('request', (r) => { if (seen.left && !r.isNavigationRequest()) foreign.add(r); });
  const on = (event, listen) => page.on(event, (x) => { if (!foreign.has(event === 'response' ? x.request() : x)) listen(x); });
  context.on('page', (p) => { if (p !== page) p.close().catch(() => {}); });
  page.on('dialog', (d) => d.dismiss().catch(() => {}));
  page.on('console', (m) => { if (!seen.left && m.type() === 'error') push(data.console_errors, m.text().slice(0, 500)); });
  page.on('pageerror', (e) => { if (!seen.left) push(data.console_errors, String(e.message).slice(0, 500)); });
  // the request event also fires for redirect hops, which routing does not see
  on('request', (r) => { if (/^https?:/.test(r.url()) && !hostAllowed(allow, r.url()) && blocked.size <= LIMITS.list) blocked.add(new URL(r.url()).host); });
  const missed = new Set();
  const lost = (address, type) => { // a part that decides how the page looks or what it says, from any site
    const url = address.slice(0, LIMITS.string).replace(/^ws/, 'http');
    if (!PARTS.has(type) || !/^https?:/.test(url) || !URL.canParse(url) || missed.has(type + url) || missed.size > LIMITS.list) return;
    missed.add(type + url);
    push(data.not_loaded, { url, type, blocked: !hostAllowed(allow, url) }); // blocked = by this program, not refused by the site
  };
  const notLoaded = (r) => { if (SAFE_METHODS.has(r.method())) lost(r.url(), r.resourceType()); }; // the other methods: blocked_requests
  const open = new Map(); // request -> when it was asked for
  on('request', (r) => { if (hostAllowed(allow, r.url())) open.set(r, Date.now()); else notLoaded(r); });
  for (const end of ['requestfinished', 'requestfailed']) on(end, (r) => open.delete(r)); // headers alone are no answer
  on('response', (r) => { if (r.request().resourceType() === 'eventsource') open.delete(r.request()); }); // a stream never ends
  seen.nameUnanswered = () => { for (const [r, since] of open) if (Date.now() - since >= IDLE_MS) notLoaded(r); };
  page.on('websocket', (s) => {
    if (seen.left) return;
    if (!hostAllowed(allow, s.url().replace(/^ws/, 'http'))) lost(s.url(), 'websocket');
    s.on('socketerror', () => lost(s.url(), 'websocket'));
  });
  const gone = new Set(); // missing for every visitor too: the page is judged as it is
  on('response', (r) => {
    if (r.status() >= 300 && r.status() < 400) return; // on the way: the last answer counts
    if (r.status() === 404 || r.status() === 410) gone.add(r.url());
    else if ([403, 429].includes(r.status()) || r.status() >= 500) notLoaded(r.request()); // also this site can refuse a program what visitors get
    else if (r.status() === 202) notLoaded(r.request()); // "accepted" is no style, script or data: a check page for programs answers like that
    else if (['stylesheet', 'script'].includes(r.request().resourceType()) && (r.status() === 401 || /html/i.test(r.headers()['content-type'] ?? ''))) notLoaded(r.request()); // a page instead of the file
  });
  on('requestfailed', (r) => {
    const why = r.failure()?.errorText ?? '';
    if (gone.has(r.url()) || why === 'net::ERR_ABORTED') return; // aborted: the page itself gave up
    notLoaded(r);
    if (hostAllowed(allow, r.url()) && PARTS.has(r.resourceType()) && SAFE_METHODS.has(r.method())) seen.dropped ||= why; // no answer at all: the line broke, the site did not refuse
  });
  on('request', (r) => { if (/^(fetch|xhr)$/.test(r.resourceType()) && SAFE_METHODS.has(r.method()) && hostAllowed(allow, r.url())) push(data.data_requests, r.url()); });
  on('response', (r) => {
    if (!/^(fetch|xhr)$/.test(r.request().resourceType()) || !hostAllowed(allow, r.url())) return;
    if (answers.length >= LIMITS.list) { cut.names.add('data_lines'); return; }
    answers.push(r.text().then((t) => [r.url(), cut.text('data_lines', t, LIMITS.body)], () => [r.url(), '']));
  });
  on('requestfailed', (r) => { if (hostAllowed(allow, r.url()) && SAFE_METHODS.has(r.method())) push(data.failed_requests, { url: r.url(), status: 0, why: r.failure()?.errorText ?? '' }); });
  on('response', (r) => {
    if (r.status() >= 400 && hostAllowed(allow, r.url())) push(data.failed_requests, { url: r.url(), status: r.status(), why: '' });
  });
}

/** Which page the browser shows in the end, and whether the site, a script or a tag chose it. */
function watchNavigation(page, { data, push, seen }) {
  const files = new Set(); // addresses that became a download: the browser stays on the page
  let before = null; // what was known of this page before the last answer to a navigation
  const back = () => { Object.assign(data, before.facts); seen.left = Boolean(data.led_away); };
  page.on('download', (d) => {
    const [url, shown] = [d.url(), page.url()].map((x) => x.split('#')[0]); // an answer has no #part in its address
    files.add(url);
    if (before?.url !== url || shown === url) return; // shown: the page in the browser saves a copy of itself
    back();
  });
  page.on('response', (r) => {
    if (r.request().isNavigationRequest() && r.frame() === page.mainFrame() && !files.has(r.url())) {
      const hop = r.request().redirectedFrom() !== null; // what was known before the whole way, not before its last step
      if ([204, 205].includes(r.status())) { // "nothing to show": the browser stays on the page
        if (hop && before) back();
        return;
      }
      before = { url: r.url(), facts: hop && before ? before.facts : { status: data.status, led_away: data.led_away, sent_away: data.sent_away, led_to: [...data.led_to] } };
      data.status = r.status();
      let first = r.request();
      while (first.redirectedFrom()) first = first.redirectedFrom();
      const own = new URL(data.url).href.split('#')[0]; // the browser's own spelling: it writes o'brien as o%27brien
      data.led_away = first.url() !== own; // by the page: a script or a refresh tag asked for another address
      seen.left = data.led_away;
      data.sent_away = first !== r.request() && first.url() === own; // by the server, not by a script
      if (data.led_away && r.status() === 200) push(data.led_to, r.url()); // now: the opened page can rename itself or go on
    }
  });
}

/** The facts at load, after scrolling, and on a wide and a narrow screen. */
async function probePage(page, { inPage, shadowLayers: inShadow }, data, cut, timeout) {
  // a client redirect can destroy the context mid-probe: settle and retry
  for (let attempt = 1; ; attempt++) {
    try {
      await page.waitForLoadState('load', { timeout: timeout });
      await page.waitForLoadState('networkidle', { timeout: IDLE_MS }).catch(() => {});
      await page.waitForTimeout(300);
      const first = await inPage(probe({ phase: 'load', loadOverlays: [], limits: LIMITS }));
      const seen = new Map(); // by node: two hosts without an id have the same selector
      const layers = (at) => inShadow(at, seen).catch((error) => { // costs this one check, not the page
        console.error(`layers in shadow roots not measured on ${data.url}: ${error.message.slice(0, 200)}`);
        data.failed_parts = ['overlays'];
        data.fault = error.message.slice(0, 200);
        return [];
      });
      first.overlays.push(...await layers('load'));
      first.history = await historyFlags(page);
      data.images_no_src = await neverLoaded(page, inPage);
      await inPage(scrollThrough, SCROLL_BUDGET_MS);
      const last = await inPage(probe({ phase: 'final', loadOverlays: first.overlays, limits: LIMITS }));
      last.overlays.push(...await layers('after-scroll'));
      const { covered, ...rest } = first;
      await page.setViewportSize({ width: WIDE, height: VIEWPORT.height });
      await page.waitForTimeout(150);
      await inPage(rememberShown);
      await page.setViewportSize({ width: NARROW, height: VIEWPORT.height });
      await page.waitForTimeout(150);
      data.desktop_only = await inPage(goneOnPhone);
      data.narrow = await inPage(widest, NARROW);
      Object.assign(data, rest, last, { overlays: [...first.overlays, ...last.overlays], hidden_text: [...cut.list('hidden_text', covered, LIMITS.covered), ...cut.list('hidden_text', last.hidden_text, LIMITS.hidden)] });
      break;
    } catch (e) {
      if (attempt >= 3 || !/context was destroyed|cannot find context|navigat/i.test(e.message)) throw e;
    }
  }
}

/** Lines of the page's text that came from data files. */
async function matchDataLines(answers, data, cut) {
  data.data_lines = {};
  const budget = { left: MATCH_MS }; // for all answers together: matching blocks every other page and the deadline
  const late = new Promise((done) => { setTimeout(done, 2000, null).unref(); }); // an answer that never ends must not hold the page
  for (const answer of answers) {
    const got = await Promise.race([answer, late]);
    if (!got) continue;
    const from = linesFrom(got[1], data.main_text, budget);
    budget.left = from.left;
    if (from.cut) cut.names.add('data_lines');
    data.data_lines[got[0]] = [...new Set([...(data.data_lines[got[0]] || []), ...from.lines])];
  }
}

async function renderPage(browser, item, opts, net, ua) {
  const { allow, resolveHost } = net;
  const cut = cutter();
  const data = { url: item.url, final_url: item.url, status: null, led_to: [], console_errors: [], failed_requests: [], data_requests: [], blocked_hosts: [], blocked_requests: [], not_loaded: [], failed_parts: [] };
  const seen = { blocked: new Set(), answers: [], left: false, dropped: '' };
  const push = (list, v) => { if (list.length <= LIMITS.list) list.push(v); }; // one too many shows that the list was cut
  let context = null;
  let html = null;
  let timer;
  const work = async () => {
    context = await browser.newContext({
      viewport: VIEWPORT, screen: VIEWPORT, isMobile: true, hasTouch: true, deviceScaleFactor: 2, userAgent: ua,
      serviceWorkers: 'block', acceptDownloads: false,
    });
    await guardRequests(context, allow, data, push, seen);
    const page = await context.newPage();
    const ours = await ownWorld(context, page);
    const { inPage, unseenWords: countUnseen } = ours;
    const crashed = new Promise((_, no) => page.on('crash', () => no(new Error('page crashed'))));
    watchNavigation(page, { data, push, seen });
    watchPage(context, page, { allow, data, push, cut, seen });
    const run = async () => {
      await resolveHost(new URL(item.url).hostname); // a refused address becomes the error of the page
      await page.goto(item.url, { waitUntil: 'load', timeout: opts.timeout });
      await probePage(page, ours, data, cut, opts.timeout);
      seen.nameUnanswered();
      await matchDataLines(seen.answers, data, cut);
      data.final_url = page.url();
      if (!hostAllowed(allow, data.final_url)) throw new Error('ended on a blocked or non-http address');
      await resolveHost(new URL(data.final_url).hostname);
      const dom = await inPage(domText, LIMITS.html);
      html = dom.html;
      if (dom.length > html.length) {
        cut.names.add('html');
        throw new Error(`page too large: the DOM has ${dom.length} characters, only ${html.length} were saved`);
      }
      data.unseen_words = await countUnseen();
    };
    try { await Promise.race([run(), crashed]); } finally { data.final_url = page.url() === 'about:blank' ? item.url : page.url(); }
  };
  try {
    const deadline = opts.timeout * 2 + IDLE_MS + SCROLL_BUDGET_MS;
    await Promise.race([work(), new Promise((_, no) => { timer = setTimeout(() => no(new Error(`page exceeded ${deadline} ms`)), deadline); })]);
  } catch (e) {
    data.error = String(e.message).split('\n')[0];
  } finally {
    clearTimeout(timer);
    await context?.close().catch(() => {});
  }
  data.blocked_hosts = [...seen.blocked].sort();
  return { data: limitFacts(data, cut), html, dropped: seen.dropped };
}

/** How many of the site's own files are missing, by address. What this program blocks is no loss, and the part after `?` may differ on every visit. */
function lostFiles(data) {
  const lost = new Map();
  for (const part of data.not_loaded.filter((p) => !p.blocked)) {
    const address = part.url.split('?')[0];
    lost.set(address, (lost.get(address) ?? 0) + 1);
  }
  return lost;
}

/** A page whose files got lost on the way is opened once more: a short break of the line says nothing about the site. */
async function renderTwiceIfBroken(...args) {
  const first = await renderPage(...args);
  if (!first.dropped || first.data.error) return first;
  await new Promise((ok) => { setTimeout(ok, 1000); });
  const second = await renderPage(...args);
  const before = lostFiles(first.data);
  const worse = second.data.error || (second.data.status !== first.data.status && second.data.status !== 200) // the extra visit itself may bring a 429
    || [...lostFiles(second.data)].some(([address, n]) => n > (before.get(address) ?? 0)); // or cost a file that the first one had
  const kept = worse ? first : second;
  kept.data.reopened = first.dropped;
  return kept;
}

/** Ubuntu lets only listed programs build the browser's own sandbox; Chrome's root-owned helper builds the same one. */
function useSandboxHelper(message) {
  if (!/No usable sandbox/.test(message) || process.env.CHROME_DEVEL_SANDBOX) return false;
  const helper = SANDBOX_HELPERS.find((path) => {
    const st = statSync(path, { throwIfNoEntry: false });
    return st?.isFile() && st.uid === 0 && (st.mode & 0o4000) !== 0 && (st.mode & 0o022) === 0;
  });
  if (!helper) return false;
  process.env.CHROME_DEVEL_SANDBOX = helper;
  return true;
}

/** The line of a launch error that names the cause; without the sandbox the browser is not started at all. */
function launchProblem(message) {
  const lines = message.split('\n');
  const sandbox = lines.find((l) => l.includes('No usable sandbox'));
  return (sandbox ? `${sandbox.slice(sandbox.indexOf('No usable sandbox')).split('. ')[0]}. Not started without the sandbox.` : lines[0]).trim();
}

async function main(argv) {
  let opts; let urls; let out; let allow;
  try {
    opts = parseArgs(argv);
    urls = readUrls(opts.in);
    allow = buildAllowList(urls.map((u) => u.url), opts.allow);
    out = resolve(opts.out);
    mkdirSync(out, { recursive: true });
  } catch (e) { console.error(`render: ${e.message}`); return 2; }
  if (!existsSync(RUNTIME)) { console.error(`render: Playwright runtime missing (${RUNTIME})`); return 2; }
  let chromium;
  try { ({ chromium } = createRequire(RUNTIME)('playwright')); } catch (e) { console.error(`render: cannot load playwright: ${e.message}`); return 2; }

  for (const { key } of urls) for (const type of ['html', 'json']) rmSync(join(out, `${key}.${type}`), { force: true }); // never leave an older result
  const net = { allow, resolveHost: makeResolver(opts.allowPrivate) };
  const proxy = await startProxy(allow, net.resolveHost);
  let browser = null;
  let launching = null;
  let stopping = false;
  const launch = () => {
    // signals are handled below: Playwright would close the browser and let the run go on
    launching ||= chromium.launch({
      proxy: { server: proxy.url }, args: ['--force-webrtc-ip-handling-policy=disable_non_proxied_udp'],
      chromiumSandbox: true, handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false,
    }).then((b) => { browser = b; }).finally(() => { launching = null; });
    return launching;
  };
  const stop = async (code) => {
    if (stopping) return;
    stopping = true;
    const closed = (async () => { await launching?.catch(() => {}); await browser?.close(); })().catch(() => {});
    await Promise.race([closed, new Promise((ok) => { setTimeout(ok, CLOSE_MS); })]);
    proxy.close();
    process.exit(code); // Playwright kills what is left and removes its profile on exit
  };
  process.on('SIGHUP', () => stop(129));
  process.on('SIGINT', () => stop(130));
  process.on('SIGTERM', () => stop(143));

  try {
    await launch().catch((e) => {
      if (stopping || !useSandboxHelper(e.message)) throw e;
      return launch();
    });
  } catch (e) {
    proxy.close();
    console.error(`render: cannot launch chromium: ${launchProblem(e.message)}`);
    return 2;
  }
  console.error('browser started'); // site_audit.py: what ends the run from here on was a page
  const major = browser.version().split('.')[0];
  const ua = `Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/${major}.0.0.0 Mobile Safari/537.36 SEO-By-The-Rules`;

  let next = 0;
  let failed = 0;
  let written = readdirSync(out).reduce((sum, name) => sum + statSync(join(out, name)).size, 0); // a run that goes on after a restart has the same limit
  const worker = async () => {
    while (next < urls.length && !stopping) {
      const item = urls[next++];
      const started = Date.now();
      try {
        if (!browser.isConnected()) await launch();
        if (written > SITE_CHARS) throw new Error(`site too large: ${SITE_CHARS} characters are written already`);
        const { data, html } = await renderTwiceIfBroken(browser, item, opts, net, ua);
        if (stopping) return;
        const facts = JSON.stringify(data, null, 1);
        written += facts.length + (html?.length ?? 0);
        if (html !== null) writeFileSync(join(out, `${item.key}.html`), html);
        writeFileSync(join(out, `${item.key}.json`), facts);
        if (data.error) failed++;
        console.log(`${data.error ? 'FAIL' : 'ok'} ${item.key} ${((Date.now() - started) / 1000).toFixed(1)}s${data.error ? ` ${data.error}` : ''}${data.reopened ? ` (opened twice: ${data.reopened})` : ''}`);
      } catch (e) {
        if (stopping) return;
        failed++;
        console.error(`FAIL ${item.key}: ${e.message}`);
        try { writeFileSync(join(out, `${item.key}.json`), JSON.stringify({ url: item.url, error: String(e.message) })); } catch { /* out dir unwritable */ }
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(opts.concurrency, urls.length) }, worker));
  if (stopping) return new Promise(() => {}); // stop() ends the process
  await browser.close().catch(() => {});
  proxy.close();
  return failed ? 3 : 0;
}

process.exit(await main(process.argv.slice(2)));
