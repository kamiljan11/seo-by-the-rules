// Which words on a page came from its data files. Used by render.mjs; no browser, no network.

export const MATCH_MS = 1500; // for finding out which lines of a page came from its data files

const plain = (t) => String(t).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();

/** Every text inside a JSON answer; any other answer is taken as it stands. */
function textsOf(body) {
  const found = [];
  const walk = (v) => { if (v && typeof v === 'object') Object.values(v).forEach(walk); else if (typeof v === 'string') found.push(v); };
  try { walk(JSON.parse(body)); } catch { found.push(body); }
  return [...new Set(found.map((t) => plain(t.replace(/<[^<>]+>/g, ' '))).filter((t) => t.length > 2))];
}

/** Which lines of the page came from this answer: a page can ask for a file and still write its own words.
 *  Both sides are chosen by the page, so the work stops after `left` milliseconds and says so. */
export function linesFrom(body, mainText, { left } = { left: MATCH_MS }) {
  const start = performance.now();
  const spent = () => performance.now() - start;
  const texts = textsOf(body).map((t) => ` ${t} `);
  const lines = [];
  for (const line of new Set(String(mainText || '').split('\n'))) {
    if (spent() > left) return { lines, left: 0, cut: true };
    const l = ` ${plain(line)} `;
    if (l.length > 4 && texts.some((t) => t.includes(l) || l.includes(t))) lines.push(line);
  }
  return { lines, left: left - spent(), cut: false };
}
