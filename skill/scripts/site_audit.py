#!/usr/bin/env python3
"""Audit a WHOLE site: every page, the links between them, robots.txt, sitemap, structured data and the page after JavaScript.

  site_audit.py --dist dist --base https://SITE/ --out SNAP      a built folder, before the deploy
  site_audit.py --site https://SITE/ --out SNAP                  a running site
  site_audit.py --site http://localhost:3000/ --base https://SITE/ --allow-private --own-site --out SNAP

Read only. Writes SNAP/{snapshot.json,report.json,report.md,off-page.md,pages/,rendered/,files/}; `review.py sheet --snap SNAP` goes on
from there. A second run into the same SNAP first clears these, and only these: answers and other files of the user stay.
Exit: 0 no finding at or above --fail-on; 2 findings; 3 the site (or a part named in report.json) could not be measured, or the run was
stopped; 4 wrong arguments, unreadable input, broken install or an unexpected error.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import functools
import http.server
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path
from types import FrameType
from typing import NoReturn, cast

import claim_checks
import content_checks
import cpu_limit
import overview
import page_checks
import schema_check
import seo_audit as sa
import site_checks
from site_source import (
    HTML_BUDGET,
    PARSE_SECONDS,
    DistSource,
    Hit,
    LiveSource,
    SitePage,
    clean_url,
    crawl,
    drop_tracking,
    html_size,
    inside,
    parse_page,
    path_of,
)

HERE = Path(__file__).resolve().parent
REFERENCES = HERE.parent / "references"
SCHEMA_IDS = ("schema.required", "schema.recommended", "schema.value", "schema.unknown_type", "schema.not_visible",
              "schema.self_serving_review", "schema.wrong_page")
RENDER_IDS = ("render.content_diff", "spam.hidden_rendered", "ux.interstitial", "ux.sideways_scroll", "img.lazy_first_view",
              *content_checks.RENDER_IDS, *claim_checks.RENDER_IDS)  # nothing to say without a browser
MARKUP_IDS = (*content_checks.MARKUP_IDS, *claim_checks.MARKUP_IDS)  # nothing to say without structured data
# fact in the JSON of render.mjs -> checks that need the whole of it; a fact named in "truncated" was cut
FACT_CHECKS = {
    "title": ("render.content_diff",), "canonical": ("render.content_diff",), "robots": ("render.content_diff",),
    "main_text": ("render.content_diff", "robots.blocks_data"), "data_requests": ("robots.blocks_data",), "data_lines": ("robots.blocks_data",),
    "links": ("render.content_diff", "site.broken_link", "site.orphan", "site.deep_page", "site.endless_space"),
    "hidden_text": ("spam.hidden_rendered",), "overlays": ("ux.interstitial",), "desktop_only": ("mobile.hidden_content",), "narrow": ("ux.sideways_scroll",),
    "images": ("img.lazy_first_view", "img.lazy_no_src", "img.css_background"), "images_no_src": ("img.scroll_only", "img.lazy_no_src"),
    **dict.fromkeys(("h1", "meta_description", "lang", "console_errors", "failed_requests", "blocked_hosts", "blocked_requests", "failed_parts", "fault", "reopened"), ()),  # no check reads them
}
WRONG_WHEN_CUT = {"title": "render.content_diff", "canonical": "render.content_diff", "robots": "render.content_diff",
                  "images": "img.lazy_no_src img.css_background", "images_no_src": "img.lazy_no_src"}  # the finding says that something is missing
BLOCKED_IDS = (*RENDER_IDS, "page.error_text", "robots.blocks_data")  # what a page shows when its own POST request was refused proves nothing
FACT_CHECKS["not_loaded"] = BLOCKED_IDS
NO_SERVER, NOT_ASKED = "a built folder has no server", "not part of this run"  # reasons that say nothing about the site
LAYOUT_IDS = tuple(i for i in RENDER_IDS if i != "render.content_diff")  # what a page looks like without its style sheet proves nothing
_CONTENT_TYPES = frozenset({"script", "fetch", "xhr", "eventsource", "websocket"})
# a style sheet that only brings letters; a font of icons is different: without it the page shows the long names of the icons
_FONTS = re.compile(r"^(fonts\.googleapis\.com|fonts\.bunny\.net|use\.typekit\.net|api\.fontshare\.com|rsms\.me)/(?!.*(icon|symbols))", re.IGNORECASE)
_STYLING = re.compile(r"tailwind|unocss|twind", re.IGNORECASE)  # a script that makes the style sheet
# scripts that only count visitors; one that can also show a box (Tag Manager, Hotjar, a chat) is not here
_COUNTERS = re.compile(r"^(([\w-]+\.)*(google-analytics\.com|analytics\.google\.com|doubleclick\.net|googleadservices\.com|clarity\.ms|plausible\.io|cloudflareinsights\.com|vercel-scripts\.com"
                       r"|licdn\.com|bat\.bing\.com|stats\.wp\.com)/|www\.googletagmanager\.com/gtag/|connect\.facebook\.net/.*fbevents\.js)", re.IGNORECASE)
UNSEEN_IDS = ("spam.hidden_rendered", "site.broken_link", "ux.interstitial")
UNSEEN_WORDS = 10  # fewer are a button or an icon
_TELEMETRY = re.compile(r"/_vercel/|/cdn-cgi/|/(collect|beacon|rum|(web-)?vitals|telemetry|pageview|csp-report|envelope)/?$|/api/(event|send)/?$", re.IGNORECASE)
TRANSPORT_IDS = ("http.error", "http.status", "http.redirect_chain", "http.temp_redirect", "http.no_https", "http.content_type")
ALL_IDS = tuple(dict.fromkeys((*(i for i in sa.CHECK_IDS if i != "tool.disallowed"), *site_checks.IDS, *page_checks.IDS, *content_checks.IDS, *claim_checks.IDS, *SCHEMA_IDS)))
# Google rules behind checks that compare pages (the catalogue maps only single-page checks)
CROSS_PAGE_RULES = {
    "robots.blocks_data": ["G-GET-STARTED-03", "G-JAVASCRIPT-SEO-BASICS-02"],
    "robots.blocks_images": ["G-GET-STARTED-03", "G-SD-POLICIES-27", "G-CONTROL-WHAT-YOU-SHARE-09"],
    "site.duplicate_title": ["G-TITLE-LINK-08", "G-GET-STARTED-DEVELOPERS-18", "G-SEO-STARTER-GUIDE-40"],
    "site.duplicate_description": ["G-SEO-STARTER-GUIDE-43", "G-GET-STARTED-DEVELOPERS-18", "G-JAVASCRIPT-SEO-BASICS-10"],
    "site.link_to_redirect": ["G-CONSOLIDATE-DUPLICATE-URLS-12", "G-DESIGNING-A-URL-STRUCTURE-FOR-ECOMMERC-15"],
    "site.mixed_url_variants": ["G-CONSOLIDATE-DUPLICATE-URLS-32", "G-DESIGNING-A-URL-STRUCTURE-FOR-ECOMMERC-15"],
    "canonical.target_missing": ["G-CANONICALIZATION-TROUBLESHOOTING-04", "G-CANONICALIZATION-TROUBLESHOOTING-09"],
    "canonical.target_noindex": ["G-CANONICALIZATION-TROUBLESHOOTING-04", "G-CONSOLIDATE-DUPLICATE-URLS-10"],
    "canonical.chain": ["G-CANONICALIZATION-TROUBLESHOOTING-04", "G-CONSOLIDATE-DUPLICATE-URLS-07"],
    "canonical.many_to_one": ["G-CANONICALIZATION-TROUBLESHOOTING-04", "G-CANONICALIZATION-TROUBLESHOOTING-09"],
    "hreflang.no_return": ["G-LOCALIZED-VERSIONS-41"],
    "hreflang.target_missing": ["G-LOCALIZED-VERSIONS-41", "G-LOCALIZED-VERSIONS-28"],
    "hreflang.to_noncanonical": ["G-CONSOLIDATE-DUPLICATE-URLS-11"],
    "title.h1_mismatch": ["G-TITLE-LINK-12"],
    "site.broken_asset": ["G-GET-STARTED-03"],
    "redirect.loop": ["G-HTTP-STATUS-CODES-08"],
    "robots.invalid_rule": ["G-CREATE-ROBOTS-TXT-16", "G-ROBOTS-TXT-SPEC-39"],
    "robots.misplaced": ["G-CREATE-ROBOTS-TXT-07", "G-ROBOTS-TXT-SPEC-03"],
    "redirect.to_home": ["G-TROUBLESHOOT-CRAWLING-ERRORS-48", "G-SITE-MOVE-WITH-URL-CHANGES-36"],
    "hreflang.relative": ["G-LOCALIZED-VERSIONS-09"],
    "site.endless_space": ["G-URL-STRUCTURE-17", "G-URL-STRUCTURE-19", "G-TROUBLESHOOT-CRAWLING-ERRORS-36", "G-CRAWL-BUDGET-14"],
    "site.price_conflict": ["G-SD-POLICIES-11", "G-AI-OPTIMIZATION-GUIDE-06"],
    "schema.author_type": ["G-SD-POLICIES-11", "G-ARTICLE-11"],
    "site.return_days": ["G-AI-OPTIMIZATION-GUIDE-06", "G-SD-POLICIES-11", "G-RETURN-POLICY-22"],
    "robots.sitemap_relative": ["G-ROBOTS-TXT-SPEC-46", "G-CREATE-ROBOTS-TXT-22"],
}
# Google has no rule that says this; visitors and crawlers still lose the target. Never cite a rule for them.
OWN_CHECKS = frozenset({"site.broken_link", "site.broken_fragment"})
OWN_NOTE = "own check, no Google rule"
# what Node and Chromium need: tokens of the caller are not handed to them (a page that breaks out still runs as this user)
RENDER_ENV = re.compile(r"(?:PATH|HOME|USER|LANG|LANGUAGE|TZ|DISPLAY|WAYLAND_DISPLAY|SEO_PLAYWRIGHT_RUNTIME|CHROME_DEVEL_SANDBOX|SYSTEMROOT|LOCALAPPDATA|NODE_EXTRA_CA_CERTS|LD_LIBRARY_PATH|(?:LC|XDG|FONTCONFIG)_\w+|PLAYWRIGHT_BROWSERS_PATH)$", re.IGNORECASE)
OWN_FOLDERS = ("pages", "rendered", "files")  # written by this tool, cleared before every run
MARKER = ".site-audit"  # this folder was made by this tool, also when the run broke off before snapshot.json
ENDED = "browser stopped in the middle: "
ENDED_BY_PAGE = "the browser stopped at this page"  # + " (exit N)": the page or the computer, nobody can tell from one page
SOME_FAILED = "browser could not finish every page"
PAGES_TO_READ = 300
NO_MEMORY_LIMIT = "the browser ran without a memory limit (systemd-run --user does not work here): stay at the computer when the site is a stranger's"
SAVE_SECONDS = 300.0  # computing time for writing the snapshot
BROWSER_SECONDS = 3600  # all pages together
MEMORY = ("systemd-run", "--user", "--scope", "--quiet", "-p", "MemoryMax=4G", "-p", "MemorySwapMax=0", "-p", "OOMPolicy=continue",
          "-p", f"RuntimeMaxSec={BROWSER_SECONDS + 60}", "--")  # the last one ends the browser also when this program was killed
# The script of a page can throw an error with any words, and a message of this program is read as an instruction:
# only these messages are passed on, in the words written here.
BROWSER_FAULTS = (
    (r"page crashed|Page crashed.*|page\.\w+: Target crashed.*", "the page crashed the browser or took too much memory"),
    (r"page exceeded \d+ ms", "the page did not finish in time"),
    (r"page\.goto: Timeout \d+ms exceeded.*", "the page did not load in time"),
    (r"page too large: the DOM has \d+ characters, only \d+ were saved", "the page is too large after JavaScript"),
    (r"site too large: .*", "the pages before it already filled the space for HTML after JavaScript"),
    (r"ended on a blocked or non-http address", "the page led to an address that is not allowed"),
    (r"cannot resolve \S+: [\w ]{1,30}", "an address could not be resolved"),
    (r"(?s)cannot measure the page: .*", "this program could not measure the page"),
    (r"refused: \S+ has the non-public address .*", "an address in a private network was refused (--allow-private permits it)"),
)
MAX_DOM = 20 * 1024 * 1024  # bytes of one file the browser left; a larger one is not read
PAGE_SECONDS = 30.0  # computing time for the checks of one page; a tenth of it once five pages were too slow
MAX_NESTING_WORK = 30_000_000  # open elements x tags; content_checks looks at all open elements again at every text
KNOWN_SECONDS = 300.0  # computing time for the links of all files of a folder, which decide between /a, /a/ and /a.html
RESTARTS = 5  # a page that ends the whole browser run is left out and the run goes on
STOP_SECONDS = 8  # render.mjs closes its browser within 5
OFF_PAGE = "off-page.md"  # Google rules no page can show: Search Console, feeds, accounts, site moves
TEXT_TYPES = ("text/", "javascript", "json", "xml")
MAX_SOURCES = 60  # own scripts, styles and sitemaps kept for quoting
MAX_SOURCE_TRIES = 300  # addresses asked for them: missing and refused ones cost time too
MAX_SOURCE = 300_000  # bytes; longer files are bundles nobody can quote from
KEPT_HEADERS = ("content-type", "x-robots-tag", "link", "location", "cache-control", "etag", "last-modified", "expires", "vary",
                "strict-transport-security", "content-language", "retry-after")


# ---------------------------------------------------------------- collect


def _addresses_in(html: str, here: str) -> Counter:
    p, used = sa.PageParser(), Counter()
    p.feed(html)
    for c in p.rel("canonical"):
        used[clean_url(sa.resolve_url(here, c.get("href", "")) or here)] += 100
    for a in p.anchors:
        url = sa.resolve_url(here, (a.get("href") or "").strip())
        if url and url.startswith("http"):
            used[clean_url(drop_tracking(url))] += 1
    return used


def known_addresses(src: DistSource, entries: list[site_checks.Entry]) -> dict[str, int]:
    """Addresses the site itself uses, weighted: sitemap and canonical decide over links."""
    known: Counter = Counter()
    for e in entries:
        known[clean_url(e.url)] += 100
    end = time.process_time() + KNOWN_SECONDS
    files = src.html_files()
    for n, f in enumerate(files):
        if time.process_time() > end:
            src.links_unread = len(files) - n
            break
        try:
            with cpu_limit.cpu_limit(PARSE_SECONDS):
                known.update(_addresses_in(f.read_text(encoding="utf-8", errors="replace"), src.default_address(f)))
        except cpu_limit.PAGE_FAULTS:
            continue  # the crawl reads the same file and names it as not read
    return dict(known)


def collect(src, today: dt.date, limit: int) -> tuple[site_checks.Site, sa.Report]:
    """robots.txt -> sitemaps -> every page that can be reached."""
    def get(url: str) -> sa.Response:
        h = src.get(url)
        return sa.Response(h.url, h.status, h.headers, h.body, 0, h.redirects, h.error, h.length)

    rep = sa.Report(src.base + "/", today.isoformat())
    robots = sa.check_robots(rep, src.base, get=get)
    status = rep.facts.get("robots_status") or 0
    if status == 0 or status == 429 or status >= 500:
        rep.not_measured.append("robots.txt could not be fetched" + (f": HTTP {status}" if status else ""))
    candidates = rep.facts.get("robots_sitemaps") or [src.base + "/sitemap.xml"]
    site = site_checks.Site(src, {}, robots, today, limit=limit)
    try:
        with cpu_limit.cpu_limit(site_checks.CHECK_SECONDS):
            sa.check_sitemaps(rep, src.base, candidates, src.robots_allowed, get=get)
            site_checks.read_sitemaps(site, [u for c in candidates if (u := sa.resolve_url(src.base + "/", c))])
    except cpu_limit.PAGE_FAULTS as exc:
        rep.not_measured.append(f"the sitemaps were not read to the end: {cpu_limit.reason(exc)}")
    seeds = [own for e in site.entries if (own := site.on_site(e.url))]
    if src.mode == "dist":
        src.pick_addresses(known_addresses(src, site.entries))
        seeds = [*src.address.values(), *(s for s in seeds if clean_url(s) not in src.address.values())]
    pages, other, left_out = crawl(src, seeds, limit)
    real = {u: p for u, p in pages.items() if not p.hit.variant_of and not p.hit.stands_in}
    site.pages = real
    site.other = {**other, **{u: p.hit for u, p in pages.items() if u not in real}}
    site.left_out.update(left_out)
    site.pages_full = bool(left_out) and html_size(pages) > HTML_BUDGET
    return site, rep


# ---------------------------------------------------------------- render


class _Local(http.server.ThreadingHTTPServer):
    """Serves a built folder to the browser. Absolute links to the public address are pointed here, and back in the result."""
    daemon_threads = True

    def __init__(self, src: DistSource) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.src = src
        self.origin = f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        local = cast("_Local", self.server)
        hit = local.src.get(local.src.base + self.path)
        body, ctype = hit.body, hit.headers.get("content-type", "application/octet-stream")
        if any(t in ctype for t in TEXT_TYPES):
            body = body.replace(local.src.base.encode(), local.origin.encode())
        self.send_response(hit.status or 502)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") and "charset" not in ctype else ""))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        """Quiet: failures show up in the render facts."""

# What stops the browser before render.mjs can say so; the rest of such a message may come from a page, so only these words are used.
START_FAULTS = (("Failed to find executable", "node is not installed or not in PATH"), ("Cannot find module", "a file of the skill or of Playwright is missing"),
                ("ERR_MODULE_NOT_FOUND", "a file of the skill or of Playwright is missing"), ("SyntaxError", "a file of the skill is broken, or this node is too old"),
                ("heap out of memory", "node ran out of memory"), ("heap limit", "node ran out of memory"))


def browser_fault(message: str) -> str:
    """Why a page failed in the browser, never in the words of the page."""
    if re.fullmatch(re.escape(ENDED_BY_PAGE) + r"( \(exit -?\d+\))?", message):
        return message
    if net := re.fullmatch(r"page\.goto: net::(ERR_[A-Z_]{1,60})(?: at .*)?", message):
        return f"the page did not load ({net[1]})"
    return next((words for pattern, words in BROWSER_FAULTS if re.fullmatch(pattern, message)), "an error in the page's own script stopped the browser")


@functools.cache
def memory_limit() -> tuple[str, ...]:
    """Start of a command that keeps the browser within its memory; empty where the system cannot do that."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if subprocess.run([*MEMORY, "true"], capture_output=True, timeout=10, check=False).returncode == 0:
            return MEMORY
    return ()


def _stop(proc: subprocess.Popen) -> None:
    """End the browser run with everything it started."""
    for sig, wait in ((signal.SIGTERM, STOP_SECONDS), (signal.SIGKILL, STOP_SECONDS)):
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, sig)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(wait)


def _follow(proc: subprocess.Popen, total: int, seconds: float) -> bool:
    """Show how far the browser is. -> False when the time is over."""
    done = 0

    def count() -> None:
        nonlocal done
        for line in proc.stdout or ():
            done += line.startswith(("ok ", "FAIL "))

    reader = threading.Thread(target=count, daemon=True)
    reader.start()
    end, shown = time.monotonic() + seconds, 0.0
    while proc.poll() is None and time.monotonic() < end:
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(0.5)
        if time.monotonic() - shown > 5:
            shown = time.monotonic()
            print(f"browser: {done}/{total} pages", file=sys.stderr)
    return proc.poll() is not None


def _host_port(origin: str) -> str:
    sp = sa.split_url(origin)
    return f"{sp.netloc.rpartition('@')[2]}" if sp.port else f"{sp.netloc}:{443 if sp.scheme == 'https' else 80}"


def _render_all(urls: list[dict], out: Path, private: bool, extra: tuple[str, ...] = ()) -> str:
    """Render every page; one that ends the whole run costs only itself: the run goes on, page by page, without it."""
    end = time.monotonic() + BROWSER_SECONDS
    problem, lost = _run_browser(urls, out, private, extra=extra), []
    for _ in range(RESTARTS):
        left = [u for u in urls if not (out / f"{u['key']}.json").is_file()]
        seconds = end - time.monotonic()
        if not problem.startswith(ENDED) or not left or seconds < 60:
            break
        problem = _run_browser(left, out, private, min(120 + 60 * len(left), seconds), one_by_one=True, extra=extra)
        if problem.startswith(ENDED):  # one by one: the first page without a result is the one that did it
            culprit = next((u for u in left if not (out / f"{u['key']}.json").is_file()), None)
            if culprit:
                (out / f"{culprit['key']}.json").write_text(json.dumps({"url": culprit["url"], "error": ENDED_BY_PAGE + (f" ({code[0]})" if (code := re.search(r"exit -?\d+\b", problem)) else "")}), encoding="utf-8")
                lost.append(culprit)
                if len(left) == 1:
                    break
    done = [u for u in urls if (out / f"{u['key']}.json").is_file()]
    if len(lost) > 1 and len(lost) == len(done):  # it ended with every page: the reason is the computer, not a page
        for u in lost:
            (out / f"{u['key']}.json").unlink()
        return problem
    return SOME_FAILED if lost and len(done) == len(urls) else problem or (SOME_FAILED if lost else "")


def _run_browser(urls: list[dict], out: Path, private: bool, seconds: float | None = None, *, one_by_one: bool = False, extra: tuple[str, ...] = ()) -> str:
    """-> why the browser did not do its work, or ''."""
    with tempfile.TemporaryDirectory(prefix="site-audit-", ignore_cleanup_errors=True) as tmp:
        todo, errors = Path(tmp) / "urls.json", Path(tmp) / "errors.txt"
        todo.write_text(json.dumps(urls), encoding="utf-8")
        hosts = ",".join(sorted({*(_host_port(u["url"]) for u in urls), *extra}))
        if not memory_limit():
            print("NOTE: " + NO_MEMORY_LIMIT, file=sys.stderr)
        cmd = [*memory_limit(), "node", str(HERE / "render.mjs"), "--in", str(todo), "--out", str(out), "--allow-hosts", hosts, *(["--concurrency", "1"] if one_by_one else []), *(["--allow-private"] if private else [])]
        with errors.open("w", encoding="utf-8") as err:
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True, errors="replace", start_new_session=True, env={**{k: v for k, v in os.environ.items() if RENDER_ENV.match(k)}, "TMPDIR": tmp})
            except OSError as e:
                return f"browser did not run: {e}"
            with proc:
                try:
                    in_time = _follow(proc, len(urls), seconds or min(120 + 60 * len(urls), BROWSER_SECONDS))
                finally:
                    _stop(proc)
        if not in_time:
            return "browser did not finish in time and was stopped"
        started = "browser started" in errors.read_text(encoding="utf-8", errors="replace").splitlines()
        said = [s for s in errors.read_text(encoding="utf-8", errors="replace").splitlines() if s.startswith("render: ")]  # no line about a page
        cause = next((words for mark, words in START_FAULTS if mark in errors.read_text(encoding="utf-8", errors="replace")), "the system stopped it, most often because the pages took too much memory" if proc.returncode == -9 else "no known cause")
    if proc.returncode == 3:
        return SOME_FAILED
    return "" if proc.returncode == 0 else f"{ENDED if started else 'browser did not run: '}{said[-1][:200] if said else f'exit {proc.returncode}, {cause}'}"


_NUMBER, _MAYBE = (int, float), type(None)
# every fact render.mjs writes, with its type; None only where the browser itself writes it. {"*": x} = any names, all with values like x
_FACTS: dict[str, object] = {
    "url": str, "final_url": str, "title": str, "lang": str, "main_text": str, "error": str, "fault": str, "reopened": str,
    "status": (int, _MAYBE), "lcp_ms": (*_NUMBER, _MAYBE), "body_font_px": (*_NUMBER, _MAYBE), "cls": _NUMBER, "small_text_share": _NUMBER, "tap_targets_small": int, "unseen_words": (int, _MAYBE),
    "viewport_overflow": bool, "sent_away": bool, "led_away": bool, "canonical": [str], "robots": [str], "h1": [str], "console_errors": [str], "blocked_hosts": [str], "led_to": [str], "data_requests": [str], "truncated": [str],
    "links": [{"href": str, "text": str, "rel": str}],
    "images": [{"src": str, "alt": (str, _MAYBE), "loading": str, "complete": bool, "in_first_viewport": bool,
                "naturalWidth": _NUMBER, "naturalHeight": _NUMBER, "displayedWidth": _NUMBER, "displayedHeight": _NUMBER}],
    "images_no_src": [{"selector": str, "alt": str, "data_src": str, "chrome": bool, "width": _NUMBER, "height": _NUMBER}],
    "overlays": [{"selector": str, "text": str, "at": str, "looks_like": str, "coverage": _NUMBER}],
    "hidden_text": [{"selector": str, "text": str, "reason": str, "in_widget": bool, "words": int}],
    "desktop_only": [{"selector": str, "tag": str, "text": str, "words": int}],
    "blocked_requests": [{"url": str, "method": str}], "not_loaded": [{"url": str, "type": str, "blocked": bool}], "failed_parts": [str], "failed_requests": [{"url": str, "status": int, "why": str}],
    "history": {"pushed_on_load": bool, "popstate_handler": bool, "replaced": bool},
    "narrow": {"width": _NUMBER, "scroll_width": _NUMBER, "element": str},
    "data_lines": {"*": [str]},
}


def _fits(value: object, shape: object) -> bool:
    if isinstance(shape, list):
        return isinstance(value, list) and all(_fits(x, shape[0]) for x in value)
    if isinstance(shape, dict):
        return isinstance(value, dict) and all(_fits(v, shape.get(k, shape.get("*"))) for k, v in value.items())
    return isinstance(shape, type | tuple) and isinstance(value, shape) and (not isinstance(value, bool) or shape is bool)


def _usable(facts: dict) -> bool:
    """The facts have the types render.mjs writes. A page can replace the functions they are read with and hand over anything."""
    return _fits(facts, _FACTS)


# what stays true of a page that opened another address by itself: how it left, not what the other page shows
LEAVING_FACTS = ("url", "final_url", "status", "led_away", "led_to", "sent_away", "not_loaded", "blocked_requests", "failed_requests", "data_requests", "blocked_hosts", "truncated", "reopened")


def _rendered(html: Path, facts: Path, origin: str, base: str) -> tuple[dict, str] | str:
    """Facts and HTML of one page, with the public address instead of the local one, or why there are none."""
    if not facts.is_file():
        return "the browser left no result"
    if max(f.stat().st_size for f in (html, facts) if f.is_file()) > MAX_DOM:
        return f"the page after JavaScript is larger than {MAX_DOM // 1024 // 1024} MB"
    try:
        raw = facts.read_text(encoding="utf-8", errors="replace").replace(origin, base)
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return "the result of the browser cannot be read"
    if not isinstance(data, dict) or data.get("error") or not html.is_file():
        return "the result of the browser cannot be read" if not isinstance(data, dict) else browser_fault(str(data["error"])) if data.get("error") else "the browser left no HTML"
    if not _usable(data):
        return "a script of the page changed what the browser reports, so it cannot be used"
    if (data.get("status") or 200) != 200 and not (data.get("led_away") and data["status"] in (404, 410)):  # Python got the page: a limit or a wall for programs. A script that leads to a missing page does it to everybody
        return f"the site answered the browser with {data['status']} instead of the page"
    if data.get("sent_away"):  # the crawl got the page at this address without a redirect
        return f"the site sent the browser to {sa.shown(path_of(str(data.get('final_url'))))} instead of the page"
    text = html.read_text(encoding="utf-8", errors="replace").replace(origin, base)
    html.write_text(text, encoding="utf-8")
    facts.write_text(raw, encoding="utf-8")
    return data, text


def render(src, pages: list[SitePage], keys: dict[str, str], out: Path, load_from: tuple[str, ...] = ()) -> str:
    """Fill rendered_html / render_facts. -> why nothing was rendered, or ''."""
    server = _Local(src) if src.mode == "dist" else None
    origin = server.origin if server else src.site
    if server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        problem = _render_all([{"key": keys[p.url], "url": origin + p.url[len(src.base):]} for p in pages], out, bool(server) or sa.PERMIT_PRIVATE_HOSTS, load_from)
    finally:
        if server:
            server.shutdown()
            server.server_close()
    for p in pages:
        got = _rendered(out / f"{keys[p.url]}.html", out / f"{keys[p.url]}.json", origin, src.base)
        if isinstance(got, str):
            p.render_error = got
        else:
            p.render_facts, p.rendered_html = {**got[0], "url": p.url}, got[1]
            if led_away(p):  # the other page must not speak for this one: no links, words or quotes of it
                p.render_facts, p.rendered_html = {k: v for k, v in p.render_facts.items() if k in LEAVING_FACTS}, None
                (out / f"{keys[p.url]}.json").write_text(json.dumps(p.render_facts), encoding="utf-8")
                (out / f"{keys[p.url]}.html").write_text(p.html, encoding="utf-8")
    return problem


# ---------------------------------------------------------------- one page


def site_name(pages: list[SitePage], base: str) -> str:
    """og:site_name, else the part most titles share, else the domain."""
    names = Counter(n for p in pages for n in p.parser.meta_prop("og:site_name") if n)
    if names:
        return names.most_common(1)[0][0]
    tails: Counter = Counter()
    for p in pages:
        for sep in (" | ", " – ", " - ", " · ", " — "):
            if sep in p.parser.title:
                tails[p.parser.title.rsplit(sep, 1)[1].strip()] += 1
                break
    if tails and tails.most_common(1)[0][1] > max(1, len(pages) // 3):
        return tails.most_common(1)[0][0]
    return sa.split_url(base).netloc.removeprefix("www.").split(".")[0]


# What a reader sees: when the server sends an empty shell, the finished page decides, not the shell.
SEEN_IDS = frozenset({"headings.no_h1", "article.no_author", "article.no_date", "schema.not_visible"})


def _words(text: str) -> int:
    return len(re.findall(r"\w+", text))


_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


def refused_requests(page: SitePage) -> list[str]:
    """Requests other than GET that render.mjs did not let through and that may have brought content (a page-view counter does not)."""
    rows = (page.render_facts or {}).get("blocked_requests") or []
    return [f"{r['method'] if r.get('method') in _METHODS else 'another method'} {sa.shown(path_of(r['url']))}" for r in rows if not _TELEMETRY.search(sa.split_url(r["url"]).path)]


def not_loaded(page: SitePage) -> dict[str, str]:
    """What did not come although the page asked for it: "layout" or "content" -> why, for the first such part."""
    out: dict[str, str] = {}
    for row in (page.render_facts or {}).get("not_loaded") or []:
        url = sa.split_url(row["url"])
        where = f"{url.hostname or ''}{url.path}{'?' if url.query else ''}{url.query}"
        if _COUNTERS.search(where) or _TELEMETRY.search(url.path):
            continue
        if (row["type"] == "stylesheet" and not _FONTS.search(where)) or (row["type"] == "script" and _STYLING.search(where)):
            what = "layout"
        elif row["type"] in _CONTENT_TYPES:
            what = "content"
        else:
            continue
        if row.get("blocked") or url.netloc != sa.split_url(page.url).netloc:
            why = f"the page needs {sa.shown(url.netloc)}, and nothing came from there: {what} may be missing (your own or a trusted site: --load-from HOST)"
        elif row["type"] == "websocket":
            why = f"a live connection of the page did not open: {what} may be missing (a built folder cannot have one; on a running site its server refused this program)"
        else:
            why = f"the site did not give the browser a part of its own page, {sa.shown(path_of(row['url']))}: {what} may be missing (run the audit again later)"
        out.setdefault(what, why)
    return out


def led_away(page: SitePage) -> bool:
    """The page itself (a script, a refresh tag) opened another address: the browser facts describe that other page."""
    return bool((page.render_facts or {}).get("led_away"))


def no_server_behind(page: SitePage) -> bool:
    """The page asked its own site for data and got "not found": a built folder has no server that could answer."""
    facts = page.render_facts or {}
    asked = set(facts.get("data_requests") or [])
    return any(r["status"] in (404, 410) and r["url"] in asked for r in facts.get("failed_requests") or [])


def render_gaps(page: SitePage) -> dict[str, str]:
    """Checks the browser run cannot settle for this page: id -> why."""
    cut = (page.render_facts or {}).get("truncated") or []
    out = {cid: f"the browser kept only a part of: {name}" for name in cut for cid in FACT_CHECKS.get(name, RENDER_IDS)}
    if led_away(page):
        out |= dict.fromkeys(BLOCKED_IDS, "the page leads the browser to another address: its own look was not seen")
    if refused := refused_requests(page):
        out |= dict.fromkeys(BLOCKED_IDS, f"the page asked for {refused[0]}, which the audit never sends: content may be missing (if the code shows that it only counts visits: --counter PATH)")
    for what, why in not_loaded(page).items():
        out |= dict.fromkeys(LAYOUT_IDS if what == "layout" else BLOCKED_IDS, why)
    for name in (page.render_facts or {}).get("failed_parts") or []:
        out |= dict.fromkeys(FACT_CHECKS.get(name, RENDER_IDS), f"this program could not measure: {sa.shown(name)} ({sa.shown((page.render_facts or {}).get('fault') or 'no cause given')})")
    words = (page.render_facts or {}).get("unseen_words", 0)
    if words is None or words >= UNSEEN_WORDS:
        out |= dict.fromkeys(UNSEEN_IDS, f"{'an unknown number of' if words is None else words} words stand in parts this program does not read (shadow DOM, a drawing or a frame of the site)")
    return out


def settle_shell(page: SitePage, rep: sa.Report) -> None:
    """A short page whose finished copy says no more than the server HTML is short, not empty; one that grows is proved empty."""
    shell = next((f for f in rep.findings if f.id == "render.client_side"), None)
    if shell is None or not page.rendered_html or led_away(page) or refused_requests(page) or "content" in not_loaded(page):
        return
    parser = sa.PageParser()
    parser.feed(page.rendered_html)
    before, after = _words(page.parser.visible_text), _words(parser.visible_text)
    new = sum((Counter(re.findall(r"\w+", parser.visible_text)) - Counter(re.findall(r"\w+", page.parser.visible_text))).values())
    if before and new < site_checks.MIN_NEW_WORDS:
        rep.findings.remove(shell)
        rep.skipped.pop("content.thin_html", None)
        sa.check_thin(rep, before)
    elif new >= site_checks.MIN_NEW_WORDS:
        shell.severity = "high"
        shell.message = f"Only {before} words in the server HTML, {after} after scripts have run: the content is rendered by JS; many AI crawlers do not run JS"


def drop_shell_alarms(page: SitePage, rep: sa.Report, extra: list[dict], again: Callable[[str], list[dict]]) -> list[dict]:
    """Remove findings that only say `the text was not there yet`; render.client_side still reports the shell itself."""
    if not page.rendered_html or led_away(page) or not any(f.id == "render.client_side" for f in rep.findings):
        return extra
    final = sa.Report(page.url, rep.fetched_at)
    sa.check_html(final, page.rendered_html, page.url)
    true_ids = {(f.id, str(f.evidence)) for f in final.findings} | {(f["id"], str(f["evidence"])) for f in again(page.rendered_html)}
    rep.findings = [f for f in rep.findings if f.id not in SEEN_IDS or (f.id, str(f.evidence)) in true_ids]
    return [f for f in extra if f["id"] not in SEEN_IDS or (f["id"], str(f["evidence"])) in true_ids]


def page_report(site: site_checks.Site, page: SitePage, known: dict, props: dict) -> tuple[sa.Report, list[dict], dict[str, str]]:
    """-> report, more findings, checks that could not decide on this page (id -> why)"""
    src, hit = site.src, page.hit
    rep = sa.Report(page.url, site.today.isoformat())
    sa.check_http(rep, sa.Response(page.url, hit.status, hit.headers, b"", 0, hit.redirects, hit.error, hit.length), page.url)
    if src.mode == "dist" or src.site != src.base:
        why = NO_SERVER if src.mode == "dist" else f"measured on {src.site}, not on {src.base}"
        rep.findings = [f for f in rep.findings if f.id not in TRANSPORT_IDS]
        rep.executed -= set(TRANSPORT_IDS)
        rep.unmeasured(why, *TRANSPORT_IDS)
    sa.check_html(rep, page.html, page.url)
    settle_shell(page, rep)
    gaps: dict[str, str] = {}

    def read_asset(url: str) -> bytes | None:
        own = site.on_site(url)
        h = src.get(own) if own and src.robots_allowed(own) else None
        return h.body if h and h.status == 200 else None

    def look(html: str, parser: sa.PageParser) -> list[dict]:
        if parser.nesting * html.count("<") > MAX_NESTING_WORK:
            raise RecursionError
        view = page_checks.Page(
            path=page.path, url=page.url, html=html, parser=parser, headers=hit.headers, rendered_html=page.rendered_html,
            part_missing=bool(refused_requests(page)) or "content" in not_loaded(page) or (src.mode == "dist" and no_server_behind(page)),
            render_facts=page.render_facts, base=src.base, today=site.today, read_asset=read_asset, **known)
        out = page_checks.check(view) + content_checks.check(view) + claim_checks.check(view)
        if html == page.html:
            gaps.update(view.unmeasured)
        return out

    def again(html: str) -> list[dict]:
        parser = sa.PageParser()
        parser.feed(html)
        return look(html, parser) + schema_check.check_page(html, page.url, props, site.today)

    extra = look(page.html, page.parser)
    has_markup = bool(rep.facts.get("jsonld_types") or rep.facts.get("microdata"))
    skipped = {*(() if page.render_facts else RENDER_IDS), *(() if has_markup else MARKUP_IDS)}
    rep.ran(*(i for i in (*page_checks.IDS, *content_checks.IDS, *claim_checks.IDS) if i not in skipped))
    if not page.render_facts:
        rep.unmeasured("page not opened in a browser", *RENDER_IDS)
    if has_markup:
        extra += schema_check.check_page(page.html, page.url, props, site.today)
        rep.ran(*SCHEMA_IDS)
    else:
        rep.na("no structured data on any page", *SCHEMA_IDS, *MARKUP_IDS)
    if SHORT_BY_NATURE & set(rep.facts.get("jsonld_types") or []):
        rep.findings = [f for f in rep.findings if f.id != "content.thin_html"]
    extra = drop_shell_alarms(page, rep, extra, again)
    open_checks = render_gaps(page)
    gaps |= {cid: why for cid, why in open_checks.items() if cid in rep.executed or cid in site_checks.IDS}
    wrong = {cid for name in (page.render_facts or {}).get("truncated") or [] for cid in WRONG_WHEN_CUT.get(name, "").split()}
    if "layout" in not_loaded(page) or "not_loaded" in ((page.render_facts or {}).get("truncated") or []):
        wrong |= set(LAYOUT_IDS)
    if led_away(page):
        wrong |= set(RENDER_IDS)
    extra = [f for f in extra if f["id"] not in wrong and not (f["id"] == "page.error_text" and f["id"] in open_checks and f["evidence"] not in page.html)]
    return rep, extra, gaps


# ---------------------------------------------------------------- features

V3_NAMES = {"any_schema": "structured-data"}
TYPE_FEATURES = {"news": {"NewsArticle", "LiveBlogPosting"}, "reviews-content": {"Review", "AggregateRating"},
                 "product-variants": {"ProductGroup"}, "forum": {"DiscussionForumPosting", "QAPage"}, "jobs": {"JobPosting"},
                 "events": {"Event"}, "recipes": {"Recipe"}, "author-pages": {"ProfilePage"}, "video": {"VideoObject"},
                 "shipping-returns": {"OfferShippingDetails", "MerchantReturnPolicy", "ShippingService"}}


SHORT_BY_NATURE = frozenset({"Event", "ContactPage", "VideoObject", "ProfilePage"})  # a date and a place, or an address, is the whole answer


def page_features(page: SitePage, rep: sa.Report) -> dict[str, str]:
    p, types = page.parser, set(rep.facts.get("jsonld_types") or []) | set(rep.facts.get("microdata_types") or [])
    out = {V3_NAMES.get(k, k): v for k, v in sa.detect_features(rep.facts).items()}
    for feature, wanted in TYPE_FEATURES.items():
        if types & wanted:
            out.setdefault(feature, f"markup: {sorted(types & wanted)}")
    rels = {r for a in p.anchors for r in a.get("rel", "").lower().split()}
    affiliate = next((u for u, a in page.links() if page_checks._is_affiliate(sa.split_url(u), a.get("_text", ""))), "")
    query = [urllib.parse.parse_qs(sa.split_url(u).query) for u, _ in page.links() if sa.split_url(u).netloc == sa.split_url(page.url).netloc]
    robots = {d.split(":")[0] for v in page.robots_values for d in sa.robots_directives(v)}
    seen = {
        "affiliate": f"affiliate link {sa.shown(affiliate)}" if affiliate else "",
        "paid-links": "rel=sponsored" if "sponsored" in rels else f"affiliate link {sa.shown(affiliate)}" if affiliate else "",
        "ugc": "rel=ugc" if "ugc" in rels else "",
        "amp": "rel=amphtml" if p.rel("amphtml") else "",
        "separate-mobile-urls": "rel=alternate with a media query" if any(x.get("media") for x in p.rel("alternate")) else "",
        "pagination": "page number in links" if any({"page", "strona", "p"} & q.keys() for q in query) else "",
        "faceted-navigation": "links with several parameters" if any(len(q) > 1 for q in query) else "",
        "url-parameters": "links with parameters" if any(query) else "",
        "embeds": f"{p.iframes} iframe(s)" if p.iframes else "",
        "paywall": "isAccessibleForFree in markup" if "isaccessibleforfree" in page.html.lower() else "",
        "custom-robots-rules": f"robots: {', '.join(map(sa.shown, sorted(robots)[:10]))}" if robots - {"index", "follow", "all", "max-image-preview", "max-snippet", "max-video-preview"} else "",
        "interstitials": "overlay after load" if (page.render_facts or {}).get("overlays") else "",
        "dates-shown": page_checks.shown_date(page_checks.Page(page.path, page.url, page.html, p)),
        "pdf-files": "links to PDF" if any(sa.split_url(u).path.lower().endswith(".pdf") for u, _ in page.links()) else "",
    }
    return {**{k: v for k, v in seen.items() if v}, **out}


# ---------------------------------------------------------------- report


def merge_findings(found: list[tuple[str, dict]]) -> list[dict]:
    """The same defect on many pages = one finding with `pages`."""
    groups: dict[tuple, dict] = {}
    for path, f in found:
        key = (f["id"], f["severity"], f["message"])
        g = groups.setdefault(key, {**f, "pages": []})
        g["pages"] += [p for p in (f.get("pages") or [f.get("page") or path]) if p not in g["pages"]]
        g["rules"] = list(dict.fromkeys([*g.get("rules", []), *f.get("rules", [])]))
    out = []
    for g in groups.values():
        g["page"] = g["pages"][0] if g["pages"] else "/"
        if len(g["pages"]) < 2:
            g.pop("pages")
        out.append(g)
    return sorted(out, key=lambda f: (-sa.SEV_ORDER[f["severity"]], f["id"], f["page"]))


def rules_by_check() -> dict[str, list[str]]:
    """check id -> Google rules it decides, from both maps."""
    out: dict[str, list[str]] = defaultdict(list, {k: list(v) for k, v in sa.rule_index().items()})
    for check, rules in CROSS_PAGE_RULES.items():
        out[check] = list(dict.fromkeys([*out[check], *rules]))
    for check in OWN_CHECKS:
        out[check] = [OWN_NOTE]
    mapped = json.loads((REFERENCES / "rule-map.json").read_text(encoding="utf-8"))["scripted"]
    for rule, checks in mapped.items():
        for c in checks:
            if rule not in out[c]:
                out[c].append(rule)
    return dict(out)


def off_page() -> tuple[int, str]:
    """Rules that ask for an action but cannot be seen in any page: listed for the owner, never dropped in silence."""
    rules = json.loads((REFERENCES / "rules.json").read_text(encoding="utf-8"))
    mine = [r for r in rules if r["check"] == "n/a" and r["kind"] in sa.ACTIONABLE_KINDS]
    out = [f"# {len(mine)} Google rules this audit does not judge", "",
           "They concern Search Console, feeds, accounts or one-time operations, not pages. Read `blocker` and `high` when the topic applies.", ""]
    for sev in ("blocker", "high", "medium", "low"):
        group = sorted((r for r in mine if r["severity"] == sev), key=lambda r: r["id"])
        out += [f"## {sev} ({len(group)})", ""] + [f"- {r['id']}: {r['text']}" for r in group] + [""]
    return len(mine), "\n".join(out)


def as_dict(f: sa.Finding, path: str) -> dict:
    return {"id": f.id, "severity": f.severity, "page": path, "message": f.message, "evidence": f.evidence, "rules": list(f.rules)}


# advice that only makes sense for a page meant for Google
PUBLIC_ONLY = frozenset({"canonical.missing", "schema.none", "content.thin_html", "meta.description_missing", "title.long", "title.short",
                         "title.h1_mismatch", "render.content_diff", "schema.recommended"})


_SEARCH_PATH = re.compile(r"(^|/)(search|search-results|szukaj|wyszukiwanie|wyszukiwarka|wyniki-wyszukiwania|suche|suchergebnisse|leit|leita|leitarnidurstodur)(\.\w+)?/?$", re.IGNORECASE)
_SEARCH_HEAD = re.compile(r"\b(search results|results for|wyniki wyszukiwania|szukaj na stronie|suchergebnisse|leitarnidurstodur)\b")
_SEARCH_NAME = re.compile(r"(q|s|query|search|szukaj|fraza|suche|leit)\b", re.IGNORECASE)


def is_search_page(page: SitePage) -> bool:
    """Results of the site's own search: Google asks for noindex there."""
    heads = schema_check._fold(" | ".join([page.parser.title, *(t for lvl, t in page.parser.headings if lvl == 1)]))
    by_path = bool(_SEARCH_PATH.search(sa.split_url(page.url).path))
    form = any(i.get("type", "").strip().lower() == "search" or _SEARCH_NAME.match(i.get("name", "").strip()) for i in page.parser.inputs)
    return form and (by_path or bool(_SEARCH_HEAD.search(heads))) or by_path and bool(_SEARCH_HEAD.search(heads))


def settle_noindex(site: site_checks.Site, page: SitePage, found: list[dict]) -> list[dict]:
    """A page kept out of Google on purpose is no defect; one that the site itself promotes to Google is."""
    if not page.noindex:
        return found
    promoted = page.path == "/" or page.url in site.sitemap_addresses
    out = [f for f in found if f["id"] not in PUBLIC_ONLY]
    if is_search_page(page):
        return [f for f in out if f["id"] not in sa.NOINDEX_IDS]
    for f in out:
        if f["id"] in sa.NOINDEX_IDS and not promoted:
            f |= {"severity": "medium", "message": "page is kept out of Google (noindex): right for private pages, wrong for a page that should be found"}
    return out


def audit(src, today: dt.date, limit: int, out: Path, browser: bool, preview: bool, load_from: tuple[str, ...] = (), counters: tuple[str, ...] = ()) -> tuple[site_checks.Site, dict, dict, dict]:
    """-> site, report, features, page key per URL"""
    site, base_rep = collect(src, today, limit)
    pages = sorted(site.pages.values(), key=lambda p: (p.path != "/", p.path))
    keys = {p.url: f"p{i:04d}" for i, p in enumerate(pages, 1)}
    for p in pages:
        p.ignore_noindex = preview
    problems = list(base_rep.not_measured)
    if not pages:
        problems.append("no page could be read")
    if browser and pages:
        why = render(src, pages, keys, out / "rendered", load_from)
        forget_counters(pages, counters)
        lost = [f"{sa.shown(p.path)} ({p.render_error})" for p in pages if not p.render_facts]
        problems += [why] if why and not (lost and why == SOME_FAILED) else []
        problems += [f"{len(lost)} page(s) failed in the browser: {', '.join(lost[:5])}"] if lost else []
    found = [("/", as_dict(f, "/")) for f in base_rep.findings]
    reports, features = [base_rep], {}
    name, props = site_name(pages, src.base), schema_check.load_props()
    known = {"site_name": name, **content_checks.site_context(pages, name)}
    gaps: dict[str, list[str]] = defaultdict(list)
    slow = 0
    for n, p in enumerate(pages, 1):
        if n % 50 == 0:
            print(f"checks: {n}/{len(pages)} pages", file=sys.stderr)
        try:
            with cpu_limit.cpu_limit(PAGE_SECONDS if slow < 5 else PAGE_SECONDS / 10):
                rep, extra, missed = page_report(site, p, known, props)
        except cpu_limit.PAGE_FAULTS as exc:
            slow += isinstance(exc, cpu_limit.TooSlow)
            why = cpu_limit.reason(exc)
            problems.append(f"{sa.shown(p.path)}: {why}, this page was not checked")
            site.other[p.url] = site.pages.pop(p.url).hit  # the checks that compare pages would stumble over it too
            site.links_cut = f"{sa.shown(p.path)}: {why}"
            del keys[p.url]
            continue
        if "links" in ((p.render_facts or {}).get("truncated") or []):
            site.links_cut = f"the browser kept only a part of: links ({sa.shown(p.path)})"
        for cid, why in missed.items():
            gaps[cid].append(f"{sa.shown(p.path)}: {why}")
        if preview:
            sa.apply_preview(rep)
        reports.append(rep)
        found += [(p.path, f) for f in settle_noindex(site, p, [as_dict(f, p.path) for f in rep.findings] + extra)]
        own = page_features(p, rep)
        p.features = sorted(own)
        for k, v in own.items():
            features.setdefault(k, f"{p.path}: {v}")
        p.types = sorted(set(rep.facts.get("jsonld_types") or []) | set(rep.facts.get("microdata_types") or []))
    site_checks.run_all(site)
    problems += site.broken
    found += [("/", f) for f in site.findings]
    if any(h.redirects for h in site.other.values()) or getattr(src.conf, "rules", None):
        features.setdefault("redirects", "the site redirects some addresses")
    if site.has_video_sitemap:
        features.setdefault("video-sitemap", "a sitemap or a feed lists videos")
    note_gaps(site, reports, gaps, {f["id"] for _, f in found})
    try:
        with cpu_limit.cpu_limit(site_checks.CHECK_SECONDS):
            problems += unread(site)
    except cpu_limit.PAGE_FAULTS as exc:
        problems.append(f"which addresses were not read is unknown: {cpu_limit.reason(exc)}")
    return site, balance(found, reports, site, problems), features, keys


def unread(site: site_checks.Site) -> list[str]:
    """Addresses that were to be read and were not: the audit of this site is not complete."""
    opened = led_to_unread(site)  # first: it may still ask for an address
    out = [f"{len(site.left_out)} address(es) not read: {site.why_left_out}, so this is a partial measurement"] if site.left_out else []
    silent = {u: h.no_answer for u, h in site.other.items() if h.no_answer}
    if silent:
        url, why = next(iter(sorted(silent.items())))
        out.append(f"{len(silent)} address(es) gave no usable answer, e.g. {sa.shown(path_of(url))}: {why}")
    if opened:
        out.append(f"{len(opened)} page(s) of this site that another page opens by itself (script or refresh tag), e.g. {sa.shown(path_of(opened[0]))}: no link and no sitemap leads there, "
                   "so they and what they link to were not read; link to them or list them in the sitemap (a second view of a page already read: give it that page as canonical), then run again")
    if site.sitemaps_unread:
        url, why = next(iter(sorted(site.sitemaps_unread.items())))
        out.append(f"{len(site.sitemaps_unread)} sitemap(s) not read, e.g. {sa.shown(path_of(url))}: {why}")
    cut = sorted(u for u, p in site.pages.items() if p.hit.headers.get("x-audit-truncated"))
    if cut:
        out.append(f"{len(cut)} page(s) longer than this program reads, e.g. {sa.shown(path_of(cut[0]))}: only the beginning was checked")
    if isinstance(site.src, DistSource) and (links := site.src.outside_links()):
        out.append(f"{len(links)} link(s) that lead out of the folder, e.g. {sa.shown(links[0])}: what they point to was not read")
    if isinstance(site.src, DistSource) and (names := site.src.unusable_names()):
        out.append(f"{len(names)} file(s) whose name is not UTF-8, e.g. {sa.shown(names[0])}: no address leads to them, they were not read")
    if isinstance(site.src, DistSource) and site.src.links_unread:
        out.append(f"the links of {site.src.links_unread} file(s) were not counted within {KNOWN_SECONDS:.0f} s: the audit may use another spelling of their address (/a, /a/, /a.html) than the site")
    if ours := sorted(u for u in barred(site) if site.robots.can_fetch("Googlebot", sa.ascii_url(u))):
        out.append(f"{len(ours)} address(es) that robots.txt opens to Google and closes to this program, e.g. {sa.shown(path_of(ours[0]))}: "
                   "they were not read; --own-site reads them when the owner asked for this audit")
    if other := other_address(site):
        out.append(f"CHECK --base: most pages call themselves {sa.shown(other)}, not {site.base}. A wrong --base spoils the canonical, sitemap and language checks; "
                   "if --base is right, this is the most important finding")
    return out


def _opened_page(site: site_checks.Site, page: SitePage, own: str) -> bool:
    """The address is a page of its own that Google may show. Not one: this page again with a number in the address (/?v=123), a login,
    another view of this address that names a page already read as its canonical."""
    full = site.src.get(own)  # again: find() keeps no text
    if not full.body:
        return True
    opened = parse_page(full.url, full)
    opened.ignore_noindex = page.ignore_noindex  # a preview closes every page to Google, so it says nothing about a login
    views = {page.url, opened.url, own}
    again = own.split("?")[0] == page.url.split("?")[0] and (_looks(opened, views) == _looks(page, views) or (opened.canonicalised_away and opened.canonical in site.pages))
    return not again and not opened.noindex


def _looks(page: SitePage, views: set[str]) -> tuple[str, str, set[str]]:
    """What tells two views of one address apart: title, text, links. A counter, a clock, a link to itself do not."""
    links = {u.split("#")[0] for u, _ in page.links()} - views
    return re.sub(r"\d+", "0", page.parser.title), re.sub(r"\d+", "0", page.main_text), links


def led_to_unread(site: site_checks.Site) -> list[str]:
    """Pages of this site that only a script or a refresh tag opens: the crawl follows links, so it never saw them."""
    found = set()
    for page in list(site.pages.values()):
        if page.noindex:  # an account page that sends strangers to the login: kept out of Google on purpose
            continue
        facts = page.render_facts or {}
        tag = page_checks.refresh_target(page_checks.Page(page.path, page.url, page.html, page.parser)) if "refresh" in page.html.lower() else ""
        for url in (*(facts.get("led_to") or []), tag):
            own = site.on_site(site_checks.public(site, url)) if url else None
            read, hit = site.find(own) if own else (None, None)
            if own and hit and read is None and hit.status == 200 and hit.is_html and clean_url(hit.url) not in site.pages and _opened_page(site, page, own):
                found.add(own)
    return sorted(found)


def note_gaps(site: site_checks.Site, reports: list[sa.Report], gaps: dict[str, list[str]], decided: set[str]) -> None:
    """A check that could not decide on some page is no pass: unmeasured, or measured in part when it found something elsewhere."""
    for cid, where in gaps.items():
        why = f"{where[0]}" + (f" (and {len(where) - 1} more page(s))" if len(where) > 1 else "")
        if cid in decided:
            site.unmeasured[f"{cid} (part)"] = why
            continue
        site.unmeasured[cid] = why
        for r in [*reports, site]:
            (r.ran if r is site else r.executed).discard(cid)


def balance(found: list, reports: list[sa.Report], site: site_checks.Site, problems: list[str]) -> dict:
    """Every check id ends in exactly one of ran / na / unmeasured."""
    ran = site.ran.union(*(r.executed for r in reports)) & set(ALL_IDS)
    na, unmeasured = dict(site.na), {k: v for k, v in site.unmeasured.items() if k in ALL_IDS}
    for r in reports:
        for cid, (status, why) in r.skipped.items():
            (na if status == sa.NOT_APPLICABLE else unmeasured).setdefault(cid, why)
    unmeasured = {k: v for k, v in unmeasured.items() if k not in ran}
    na = {k: v for k, v in na.items() if k not in ran and k not in unmeasured}
    for cid in ALL_IDS:
        if cid not in ran and cid not in na and cid not in unmeasured:
            unmeasured[cid] = f"{NOT_ASKED}: seo_audit.py URL --psi / --bot-access"
    index = rules_by_check()
    findings = merge_findings(found)
    for f in findings:
        f["rules"] = list(dict.fromkeys([*f.get("rules", []), *index.get(f["id"], [])]))
    partial = {k: v for k, v in site.unmeasured.items() if k not in ALL_IDS}
    for r in reports:  # settled on other pages, not on this one
        for cid, (status, why) in r.skipped.items():
            if status == sa.NOT_MEASURED and cid in ran and cid not in r.executed:
                partial.setdefault(f"{cid} (part)", f"{sa.shown(path_of(r.target))}: {why}")
    return {"findings": findings, "ran": sorted(ran), "na": na, "unmeasured": unmeasured, "partial": partial, "problems": problems}


# ---------------------------------------------------------------- write


_BREAKS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")


def one_line(text: str) -> str:
    """Text from the site that cannot start a line of its own in our files."""
    return _BREAKS.sub(" ", text)


def _solid(address: str) -> str:
    """A whole address without spaces and arrows: a link of the page must not write an answer of the server into http.txt."""
    return urllib.parse.quote(address, safe="/?&=%.:-_~+,;@[]#!$'()*|", errors="replace")


def http_facts(site: site_checks.Site) -> str:
    src = site.src
    if src.mode == "dist":
        lines = [f"Built folder {src.source}. Status, redirects and headers below follow _redirects / _headers / vercel.json; the server itself was not measured."]
    else:
        lines = [f"Measured on {src.site}" + (f" (public address {src.base})" if src.site != src.base else "")]
        if src.site.startswith("https://"):
            lines.append("HTTPS: certificate accepted (valid chain, host name matches)")
    hits: list[tuple[str, Hit]] = [(p.url, p.hit) for p in site.pages.values()]
    hits += sorted({**{sm: site.src.get(sm) for sm in site.sitemaps}, **site.other}.items(), key=lambda x: x[0])
    for url, h in hits:
        via = "".join(f" [{s}] {_solid(path_of(u))} ->" for s, u in h.redirects)
        heads = "; ".join(f"{k}: {h.headers[k]}" for k in KEPT_HEADERS if h.headers.get(k))
        target = f" {_solid(path_of(h.url))}" if h.redirects and h.status else ""
        lines.append(f"{_solid(url)} ->{via}{target} {h.status or h.error} {heads}".rstrip())
    return "\n".join(map(one_line, lines)) + "\n"


def keep_sources(out: Path, site: site_checks.Site, known: set[str]) -> dict[str, str]:
    """The site's own scripts, styles, data files and further sitemaps, so that the review can quote them: name -> file."""
    wanted = list(site.sitemaps)
    for p in site.pages.values():
        wanted += [u for f in p.parser.sources if (u := sa.resolve_url(p.base_url, f))]
    kept: dict[str, str] = {}
    tries = 0
    for url in dict.fromkeys(wanted):
        own = site.on_site(url)
        name = sa.split_url(own or "").path.lstrip("/")
        kind = re.search(r"\.(m?js|css|json|webmanifest|xml)$", name)
        if not own or not kind or name in known or name in kept:
            continue
        tries += 1
        if tries > MAX_SOURCE_TRIES:
            break
        if not site.src.robots_allowed(own):
            continue
        hit = site.src.get(own)
        if hit.status != 200 or hit.is_html or len(hit.body) > MAX_SOURCE:
            continue
        kept[name] = f"files/source-{len(kept) + 1:03d}{kind[0]}"
        (out / kept[name]).write_bytes(hit.body)
        if len(kept) >= MAX_SOURCES:
            break
    return kept


def barred(site: site_checks.Site) -> set[str]:
    """Addresses robots.txt closed to this program: known by name, not read."""
    return site.barred | {u for u, h in site.other.items() if h.error.startswith("refused: disallowed")}


def write_snapshot(out: Path, site: site_checks.Site, report: dict, features: dict, keys: dict[str, str], options: dict | None = None) -> None:
    for d in ("pages", "files"):
        (out / d).mkdir(parents=True, exist_ok=True)
    listed = []
    for url, key in keys.items():
        p = site.pages[url]
        text = p.parser.visible_text
        if len(text.split()) <= sa.SHELL_WORDS and p.render_facts:
            text = p.render_facts.get("main_text") or text
        (out / "pages" / f"{key}.html").write_text(p.html, encoding="utf-8")
        (out / "pages" / f"{key}.txt").write_text(text, encoding="utf-8", errors="replace")
        done = p.render_facts is not None
        listed.append({"path": p.path, "url": url, "status": p.hit.status, "html": f"pages/{key}.html", "text": f"pages/{key}.txt",
                       "rendered": f"rendered/{key}.html" if done else None, "render_facts": f"rendered/{key}.json" if done else None,
                       "title": p.parser.title, "lang": p.parser.lang or "", "indexable": p.indexable, "canonical": p.canonical,
                       "types": p.types, "features": p.features, "words": len(text.split())})
    files = {"http.txt": "files/http.txt"}
    (out / "files/http.txt").write_text(http_facts(site), encoding="utf-8")
    root = Path(site.src.source) if site.src.mode == "dist" else None
    for name in ("_redirects", "_headers", "vercel.json"):
        if root and (root / name).is_file() and inside(root, root / name):
            (out / "files" / name).write_bytes((root / name).read_bytes())
            files[name] = f"files/{name}"
    for name in ("robots.txt", "sitemap.xml"):
        hit = site.src.get(f"{site.base}/{name}")
        if hit.status == 200 and not hit.is_html:
            (out / "files" / name).write_bytes(hit.body)
            files[name] = f"files/{name}"
    files |= keep_sources(out, site, set(files))
    snap = {"base": site.base + "/", "mode": site.src.mode, "source": site.src.source, "fingerprint": site.src.fingerprint, "options": options or {}, "barred": sorted(path_of(u) for u in barred(site)), "created": dt.datetime.now(tz=dt.UTC).isoformat(timespec="seconds"),
            "pages": listed, "files": files, "features": features, "types": sorted({t for p in site.pages.values() for t in p.types})}
    count, text = off_page()
    (out / OFF_PAGE).write_text(text, encoding="utf-8")
    _json(out / "snapshot.json", snap)
    _json(out / "report.json", report)
    (out / "report.md").write_text(markdown(site, report, features, count, (options or {}).get("counters") or []), encoding="utf-8", errors="replace")


def _json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", errors="replace")  # half of an emoji cannot be written


def _cell(text: str) -> str:
    return sa.in_cell(str(text)).strip().replace("`", "'")


def markdown(site: site_checks.Site, report: dict, features: dict, not_judged: int, counters: list[str] | tuple[str, ...] = ()) -> str:
    count = Counter(f["severity"] for f in report["findings"])
    out = [f"# SEO audit of {site.base}/", "",
           overview.SITE_TEXT, "",
           f"{len(site.pages)} pages, {len(report['ran'])} checks ran, {len(report['na'])} do not apply, {len(report['unmeasured'])} not measured.",
           "Findings: " + ", ".join(f"{count[s]} {s}" for s in sa.SEV_ORDER), ""]
    out += [f"**NOT MEASURED:** {_cell(sa.message(p))}" for p in report["problems"]]
    started = any(p.render_facts or p.render_error for p in site.pages.values())
    out += [f"**NOTE:** {NO_MEMORY_LIMIT}"] if started and not memory_limit() else []
    twice = [(p.path, p.render_facts["reopened"]) for p in site.pages.values() if p.render_facts and p.render_facts.get("reopened")]
    out += [f"**NOTE:** {len(twice)} page(s) opened twice, because a file got no answer the first time, e.g. {sa.shown(twice[0][0])} ({_cell(twice[0][1])}). Many such pages: look at the server"] if twice else []
    out += [f"**NOTE:** taken as counters of visits because the one who started the audit said so (--counter): {_cell(', '.join(counters))}"] if counters else []
    for sev in sa.SEV_ORDER:
        group = [f for f in report["findings"] if f["severity"] == sev]
        if not group:
            continue
        out += ["", f"## {sev}", "", "| Check | Pages | What is wrong | Evidence | Rules |", "|---|---|---|---|---|"]
        for f in group:
            pages = f.get("pages") or [f["page"]]
            shown = ", ".join(pages[:4]) + (f" +{len(pages) - 4}" if len(pages) > 4 else "")
            rules = ", ".join(f["rules"][:3]) + (f" +{len(f['rules']) - 3}" if len(f["rules"]) > 3 else "")
            out.append(f"| {f['id']} | {_cell(shown)} | {_cell(sa.message(f['message']))} | {_cell(f['evidence'])[:160]} | {rules} |")
    out += ["", "## Not measured", ""] + [f"- {k}: {_cell(v)}" for k, v in {**report["unmeasured"], **report["partial"]}.items()]
    out += [f"- {not_judged} Google rules no page can show (Search Console, feeds, accounts): listed in {OFF_PAGE}"]
    out += ["", "## Site features (decide which questions review.py asks)", ""] + [f"- {k}: {_cell(v)}" for k, v in sorted(features.items())]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- CLI


def hosts_named(text: str) -> tuple[str, ...]:
    """--load-from: names of sites, each with a port or without, sorted."""
    names = {x.strip().lower() for x in text.split(",") if x.strip()}
    if bad := [x for x in names if not re.fullmatch(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:\d{1,5})?", x) or int(x.partition(":")[2] or 1) not in range(1, 65536)]:
        raise argparse.ArgumentTypeError(f"not a host name: {bad[0]!r} (write cdn.example.com, without https:// and path)")
    return tuple(sorted(names))


def counters_named(text: str) -> tuple[str, ...]:
    """--counter: paths of the site that only count visits, sorted."""
    paths = {x.strip() for x in text.split(",") if x.strip()}
    if bad := [x for x in paths if not re.fullmatch(r"/[\w./~-]*\w", x, re.ASCII)]:
        raise argparse.ArgumentTypeError(f"not a path: {bad[0]!r} (write /api/count, the whole path without the address of the site)")
    return tuple(sorted(paths))


def forget_counters(pages: list[SitePage], counters: tuple[str, ...]) -> None:
    """A message to a counter the operator named brings no content. Only POST, only to the page's own site, only the exact path."""
    for p in pages:
        facts = p.render_facts or {}
        if rows := facts.get("blocked_requests"):
            own = sa.split_url(p.url).netloc
            facts["blocked_requests"] = [r for r in rows if not (r["method"] == "POST" and (at := sa.split_url(r["url"])).netloc == own and at.path in counters)]


def _limit(value: str) -> int:
    if not value.isdecimal() or int(value) < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return int(value)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = sa.ArgParser(description="SEO audit of a whole site (read only)")
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--dist", help="folder with the built site (needs --base)")
    where.add_argument("--site", help="address of a running site")
    ap.add_argument("--base", help="public address of the site (https://...)")
    ap.add_argument("--out", required=True, help="snapshot folder (new or made by this tool)")
    ap.add_argument("--limit", type=_limit, default=PAGES_TO_READ, help=f"most pages to read (default {PAGES_TO_READ}); robots.txt, sitemaps, images and scripts come on top")
    ap.add_argument("--own-site", action="store_true", help="your own or a client's site: read it even where robots.txt says no")
    ap.add_argument("--allow-private", action="store_true", help="allow localhost and private addresses")
    ap.add_argument("--load-from", type=hosts_named, default=(), metavar="HOST[,HOST]", help="other sites the pages may load parts from in the browser (your own data or style server); all others are refused and named")
    ap.add_argument("--counter", type=counters_named, default=(), metavar="PATH[,PATH]", help="paths of your own site that only count visits (read the code first): a message to them, never sent by this audit, does not make the page incomplete")
    ap.add_argument("--no-render", action="store_true", help="do not open pages in a browser (render checks stay unmeasured)")
    ap.add_argument("--preview", action="store_true", help="preview that is noindexed on purpose: check it as if it were public")
    ap.add_argument("--fail-on", choices=["high", "medium", "low"], default="high")
    ap.add_argument("--delay", type=float, default=0.0, help="seconds between requests to a running site")
    a = ap.parse_args(argv)
    if a.dist and not a.base:
        ap.error("--dist needs --base (the public address)")
    for value in (a.base, a.site):
        if value and not sa.placeholder(value) and (not value.startswith(("http://", "https://")) or not sa.resolve_url(value, "") or not sa.split_url(value).hostname):
            ap.error(f"{value!r} is not an address (https://...)")
    return a


def placeholder_base(a: argparse.Namespace) -> str:
    """Why the audit would measure an address that is nobody's, or ''."""
    if a.site and (why := sa.placeholder(a.site, local=not a.base)):
        return f"--site {a.site} {why}" + ("; give the public address with --base" if not sa.placeholder(a.site, local=False) else "")
    return f"--base {a.base} {why}; put the public address of the site in" if a.base and (why := sa.placeholder(a.base)) else ""


def other_address(site: site_checks.Site) -> str | None:
    """The host most pages name as their own, when it is not the one given in --base: a typo there spoils many checks."""
    hosts = Counter(sa.split_url(p.canonical).hostname for p in site.pages.values() if p.canonical)
    if not hosts:
        return None
    host, times = hosts.most_common(1)[0]
    return host if host and host != sa.split_url(site.base).hostname and times * 2 > len(site.pages) else None


def prepare_out(out: Path) -> None:
    """A folder without the evidence of an earlier run. Only what this tool writes is removed; links are removed, never followed."""
    if out.is_symlink():
        raise ValueError(f"{out} is a link; give the folder itself as --out")
    ours = any((out / name).is_file() and not (out / name).is_symlink() for name in ("snapshot.json", MARKER))
    if out.exists() and any(out.iterdir()) and not ours:  # NotADirectoryError when it is a file
        raise ValueError(f"{out} is not empty and not a snapshot; give another --out")
    out.mkdir(parents=True, exist_ok=True)
    for link in [p for p in out.iterdir() if p.is_symlink()]:
        link.unlink()
    (out / MARKER).write_text("made by site_audit.py; pages/, rendered/, files/ and the reports are replaced by every run\n", encoding="utf-8")
    for name in (*OWN_FOLDERS, "snapshot.json", "report.json", "report.md", OFF_PAGE):
        old = out / name
        if old.is_dir() and not old.is_symlink():
            shutil.rmtree(old)
        else:
            old.unlink(missing_ok=True)


def _interrupt(_signal: int, _frame: FrameType | None) -> NoReturn:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None, stopped: int = 3) -> int:
    if threading.current_thread() is not threading.main_thread():
        return sa.guarded(lambda: _main(argv), stopped)
    # `kill` and a closed terminal end the browser too; under nohup the hang-up stays ignored
    before = {s: signal.signal(s, _interrupt) for s in (signal.SIGTERM, signal.SIGHUP) if signal.getsignal(s) is not signal.SIG_IGN}
    try:
        return sa.guarded(lambda: _main(argv), stopped)
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def _main(argv: list[str] | None) -> int:
    a = parse_args(argv)
    if why := placeholder_base(a):
        print(f"NOT MEASURED: {sa.message(why)}", file=sys.stderr)
        return 3
    sa.PERMIT_PRIVATE_HOSTS = a.allow_private
    out = Path(a.out)
    if a.dist and Path(a.dist).resolve().is_relative_to(out.resolve()):
        print(f"broken input: --dist {a.dist} lies inside --out {out}, which is cleared", file=sys.stderr)
        return 4
    try:
        src = DistSource(a.dist, a.base) if a.dist else LiveSource(a.site, a.base, a.own_site, a.delay)
        prepare_out(out)
    except ValueError as e:
        print(f"NOT MEASURED: {sa.message(e)}", file=sys.stderr)
        return 3
    except OSError as e:
        print(f"broken input: --out {out} or the site cannot be used: {e}", file=sys.stderr)
        return 4
    try:
        today = dt.datetime.now(tz=dt.UTC).date()
        site, report, features, keys = audit(src, today, a.limit, out, not a.no_render, a.preview, a.load_from, a.counter)
        with cpu_limit.cpu_limit(SAVE_SECONDS):
            write_snapshot(out, site, report, features, keys, {"preview": a.preview, "own_site": a.own_site, "limit": a.limit, "load_from": list(a.load_from), "counters": list(a.counter)})
    except cpu_limit.TooSlow:
        print("NOT MEASURED: saving what was read took too much computing time, so there is no snapshot", file=sys.stderr)
        return 3
    except (OSError, KeyError) as e:
        print(f"broken install, unreadable input or --out: {e!r}", file=sys.stderr)
        return 4
    count = Counter(f["severity"] for f in report["findings"])
    print(f"{len(site.pages)} pages; findings: " + ", ".join(f"{count[s]} {s}" for s in sa.SEV_ORDER) + f"; {out / 'report.md'}")
    for p in report["problems"]:
        print(f"NOT MEASURED: {sa.message(p)}", file=sys.stderr)
    if report["problems"]:
        return 3
    return 2 if any(sa.SEV_ORDER[f["severity"]] >= sa.SEV_ORDER[a.fail_on] for f in report["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
