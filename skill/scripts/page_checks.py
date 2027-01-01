"""Page-level SEO checks that seo_audit.py does not have (DESIGN-v3.md, "page:" ids).

check(page) -> list of Finding dicts. Precision first: when a signal is ambiguous, stay silent.
Stdlib only.
"""
from __future__ import annotations

import functools
import itertools
import json
import re
import struct
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from functools import cached_property
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schema_check
import seo_audit
import url_spaces
from schema_check import fold

IDS: tuple[str, ...] = (
    "title.generic", "title.stuffed", "title.h1_mismatch", "description.duplicate_title", "description.stuffed",
    "head.invalid_element", "meta.in_body", "meta.conflict", "meta.unavailable_after_past", "viewport.bad",
    "redirect.meta_refresh", "redirect.js", "canonical.fragment", "canonical.host_mismatch", "url.quality",
    "img.generic_alt", "img.stuffed_alt", "img.generic_filename", "img.lazy_no_src", "img.type_mismatch",
    "img.unsupported_format", "links.internal_nofollow", "links.affiliate_unqualified", "links.fragment_routing",
    "spam.keyword_stuffing", "spam.hidden_rendered", "spam.back_button", "spam.ua_sniffing", "ux.interstitial",
    "render.content_diff", "lang.mismatch", "article.no_author", "article.no_date", "date.mismatch", "date.future",
    "video.no_markup", "favicon.bad", "ux.sideways_scroll", "img.lazy_first_view", "schema.hours_mismatch",
    "schema.position", "redirect.language", "url.hash_stripped", "links.onclick", "links.comment_unqualified", "render.on_click",
    "page.error_text",
)


@dataclass
class Page:
    path: str
    url: str
    html: str
    parser: seo_audit.PageParser
    headers: dict = field(default_factory=dict)
    rendered_html: str | None = None
    render_facts: dict | None = None
    base: str = ""
    today: date = field(default_factory=date.today)
    read_asset: Callable[[str], bytes | None] = lambda _url: None
    part_missing: bool = False  # content did not reach the browser: what a script did then, no visitor has to see
    site_name: str = ""
    site_logos: frozenset[str] = frozenset()  # logos named in the markup of any page of the site
    site_titles: tuple = ()  # (words, language, path) of the titles and h1 of the site
    unmeasured: dict[str, str] = field(default_factory=dict)  # check id -> why it could not decide on this page
    _kept: dict = field(default_factory=dict)

    def once(self, name: str, make: Callable):
        """Result of make(), worked out one time per page."""
        if name not in self._kept:
            self._kept[name] = make()
        return self._kept[name]

    @cached_property
    def scan(self) -> _Scan:
        s = _Scan()
        s.feed(self.html)
        s.close()
        return s

    @cached_property
    def nodes(self) -> list[dict]:
        """Every JSON-LD object on the page."""
        out: list[dict] = []
        for raw in self.parser.jsonld:
            try:
                _walk(json.loads(raw), out)
            except (ValueError, RecursionError):  # ValueError also for a number of thousands of digits
                continue
        return out


def finding(page: Page, fid: str, severity: str, message: str, evidence: str, *rules: str) -> dict:
    return {"id": fid, "severity": severity, "page": page.path, "message": message,
            "evidence": evidence[:200], "rules": list(rules)}


_TAG = re.compile(r"<[^>]+(?:>|\Z)")


def without(html: str, *names: str) -> str:
    """The page without these elements and what is inside them. Each name is looked for once when it has no end tag."""
    out, at, endless = [], 0, set()
    for m in re.finditer(rf"<({'|'.join(names)})\b", html, re.IGNORECASE):
        name = m[1].lower()
        if m.start() < at or name in endless:
            continue
        end = re.compile(f"</{name}>", re.IGNORECASE).search(html, m.end())
        if not end:
            endless.add(name)
            continue
        out.append(html[at:m.start()])
        at = end.end()
    return " ".join([*out, html[at:]])


# ---------------------------------------------------------------- scanning

_VOID = frozenset(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"])
_HEAD_OK = frozenset(["html", "head", "title", "meta", "link", "script", "style", "base", "noscript", "template"])
_BLOCK = frozenset(["p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "main", "header", "footer", "nav", "aside", "table", "tr", "td", "th", "br", "button", "a", "label", "figcaption", "blockquote", "dd", "dt", "summary", "option"])
_CHROME = frozenset(["nav", "footer", "button", "a", "table", "select", "code", "pre"])
_UNSEEN = frozenset(["script", "style", "noscript", "template", "svg", "title"])


class _Scan(HTMLParser):
    """What PageParser does not keep: head structure, noscript, inline scripts, text blocks, <time>, <video>."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack = seo_audit.TagStack()
        self.head_state = "before"  # before | in | done
        self.head_closed_explicitly = False
        self.bad_head: str = ""
        self.after_bad: str = ""
        self.body_metas: list[tuple[str, dict, str]] = []
        self.refresh: list[tuple[str, str]] = []
        self.scripts: list[str] = []
        self.script_srcs: list[str] = []
        self.noscript_srcs: set[str] = set()
        self.blocks: list[tuple[bool, str]] = []  # (is chrome, text)
        self.times: list[tuple[dict, str]] = []
        self.videos: list[tuple[str, dict]] = []
        self.picture_imgs: list[dict] = []
        self.marks: list[str] = []  # author / date markers from attributes
        self.onclick: list[str] = []  # tags other than <a> that open an address
        self.reader_links: list[tuple[dict, str, str]] = []  # (attributes, tag, where): comments | reviews | review (inside one review)
        self._readers = ""  # what readers wrote here: comments | reviews
        self._comments = 0  # stack depth of that section, 0 = outside
        self._review = 0  # stack depth of one review
        self._entries: list[int] = []  # stack depths of open <li>, <article>, <blockquote>
        self._head_text: list[str] | None = None
        self._buf: list[str] = []
        self._script: list[str] | None = None
        self._time: tuple[dict, list[str]] | None = None

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        raw = self.get_starttag_text() or f"<{tag}>"
        inert = "noscript" in self.stack or "template" in self.stack
        if tag == "img" and "noscript" in self.stack:
            self.noscript_srcs.add(a.get("src", ""))
        if tag in _BLOCK:
            self._flush()
        if not inert:
            self._head(tag, a, raw)
            self._collect(tag, a, raw)
        if tag == "script":
            kind = a.get("type", "").strip().lower()
            if a.get("src", "").strip():
                self.script_srcs.append(a["src"].strip())
            if not a.get("src") and kind in seo_audit.EXEC_SCRIPT_TYPES and not inert:
                self._script = []
        if tag not in _VOID:
            if tag in ("li", "article", "blockquote"):
                self._entries.append(len(self.stack))
            self.stack.push(tag)

    def _head(self, tag: str, a: dict, raw: str) -> None:
        if tag == "head" and self.head_state == "before":
            self.head_state = "in"
        elif tag == "body":
            self.head_state = "done"
        elif self.head_state == "in":
            if tag not in _HEAD_OK and not self.bad_head:
                self.bad_head = raw
            elif self.bad_head and not self.after_bad and _is_metadata(tag, a):
                self.after_bad = raw
        elif self.head_state == "done" and tag in ("meta", "link") and _is_metadata(tag, a):
            self.body_metas.append((tag, a, raw))

    def _collect(self, tag: str, a: dict, raw: str) -> None:
        if tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            self.refresh.append((a.get("content", ""), raw))
        elif tag == "time":
            self._time = (a, [])
        elif tag == "video" or (tag == "iframe" and seo_audit.VIDEO_HOST_RE.search(a.get("src") or a.get("data-src", ""))) or tag == "lite-youtube":
            self.videos.append((tag, a | {"_raw": raw}))
        elif tag == "img" and "picture" in self.stack:
            self.picture_imgs.append(a)
        if tag != "a" and "a" not in self.stack and re.search(r"location(\.href)?\s*=|location\.(assign|replace)\(|window\.open\(", a.get("onclick", "")):
            self.onclick.append(raw)
        self._reader_box(tag, a)
        if re.fullmatch(r"h[2-4]", tag):
            self._head_text = []
        if tag == "a" and self._comments:
            single = self._review or (self._entries and self._entries[-1] >= self._comments - 1)
            self.reader_links.append((a, raw, "review" if self._readers == "reviews" and single else self._readers))
        hint = f"{a.get('class', '')} {a.get('rel', '')} {a.get('itemprop', '')}".lower()
        if re.search(r"author|byline|autor", hint):
            self.marks.append("author")
        if re.search(r"datepublished|datemodified", hint):
            self.marks.append("date")

    def _reader_box(self, tag: str, a: dict) -> None:
        """Where a section written by readers (comments, reviews) starts."""
        if tag == "h1" and self._readers == "reviews":  # a review that is the page itself is written by the site
            self.reader_links = [x for x in self.reader_links if x[2] == "comments"]
            self._comments = self._review = 0
            self._readers = ""
        if tag not in ("section", "div", "ol", "ul", "li", "article", "aside", "blockquote"):
            return
        marks = f"{a.get('id', '')} {a.get('class', '')}"
        one = bool(_REVIEW_ITEM.search(marks) or "review" in a.get("itemprop", "").lower().split() or a.get("itemtype", "").endswith("schema.org/Review"))
        if not self._comments:
            self._readers = "comments" if _COMMENT_BOX.search(marks) else "reviews" if one or _REVIEW_BOX.search(marks) else ""
            self._comments = len(self.stack) + 1 if self._readers else 0
        if one and self._readers == "reviews" and not self._review:
            self._review = len(self.stack) + 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "head" and self.head_state == "in" and "noscript" not in self.stack:
            self.head_state = "done"
            self.head_closed_explicitly = True
        if tag == "script" and self._script is not None:
            self.scripts.append("".join(self._script))
            self._script = None
        if tag == "time" and self._time:
            self.times.append((self._time[0], " ".join("".join(self._time[1]).split())))
            self._time = None
        if tag in _BLOCK:
            self._flush()
        if self._head_text is not None and re.fullmatch(r"h[2-4]", tag):
            head = " ".join("".join(self._head_text).split())
            if not self._comments and (_COMMENT_HEAD.match(head) or _REVIEW_HEAD.match(head)):
                self._readers = "comments" if _COMMENT_HEAD.match(head) else "reviews"
                self._comments = max(len(self.stack) - 1, 1)
            self._head_text = None
        self.stack.close(tag)
        while self._entries and self._entries[-1] >= len(self.stack):
            self._entries.pop()
        if len(self.stack) < self._review:
            self._review = 0
        if len(self.stack) < self._comments:
            self._comments = 0

    def handle_data(self, data: str) -> None:
        if self._script is not None:
            self._script.append(data)
            return
        if self.stack.any_of(_UNSEEN):
            return
        if self._time:
            self._time[1].append(data)
        if self._head_text is not None:
            self._head_text.append(data)
        self._buf.append(data)

    def _flush(self) -> None:
        text = " ".join("".join(self._buf).split())
        self._buf = []
        if text:
            self.blocks.append((self.stack.any_of(_CHROME), text))

    def close(self) -> None:
        super().close()
        self._flush()

    @property
    def text(self) -> str:
        return " ".join(t for _, t in self.blocks)


def _is_metadata(tag: str, a: dict) -> bool:
    if tag == "title":
        return True
    if tag == "meta":
        return a.get("name", "").lower() in ("robots", "googlebot", "description")
    if tag == "link":
        rel = a.get("rel", "").lower().split()
        return "canonical" in rel or ("alternate" in rel and "hreflang" in a)
    return False


def _walk(node, out: list[dict]) -> None:
    if isinstance(node, dict):
        out.append(node)
        for v in node.values():
            _walk(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk(v, out)


def _types(node: dict) -> set[str]:
    t = node.get("@type")
    return {str(x) for x in t} if isinstance(t, list) else {str(t)} if t else set()


# ---------------------------------------------------------------- words

_STOP = frozenset(["a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how", "in", "is", "it", "its", "of", "on", "or", "our", "that", "the", "their", "this", "to", "was", "we", "what", "with", "you", "your", "i", "oraz", "lub", "w", "we", "z", "ze", "na", "do", "od", "po", "o", "u", "dla", "za", "przez", "przy", "bez", "pod", "nad", "to", "jest", "są", "się", "nie", "tak", "jak", "co", "który", "która", "które", "czy", "ale", "więc", "też", "już", "ich", "jego", "jej", "nasz", "nasza", "nasze", "twój", "twoja"])


_STOP_F = frozenset(fold(w) for w in _STOP)


def words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", fold(text))


def content_words(text: str) -> list[str]:
    return [w for w in words(text) if len(w) >= 3 and w not in _STOP_F and not w.isdigit()]


def _squash(text: str) -> str:
    return "".join(words(text))


# ---------------------------------------------------------------- title and description

_GENERIC_TITLES = frozenset(fold(t) for t in (
    "home", "homepage", "home page", "start", "index", "untitled", "new page", "page", "document", "welcome",
    "strona główna", "główna", "strona startowa", "witamy", "nowa strona", "bez tytułu", "dokument", "tytuł",
    "forsíða", "startseite", "undefined", "null", "vite app", "vite + react", "vite + react + ts", "react app",
    "lovable app", "create next app", "my app", "website"))
_SEP = re.compile(r"\s+[|–—·•:-]\s+|\s*[|]\s*")


def _title_generic(page: Page) -> list[dict]:
    title = page.parser.title
    if not title:
        return []
    if re.search(r"^[|–—·•]|^-\s|[|–—·•]$|\s-$", title):
        return [finding(page, "title.generic", "medium", "Half-empty title: a separator with nothing on one side",
                        title, "G-TITLE-LINK-23")]
    parts = [p for p in _SEP.split(title) if p.strip()]
    rest = [p for p in parts if " ".join(words(p)) not in {" ".join(words(g)) for g in _GENERIC_TITLES}]
    if len(rest) == len(parts):
        return []
    brand = _squash(page.site_name)
    if rest:
        only_brand = len(rest) == 1 and (_squash(rest[0]) == brand or (not brand and len(words(rest[0])) == 1))
        if not only_brand:
            return []
    return [finding(page, "title.generic", "medium", "Title is a generic placeholder plus at most the site name",
                    title, "G-TITLE-LINK-04")]


def _repeated(tokens: list[str], minimum: int) -> list[tuple[str, int]]:
    """Words repeated >= minimum times; inflected forms (shared 5+ char stem, similar length) count together."""
    groups: list[list[str]] = []
    for t in tokens:
        for g in groups:
            head = g[0]
            if t == head or (len(t) >= 5 and t[:5] == head[:5] and abs(len(t) - len(head)) <= 3):
                g.append(t)
                break
        else:
            groups.append([t])
    return [(g[0], len(g)) for g in groups if len(g) >= minimum]


def _title_stuffed(page: Page) -> list[dict]:
    hits = [(w, n) for w, n in Counter(content_words(page.parser.title)).items() if n >= 3]  # exact forms only
    if not hits:
        return []
    return [finding(page, "title.stuffed", "medium",
                    "Title repeats " + ", ".join(f"'{w}' {n}x" for w, n in hits), page.parser.title,
                    "G-TITLE-LINK-07")]


def _title_h1(page: Page) -> list[dict]:
    title = page.parser.title
    h1 = [t for lvl, t in page.parser.headings if lvl == 1 and t]
    if not title or not h1 or seo_audit.split_url(page.url).path in ("", "/"):
        return []
    brand = set(content_words(page.site_name))
    tw, hw = [w for w in content_words(title) if w not in brand], [w for t in h1 for w in content_words(t)]
    if len(tw) < 2 or len(hw) < 2:
        return []
    ts, hs = _squash(title), _squash(" ".join(h1))
    if any(w[:4] in hs for w in tw) or any(w[:4] in ts for w in hw):
        return []
    return [finding(page, "title.h1_mismatch", "low", "Title and H1 share no words: check both describe this page",
                    f"<title>{title[:90]}</title> <h1>{h1[0][:90]}</h1>")]


def _description(page: Page) -> list[dict]:
    desc = next((d.strip() for d in page.parser.meta("description") if d.strip()), "")
    if not desc:
        return []
    out = []
    title = page.parser.title
    first = _SEP.split(title)[0] if title else ""
    d = " ".join(words(desc))
    if title and d in (" ".join(words(title)), " ".join(words(first)) if len(words(first)) > 2 else ""):
        out.append(finding(page, "description.duplicate_title", "low", "Meta description only repeats the title",
                           desc, "G-SNIPPET-14"))
    tokens = content_words(desc)
    brand = set(content_words(page.site_name))
    same = Counter(tokens)  # inflected forms count only when one exact form repeats too: normal sentences decline a word
    hits = [(w, n) for w, n in _repeated(tokens, 3) if w not in brand and (n >= 4 or n / len(tokens) > 0.2)
            and (n >= 5 or max(same[t] for t in tokens if t[:5] == w[:5]) >= 2)]
    chunks = [c.split() for c in re.split(r"[,|;]", desc) if c.strip()]
    keyword_list = len(chunks) >= 8 and sum(len(c) <= 3 for c in chunks) >= 0.9 * len(chunks)
    if hits or keyword_list:
        why = ", ".join(f"'{w}' {n}x" for w, n in hits) or f"{len(chunks)} short comma-separated keywords"
        out.append(finding(page, "description.stuffed", "medium", f"Meta description is a keyword list ({why})",
                           desc, "G-SNIPPET-13"))
    return out


# ---------------------------------------------------------------- head, robots meta, viewport, redirects


def _head_invalid(page: Page) -> list[dict]:
    s = page.scan
    if not (s.bad_head and s.after_bad and s.head_closed_explicitly):
        return []
    return [finding(page, "head.invalid_element", "high",
                    f"Invalid element in <head>: Google treats the head as ended there, so later metadata "
                    f"({s.after_bad[:60]}) may be ignored", s.bad_head,
                    "G-VALID-PAGE-METADATA-03", "G-VALID-PAGE-METADATA-04")]


def _meta_in_body(page: Page) -> list[dict]:
    out = []
    for tag, a, raw in page.scan.body_metas:
        name = a.get("name", "").lower()
        if tag == "link" and "canonical" in a.get("rel", "").lower().split():
            sev, rule = "high", "G-CONSOLIDATE-DUPLICATE-URLS-24"
        elif tag == "link":
            sev, rule = "medium", "G-LOCALIZED-VERSIONS-18"
        elif name in ("robots", "googlebot"):
            sev, rule = "medium", "G-ROBOTS-META-TAG-04"
        else:
            sev, rule = "low", ""
        out.append(finding(page, "meta.in_body", sev, "Head metadata placed outside <head>", raw,
                           *([rule] if rule else [])))
    return out[:3]


def _meta_conflict(page: Page) -> list[dict]:
    header = page.headers.get("x-robots-tag", "")
    groups = {"robots": page.parser.meta("robots"), "googlebot": page.parser.meta("googlebot")}
    if header and not re.match(r"\s*[\w-]*bot\s*:", header, re.IGNORECASE):
        groups["robots"] = [*groups["robots"], header]
    for name, values in groups.items():
        seen: set[str] = set()
        for v in values:
            seen |= seo_audit.robots_directives(v)
        clashes = [f"{a}/{b}" for a, b in (("index", "noindex"), ("index", "none"), ("follow", "nofollow"),
                                           ("all", "noindex"), ("all", "nofollow")) if a in seen and b in seen]
        if clashes:
            return [finding(page, "meta.conflict", "medium",
                            f"Contradicting {name} rules ({', '.join(clashes)}): the most restrictive one wins",
                            " | ".join(values))]
    return []


def parse_date(value: str) -> date | None:
    value = value.strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    try:
        if m:
            return date(int(m[1]), int(m[2]), int(m[3]))
        return parsedate_to_datetime(value).date()
    except (ValueError, TypeError, IndexError):
        pass
    try:
        return datetime.strptime(value.split(",")[-1].strip()[:11] + " +0000", "%d-%b-%Y %z").date()
    except ValueError:
        return None


def _unavailable_after(page: Page) -> list[dict]:
    values = page.parser.meta("robots") + page.parser.meta("googlebot") + [page.headers.get("x-robots-tag", "")]
    for v in values:
        m = re.search(r"unavailable_after\s*:\s*((?:[A-Za-z]{3,9},\s*)?[^,]+)", v, re.IGNORECASE)
        when = parse_date(m[1]) if m else None
        if when and when < page.today:
            return [finding(page, "meta.unavailable_after_past", "medium",
                            f"unavailable_after {when.isoformat()} is in the past: the page is dropped from results", v)]
    return []


def _viewport(page: Page) -> list[dict]:
    values = page.parser.meta("viewport")
    if not values:
        return []
    value = values[-1]
    cfg = dict(re.findall(r"([a-z-]+)\s*=\s*([^,;\s]+)", value.lower()[:500]))
    problems = []
    if cfg.get("width") != "device-width":
        problems.append("no width=device-width")
    scale = cfg.get("maximum-scale", "")
    if cfg.get("user-scalable") in ("no", "0") or (re.fullmatch(r"\d+(\.\d+)?", scale) and float(scale) < 2):
        problems.append("pinch zoom is blocked")
    if not problems:
        return []
    return [finding(page, "viewport.bad", "medium", "Viewport: " + " and ".join(problems), value)]


def _meta_refresh(page: Page) -> list[dict]:
    for content, raw in page.scan.refresh:
        m = re.match(r"\s*(\d{1,9})(?:\.\d*)?\s*[;,]\s*(?:url\s*=\s*)?['\"]?([^'\"]+)", content, re.IGNORECASE)
        if not m:
            continue
        delay = int(m[1])
        return [finding(page, "redirect.meta_refresh", "medium" if delay else "low",
                        f"Meta refresh redirect after {delay}s: prefer a server-side 301/308", raw,
                        "G-301-REDIRECTS-08")]
    return []


def _strip_js_comments(code: str) -> str:
    end = code.rfind("*/") + 2 if "*/" in code else 0  # behind the last "*/" no block comment can end: looking for it there takes quadratic time
    line = r"(?<![:'\"\\])//[^\n]*"
    return re.sub(r"/\*.*?\*/|" + line, " ", code[:end], flags=re.DOTALL) + re.sub(line, " ", code[end:])


def _bare_redirect(script: str) -> str:
    """The redirect statement of a script that does it unconditionally, else ''."""
    code = _strip_js_comments(script).strip()
    m = re.search(r"(?:(?:window|document|top|self)\.)?\blocation(?:\.href\s*=(?!=)|\s*=(?!=)|\.(?:replace|assign)\()"
                  r"\s*['\"][^'\"]+['\"]\)?", code)
    if not m or len(code) > 400:
        return ""
    before = code[:m.start()]
    if re.search(r"\b(if|switch|function|else|for|while)\b|=>|\?|&&|\|\||addEventListener|\bon\w+\s*=", before):
        return ""
    return m[0] if not before.rstrip().endswith((".", "var", "let", "const")) else ""


def _norm_url(url: str) -> str:
    sp = seo_audit.split_url(url)
    path = re.sub(r"/(index\.html?)?$", "", sp.path)
    query = sp.query.replace("'", "%27")  # the browser writes it so
    return f"{sp.netloc.lower()}{path}?{query}"


def refresh_target(page: Page) -> str:
    """Where a refresh tag leads, '' when the page only loads itself again."""
    for content, _raw in page.scan.refresh:
        m = re.match(r"\s*\d{1,9}(?:\.\d*)?\s*[;,]\s*(?:url\s*=\s*)?['\"]?([^'\"]+)", content, re.IGNORECASE)
        target = seo_audit.resolve_url(page.url, m[1].strip()) if m else None
        if target and _norm_url(target) != _norm_url(page.url):
            return target
    return ""


def _redirect_js(page: Page) -> list[dict]:
    facts = page.render_facts or {}
    start, end = facts.get("url"), facts.get("final_url")
    refresh = refresh_target(page)
    stated = next((stmt for stmt in map(_bare_redirect, page.scan.scripts) if stmt), "")
    if facts.get("led_away") and page.part_missing and not stated and not refresh:
        page.unmeasured["redirect.js"] = "a script left the page after a request that got no answer here: a visitor may stay on it"
        return []
    if facts.get("led_away") and facts.get("status") in (404, 410):  # first: how it is done, or what the missing page does then, changes nothing
        return [finding(page, "redirect.js", "high", "The page itself (a script or a refresh tag) leads every visitor to a missing page",
                        f"{start} -> {end} ({facts['status']})", "G-301-REDIRECTS-05")]
    if stated:
        return [finding(page, "redirect.js", "medium", "Page redirects with JavaScript: use a server-side redirect",
                        stated, "G-301-REDIRECTS-05")]
    # only an address the browser asked the site for is a redirect; a script that rewrites the address bar stays on its page
    if not start or not end or not facts.get("led_away") or refresh or _norm_url(start) == _norm_url(end):
        return []
    return [finding(page, "redirect.js", "medium", "Rendering ends on another URL: a client-side redirect",
                    f"{start} -> {end}", "G-301-REDIRECTS-05")]


# ---------------------------------------------------------------- canonical and URL


def _canonical(page: Page) -> list[dict]:
    hrefs = [c.get("href", "").strip() for c in page.parser.rel("canonical")]
    if len(hrefs) != 1 or not hrefs[0]:
        return []
    href = hrefs[0]
    out = []
    if "#" in href:
        out.append(finding(page, "canonical.fragment", "medium", "Canonical URL contains a #fragment", href,
                           "G-CONSOLIDATE-DUPLICATE-URLS-08"))
    base = seo_audit.split_url(page.base or page.url)
    if not seo_audit.resolve_url(page.base or page.url, href):
        return out  # links.malformed_url names it
    canon = seo_audit.split_url(href)
    if fake := seo_audit.placeholder(href, local=not seo_audit.placeholder(page.base or page.url)):
        return [*out, finding(page, "canonical.host_mismatch", "high", f"Canonical {fake}, not the address of the site", href)]
    if canon.netloc and base.netloc:
        bare = [n.lower().removeprefix("www.") for n in (canon.netloc, base.netloc)]
        downgrade = base.scheme == "https" and canon.scheme == "http"
        if bare[0] == bare[1] and (downgrade or canon.netloc.lower() != base.netloc.lower()):
            out.append(finding(page, "canonical.host_mismatch", "medium",
                               f"Canonical uses {canon.scheme or base.scheme}://{canon.netloc}, the site is "
                               f"{base.scheme}://{base.netloc}", href))
    return out


def _url_quality(page: Page) -> list[dict]:
    sp = seo_audit.split_url(page.url)
    path = urllib.parse.unquote(sp.path)
    problems: list[tuple[str, str]] = []
    if any(c.isupper() for c in path):
        problems.append(("uppercase letters", "G-URL-STRUCTURE-11"))
    if "_" in path:
        problems.append(("underscores", "G-URL-STRUCTURE-09"))
    if re.search(r"\s", path):
        problems.append(("spaces", "G-URL-STRUCTURE-08"))
    if re.search(r"(^|[&;?])(sessionid|session_id|sid|phpsessid|jsessionid)=", f"?{sp.query};{sp.path}", re.IGNORECASE):
        problems.append(("session id", "G-URL-STRUCTURE-15"))
    if len(sp.path) + len(sp.query) > 160:
        problems.append(("very long", "G-URL-STRUCTURE-05"))
    segments = [s for s in path.split("/") if s]
    if segments:
        last = re.sub(r"\.(html?|php|aspx)$", "", segments[-1])
        opaque = re.fullmatch(r"\d{5,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{24,}",
                              last, re.IGNORECASE)
        if opaque:
            problems.append(("ID instead of words", "G-URL-STRUCTURE-06"))
    if not problems:
        return []
    return [finding(page, "url.quality", "low", "URL has " + ", ".join(p for p, _ in problems), page.url,
                    *[r for _, r in problems])]


# ---------------------------------------------------------------- images

_GENERIC_ALT = re.compile(
    r"(image|img|photo|picture|pic|obraz|obrazek|zdjecie|grafika|foto|fotka|mynd|placeholder|alt|untitled)"
    r"[\s_-]*\d*|(img|dsc|dscn|dcim|pxl)[\s_-]?\d+.*|.+\.(jpe?g|png|gif|webp|avif)")
_GENERIC_FILE = re.compile(
    r"(img|image|photo|picture|pic|dsc|dscn|dcim|pxl|screenshot|screen[ _-]shot|zrzut[ _-]ekranu|untitled|"
    r"bez[ _-]nazwy|zdjecie|zdjęcie|obraz|obrazek|foto|whatsapp[ _-]image)([ _\-.]*(at)?[\d\-_ .()]*)|\d{1,4}")
_LAZY_ATTRS = ("data-src", "data-lazy-src", "data-original", "data-lazy")


def _img_tag(img: dict, *keys: str) -> str:
    return "<img " + " ".join(f'{k}="{img[k]}"' for k in keys if k in img) + ">"


def _img_url(page: Page, src: str) -> str | None:
    if not src or src.startswith("data:"):
        return None
    url = seo_audit.resolve_url(page.url, src)
    if not url:
        return None
    query = urllib.parse.parse_qs(seo_audit.split_url(url).query)
    if "/_next/image" in url and query.get("url"):
        url = seo_audit.resolve_url(page.url, query["url"][0])
    return url


def _ext(url: str) -> str:
    m = re.search(r"\.([a-z0-9]{2,5})$", seo_audit.split_url(url).path.lower())
    return m[1] if m else ""


def sniff(data: bytes) -> str:
    """Image format from the first bytes, '' when unknown."""
    head = data[:16]
    for magic, kind in ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpeg"), (b"GIF87a", "gif"),
                        (b"GIF89a", "gif"), (b"\x00\x00\x01\x00", "ico"), (b"II*\x00", "tiff"),
                        (b"MM\x00*", "tiff"), (b"8BPS", "psd")):
        if head.startswith(magic):
            return kind
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp":
        return {b"avif": "avif", b"avis": "avif", b"heic": "heic", b"heix": "heic", b"mif1": ""}.get(head[8:12], "")
    if head[:2] == b"BM":
        return "bmp"
    start = data[:1000].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if start.startswith(b"<svg") or (start.startswith((b"<?xml", b"<!--", b"<!doctype svg")) and b"<svg" in start):
        return "svg"
    return ""


_EXT_KIND = {"jpg": "jpeg", "jpeg": "jpeg", "jfif": "jpeg", "png": "png", "gif": "gif", "webp": "webp",
             "avif": "avif", "svg": "svg", "bmp": "bmp", "ico": "ico", "tif": "tiff", "tiff": "tiff",
             "heic": "heic", "heif": "heic", "psd": "psd"}
_UNSUPPORTED = frozenset({"tiff", "heic", "psd"})


def _img_alt(page: Page) -> list[dict]:
    out, generic, stuffed = [], [], []
    for img in page.parser.images:
        alt = " ".join(img.get("alt", "").split())
        if not alt:
            continue
        if _GENERIC_ALT.fullmatch(fold(alt)):
            generic.append(img)
        tokens = content_words(alt)
        chunks = [c for c in alt.split(",") if c.strip()]
        if max(Counter(tokens).values(), default=0) >= 3 or (len(chunks) >= 7 and sum(len(c.split()) <= 3 for c in chunks) == len(chunks)):
            stuffed.append(img)
    if generic:
        out.append(finding(page, "img.generic_alt", "low", f"{len(generic)} image(s) with alt text that says nothing",
                           _img_tag(generic[0], "alt", "src"), "G-GOOGLE-IMAGES-28", "G-SEO-STARTER-GUIDE-46"))
    if stuffed:
        out.append(finding(page, "img.stuffed_alt", "medium", f"{len(stuffed)} image(s) with keyword-stuffed alt",
                           _img_tag(stuffed[0], "alt"), "G-GOOGLE-IMAGES-29"))
    return out


def _img_files(page: Page) -> list[dict]:
    named, mismatch, unsupported = [], [], []
    seen: set[str] = set()
    for img in page.parser.images:
        src = next((img[k] for k in _LAZY_ATTRS if img.get(k)), "")
        url = _img_url(page, img.get("src", "")) or _img_url(page, src)
        if not url or url in seen or len(seen) >= 60:
            continue
        seen.add(url)
        stem = urllib.parse.unquote(seo_audit.split_url(url).path.rsplit("/", 1)[-1]).rsplit(".", 1)[0]
        ext = _ext(url)
        if ext and len(stem) <= 120 and _GENERIC_FILE.fullmatch(stem.lower()):
            named.append(url)
        declared = _EXT_KIND.get(ext, "")
        data = page.read_asset(url)
        real = sniff(data) if data else ""
        if real and declared and real != declared:
            mismatch.append(f"{url} is {real}")
        if (real or declared) in _UNSUPPORTED:
            unsupported.append(url)
    out = []
    if named:
        out.append(finding(page, "img.generic_filename", "low", f"{len(named)} image(s) with a generic file name",
                           named[0], "G-GOOGLE-IMAGES-24", "G-GOOGLE-IMAGES-25"))
    if mismatch:
        out.append(finding(page, "img.type_mismatch", "low", f"{len(mismatch)} image(s) whose extension lies",
                           mismatch[0], "G-GOOGLE-IMAGES-10"))
    if unsupported:
        out.append(finding(page, "img.unsupported_format", "medium",
                           f"{len(unsupported)} image(s) in a format Google Images does not index", unsupported[0],
                           "G-MOBILE-SITES-MOBILE-FIRST-INDEXING-23"))
    return out


def _img_lazy(page: Page) -> list[dict]:
    facts = page.render_facts or {}
    rendered = {_norm_url(i.get("src", "")).split("/", 1)[-1] for i in facts.get("images") or []}
    scroll_only = {i.get("data_src") for i in facts.get("images_no_src") or [] if i.get("alt", "").strip()}  # img.scroll_only reports them
    bad = []
    for img in page.parser.images:
        real = next((img[k] for k in _LAZY_ATTRS if img.get(k)), "")
        src = img.get("src", "").strip()
        if not real or real.startswith("data:") or (src and not src.startswith("data:")):
            continue
        url = _img_url(page, real)
        if real in page.scan.noscript_srcs or real in scroll_only or (url and _norm_url(url).split("/", 1)[-1] in rendered):
            continue
        bad.append(img)
    if not bad:
        return []
    return [finding(page, "img.lazy_no_src", "medium", f"{len(bad)} image(s) only in data-src: no real src for crawlers",
                    _img_tag(bad[0], "src", *_LAZY_ATTRS), "G-GOOGLE-IMAGES-02", "G-GOOGLE-IMAGES-07")]


# ---------------------------------------------------------------- links

_FUNCTIONAL_PATH = re.compile(
    r"log[_-]?(in|out)|sign[_-]?(in|up)|regist|cart|checkout|koszyk|zamowieni|logowanie|rejestracja|konto|account|"
    r"admin|search|szukaj|filter|filtr|sort|print|drukuj|[?&]", re.IGNORECASE)
_AFFILIATE_PARAMS = frozenset({"aff", "affid", "aff_id", "affiliate", "affiliate_id", "affiliateid", "irclickid",
                               "clickref", "aff_sub", "awinaffid", "partnerid", "partner_id"})
_AFFILIATE_HOSTS = re.compile(
    r"(^|\.)(amzn\.to|awin1\.com|shareasale\.com|anrdoezrs\.net|jdoqocy\.com|tkqlhce\.com|dpbolvw\.net|"
    r"kqzyfj\.com|go\.skimresources\.com|clk\.tradedoubler\.com|s\.click\.aliexpress\.com|convertiser\.com)$")
_PARTNER_TEXT = re.compile(r"affiliate link|\(affiliate\)|\(partner link\)|link (partnerski|afiliacyjny|reflink)|reflink", re.IGNORECASE)


def _is_affiliate(url: urllib.parse.SplitResult, text: str) -> bool:
    host = (url.hostname or "").lower()
    keys = {k.lower() for k, _ in urllib.parse.parse_qsl(url.query)}
    return bool(_AFFILIATE_HOSTS.search(host) or keys & _AFFILIATE_PARAMS
                or (re.search(r"(^|\.)amazon\.", host) and "tag" in keys) or _PARTNER_TEXT.search(text))


def _links(page: Page) -> list[dict]:
    site = (seo_audit.split_url(page.base or page.url).hostname or "").removeprefix("www.")
    nofollow, affiliate, fragment = [], [], []
    for a in page.parser.anchors:
        href = a.get("href", "").strip()
        joined = seo_audit.resolve_url(page.url, href) if href else None
        if not joined:
            continue
        url = seo_audit.split_url(joined)
        if url.scheme not in ("http", "https"):
            continue
        rel = set(a.get("rel", "").lower().replace(",", " ").split())
        internal = (url.hostname or "").removeprefix("www.") == site
        tag = f'<a href="{href}"' + (f' rel="{a["rel"]}"' if "rel" in a else "") + ">"
        if internal:
            if "nofollow" in rel and not rel & {"ugc", "sponsored"} and not _FUNCTIONAL_PATH.search(href) and not url_spaces.is_calendar_link(joined):
                nofollow.append(tag)
            if href.startswith(("#/", "#!")) or re.match(r"!|/\w", url.fragment):
                fragment.append(tag)
        elif not rel & {"sponsored", "nofollow"} and _is_affiliate(url, a.get("_text", "")):
            affiliate.append(tag)
    out = []
    if nofollow:
        out.append(finding(page, "links.internal_nofollow", "low", f"{len(nofollow)} internal link(s) with nofollow",
                           nofollow[0], "G-QUALIFY-OUTBOUND-LINKS-06"))
    if affiliate:
        out.append(finding(page, "links.affiliate_unqualified", "medium",
                           f"{len(affiliate)} affiliate link(s) without rel=sponsored or nofollow", affiliate[0],
                           "G-QUALIFY-OUTBOUND-LINKS-02", "G-LINKS-CRAWLABLE-20"))
    if fragment:
        out.append(finding(page, "links.fragment_routing", "medium",
                           f"{len(fragment)} link(s) to #/ routes: Google does not load content from fragments",
                           fragment[0], "G-JAVASCRIPT-SEO-BASICS-23", "G-URL-STRUCTURE-03"))
    return out


# ---------------------------------------------------------------- spam and UX


def _stuffed_paragraph(block: list[str], brand: set[str]) -> str | None:
    """One paragraph hammering a two-word phrase; endings are cut so Polish cases count as the same word."""
    if len(block) < 25:
        return None
    stems = [w[:max(4, len(w) - 3)] for w in block]
    pairs = Counter((a, b) for (a, b), (x, y) in zip(itertools.pairwise(stems), itertools.pairwise(block), strict=True)
                    if x not in _STOP_F and y not in _STOP_F and not {x, y} <= brand and not (x.isdigit() or y.isdigit()))
    if not pairs:
        return None
    (first, second), count = pairs.most_common(1)[0]
    if count >= 4 and count * 2 / len(block) >= 0.16:
        return f"one paragraph repeats '{first}… {second}…' {count}x in {len(block)} words"
    return None


def _stuffing_hit(page: Page) -> tuple[str, str] | None:
    """(what, snippet). Identical blocks count once, so repeated UI labels do not look like stuffing."""
    blocks = list(dict.fromkeys(t for chrome, t in page.scan.blocks if not chrome))
    for text in blocks:
        chunks = [content_words(c) for c in text.split(",")]
        short = [set(c) for c, raw in zip(chunks, text.split(","), strict=True) if c and len(raw.split()) <= 3]
        common = sorted(Counter(w for c in short for w in c).items(), key=lambda x: (-x[1], x[0]))[:1]  # same answer on every run
        if common and common[0][1] >= 8 and len(short) >= 0.8 * len(chunks):
            return f"comma list repeating '{common[0][0]}' {common[0][1]}x", text
    brand = set(words(page.site_name))
    tokens = [words(t) for t in blocks]
    for text, block in zip(blocks, tokens, strict=True):
        if hit := _stuffed_paragraph(block, brand):
            return hit, text
    total = sum(map(len, tokens))
    if total < 150:
        return None
    grams: Counter = Counter()
    for block in tokens:
        for n in (1, 2, 3):
            for i in range(len(block) - n + 1):
                g = tuple(block[i:i + n])
                if g[0] in _STOP_F or g[-1] in _STOP_F or set(g) <= brand or all(w.isdigit() for w in g):
                    continue
                grams[g] += 1
    for g, count in grams.most_common():
        share = count * len(g) / total
        single = len(g) == 1
        if (single and len(g[0]) >= 4 and count >= 15 and share >= 0.10) or (not single and count >= 8 and share >= 0.09):
            phrase = " ".join(g)
            sample = next((t for t in blocks if phrase in " ".join(words(t))), blocks[0])
            return f"'{phrase}' {count}x in {total} words ({share:.0%})", sample
    return None


def _keyword_stuffing(page: Page) -> list[dict]:
    hit = _stuffing_hit(page)
    if not hit:
        return []
    return [finding(page, "spam.keyword_stuffing", "medium", "Text repeats keywords unnaturally: " + hit[0], hit[1],
                    "G-SPAM-POLICIES-21", "G-SEO-STARTER-GUIDE-53")]


_HIDDEN_MIN = {"same-color": 6, "font-size-0": 8, "offscreen": 10, "opacity-0": 30}
_HIDDEN_UI = re.compile(r"sr-only|visually|screen-?reader|skip|menu|nav|accordion|tab|modal|popup|drawer|dropdown|"
                        r"carousel|slide|swiper|tooltip|cookie|consent|anim|fade|reveal|aos|motion", re.IGNORECASE)


def _hidden_rendered(page: Page) -> list[dict]:
    hits = [h for h in (page.render_facts or {}).get("hidden_text") or []
            if not h.get("in_widget") and h.get("reason") in _HIDDEN_MIN
            and h.get("words", 0) >= _HIDDEN_MIN[h["reason"]] and not _HIDDEN_UI.search(h.get("selector", ""))]
    if not hits:
        return []
    worst = max(hits, key=lambda h: (h["reason"] != "opacity-0", h["words"]))
    severity = "low" if worst["reason"] == "opacity-0" else "high"
    return [finding(page, "spam.hidden_rendered", severity,
                    f"{len(hits)} text block(s) invisible after rendering ({worst['reason']}, {worst['words']} words, "
                    f"{seo_audit.shown_selector(worst.get('selector', ''))})", worst.get("text", ""), "G-SPAM-POLICIES-18")]


_TRAP = re.compile(r"history\.(go\(\s*1\s*\)|forward\(\))|location(\.href)?\s*=\s*['\"]|"
                   r"location\.(replace|assign)\(\s*['\"]|pushState\([^)]*location\.href")


OWN_FILES, OWN_BYTES, OWN_SECONDS = 60, 10_000_000, 60.0  # most external scripts of one page to read: number, size, waiting


def _own_files(page: Page, check_id: str) -> list[str]:
    """Texts of the site's own external scripts. What does not fit the limits leaves the check undecided on this page."""
    urls = [u for u in dict.fromkeys(seo_audit.resolve_url(page.url, src) for src in page.scan.script_srcs) if u]
    out, size, end = [], 0, time.monotonic() + OWN_SECONDS
    for n, url in enumerate(urls):
        if n >= OWN_FILES or size >= OWN_BYTES or time.monotonic() >= end:
            page.unmeasured[check_id] = f"only {n} of {len(urls)} external scripts read"
            break
        if data := page.read_asset(url):
            size += len(data)
            out.append(data.decode("utf-8", "replace"))
    return out


def _back_button(page: Page) -> list[dict]:
    history = (page.render_facts or {}).get("history") or {}
    both = history.get("pushed_on_load") and history.get("popstate_handler")  # seen in the browser, so the external files are worth reading
    for script in page.scan.scripts + (_own_files(page, "spam.back_button") if both else []):
        if len(script) > 5000:  # bundles hold router code; only short hand-written snippets are judged
            continue
        code = _strip_js_comments(script)
        m = re.search(r"onpopstate\s*=|addEventListener\(\s*['\"]popstate['\"]", code)
        if not m:
            continue
        trap = _TRAP.search(code[m.end():m.end() + 300])
        if trap:
            return [finding(page, "spam.back_button", "high", "Back button is intercepted to keep or send away the user",
                            code[m.start():m.end() + trap.end()], "G-SPAM-POLICIES-42")]
    return []


_BOTS = r"(googlebot|bingbot|google-inspectiontool|adsbot-google|yandexbot|baiduspider|chrome-lighthouse)"


def _ua_sniffing(page: Page) -> list[dict]:
    for script in page.scan.scripts:
        if len(script) > 5000:
            continue
        code = _strip_js_comments(script)
        for m in re.finditer(_BOTS, code, re.IGNORECASE):
            window = code[max(0, m.start() - 200):m.end() + 100]
            if "userAgent" in window and re.search(r"\b(if|return)\b|\?", window):
                return [finding(page, "spam.ua_sniffing", "medium", "Script branches on a search bot user agent",
                                code[max(0, m.start() - 80):m.end() + 60].strip(), "G-SPAM-POLICIES-04")]
    return []


def _short_scripts(page: Page) -> list[str]:
    return [_strip_js_comments(s) for s in page.scan.scripts if len(s) <= 5000]


def _language_redirect(page: Page) -> list[dict]:
    for code in _short_scripts(page):
        m = re.search(r"navigator\.(language|languages|userLanguage)\b", code)
        go = re.search(r"location(\.href)?\s*=[^=]|location\.(replace|assign)\(", code[m.end():]) if m else None
        if m and go and not re.search(r"addEventListener\(\s*['\"](click|change)|onclick|onchange", code):
            return [finding(page, "redirect.language", "medium", "Page sends the visitor to another language by browser setting: offer a link instead",
                            code[m.start():m.end() + go.end() + 60], "G-MANAGING-MULTI-REGIONAL-SITES-11")]
    return []


def _hash_stripped(page: Page) -> list[dict]:
    for code in _short_scripts(page):
        m = re.search(r"history\.replaceState\([^;]*location\.pathname(?![^;]*hash)[^;]*\)|location\.hash\s*=\s*(''|\"\")", code)
        if m and not re.search(r"['\"](click|submit|close|hashchange)['\"]", code[:m.start()]):
            return [finding(page, "url.hash_stripped", "low", "Script removes the #part of the address on load: links to a section stop working",
                            m[0], "G-SNIPPET-17")]
    return []


def _onclick_links(page: Page) -> list[dict]:
    if not page.scan.onclick:
        return []
    return [finding(page, "links.onclick", "medium", f"{len(page.scan.onclick)} element(s) open an address by script instead of <a href>: Google does not follow them",
                    page.scan.onclick[0], "G-LINKS-CRAWLABLE-02")]


_COMMENT_HEAD = re.compile(r"(\d+\s+)?(reader |user )?(comments?|komentarz\w*|athugasemdir|ummæli|kommentare?)\b.{0,12}$", re.IGNORECASE)
_COMMENT_BOX = re.compile(r"(^|[\s_-])(comments|comment-list|komentarze)($|[\s_-])", re.IGNORECASE)


_REVIEW_HEAD = re.compile(r"(\d+\s+)?((customer|reader|user|guest|our|nasze|kunden)\s*)?(reviews?|opinie|recenzje|bewertungen|rezensionen|umsagnir)"
                          r"(\s+(klient\w+|kupuj\w+|czytelnik\w+|użytkownik\w+|gości|from \w+|von \w+|viðskiptavina))?(\s*\(\d+\))?\s*:?$", re.IGNORECASE)
_REVIEW_BOX = re.compile(r"(^|[\s_-])(reviews|review-list|opinie|bewertungen|kundenbewertungen|rezensionen|umsagnir)($|[\s_-])", re.IGNORECASE)
_REVIEW_ITEM = re.compile(r"(^|\s)(review|review-item|(customer|user|product)-review|opinia|bewertung|rezension|umsogn)($|\s)", re.IGNORECASE)
# where the owner sends people to read or write more reviews: not a link left by a reader
_REVIEW_SITES = re.compile(r"(^|\.)(google\.[a-z.]+|g\.page|goo\.gl|facebook\.com|trustpilot\.com|tripadvisor\.[a-z.]+|booking\.com|yelp\.[a-z.]+|ceneo\.pl|opineo\.pl"
                           r"|allegro\.pl|znanylekarz\.pl|trustedshops\.[a-z.]+|trustmate\.io|provenexpert\.com|jameda\.de|airbnb\.[a-z.]+)$", re.IGNORECASE)


def _comment_links(page: Page) -> list[dict]:
    """Links that readers left in comments and reviews."""
    host = seo_audit.split_url(page.base or page.url).hostname
    bad: dict[str, list[str]] = {}
    for a, raw, where in page.scan.reader_links:
        h = seo_audit.split_url(seo_audit.resolve_url(page.url, a.get("href", "").strip()) or "").hostname
        if h and h != host and not {"ugc", "nofollow", "sponsored"} & set(a.get("rel", "").lower().split()) and not (where != "comments" and _REVIEW_SITES.search(h)):
            bad.setdefault(where, []).append(raw)
    return [finding(page, "links.comment_unqualified", "high" if where == "review" else "medium",
                    f"{len(raws)} link(s) in reader {'comments' if where == 'comments' else 'reviews'} without rel=\"ugc\" or nofollow", raws[0],
                    "G-LINKS-CRAWLABLE-21", *(() if where == "comments" else ("G-QUALIFY-OUTBOUND-LINKS-03",)))
            for where, raws in bad.items()]


def _on_click(page: Page) -> list[dict]:
    for code in _short_scripts(page):
        m = re.search(r"(addEventListener\(\s*['\"]click['\"]|\.onclick\s*=)", code)
        body = code[m.end():m.end() + 400] if m else ""
        put = re.search(r"(innerHTML|insertAdjacentHTML|textContent)\b[^;'\"`]*(['\"`])", body)
        if not m or not put:
            continue
        text = re.sub(r"<[^>]*>", " ", code[m.end() + put.end():].split(put[2] + ";", 1)[0])
        if len(text.split()) >= 12:
            return [finding(page, "render.on_click", "medium", "Text is put on the page only after a click: Google does not click, so it never sees it",
                            " ".join(text.split())[:160], "G-LAZY-LOADING-03", "G-MOBILE-SITES-MOBILE-FIRST-INDEXING-10")]
    return []


_ERROR = re.compile(r"\b(Uncaught )?(TypeError|ReferenceError|SyntaxError|RangeError): \S[^.<]{5,80}|\b(Fatal error|Parse error|Warning): .{5,120} on line \d+"
                    r"|Traceback \(most recent call last\)")


def _error_text(page: Page) -> list[dict]:
    def text(*unread: str) -> str:
        return " ".join(_TAG.sub(" ", without(page.rendered_html or page.html, *unread)).split())

    m = _ERROR.search(text("pre", "code", "script", "style"))
    if not m and page.rendered_html:  # inside <pre> it may be a lesson about errors, unless only a script put it there
        m = _ERROR.search(text("script", "style"))
        m = None if m and m[0] in page.html else m
    return [finding(page, "page.error_text", "medium", "A program error is printed on the page for visitors and Google", m[0], "G-FIX-SEARCH-JAVASCRIPT-19")] if m else []


def _list_positions(page: Page) -> list[dict]:
    for kind, got in schema_check.positions(page.html):
        numbers = [int(g) for g in got if re.fullmatch(r"-?\d{1,9}", g)]
        if numbers and min(numbers) != 1:
            rule = "G-BREADCRUMB-15" if kind == "BreadcrumbList" else "G-CAROUSEL-19"
            return [finding(page, "schema.position", "medium", f"{kind}: positions must start at 1, here they start at {min(numbers)}",
                            f"position: {', '.join(got[:6])}", rule)]
    return []


def _interstitial(page: Page) -> list[dict]:
    for o in (page.render_facts or {}).get("overlays") or []:
        kind, text = o.get("looks_like"), o.get("text", "")
        late = o.get("at") != "load"  # opened by a timer or by scrolling: only a sign-up or an offer is surely an advert
        legal = kind == "unknown" and re.search(r"cookie|ciasteczk|prywatno|privacy|persónuvernd|zgod", text, re.IGNORECASE)
        if o.get("coverage", 0) < 0.5 or kind not in (("promo",) if late else ("promo", "unknown")) or legal:
            continue
        when = "while the visitor reads" if late else "on load"
        return [finding(page, "ux.interstitial", "medium" if kind == "promo" else "low",
                        f"Overlay covers {o['coverage']:.0%} of the mobile screen {when} ({seo_audit.shown_selector(o.get('selector', ''))})",
                        text or o.get("selector", ""), "G-AVOID-INTRUSIVE-INTERSTITIALS-01",
                        "G-AVOID-INTRUSIVE-INTERSTITIALS-02")]
    return []


# ---------------------------------------------------------------- rendered vs server HTML


def _local(page: Page, url: str) -> str:
    """Path+query for same-site URLs (dist mode renders on a local server), else the URL."""
    if seo_audit.resolve_url(url, "") is None:
        return url  # not an address: links.malformed_url names it
    sp = seo_audit.split_url(url.split("#")[0])
    facts = page.render_facts or {}
    hosts = {seo_audit.split_url(u or "").netloc for u in (page.url, page.base, facts.get("url"), facts.get("final_url"))}
    if sp.netloc.removeprefix("www.") in {h.removeprefix("www.") for h in hosts if h}:
        return (re.sub(r"/(index\.html?)?$", "", sp.path) or "/") + (f"?{sp.query}" if sp.query else "")
    return url


def _content_diff(page: Page) -> list[dict]:
    facts = page.render_facts
    if not facts or facts.get("error") or "title" not in facts:
        return []
    if _norm_url(facts.get("url", "")) != _norm_url(facts.get("final_url", facts.get("url", ""))):
        return []  # redirect.js covers it
    p = page.parser

    def diff(sev: str, message: str, evidence: str, *rules: str) -> dict:
        return finding(page, "render.content_diff", sev, message, evidence, *rules)

    out = []
    title = " ".join(facts.get("title", "").split())
    if title and title != p.title:
        out.append(diff("low", "Title differs after JavaScript", f"server: {p.title[:80]!r} rendered: {title[:80]!r}"))
    before = {_local(page, seo_audit.resolve_url(page.url, c.get("href", "")) or "") for c in p.rel("canonical") if c.get("href")}
    after = {_local(page, c) for c in facts.get("canonical") or [] if c}
    if after and after != before:
        rule = "G-JAVASCRIPT-SEO-BASICS-12" if before else "G-JAVASCRIPT-SEO-BASICS-24"
        out.append(diff("high" if before else "medium", "Canonical is changed or added by JavaScript",
                        f"server: {sorted(before)} rendered: {sorted(after)}", rule))
    server_robots: set[str] = set()
    for v in p.meta("robots") + p.meta("googlebot"):
        server_robots |= seo_audit.robots_directives(v)
    js_robots: set[str] = set()
    for v in facts.get("robots") or []:
        js_robots |= seo_audit.robots_directives(v)
    changed = (server_robots ^ js_robots) & {"noindex", "none", "nofollow"}
    if changed:
        out.append(diff("high", f"JavaScript changes robots rules ({', '.join(sorted(changed))})",
                        " | ".join(facts.get("robots") or []) or "removed", "G-SPECIAL-TAGS-22"))
    server_words = len(words(p.visible_text))
    main = facts.get("main_text", "")
    if server_words > seo_audit.SHELL_WORDS and len(words(main)) >= max(2 * server_words, server_words + 150):
        out.append(diff("low", f"Most text exists only after JavaScript ({server_words} -> {len(words(main))} words)",
                        " ".join(main.split())[:200]))
    server_links = {_local(page, seo_audit.resolve_url(page.url, a.get("href", "")) or "") for a in p.anchors}
    new = sorted({_local(page, a.get("href", "")) for a in facts.get("links") or []
                  if a.get("href", "").startswith("http")} - server_links)
    new = [u for u in new if u.startswith("/")]
    if len(new) >= 5 and server_words > seo_audit.SHELL_WORDS:
        out.append(diff("low", f"{len(new)} internal links exist only after JavaScript", ", ".join(new[:5])))
    return out


# ---------------------------------------------------------------- language

_LANG_WORDS = {
    "en": "the and of to is you that for with are this our your we be have from or not",
    "pl": "się nie na jest że do oraz dla jak który które czy po przez są ale już tylko można",
    "de": "der die und das ist nicht mit für auf ein eine sie wir den auch werden bei",
    "is": "og að er sem við ekki til fyrir með þú það eru þér okkar eða hann",
    "es": "que los las por para con una del como más pero sus este son",
    "fr": "les des est pour que dans une avec sur vous nous pas sont aux cette",
    "it": "che per non con una sono della gli nel più alla questo anche",
    "nl": "het een van en niet met voor zijn ook naar wij deze wordt",
    "sv": "och att det som är för med inte den har till av vi kan",
}
_LANG_SETS = {k: frozenset(v.split()) for k, v in _LANG_WORDS.items()}
_SAME_FAMILY = frozenset({"da", "no", "nb", "nn", "sv"})


def detect_language(text: str) -> str | None:
    """Language of a text by function words; None unless the result is clear."""
    tokens = re.findall(r"[^\W\d_]+", text.lower())
    if len(tokens) < 50:
        return None
    shares = sorted(((sum(t in s for t in tokens) / len(tokens), k) for k, s in _LANG_SETS.items()), reverse=True)
    (top, lang), (second, _) = shares[0], shares[1]
    return lang if top >= 0.12 and top >= 2 * second else None


def _lang_mismatch(page: Page) -> list[dict]:
    text = " ".join(t for _, t in page.scan.blocks)
    found = detect_language(text)
    if not found:
        return []
    declared = [("<html lang>", page.parser.lang or "")]
    declared += [("self hreflang", link.get("hreflang", "")) for link in page.parser.rel("alternate")
                 if link.get("hreflang", "").lower() != "x-default"
                 and _norm_url(seo_audit.resolve_url(page.url, link.get("href", "")) or "") == _norm_url(page.url)]
    for where, code in declared:
        primary = code.split("-")[0].split("_")[0].lower()
        if primary not in _LANG_SETS and primary not in _SAME_FAMILY:
            continue
        if primary == found or (primary in _SAME_FAMILY and found in _SAME_FAMILY):
            continue
        return [finding(page, "lang.mismatch", "medium", f"{where} says {seo_audit.shown(code)} but the text reads as '{found}'",
                        text[:200])]
    return []


# ---------------------------------------------------------------- articles and dates

_MONTH_RE = schema_check.MONTH_AS_WRITTEN_RE
_DATE_RE = (r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}\.\d{4}|\d{1,2}(?:st|nd|rd|th|\.)?\s+(?:" + _MONTH_RE +
            r")\.?,?\s+\d{4}|(?:" + _MONTH_RE + r")\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})")
_LABEL_RE = (r"(?:opublikowan[oya]|data publikacji|data aktualizacji|zaktualizowan[oya]|ostatnia aktualizacja|"
             r"aktualizacja|published|posted|last updated|updated|last modified|birt|uppfært)"
             r"(?:\s+(?:on|at|dnia|w dniu))?\s*[:\-–]?\s*")


_PUBLISHED = re.compile(r"^(opublikowan|data publikacji|published|posted|birt)", re.IGNORECASE)
_MODIFIED = re.compile(r"^(data aktualizacji|zaktualizowan|ostatnia aktualizacja|aktualizacja|last updated|updated|last modified|uppfært)", re.IGNORECASE)


def visible_date(text: str) -> date | None:
    """First date of a fragment in ISO, dd.mm.yyyy or month-name form."""
    m = re.search(_DATE_RE, text, re.IGNORECASE)
    if not m:
        return None
    s = m[0].lower()
    try:
        if "-" in s:
            return date.fromisoformat(s)
        if re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", s):
            d, mo, y = map(int, s.split("."))
            return date(y, mo, d)
        month = next(schema_check.MONTHS[fold(w)] for w in re.findall(r"[^\W\d_]+", s) if fold(w) in schema_check.MONTHS)
        nums = list(map(int, re.findall(r"\d+", s)))
        return date(nums[-1], month, nums[0])
    except (ValueError, StopIteration):
        return None


def _labelled_dates(page: Page) -> list[tuple[date, str]]:
    out = []
    for m in re.finditer(_LABEL_RE + "(" + _DATE_RE + ")", page.scan.text, re.IGNORECASE):
        d = visible_date(m[1])
        if d:
            out.append((d, m[0]))
    for attrs, text in page.scan.times:
        if re.search(r"datepublished|datemodified|published|updated", f"{attrs.get('itemprop', '')} {attrs.get('class', '')}", re.IGNORECASE):
            d = parse_date(attrs.get("datetime", "")) or visible_date(text)
            if d:
                out.append((d, f"<time datetime=\"{attrs.get('datetime', '')}\">{text}</time>"))
    return out


_NOT_PAGE_DATES = frozenset({"Comment", "Review", "Offer", "Event", "JobPosting", "Question", "Answer"})


def shown_date(page: Page) -> str:
    """Why this page counts as one that shows a date ("" = none): an element, a labelled date in the text, or the markup."""
    if any(re.match(r"\d{4}-", a.get("datetime", "").strip()) for a, _ in page.scan.times):
        return "<time> element"
    if labelled := _labelled_dates(page):
        return f"date in the text: {seo_audit.shown(labelled[0][1][:60])}"
    if marked := _markup_dates(page):
        return f"{marked[0][0]} in markup"
    return ""


def _markup_dates(page: Page) -> list[tuple[str, date, str]]:
    out = []
    for node in page.nodes:
        if _types(node) & _NOT_PAGE_DATES:
            continue
        for key in ("datePublished", "dateModified"):
            d = parse_date(str(node.get(key, ""))) if node.get(key) else None
            if d:
                out.append((key, d, f'"{key}": "{node[key]}"'))
    for key, prop in (("datePublished", "article:published_time"), ("dateModified", "article:modified_time")):
        for v in page.parser.meta_prop(prop):
            d = parse_date(v)
            if d:
                out.append((key, d, f'{prop}="{v}"'))
    return out


def _is_article(page: Page) -> bool:
    if seo_audit.split_url(page.url).path in ("", "/"):
        return False
    if any(_types(n) & seo_audit.ARTICLE_TYPES for n in page.nodes):
        return True
    return (page.parser.meta_prop("og:type") or [""])[0].lower() == "article"


def _article(page: Page) -> list[dict]:
    if not _is_article(page):
        return []
    out = []
    what = (page.parser.title or page.path)[:120]
    author = (any(n.get("author") for n in page.nodes) or "author" in page.scan.marks
              or page.parser.meta("author") or page.parser.meta_prop("article:author")
              or re.search(r"\b(Autor(ka)?|Author)\s*:|\b(Written by|Napisał[a]?|Höfundur)\b|(^|\s)By [A-ZŁŚŻ]\w+ [A-ZŁŚŻ]",
                           page.scan.text))
    if not author:
        out.append(finding(page, "article.no_author", "low", "Article with no visible or marked-up author", what,
                           "G-ARTICLE-11"))
    if not (visible_date(page.scan.text) or page.scan.times):
        out.append(finding(page, "article.no_date", "low", "Article shows no publication or update date", what,
                           "G-PUBLICATION-DATES-02"))
    return out


@functools.lru_cache(maxsize=4)
def _lastmods(sitemap: bytes) -> dict[str, str]:
    """Address -> <lastmod> of a sitemap, read once for all pages."""
    try:
        root = seo_audit.parse_xml(sitemap)
    except ET.ParseError:
        return {}
    out: dict[str, str] = {}
    for entry in root.iter():
        if entry.tag.rpartition("}")[2] != "url":
            continue
        loc = (entry.findtext("{*}loc") or "").strip()
        if seo_audit.resolve_url(loc, ""):
            out.setdefault(_norm_url(loc), (entry.findtext("{*}lastmod") or "").strip())
    return out


def _sitemap_lastmod(page: Page) -> date | None:
    data = page.read_asset(urllib.parse.urljoin(page.base or page.url, "/sitemap.xml"))
    return parse_date(_lastmods(data).get(_norm_url(page.url), "")) if data else None


def _dates(page: Page) -> list[dict]:
    markup, shown = _markup_dates(page), _labelled_dates(page)
    out = []
    limit = page.today + timedelta(days=1)
    future = [ev for _, d, ev in markup if d > limit] + [ev for d, ev in shown if d > limit]
    if future:
        out.append(finding(page, "date.future", "medium", "Publication or update date is in the future", future[0],
                           "G-PUBLICATION-DATES-11"))
    near = timedelta(days=1)
    if markup and not shown and page.scan.times and _is_article(page):
        # an unlabelled <time>: a mismatch only when no date anywhere on the page equals the marked-up one
        every = [visible_date(m[0]) for m in re.finditer(_DATE_RE, page.scan.text, re.IGNORECASE)]
        every += [parse_date(a.get("datetime", "")) for a, _ in page.scan.times]
        first = next(((d, f'<time datetime="{a.get("datetime", "")}">{t}</time>') for a, t in page.scan.times
                      if (d := parse_date(a.get("datetime", "")) or visible_date(t))), None)
        if first and not any(d and abs(d - m) <= near for d in every for _, m, _ in markup):
            shown = [first]
    by_label = [(ev, have[0][1]) for key, label in (("datePublished", _PUBLISHED), ("dateModified", _MODIFIED))
                if (seen := [(d, ev) for d, ev in shown if label.search(ev)]) and (have := [(m, ev) for k, m, ev in markup if k == key])
                and not any(abs(d - m) <= near for d, _ in seen for m, _ in have) for ev in [seen[0][1]]]
    if by_label:
        out.append(finding(page, "date.mismatch", "medium", "Visible date differs from the structured data date",
                           f"{by_label[0][0]} vs {by_label[0][1]}", "G-PUBLICATION-DATES-10"))
    elif markup and shown and not any(abs(d - m) <= near for d, _ in shown for _, m, _ in markup):
        out.append(finding(page, "date.mismatch", "medium", "Visible date differs from the structured data date",
                           f"{shown[0][1]} vs {markup[0][2]}", "G-PUBLICATION-DATES-10"))
    elif markup:
        lastmod = _sitemap_lastmod(page)
        newest = max(d for _, d, _ in markup)
        if lastmod and lastmod < newest - near:
            out.append(finding(page, "date.mismatch", "low", "Sitemap lastmod is older than the page's own date",
                               f"lastmod {lastmod.isoformat()} vs {markup[-1][2]}"))
        elif lastmod and _is_article(page) and lastmod > newest + timedelta(days=30):
            out.append(finding(page, "date.mismatch", "low", "Sitemap lastmod is much newer than the date the article gives: Google trusts lastmod only when it is true",
                               f"lastmod {lastmod.isoformat()} vs {markup[-1][2]}", "G-BUILD-SITEMAP-16"))
    return out


# ---------------------------------------------------------------- video and favicon


_PLAYER = re.compile(r"^<(iframe|embed|object)\b|video|player|youtu|vimeo|film", re.IGNORECASE)


def _video(page: Page) -> list[dict]:
    if any("VideoObject" in _types(n) for n in page.nodes):
        tags = (m[0] for m in _TAG.finditer(without(page.html + (page.rendered_html or ""), "script")))
        if not any(_PLAYER.search(tag) for tag in tags if not re.match(r"<(link|meta)\b", tag, re.IGNORECASE)):
            return [finding(page, "video.no_markup", "low", "VideoObject markup, but no video to watch on this page",
                            '"@type": "VideoObject"', "G-VIDEO-32", "G-SD-POLICIES-13")]
    def decorative(tag: str, a: dict) -> bool:
        return tag == "video" and "muted" in a and ("loop" in a or ("autoplay" in a and "controls" not in a))

    real = [(t, a) for t, a in page.scan.videos if not decorative(t, a)]
    if not real or any("VideoObject" in _types(n) for n in page.nodes):
        return []
    if "VideoObject" in page.parser.itemtypes or page.parser.meta_prop("og:video"):
        return []
    return [finding(page, "video.no_markup", "low", "Video without VideoObject markup (matters if it is a watch page)",
                    real[0][1]["_raw"], "G-VIDEO-02")]


def image_size(data: bytes) -> tuple[int, int] | None:
    """Largest (width, height) of a PNG, ICO, GIF, JPEG, WebP or BMP; None if unreadable."""
    kind = sniff(data)
    try:
        if kind == "png":
            return struct.unpack(">II", data[16:24])
        if kind == "gif":
            return struct.unpack("<HH", data[6:10])
        if kind == "bmp":
            w, h = struct.unpack("<ii", data[18:26])
            return w, abs(h)
        if kind == "ico":
            count = struct.unpack("<H", data[4:6])[0]
            sizes = [(data[6 + 16 * i] or 256, data[7 + 16 * i] or 256) for i in range(count)]
            return max(sizes, key=lambda s: s[0] * s[1]) if sizes else None
        if kind == "jpeg":
            return _jpeg_size(data)
        if kind == "webp":
            return _webp_size(data)
    except (struct.error, IndexError):
        return None
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    return None


def _webp_size(data: bytes) -> tuple[int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8X":
        return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    if chunk == b"VP8 ":
        w, h = struct.unpack("<HH", data[26:30])
        return w & 0x3FFF, h & 0x3FFF
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def _favicon(page: Page) -> list[dict]:
    """Judged on the home page only: Google takes one favicon per site from there."""
    if seo_audit.split_url(page.url).path not in ("", "/"):
        return []
    site = seo_audit.split_url(page.base or page.url).netloc
    problems = []
    for link in page.parser.rel("icon"):
        href = link.get("href", "").strip()
        url = seo_audit.resolve_url(page.url, href) if href else None
        if not url or seo_audit.split_url(url).netloc != site:
            return []  # data: URI or CDN icon: cannot be read, assume fine
        data = page.read_asset(url)
        if data is None:
            problems.append(("medium", f"Favicon file is missing: {seo_audit.shown(href)}", href, "G-FAVICON-IN-SEARCH-02"))
            continue
        size = image_size(data)
        if sniff(data) == "svg" or not size:
            return []
        w, h = size
        if w != h:
            problems.append(("low", f"Favicon is not square ({w}x{h})", href, "G-FAVICON-IN-SEARCH-12"))
        elif w < 48:
            problems.append(("low", f"Favicon is only {w}x{h}; use at least 48x48", href, "G-FAVICON-IN-SEARCH-13"))
        else:
            return []
    if not problems:
        return []
    sev, message, href, rule = problems[0]
    return [finding(page, "favicon.bad", sev, message, f'<link rel="icon" href="{href}">', rule)]


def _sideways_scroll(page: Page) -> list[dict]:
    narrow = (page.render_facts or {}).get("narrow") or {}
    over = narrow.get("scroll_width", 0) - narrow.get("width", 0)
    if over <= 1:
        return []
    return [finding(page, "ux.sideways_scroll", "medium", f"Page is {narrow['scroll_width']} px wide on a {narrow['width']} px phone: it scrolls sideways",
                    narrow.get("element", ""), "G-PAGE-EXPERIENCE-06")]


def _shown_area(image: dict) -> float:
    return image.get("displayedWidth", 0) * image.get("displayedHeight", 0)


def _lazy_first_view(page: Page) -> list[dict]:
    facts = page.render_facts or {}
    big = [i for i in facts.get("images") or [] if i.get("in_first_viewport") and i.get("loading") == "lazy"
           and _shown_area(i) >= 37_000]  # a tenth of the first screen
    first = [i for i in facts.get("images") or [] if i.get("in_first_viewport") and i.get("loading") != "lazy"]
    if not big or any(_shown_area(i) >= 0.9 * max(map(_shown_area, big)) for i in first):  # the main picture is loaded at once
        return []
    return [finding(page, "img.lazy_first_view", "medium", "A large image on the first screen is lazy-loaded, so it appears late",
                    big[0].get("src", ""), "G-LAZY-LOADING-04")]


_HOURS_RE = re.compile(r"\b(\d{1,2})[:.](\d{2})\s*(?:-|–|—|do|to|til)\s*(\d{1,2})[:.](\d{2})\b")


def _hours(page: Page) -> list[dict]:
    """Opening hours in LocalBusiness markup must be among the hours the page shows (when it shows any)."""
    marked: list[tuple[tuple[int, ...], str]] = []
    for node in page.nodes:
        if "OpeningHoursSpecification" in _types(node) and node.get("opens") and node.get("closes"):
            t = [re.match(r"(\d{1,2}):(\d{2})", str(node[k])) for k in ("opens", "closes")]
            opens, closes = t
            if opens and closes:
                key = (int(opens[1]), int(opens[2]), int(closes[1]), int(closes[2]))
                if key[:2] != key[2:]:  # 00:00-00:00 = closed
                    marked.append((key, f'"opens": "{node["opens"]}", "closes": "{node["closes"]}"'))
        value = node.get("openingHours")
        for text in value if isinstance(value, list) else [value] if value else []:
            marked += [(tuple(map(int, m.groups())), f'"openingHours": "{text}"') for m in _HOURS_RE.finditer(str(text))]
    shown = {tuple(map(int, m.groups())) for m in _HOURS_RE.finditer(page.scan.text)}
    wrong = [(key, ev) for key, ev in marked if key not in shown]
    if not shown or not wrong:
        return []
    near = max(_HOURS_RE.finditer(page.scan.text), key=lambda m: sum(a == b for a, b in zip(map(int, m.groups()), wrong[0][0], strict=True)))  # same day, most likely
    return [finding(page, "schema.hours_mismatch", "medium", "Opening hours in the markup are not the hours shown on the page",
                    f"{wrong[0][1]} vs shown {near[0]}", "G-SD-POLICIES-18", "G-SD-POLICIES-13")]


_CHECKS: tuple[Callable[[Page], list[dict]], ...] = (
    _title_generic, _title_stuffed, _title_h1, _description, _head_invalid, _meta_in_body, _meta_conflict,
    _unavailable_after, _viewport, _meta_refresh, _redirect_js, _canonical, _url_quality, _img_alt, _img_files,
    _img_lazy, _links, _keyword_stuffing, _hidden_rendered, _back_button, _ua_sniffing, _interstitial,
    _content_diff, _lang_mismatch, _article, _dates, _video, _favicon, _sideways_scroll, _lazy_first_view, _hours,
    _list_positions, _language_redirect, _hash_stripped, _onclick_links, _comment_links, _on_click, _error_text,
)


def check(page: Page) -> list[dict]:
    return [f for run in _CHECKS for f in run(page)]
