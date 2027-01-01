#!/usr/bin/env python3
"""Where the pages of a whole-site audit come from: a built folder (DistSource) or a running site (LiveSource). Stdlib only.

Every URL the audit sees is written with the PUBLIC origin (`base`). LiveSource maps it to the address it really fetches,
so a local server (http://localhost:3100) can be audited under its public address.
"""
from __future__ import annotations

import concurrent.futures as cf
import hashlib
import json
import mimetypes
import re
import threading
import time
import urllib.parse
from dataclasses import dataclass, field, replace
from functools import cached_property
from html.parser import HTMLParser
from pathlib import Path
from typing import ClassVar

import cpu_limit
import schema_check
import seo_audit as sa

HTML_SUFFIXES = (".html", ".htm")
MAX_HOPS = 10
CACHE_BYTES = 50 * 1024 * 1024  # bodies kept for a second look; older ones are fetched again when needed
PROBE_BYTES = 64 * 1024  # enough to see that a file is there and what it is
HTML_BUDGET = 100_000_000  # characters of HTML of all pages together; parsed they take about 30 times as many bytes
BATCH = 16  # pages held in memory before they are read
WAIT_SECONDS = 3600  # waiting for answers, all requests of one audit together (four run at once)
GIVE_UP = 3  # addresses that stay at HTTP 429 after the retries: from then on the audit does not wait any more
PROBE_PATH = "/seo-audit-this-page-does-not-exist-7f3a9c/"
DROP_QUERY = re.compile(r"^(utm_\w+|fbclid|gclid|msclkid|mc_[ce]id)$", re.IGNORECASE)


PARSE_SECONDS = 30.0  # computing time for reading the HTML of one page


@dataclass
class Hit:
    """Answer to one request, after redirects."""
    url: str  # final URL, public origin
    status: int  # 0 = could not be measured
    headers: dict = field(default_factory=dict)
    body: bytes = b""
    redirects: list[tuple[int, str]] = field(default_factory=list)
    error: str = ""
    stands_in: str = ""  # there is no such page: a hosting rule answers 200 with this one
    variant_of: str = ""  # static hosting serves this file under another address (slash / .html): that address
    no_answer: str = ""  # why this answer says nothing about the address (busy server, timeout, filter against bots)
    length: int = 0  # size of a body that is no longer kept
    was_html: bool | None = None

    def without_body(self) -> Hit:
        return replace(self, body=b"", length=self.length or len(self.body), was_html=self.is_html)

    @property
    def is_html(self) -> bool:
        if self.was_html is not None:
            return self.was_html
        return "html" in self.headers.get("content-type", "") or (not self.headers.get("content-type") and b"<html" in self.body[:2000].lower())


def origin_of(url: str) -> str:
    sp = urllib.parse.urlsplit(url)
    return f"{sp.scheme.lower()}://{sp.netloc.lower()}"


def clean_url(url: str) -> str:
    """Comparable form: no fragment, lower-case scheme and host, no default port, percent-encoded path and query, '/' for an empty path.
    A malformed address (http://host:abc/) comes back as it is: links.malformed_url names it."""
    if sa.resolve_url(url, "") is None:
        return url
    sp = urllib.parse.urlsplit(url)
    host = (sp.hostname or "").lower()
    port = f":{sp.port}" if sp.port and (sp.scheme.lower(), sp.port) not in (("http", 80), ("https", 443)) else ""
    path = urllib.parse.quote(urllib.parse.unquote(sp.path or "/"), safe="/:@!$&'()*+,;=~-._")
    return urllib.parse.urlunsplit((sp.scheme.lower(), host + port, path, sa.ascii_url(sp.query), ""))


def drop_tracking(url: str) -> str:
    sp = urllib.parse.urlsplit(url)
    if not sp.query:
        return url
    kept = [p for p in sp.query.split("&") if not DROP_QUERY.match(p.split("=", 1)[0])]
    return urllib.parse.urlunsplit((sp.scheme, sp.netloc, sp.path, "&".join(kept), sp.fragment))


def path_of(url: str) -> str:
    sp = urllib.parse.urlsplit(url)
    return (sp.path or "/") + (f"?{sp.query}" if sp.query else "")


def page_variants(url: str) -> list[str]:
    """Addresses that usually show the same page: with/without slash, /index.html, .html."""
    sp = urllib.parse.urlsplit(url)
    p = sp.path or "/"
    stem = re.sub(r"(/index)?\.html?$", "", p) if p.endswith(HTML_SUFFIXES) else p
    stem = stem.rstrip("/")
    paths = [f"{stem}/", stem or "/", f"{stem}.html" if stem else "/", f"{stem}/index.html"]
    return [urllib.parse.urlunsplit((sp.scheme, sp.netloc, q, "", "")) for q in dict.fromkeys(paths) if q != p]


class _Outline(HTMLParser):
    """ids, main text without navigation, and where each link sits."""
    SKIP: ClassVar[frozenset[str]] = frozenset({"script", "style", "noscript", "template", "svg", "title"})
    ASIDE: ClassVar[frozenset[str]] = frozenset({"nav", "aside"})
    CHROME: ClassVar[frozenset[str]] = frozenset({"header", "nav", "footer", "aside", "dialog"})
    VOID: ClassVar[frozenset[str]] = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.ids: set[str] = set()
        self.stack = sa.TagStack()
        self.mains: list[int] = []  # stack depths of elements with role=main
        self.main: list[str] = []
        self.rest: list[str] = []
        self.has_main = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.ids.update(v for v in (a.get("id"), a.get("name") if tag in ("a", "map") else None) if v)
        if tag in self.VOID:
            return
        if a.get("role") == "main":
            self.mains.append(len(self.stack))
        self.has_main = self.has_main or tag == "main" or bool(self.mains)
        self.stack.push(tag)

    def handle_endtag(self, tag):
        self.stack.close(tag)
        while self.mains and self.mains[-1] >= len(self.stack):
            self.mains.pop()

    def handle_data(self, data):
        if not data.strip() or self.stack.any_of(self.SKIP):
            return
        if (self.mains or "main" in self.stack) and not self.stack.any_of(self.ASIDE):
            self.main.append(data)
        elif not self.stack.any_of(self.CHROME):
            self.rest.append(data)


@dataclass
class SitePage:
    url: str
    hit: Hit
    html: str
    parser: sa.PageParser
    ids: set[str]
    main_text: str
    rendered_html: str | None = None
    render_facts: dict | None = None
    render_error: str = ""  # why the browser did not finish this page
    ignore_noindex: bool = False  # a preview that is noindexed on purpose
    types: list[str] = field(default_factory=list)  # structured data types
    features: list[str] = field(default_factory=list)  # site features seen on this page

    @property
    def path(self) -> str:
        return path_of(self.url)

    @property
    def robots_values(self) -> list[str]:
        return [*self.parser.meta("robots"), *self.parser.meta("googlebot"), self.hit.headers.get("x-robots-tag", "")]

    @property
    def noindex(self) -> bool:
        return not self.ignore_noindex and any(sa.is_noindex(v) for v in self.robots_values)

    @cached_property
    def canonical(self) -> str | None:
        """Absolute canonical from <link> or the Link header; None when missing, malformed or given twice."""
        hrefs = [c.get("href", "") for c in self.parser.rel("canonical")]
        for value in self.hit.headers.get("link", "").split("<")[1:]:  # one look at each value: a pattern over the whole header is quadratic
            target, end, rest = value.partition(">")
            if end and re.match(r"\s*;[^,]*\brel=\"?canonical", rest, re.IGNORECASE):
                hrefs.append(target)
        if len(set(hrefs)) != 1 or not hrefs[0].strip():
            return None
        absu = sa.resolve_url(self.url, hrefs[0].strip())
        return clean_url(absu) if absu else None

    @property
    def canonicalised_away(self) -> bool:
        return self.canonical is not None and self.canonical != clean_url(self.url)

    @property
    def indexable(self) -> bool:
        return self.hit.status == 200 and not self.noindex and not self.canonicalised_away

    @cached_property
    def rendered_ids(self) -> set[str]:
        return set(re.findall(r"\b(?:id|name)=[\"']([^\"'<>]+)", self.rendered_html or ""))

    def links(self) -> list[tuple[str, dict]]:
        """Followable links of the server HTML: (absolute address, attributes)."""
        return self._links

    @cached_property
    def _links(self) -> list[tuple[str, dict]]:
        out = []
        for a in self.parser.anchors:
            href = (a.get("href") or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:", "sms:", "whatsapp:")):
                continue
            absu = sa.resolve_url(self.base_url, href)
            if absu and absu.lower().startswith(("http://", "https://")):
                out.append((absu, a))
        return out

    @property
    def base_url(self) -> str:
        return sa.resolve_url(self.url, self.parser.base_href) or self.url


def parse_page(url: str, hit: Hit) -> SitePage:
    html = sa.decode(hit.body, hit.headers)
    p = sa.PageParser()
    p.feed(html)
    o = _Outline()
    o.feed(html)
    text = " ".join(" ".join(o.main if o.has_main and o.main else o.main + o.rest).split())
    return SitePage(url, hit.without_body(), html, p, o.ids, text)


_UNTIL = re.compile(r"(?:\b(?:do|konczy sie|koniec|wygasa|until|till?|to|through|thru|by|ends?|expires?|bis|endet|lauft|gildir)\b|\s[-\u2013]\s)(.{0,60})")


def end_date(comment: str) -> tuple[int | None, int, int] | None:
    """'winter sale until 31.01.2027' -> (2027, 1, 31): the last day after a word for `until`. A start date (since, od, ab) is none."""
    found = []
    for rest in _UNTIL.findall(schema_check._fold(comment)):
        days = [d for d in schema_check._dates(rest) if d[1] <= 12 and d[2] <= 31]
        found += days[:1] if len(days) == 1 else sorted(days, key=lambda d: (d[0] or 0, *d[1:]))[-1:]
        for month, year in re.findall(rf"\b({schema_check.MONTH_RE})\.?\s+(20\d\d)\b", rest) if not days else []:
            found.append((int(year), schema_check.MONTHS[month], 31))
    return max(found, key=lambda d: (d[0] or 9999, *d[1:]), default=None)


def inside(root: Path, path: Path) -> bool:
    """A link of a strange folder may point at any file of this computer: only files that really lie in the folder are read."""
    return path.resolve().is_relative_to(root)


_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})


class _Redirects:
    """Netlify/Cloudflare `_redirects`, `_headers` and vercel.json of a built site (exact sources and trailing wildcards)."""

    def __init__(self, dist: Path) -> None:
        self.rules: list[tuple[str, str, int]] = []
        self.fallbacks: list[tuple[str, str]] = []  # /section/* -> one page of the site, served as 200
        self.headers: list[tuple[str, str, str]] = []
        self.spa_fallback = False
        self.ends: dict[str, tuple[int | None, int, int]] = {}  # source -> last day named in the comment of the rule
        notes, in_rules = "", False
        for line in self._read(dist, "_redirects").splitlines():
            rule, _, comment = line.partition("#")
            parts = rule.split()
            if not parts:  # comment lines speak for the rules right below them, up to an empty line or the next comment
                notes = f"{'' if in_rules else notes} {comment}" if comment else ""
                in_rules = False
            if len(parts) >= 2:
                in_rules = True
                if end := end_date(comment) or end_date(notes):
                    self.ends[parts[0]] = end
                code = int(re.sub(r"[^0-9]", "", parts[2])[:4] or 301) if len(parts) > 2 else 301
                self._add(parts[0], parts[1], code)
        self._read_headers(self._read(dist, "_headers"))
        for folder in (dist, dist.parent):
            self._read_vercel(self._read(folder, "vercel.json"))

    @staticmethod
    def _read(folder: Path, name: str) -> str:
        p = folder / name
        return p.read_text(encoding="utf-8", errors="replace") if p.is_file() and inside(folder, p) else ""

    def _add(self, src: str, dst: str, code: int) -> None:
        if code == 200:
            if src in ("/*", "/(.*)", "/:path*"):
                self.spa_fallback = self.spa_fallback or dst.endswith(("/", "index.html"))
            elif src.endswith(("*", "(.*)")) and dst.startswith("/") and not re.search(r":|\$1", dst):
                self.fallbacks.append((src, dst))
        elif code in _REDIRECT_CODES:  # 404, 410 and the like only choose the page an address without a file gets
            self.rules.append((src, dst, code))

    def _read_headers(self, text: str) -> None:
        path = ""
        for line in text.splitlines():
            if line and not line[0].isspace():
                path = line.strip()
            elif ":" in line and path:
                k, v = line.strip().split(":", 1)
                self.headers.append((path, k.strip().lower(), v.strip()))

    def _read_vercel(self, text: str) -> None:
        if not text:
            return
        try:
            conf = json.loads(text)
        except (ValueError, RecursionError):
            return

        def rows(of: object, key: str) -> list[dict]:
            found = of.get(key) if isinstance(of, dict) else None
            return [r for r in found if isinstance(r, dict)] if isinstance(found, list) else []

        for r in rows(conf, "redirects"):
            code = r.get("statusCode")
            self._add(str(r.get("source", "")), str(r.get("destination", "")), code if isinstance(code, int) else 308 if r.get("permanent", True) else 307)
        for r in rows(conf, "rewrites"):
            self._add(str(r.get("source", "")), str(r.get("destination", "")), 200)
        for r in rows(conf, "headers"):
            self.headers += [(str(r.get("source", "")), str(h.get("key", "")).lower(), str(h.get("value", ""))) for h in rows(r, "headers")]

    @staticmethod
    def _match(rule: str, path: str) -> str | None:
        """'' or the wildcard part when the rule covers the path."""
        m = re.match(r"^(.*?)(\*|\(\.\*\)|:\w+\*)$", rule)
        if m:
            return path[len(m.group(1)):] if path.startswith(m.group(1)) else None
        return "" if rule and rule.rstrip("/") == path.rstrip("/") else None

    def target(self, path: str) -> tuple[str, int] | None:
        for src, dst, code in self.rules:
            rest = self._match(src, path)
            if rest is not None:
                return re.sub(r":splat|\$1|:\w+\*", rest.replace("\\", r"\\"), dst), code
        return None

    def fallback(self, path: str) -> str:
        """The page a partial catch-all serves for an address that has no file of its own ("" = none)."""
        return next((dst for src, dst in self.fallbacks if self._match(src, path) is not None), "")

    def headers_for(self, path: str) -> dict:
        return {k: v for src, k, v in self.headers if self._match(src, path) is not None}


def fingerprint(root: Path) -> str:
    """Changes when any file the audit reads is added, removed or changed (vercel.json lies beside the build); dates do not count."""
    total = hashlib.sha256()
    beside = root.parent / "vercel.json"
    for path in [*sorted(p for p in root.rglob("*") if p.is_file() and inside(root, p)), *([beside] if beside.is_file() and inside(root.parent, beside) else [])]:
        with path.open("rb") as body:
            total.update(f"{path.relative_to(root.parent)}\0{hashlib.file_digest(body, 'sha256').hexdigest()}\n".encode("utf-8", "surrogateescape"))
    return total.hexdigest()


def _utf8(name: Path) -> bool:
    try:
        name.as_posix().encode()
    except UnicodeEncodeError:
        return False
    return True


class DistSource:
    """A built static site. Behaves like static hosting: /a/ and /a are a/index.html, /a is also a.html."""
    mode = "dist"

    def __init__(self, dist: str, base: str) -> None:
        self.root = Path(dist).resolve()
        self.links_unread = 0  # files whose links had no say in the choice of addresses
        if not self.root.is_dir():
            raise ValueError(f"--dist {dist}: no such folder")
        self.base = self.site = origin_of(base)  # a folder is read as if it were the public address
        self.conf = _Redirects(self.root)
        self.source = str(self.root)
        self.fingerprint = fingerprint(self.root)
        self.address: dict[Path, str] = {}  # file -> the one public address the site itself uses

    def html_files(self) -> list[Path]:
        files = sorted(p for p in self.root.rglob("*") if p.suffix.lower() in HTML_SUFFIXES and p.is_file() and inside(self.root, p) and _utf8(p.relative_to(self.root)))
        return [p for p in files if p.name.lower() not in ("404.html", "500.html", "_error.html") and "node_modules" not in p.parts]

    def unusable_names(self) -> list[str]:
        return sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.suffix.lower() in HTML_SUFFIXES and "node_modules" not in p.parts and not _utf8(p.relative_to(self.root)))

    def outside_links(self) -> list[str]:
        """Links that lead out of the folder: hosting may serve them, this program does not read them."""
        names = sorted(p.relative_to(self.root) for p in self.root.rglob("*") if p.is_symlink() and not inside(self.root, p))
        beside = self.root.parent / "vercel.json"  # read together with the build
        return [n.as_posix() for n in names if "node_modules" not in n.parts] + (["../vercel.json"] if beside.is_symlink() and not inside(self.root.parent, beside) else [])

    def _file(self, path: str) -> Path | None:
        rel = urllib.parse.unquote(path).lstrip("/")
        options = [rel + "index.html"] if not rel or rel.endswith("/") else [rel, rel + ".html", rel + "/index.html"]
        if rel.endswith("/"):
            options.append(rel.rstrip("/") + ".html")
        for o in options:
            f = (self.root / o).resolve()
            if f.is_file() and f.is_relative_to(self.root):
                return f
        return None

    def default_address(self, f: Path) -> str:
        rel = f.relative_to(self.root).as_posix()
        if rel.lower() in ("index.html", "index.htm"):
            return self.base + "/"
        if f.name.lower() in ("index.html", "index.htm"):
            return f"{self.base}/{urllib.parse.quote(rel.rsplit('/', 1)[0])}/"
        return f"{self.base}/{urllib.parse.quote(re.sub(r'[.]html?$', '', rel))}"

    def pick_addresses(self, known: dict[str, int]) -> None:
        """`known` = addresses the site itself uses (sitemap, canonical, links) with weights; decides /a vs /a/ vs /a.html."""
        for f in self.html_files():
            default = self.default_address(f)
            options = [default, *(v for v in page_variants(default) if self._file(urllib.parse.urlsplit(v).path) == f)]
            self.address[f] = max(options, key=lambda u: (known.get(u, 0), u == default))

    def get(self, url: str) -> Hit:
        url = clean_url(url)
        hops: list[tuple[int, str]] = []
        for _ in range(MAX_HOPS):
            path = urllib.parse.urlsplit(url).path
            f = self._file(path)
            to = self.conf.target(path)
            if to:
                hops.append((to[1], url))
                url = clean_url(sa.resolve_url(url, to[0]) or url)
                if origin_of(url) != self.base:
                    return Hit(url, 0, redirects=hops, error="redirects to another site: not measured")
                if url in [u for _, u in hops]:
                    return Hit(url, 0, redirects=hops, error="redirect loop")
                continue
            return self._serve(url, path, f, hops)
        return Hit(url, 0, redirects=hops, error="too many redirects")

    def _serve(self, url: str, path: str, f: Path | None, hops: list) -> Hit:
        extra = self.conf.headers_for(path)
        if f is None:
            instead = self.conf.fallback(path)
            if instead and (page := self._file(instead)):
                return Hit(url, 200, {"content-type": "text/html", **extra}, page.read_bytes(), hops, stands_in=instead)
            if self.conf.spa_fallback:
                return Hit(url, 200, {"content-type": "text/html", **extra}, self._own_page("index.html"), hops)
            return Hit(url, 404, {"content-type": "text/html"}, self._own_page("404.html"), hops)
        ctype = mimetypes.guess_type(f.name)[0] or ""
        body = f.read_bytes()
        own = self.address.get(f, "")
        return Hit(url, 200, {"content-type": ctype, **extra}, body, hops, variant_of=own if own and own != url else "")

    def _own_page(self, name: str) -> bytes:
        f = self.root / name
        return f.read_bytes() if f.is_file() and inside(self.root, f) else b""

    def exists(self, url: str) -> Hit:
        return self.get(url)

    def robots_allowed(self, url: str) -> bool:
        return True


class LiveSource:
    """A running site. Respects robots.txt for this tool unless `own_site` (the owner asked for the audit)."""
    mode = "site"
    fingerprint = ""  # a running site cannot be compared without reading it again

    def __init__(self, site: str, base: str | None = None, own_site: bool = False, delay: float = 0.0) -> None:
        self.site = origin_of(site)
        self.base = origin_of(base) if base else self.site
        self.source = self.site
        self.own_site = own_site
        self.delay = delay
        self.conf = None
        self.cache: dict[str, Hit] = {}
        self._kept = 0  # bytes of bodies in the cache
        self._waited = 0.0  # seconds spent on answers
        self._refused = 0  # addresses still at 429 after the retries
        self._lock = threading.Lock()
        self.robots = self._robots()

    def _robots(self) -> sa.Robots:
        r = sa.fetch(self.site + "/robots.txt")
        if r.error or r.status >= 500 or r.status == 429:
            return sa.Robots(disallow_all=True)
        return sa.Robots(allow_all=True) if r.status >= 400 else sa.Robots(sa.decode(r.body, r.headers))

    def robots_allowed(self, url: str) -> bool:
        return self.own_site or self.robots.can_fetch(sa.UA_TOKEN, sa.ascii_url(url))

    def _to_site(self, url: str) -> str:
        return self.site + url[len(self.base):] if self.site != self.base and url.startswith(self.base) else url

    def _to_base(self, url: str) -> str:
        return self.base + url[len(self.site):] if self.site != self.base and url.startswith(self.site) else url

    def _fetch(self, url: str, method: str, max_bytes: int = sa.MAX_BODY) -> Hit:
        if self._waited > WAIT_SECONDS:
            why = f"not asked: the site had already used up {WAIT_SECONDS // 60} minutes of waiting"
            return Hit(url, 0, {}, b"", [], why, no_answer=why)
        if self.delay:
            time.sleep(self.delay)
        start = time.monotonic()
        r = sa.fetch(self._to_site(url), method=method, allowed=lambda u: self.robots_allowed(self._to_base(u)), max_bytes=max_bytes,
                     retries=sa.RETRIES if self._refused < GIVE_UP else 0)
        with self._lock:
            self._waited += time.monotonic() - start
            self._refused += r.status == 429
        hops = [(s, clean_url(self._to_base(u))) for s, u in r.redirects]
        error = "redirect loop" if "too many redirects" in r.error else r.error
        return Hit(clean_url(self._to_base(r.url)), r.status, r.headers, r.body, hops, error, no_answer=sa.no_answer(r))

    def get(self, url: str) -> Hit:
        """The answer with its body. One that is no longer kept is fetched again."""
        url = clean_url(url)
        known = self.cache.get(url)
        if known and (known.body or not known.length):
            return known
        hit = self._fetch(url, "GET")
        with self._lock:
            self.cache[url] = hit
            self._kept += len(hit.body)
            for old in list(self.cache) if self._kept > CACHE_BYTES else []:
                if self._kept <= CACHE_BYTES:
                    break
                self._kept -= len(self.cache[old].body)
                self.cache[old] = self.cache[old].without_body()
        return hit

    def forget_body(self, url: str) -> None:
        """A page that has been read: its HTML is kept there, not here."""
        with self._lock:
            if hit := self.cache.get(url):
                self._kept -= len(hit.body)
                self.cache[url] = hit.without_body()

    def exists(self, url: str) -> Hit:
        """Status only (HEAD), the start of the file when the server does not answer HEAD properly. No body is kept."""
        url = clean_url(url)
        if url in self.cache:
            return self.cache[url]
        hit = self._fetch(url, "HEAD")
        return self._fetch(url, "GET", PROBE_BYTES).without_body() if hit.status in (0, 403, 404, 405, 501) else hit


def _is_page_url(url: str, base: str) -> bool:
    if origin_of(url) != base:
        return False
    path = urllib.parse.urlsplit(url).path
    ext = path.rsplit("/", 1)[-1].rpartition(".")[2].lower() if "." in path.rsplit("/", 1)[-1] else ""
    return ext in ("", "html", "htm", "php", "asp", "aspx", "jsp")


def html_size(pages: dict[str, SitePage]) -> int:
    return sum(len(p.html) for p in pages.values())


def crawl(src: DistSource | LiveSource, seeds: list[str], limit: int, workers: int = 4) -> tuple[dict[str, SitePage], dict[str, Hit], list[str]]:
    """Breadth first from the home page and the sitemap. -> pages (200, HTML), other answers, addresses left out by the limit."""
    pages: dict[str, SitePage] = {}
    other: dict[str, Hit] = {}
    queue = list(dict.fromkeys(clean_url(drop_tracking(u)) for u in [src.base + "/", *seeds]))
    seen = set(queue)
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        while queue and (room := limit - len(pages) - len(other)) > 0 and html_size(pages) <= HTML_BUDGET:
            size = min(room, BATCH)
            batch, queue = queue[:size], queue[size:]
            for url, hit in zip(batch, pool.map(src.get, batch), strict=True):
                if hit.status != 200 or not hit.is_html or hit.redirects:
                    other[url] = hit.without_body()
                    found = [hit.url] if hit.redirects and hit.status == 200 and _is_page_url(hit.url, src.base) else []
                else:
                    try:
                        with cpu_limit.cpu_limit(PARSE_SECONDS):
                            page = parse_page(url, hit)
                            found = [u for u, _ in page.links() if _is_page_url(u, src.base)]
                        pages[url] = page
                    except cpu_limit.PAGE_FAULTS as exc:  # this page is named as not read, the others go on
                        other[url] = replace(hit.without_body(), no_answer=f"its HTML could not be read: {cpu_limit.reason(exc)}")
                        found = []
                if isinstance(src, LiveSource):
                    src.forget_body(url)
                for u in (clean_url(drop_tracking(f)) for f in found):
                    if u not in seen:
                        seen.add(u)
                        queue.append(u)
    return pages, other, queue
