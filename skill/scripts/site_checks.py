#!/usr/bin/env python3
"""Cross-page SEO checks: links, duplicates, canonicals, hreflang, robots.txt, sitemaps, redirects, 404. Stdlib only.

Input is a `Site` (all parsed pages + the source to ask for other addresses). Checks add finding dicts, see DESIGN-v3.md.
A defect repeated on many pages is ONE finding with `pages` = every page it concerns.
"""
from __future__ import annotations

import concurrent.futures as cf
import datetime as dt
import difflib
import functools
import html
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import claim_checks
import cpu_limit
import page_checks
import return_days
import seo_audit as sa
import url_spaces
from site_source import (
    HTML_BUDGET,
    PROBE_PATH,
    DistSource,
    Hit,
    LiveSource,
    SitePage,
    _is_page_url,
    clean_url,
    drop_tracking,
    origin_of,
    page_variants,
    path_of,
)

NEAR_DUPLICATE = 0.85  # share of equal word runs in the main text
SAME_TEXT = 0.985
MIN_WORDS = 60
MAX_COMPARE = 800
COMPARE_SECONDS = 120.0  # computing time for all comparisons of texts
CHECK_SECONDS = 300.0  # computing time of one check between pages
MAX_ASSETS = 600
MIN_NEW_WORDS = 12  # fewer words than this after a script has run is a counter or a greeting, not content
IMAGE_FILE = re.compile(r"\.(png|jpe?g|webp|avif|gif|svg)(\?|$)", re.IGNORECASE)
MAX_SITEMAPS = 50
MAX_ENTRIES = 200_000  # addresses of all sitemaps together (Google: 50 000 in one file)
W3C_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2}))?)?)?$")
NOT_FOUND = re.compile(r"\b404\b|not found|page (does not|doesn.t) exist|nie znaleziono|(strona|podstrona) nie istnieje|nie ma takiej strony"
                       r"|fannst ekki|nicht gefunden|no encontrada|introuvable", re.IGNORECASE)
OVER_LIMIT = "not read: --limit reached"
SM = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
XHTML = "{http://www.w3.org/1999/xhtml}"
IDS = (
    "site.duplicate_title", "site.duplicate_description", "site.near_duplicate", "site.broken_link", "site.link_to_redirect",
    "site.broken_asset", "site.broken_fragment", "site.orphan", "site.deep_page", "site.mixed_url_variants", "site.soft_404", "site.no_404",
    "canonical.target_missing", "canonical.target_noindex", "canonical.chain", "canonical.many_to_one",
    "hreflang.no_return", "hreflang.target_missing", "hreflang.to_noncanonical", "hreflang.duplicate",
    "robots.blocks_page", "robots.blocks_assets", "robots.blocks_data", "robots.blocks_images", "robots.noindex_blocked", "robots.sitemap_relative",
    "sitemap.page_missing", "sitemap.bad_url", "sitemap.lastmod_bad", "sitemap.relative_url", "redirect.chain", "redirect.loop",
    "robots.invalid_rule", "robots.misplaced", "redirect.to_home", "hreflang.relative",
    "site.endless_space", "site.return_days", *claim_checks.SITE_IDS,
)


@dataclass
class Entry:
    loc: str  # as written
    url: str  # absolute
    lastmod: str
    alternates: list[tuple[str, str]]
    sitemap: str


@dataclass
class Site:
    src: DistSource | LiveSource
    pages: dict[str, SitePage]
    robots: sa.Robots
    today: dt.date
    sitemaps: list[str] = field(default_factory=list)  # sitemap URLs that could be read
    entries: list[Entry] = field(default_factory=list)
    listed: set[str] = field(default_factory=set)  # pages named in a sitemap
    other: dict[str, Hit] = field(default_factory=dict)
    findings: list[dict] = field(default_factory=list)
    ran: set[str] = field(default_factory=set)
    na: dict[str, str] = field(default_factory=dict)
    unmeasured: dict[str, str] = field(default_factory=dict)
    links: dict[str, dict[str, list[tuple[str, str]]]] = field(default_factory=dict)  # target page url -> source page -> [(href, text)]
    limit: int = 0  # most addresses of a running site to read, 0 = no limit
    left_out: set[str] = field(default_factory=set)  # addresses not read because of it
    pages_full: bool = False  # the pages read hold as much HTML as the audit keeps in memory
    links_cut: str = ""  # page whose links could not all be read, and why
    has_video_sitemap: bool = False
    barred: set[str] = field(default_factory=set)  # addresses robots.txt closes to this program
    sitemaps_unread: dict[str, str] = field(default_factory=dict)  # sitemap address -> why nobody read it
    broken: list[str] = field(default_factory=list)  # checks between pages that could not finish

    @property
    def base(self) -> str:
        return self.src.base

    @property
    def why_left_out(self) -> str:
        return f"the pages read already hold {HTML_BUDGET // 10**6} million characters of HTML" if self.pages_full else f"--limit {self.limit} reached"

    def add(self, fid: str, sev: str, pages: list[str] | str, msg: str, ev: str = "") -> None:
        paths = [pages] if isinstance(pages, str) else list(dict.fromkeys(pages))
        paths = [sa.ascii_url(path_of(p)) if p.startswith("http") else p for p in paths]
        f = {"id": fid, "severity": sev, "page": paths[0] if paths else "/", "message": msg, "evidence": ev[:300], "rules": []}
        if len(paths) > 1:
            f["pages"] = paths
        self.findings.append(f)

    def on_site(self, url: str | None) -> str | None:
        """The URL on the public origin when it belongs to this site (http/https/www ignored), else None."""
        if not url or sa.resolve_url(url, "") is None:
            return None
        host = sa.split_url(url).netloc.lower().removeprefix("www.")
        if host != sa.split_url(self.base).netloc.removeprefix("www."):
            return None
        return self.base + url[len(origin_of(url)):] if url[len(origin_of(url)):].startswith(("/", "?", "#")) or url == origin_of(url) else self.base + "/"

    def find(self, url: str) -> tuple[SitePage | None, Hit]:
        """The page behind an address (also when static hosting serves it under another spelling)."""
        url = clean_url(drop_tracking(url))
        if url in self.pages:
            return self.pages[url], self.pages[url].hit
        if url in self.other:
            hit = self.other[url]
        elif not self.allowed(url):
            return None, Hit(url, 0, error="disallowed for this tool")
        elif self.limit and self.src.mode == "site" and len(self.pages) + len(self.other) >= self.limit:
            self.left_out.add(url)
            return None, Hit(url, 0, error=OVER_LIMIT)
        else:
            hit = self.other[url] = self.src.get(url).without_body()
        return self.pages.get(hit.variant_of or hit.url), hit

    def allowed(self, url: str) -> bool:
        """robots.txt lets this program read the address; one it may not read is remembered."""
        if self.src.robots_allowed(url):
            return True
        self.barred.add(url)
        return False

    @functools.cached_property
    def sitemap_addresses(self) -> frozenset[str]:
        """Every address in the sitemaps (read once, after all of them are in)."""
        return frozenset(clean_url(e.url) for e in self.entries)

    @functools.cached_property
    def sitemap_alternates(self) -> dict[str, list[tuple[str, str]]]:
        """Page address -> its hreflang pairs in the sitemaps (read once, after all of them are in)."""
        out: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for e in self.entries:
            if e.alternates:
                out[clean_url(e.url)] += e.alternates
        return out

    def indexable(self) -> list[SitePage]:
        return [p for p in self.pages.values() if p.indexable]


def named_path(url: str) -> str:
    """The address inside a sentence of ours: in quotes, short, no spaces."""
    return sa.shown(path_of(url) if url.startswith("http") else url)


# ---------------------------------------------------------------- sitemap


def read_sitemaps(site: Site, candidates: list[str]) -> None:
    queue = list(dict.fromkeys(clean_url(c) for c in candidates))
    named, first = set(queue), set(queue[:5])  # sa.check_sitemaps has already reported on the first five
    asked = 0
    while queue:
        if asked >= MAX_SITEMAPS:
            site.sitemaps_unread.update(dict.fromkeys(queue, f"only the first {MAX_SITEMAPS} sitemaps are read"))
            break
        if len(site.entries) > MAX_ENTRIES:
            del site.entries[MAX_ENTRIES:]
            site.unmeasured["sitemap.bad_url (part)"] = f"the sitemaps list more than {MAX_ENTRIES} addresses: the rest was not read"
            last = site.sitemaps[-1:] if site.sitemaps else []
            site.sitemaps_unread.update(dict.fromkeys([*last, *queue], f"only the first {MAX_ENTRIES} addresses are read"))
            break
        sm = queue.pop(0)
        asked += 1
        if not site.allowed(sm):
            continue
        hit = site.src.get(sm)
        if hit.no_answer:
            site.unmeasured["sitemap.status (part)"] = f"{named_path(sm)} gave no usable answer: {hit.no_answer}"
            site.sitemaps_unread[sm] = hit.no_answer
            continue
        if hit.status != 200:
            if sm not in first:
                site.ran.add("sitemap.status")
                site.add("sitemap.status", "medium", "/", f"Sitemap {named_path(sm)} returns {hit.status or hit.error}", sm)
            continue
        try:
            root = sa.parse_xml(hit.body)
        except ET.ParseError as e:
            if isinstance(e, sa.UnsafeXml):
                site.ran.add("sitemap.xml_invalid")
                site.add("sitemap.xml_invalid", "high", "/", sa.sitemap_error(sm, e), "<!DOCTYPE")
                continue
            if sm not in first and not (sm.endswith(".txt") and not hit.is_html):
                site.ran.add("sitemap.xml_invalid")
                site.add("sitemap.xml_invalid", "high", "/", sa.sitemap_error(sm, e), sm)
            if not hit.is_html and sm.endswith(".txt"):
                site.sitemaps.append(sm)
                site.entries += [_entry(site, u.strip(), "", [], sm) for u in sa.decode(hit.body, hit.headers).splitlines() if u.strip()]
            continue
        site.sitemaps.append(sm)
        site.has_video_sitemap = site.has_video_sitemap or any(e.tag.endswith(("}video", "}content")) and ("video" in e.tag or "mrss" in e.tag) for e in root.iter())
        if root.tag.endswith("sitemapindex"):
            inside = dict.fromkeys(clean_url(u) for e in root.iter(SM + "loc") if e.text and (u := sa.resolve_url(sm, e.text.strip())))
            queue += [u for u in inside if u not in named]
            named.update(inside)
            continue
        for u in root.iter(SM + "url"):
            alts = [(a.get("hreflang", ""), a.get("href", "")) for a in u.iter(XHTML + "link") if a.get("hreflang")]
            site.entries.append(_entry(site, (u.findtext(SM + "loc") or "").strip(), (u.findtext(SM + "lastmod") or "").strip(), alts, sm))


def _entry(site: Site, loc: str, lastmod: str, alts: list, sm: str) -> Entry:
    return Entry(loc, sa.resolve_url(sm, loc) or loc, lastmod, alts, sm)


def check_sitemap(site: Site) -> None:
    ids = ("sitemap.page_missing", "sitemap.bad_url", "sitemap.lastmod_bad", "sitemap.relative_url")
    if not site.sitemaps:
        site.na.update(dict.fromkeys(ids, "no sitemap could be read (see sitemap.status, robots.no_sitemap)"))
        return
    site.ran.update(ids)
    relative = [e.loc for e in site.entries if not e.loc.lower().startswith(("http://", "https://"))]
    if relative:
        site.add("sitemap.relative_url", "high", "/", f"{len(relative)} sitemap URL(s) are not absolute: Google cannot use them", relative[0])
    listed: set[str] = set()
    bad: dict[str, list[Entry]] = defaultdict(list)
    for e in site.entries:
        own = site.on_site(e.url)
        if own is None:
            continue  # sitemap.cross_host or links.malformed_url
        page, hit = site.find(own)
        if page:
            listed.add(page.url)
        why = _bad_entry(site, e, own, page, hit)
        if why:
            bad[why].append(e)
    for why, es in sorted(bad.items()):
        sev = "low" if why.startswith(("is spelled", "has parameters")) else "high"
        site.add("sitemap.bad_url", sev, [e.url for e in es], f"{len(es)} sitemap URL(s): the address {why}", es[0].loc)
    site.listed = listed
    if unread := {u for e in site.entries if (own := site.on_site(e.url)) and (u := clean_url(drop_tracking(own))) in site.left_out}:
        site.unmeasured["sitemap.bad_url (part)"] = f"{len(unread)} sitemap address(es) not read: --limit {site.limit} reached"
    _check_lastmod(site)


def check_missing_from_sitemap(site: Site) -> None:
    """After the duplicates: a copy of a page that is in the sitemap must be merged, not added."""
    if not site.sitemaps:
        return
    shown = {path_of(u) for u in site.listed}
    copies = {p for f in site.findings if f["id"] == "site.near_duplicate" and shown & set(f.get("pages", [])) for p in f["pages"]}
    missing = [p.url for p in site.indexable() if p.url not in site.listed and p.path not in copies]
    if missing:
        site.add("sitemap.page_missing", "medium", missing, f"{len(missing)} indexable page(s) are not in the sitemap", missing[0])


def _bad_entry(site: Site, e: Entry, own: str, page: SitePage | None, hit: Hit) -> str:
    if not site.robots.can_fetch("Googlebot", sa.ascii_url(own)):
        return "is blocked by robots.txt"
    if hit.redirects:
        return "redirects; list the final address"
    if hit.status and hit.status != 200 and not hit.no_answer:
        return f"returns HTTP {hit.status}"
    if page and page.noindex:
        return "has noindex"
    if page and page.canonicalised_away:
        return "has a canonical pointing elsewhere; list the canonical address"
    if page and origin_of(e.url) != site.base:
        return f"is spelled with another protocol or host than {site.base}"
    if page and "?" in e.url and clean_url(e.url).split("?")[0] == page.url:
        return f"has parameters; list the canonical address {named_path(page.url)}"
    if page and clean_url(e.url) != page.url:
        return "is spelled differently from the address the site uses (slash, .html)"
    return ""


def _check_lastmod(site: Site) -> None:
    values = [(e.url, e.lastmod) for e in site.entries if e.lastmod]
    invalid = [(u, v) for u, v in values if not _valid_date(v)]
    if invalid:
        site.add("sitemap.lastmod_bad", "medium", [u for u, _ in invalid], f"{len(invalid)} <lastmod> value(s) are not W3C dates (YYYY-MM-DD)", invalid[0][1])
    future = [(u, v) for u, v in values if _valid_date(v) and v[:10] > (site.today + dt.timedelta(days=1)).isoformat()]
    if future:
        site.add("sitemap.lastmod_bad", "medium", [u for u, _ in future], f"{len(future)} <lastmod> value(s) lie in the future", future[0][1])
    if len(values) >= 5 and len({v for _, v in values}) == 1 and not invalid and not future:
        site.add("sitemap.lastmod_bad", "low", "/", f"all {len(values)} <lastmod> values are identical: Google ignores lastmod that is not the real change date", values[0][1])
        return
    folders: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for u, v in values:
        folders[path_of(u).strip("/").rpartition("/")[0]].append((u, v))
    for folder, rows in folders.items():  # one second for a whole section is the clock of the build
        if folder and len(rows) >= 4 and "T" in rows[0][1] and len({v for _, v in rows}) == 1:
            site.add("sitemap.lastmod_bad", "low", [u for u, _ in rows], f"all {len(rows)} pages under {sa.shown('/' + folder + '/')} have the same <lastmod> to the second: "
                     "that is the time of the build, not of a change", rows[0][1])


def _valid_date(v: str) -> bool:
    if not W3C_DATE.match(v):
        return False
    try:
        dt.date.fromisoformat((v + "-01-01")[:10] if len(v) == 4 else (v + "-01")[:10] if len(v) == 7 else v[:10])
    except ValueError:
        return False
    return True


# ---------------------------------------------------------------- links


def build_links(site: Site) -> None:
    """Internal link graph; fills site.links. Links that exist only after JavaScript count too."""
    for page in site.pages.values():
        found = [(u, a.get("_text", "")) for u, a in page.links()]
        found += [(x.get("href", ""), x.get("text", "")) for x in (page.render_facts or {}).get("links", [])]
        for url, text in found:
            own = site.on_site(public(site, url)) if url.lower().startswith("http") else None
            if own and _is_page_url(own, site.base):
                key = clean_url(drop_tracking(own))
                site.links.setdefault(key, {}).setdefault(page.url, []).append((public(site, url), " ".join(text.split())[:80]))


def public(site: Site, url: str) -> str:
    """Rendered links carry the address of the local server: map them back."""
    local = getattr(site.src, "render_origin", "") or getattr(site.src, "site", "")
    return site.base + url[len(local):] if local and local != site.base and url.startswith(local) else url


def _asks_to_log_in(hit: Hit, target: str) -> bool:
    """The redirect carries the wanted address along (/login?next=/account): a gate, and the link is right as it is."""
    return any(v in (target, path_of(target)) for _, v in urllib.parse.parse_qsl(sa.split_url(hit.url).query))


def check_links(site: Site) -> None:
    site.ran.update(("site.broken_link", "site.link_to_redirect", "redirect.chain", "redirect.loop"))
    skipped = 0
    for target, sources in sorted(site.links.items()):
        page, hit = site.find(target)
        where = list(sources)
        ev = _link_example(sources)
        if hit.error == "redirect loop":
            site.add("redirect.loop", "high", where, f"link to {named_path(target)} ends in a redirect loop", ev)
        elif hit.status == 0 or hit.no_answer:
            skipped += 1
        elif hit.stands_in and target not in site.pages:
            site.add("site.broken_link", "high", where, f"{len(where)} page(s) link to {named_path(target)}, which does not exist: "
                     f"the hosting rule answers 200 with {sa.shown(hit.stands_in)} (soft 404)", ev)
        elif hit.status >= 400:
            site.add("site.broken_link", "high", where, f"{len(where)} page(s) link to {named_path(target)}, which returns {hit.status}", ev)
        elif hit.redirects and not page_is_same(hit, target) and not _asks_to_log_in(hit, target):
            site.add("site.link_to_redirect", "medium" if len(where) > 1 else "low", where,
                     f"{len(where)} page(s) link to {named_path(target)}, which redirects to {named_path(hit.url)}: link to the final address", ev)
        if page is None and hit.status == 200 and not hit.redirects and hit.is_html and target not in site.pages:
            skipped += 1
    if skipped:
        site.unmeasured["site.broken_link (part)"] = f"{skipped} linked address(es) gave no usable answer (robots.txt, --limit, HTTP 429 or 5xx, filter against bots, network)"
    _check_redirects(site)


def page_is_same(hit: Hit, target: str) -> bool:
    return clean_url(hit.url) == clean_url(target)


def _link_example(sources: dict[str, list[tuple[str, str]]]) -> str:
    href, text = next(iter(sources.values()))[0]
    return f'<a href="{href}">{text}</a>'


def _check_redirects(site: Site) -> None:
    rules = getattr(site.src.conf, "rules", None) or []
    starts = [site.base + src for src, _, _ in rules if src.startswith("/") and not re.search(r"[*:(]", src)]
    for url in dict.fromkeys([*starts, *list(site.other)]):
        _, hit = site.find(url)
        if hit.error == "redirect loop" and url in starts:
            site.add("redirect.loop", "high", url, f"{named_path(url)} redirects in a loop", " -> ".join(u for _, u in hit.redirects[:5]))
        elif len(hit.redirects) > 1 and hit.error != "redirect loop":
            site.add("redirect.chain", "medium", url, f"{len(hit.redirects)} redirects in a row before {named_path(hit.url)}: redirect straight to the end",
                     " -> ".join([*(path_of(u) for _, u in hit.redirects), path_of(hit.url)]))
        if url in starts and any(s in (302, 303, 307) for s, _ in hit.redirects):
            site.ran.add("http.temp_redirect")
            end = getattr(site.src.conf, "ends", {}).get(path_of(url))
            if end and (end[0] is None or end >= (site.today.year, site.today.month, site.today.day)):
                continue  # the rule says until when it is needed: temporary is right
            message = "temporary redirect; use 301/308 when the page has moved for good"
            if end:
                message = f"temporary redirect whose end date {end[0]}-{end[1]:02d}-{end[2]:02d} has passed: remove it, or use 301/308 when the page has moved for good"
            site.add("http.temp_redirect", "low", url, message, str(hit.redirects[0]))


_HOME_ALIAS = re.compile(r"^/(index|home|default|start)?([.](html?|php|aspx?))?/?$|^/[a-z]{2}(-[a-z]{2})?/?$", re.IGNORECASE)


def check_removed_to_home(site: Site) -> None:
    """Removed pages sent to the home page are soft 404s for Google."""
    rules = getattr(site.src.conf, "rules", None) or []
    site.ran.add("redirect.to_home")
    home = site.base + "/"
    away = [src for src, dst, _ in rules if clean_url(sa.resolve_url(home, dst) or "") == home and src.startswith("/")]
    away += [path_of(u) for u, h in site.other.items() if h.redirects and h.status == 200 and clean_url(h.url) == home]
    away = sorted({a for a in away if not _HOME_ALIAS.match(a.split("?")[0])})
    if away:
        site.add("redirect.to_home", "medium", "/", f"{len(away)} old address(es) redirect to the home page: Google treats that as a soft 404. "
                 "Redirect to the page that replaced them, or return 404/410", ", ".join(away[:8]))


def check_fragments(site: Site) -> None:
    site.ran.add("site.broken_fragment")
    missing: dict[str, list[str]] = defaultdict(list)
    for page in site.pages.values():
        for a in page.parser.anchors:
            href = (a.get("href") or "").strip()
            full = sa.resolve_url(page.base_url, href)
            frag = urllib.parse.unquote(sa.split_url(full).fragment) if full else ""
            own = site.on_site(full) if frag else None
            if not own or frag in ("top", "") or frag.startswith((":~:", "/", "!")):
                continue
            target, _ = site.find(own)
            if target and frag not in target.ids and frag not in target.rendered_ids:
                missing[f"{target.path}#{frag}"].append(page.url)
    for name, where in sorted(missing.items()):
        site.add("site.broken_fragment", "low", where, f"link to {sa.shown(name)}: the target page has no element with that id", name)


def check_reach(site: Site) -> None:
    ids = ("site.orphan", "site.deep_page")
    if site.left_out:  # the way to a page may lead through one that was not read
        site.unmeasured.update(dict.fromkeys(ids, f"{len(site.left_out)} address(es) not read: {site.why_left_out}"))
        return
    if site.links_cut:
        site.unmeasured.update(dict.fromkeys(ids, f"not every link is known: {site.links_cut}"))
        return
    site.ran.update(ids)
    out: dict[str, set[str]] = defaultdict(set)
    for target, sources in site.links.items():
        page, _ = site.find(target)
        for s in sources:
            if page and page.url != s:
                out[s].add(page.url)
    home = next((p.url for p in site.pages.values() if sa.split_url(p.url).path == "/"), None)
    if home is None:
        site.unmeasured.update({"site.orphan": "no home page", "site.deep_page": "no home page"})
        return
    depth, queue = {home: 0}, [home]
    while queue:
        u = queue.pop(0)
        for v in sorted(out[u] - set(depth)):
            depth[v] = depth[u] + 1
            queue.append(v)
    linked = set().union(*out.values()) if out else set()
    for p in site.indexable():
        if p.url not in depth:
            why = "no page links to it" if p.url not in linked else "only pages that are themselves unreachable link to it"
            site.add("site.orphan", "medium", p.url, f"cannot be reached by links from the home page: {why}", p.parser.title)
        elif depth[p.url] > 4:
            site.add("site.deep_page", "low", p.url, f"{depth[p.url]} clicks from the home page", p.parser.title)


def check_variants(site: Site) -> None:
    """One page, several spellings: slash / no slash, index.html, http / https, www."""
    site.ran.add("site.mixed_url_variants")
    forms: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for target, sources in site.links.items():
        page, hit = site.find(target)
        if page is None or hit.redirects:
            continue
        for s, uses in sources.items():
            for href, _ in uses:
                forms[page.url][clean_url(drop_tracking(href))].add(s)
    by_page = {}
    for url, spelled in forms.items():
        own_canonical = site.pages[url].canonical == url  # ?colour=red of a page that names its address is one page, not a spelling
        wrong = {f: s for f, s in spelled.items() if f != url and not (own_canonical and "?" in f and f.split("?")[0] == url)}
        if wrong:
            by_page[url] = wrong
    if by_page:
        url, wrong = next(iter(sorted(by_page.items())))
        form, where = next(iter(sorted(wrong.items())))
        site.add("site.mixed_url_variants", "medium", sorted({s for w in by_page.values() for ss in w.values() for s in ss}),
                 f"{len(by_page)} page(s) are linked under more than one address or not under their own: use one spelling everywhere",
                 f"{sa.shown(url)} is linked as {sa.shown(form)} on {sa.shown(path_of(min(where)))}")
    if site.src.mode == "site" and site.src.site == site.base:
        _check_host_variants(site)


def _check_host_variants(site: Site) -> None:
    sp = sa.split_url(site.base)
    other = sp.netloc.removeprefix("www.") if sp.netloc.startswith("www.") else "www." + sp.netloc
    for origin in (f"http://{sp.netloc}", f"https://{other}"):
        r = sa.fetch(origin + "/", allowed=site.src.robots_allowed)
        if r.status == 200 and origin_of(r.url) != site.base:
            p = sa.PageParser()
            p.feed(sa.decode(r.body, r.headers))
            canon = [sa.resolve_url(r.url, c.get("href", "")) or "" for c in p.rel("canonical")]
            if not any(origin_of(c) == site.base for c in canon):
                site.add("site.mixed_url_variants", "high", "/", f"{origin}/ shows the site without redirecting to {site.base}/", r.url)


# ---------------------------------------------------------------- assets


def without_sizes(url: str) -> str:
    """The address without its size and quality (?w=640&q=75): what stays the same when a picture is offered in several sizes. ?id=15 is another file."""
    return re.sub(r"(?<=[?&])(?:w|h|q|s|width|height|size|sz|quality|dpr)=[\d.]+(?:&|$)", "", url, flags=re.IGNORECASE).rstrip("?&")


def one_of_each_first(used: dict[str, list[str]]) -> list[str]:
    """Every file once, the most used first, and only then its other sizes (?w=640, ?w=828): a limit must not hide a whole picture."""
    sizes: dict[str, list[str]] = defaultdict(list)
    for url in sorted(used):
        sizes[without_sizes(url)].append(url)
    pages = {name: len({p for url in urls for p in used[url]}) for name, urls in sizes.items()}
    return [url for _, _, url in sorted((i, -pages[name], url) for name, urls in sizes.items() for i, url in enumerate(urls))]


def check_assets(site: Site) -> None:
    site.ran.add("site.broken_asset")
    used: dict[str, list[str]] = defaultdict(list)
    for page in site.pages.values():
        for ref in _asset_refs(page):
            absu = sa.resolve_url(page.base_url, ref.strip())
            own = site.on_site(absu) if absu and absu.startswith("http") else None
            if own:
                used[clean_url(own) if "?" not in own else own.split("#")[0]].append(page.url)
    urls = one_of_each_first(used)
    if len(urls) > MAX_ASSETS:
        site.unmeasured["site.broken_asset (part)"] = f"only {MAX_ASSETS} of {len(urls)} files checked"
        urls = urls[:MAX_ASSETS]
    allowed = [u for u in urls if site.allowed(u)]
    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        hits = dict(zip(allowed, pool.map(site.src.exists, allowed), strict=True))
    if silent := [u for u, hit in hits.items() if hit.no_answer]:
        text = f"{len(silent)} file(s) gave no usable answer, e.g. {named_path(silent[0])}: {hits[silent[0]].no_answer}"
        site.unmeasured["site.broken_asset (part)"] = "; ".join([*filter(None, [site.unmeasured.get("site.broken_asset (part)")]), text])
    broken: dict[tuple[str, str, str], list[str]] = defaultdict(list)  # one picture in eight sizes is one fault
    for url, hit in hits.items():
        if hit.no_answer:
            continue
        shell = hit.status == 200 and hit.is_html and re.search(r"\.(png|jpe?g|webp|avif|gif|svg|ico|css|m?js|woff2?|mp4)$", sa.split_url(url).path, re.IGNORECASE)
        if hit.status >= 400 or shell:
            sev = "high" if re.search(r"\.(css|m?js)$", sa.split_url(url).path) else "medium"
            why = f"returns {hit.status}" if not shell else "returns an HTML page instead of the file"
            broken[without_sizes(url), sev, why].append(url)
    for (_, sev, why), same in broken.items():
        more = f" (and {len(same) - 1} more size(s) of it)" if len(same) > 1 else ""
        site.add("site.broken_asset", sev, sorted({p for url in same for p in used[url]}), f"{named_path(same[0])} {why}{more}", same[0])


def _asset_refs(page: SitePage) -> list[str]:
    p = page.parser
    refs = list(p.resources)
    for img in p.images:
        refs += [c.split()[0] for c in re.split(r",\s+", img.get("srcset", "")) if c.split()]
        refs += [img[k] for k in ("data-src", "data-lazy-src") if img.get(k)]
    refs += p.meta_prop("og:image") + p.meta("twitter:image")
    refs += [l.get("href", "") for l in p.links if {"icon", "apple-touch-icon", "manifest", "stylesheet"} & set(l.get("rel", "").lower().split())]
    refs += p.posters
    return [r for r in dict.fromkeys(refs) if r and not r.startswith(("data:", "blob:", "#"))]


# ---------------------------------------------------------------- duplicates


def _cluster(site: Site, page: SitePage) -> set[str]:
    return {u for urls in alternates(site, page).values() for u in urls}


def _gives_canonical_to_hidden(site: Site, page: SitePage) -> bool:
    """Its canonical points at a page Google must not keep, so Google is left with this one: its title still counts."""
    if page.noindex or not page.canonicalised_away or not (own := site.on_site(page.canonical)):
        return False
    target, _ = site.find(own)
    return target is not None and target.noindex


def check_duplicates(site: Site) -> None:
    site.ran.update(("site.duplicate_title", "site.duplicate_description", "site.near_duplicate"))
    pages = site.indexable()
    named = [p for p in site.pages.values() if p.indexable or _gives_canonical_to_hidden(site, p)]
    clusters = {p.url: _cluster(site, p) for p in named}
    for fid, what, get in (("site.duplicate_title", "title", lambda p: p.parser.title),
                           ("site.duplicate_description", "meta description", lambda p: " ".join(" ".join(p.parser.meta("description")).split()))):
        groups: dict[str, list[SitePage]] = defaultdict(list)
        for p in named:
            if get(p):
                groups[get(p).casefold()].append(p)
        for group in groups.values():
            group = [p for i, p in enumerate(group) if not any(p.url in clusters[q.url] for q in group[:i])]
            if len(group) > 1:
                site.add(fid, "medium", [p.url for p in group], f"{len(group)} pages share the same {what}", get(group[0]))
    _check_near(site, pages, clusters)


def _check_near(site: Site, pages: list[SitePage], clusters: dict[str, set[str]]) -> None:
    items = [(p, p.main_text.casefold().split()) for p in pages]
    items = [(p, w, set(w)) for p, w in items if len(w) >= MIN_WORDS]
    if len(items) > MAX_COMPARE:
        site.unmeasured["site.near_duplicate (part)"] = f"only {MAX_COMPARE} of {len(items)} pages compared"
        items = items[:MAX_COMPARE]
    groups: list[tuple[list[SitePage], float]] = []
    taken: set[str] = set()
    end = time.process_time() + COMPARE_SECONDS
    for i, (p, words, bag) in enumerate(items):
        if time.process_time() > end:
            site.unmeasured["site.near_duplicate (part)"] = f"comparing takes too long: {i} of {len(items)} pages compared with all others"
            break
        if p.url in taken:
            continue
        group, low = [p], 1.0
        for q, words2, bag2 in items[i + 1:]:
            if q.url in taken or q.url in clusters[p.url] or len(bag & bag2) < 0.6 * max(len(bag), len(bag2)):
                continue
            ratio = difflib.SequenceMatcher(None, words[:1500], words2[:1500], autojunk=False).ratio()
            if ratio >= NEAR_DUPLICATE:
                group.append(q)
                low = min(low, ratio)
        if len(group) > 1:
            taken.update(q.url for q in group)
            groups.append((group, low))
    for group, low in groups:
        same = low >= SAME_TEXT
        note = "the same main text" if same else f"nearly the same main text ({round(low * 100)}% or more equal)"
        extra = "; pages that differ only in a place or keyword are doorway pages" if len(group) > 2 and not same else ""
        site.add("site.near_duplicate", "high" if same or len(group) > 2 else "medium", [p.url for p in group],
                 f"{len(group)} indexable pages have {note}: merge them, write different content or set one canonical{extra}", " ".join(group[1].main_text.split()[:30]))


def _similarity(a: SitePage, b: SitePage) -> float | None:
    x, y = a.main_text.casefold().split()[:1500], b.main_text.casefold().split()[:1500]
    if min(len(x), len(y)) < 40:
        return None
    return difflib.SequenceMatcher(None, x, y, autojunk=False).ratio()


# ---------------------------------------------------------------- canonical, hreflang


def check_canonicals(site: Site) -> None:
    site.ran.update(("canonical.target_missing", "canonical.target_noindex", "canonical.chain", "canonical.many_to_one"))
    unlike: dict[tuple[str, bool], list[SitePage]] = defaultdict(list)
    for p in site.pages.values():
        named = p.canonical
        if not named or not p.canonicalised_away:
            continue
        own = site.on_site(named)
        if own is None:
            continue  # another site: a question, not a defect
        target, hit = site.find(own)
        if hit.no_answer:
            site.unmeasured["canonical.target_missing (part)"] = f"{named_path(own)} gave no usable answer: {hit.no_answer}"
        elif hit.status >= 400:
            site.add("canonical.target_missing", "high", p.url, f"canonical points to {named_path(own)}, which returns {hit.status}", named)
        elif target is None or target is p:
            continue
        elif target.noindex:
            site.add("canonical.target_noindex", "high", p.url, f"canonical points to {sa.shown(target.path)}, which has noindex", named)
        elif target.canonicalised_away and (theirs := target.canonical) and theirs != named:
            site.add("canonical.chain", "medium", p.url, f"canonical points to {sa.shown(target.path)}, whose own canonical is {named_path(theirs)}", named)
        elif hit.redirects:
            site.add("canonical.chain", "medium", p.url, f"canonical points to {named_path(own)}, which redirects to {named_path(hit.url)}", named)
        elif (_similarity(p, target) or 1.0) < 0.5 and not p.noindex:
            unlike[target.url, p.url.split("?")[0] == target.url].append(p)
    for (url, variant), group in unlike.items():
        what = (f"{len(group)} address(es) with parameters show other content than {named_path(url)}, their canonical: right only if they need not be found on their own"
                if variant else f"{len(group)} page(s) with different content name {named_path(url)} as canonical: they drop out of Google")
        site.add("canonical.many_to_one", "low" if variant else "high", [p.url for p in group], what, group[0].canonical or "")


def alternates(site: Site, page: SitePage) -> dict[str, list[str]]:
    """hreflang code -> target URLs, from <link>, the Link header and the sitemap."""
    pairs = [(l.get("hreflang", ""), l.get("href", "")) for l in page.parser.rel("alternate") if l.get("hreflang")]
    for href, attrs in re.findall(r"<([^>]+)>((?:\s*;\s*[\w-]+=\"?[^\",;]+\"?)+)", page.hit.headers.get("link", "")):
        m = re.search(r"hreflang=\"?([\w-]+)", attrs)
        if m and "alternate" in attrs:
            pairs.append((m.group(1), href))
    pairs += site.sitemap_alternates.get(page.url, [])
    out: dict[str, list[str]] = defaultdict(list)
    for code, href in pairs:
        absu = sa.resolve_url(page.base_url, href.strip())
        if absu and clean_url(absu) not in out[code.lower()]:
            out[code.lower()].append(clean_url(absu))
    return out


def check_hreflang(site: Site) -> None:
    ids = ("hreflang.no_return", "hreflang.target_missing", "hreflang.to_noncanonical", "hreflang.duplicate", "hreflang.relative")
    sets = {p.url: alternates(site, p) for p in site.pages.values()}
    if not any(sets.values()):
        site.na.update(dict.fromkeys(ids, "no hreflang annotations"))
        return
    site.ran.update(ids)
    for p in site.pages.values():
        short = [h for l in p.parser.rel("alternate") if l.get("hreflang") and (h := (l.get("href") or "").strip())
                 and not h.lower().startswith(("http://", "https://"))]
        if short:
            site.add("hreflang.relative", "medium", p.url, "hreflang address is not complete: it must start with https:// and the host", short[0])
        for code, urls in sets[p.url].items():
            if len(urls) > 1:
                site.add("hreflang.duplicate", "medium", p.url, f"hreflang {sa.shown(code)} is given for {len(urls)} addresses", " | ".join(urls))
        for url in dict.fromkeys(u for urls in sets[p.url].values() for u in urls):
            _check_alternate(site, p, url, sets)
    foreign = {u for s in sets.values() for urls in s.values() for u in urls if site.on_site(u) is None}
    if foreign:
        site.unmeasured["hreflang.no_return (part)"] = f"{len(foreign)} hreflang target(s) on other hosts were not read, e.g. {sa.shown(min(foreign))}"


def _check_alternate(site: Site, p: SitePage, url: str, sets: dict) -> None:
    own = site.on_site(url)
    if own is None or clean_url(own) == p.url:
        return
    target, hit = site.find(own)
    if hit.no_answer:
        site.unmeasured["hreflang.target_missing (part)"] = f"{named_path(own)} gave no usable answer: {hit.no_answer}"
    elif hit.status >= 400:
        site.add("hreflang.target_missing", "high", p.url, f"hreflang points to {named_path(own)}, which returns {hit.status}", url)
    elif hit.redirects:
        site.add("hreflang.to_noncanonical", "medium", p.url, f"hreflang points to {named_path(own)}, which redirects", url)
    elif target is None or target is p:
        return
    elif target.noindex or target.canonicalised_away:
        why = "has noindex" if target.noindex else f"has canonical {named_path(target.canonical or target.url)}"
        site.add("hreflang.to_noncanonical", "high", p.url, f"hreflang points to {sa.shown(target.path)}, which {why}: the annotation is ignored", url)
    elif p.url not in {u for urls in sets[target.url].values() for u in urls}:
        site.add("hreflang.no_return", "high", p.url, f"{sa.shown(target.path)} does not link back with hreflang: Google ignores the pair", url)


# ---------------------------------------------------------------- robots.txt, 404


def _new_words(p: SitePage, url: str) -> int:
    """How many words of this file stand in lines that exist only after the page's scripts have run (a cookie notice does not count)."""
    def flat(t: str) -> str:
        return " ".join(re.findall(r"\w+", t.lower()))
    whole = re.sub(r"<[^>]+(?:>|\Z)", " ", page_checks.without(p.html, "script", "style", "template"))  # with the menu and footer, which main_text leaves out
    before = f" {flat(html.unescape(whole))} "
    shown = [line for full, got in ((p.render_facts or {}).get("data_lines") or {}).items() if full.split("?")[0] == url for line in got]
    lines = {flat(line) for line in shown
             if not re.search(r"cookie|consent|ciastecz", line, re.IGNORECASE)}
    return sum(len(line.split()) for line in lines if line and f" {line} " not in before)


def check_robots_data(site: Site) -> None:
    """Google renders a page without the files robots.txt keeps from it: a list loaded from such a file is empty for Google."""
    opened = [p for p in site.pages.values() if "data_requests" in (p.render_facts or {})]
    if not opened:
        site.unmeasured["robots.blocks_data"] = "pages were not opened in a browser"
        return
    site.ran.add("robots.blocks_data")
    hidden: dict[str, list[SitePage]] = defaultdict(list)
    for p in opened:
        for url in (p.render_facts or {})["data_requests"]:
            own = site.on_site(url)
            if own and not site.robots.can_fetch("Googlebot", sa.ascii_url(own)):
                hidden[url.split("?")[0]].append(p)
    for url, pages in sorted(hidden.items()):
        words = max(_new_words(p, url) for p in pages)
        if words >= MIN_NEW_WORDS:
            site.add("robots.blocks_data", "high", [p.url for p in pages], f"robots.txt blocks {named_path(url)}, the file this page fills its content from: "
                     f"Google sees the page without it (about {words} words are missing)", path_of(url))


def check_robots_images(site: Site) -> None:
    site.ran.add("robots.blocks_images")
    used: dict[str, list[str]] = defaultdict(list)
    marked: set[str] = set()
    for p in site.pages.values():
        if not p.indexable:
            continue
        in_markup = " ".join(p.parser.jsonld).replace("\\/", "/")
        for ref in _asset_refs(p):
            absu = sa.resolve_url(p.base_url, ref)
            own = site.on_site(absu) if absu and absu.startswith("http") else None
            if own and IMAGE_FILE.search(own) and site.robots.can_fetch("Googlebot", sa.ascii_url(own)) \
                    and not site.robots.can_fetch("Googlebot-Image", sa.ascii_url(own)):
                used[own].append(p.url)
                if sa.split_url(own).path in in_markup:
                    marked.add(own)
    if used:
        example = min(marked or used)
        why = (f", {len(marked)} of them named in structured data, where images must be crawlable" if marked
               else "; keep the rule only if the pictures are meant to stay out of Google Images")
        site.add("robots.blocks_images", "high" if marked else "medium", sorted({u for us in used.values() for u in us}),
                 f"robots.txt keeps Googlebot-Image from {len(used)} picture(s) shown on indexed pages{why}", path_of(example))


def check_robots_scope(site: Site) -> None:
    site.ran.update(("robots.blocks_page", "robots.blocks_assets", "robots.noindex_blocked"))
    check_robots_data(site)
    check_robots_images(site)

    def blocked(url: str) -> bool:
        return not site.robots.can_fetch("Googlebot", sa.ascii_url(url))

    listed = {clean_url(e.url) for e in site.entries}
    for p in site.pages.values():
        if not blocked(p.url):
            continue
        if p.noindex:
            site.add("robots.noindex_blocked", "high", p.url, "robots.txt blocks this noindex page: Google never sees the noindex and can still list the address", p.path)
        elif p.url in listed or site.links.get(p.url):
            site.add("robots.blocks_page", "high" if p.url in listed else "medium", p.url,
                     "robots.txt blocks this page although it is " + ("in the sitemap" if p.url in listed else "linked and has no noindex"), p.path)
    assets: dict[str, list[str]] = defaultdict(list)
    for p in site.pages.values():
        if blocked(p.url):
            continue
        for ref in _asset_refs(p):
            absu = sa.resolve_url(p.base_url, ref)
            own = site.on_site(absu) if absu and absu.startswith("http") else None
            if own and blocked(own):
                assets[own].append(p.url)
    if assets:
        example = min(assets)
        style = any(re.search(r"\.(css|m?js)(\?|$)", a) for a in assets)
        site.add("robots.blocks_assets", "high" if style else "medium", sorted({u for us in assets.values() for u in us}),
                 f"robots.txt blocks {len(assets)} file(s) the pages need (CSS, JS, images): Google cannot render them", path_of(example))


def check_not_found(site: Site) -> None:
    site.ran.update(("site.no_404", "site.soft_404"))
    hit = site.src.get(site.base + PROBE_PATH)
    if hit.status == 200:
        how = f"redirects to {named_path(hit.url)}" if hit.redirects else "returns HTTP 200"
        site.add("site.no_404", "high", "/", f"an address that does not exist {how}; it must return 404 (or 410)", PROBE_PATH)
    elif hit.status == 0 or hit.no_answer:
        site.unmeasured["site.no_404"] = hit.no_answer or hit.error or "no answer"
        site.ran.discard("site.no_404")
    elif site.src.mode == "dist" and not hit.body:
        site.add("site.no_404", "low", "/", "no 404.html in the build: visitors get the bare error page of the hosting", "404.html")
    for src, dst in getattr(getattr(site.src, "conf", None), "fallbacks", []):
        section = re.sub(r"(\*|\(\.\*\))$", "", src)
        hit = site.src.get(site.base + section.rstrip("/") + PROBE_PATH)
        if hit.status == 200 and hit.stands_in:
            site.add("site.soft_404", "high", section, f"every missing address under {sa.shown(section)} answers HTTP 200 with {sa.shown(dst)}: Google sees endless copies "
                     "of one page instead of a 404", f"{src} {dst} 200")
    for p in site.pages.values():
        heads = [p.parser.title, *(t for lvl, t in p.parser.headings if lvl == 1)]
        words = len(p.main_text.split())
        hit_text = next((h for h in heads if NOT_FOUND.search(h)), "")
        if hit_text and words < 120:
            site.add("site.soft_404", "high" if not p.noindex else "medium", p.url, "an error page is served with HTTP 200 (soft 404)", hit_text)
        elif words < 5 and not p.parser.images and not p.parser.exec_scripts and p.indexable:
            site.add("site.soft_404", "medium", p.url, "an empty page is served with HTTP 200: Google treats it as a soft 404", p.main_text)


def run_all(site: Site) -> None:
    guarded(site, build_links)
    for check in (check_sitemap, check_links, check_fragments, check_reach, check_variants, check_assets, check_duplicates, check_missing_from_sitemap,
                  check_canonicals, check_hreflang, check_robots_scope, check_robots_sitemap, check_robots_rules, check_removed_to_home,
                  check_not_found, url_spaces.check_endless, return_days.check_return_days, claim_checks.check_site):
        guarded(site, check)


def guarded(site: Site, check: Callable[[Site], None]) -> None:
    """One check that fails on the text of a page does not end the audit: what it was to decide counts as not measured."""
    before = set(site.ran)
    try:
        with cpu_limit.cpu_limit(CHECK_SECONDS):
            check(site)
    except cpu_limit.PAGE_FAULTS as exc:
        why = cpu_limit.reason(exc)
        site.broken.append(f"{check.__name__}: {why}, so this comparison of pages is not complete")
        for cid in site.ran - before:
            site.ran.discard(cid)
            site.unmeasured[cid] = why


def check_robots_sitemap(site: Site) -> None:
    hit = site.src.get(f"{site.base}/robots.txt")
    if hit.status != 200 or hit.is_html:
        site.na["robots.sitemap_relative"] = "no robots.txt"
        return
    site.ran.add("robots.sitemap_relative")
    lines = re.findall(r"(?im)^[ \t]*sitemap[ \t]*:[ \t]*(\S+)", hit.body.decode("utf-8", "replace"))
    if bad := [u for u in lines if not u.lower().startswith(("http://", "https://"))]:
        site.add("robots.sitemap_relative", "medium", "/", "Sitemap line in robots.txt is not a full address: crawlers ignore it", f"Sitemap: {bad[0]}")


def check_robots_rules(site: Site) -> None:
    if site.src.mode == "dist":
        root = Path(site.src.source)
        site.ran.add("robots.misplaced")
        stray = [f.relative_to(root).as_posix() for f in sorted(root.rglob("robots.txt")) if f.parent != root and "node_modules" not in f.parts]
        if stray:
            site.add("robots.misplaced", "medium", "/", "robots.txt in a subfolder does nothing: crawlers read only /robots.txt", ", ".join(stray[:5]))
    else:
        site.unmeasured["robots.misplaced"] = "a running site does not list its files"
    hit = site.src.get(f"{site.base}/robots.txt")
    if hit.status != 200 or hit.is_html:
        site.na["robots.invalid_rule"] = "no robots.txt"
        return
    site.ran.add("robots.invalid_rule")
    agent, orphans, no_slash = False, [], []
    for raw in hit.body.decode("utf-8-sig", "replace").splitlines():
        line = raw.split("#", 1)[0].strip()
        key, sep, value = (part.strip() for part in line.partition(":"))
        if not sep:
            continue
        if key.lower() in ("user-agent", "useragent", "user agent"):
            agent = True
        elif key.lower() in ("allow", "disallow"):
            if not agent:
                orphans.append(line)
            elif value and not value.startswith(("/", "*")):
                no_slash.append(line)
    if orphans:
        site.add("robots.invalid_rule", "high", "/", "robots.txt rule stands before any User-agent line: crawlers ignore it", " | ".join(orphans[:4]))
    if no_slash:
        site.add("robots.invalid_rule", "high", "/", "robots.txt path does not start with /: crawlers ignore the rule", " | ".join(no_slash[:4]))


__all__ = ["IDS", "Entry", "Site", "page_variants", "read_sitemaps", "run_all"]
