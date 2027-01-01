"""Does the page keep to its own words? Markup against text, list against page, phone against desktop. Stdlib only.

check(page) judges one page, check_site(site) compares pages. Every message asks to verify: the program cannot know which side is right.
"""
from __future__ import annotations

import re
from collections import defaultdict

import content_checks as cc
import page_checks as pc
import schema_check
import seo_audit as sa
from page_checks import Page, finding
from schema_check import Node
from site_source import path_of

MARKUP_IDS = ("video.expired", "job.closed", "job.not_remote", "schema.list_incomplete")
RENDER_IDS = ("mobile.hidden_content",)
IDS: tuple[str, ...] = (*MARKUP_IDS, *RENDER_IDS, "snippet.wrong_element", "canonical.rewritten", "reviews.rewarded")
SITE_IDS = ("site.price_conflict", "schema.author_type")


def _nodes(page: Page, kind: str) -> list[Node]:
    return [n for n in cc.things(page) if kind in n.types]


def _said(page: Page, pattern: re.Pattern, unless: re.Pattern | None = None) -> str:
    """First sentence of the page's own text (no menus, no neighbours) that says it."""
    for block in cc.flow(page).blocks:
        if block.inside(cc._OTHER_ITEMS, frozenset(["nav", "footer"])):
            continue
        for sentence in cc._sentences(block.text):
            folded = schema_check._fold(sentence)
            if pattern.search(folded) and not (unless and unless.search(folded)):
                return " ".join(sentence.split())
    return ""


# ---------------------------------------------------------------- markup against the calendar and the text


def _video_expired(page: Page) -> list[dict]:
    for video in _nodes(page, "VideoObject"):
        value = str(video.first("expires") or "")
        day = schema_check._iso(value)
        if day and len(value) >= 10 and day < page.today:
            return [finding(page, "video.expired", "medium", "The markup says this video expired: Google stops showing it. Remove expires when the video stays online",
                            f'"expires": "{value}"', "G-VIDEO-57", "G-VIDEO-58")]
    return []


# patterns below run on text without diacritics (schema_check._fold)
_CLOSED = re.compile(
    r"\b((rekrutacj\w+|nabor\w*)( \w+){0,5} (zakonczyl\w*|zakonczon\w+|zamkniet\w+|zostal\w* (zakonczon|zamkniet)\w+)|(zakonczylismy|zamknelismy) (rekrutacj|nabor)\w*"
    r"|(oferta|ogloszenie)( \w+){0,3} (nieaktualn|wygasl)\w+|stanowisko (jest |zostalo )?(juz )?obsadzone"
    r"|(position|role|vacancy|job)( \w+){0,3} (has been |is |was )?(now )?(filled|closed)|no longer accepting applications|applications (are|have) (now )?(been )?closed"
    r"|stelle (ist )?(bereits |schon )?(besetzt|vergeben)|bewerbungsfrist (ist )?abgelaufen|umsoknarfrestur( er)? (utrunninn|lidinn)|buid ad rada i starfid)\b")
_ON_SITE = re.compile(
    r"\b(stacjonarn\w+|hybrydow\w+|w (naszym|naszej|naszych) (biurze|szkole|siedzibie|zakladzie|warsztacie)|on[- ]?site|in[- ]office|hybrid|in (the|our) office"
    r"|vor ort|im buro|prasenz\w*|a (skrifstofu|stadnum)|stadbundi\w+)\b")
_NOT_ON_SITE = re.compile(r"\b(nie|bez|zadn\w+|no|not|never|without|kein\w*|nicht|ohne|ekki|jesli|jezeli|if|optional\w*|opcjonaln\w*|chcesz|kto woli|on request|na zyczenie)\b")


def _job_closed(page: Page) -> list[dict]:
    jobs = _nodes(page, "JobPosting")
    if len(jobs) != 1:
        return []
    value = str(jobs[0].first("validThrough") or "")
    until = schema_check._iso(value)
    if until and until < page.today:
        return []
    if said := _said(page, _CLOSED, cc._IFS):
        return [finding(page, "job.closed", "high", "The page says the job is closed, the JobPosting markup still offers it: Google can take manual action. Verify, then remove the markup or set validThrough to the closing day",
                        f'validThrough: {value or "missing"} vs: {said}', "G-JOB-POSTING-13", "G-JOB-POSTING-14")]
    return []


def _job_not_remote(page: Page) -> list[dict]:
    jobs = [j for j in _nodes(page, "JobPosting") if str(j.first("jobLocationType") or "").upper().endswith("TELECOMMUTE")]
    if len(jobs) == 1 and (said := _said(page, _ON_SITE, _NOT_ON_SITE)):
        return [finding(page, "job.not_remote", "medium", "The markup says the job is fully remote, the text names work on site. TELECOMMUTE is only for jobs that are 100% remote. Verify",
                        f'"jobLocationType": "TELECOMMUTE" vs: {said}', "G-JOB-POSTING-85", "G-JOB-POSTING-87")]
    return []


def _list_incomplete(page: Page) -> list[dict]:
    """An ItemList of own pages next to a visible list that shows more pages of the same kind."""
    lists = _nodes(page, "ItemList")
    if len(lists) != 1:
        return []
    named = set()
    for item in lists[0].props.get("itemListElement", []):
        inner = item.first("item") if isinstance(item, Node) else None
        url = (item.first("url") if isinstance(item, Node) else None) or (inner.first("url") or inner.ident if isinstance(inner, Node) else inner)
        if isinstance(url, str) and url:
            named.add(path_of(sa.resolve_url(page.url, url) or ""))
    folders = {p.rstrip("/").rpartition("/")[0] for p in named}
    if len(named) < 3 or len(folders) != 1:
        return []
    host = sa.split_url(page.url).netloc
    main = [b for b in cc.flow(page).blocks if not b.inside(cc._OTHER_ITEMS, cc._ASIDE)]
    shown = {}
    for a, _ in (link for b in main for link in b.links):
        url = sa.resolve_url(page.url, a["href"]) or ""
        path = path_of(url).split("#")[0]
        if sa.split_url(url).netloc == host and "?" not in path and path.rstrip("/").rpartition("/")[0] in folders and path != page.path:
            shown.setdefault(path, " ".join(a["href"].split()))
    left = [p for p in shown if p not in named]
    if not named <= set(shown) or not left or len(left) > len(named):
        return []  # another list, or the markup names only a chosen few
    return [finding(page, "schema.list_incomplete", "medium", f"The ItemList names {len(named)} pages, the visible list shows {len(shown)}: {', '.join(sa.shown(p) for p in left[:3])} missing in the markup",
                    shown[left[0]], "G-CAROUSEL-14", "G-SD-POLICIES-18")]


# ---------------------------------------------------------------- attributes, scripts, reviews


def _wrong_nosnippet(page: Page) -> list[dict]:
    for m in re.finditer(r"<([a-z][a-z0-9-]*+)([^<>]*+)>", page.html, re.IGNORECASE):
        if m[1].lower() not in ("span", "div", "section") and re.search(r"\sdata-nosnippet\b", m[2], re.IGNORECASE):
            return [finding(page, "snippet.wrong_element", "medium", f"data-nosnippet works only on span, div and section, not on {sa.shown(m[1].lower())}: the text can still be shown in results",
                            m[0], "G-ROBOTS-META-TAG-35", "G-ROBOTS-META-TAG-36")]
    return []


_CANONICAL = re.compile(r"link\[rel\s*[~|^*]?=\s*\\?[\"']?canonical")
_ADDRESS = re.compile(r"\b(location\.(href|search|pathname)|document\.URL|location\.toString)")
_WRITE = re.compile(r"\.href\s*=(?!=)|setAttribute\(\s*[\"']href")


def _canonical_rewritten(page: Page) -> list[dict]:
    if not page.parser.rel("canonical"):
        return []
    for script in [*page.scan.scripts, *pc._own_files(page, "canonical.rewritten")]:
        for m in _CANONICAL.finditer(script) if len(script) <= 60_000 else ():
            part = script[m.start():m.start() + 400]
            if (w := _WRITE.search(part)) and _ADDRESS.search(part[w.start():w.start() + 160]):
                return [finding(page, "canonical.rewritten", "medium", "A script replaces the canonical with the current address: every filter or tracking parameter becomes its own page. Keep the canonical of the HTML",
                                " ".join(part[:200].split()), "G-JAVASCRIPT-SEO-BASICS-12", "G-CONSOLIDATE-DUPLICATE-URLS-13")]
    return []


_REVIEW = r"(opini[aeio]\w*|recenzj\w+|ocen[aeiy]\b|gwiazdek|gwiazdki|reviews?|ratings?|star(s)? rating|bewertung\w*|rezension\w*|umsogn\w*)"
_REWARD = r"(znizk\w+|rabat\w*|voucher\w*|bon\w{0,2} (na|o)|gratis\w*|prezent\w*|nagrod\w+|discounts?|coupons?|gift ?cards?|free (product|gift)|rabatt\w*|gutschein\w*|geschenk\w*|afslatt\w*|gjafabref\w*)"
_GIVES = r"(otrzymu\w+|dostan\w+|dosta(je|niesz|jesz)|daje?m?y? |przyznajemy|get|gets|receive\w*|earn\w*|give you|erhalt\w*|bekomm\w*|faerd|faer|faid)"
_REWARDED = re.compile(rf"\b{_REVIEW}\b[^.\n]{{0,140}}\b{_GIVES}[^.\n]{{0,60}}\b{_REWARD}|\b{_GIVES}[^.\n]{{0,60}}\b{_REWARD}[^.\n]{{0,60}}\b(for|za|fur|fyrir)\b[^.\n]{{0,40}}\b{_REVIEW}")


def _rewarded(page: Page) -> list[dict]:
    if pc._is_article(page):
        return []
    if said := _said(page, _REWARDED, re.compile(r"\b(nie|never|not|no|don.t|kein\w*|nicht|ekki)\b")):
        return [finding(page, "reviews.rewarded", "medium", "Reviews are given for a benefit. Google bars such reviews from results unless the benefit is disclosed next to them. Verify the page with the reviews",
                        said, "G-REVIEW-SNIPPET-25")]
    return []


# ---------------------------------------------------------------- phone against desktop


def _hidden_on_phone(page: Page) -> list[dict]:
    lost = (page.render_facts or {}).get("desktop_only") or []
    words = sum(i.get("words", 0) for i in lost)
    table = next((i for i in lost if i.get("tag") == "table" and i.get("words", 0) >= 10), None)
    if words < 15:
        return []
    worst = table or max(lost, key=lambda i: i.get("words", 0))
    return [finding(page, "mobile.hidden_content", "high" if table or words >= 80 else "medium",
                    f"{words} words shown on a wide screen are gone on a phone ({sa.shown_selector(worst.get('selector', ''))}): Google indexes the phone version",
                    worst.get("text", ""), "G-MOBILE-SITES-MOBILE-FIRST-INDEXING-12")]


_CHECKS = (_video_expired, _job_closed, _job_not_remote, _list_incomplete, _wrong_nosnippet, _canonical_rewritten, _rewarded, _hidden_on_phone)


def check(page: Page) -> list[dict]:
    return [f for run in _CHECKS for f in run(page)]


# ---------------------------------------------------------------- between pages

_PRICE = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ \u00a0\u202f.,]\d{3}){1,4}|\d{1,12})(?:[.,](\d{2}))?\s*(?:z\u0142|pln|eur|\u20ac|isk|kr\.?|usd|gbp)(?![^\W\d])|(?:[\u20ac$\u00a3])\s?(\d{1,3}(?:[,.]\d{3}){1,4}|\d{1,12})(?:[.,](\d{2}))?(?!\d)", re.IGNORECASE)
_CARDS = frozenset(["li", "article", "tr"])
_NEVER = re.compile(r"(?!)")


def prices(text: str) -> set[float]:
    out = set()
    for m in _PRICE.finditer(text):
        whole, cents = (m[1], m[2]) if m[1] else (m[3], m[4])
        out.add(float(re.sub(r"\D", "", whole)) + int(cents or 0) / 100)
    return out


def _cards(page: Page) -> list[tuple[str, str]]:
    """(address, text) of every list item, card or table row that is about one own page and names one price."""
    boxes: dict[int, tuple[list[str], set[str]]] = defaultdict(lambda: ([], set()))
    for block in cc.flow(page).blocks:
        if block.inside(_NEVER, frozenset(["nav", "footer"])):
            continue
        card = next((b for b in reversed(block.boxes) if b[1] in _CARDS or re.search(r"(^|[\s_-])(card|karta|tile|kafel\w*)($|[\s_-])", b[2])), None)
        if card:
            boxes[card[0]][0].append(block.text)
            boxes[card[0]][1].update(url.split("#")[0] for a, _ in block.links if (url := sa.resolve_url(page.url, a["href"])))
    return [(next(iter(urls)), " ".join(texts)) for texts, urls in boxes.values() if len(urls) == 1 and len(prices(" ".join(texts))) == 1]


def _offer_prices(html: str) -> set[float]:
    values = [str(n.first("price")) for n in schema_check.read_nodes(html) if "Offer" in n.types]
    return {float(v) for v in values if re.fullmatch(r"\d+(\.\d+)?", v)}


def check_site(site) -> None:
    site.ran.update(SITE_IDS)
    seen = set()
    people: set[str] = set()
    authors: list[tuple[str, str]] = []
    for p in site.indexable():  # one view at a time: a parsed page takes far more memory than its HTML
        url, view = p.url, Page(p.path, p.url, p.html, p.parser)
        nodes = cc.things(view)
        people.update(schema_check._fold(str(n.first("name"))) for n in nodes if "Person" in n.types and n.first("name"))
        authors += [(url, name) for name in _organization_authors(nodes)]
        for target, text in _cards(view):
            own = site.on_site(target)
            page, _ = site.find(own) if own else (None, None)
            if not page or page.url == url:
                continue
            marked, price = _offer_prices(page.html), prices(text)
            if not marked or marked & price or price & prices(page.parser.visible_text) or (url, page.url) in seen:
                continue  # several offers, or the page explains this price itself
            seen.add((url, page.url))
            site.add("site.price_conflict", "high", [url, page.url],
                     f"The list shows a price that the page it links to does not have ({path_of(page.url)}: {', '.join(f'{v:g}' for v in sorted(marked))}). Verify which one is right", " ".join(text.split()))
    _author_types(site, people, authors)


def _organization_authors(nodes: list[Node]) -> list[str]:
    found = [str(a.first("name") or "") for n in nodes for a in n.props.get("author", []) if isinstance(a, Node) and "Organization" in a.types]
    return [name for name in found if name]


def _author_types(site, people: set[str], authors: list[tuple[str, str]]) -> None:
    wrong: dict[str, str] = {}
    for url, name in authors:
        if schema_check._fold(name) in people:
            wrong.setdefault(url, name)
    if wrong:
        site.add("schema.author_type", "low", list(wrong), "The author is marked as an Organization, other markup of the site calls the same name a Person", next(iter(wrong.values())))
