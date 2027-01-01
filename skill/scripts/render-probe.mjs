// The facts render.mjs takes from a page: overlays, hidden text, links, pictures. All functions except `probe` run in the page:
// they are sent there as source text, so each one may use only its arguments, the other functions in PARTS and prop() and ask().
/* global prop, ask */

/** Runs in the page. A form answers `form.parentElement` with its own field of that name, and a document with a picture of that name, also
 * in our own world. So an element that may be a form, and the document, are read only through these two: they ask the browser's prototypes. */
export function pageDom() {
  const known = new Map();
  const plain = (o) => o !== document && !(o instanceof HTMLFormElement);
  const own = (o, name) => {
    let found = known.get(o === document ? `document ${name}` : name);
    for (let p = Object.getPrototypeOf(o); p && !found; p = Object.getPrototypeOf(p)) found = Object.getOwnPropertyDescriptor(p, name);
    known.set(o === document ? `document ${name}` : name, found);
    return found;
  };
  const prop = (o, name) => (plain(o) ? o[name] : own(o, name).get.call(o));
  const ask = (o, name, ...args) => (plain(o) ? o[name](...args) : own(o, name).value.apply(o, args));
  return { prop, ask };
}

function pageTools() {
  const VW = 412;
  const VH = 915;
  const clip = (s, n = 200) => (s || '').replace(/\s+/g, ' ').trim().slice(0, n);
  const wordCount = (s) => (s.match(/[\p{L}\p{N}]+/gu) || []).length;
  const styles = new Map();
  const css = (el) => { let s = styles.get(el); if (!s) { s = getComputedStyle(el); styles.set(el, s); } return s; };
  const selector = (el) => {
    const parts = [];
    for (let e = el; e && e !== prop(document, 'documentElement') && parts.length < 4; e = prop(e, 'parentElement')) {
      if (prop(e, 'id')) { parts.unshift(`#${CSS.escape(prop(e, 'id'))}`); break; }
      let p = prop(e, 'tagName').toLowerCase();
      const cls = [...prop(e, 'classList')].slice(0, 2).map((c) => `.${CSS.escape(c)}`).join('');
      p += cls;
      const same = prop(e, 'parentElement') ? [...prop(prop(e, 'parentElement'), 'children')].filter((c) => prop(c, 'tagName') === prop(e, 'tagName')) : [];
      if (same.length > 1) p += `:nth-of-type(${same.indexOf(e) + 1})`;
      parts.unshift(p);
    }
    return parts.join(' > ') || prop(el, 'tagName').toLowerCase();
  };
  const ctx = ask(document, 'createElement', 'canvas').getContext('2d', { willReadFrequently: true });
  const colours = new Map();
  const rgba = (c) => {
    let v = colours.get(c);
    if (!v) {
      ctx.clearRect(0, 0, 1, 1);
      ctx.fillStyle = c;
      ctx.fillRect(0, 0, 1, 1);
      const d = ctx.getImageData(0, 0, 1, 1).data;
      v = [d[0], d[1], d[2], d[3] / 255];
      colours.set(c, v);
    }
    return v;
  };
  const chain = (el) => { const out = []; for (let e = el; e; e = prop(e, 'parentElement')) out.push(e); return out; };
  const textOf = (el) => clip(prop(el, 'innerText') || prop(el, 'textContent'), 100000);
  return { VW, VH, clip, wordCount, css, selector, rgba, chain, textOf };
}

function findOverlays(tools, phase) {
  const { VW, VH, clip, css, selector, rgba, textOf } = tools;
  const found = [];
  const bodyLen = textOf(prop(document, 'body')).length || 1;
  const visibleArea = (r) => Math.max(0, Math.min(r.right, VW) - Math.max(r.left, 0)) * Math.max(0, Math.min(r.bottom, VH) - Math.max(r.top, 0));
  const painted = (el) => { const s = css(el); return rgba(s.backgroundColor)[3] > 0.15 || s.backgroundImage !== 'none' || s.backdropFilter !== 'none' || /^(IMG|IFRAME)$/.test(prop(el, 'tagName')); };
  for (const el of prop(document, 'documentElement').querySelectorAll('*')) { // a script can put a layer beside <body>
    if (el === prop(document, 'body')) continue;
    const s = css(el);
    const layered = s.position === 'fixed' || s.position === 'sticky' || (s.position === 'absolute' && Number(s.zIndex) >= 10) || ask(el, 'matches', 'dialog[open]');
    if (!layered || s.display === 'none' || s.visibility !== 'visible' || Number(s.opacity) < 0.1 || s.pointerEvents === 'none') continue;
    if (found.some((f) => ask(f.el, 'contains', el))) continue;
    let box = el;
    if (!painted(el)) {
      let best = 0;
      box = null;
      for (const d of ask(el, 'querySelectorAll', '*')) {
        const a = visibleArea(ask(d, 'getBoundingClientRect'));
        if (a > best && painted(d) && css(d).visibility === 'visible') { best = a; box = d; }
      }
      if (!box) continue;
    }
    const r = ask(box, 'getBoundingClientRect');
    const coverage = visibleArea(r) / (VW * VH);
    if (coverage < 0.25) continue;
    let hits = 0;
    for (const fx of [0.25, 0.5, 0.75]) {
      for (const fy of [0.25, 0.5, 0.75]) {
        const x = Math.max(r.left, 0) + (Math.min(r.right, VW) - Math.max(r.left, 0)) * fx;
        const y = Math.max(r.top, 0) + (Math.min(r.bottom, VH) - Math.max(r.top, 0)) * fy;
        const top = ask(document, 'elementFromPoint', x, y);
        if (top && ask(el, 'contains', top)) hits++;
      }
    }
    if (hits < 5) continue;
    const frames = [...(prop(el, 'tagName') === 'IFRAME' ? [el] : ask(el, 'querySelectorAll', 'iframe'))];
    const inFrames = frames.map((f) => prop(f, 'contentDocument')).filter(Boolean).map((d) => prop(d, 'body')).filter(Boolean).map(textOf).join(' '); // a frame of another site gives null: its words stay unread
    const text = `${textOf(el)} ${inFrames}`.trim();
    // an app shell that holds the page itself is not an overlay
    if (ask(el, 'querySelector', 'main, [role=main]') || (ask(el, 'querySelector', 'h1') && text.length / bodyLen > 0.6)) continue;
    const looks = layerKind(`${prop(el, 'id')} ${prop(el, 'className')} ${frames.map((f) => `${prop(f, 'id')} ${prop(f, 'title')} ${prop(f, 'src')}`).join(' ')} ${text}`, Boolean(ask(el, 'querySelector', 'input[type=password]')));
    found.push({ el, out: { selector: selector(el), coverage: Math.round(coverage * 100) / 100, text: clip(text), at: phase === 'load' ? 'load' : 'after-scroll', looks_like: looks } });
  }
  return found;
}

/** Is it the layer we saw when the page opened? A box that grew by a quarter of the screen or now says something else is another one. */
export function sameLayer(before, now) {
  return Boolean(before) && before.looks_like === now.looks_like && now.coverage - before.coverage < 0.25;
}

/** What a layer is for, by its words and names. */
export function layerKind(said, hasPassword) {
  const hay = said.toLowerCase();
  if (/cookie|consent|gdpr|rodo\b|ciasteczk|vafrakök/.test(hay)) return 'cookie';
  if (/age[ -]?(verif|gate|check)|how old|\b18\s?\+|over 18|pełnoletn|masz 18/.test(hay)) return 'age';
  if (hasPassword || /log ?in\b|sign ?in\b|zaloguj|innskrá/.test(hay)) return 'login';
  return /% ?off|discount|\bsale\b|subscribe|newsletter|\boffer\b|promo|rabat|zniżk|zapisz się|tilboð|afslátt/.test(hay) ? 'promo' : 'unknown';
}

function textNodes() {
  const SKIP = 'script,style,noscript,template,svg,option,optgroup,select,textarea,iframe,canvas,video,audio,object';
  const out = [];
  const w = ask(document, 'createTreeWalker', prop(document, 'documentElement'), NodeFilter.SHOW_TEXT); // a script can put words beside <body>
  for (let n = w.nextNode(); n; n = w.nextNode()) {
    const p = n.parentElement;
    if (!p || !/[\p{L}\p{N}]/u.test(n.data) || ask(p, 'closest', SKIP)) continue;
    const head = ask(p, 'closest', 'head'); // a style can show it
    if (!head || ![head, p].some((e) => getComputedStyle(e).display === 'none')) out.push(n);
  }
  return out;
}

function rectOf(n) {
  const r = ask(document, 'createRange');
  r.selectNodeContents(n);
  return r.getBoundingClientRect();
}

// Text that is hidden on purpose and can be opened (tabs, menus), or is meant for screen readers.
function widgetCheck({ css, chain }) {
  const srOnly = (el) => chain(el).slice(0, 4).some((e) => {
    if (/(^|\s)(sr-only|visually-?hidden|screen-?reader(-text)?|u-hidden-visually)(\s|$)/i.test(ask(e, 'getAttribute', 'class') || '')) return true;
    const s = css(e);
    return s.position === 'absolute' && prop(e, 'offsetWidth') <= 1 && prop(e, 'offsetHeight') <= 1;
  });
  const controlled = new Set();
  for (const c of ask(document, 'querySelectorAll', '[aria-controls]')) {
    for (const id of ask(c, 'getAttribute', 'aria-controls').split(/\s+/)) { const t = ask(document, 'getElementById', id); if (t) controlled.add(t); }
  }
  const WIDGET_CLASS = /(^|[\s_-])(accordion|collapse|collapsible|tab-?pane|tabpanel|tab-content|carousel|slider|slide|swiper|slick|splide|drawer|off-?canvas|dropdown|sub-?menu|mobile-?(menu|nav)|modal|popup|tooltip|lightbox)([\s_-]|$)/i;
  return (el, reason, words) => {
    if (words <= 12 && (srOnly(el) || (ask(el, 'closest', 'a[href^="#"]') && (reason === 'offscreen' || reason === 'clipped')))) return true;
    if (reason === 'same-color' || reason === 'font-size-0' || reason === 'covered') return false;
    return chain(el).some((e) => e !== prop(document, 'body') && e !== prop(document, 'documentElement') && (
      controlled.has(e)
      || ask(e, 'matches', 'details, dialog, [role=tabpanel], [role=menu], [role=dialog], [role=tooltip], [role=listbox]')
      || WIDGET_CLASS.test(ask(e, 'getAttribute', 'class') || '')
      || (ask(e, 'matches', 'nav, [role=navigation], [aria-hidden=true]') && ask(e, 'querySelector', 'a[href]'))
    ));
  };
}

function colourCheck({ css, rgba, chain }) {
  // paint that may sit behind text without being its ancestor (hero image, coloured layer)
  const backdrops = () => [...prop(document, 'body').querySelectorAll('*')].filter((e) => {
    if (/^(IMG|VIDEO|CANVAS|IFRAME|PICTURE|svg)$/.test(prop(e, 'tagName'))) return true;
    const s = css(e);
    return s.position !== 'static' && (s.backgroundImage !== 'none' || rgba(s.backgroundColor)[3] > 0.1);
  }).map((e) => ({ e, r: ask(e, 'getBoundingClientRect') })).filter((b) => b.r.width > 1 && b.r.height > 1);
  let layers = null;
  return (el, rect) => {
    const s = css(el);
    if (s.textShadow !== 'none' || parseFloat(s.webkitTextStrokeWidth) > 0) return false;
    const stack = [];
    let opaqueAt = null;
    for (const e of chain(el)) {
      const es = css(e);
      if (es.backgroundImage !== 'none') return false;
      const c = rgba(es.backgroundColor);
      if (c[3] > 0) stack.push(c);
      if (c[3] >= 0.99) { opaqueAt = e; break; }
    }
    layers ||= backdrops();
    const overlapped = layers.some(({ e, r }) => !ask(e, 'contains', el) && !ask(el, 'contains', e) && (!opaqueAt || !ask(e, 'contains', opaqueAt))
      && r.left < rect.right && r.right > rect.left && r.top < rect.bottom && r.bottom > rect.top);
    if (overlapped) return false;
    let bg = [255, 255, 255];
    for (const c of stack.reverse()) bg = bg.map((v, i) => c[i] * c[3] + v * (1 - c[3]));
    const f = rgba(s.webkitTextFillColor || s.color);
    return bg.every((v, i) => Math.abs(f[i] * f[3] + v * (1 - f[3]) - v) <= 6);
  };
}

// -> [reason, element that hides the text] or null
function hidingCheck({ VW, css, chain }, sameColour) {
  return (el, rect) => {
    const up = chain(el);
    const none = up.filter((e) => css(e).display === 'none').pop();
    if (none) return ['display-none', none];
    // closed <details> and content-visibility have no box
    const details = ask(el, 'closest', 'details:not([open])');
    if (details && !ask(el, 'closest', 'summary')) return ['display-none', details];
    if (css(el).visibility !== 'visible') return ['visibility', up.filter((e) => css(e).visibility !== 'visible').pop()];
    const clear = up.filter((e) => Number(css(e).opacity) <= 0.01).pop();
    if (clear) return ['opacity-0', clear];
    if (parseFloat(css(el).fontSize) < 1) return ['font-size-0', el];
    for (const e of up) {
      if (e === prop(document, 'body') || e === prop(document, 'documentElement')) break;
      const s = css(e);
      if (/inset\((50%|100%)/.test(s.clipPath) || /^rect\((0|1)px,? (0|1)px,? (0|1)px,? (0|1)px\)$/.test(s.clip)) return ['clipped', e];
    }
    if (!rect.width || !rect.height) return null;
    // cards in a swipeable row are off screen but reachable, so not hidden
    const swipeable = up.some((e) => e !== el && e !== prop(document, 'body') && e !== prop(document, 'documentElement')
      && /auto|scroll/.test(css(e).overflowX) && prop(e, 'scrollWidth') > prop(e, 'clientWidth') + 1
      && rect.right - ask(e, 'getBoundingClientRect').left + prop(e, 'scrollLeft') > 0);
    if (!swipeable && (rect.right <= 0 || rect.bottom + scrollY <= 0 || rect.left >= Math.max(prop(document, 'documentElement').scrollWidth, VW))) return ['offscreen', el];
    let pos = css(el).position;
    // where the text can be seen: inside a scroll box the box itself stands in for it
    const seen = { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom };
    for (const e of up) {
      if (e === prop(document, 'body') || e === prop(document, 'documentElement')) break;
      const s = css(e);
      // overflow does not clip absolute descendants of a static box, nor fixed ones
      const escapes = e !== el && ((pos === 'absolute' && s.position === 'static') || pos === 'fixed');
      if (!escapes) {
        const b = ask(e, 'getBoundingClientRect');
        const x = /hidden|clip/.test(s.overflowX) && (seen.right <= b.left || seen.left >= b.right || b.width <= 1);
        const y = /hidden|clip/.test(s.overflowY) && (seen.bottom <= b.top || seen.top >= b.bottom || b.height <= 1);
        if (s.display !== 'inline' && (x || y)) return ['clipped', e];
        if (e !== el && /auto|scroll/.test(s.overflowX) && prop(e, 'scrollWidth') > prop(e, 'clientWidth') + 1) Object.assign(seen, { left: b.left, right: b.right });
        if (e !== el && /auto|scroll/.test(s.overflowY) && prop(e, 'scrollHeight') > prop(e, 'clientHeight') + 1) Object.assign(seen, { top: b.top, bottom: b.bottom });
        if (s.position !== 'static') pos = s.position;
      }
    }
    if (sameColour(el, rect)) return ['same-color', el];
    return null;
  };
}

function coverCheck({ VW, VH, css, rgba, chain }) {
  return (el, rect, overlayEls) => {
    if (!rect.width || !rect.height || rect.top < 0 || rect.left < 0 || rect.bottom > VH || rect.right > VW) return null;
    let cover = null;
    for (const fx of [0.05, 0.5, 0.95]) {
      const top = ask(document, 'elementFromPoint', rect.left + rect.width * fx, rect.top + rect.height / 2);
      if (!top || ask(el, 'contains', top) || ask(top, 'contains', el)) return null;
      const layer = chain(top).find((e) => !ask(e, 'contains', el) && css(e).position !== 'static');
      if (!layer || /fixed|sticky/.test(css(layer).position)) return null;
      const solid = chain(top).some((e) => !ask(e, 'contains', el) && (rgba(css(e).backgroundColor)[3] >= 0.99 || prop(e, 'tagName') === 'IMG'));
      if (!solid || overlayEls.some((o) => ask(o, 'contains', top))) return null;
      cover = layer;
    }
    return cover;
  };
}

function loadFacts(tools, found, hiddenBy, limits) {
  const { clip, selector, wordCount } = tools;
  const coveredBy = coverCheck(tools);
  const covered = [];
  const els = found.map((f) => f.el);
  for (const n of textNodes()) {
    const el = n.parentElement;
    const rect = rectOf(n);
    if (hiddenBy(el, rect) || !coveredBy(el, rect, els)) continue;
    const text = clip(n.data);
    covered.push({ selector: selector(el), text, reason: 'covered', in_widget: false, words: wordCount(n.data) });
    if (covered.length > limits.covered) break;
  }
  const m = window.__seo || {};
  return {
    overlays: found.map((f) => f.out),
    covered,
    lcp_ms: m.lcp ?? null,
  };
}

function finalFacts(tools, found, hiddenBy, limits, loadOverlays) {
  const { VW, VH, clip, wordCount, css, selector, textOf } = tools;
  const inWidget = widgetCheck(tools);
  const groups = new Map();
  const sizes = new Map();
  let chars = 0;
  let small = 0;
  for (const n of textNodes()) {
    const el = n.parentElement;
    const hit = hiddenBy(el, rectOf(n));
    if (!hit) {
      const size = Math.round(parseFloat(css(el).fontSize) * 10) / 10;
      const len = n.data.trim().length;
      sizes.set(size, (sizes.get(size) || 0) + len);
      chars += len;
      if (size < 12) small += len;
      continue;
    }
    const [reason, cause] = hit;
    let byReason = groups.get(cause);
    if (!byReason) groups.set(cause, byReason = new Map());
    const g = byReason.get(reason) || { el, parts: [] };
    g.parts.push(n.data);
    byReason.set(reason, g);
  }
  const hidden = [];
  for (const [cause, byReason] of groups) {
    for (const [reason, g] of byReason) {
      const all = g.parts.join(' ');
      const words = wordCount(all);
      hidden.push({ selector: selector(cause), text: clip(all), reason, in_widget: inWidget(g.el, reason, words), words });
    }
  }
  // suspicious first, so the cap never drops them
  hidden.sort((a, b) => a.in_widget - b.in_widget || b.words - a.words);

  // one character over the limit is kept, so the caller sees that the value was cut
  const short = (v) => String(v ?? '').slice(0, limits.string + 1);
  const attr = (sel, name) => [...ask(document, 'querySelectorAll', sel)].slice(0, limits.list + 1).map((e) => short(ask(e, 'getAttribute', name)));
  const targets = [...ask(document, 'querySelectorAll', 'a[href], button, input:not([type=hidden]), select, textarea, [role=button]')].filter((e) => {
    const s = css(e);
    const r = ask(e, 'getBoundingClientRect');
    if (!r.width || !r.height || s.visibility !== 'visible' || r.right <= 0 || r.bottom + scrollY <= 0) return false;
    // links inside running text are exempt (WCAG 2.5.8)
    if (prop(e, 'tagName') === 'A' && s.display === 'inline' && textOf(prop(e, 'parentElement')).length > textOf(e).length + 10) return false;
    return r.width < 24 || r.height < 24;
  });
  return {
    overlays: found.map((f) => f.out).filter((now) => !loadOverlays.some((o) => o.selector === now.selector && sameLayer(o, now))),
    title: short(prop(document, 'title')),
    canonical: [...ask(document, 'querySelectorAll', 'link[rel~=canonical i]')].slice(0, limits.list + 1).map((e) => (ask(e, 'getAttribute', 'href') ? short(e.href) : '')),
    robots: attr('meta[name=robots i], meta[name=googlebot i]', 'content'),
    h1: [...ask(document, 'querySelectorAll', 'h1')].slice(0, limits.list + 1).map((e) => clip(prop(e, 'innerText') || prop(e, 'textContent'), 500)),
    lang: short(prop(document, 'documentElement').getAttribute('lang')),
    main_text: (prop(document, 'body').innerText || '').slice(0, limits.text + 1),
    links: [...ask(document, 'querySelectorAll', 'a[href]')].slice(0, limits.links + 1)
      .map((a) => ({ href: short(a.href.baseVal ?? a.href), text: clip(a.innerText || a.textContent), rel: short(a.getAttribute('rel')) })),
    hidden_text: hidden.slice(0, limits.hidden + 1),
    viewport_overflow: prop(document, 'documentElement').scrollWidth > VW + 1,
    body_font_px: [...sizes].sort((a, b) => b[1] - a[1])[0]?.[0] ?? null,
    small_text_share: chars ? Math.round((small / chars) * 1000) / 1000 : 0,
    tap_targets_small: targets.length,
    cls: Math.round((window.__seo?.cls || 0) * 1000) / 1000,
    images: [...prop(document, 'images')].slice(0, limits.images + 1).map((i) => {
      const r = i.getBoundingClientRect();
      return {
        src: (i.currentSrc || i.src || '').slice(0, 500), naturalWidth: i.naturalWidth, naturalHeight: i.naturalHeight,
        displayedWidth: Math.round(r.width), displayedHeight: Math.round(r.height), loading: i.getAttribute('loading') || '',
        complete: i.complete, alt: i.hasAttribute('alt') ? short(i.getAttribute('alt')) : null,
        in_first_viewport: r.width > 0 && r.height > 0 && r.top + scrollY < VH && r.bottom + scrollY > 0 && r.left < VW && r.right > 0,
      };
    }),
  };
}

// phase: "load" (first viewport, before scrolling) or "final" (after scrolling).
function runProbe({ phase, loadOverlays, limits }) {
  const tools = pageTools();
  const hiddenBy = hidingCheck(tools, colourCheck(tools));
  const found = findOverlays(tools, phase);
  return phase === 'load' ? loadFacts(tools, found, hiddenBy, limits) : finalFacts(tools, found, hiddenBy, limits, loadOverlays);
}

const PARTS = [pageTools, sameLayer, layerKind, findOverlays, textNodes, rectOf, widgetCheck, colourCheck, hidingCheck, coverCheck, loadFacts, finalFacts, runProbe];

/** Source text to run in the page: all parts plus the call. */
export const probe = (args) => `(() => {\n${PARTS.map(String).join('\n')}\nreturn runProbe(${JSON.stringify(args)});\n})()`;
