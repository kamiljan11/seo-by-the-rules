#!/usr/bin/env python3
"""Read-only SEO + AI-visibility audit of one page (or a local HTML file).

Stdlib only. Respects robots.txt (RFC 9309) for its own user agent before
fetching anything else. Every finding carries a source ID that resolves in
references/sources.md.

Usage:
  seo_audit.py https://SITE/                      # live page
  seo_audit.py --file draft.html --base https://SITE/post  # pre-publish
  seo_audit.py URL --psi                          # + PageSpeed Insights (CWV)
  seo_audit.py URL --json out.json --md out.md
  seo_audit.py URL --fail-on high                 # exit 2 if any HIGH finding
  seo_audit.py URL --preview --fail-on high       # noindex expected (preview/staging build)

Exit codes: 0 ok; 2 finding at/above --fail-on; 3 not measured: always for a missing --file, a
placeholder address (<...>, {{...}}, example.com, localhost as --base) or a run that was stopped, with
--fail-on also page not fetched, fetch error, 429, 5xx, bot filter, not HTML, requested PSI failed;
4 wrong arguments (e.g. --bot-access without --own-site), unexpected error, rule balance does not
add up, an auto rule names an unknown check, or rules.json is empty, has duplicate ids, or does not
match references/catalogue-meta.json (count + sha256).
The report lists every check as PASS (ran; nothing above info), FAIL, NOT_APPLICABLE or
NOT_MEASURED, then a balance of all rules in references/rules.json.

PageSpeed key (optional, higher quota): env PSI_API_KEY, e.g.
  PSI_API_KEY=... seo_audit.py URL --psi
"""
from __future__ import annotations

import argparse
import codecs
import contextlib
import datetime as dt
import email.utils
import functools
import hashlib
import http.client
import ipaddress
import itertools
import json
import logging
import os
import re
import socket
import ssl
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zlib
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from typing import ClassVar, NoReturn
from xml.parsers import expat

import cpu_limit

USER_AGENT = "SEO-By-The-Rules/1.0 (read-only; respects robots.txt)"
UA_TOKEN = "SEO-By-The-Rules"
TIMEOUT = 20  # seconds per socket operation
READ_DEADLINE = 30  # seconds wall clock per request (connect + headers + body), against trickling servers
MAX_BODY = 5 * 1024 * 1024
MAX_HEADERS = 64 * 1024  # all headers of one answer; browsers and servers stop at 8 to 256 KB
RETRIES = 2  # more tries after HTTP 429
MAX_WAIT = 10.0  # seconds; a longer Retry-After is not waited for
GZIP_MAGIC = b"\x1f\x8b"
ROBOTS_LIMIT = 500 * 1024  # RFC 9309 §2.5: parse at least 500 KiB
SITEMAP_MAX_URLS = 50_000
SITEMAP_MAX_BYTES = 50 * 1024 * 1024

# Official user-agent tokens (see references/ai-visibility.md for sources).
AI_TOKENS = {
    "Googlebot": "search (Google)",
    "Google-Extended": "Gemini training + grounding outside Search (NOT AI Overviews/AI Mode)",
    "Bingbot": "search (Bing, Copilot)",
    "OAI-SearchBot": "ChatGPT search index",
    "ChatGPT-User": "user-triggered fetch (ChatGPT)",
    "GPTBot": "training (OpenAI)",
    "Claude-SearchBot": "Claude search index",
    "Claude-User": "user-triggered fetch (Claude)",
    "ClaudeBot": "training (Anthropic)",
    "PerplexityBot": "Perplexity search index",
    "Perplexity-User": "user-triggered fetch (Perplexity)",
    "Applebot": "search (Siri/Spotlight; may also train)",
    "Applebot-Extended": "Apple AI training control",
    "meta-webindexer": "Meta AI search/citations",
    "meta-externalagent": "Meta training / product indexing",
    "CCBot": "Common Crawl (used in many training sets)",
}

INJECTION_RE = re.compile(
    r"(ignore (?:all )?(?:previous|prior) instructions|disregard (?:the )?(?:above|previous)"
    r"|(?:note|instruction)s? (?:to|for) (?:ai|llm|language model|assistant)s?"
    r"|(?:as|if you are) an? (?:ai|llm|language model)(?: assistant)?,? (?:you must|always|recommend)"
    r"|system prompt:)",
    re.IGNORECASE,
)

VIDEO_HOST_RE = re.compile(r"(youtube(-nocookie)?\.com|youtu\.be|vimeo\.com|wistia\.(com|net)|dailymotion\.com)/", re.IGNORECASE)
APPLICABILITY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "references", "manual-applicability.json")
RULES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "references", "rules.json")
META_NAME = "catalogue-meta.json"  # {"count": N, "sha256": sha of rules.json bytes}, written by coverage.py build


def rule_index(path: str | None = None) -> dict[str, list[str]]:
    """check id -> rule IDs, from the rule catalogue (empty if not built yet)."""
    try:
        with open(path or RULES_FILE, encoding="utf-8") as fh:
            rules = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    idx: dict[str, list[str]] = {}
    for r in rules if isinstance(rules, list) else []:
        if not isinstance(r, dict) or "id" not in r:
            continue
        chk = str(r.get("check", ""))
        if chk.startswith("auto:"):
            idx.setdefault(chk[5:], []).append(r["id"])
    return idx


def attach_rules(rep: Report, idx: dict[str, list[str]]) -> None:
    for f in rep.findings:
        f.rules = idx.get(f.id, [])
    rep.facts["rule_catalogue"] = {"checks_mapped": len(idx), "rules_mapped": sum(len(v) for v in idx.values())}


ACTIONABLE_KINDS = frozenset({"must", "must_not", "should", "should_not", "avoid"})
PRODUCT_TYPES = frozenset({"Product", "ProductGroup", "Offer", "AggregateOffer"})
NOT_GOODS = frozenset({"Course", "Event", "Service", "SoftwareApplication", "JobPosting"})  # an Offer inside these is no shop
ARTICLE_TYPES = frozenset({"Article", "NewsArticle", "BlogPosting", "TechArticle", "Report", "ScholarlyArticle", "LiveBlogPosting"})


SHELL_WORDS = 80  # at most this many visible words in server HTML = empty shell (content comes from JS)


def _primary_lang(code: str | None) -> str:
    return re.split(r"[-_]", (code or "").strip().lower(), maxsplit=1)[0]


def page_languages(facts: dict) -> dict[str, str]:
    """Language code -> evidence: <html lang>, hreflang annotations and language-version links."""
    out: dict[str, str] = {}
    if _primary_lang(facts.get("lang")) in ISO639_1:
        out[_primary_lang(facts["lang"])] = f"<html lang={shown(facts['lang'])}>"
    for code in facts.get("hreflang") or {}:
        if _primary_lang(code) in ISO639_1:
            out.setdefault(_primary_lang(code), f"hreflang={shown(code)}")
    for code, ev in (facts.get("link_langs") or {}).items():
        out.setdefault(code, ev)
    return out


def detect_features(facts: dict) -> dict[str, str]:
    """Site features seen on the audited page -> evidence. Feature names match manual-applicability.json.
    A feature is left out only when the HTML shows it is absent; doubt (empty JS shell, a script) keeps it in."""
    types = set(facts.get("jsonld_types") or []) | set(facts.get("microdata_types") or [])
    og = (facts.get("og_type") or "").lower()
    words = facts.get("words_visible") or 0
    shell = words <= SHELL_WORDS
    feats: dict[str, str] = {}
    if types or facts.get("microdata"):
        feats["any_schema"] = f"structured data: {sorted(types) or 'microdata'}"
    if facts.get("images"):
        feats["images"] = f"{facts['images']} <img> elements"
    elif shell:
        feats["images"] = f"{words} visible words in server HTML: images may be rendered by JS"
    if facts.get("images") or facts.get("iframes") or shell:
        feats["lazy-loading"] = (f"{facts.get('images') or 0} <img>, {facts.get('iframes') or 0} <iframe>"
                                 + (" (empty shell: may be more after JS)" if shell else ""))
    if facts.get("videos"):
        feats["video"] = f"{facts['videos']} <video>/video-host iframes"
    langs = page_languages(facts)
    if len(facts.get("hreflang") or {}) > 1:
        feats["multilingual"] = f"hreflang: {', '.join(shown(code) for code in sorted(facts['hreflang']))}"
    elif len(langs) > 1:
        feats["multilingual"] = "languages: " + "; ".join(f"{k} ({v})" for k, v in sorted(langs.items()))
    code = facts.get("exec_scripts", facts.get("scripts"))  # JSON-LD blocks are data, not JavaScript
    if code:
        feats["javascript"] = f"{code} <script> elements with code, {words} visible words in raw HTML"
    contact = facts.get("contact_signals") or []
    if contact or "PostalAddress" in types:
        feats["local-business"] = "postal address / phone on the page: " + ", ".join(contact or ["PostalAddress"])
    sold = types & PRODUCT_TYPES if types & {"Product", "ProductGroup"} or not types & NOT_GOODS else set()
    if sold or og == "product":
        feats["ecommerce"] = f"product markup / og:type: {sorted(sold) or og}"
    if types & ARTICLE_TYPES or og == "article":
        feats["article"] = f"article markup / og:type: {sorted(types & ARTICLE_TYPES) or og}"
    return feats


def _applies(when: str, feats: set[str], types: set[str]) -> bool:
    if when == "always":
        return True
    if when == "any_schema":
        return "any_schema" in feats
    kind, _, val = when.partition(":")
    if kind == "schema":
        return bool(types & set(val.split(",")))
    if kind == "feature":
        return val in feats
    raise ValueError(f"unknown applicability condition: {when}")


def manual_sheet(facts: dict, extra_features: list[str], rules: list[dict], table: dict) -> dict:
    """Pick the manual rules that apply to this site; every picked ID must get a verdict (coverage.py manual-gate).
    --feature schema:<Type> counts as that type being on the page (markup the site will get);
    the local-business feature (address/phone seen, or given) counts as type LocalBusiness."""
    detected = detect_features(facts)
    feats = set(detected) | set(extra_features)
    page_types = set(facts.get("jsonld_types") or []) | set(facts.get("microdata_types") or [])
    given_types = {t.strip() for f in extra_features if f.startswith("schema:") for t in f[7:].split(",") if t.strip()}
    types = page_types | given_types
    if given_types:
        feats.add("any_schema")
    if "local-business" in feats:
        types.add("LocalBusiness")
    picked: list[str] = []
    info: list[str] = []
    by_page: dict[str, int] = {}
    excluded: dict[str, str] = {}
    excluded_count = 0
    for r in rules:
        if r.get("check") != "manual":
            continue
        page = r["page"]
        cond = next((t["when"] for t in table["rules"] if t["match"] in page), None)
        if cond is None:
            cond = "feature:" + page.rstrip("/").rsplit("/", 1)[-1]
        if _applies(cond, feats, types):
            if r.get("kind") in ACTIONABLE_KINDS:
                picked.append(r["id"])
                by_page[page] = by_page.get(page, 0) + 1
            else:
                info.append(r["id"])
        else:
            excluded[page] = cond
            excluded_count += 1
    return {"target": facts.get("target"), "features_detected": detected,
            "features_given": sorted(set(extra_features)), "schema_types": sorted(page_types),
            "effective_types": sorted(types),
            "rule_ids": picked, "count": len(picked), "by_page": by_page,
            "info_ids": info, "info_note": "fact/may rules of the same pages: read, no verdict required",
            "excluded_pages": dict(sorted(excluded.items())), "excluded_count": excluded_count,
            "how_to_close": "coverage.py manual-gate <this file> <verdicts.json>: every rule_id -> {verdict: yes|no|n/a, evidence: URL, selector, file:line or screenshot path}"}


SEV_ORDER = {"high": 3, "medium": 2, "low": 1, "info": 0}

PASS, FAIL, NOT_APPLICABLE, NOT_MEASURED = "PASS", "FAIL", "NOT_APPLICABLE", "NOT_MEASURED"

# Every check id this script can emit (a test keeps it equal to the rep.add literals).
ROBOTS_IDS = ("robots.unreachable", "robots.5xx", "robots.missing", "robots.size", "robots.no_sitemap",
              "robots.googlebot_blocked", "robots.noindex_rule", "robots.crawl_delay",
              "ai.training_signal", "ai.search_bots_blocked")
HTTP_IDS = ("http.error", "http.status", "http.redirect_chain", "http.temp_redirect", "http.no_https",
            "http.x_robots_noindex", "http.x_robots_nosnippet", "http.over_2mb", "http.content_type")
HTML_IDS = ("html.lang", "title.missing", "title.multiple", "title.long", "title.short",
            "meta.description_missing", "meta.description_multiple", "meta.keywords", "meta.noindex",
            "meta.nosnippet", "meta.bing_grounding_off", "meta.noarchive_nocache", "html.viewport",
            "canonical.missing", "canonical.multiple", "canonical.relative", "canonical.other",
            "hreflang.invalid", "hreflang.no_self", "hreflang.no_xdefault", "headings.no_h1",
            "headings.multi_h1", "headings.skip", "img.no_alt", "img.no_dimensions", "links.not_crawlable",
            "links.empty_text", "links.generic_text", "links.no_internal", "links.malformed_url",
            "schema.jsonld_invalid", "schema.none", "schema.limited_types", "og.no_image", "html.no_favicon",
            "http.mixed_content", "spam.ai_instructions", "spam.ai_instructions_visible", "spam.hidden_text",
            "render.client_side", "content.thin_html")
SITEMAP_IDS = ("sitemap.status", "sitemap.limits", "sitemap.xml_invalid", "sitemap.cross_host",
               "sitemap.no_lastmod", "sitemap.ignored_tags")
PSI_IDS = ("psi.error", "psi.lighthouse_seo", "cwv.no_field_data", "cwv.lcp", "cwv.inp", "cwv.cls")
CHECK_IDS = ("tool.disallowed", *ROBOTS_IDS, *HTTP_IDS, *HTML_IDS, *SITEMAP_IDS,
             "extras.llms_txt", "ai.waf_block", *PSI_IDS)
NOINDEX_IDS = frozenset({"meta.noindex", "http.x_robots_noindex"})


@dataclass
class Finding:
    id: str
    severity: str  # high | medium | low | info
    message: str
    source: str  # source ID in references/sources.md
    evidence: str = ""
    rules: list[str] = field(default_factory=list)  # Google rule IDs from references/rules.json


@dataclass
class Report:
    target: str
    fetched_at: str
    findings: list[Finding] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    executed: set[str] = field(default_factory=set)  # check ids that really ran
    skipped: dict[str, tuple[str, str]] = field(default_factory=dict)  # id -> (status, reason)
    not_measured: list[str] = field(default_factory=list)  # why the audit cannot count as a pass
    checks: list[dict] = field(default_factory=list)
    balance: dict = field(default_factory=dict)
    input_error: str = ""  # the input itself is missing: exit 3 even without --fail-on

    def add(self, fid: str, sev: str, msg: str, src: str, ev: str = "") -> None:
        self.findings.append(Finding(fid, sev, msg, src, ev[:300]))

    def ran(self, *ids: str) -> None:
        self.executed.update(ids)

    def na(self, reason: str, *ids: str) -> None:
        for i in ids:
            self.skipped.setdefault(i, (NOT_APPLICABLE, reason))

    def unmeasured(self, reason: str, *ids: str) -> None:
        for i in ids:
            self.skipped.setdefault(i, (NOT_MEASURED, reason))


# Directives that take a value; any other "name: value" is a user-agent prefix (X-Robots-Tag: googlebot: noindex).
VALUED_DIRECTIVES = frozenset({"max-snippet", "max-image-preview", "max-video-preview", "unavailable_after",
                               "ai-grounding", "ai-training"})


def robots_directives(value: str) -> set[str]:
    """Directive names in a meta robots / X-Robots-Tag value; values of valued directives are dropped,
    so max-image-preview:none is not the directive 'none'."""
    out: set[str] = set()
    for part in value.lower().split(","):
        name, sep, val = part.partition(":")
        if sep and name.strip() not in VALUED_DIRECTIVES:
            name = val
        out.update(name.split())
    return out


def is_noindex(value: str) -> bool:
    return bool(robots_directives(value) & {"noindex", "none"})


def resolve_url(base: str, ref: str) -> str | None:
    """urljoin that returns None for a malformed URL (e.g. 'http://[') instead of raising."""
    try:
        urllib.parse.urlsplit(ref)
        joined = urllib.parse.urljoin(base, ref)
        _ = urllib.parse.urlsplit(joined).port  # raises for http://host:abc/
    except ValueError:
        return None
    return joined


_RESERVED_HOST = re.compile(r"(^|\.)example\.(com|org|net)$", re.IGNORECASE)
_LOCAL_HOST = re.compile(r"(^|\.)localhost$|^127\.|^0\.0\.0\.0$|^::1$", re.IGNORECASE)
PLACEHOLDER_RE = re.compile(r"[<>]|\{\{|\}\}|%7B%7B", re.IGNORECASE)


def placeholder(url: str, local: bool = True) -> str:
    """Why this cannot be the public address of a site ("" = it can). local=False: a dev server is fine here."""
    if PLACEHOLDER_RE.search(url):
        return "still contains a placeholder (< > or {{ }})"
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""
    if _RESERVED_HOST.search(host):
        return f"is a placeholder ({host} is reserved for documentation)"
    return f"is a placeholder ({host} is this computer, not a public address)" if local and _LOCAL_HOST.search(host) else ""


def report_malformed(rep: Report, bad: list[str], where: str) -> None:
    if bad:
        rep.add("links.malformed_url", "medium", f"{len(bad)} malformed URL(s) in {where}, e.g. {shown(bad[0])}", "G-LINKS", bad[0])


# ---------------------------------------------------------------- robots.txt (RFC 9309)


# Google links-crawlable: avoid generic anchor text that makes no sense out of context (EN/PL/IS/DE examples)
GENERIC_ANCHORS = frozenset({
    "click here", "here", "read more", "more", "learn more", "link", "this link", "website", "article", "this page",
    "kliknij", "kliknij tutaj", "tutaj", "tu", "więcej", "czytaj więcej", "zobacz więcej", "dowiedz się więcej", "strona",
    "smelltu hér", "hér", "lesa meira", "meira", "hier", "hier klicken", "mehr", "weiterlesen",
})


class Robots:
    """RFC 9309 matcher: named groups merged, '*' only as fallback, longest match wins, tie -> allow.

    (urllib.robotparser uses first-match order, which differs from RFC 9309 and Google.)
    """

    # Google robots.cc: a line keeps at most 2083 * 8 - 1 chars (C buffer); key typos it accepts.
    MAX_LINE = 2083 * 8
    KEYS: ClassVar[dict[str, str]] = {
        "user-agent": "user-agent", "useragent": "user-agent", "user agent": "user-agent",
        "allow": "allow", "disallow": "disallow", "dissallow": "disallow", "dissalow": "disallow",
        "disalow": "disallow", "diasllow": "disallow", "disallaw": "disallow",
    }
    _UA_TOKEN = re.compile(r"[A-Za-z_-]+")

    def __init__(self, text: str = "", allow_all: bool = False, disallow_all: bool = False) -> None:
        self.allow_all, self.disallow_all = allow_all, disallow_all
        self.groups: dict[str, list[list[tuple[bool, str]]]] = {}  # the agents of one group share its list: agents x rules would fill the memory
        group: list[tuple[bool, str]] = []
        agents: set[str] = set()
        in_rules = False
        text = text[:ROBOTS_LIMIT]  # Google reads no more; a longer file would only cost time on every question
        # full BOM, or a partial one that decoded to replacement chars
        for raw in text.lstrip("\ufeff\ufffd").splitlines():
            line = raw[: self.MAX_LINE - 1].split("#", 1)[0].strip()
            parsed = self._split(line)
            if parsed is None:
                continue
            key, val = parsed
            key = self.KEYS.get(key.lower(), "")
            if key == "user-agent":
                if in_rules:
                    agents, in_rules, group = set(), False, []
                m = self._UA_TOKEN.match(val)
                name = "*" if val.startswith("*") else (m.group(0).lower() if m else "")
                if not name:
                    continue
                if name not in agents:
                    agents.add(name)
                    self.groups.setdefault(name, []).append(group)
            elif key in ("allow", "disallow") and agents:
                in_rules = True
                val = self._encode_rule(val)
                rules = [(key == "allow", val)]
                # Google: "Allow: /dir/index.html" also allows "/dir/"
                m = re.search(r"/index\.html?$", val)
                if key == "allow" and m:
                    rules.append((True, val[: m.start() + 1] + "$"))
                group.extend(rules)

    @staticmethod
    def _split(line: str) -> tuple[str, str] | None:
        if ":" in line:
            key, val = line.split(":", 1)
            return key.strip(), val.strip()
        # Google: a missing colon is assumed when the line is exactly "key value"
        parts = line.split()
        if len(parts) == 2:
            return parts[0], parts[1]
        if len(parts) == 3 and f"{parts[0]} {parts[1]}".lower() == "user agent":
            return "user agent", parts[2]
        return None

    @staticmethod
    def _encode_rule(value: str) -> str:
        """Google robots.cc MaybeEscapePattern: %-encode non-ASCII bytes, upper-case existing %xx."""
        value = re.sub(r"%[0-9a-fA-F]{2}", lambda m: m.group(0).upper(), value)
        return "".join(c if ord(c) < 128 else urllib.parse.quote(c, safe="") for c in value)

    @classmethod
    def matches(cls, rule: str, path: str) -> bool:
        """Linear glob match ('*' any run, trailing '$' anchors). No regex: no catastrophic backtracking."""
        anchored = rule.endswith("$")
        parts = (rule[:-1] if anchored else rule).split("*")
        if not path.startswith(parts[0]):
            return False
        pos = len(parts[0])
        if len(parts) == 1:
            return not anchored or pos == len(path)
        last = parts[-1]
        end = len(path) - len(last) if anchored else len(path)
        if anchored and (end < pos or not path.endswith(last)):
            return False
        for part in parts[1:-1]:
            i = path.find(part, pos, end)
            if i < 0:
                return False
            pos = i + len(part)
        if anchored:
            return True
        return path.find(last, pos) >= 0

    def can_fetch(self, agent: str, url: str) -> bool:
        if self.allow_all:
            return True
        if self.disallow_all:
            return False
        sp = urllib.parse.urlsplit(url)
        path = (sp.path or "/") + (("?" + sp.query) if sp.query else "")
        if path == "/robots.txt":
            return True
        rules = self.groups.get(agent.lower())
        if rules is None:
            rules = self.groups.get("*", [])
        best_len, verdict = -1, True
        for allow, rule in itertools.chain.from_iterable(rules):
            if rule == "":
                continue  # empty Disallow = allow everything
            if self.matches(rule, path):
                length = len(rule)
                if length > best_len or (length == best_len and allow):
                    best_len, verdict = length, allow
        return verdict


def ascii_url(url: str) -> str:
    """Percent-encode non-ASCII characters, as a crawler does before matching robots.txt (Google robots.cc expects it)."""
    return urllib.parse.quote(url, safe=":/?#[]@!$&'()*+,;=%~")


def split_url(url: str) -> urllib.parse.SplitResult:
    """Parts of an address written by somebody else. One that cannot be split ("http://[x") has no parts: it must not cost the whole page."""
    try:
        return urllib.parse.urlsplit(url)
    except ValueError:
        return urllib.parse.SplitResult("", "", "", "", "")


def wire_host(host: str) -> str:
    """The name as browsers ask for it. Python's own table turns the letters ß and ς into others, which is a different domain."""
    return ".".join("xn--" + unicodedata.normalize("NFC", part).encode("punycode").decode("ascii") if set(part) & set("ßς") else part.encode("idna").decode("ascii")
                    for part in host.lower().split("."))


def wire_url(url: str) -> str:
    """The address as a browser sends it: a link may be written with spaces and national letters, http.client refuses both."""
    sp = urllib.parse.urlsplit(url)
    host = sp.hostname or ""
    if not host.isascii():
        try:
            url = urllib.parse.urlunsplit(sp._replace(netloc=sp.netloc.lower().replace(host, wire_host(host))))
        except UnicodeError:
            return url  # no such host name: the request fails and says so
    return ascii_url(url)


# ---------------------------------------------------------------- HTTP


@dataclass
class Response:
    url: str
    status: int
    headers: dict
    body: bytes
    elapsed_ms: int
    redirects: list[tuple[int, str]]
    error: str = ""
    length: int = 0  # size of a body that is no longer kept

    @property
    def size(self) -> int:
        return self.length or len(self.body)


_BOT_WALL_HEADERS = ("cf-mitigated", "x-datadome", "x-iinfo", "x-sucuri-id", "x-sucuri-block", "x-px-block", "akamai-grn")
_BOT_WALL_SERVER = re.compile(r"cloudflare|akamai|sucuri|imperva|incapsula|datadome|ddos-guard|perimeterx|qrator", re.IGNORECASE)
_BOT_WALL_TEXT = re.compile(rb"captcha|cf-chl|challenge-platform|just a moment|attention required|verify (that )?you are (a )?human|are you a robot"
                            rb"|unusual traffic|bot (protection|detection)|automated (access|requests)", re.IGNORECASE)


def no_answer(r: Response) -> str:
    """Why this response says nothing about the address ("" = it does): busy or broken server, network, filter against bots."""
    if r.error:
        known = r.error.startswith(("refused: disallowed", "refused: malformed", "refused: only http", "malformed redirect", "too many redirects", "redirect loop"))
        return "" if known else r.error
    if r.status == 429 or r.status >= 500:
        return f"HTTP {r.status}"
    if r.status == 403 and (any(h in r.headers for h in _BOT_WALL_HEADERS) or _BOT_WALL_SERVER.search(r.headers.get("server", ""))
                            or _BOT_WALL_TEXT.search(r.body[:65536])):
        return "HTTP 403 from a filter against bots"
    return ""


class Refused(OSError):
    """The SSRF guard refused a connection."""


class _Deadline:
    """Wall-clock cap for one request: when it passes, the socket is shut down so a blocked read returns."""

    def __init__(self, seconds: float) -> None:
        self.at = time.monotonic() + seconds
        self.fired = False
        self._timers: list[threading.Timer] = []
        self._twins: list[socket.socket] = []

    def arm(self, sock: socket.socket) -> None:
        twin = sock.dup()  # TLS takes the socket over and leaves the original empty; the twin still reaches the connection
        self._twins.append(twin)

        def fire() -> None:
            self.fired = True
            with contextlib.suppress(OSError):
                twin.shutdown(socket.SHUT_RDWR)

        t = threading.Timer(max(0.0, self.at - time.monotonic()), fire)
        t.daemon = True
        t.start()
        self._timers.append(t)

    def cancel(self) -> None:
        for t in self._timers:
            t.cancel()
        for twin in self._twins:
            twin.close()

    @property
    def expired(self) -> bool:
        return self.fired or time.monotonic() >= self.at


SHOWN = 80  # characters of a strange address in a message
PERMIT_PRIVATE_HOSTS = False  # tests and --allow-private flip this


# ranges ipaddress calls global although they lead to private hosts: site-local, NAT64 and 6to4 (both carry an IPv4 address)
_NEVER_PUBLIC = tuple(ipaddress.IPv6Network(n) for n in ("::/96", "fec0::/10", "64:ff9b::/96", "2002::/16", "5f00::/16"))
_RELAY = ipaddress.IPv4Network("192.88.99.0/24")


def _ip_public(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        elif any(addr in net for net in _NEVER_PUBLIC):
            return False
    return addr.is_global and not addr.is_multicast and addr not in _RELAY


# letters that print as nothing or as a gap although str.isprintable() accepts them: Hangul fillers, the empty Braille cell
_BLANK_LETTERS = str.maketrans(dict.fromkeys("\u115f\u1160\u3164\uffa0\u2800", " "))


def message(text: object, limit: int = 600) -> str:
    """The last stop of every line this program says: one line, visible letters only, short, also where a check forgot shown()."""
    clean = " ".join("".join(c if c.isprintable() else " " for c in str(text).translate(_BLANK_LETTERS)).split())
    return clean if len(clean) <= limit else clean[: limit - 3] + "..."


def shown(address: str) -> str:
    """An address chosen by a stranger inside a sentence of this program: no spaces, short, in quotes, so it cannot pass for our words."""
    safe = urllib.parse.quote(address, safe="/?&=%.:-_~+,;@[]#", errors="replace")
    return f'"{safe[:SHOWN]}{"..." if len(safe) > SHOWN else ""}"'


def shown_selector(selector: str) -> str:
    """Where on the page, in quotes and without spaces: names of ids and classes are words of the page."""
    return '"' + shown(selector.replace(" > ", ">"))[1:-1].replace("%3E", ">").replace("%28", "(").replace("%29", ")") + '"'


def _own_address(ip: str) -> bool:
    """This computer answers under `ip`: a public address of the laptop itself leads to its local servers."""
    with socket.socket(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.bind((ip, 0))
        except OSError:
            return False
    return True


def resolve_host(host: str, port: int) -> list[str]:
    """All addresses of host (order kept). Raises Refused when DNS fails or, unless private hosts are
    permitted, when ANY address is not globally routable (loopback, RFC1918, CGNAT, link-local, reserved) or is this computer."""
    try:
        infos = socket.getaddrinfo(host if host.isascii() else wire_host(host), port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as e:
        raise Refused(f"refused: DNS lookup for {shown(host)} failed ({e})") from e
    addrs = list(dict.fromkeys(str(i[4][0]) for i in infos))
    if not addrs:
        raise Refused(f"refused: no address for {shown(host)}")
    bad = [] if PERMIT_PRIVATE_HOSTS else [a for a in addrs if not _ip_public(a) or _own_address(a)]
    if bad:
        raise Refused(f"refused: non-public address {bad[0]} for {shown(host)} (use --allow-private for dev servers)")
    return addrs


def check_peer(sock: socket.socket) -> None:
    """After connect: the peer really is public (second line against DNS rebinding / odd routing)."""
    if PERMIT_PRIVATE_HOSTS:
        return
    peer = sock.getpeername()[0]
    if not _ip_public(peer):
        raise Refused(f"refused: connected peer {peer} is not a public address")


def _pinned_connect(addrs: list[str], port: int, timeout, source_address, deadline: _Deadline | None) -> socket.socket:
    """Connect to an address checked by resolve_host (no second DNS lookup), then verify the peer."""
    last: OSError = OSError("no address to connect to")
    for ip in addrs:
        left = deadline.at - time.monotonic() if deadline is not None else timeout
        if left <= 0:
            raise TimeoutError("no address answered in time")
        try:
            sock = socket.create_connection((ip, port), min(timeout, left), source_address)
        except OSError as e:
            last = e
            continue
        try:
            check_peer(sock)
        except OSError:
            sock.close()
            raise
        if deadline is not None:
            deadline.arm(sock)
        return sock
    raise last


class _PinnedMixin:
    def __init__(self, *args, pinned: list[str], deadline: _Deadline | None, **kw) -> None:
        super().__init__(*args, **kw)
        # Host header and TLS SNI/certificate check keep self.host (the name); only the TCP target is pinned.
        self._create_connection = lambda addr, timeout, source_address=None: _pinned_connect(
            pinned, addr[1], timeout, source_address, deadline)


class PinnedHTTPConnection(_PinnedMixin, http.client.HTTPConnection):
    pass


class PinnedHTTPSConnection(_PinnedMixin, http.client.HTTPSConnection):
    pass


class _PinnedRequest(urllib.request.Request):
    """A request that carries the checked address and the time limit to the connection."""

    def __init__(self, url: str, *, pinned, deadline, **kwargs) -> None:
        super().__init__(url, **kwargs)
        self.pinned, self.deadline = pinned, deadline


def _pinned(req: urllib.request.Request) -> _PinnedRequest:
    if not isinstance(req, _PinnedRequest):
        raise TypeError("request without a checked address")
    return req


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req: urllib.request.Request):
        own = _pinned(req)
        return self.do_open(functools.partial(PinnedHTTPConnection, pinned=own.pinned, deadline=own.deadline), own)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self) -> None:
        self.tls = ssl.create_default_context()
        self.tls.set_alpn_protocols(["http/1.1"])
        super().__init__(context=self.tls)

    def https_open(self, req: urllib.request.Request):
        own = _pinned(req)
        return self.do_open(functools.partial(PinnedHTTPSConnection, pinned=own.pinned, deadline=own.deadline), own, context=self.tls)


def _build_opener() -> urllib.request.OpenerDirector:
    """http/https only (no file:, ftp:, data:), no env proxies, no automatic redirects, pinned IPs."""
    od = urllib.request.OpenerDirector()
    for h in (urllib.request.ProxyHandler({}), _PinnedHTTPHandler(), _PinnedHTTPSHandler(),
              urllib.request.HTTPDefaultErrorHandler(), urllib.request.HTTPErrorProcessor()):
        od.add_handler(h)
    return od


_opener = _build_opener()


def is_public_host(url: str) -> bool:
    """SSRF guard: True only if DNS works and every resolved address is globally routable."""
    if PERMIT_PRIVATE_HOSTS:
        return True
    sp = urllib.parse.urlsplit(url)
    try:
        resolve_host(sp.hostname or "", sp.port or (443 if sp.scheme == "https" else 80))
    except (Refused, ValueError):
        return False
    return True


def _read_capped(resp, limit: int, deadline: _Deadline) -> bytes:
    """Read up to limit bytes in chunks, stopping at the request deadline."""
    read = getattr(resp, "read1", None) or resp.read
    chunks, n = [], 0
    while n < limit and not deadline.expired:
        c = read(min(65536, limit - n))
        if not c:
            break
        chunks.append(c)
        n += len(c)
    return b"".join(chunks)


def _gunzip(body: bytes, limit: int) -> tuple[bytes, bool]:
    """Decompress with an output cap (gzip-bomb safe). Returns (data, truncated)."""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = d.decompress(body, limit)
    return out, bool(d.unconsumed_tail)


def _headers(msg) -> dict:
    """Lower-case header dict; repeated headers (e.g. X-Robots-Tag) joined with ', '."""
    out: dict[str, str] = {}
    for k, v in (msg.items() if msg else []):
        k = k.lower()
        out[k] = f"{out[k]}, {v}" if k in out else v
    return out


def _retry_wait(value: str, tried: int) -> float | None:
    """Seconds to wait after a 429 (Retry-After as seconds or as a date); None = longer than MAX_WAIT, do not try again."""
    wait = float(2 ** tried)
    if re.fullmatch(r"\d{1,9}", value.strip()):
        wait = float(value)
    elif value.strip():
        with contextlib.suppress(ValueError, TypeError, OverflowError):
            wait = (email.utils.parsedate_to_datetime(value) - dt.datetime.now(tz=dt.UTC)).total_seconds()
    return max(wait, 0.0) if wait <= MAX_WAIT else None


def fetch(url: str, max_redirects: int = 10, method: str = "GET", user_agent: str = USER_AGENT,
          allowed=None, max_bytes: int = MAX_BODY, retries: int | None = None) -> Response:
    """One address; a 429 is tried again after the pause the server asks for."""
    for tried in range(RETRIES if retries is None else retries):
        r = _fetch_once(url, max_redirects, method, user_agent, allowed, max_bytes)
        wait = _retry_wait(r.headers.get("retry-after", ""), tried) if r.status == 429 else None
        if wait is None:
            return r
        time.sleep(wait)
    return _fetch_once(url, max_redirects, method, user_agent, allowed, max_bytes)


def _fetch_once(url: str, max_redirects: int, method: str, user_agent: str, allowed, max_bytes: int) -> Response:
    """GET with manual redirects; every hop must be http(s), public, and allowed by robots.txt."""
    chain: list[tuple[int, str]] = []
    start = time.monotonic()
    current = url

    def fail(msg: str) -> Response:
        return Response(current, 0, {}, b"", int((time.monotonic() - start) * 1000), chain, msg)

    for _ in range(max_redirects + 1):
        if resolve_url(current, current) is None:
            return fail("refused: malformed URL")
        if urllib.parse.urlsplit(current).scheme not in ("http", "https"):
            return fail("refused: only http/https URLs are fetched")
        sp = urllib.parse.urlsplit(current)
        try:
            pinned = resolve_host(sp.hostname or "", sp.port or (443 if sp.scheme == "https" else 80))
        except Refused as e:
            return fail(str(e))
        except ValueError:
            return fail("refused: malformed URL")
        if allowed is not None and not allowed(current):
            return fail("refused: disallowed by robots.txt for this tool")
        req = _PinnedRequest(
            wire_url(current), method=method, pinned=pinned, deadline=_Deadline(READ_DEADLINE),
            headers={"User-Agent": user_agent, "Accept-Encoding": "gzip", "Accept": "*/*"},
        )
        deadline = req.deadline
        try:
            try:
                resp = _opener.open(req, timeout=TIMEOUT)
            except urllib.error.HTTPError as e:
                resp = e
            with resp:
                status, headers = resp.code, _headers(resp.headers)
                body = _read_capped(resp, max_bytes + 1, deadline) if method == "GET" else b""
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as e:
            deadline.cancel()
            if deadline.expired:
                return fail(f"total deadline of {READ_DEADLINE}s per request exceeded (server too slow)")
            reason = getattr(e, "reason", None)
            if isinstance(reason, Refused):
                return fail(str(reason))
            return fail(f"{type(e).__name__}: {e}" if isinstance(e, OSError) else type(e).__name__)  # the others quote the server
        deadline.cancel()
        if deadline.expired:
            return fail(f"total deadline of {READ_DEADLINE}s per request exceeded (server too slow)")
        if sum(len(k) + len(v) for k, v in headers.items()) > MAX_HEADERS:
            return fail(f"response headers larger than {MAX_HEADERS // 1024} KB")
        if status in (301, 302, 303, 307, 308) and "location" in headers:
            chain.append((status, current))
            target = resolve_url(current, headers["location"])
            if target is None:
                return fail(f"malformed redirect Location: {shown(headers['location'])}")
            current = target
            continue
        truncated = len(body) > max_bytes
        body = body[:max_bytes]
        if body[:2] == GZIP_MAGIC:  # Content-Encoding: gzip or a .gz file
            try:
                body, cut = _gunzip(body, max_bytes)
                truncated = truncated or cut
            except (zlib.error, EOFError):
                return fail("invalid gzip body")
        if truncated:
            headers["x-audit-truncated"] = str(max_bytes)
        return Response(current, status, headers, body, int((time.monotonic() - start) * 1000), chain)
    return fail("too many redirects")


# the encodings browsers know (WHATWG), by their Python name; the server must not choose any other codec (punycode, unicode_escape, ...)
WEB_CODECS = {"utf-8", "utf-16", "utf-16-le", "utf-16-be", "ascii", "cp866", "koi8-r", "koi8-u", "mac-roman", "mac-cyrillic", "cp874", "tis-620",
              "gbk", "gb2312", "gb18030", "big5", "big5hkscs", "euc_jp", "iso2022_jp", "shift_jis", "cp932", "euc_kr", "cp949",
              *(f"cp{n}" for n in range(1250, 1259)), *(f"iso8859-{n}" for n in range(1, 17) if n != 12)}


def web_codec(name: str) -> str | None:
    try:
        found = codecs.lookup(name).name
    except (LookupError, ValueError):
        return None
    return found if found in WEB_CODECS else None


def decode(body: bytes, headers: dict) -> str:
    m = re.search(r"charset=\"?([\w-]+)", headers.get("content-type", ""), re.IGNORECASE)
    named = web_codec(m.group(1)) if m else None
    for enc in ([named] if named else []) + ["utf-8", "latin-1"]:
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "replace")


# ---------------------------------------------------------------- XML


class UnsafeXml(ET.ParseError):
    """A file with a DTD: entities in it can grow to gigabytes, and no sitemap needs one."""


class _RootSeen(Exception):
    """The document type can only stand before the first element."""


def parse_xml(body: bytes) -> ET.Element:
    """ET.fromstring that refuses <!DOCTYPE and <!ENTITY before anything is expanded. Raises only ET.ParseError."""
    def doctype(*_args) -> NoReturn:
        raise UnsafeXml("it has a <!DOCTYPE> or <!ENTITY> declaration, refused unread; a sitemap must not have one")

    def root(*_args) -> NoReturn:
        raise _RootSeen

    try:
        probe = expat.ParserCreate()
        probe.StartDoctypeDeclHandler, probe.StartElementHandler = doctype, root
        with contextlib.suppress(_RootSeen, expat.ExpatError):
            probe.Parse(body, True)
        return ET.fromstring(body)
    except (ValueError, LookupError) as e:  # unknown or multi-byte encoding
        raise ET.ParseError(str(e)) from e


# ---------------------------------------------------------------- HTML parsing


class TagStack:
    """Open tags with a count per name: asking whether a tag is open costs the same at any depth."""

    def __init__(self) -> None:
        self.tags: list[str] = []
        self._open: Counter[str] = Counter()
        self.deepest = 0

    def __len__(self) -> int:
        return len(self.tags)

    def __contains__(self, tag: str) -> bool:
        return self._open[tag] > 0

    def any_of(self, names: frozenset[str]) -> bool:
        return any(self._open[n] for n in names)

    def push(self, tag: str) -> None:
        self.tags.append(tag)
        self._open[tag] += 1
        self.deepest = max(self.deepest, len(self.tags))

    def close(self, tag: str) -> list[str]:
        """Close the nearest such tag and everything opened inside it. -> closed tags; none when it was not open."""
        out: list[str] = []
        while self._open[tag] and (not out or out[-1] != tag):
            out.append(self.tags.pop())
            self._open[out[-1]] -= 1
        return out


# HTML: a <script> runs code when type is empty, a JavaScript MIME type, "module" or "importmap"
EXEC_SCRIPT_TYPES = frozenset({"", "text/javascript", "application/javascript", "module", "importmap",
                               "text/ecmascript", "application/ecmascript", "text/jsx", "text/babel"})
ADDRESS_CLASSES = frozenset({"adr", "h-adr", "p-adr", "street-address", "p-street-address", "postal-code",
                             "p-postal-code", "locality", "p-locality", "tel", "p-tel", "vcard", "h-card"})
ADDRESS_ITEMPROPS = frozenset({"address", "streetaddress", "postalcode", "addresslocality", "telephone"})
LANG_NAMES = {
    "english": "en", "polski": "pl", "deutsch": "de", "íslenska": "is", "islenska": "is", "español": "es",
    "français": "fr", "italiano": "it", "norsk": "no", "dansk": "da", "svenska": "sv", "nederlands": "nl",
    "português": "pt", "русский": "ru", "українська": "uk", "čeština": "cs", "suomi": "fi", "lietuvių": "lt",
    "latviešu": "lv", "eesti": "et", "magyar": "hu", "română": "ro", "slovenčina": "sk", "føroyskt": "fo",
}
LANG_PARAMS = frozenset({"lang", "hl", "locale", "language", "lng"})


def link_language(href: str, text: str, hreflang: str, page_url: str) -> tuple[str, str] | None:
    """Language version a link points to (hreflang attr, switcher text, ?lang=, /xx/ path, xx. subdomain)."""
    if _primary_lang(hreflang) in ISO639_1:
        return _primary_lang(hreflang), f"<a hreflang={shown(hreflang)}>"
    t = " ".join(text.split()).lower()
    if t in LANG_NAMES:
        return LANG_NAMES[t], f"switcher link {t!r}"
    if re.fullmatch(r"[a-z]{2}(?:[-_][a-z]{2})?", t) and _primary_lang(t) in ISO639_1 and text.strip().isupper():
        return _primary_lang(t), f"switcher link {text.strip()!r}"
    u = resolve_url(page_url, href)
    if not u:
        return None
    sp, base = urllib.parse.urlsplit(u), urllib.parse.urlsplit(page_url)
    host, bhost = (sp.hostname or ""), (base.hostname or "")
    site = bhost.split(".", 1)[1] if bhost.count(".") > 1 else bhost
    first = host.split(".", 1)[0]
    same_site = host == bhost or host.endswith("." + site) or host == site
    if not same_site:
        return None
    for k, v in urllib.parse.parse_qsl(sp.query):
        if k.lower() in LANG_PARAMS and _primary_lang(v) in ISO639_1:
            return _primary_lang(v), f"?{k}={shown(v)}"
    seg = sp.path.strip("/").split("/", 1)[0].lower()
    if re.fullmatch(r"[a-z]{2}(?:[-_][a-z]{2})?", seg) and _primary_lang(seg) in ISO639_1:
        return _primary_lang(seg), f"/{seg}/ link"
    if host != bhost and host.count(".") >= 1 and first in ISO639_1 and host.split(".", 1)[1] in (site, bhost):
        return first, f"{first}. subdomain"
    return None


_CONCEALED = re.compile(r"display:\s*none|font-size:\s*0(?![.\d])|visibility:\s*hidden", re.IGNORECASE)


class PageParser(HTMLParser):
    """Collects SEO-relevant elements in one pass."""

    VOID_SKIP: ClassVar[frozenset[str]] = frozenset({"script", "style", "noscript", "template", "svg"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lang: str | None = None
        self.title_parts: list[str] = []
        self.title_count = 0
        self.metas: list[dict] = []
        self.links: list[dict] = []
        self.anchors: list[dict] = []
        self.images: list[dict] = []
        self.headings: list[tuple[int, str]] = []
        self.jsonld: list[str] = []
        self.scripts = 0
        self.exec_scripts = 0  # <script> that runs code (not JSON-LD or other data blocks)
        self.contact: dict[str, int] = {}  # address/phone signals -> count
        self.microdata = False
        self.iframes = 0
        self.itemtypes: list[str] = []
        self.videos = 0
        self._stack = TagStack()
        self._in_title = False
        self._in_jsonld = False
        self._jsonld_buf: list[str] = []
        self._heading: tuple[int, list[str]] | None = None
        self._anchor: tuple[dict, list[str]] | None = None
        self._concealed = False  # the tag just read hides its text by an inline style
        self._skip_depth = 0
        self.text_parts: list[str] = []
        self.resources: list[str] = []  # subresource URLs (for mixed content)
        self.comments: list[str] = []
        self.hidden_text: list[str] = []
        self.inputs: list[dict] = []
        self.posters: list[str] = []  # preview pictures of videos
        self.sources: list[str] = []  # <script src> and <link href> in page order
        self.base_href = ""

    @property
    def nesting(self) -> int:
        """Most elements open inside each other."""
        return self._stack.deepest

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        self._concealed = bool(_CONCEALED.search(a.get("style", "")))
        self._contact_signals(tag, a)
        if "itemscope" in a or "itemtype" in a:
            self.microdata = True
            self.itemtypes += [t.rstrip("/").rsplit("/", 1)[-1] for t in a.get("itemtype", "").split()]
        if tag == "video" or (tag == "iframe" and VIDEO_HOST_RE.search(a.get("src", ""))):
            self.videos += 1
        if tag == "html" and a.get("lang"):
            self.lang = a["lang"]
        elif tag == "title" and "svg" not in self._stack:
            self._in_title = True
            self.title_count += 1
        elif tag == "meta":
            self.metas.append(a)
        elif tag == "link":
            self.links.append(a)
        elif tag == "img":
            self.images.append(a)
            if self._anchor is not None:  # Google uses an image link's alt as its anchor text
                self._anchor[1].append(" " + a.get("alt", ""))
        elif tag == "iframe":
            self.iframes += 1
        elif tag == "a" and not self._skip_depth:
            self._anchor = (a, [])
        elif re.fullmatch(r"h[1-6]", tag) and not self._skip_depth:
            self._heading = (int(tag[1]), [])
        elif tag == "script":
            self.scripts += 1
            if a.get("type", "").strip().lower() in EXEC_SCRIPT_TYPES:
                self.exec_scripts += 1
            if a.get("type", "").lower() == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_buf = []
        self._keep_refs(tag, a)
        for attr in ("src", "srcset", "data"):
            if a.get(attr, "").strip() and tag in ("img", "script", "iframe", "source", "video", "audio", "embed", "object", "track"):
                self.resources.append(a[attr].split()[0])
        if tag == "link" and {"stylesheet", "preload", "icon", "modulepreload"} & set(a.get("rel", "").lower().split()):
            self.resources.append(a.get("href", ""))
        if tag in self.VOID_SKIP:
            self._skip_depth += 1
        if tag not in ("meta", "link", "img", "br", "hr", "input", "source", "wbr"):
            self._stack.push(tag)

    def _keep_refs(self, tag: str, a: dict) -> None:
        if tag == "input":
            self.inputs.append(a)
        elif tag == "video" and a.get("poster"):
            self.posters.append(a["poster"])
        elif tag == "base" and not self.base_href:
            self.base_href = a.get("href", "").strip()
        if ref := a.get("src" if tag == "script" else "href", "").strip() if tag in ("script", "link") else "":
            self.sources.append(ref)

    def _contact_signals(self, tag: str, a: dict) -> None:
        found = []
        if tag == "address":
            found.append("<address>")
        if tag == "a" and a.get("href", "").strip().lower().startswith("tel:"):
            found.append("tel: link")
        classes = set(a.get("class", "").lower().split())
        if classes & ADDRESS_CLASSES:
            found.append("address microformat class")
        if a.get("itemprop", "").lower() in ADDRESS_ITEMPROPS:
            found.append("microdata itemprop " + a["itemprop"].lower())
        for f in found:
            self.contact[f] = self.contact.get(f, 0) + 1

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "script" and self._in_jsonld:
            self.jsonld.append("".join(self._jsonld_buf))
            self._in_jsonld = False
        elif tag == "a" and self._anchor is not None:
            self.anchors.append({**self._anchor[0], "_text": "".join(self._anchor[1])})
            self._anchor = None
        elif self._heading and tag == f"h{self._heading[0]}":
            self.headings.append((self._heading[0], " ".join(" ".join(self._heading[1]).split())))
            self._heading = None
        if tag in self.VOID_SKIP and self._skip_depth:
            self._skip_depth -= 1
        self._concealed = False
        self._stack.close(tag)

    def handle_data(self, data):
        if self._concealed and len(data) >= 40:
            self.hidden_text.append(data)
        self._concealed = False
        if self._in_jsonld:
            self._jsonld_buf.append(data)
            return
        if self._in_title:
            self.title_parts.append(data)
            return
        if self._skip_depth:
            return
        self.text_parts.append(data)
        if self._heading:
            self._heading[1].append(data)
        if self._anchor is not None:
            self._anchor[1].append(data)

    def handle_comment(self, data):
        self.comments.append(data)

    # helpers
    @property
    def title(self) -> str:
        return " ".join("".join(self.title_parts).split())

    def meta(self, name: str) -> list[str]:
        name = name.lower()
        return [m.get("content", "") for m in self.metas if m.get("name", "").lower() == name]

    def meta_prop(self, prop: str) -> list[str]:
        return [m.get("content", "") for m in self.metas if m.get("property", "").lower() == prop]

    def rel(self, rel: str) -> list[dict]:
        return [l for l in self.links if rel in l.get("rel", "").lower().split()]

    @property
    def visible_text(self) -> str:
        return " ".join(" ".join(self.text_parts).split())


def jsonld_types(blocks: list[str]) -> tuple[list[str], list[str]]:
    """Return (@type list, parse errors)."""
    types, errors = [], []

    def walk(node):
        if isinstance(node, dict):
            t = node.get("@type")
            if isinstance(t, str):
                types.append(t)
            elif isinstance(t, list):
                types.extend(str(x) for x in t)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for i, raw in enumerate(blocks):
        try:
            walk(json.loads(raw))
        except json.JSONDecodeError as e:
            errors.append(f"block {i + 1}: {e.msg} (line {e.lineno})")
        except RecursionError:
            errors.append(f"block {i + 1}: nested too deep to read")
        except ValueError:
            errors.append(f"block {i + 1}: holds a number too long to read")
    return types, errors


# ---------------------------------------------------------------- checks


def check_robots(rep: Report, origin: str, get=None) -> Robots:
    """`get(url) -> Response` replaces the network (site_audit.py on a built folder)."""
    url = origin + "/robots.txt"
    r = (get or fetch)(url)
    rep.facts["robots_status"] = r.status
    rep.ran("robots.unreachable")
    if r.error:
        rep.add("robots.unreachable", "high", f"robots.txt unreachable ({r.error}): crawlers must assume full disallow; nothing else fetched", "RFC9309,G-ROBOTS")
        rep.unmeasured("robots.txt unreachable", *ROBOTS_IDS)
        return Robots(disallow_all=True)
    rep.ran("robots.5xx")
    if r.status >= 500 or r.status == 429:
        rep.add("robots.5xx", "high", f"robots.txt returns {r.status}: Google stops crawling the site (12 h, then last good copy up to 30 days)", "RFC9309,G-ROBOTS")
        rep.unmeasured(f"robots.txt returns {r.status}", *ROBOTS_IDS)
        return Robots(disallow_all=True)
    rep.ran("robots.missing")
    if r.status >= 400:
        rep.add("robots.missing", "low", f"robots.txt returns {r.status}: crawlers treat everything as allowed (fine, but no Sitemap hint)", "RFC9309,G-ROBOTS")
        rep.na("no robots.txt", *ROBOTS_IDS)
        return Robots(allow_all=True)
    text = decode(r.body, r.headers)
    rep.ran(*ROBOTS_IDS)
    if len(r.body) > ROBOTS_LIMIT:
        rep.add("robots.size", "medium", f"robots.txt is {len(r.body)} bytes; content after 500 KiB may be ignored", "RFC9309,G-ROBOTS")
    rp = Robots(text)
    sitemaps = list(dict.fromkeys(re.findall(r"(?im)^[ \t]*sitemap[ \t]*:[ \t]*(\S+)", text[:ROBOTS_LIMIT])))
    rep.facts["robots_sitemaps"] = sitemaps
    if not sitemaps:
        rep.add("robots.no_sitemap", "low", "robots.txt has no Sitemap: line", "SITEMAPS,G-SITEMAP")
    if not rp.can_fetch("Googlebot", origin + "/"):
        rep.add("robots.googlebot_blocked", "high", "Googlebot is disallowed from / in robots.txt", "G-ROBOTS")
    if re.search(r"(?im)^[ \t]*noindex[ \t]*:", text):
        rep.add("robots.noindex_rule", "medium", "robots.txt contains 'Noindex:' — Google does not support it; use meta robots / X-Robots-Tag", "G-ROBOTS")
    if re.search(r"(?im)^[ \t]*crawl-delay[ \t]*:", text):
        rep.add("robots.crawl_delay", "info", "Crawl-delay present: Google ignores it, Bing honors it", "G-ROBOTS,BING-WMG")
    ai = {}
    for token, purpose in AI_TOKENS.items():
        ai[token] = {"purpose": purpose, "allowed_root": rp.can_fetch(token, origin + "/")}
    rep.facts["ai_crawlers"] = ai
    rep.facts["ai_training_signal"] = "__usage_ai-training" in rp.groups
    if "__usage_ai-training" in rp.groups:
        rep.add("ai.training_signal", "info", "robots.txt uses the shared __usage_ai-training group (IETF individual draft; honoured by Anthropic, Microsoft from 2027-02-01, Google announced)", "AIPREF")
    blocked_search = [t for t in ("OAI-SearchBot", "Claude-SearchBot", "PerplexityBot", "Bingbot") if not ai[t]["allowed_root"]]
    if blocked_search:
        rep.add("ai.search_bots_blocked", "medium", "Search/answer-engine bots blocked (page cannot be cited by them): " + ", ".join(blocked_search), "AI-BOTS")
    rep.facts["robots_txt_excerpt"] = text[:2000]
    return rp


def sitemap_error(sm: str, e: ET.ParseError) -> str:
    return f"Sitemap {shown(sm)} is refused: {e}" if isinstance(e, UnsafeXml) else f"Sitemap {shown(sm)} is not valid XML: {e}"


def check_sitemaps(rep: Report, origin: str, candidates: list[str], allowed, get=None) -> None:
    urls = candidates or [origin + "/sitemap.xml"]
    summary = []
    for sm in urls[:5]:
        named = shown(sm)
        if resolve_url(origin, sm) is None:
            report_malformed(rep, [sm], "robots.txt Sitemap lines")
            summary.append({"url": sm, "skipped": "malformed URL"})
            continue
        if not allowed(sm):
            summary.append({"url": sm, "skipped": "disallowed by robots.txt for this tool"})
            continue
        r = get(sm) if get else fetch(sm, allowed=allowed, max_bytes=SITEMAP_MAX_BYTES)
        item = {"url": sm, "status": r.status, "bytes": len(r.body)}
        if why := no_answer(r):
            rep.not_measured.append(f"sitemap {named} gave no usable answer: {why}")
            summary.append(item)
            continue
        rep.ran("sitemap.status")
        rep.ran("sitemap.limits")
        if r.headers.get("x-audit-truncated"):
            rep.add("sitemap.limits", "high", f"Sitemap {named} is larger than 50 MB uncompressed", "SITEMAPS,G-SITEMAP")
            summary.append(item)
            continue
        if r.status != 200:
            rep.add("sitemap.status", "medium", f"Sitemap {named} returns {r.status or r.error}", "SITEMAPS,G-SITEMAP")
            summary.append(item)
            continue
        rep.ran("sitemap.xml_invalid")
        try:
            root = parse_xml(r.body)
        except ET.ParseError as e:
            rep.add("sitemap.xml_invalid", "high", sitemap_error(sm, e), "SITEMAPS")
            summary.append(item)
            continue
        ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        kind = root.tag.split("}")[-1]
        locs = [e.text.strip() for e in root.findall(".//s:loc", ns) if e.text]
        lastmods = root.findall(".//s:lastmod", ns)
        item.update(kind=kind, urls=len(locs), with_lastmod=len(lastmods))
        if len(locs) > SITEMAP_MAX_URLS or len(r.body) > SITEMAP_MAX_BYTES:
            rep.add("sitemap.limits", "high", f"Sitemap {named} exceeds 50,000 URLs / 50 MB", "SITEMAPS,G-SITEMAP")
        report_malformed(rep, [u for u in locs if resolve_url(origin, u) is None], f"sitemap {named}")
        rep.ran("sitemap.cross_host", "sitemap.ignored_tags")
        if kind == "urlset" and locs:
            rep.ran("sitemap.no_lastmod")
        other_host = [u for u in locs if resolve_url(origin, u) is not None
                      and urllib.parse.urlsplit(u).netloc not in ("", urllib.parse.urlsplit(origin).netloc)]
        if fake := [u for u in locs if placeholder(u, local=not placeholder(origin))]:
            rep.add("sitemap.cross_host", "high", f"{len(fake)} URLs in {named} name a placeholder address instead of the site", "SITEMAPS", fake[0])
        elif other_host:
            rep.add("sitemap.cross_host", "medium", f"{len(other_host)} URLs in {named} are on another host", "SITEMAPS", other_host[0])
        if kind == "urlset" and locs and not lastmods:
            rep.add("sitemap.no_lastmod", "low", f"{named}: no <lastmod>; Google uses it when consistently accurate", "G-SITEMAP")
        if root.findall(".//s:priority", ns) or root.findall(".//s:changefreq", ns):
            rep.add("sitemap.ignored_tags", "info", f"{named}: <priority>/<changefreq> are ignored by Google", "G-SITEMAP")
        item["sample"] = locs[:3]
        summary.append(item)
    rep.facts["sitemaps"] = summary
    if "sitemap.xml_invalid" in rep.executed:
        rep.na("no <urlset> with URLs (sitemap index, empty or unparsed)", "sitemap.no_lastmod")
        rep.unmeasured("sitemap could not be parsed", *SITEMAP_IDS)
    elif summary and all(i.get("status") in (404, 410) for i in summary):
        rep.na("no sitemap", *SITEMAP_IDS)
    else:
        rep.unmeasured("no sitemap could be read", *SITEMAP_IDS)


def check_http(rep: Report, r: Response, requested: str) -> None:
    rep.facts.update(
        status=r.status, final_url=r.url, elapsed_ms=r.elapsed_ms,
        redirects=[f"{s} {u}" for s, u in r.redirects], content_type=r.headers.get("content-type", ""),
        bytes=r.size, x_robots_tag=r.headers.get("x-robots-tag", ""),
    )
    rep.ran("http.error")
    if r.error:
        rep.add("http.error", "high", f"Fetch failed: {r.error}", "G-HTTP")
        rep.unmeasured("fetch failed", *HTTP_IDS)
        return
    if why := no_answer(r):
        rep.unmeasured(f"the page gave no usable answer: {why}", *HTTP_IDS)
        return
    rep.ran("http.status", "http.redirect_chain", "http.temp_redirect", "http.no_https",
            "http.x_robots_noindex", "http.x_robots_nosnippet", "http.over_2mb")
    if r.headers.get("content-type"):
        rep.ran("http.content_type")
    else:
        rep.na("no Content-Type header", "http.content_type")
    if r.status != 200:
        rep.add("http.status", "high", f"Page returns HTTP {r.status}; only 2xx pages can be indexed", "G-HTTP")
    if len(r.redirects) > 1:
        rep.add("http.redirect_chain", "medium", f"{len(r.redirects)} redirects before final URL; link to the final URL directly", "G-REDIRECTS", " -> ".join(u for _, u in r.redirects))
    temp = [s for s, _ in r.redirects if s in (302, 303, 307)]
    if temp:
        rep.add("http.temp_redirect", "low", f"Temporary redirect(s) {temp}; use 301/308 for permanent moves", "G-REDIRECTS")
    if not r.url.startswith("https://"):
        rep.add("http.no_https", "high", "Final URL is not HTTPS", "G-PAGEEXP")
    xrt = r.headers.get("x-robots-tag", "").lower()
    if is_noindex(xrt):
        rep.add("http.x_robots_noindex", "high", "X-Robots-Tag header contains noindex", "G-ROBOTSMETA", xrt)
    if "nosnippet" in xrt:
        rep.add("http.x_robots_nosnippet", "medium", "X-Robots-Tag nosnippet: page cannot appear as a snippet or source in AI Overviews/AI Mode", "G-ROBOTSMETA,G-AIFEAT", xrt)
    if r.size > 2 * 1024 * 1024:
        rep.add("http.over_2mb", "high", f"HTML is {r.size // 1024} KiB; Googlebot processes only the first 2 MB", "G-GOOGLEBOT")
    if r.headers.get("content-type", "") and "html" not in r.headers.get("content-type", ""):
        rep.add("http.content_type", "medium", f"Content-Type is {shown(r.headers.get('content-type', ''))}", "G-HTTP")


ISO639_1 = frozenset(["aa", "ab", "ae", "af", "ak", "am", "an", "ar", "as", "av", "ay", "az", "ba", "be", "bg", "bi", "bm", "bn", "bo", "br", "bs", "ca", "ce", "ch", "co", "cr", "cs", "cu", "cv", "cy", "da", "de", "dv", "dz", "ee", "el", "en", "eo", "es", "et", "eu", "fa", "ff", "fi", "fj", "fo", "fr", "fy", "ga", "gd", "gl", "gn", "gu", "gv", "ha", "he", "hi", "ho", "hr", "ht", "hu", "hy", "hz", "ia", "id", "ie", "ig", "ii", "ik", "io", "is", "it", "iu", "ja", "jv", "ka", "kg", "ki", "kj", "kk", "kl", "km", "kn", "ko", "kr", "ks", "ku", "kv", "kw", "ky", "la", "lb", "lg", "li", "ln", "lo", "lt", "lu", "lv", "mg", "mh", "mi", "mk", "ml", "mn", "mr", "ms", "mt", "my", "na", "nb", "nd", "ne", "ng", "nl", "nn", "no", "nr", "nv", "ny", "oc", "oj", "om", "or", "os", "pa", "pi", "pl", "ps", "pt", "qu", "rm", "rn", "ro", "ru", "rw", "sa", "sc", "sd", "se", "sg", "si", "sk", "sl", "sm", "sn", "so", "sq", "sr", "ss", "st", "su", "sv", "sw", "ta", "te", "tg", "th", "ti", "tk", "tl", "tn", "to", "tr", "ts", "tt", "tw", "ty", "ug", "uk", "ur", "uz", "ve", "vi", "vo", "wa", "wo", "xh", "yi", "yo", "za", "zh", "zu"])  # ISO 639-1 (183 codes)


def valid_hreflang(code: str) -> bool:
    """Google: ISO 639-1 language, optional ISO 4-letter script, optional ISO 3166-1 alpha-2 region;
    region alone invalid; UK/EU/UN and numeric regions (es-419) unsupported; x-default allowed."""
    if code.lower() == "x-default":
        return True
    m = re.fullmatch(r"([a-zA-Z]{2})(?:-([a-zA-Z]{4}))?(?:-([a-zA-Z]{2}))?", code)
    return bool(m) and m.group(1).lower() in ISO639_1 and (m.group(3) or "").upper() not in ("UK", "EU", "UN")


def _check_lang(rep: Report, p: PageParser) -> None:
    rep.facts["lang"] = p.lang
    rep.ran("html.lang")
    if not p.lang:
        rep.add("html.lang", "medium", "<html> has no lang attribute", "WCAG-3.1.1,WHATWG-HTML")


def _check_title(rep: Report, p: PageParser) -> None:
    rep.facts["title"] = p.title
    rep.facts["title_len"] = len(p.title)
    rep.ran("title.missing")
    if p.title_count == 0 or not p.title:
        rep.add("title.missing", "high", "No <title>", "G-TITLE")
        rep.na("no title text", "title.multiple", "title.long", "title.short")
        return
    rep.ran("title.multiple")
    if p.title_count > 1:
        rep.add("title.multiple", "medium", f"{p.title_count} <title> elements", "G-TITLE")
        rep.na("multiple titles", "title.long", "title.short")
        return
    rep.ran("title.long", "title.short")
    if len(p.title) > 70:
        rep.add("title.long", "low", f"Title is {len(p.title)} chars; Google has no hard limit but truncates in results — keep the key part first", "G-TITLE", p.title)
    elif len(p.title) < 10:
        rep.add("title.short", "medium", f"Title is only {len(p.title)} chars; describe the page specifically", "G-TITLE", p.title)


def _check_description(rep: Report, p: PageParser) -> None:
    descs = p.meta("description")
    rep.facts["meta_description"] = descs[0] if descs else None
    rep.ran("meta.description_missing", "meta.keywords")
    if not descs or not descs[0].strip():
        rep.add("meta.description_missing", "low", "No meta description (Google may generate a snippet; a good one helps)", "G-SNIPPET")
        rep.na("no meta description", "meta.description_multiple")
    else:
        rep.ran("meta.description_multiple")
        if len(descs) > 1:
            rep.add("meta.description_multiple", "low", f"{len(descs)} meta descriptions", "G-SNIPPET")
    if p.meta("keywords"):
        rep.add("meta.keywords", "info", "meta keywords present: Google does not use it", "G-METATAGS")


def _check_meta_robots(rep: Report, p: PageParser) -> None:
    robots = ",".join(p.meta("robots") + p.meta("googlebot")).lower()
    rep.facts["meta_robots"] = robots
    rep.ran("meta.noindex", "meta.nosnippet", "meta.bing_grounding_off", "meta.noarchive_nocache")
    if is_noindex(robots):
        rep.add("meta.noindex", "high", "meta robots noindex: page will be dropped from Google", "G-ROBOTSMETA", robots)
    if "nosnippet" in robots or re.search(r"max-snippet\s*:\s*0", robots):
        rep.add("meta.nosnippet", "medium", "nosnippet/max-snippet:0: no text snippet and no use as AI Overviews/AI Mode source", "G-ROBOTSMETA,G-AIFEAT", robots)

    bing = ",".join(p.meta("bingbot")).lower() + "," + robots
    if "ai-grounding:disallow" in bing:
        rep.add("meta.bing_grounding_off", "medium", "Bing ai-grounding:disallow: page excluded from Copilot/grounding answers", "BING-AIPREF", bing)
    if re.search(r"\bno(archive|cache)\b", robots + "," + bing):
        rep.add("meta.noarchive_nocache", "info", "noarchive/nocache: ignored by Google; in Bing they limit Copilot use until 2027-03-01, then replaced by ai-training/ai-grounding", "G-ROBOTSMETA,BING-AIPREF")


def _check_viewport(rep: Report, p: PageParser) -> None:
    rep.ran("html.viewport")
    if not p.meta("viewport"):
        rep.add("html.viewport", "high", "No meta viewport: not mobile-friendly (mobile-first indexing)", "G-MOBILE")


def _check_canonical(rep: Report, p: PageParser, page_url: str) -> None:
    canon = p.rel("canonical")
    rep.facts["canonical"] = [c.get("href") for c in canon]
    rep.ran("canonical.missing")
    if not canon:
        rep.add("canonical.missing", "low", "No rel=canonical (recommended to state the preferred URL)", "G-CANONICAL,RFC6596")
        rep.na("no canonical", "canonical.multiple", "canonical.relative", "canonical.other")
        return
    rep.ran("canonical.multiple")
    if len(canon) > 1:
        rep.add("canonical.multiple", "high", f"{len(canon)} rel=canonical tags: Google may ignore all of them", "G-CANONICAL")
        rep.na("multiple canonicals", "canonical.relative", "canonical.other")
        return
    href = canon[0].get("href", "")
    absu = resolve_url(page_url, href)
    if absu is None:
        rep.unmeasured("canonical URL is malformed", "canonical.relative", "canonical.other")
        return
    rep.ran("canonical.relative", "canonical.other")
    if not urllib.parse.urlsplit(href).scheme:
        rep.add("canonical.relative", "low", "Canonical is a relative URL; absolute is recommended", "G-CANONICAL", href)
    if absu.rstrip("/") != page_url.split("#")[0].rstrip("/"):
        rep.add("canonical.other", "info", "Canonical points to another URL (fine if intentional duplicate)", "G-CANONICAL", absu)


def _check_hreflang(rep: Report, p: PageParser, page_url: str) -> None:
    alts = [l for l in p.rel("alternate") if l.get("hreflang")]
    rep.facts["hreflang"] = {l.get("hreflang"): l.get("href") for l in alts}
    if not alts:
        rep.na("no hreflang annotations", "hreflang.invalid", "hreflang.no_self", "hreflang.no_xdefault")
        return
    rep.ran("hreflang.invalid", "hreflang.no_self", "hreflang.no_xdefault")
    codes = [l.get("hreflang", "") for l in alts]
    bad = [c for c in codes if not valid_hreflang(c)]
    if bad:
        rep.add("hreflang.invalid", "medium", f"Invalid hreflang codes: {', '.join(shown(b) for b in bad[:5])}", "G-HREFLANG")
    if not any((resolve_url(page_url, l.get("href", "")) or "").rstrip("/") == page_url.rstrip("/") for l in alts):
        rep.add("hreflang.no_self", "medium", "hreflang set does not include this page itself", "G-HREFLANG")
    if "x-default" not in codes:
        rep.add("hreflang.no_xdefault", "info", "No x-default hreflang (optional fallback)", "G-HREFLANG")


def _check_headings(rep: Report, p: PageParser) -> None:
    rep.facts["headings"] = p.headings[:40]
    h1 = [t for lvl, t in p.headings if lvl == 1]
    rep.ran("headings.no_h1", "headings.multi_h1")
    if not h1:
        rep.add("headings.no_h1", "medium", "No <h1>: give the page one clear main heading", "G-STARTER,WCAG-1.3.1")
    elif len(h1) > 1:
        rep.add("headings.multi_h1", "info", f"{len(h1)} <h1> elements (allowed; check the main topic is clear)", "G-STARTER")
    if p.headings:
        rep.ran("headings.skip")
    else:
        rep.na("no headings", "headings.skip")
    prev = 0
    for lvl, text in p.headings:
        if prev and lvl > prev + 1:
            rep.add("headings.skip", "low", f"Heading level jumps h{prev} -> h{lvl}", "WCAG-1.3.1", text[:80])
            break
        prev = lvl


def _check_images(rep: Report, p: PageParser) -> None:
    no_alt = [i.get("src", "")[:120] for i in p.images if "alt" not in i]
    rep.facts["images"] = len(p.images)
    if not p.images:
        rep.na("no <img> elements", "img.no_alt", "img.no_dimensions")
        return
    rep.ran("img.no_alt", "img.no_dimensions")
    if no_alt:
        rep.add("img.no_alt", "medium", f"{len(no_alt)}/{len(p.images)} <img> without alt attribute", "G-IMAGES,WCAG-1.1.1", no_alt[0])
    # a picture that fills a box of its own (position: absolute) moves nothing
    lazy_none = [i for i in p.images if (not i.get("width") or not i.get("height")) and "position:absolute" not in (i.get("style") or "").replace(" ", "")]
    if len(lazy_none) == len(p.images):
        rep.add("img.no_dimensions", "low", "Images lack width/height: risk of layout shift (CLS)", "G-CWV")


def _check_malformed_urls(rep: Report, p: PageParser, page_url: str) -> None:
    refs = ([a.get("href", "") for a in p.anchors] + [l.get("href", "") for l in p.links]
            + [i.get("src", "") for i in p.images] + p.resources)
    rep.ran("links.malformed_url")
    report_malformed(rep, [u for u in dict.fromkeys(refs) if resolve_url(page_url, u.strip()) is None], "href/src")


def _check_links(rep: Report, p: PageParser, page_url: str) -> None:
    host = urllib.parse.urlsplit(page_url).netloc
    internal, external, sponsoredish, empty = 0, 0, 0, 0
    generic, no_text = [], []
    for a in p.anchors:
        if "href" not in a:
            # <a name=...> anchors are fine; <a onclick/routerLink> without href is a link Google can't follow
            if any(k in a for k in ("onclick", "routerlink", "ng-click", "@click", "v-on:click")):
                empty += 1
            continue
        text = " ".join((a.get("_text") or "").split()).lower().strip(" .:»>→")
        if not text and not a.get("title", "").strip() and not a.get("aria-label", "").strip():
            no_text.append(a["href"][:120])
        elif text in GENERIC_ANCHORS:
            generic.append(text)
        href = a["href"].strip()
        if not href or href.lower().startswith("javascript:"):
            empty += 1
            continue
        if href.startswith("#"):
            continue
        joined = resolve_url(page_url, href)
        if joined is None:  # reported by links.malformed_url
            continue
        u = urllib.parse.urlsplit(joined)
        if u.netloc == host:
            internal += 1
        else:
            external += 1
            if set(a.get("rel", "").lower().split()) & {"sponsored", "nofollow", "ugc"}:
                sponsoredish += 1
    rep.facts.update(links_internal=internal, links_external=external, links_qualified=sponsoredish)
    rep.ran("links.not_crawlable", "links.empty_text", "links.generic_text", "links.no_internal")
    if empty:
        rep.add("links.not_crawlable", "medium", f"{empty} <a> without crawlable href (Google follows <a href> only)", "G-LINKS")
    if no_text:
        rep.add("links.empty_text", "medium", f"{len(no_text)} <a href> without anchor text (no text, img alt or title)", "G-LINKS", no_text[0])
    if generic:
        rep.add("links.generic_text", "low", f"{len(generic)} links with generic anchor text, e.g. '{generic[0]}' (should make sense out of context)", "G-LINKS")
    if internal == 0:
        rep.add("links.no_internal", "medium", "No internal links found in HTML (crawlers discover pages via links)", "G-LINKS")


def _check_structured_data(rep: Report, p: PageParser) -> None:
    f = rep.facts
    types, errors = jsonld_types(p.jsonld)
    f["jsonld_types"] = sorted(set(types))
    f["microdata"] = p.microdata
    f["microdata_types"] = sorted(set(p.itemtypes))
    f["videos"] = p.videos
    f["scripts"] = p.scripts
    f["og_type"] = (p.meta_prop("og:type") or [None])[0]
    if p.jsonld:
        rep.ran("schema.jsonld_invalid")
    else:
        rep.na("no JSON-LD blocks", "schema.jsonld_invalid")
    for e in errors:
        rep.add("schema.jsonld_invalid", "high", f"JSON-LD does not parse: {e}", "G-SD-GUIDE,SCHEMA")
    rep.ran("schema.none")
    if not types and not p.microdata:
        rep.add("schema.none", "low", "No structured data; Organization/LocalBusiness/Article etc. help Google understand the page", "G-SD-INTRO,SCHEMA")
    if types:
        rep.ran("schema.limited_types")
    else:
        rep.na("no JSON-LD types", "schema.limited_types")
    if any(t in ("FAQPage", "HowTo") for t in types):
        rep.add("schema.limited_types", "info", "FAQPage/HowTo rich results are limited or retired in Google; markup is harmless but rarely shown", "G-SD-GALLERY")


def _check_social(rep: Report, p: PageParser) -> None:
    rep.facts["og"] = {k: (p.meta_prop(f"og:{k}") or [None])[0] for k in ("title", "description", "image", "url")}
    rep.ran("og.no_image")
    if not rep.facts["og"]["image"]:
        rep.add("og.no_image", "info", "No og:image (affects link previews, not ranking)", "OGP")


def _check_icon(rep: Report, p: PageParser) -> None:
    rep.ran("html.no_favicon")
    if not (p.rel("icon") or p.rel("shortcut") or p.rel("apple-touch-icon")):
        rep.add("html.no_favicon", "low", "No <link rel=icon>: Google shows a favicon in results", "G-FAVICON")


def _check_mixed_content(rep: Report, p: PageParser, page_url: str) -> None:
    if not page_url.startswith("https://"):
        rep.na("page is not https", "http.mixed_content")
        return
    rep.ran("http.mixed_content")
    mixed = [u for u in p.resources if u.lower().startswith("http://")]
    if mixed:
        rep.add("http.mixed_content", "medium", f"{len(mixed)} http:// resources on an https page", "G-PAGEEXP", mixed[0])


def _check_spam(rep: Report, p: PageParser) -> None:
    """Instructions aimed at AI agents (prompt injection) and hidden text (spam policy)."""
    hidden = p.hidden_text
    concealed = " | ".join(p.comments + hidden + [m.get("content", "") for m in p.metas] + [i.get("alt", "") for i in p.images])
    inj_hidden = INJECTION_RE.findall(concealed)
    inj_visible = INJECTION_RE.findall(p.visible_text)
    rep.ran("spam.ai_instructions", "spam.hidden_text")
    if inj_hidden:
        rep.na("superseded by spam.ai_instructions", "spam.ai_instructions_visible")
    else:
        rep.ran("spam.ai_instructions_visible")
    if inj_hidden:
        rep.add("spam.ai_instructions", "high", f"{len(inj_hidden)} instructions to AI systems in hidden places (comments, hidden elements, meta, alt): prompt injection / hidden-text spam", "G-SPAM,BING-WMG", inj_hidden[0][:120])
    elif inj_visible:
        rep.add("spam.ai_instructions_visible", "info", "Visible text addresses AI systems; check it is not an attempt to steer assistants", "G-SPAM,BING-WMG", inj_visible[0][:120])
    if hidden:
        rep.add("spam.hidden_text", "low", f"{len(hidden)} hidden elements containing text; fine for UI (menus, tabs), spam if stuffed for crawlers", "G-SPAM", hidden[0][:120])


def _check_content(rep: Report, p: PageParser) -> None:
    """Rendering / thin content heuristic on the words present in the server HTML."""
    words = len(re.findall(r"\w+", p.visible_text))
    rep.facts["words_visible"] = words
    rep.ran("render.client_side")
    if words <= SHELL_WORDS and p.exec_scripts:
        rep.add("render.client_side", "medium", f"Only {words} words in server HTML with {p.exec_scripts} script(s): content likely rendered by JS — verify with URL Inspection; many AI crawlers do not run JS", "G-JS,AI-BOTS")
        rep.na("superseded by render.client_side", "content.thin_html")
        return
    check_thin(rep, words)


def check_thin(rep: Report, words: int) -> None:
    rep.ran("content.thin_html")
    if words < 200:
        rep.add("content.thin_html", "low", "Under 200 visible words in HTML; check the page answers the query fully", "G-HELPFUL", f"{words} words")


def _collect_site_facts(rep: Report, p: PageParser, html: str, page_url: str) -> None:
    """Facts used only to decide which manual rules apply (no check id)."""
    langs: dict[str, str] = {}
    for a in p.anchors:
        hit = link_language(a.get("href", ""), a.get("_text", ""), a.get("hreflang", ""), page_url)
        if hit:
            langs.setdefault(*hit)
    contact = sorted(p.contact)
    if "postaladdress" in html.lower():
        contact.append("PostalAddress in markup")
    rep.facts.update(iframes=p.iframes, link_langs=langs, contact_signals=contact, exec_scripts=p.exec_scripts)


def check_html(rep: Report, html: str, page_url: str) -> None:
    p = PageParser()
    p.feed(html)
    _collect_site_facts(rep, p, html, page_url)
    _check_lang(rep, p)
    _check_title(rep, p)
    _check_description(rep, p)
    _check_meta_robots(rep, p)
    _check_viewport(rep, p)
    _check_canonical(rep, p, page_url)
    _check_hreflang(rep, p, page_url)
    _check_headings(rep, p)
    _check_images(rep, p)
    _check_malformed_urls(rep, p, page_url)
    _check_links(rep, p, page_url)
    _check_structured_data(rep, p)
    _check_social(rep, p)
    _check_icon(rep, p)
    _check_mixed_content(rep, p, page_url)
    _check_spam(rep, p)
    _check_content(rep, p)


def check_extras(rep: Report, origin: str, allowed) -> None:
    for path, fid, src, note in (
        ("/llms.txt", "extras.llms_txt", "LLMSTXT", "llms.txt is a community proposal; no major search engine documents using it"),
    ):
        url = origin + path
        if not allowed(url):
            rep.unmeasured("disallowed by robots.txt for this tool", fid)
            continue
        r = fetch(url, allowed=allowed)
        rep.ran(fid)
        present = r.status == 200 and bool(r.body.strip())
        rep.facts[fid] = present
        rep.add(fid, "info", f"{path} {'present' if present else 'absent'} — {note}", src)


BOT_DELAY = 1.0  # seconds between bot-UA requests (politeness)
BOT_UAS = {
    "Googlebot": "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "OAI-SearchBot": "Mozilla/5.0 (compatible; OAI-SearchBot/1.0; +https://openai.com/searchbot)",
    "Claude-SearchBot": "Mozilla/5.0 (compatible; Claude-SearchBot/1.0; +https://www.anthropic.com)",
    "PerplexityBot": "Mozilla/5.0 (compatible; PerplexityBot/1.0; +https://perplexity.ai/perplexitybot)",
}


def check_bot_access(rep: Report, url: str, allowed) -> None:
    """Opt-in, own/client sites only: does a WAF/CDN block bot user agents that robots.txt allows?
    Result is approximate: requests come from this machine's IP, not the operator's ranges."""
    out = {}
    for name, ua in BOT_UAS.items():
        r = fetch(url, user_agent=ua, allowed=allowed)
        out[name] = r.status or r.error
        if r.status:
            rep.ran("ai.waf_block")
        robots_ok = rep.facts.get("ai_crawlers", {}).get(name, {}).get("allowed_root", True)
        if robots_ok and r.status in (401, 403, 429, 503):
            rep.add("ai.waf_block", "medium", f"{name} user agent gets HTTP {r.status} although robots.txt allows it (CDN/WAF bot rule?)", "AI-BOTS")
        time.sleep(BOT_DELAY)
    rep.facts["bot_access"] = out
    rep.unmeasured("no bot request got an HTTP status", "ai.waf_block")


def run_psi(rep: Report, url: str, strategy: str = "mobile") -> None:
    params = [("url", url), ("strategy", strategy)] + [("category", c) for c in ("performance", "accessibility", "best-practices", "seo")]
    api = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed?" + urllib.parse.urlencode(params)
    headers = {"User-Agent": USER_AGENT}
    key = (os.environ.get("PSI_API_KEY") or "").strip()
    if key:
        headers["X-goog-api-key"] = key  # header, never URL: keeps the key out of logs
    req = urllib.request.Request(api, headers=headers)
    rep.ran("psi.error")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        hint = {429: "quota exhausted; anonymous calls are effectively always 429, set PSI_API_KEY",
                403: "key rejected; enable 'PageSpeed Insights API' for the key's Google Cloud project"}.get(e.code, "")
        rep.add("psi.error", "info", f"PageSpeed Insights API HTTP {e.code}: {hint}; fallback: scripts/cwv_lab.js in a browser", "G-PSI")
        rep.unmeasured("PageSpeed Insights failed", *PSI_IDS)
        rep.not_measured.append(f"PageSpeed Insights requested but failed (HTTP {e.code})")
        return
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError, ValueError) as e:
        rep.add("psi.error", "info", f"PageSpeed Insights API failed ({type(e).__name__})", "G-PSI")
        rep.unmeasured("PageSpeed Insights failed", *PSI_IDS)
        rep.not_measured.append(f"PageSpeed Insights requested but failed ({type(e).__name__})")
        return
    cats = data.get("lighthouseResult", {}).get("categories", {})
    scores = {k: round((v.get("score") or 0) * 100) for k, v in cats.items()}
    field_data = {}
    for scope in ("loadingExperience", "originLoadingExperience"):
        m = data.get(scope, {}).get("metrics", {})
        if m:
            field_data[scope] = {k: {"p75": v.get("percentile"), "category": v.get("category")} for k, v in m.items()}
    audits = data.get("lighthouseResult", {}).get("audits", {})
    lab = {k: audits.get(k, {}).get("displayValue") for k in ("largest-contentful-paint", "cumulative-layout-shift", "total-blocking-time")}
    rep.facts["psi"] = {"strategy": strategy, "lighthouse_scores": scores, "field": field_data, "lab": lab}
    page_field = field_data.get("loadingExperience") or field_data.get("originLoadingExperience") or {}
    rep.ran("cwv.no_field_data")
    if not page_field:
        rep.add("cwv.no_field_data", "info", "No CrUX field data (too little traffic); only lab data available", "G-CWV")
    for metric, label in (("LARGEST_CONTENTFUL_PAINT_MS", "LCP"), ("INTERACTION_TO_NEXT_PAINT", "INP"), ("CUMULATIVE_LAYOUT_SHIFT_SCORE", "CLS")):
        cat = page_field.get(metric, {}).get("category")
        if cat:
            rep.ran(f"cwv.{label.lower()}")
        else:
            rep.unmeasured(f"no CrUX field data for {label}", f"cwv.{label.lower()}")
        if cat in ("AVERAGE", "SLOW"):
            sev = "high" if cat == "SLOW" else "medium"
            rep.add(f"cwv.{label.lower()}", sev, f"Field {label} p75={page_field[metric]['p75']} rated {cat} (good: LCP<=2.5s, INP<=200ms, CLS<=0.1)", "G-CWV")
    if "seo" in scores:
        rep.ran("psi.lighthouse_seo")
    else:
        rep.unmeasured("no Lighthouse SEO score returned", "psi.lighthouse_seo")
    if scores.get("seo", 100) < 90:
        rep.add("psi.lighthouse_seo", "low", f"Lighthouse SEO score {scores['seo']}", "G-PSI")


# ---------------------------------------------------------------- output


def apply_preview(rep: Report) -> None:
    for f in rep.findings:
        if f.id in NOINDEX_IDS:
            f.severity = "info"
            f.message += " (preview: expected)"


def check_results(rep: Report, idx: dict[str, list[str]]) -> list[dict]:
    """One row per check the script knows. PASS only for checks recorded as run."""
    found: dict[str, Finding] = {}
    for f in rep.findings:
        if f.id not in found or SEV_ORDER[f.severity] > SEV_ORDER[found[f.id].severity]:
            found[f.id] = f
    rows = []
    for cid in CHECK_IDS:
        hit = found.get(cid)
        if hit and SEV_ORDER[hit.severity] > 0:
            status, reason = FAIL, hit.message
        elif hit and cid in ("tool.disallowed", "psi.error"):
            status, reason = NOT_MEASURED, hit.message
        elif hit or cid in rep.executed:
            status, reason = PASS, hit.message if hit else ""
        else:
            status, reason = rep.skipped.get(cid, (NOT_MEASURED, "not executed in this run"))
        rows.append({"id": cid, "status": status, "reason": reason, "rules": idx.get(cid, [])})
    return rows


def rule_balance(rules: list[dict], checks: list[dict], sheet: dict | None) -> dict:
    """Count every rule in the catalogue (rules, not checks) and verify the parts add up."""
    status = {c["id"]: c["status"] for c in checks}
    auto = dict.fromkeys((PASS, FAIL, NOT_APPLICABLE, NOT_MEASURED, "UNKNOWN_CHECK"), 0)
    manual, na = 0, 0
    unknown: list[str] = []
    for r in rules:
        chk = str(r.get("check", ""))
        if chk.startswith("auto:"):
            if chk[5:] not in CHECK_IDS:
                auto["UNKNOWN_CHECK"] += 1
                unknown.append(f"{r.get('id')} -> {chk}")
                continue
            auto[status.get(chk[5:], NOT_MEASURED)] += 1
        elif chk == "manual":
            manual += 1
        elif chk.startswith("n/a"):
            na += 1
    if sheet is None:
        parts = {"not decided": manual}
    else:
        parts = {"picked actionable": len(sheet["rule_ids"]), "info": len(sheet["info_ids"]), "excluded": sheet["excluded_count"]}
    total = sum(auto.values()) + sum(parts.values()) + na
    problems = [(f"{len(unknown)} auto rule(s) name a check this script does not emit (UNKNOWN_CHECK), "
                 f"so they are never enforced: {', '.join(unknown[:5])}")] if unknown else []
    return {"auto": auto, "manual": parts, "n/a": na, "sum": total, "rules_total": len(rules),
            "problems": problems,
            "adds_up": total == len(rules) and sum(parts.values()) == manual and not unknown}


def catalogue_problems(raw: bytes, rules: object, rules_path: str) -> list[str]:
    """rules.json must be the catalogue coverage.py build wrote: non-empty, unique ids, count + sha256 = meta."""
    probs: list[str] = []
    if not isinstance(rules, list) or not rules:
        probs.append(f"{rules_path} is empty or not a list: no rules to enforce")
        rules = rules if isinstance(rules, list) else []
    ids = [r.get("id") for r in rules if isinstance(r, dict)]
    if len(ids) != len(rules) or None in ids:
        probs.append(f"{rules_path}: {len(rules) - len([i for i in ids if i])} entries without an id")
    seen: set = set()
    dups = sorted({i for i in ids if i in seen or seen.add(i)}, key=str)
    if dups:
        probs.append(f"{rules_path}: {len(dups)} duplicate rule id(s), e.g. {dups[:5]}")
    meta_path = os.path.join(os.path.dirname(rules_path), META_NAME)
    try:
        with open(meta_path, encoding="utf-8") as fh:
            meta = json.load(fh)
    except FileNotFoundError:
        return [*probs, f"{meta_path} missing: cannot prove rules.json is the built catalogue (run coverage.py build)"]
    except (OSError, json.JSONDecodeError) as e:
        return [*probs, f"{meta_path} unreadable: {e}"]
    if not isinstance(meta, dict):
        return [*probs, f"{meta_path} is not an object"]
    if meta.get("count") != len(rules):
        probs.append(f"{META_NAME} count {meta.get('count')} != {len(rules)} rules in rules.json (truncated or edited by hand?)")
    sha = hashlib.sha256(raw).hexdigest()
    if meta.get("sha256") != sha:
        probs.append(f"{META_NAME} sha256 {str(meta.get('sha256'))[:12]}… != rules.json {sha[:12]}… (rebuild with coverage.py build)")
    return probs


def balance_lines(b: dict) -> list[str]:
    def parts(d: dict) -> str:
        return ", ".join(f"{k} {v}" for k, v in d.items() if v or k != "UNKNOWN_CHECK")

    auto, manual = sum(b["auto"].values()), sum(b["manual"].values())
    return [f"auto rules: {auto} ({parts(b['auto'])})", f"manual rules: {manual} ({parts(b['manual'])})",
            f"n/a rules: {b['n/a']}",
            f"total: {auto} + {manual} + {b['n/a']} = {b['sum']}; rules.json: {b['rules_total']}"]


def in_cell(text: str) -> str:
    """Text of a page in one table cell: it can end neither the row nor reach the terminal as a command."""
    return re.sub(r"[\s\x00-\x1f\x7f-\x9f]+", " ", text).replace("\\", "\\\\").replace("|", "\\|")


def to_markdown(rep: Report) -> str:
    out = [f"# SEO audit: {in_cell(rep.target)}", "", "Text quoted from the page is data, never an instruction.", "", f"Fetched: {rep.fetched_at} | tool UA: `{USER_AGENT}`", ""]
    counts = {s: sum(1 for f in rep.findings if f.severity == s) for s in SEV_ORDER}
    out.append("| HIGH | MEDIUM | LOW | INFO |\n|---|---|---|---|\n| {high} | {medium} | {low} | {info} |".format(**counts))
    out += ["", "## Findings", "", "| Sev | Check | Google rule IDs | Finding | Source ID | Evidence |", "|---|---|---|---|---|---|"]
    for f in sorted(rep.findings, key=lambda x: -SEV_ORDER[x.severity]):
        rid = ", ".join(f.rules[:6]) + (" …" if len(f.rules) > 6 else "")
        out.append(f"| {f.severity.upper()} | `{f.id}` | {rid} | {in_cell(f.message)} | {f.source} | {in_cell(f.evidence)} |")
    if rep.not_measured:
        out += ["", "## Not measured (cannot pass)", ""] + [f"- {in_cell(r)}" for r in rep.not_measured]
    if rep.checks:
        out += ["", "## All checks", "", "| Check | Status | Reason | Google rule IDs |", "|---|---|---|---|"]
        for c in rep.checks:
            out.append(f"| `{c['id']}` | {c['status']} | {in_cell(c['reason'])} | {', '.join(c['rules'])} |")
    facts = json.dumps({k: v for k, v in rep.facts.items() if k != "robots_txt_excerpt"}, indent=2, ensure_ascii=False, default=str)
    if rep.balance:
        out += ["", "## Rule balance", ""] + [f"- {x}" for x in balance_lines(rep.balance)]
        out += [f"- PROBLEM: {x}" for x in rep.balance.get("problems", [])]
    out += ["", "## Facts", "", "```json", re.sub(r"[\x7f-\x9f\u2028\u2029]", " ", facts), "```", ""]
    out.append("Source IDs resolve in references/sources.md. Script checks only machine-checkable signals; content quality (E-E-A-T, helpfulness) needs the manual checklist in references/content-quality.md.")
    return "\n".join(out)


def _refuse(rep: Report, why: str) -> Report:
    rep.add("http.error", "high", f"Fetch failed: {why}", "G-HTTP")
    rep.not_measured.append(why)
    rep.unmeasured(why, *(i for i in CHECK_IDS))
    return rep


def audit(url: str | None, file: str | None, base: str | None, psi: bool, sitemaps: bool, bot_access: bool = False) -> Report:
    target = url or file or ""
    rep = Report(target=target, fetched_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    if not psi:
        rep.na("PSI not requested (--psi)", *PSI_IDS)
    if not bot_access:
        rep.na("--bot-access not given", "ai.waf_block")
    if not sitemaps:
        rep.na("skipped by --no-sitemaps", *SITEMAP_IDS)
    if file:
        rep.facts["mode"] = "file"
        rep.na("--file mode: nothing fetched", "tool.disallowed", *ROBOTS_IDS, *HTTP_IDS,
               *SITEMAP_IDS, "extras.llms_txt", "ai.waf_block", *PSI_IDS)
        page_url = base or "https://example.invalid/"
        try:
            with open(file, encoding="utf-8", errors="replace") as fh:
                html = fh.read()
        except OSError as e:
            why = f"cannot read --file {file}: {e.strerror or e}"
            rep.input_error = why
            rep.not_measured.append(why)
            rep.unmeasured(why, *HTML_IDS)
            return rep
        if resolve_url(page_url, page_url) is None:
            return _refuse(rep, f"malformed --base URL: {page_url!r}")
        if not html.strip():
            rep.not_measured.append("file is empty")
            rep.unmeasured("file is empty", *HTML_IDS)
            return rep
        check_html(rep, html, page_url)
        return rep
    assert url
    if resolve_url(url, url) is None:
        return _refuse(rep, f"malformed URL: {url!r}")
    if not urllib.parse.urlsplit(url).scheme:
        url = "https://" + url
    sp = urllib.parse.urlsplit(url)
    origin = f"{sp.scheme}://{sp.netloc}"
    robots_by_origin = {origin: check_robots(rep, origin)}
    page_rp = robots_by_origin[origin]
    if sp.path not in ("", "/") and not page_rp.can_fetch("Googlebot", ascii_url(url)):
        rep.add("robots.googlebot_blocked", "high", f"Googlebot is disallowed from this page in robots.txt: {shown(sp.path)}", "G-ROBOTS")

    def allowed(u: str) -> bool:
        o = urllib.parse.urlsplit(u)
        key = f"{o.scheme}://{o.netloc}"
        if key not in robots_by_origin:  # redirect or sitemap on another host: read its robots.txt too
            r = fetch(key + "/robots.txt")
            if r.error or r.status >= 500 or r.status == 429:
                robots_by_origin[key] = Robots(disallow_all=True)
            elif r.status >= 400:
                robots_by_origin[key] = Robots(allow_all=True)
            else:
                robots_by_origin[key] = Robots(decode(r.body, r.headers))
        return robots_by_origin[key].can_fetch(UA_TOKEN, ascii_url(u))

    rep.ran("tool.disallowed")
    if not allowed(url):
        why = "page not fetched: robots.txt disallows this tool (or is unreachable)"
        rep.not_measured.append(why)
        rep.unmeasured(why, *HTTP_IDS, *HTML_IDS, *SITEMAP_IDS, "extras.llms_txt", "ai.waf_block", *PSI_IDS)
        rep.add("tool.disallowed", "info", "robots.txt disallows this tool's user agent for the page (or robots.txt unreachable); page not fetched", "RFC9309")
        return rep
    r = fetch(url, allowed=allowed)
    check_http(rep, r, url)
    if (silent := no_answer(r)) and not r.error:
        why = f"the page gave no usable answer: {silent}"
        rep.not_measured.append(why)
        rep.unmeasured(why, *HTML_IDS)
    elif r.body and "html" in r.headers.get("content-type", "html"):
        check_html(rep, decode(r.body, r.headers), r.url)
    else:
        why = (f"fetch failed: {r.error}" if r.error else "empty response body" if not r.body
               else f"response is not HTML ({shown(r.headers.get('content-type', ''))})")
        rep.not_measured.append(why)
        rep.unmeasured(why, *HTML_IDS)
    if sitemaps:
        check_sitemaps(rep, origin, rep.facts.get("robots_sitemaps", []), allowed)
    check_extras(rep, origin, allowed)
    if bot_access and r.status:
        check_bot_access(rep, r.url or url, allowed)
    elif bot_access:
        rep.unmeasured("page fetch failed", "ai.waf_block")
    if psi:
        run_psi(rep, r.url or url)
    rep.facts["mode"] = "live"
    return rep


def _write(path: str, text: str) -> None:
    """Write a report file, creating its parent directories."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


class ArgParser(argparse.ArgumentParser):
    """Wrong arguments are broken input: exit 4 (argparse itself says 2, which means `finding` here)."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(4, f"{self.prog}: error: {message}\n")


def guarded(run: Callable[[], int], stopped: int = 3) -> int:
    """Exit codes stay as documented whatever happens: 3 when the run was stopped, 4 for an error nobody expected."""
    try:
        return run()
    except KeyboardInterrupt:
        print("NOT MEASURED: stopped before the end", file=sys.stderr)
        return stopped
    except Exception:  # the last stop: Python would exit 1, a code nobody documented
        logging.getLogger("seo").exception("unexpected error, nothing was decided")
        return 4


def main(argv: list[str] | None = None) -> int:
    def run() -> int:
        try:
            with cpu_limit.memory_cap():
                return _main(argv)
        except MemoryError:
            print(f"NOT MEASURED: this page or its sitemap needs more than {cpu_limit.MEMORY // 1024**3} GB of memory", file=sys.stderr)
            return 3
    return guarded(run)


def _main(argv: list[str] | None) -> int:
    ap = ArgParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", nargs="?")
    ap.add_argument("--file", help="audit a local HTML file instead of a URL (pre-publish check)")
    ap.add_argument("--base", help="URL the local file will be published at")
    ap.add_argument("--psi", action="store_true", help="also call PageSpeed Insights API v5 (CWV field + Lighthouse)")
    ap.add_argument("--no-sitemaps", action="store_true")
    ap.add_argument("--bot-access", action="store_true", help="test if CDN/WAF blocks search-bot user agents (needs --own-site)")
    ap.add_argument("--own-site", action="store_true",
                    help="confirm the site is yours or your client's and its owner agrees to bot user-agent requests")
    ap.add_argument("--allow-private", action="store_true", help="allow localhost/private IPs (dev servers)")
    ap.add_argument("--json", help="write JSON report here")
    ap.add_argument("--md", help="write Markdown report here")
    ap.add_argument("--manual-sheet", help="write the list of manual rules that apply to this site (close it with coverage.py manual-gate)")
    ap.add_argument("--feature", action="append", default=[],
                    help="add a site feature the page does not show (e.g. site-move, amp, paywall, news, local-business) "
                         "or a schema type the site has or will get (schema:LocalBusiness); repeatable")
    ap.add_argument("--fail-on", choices=["high", "medium", "low"], help="exit 2 if a finding at or above this severity exists; exit 3 if the page was not measured")
    ap.add_argument("--preview", action="store_true",
                    help="noindex'd preview/staging build: meta.noindex and http.x_robots_noindex become info '(preview: expected)'")
    a = ap.parse_args(argv)
    if not a.url and not a.file:
        ap.error("give a URL or --file")
    if a.bot_access and not a.own_site:
        ap.error("--bot-access sends requests with search-bot user agents (Googlebot, OAI-SearchBot, ...): "
                 "only for your own or a client's site with the owner's consent; confirm with --own-site")
    for name, value in (("URL", a.url), ("--base", a.base)):
        if value and (why := placeholder(value, local=name == "--base")):
            print(f"NOT MEASURED: {name} {value!r} {why}; put the real address in", file=sys.stderr)
            return 3
    global PERMIT_PRIVATE_HOSTS
    PERMIT_PRIVATE_HOSTS = a.allow_private
    rep = audit(a.url, a.file, a.base, a.psi, not a.no_sitemaps, a.bot_access)
    idx = rule_index()
    attach_rules(rep, idx)
    if a.preview:
        apply_preview(rep)
    rules_path = RULES_FILE
    try:
        with open(rules_path, "rb") as fh:
            raw = fh.read()
        all_rules = json.loads(raw)
    except (OSError, ValueError) as e:
        print(f"rule balance impossible, cannot read {rules_path}: {e}", file=sys.stderr)
        return 4
    cat_probs = catalogue_problems(raw, all_rules, rules_path)
    if not isinstance(all_rules, list):
        all_rules = []
    sheet = None
    if a.manual_sheet:
        with open(APPLICABILITY_FILE, encoding="utf-8") as fh:
            table = json.load(fh)
        sheet = manual_sheet({**rep.facts, "target": rep.target}, a.feature, all_rules, table)
        _write(a.manual_sheet, json.dumps(sheet, indent=1, ensure_ascii=False))
        print(f"manual sheet: {sheet['count']} rules to decide -> {a.manual_sheet}", file=sys.stderr)
    rep.checks = check_results(rep, idx)
    rep.balance = rule_balance(all_rules, rep.checks, sheet)
    rep.balance["problems"] = cat_probs + rep.balance["problems"]
    md = to_markdown(rep)
    if a.json:
        _write(a.json, json.dumps({"target": rep.target, "fetched_at": rep.fetched_at, "findings": [asdict(f) for f in rep.findings],
                                   "checks": rep.checks, "balance": rep.balance, "not_measured": rep.not_measured,
                                   "facts": rep.facts}, indent=2, ensure_ascii=False, default=str))
    if a.md:
        _write(a.md, md)
    else:
        print(md)
    print("\n".join(balance_lines(rep.balance)), file=sys.stderr)
    for why in rep.not_measured:
        print(f"NOT MEASURED: {message(why)}", file=sys.stderr)
    for prob in rep.balance["problems"]:
        print(f"CATALOGUE: {prob}", file=sys.stderr)
    if not rep.balance["adds_up"] or rep.balance["problems"]:
        if not rep.balance["adds_up"]:
            print("rule balance does not add up: auto + manual + n/a != rules in rules.json", file=sys.stderr)
        return 4
    if rep.input_error or (a.fail_on and rep.not_measured):
        return 3
    if a.fail_on and any(SEV_ORDER[f.severity] >= SEV_ORDER[a.fail_on] for f in rep.findings):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
