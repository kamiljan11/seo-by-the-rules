"""Address spaces without an end: `previous / next month` links and other counters a crawler can follow for ever. Stdlib only.

A space is one page address in which only a date or a number changes, where every address is linked just from its neighbours,
the text stays the same and the row is still open where the crawl stopped (or runs years ahead). A list that ends, an archive
of months with content and product ids are none of that.
"""
from __future__ import annotations

import re
import urllib.parse
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import schema_check
from site_source import clean_url, drop_tracking, path_of

MIN_ADDRESSES = 24
LARGE_SHARE = 0.1
_DATE = re.compile(r"(?<!\d)((?:19|20)\d\d)([-/_.]?)(0[1-9]|1[0-2]|[1-9](?!\d))(?:\2(0[1-9]|[12]\d|3[01]))?(?!\d)")
_WEEK = re.compile(r"(?<!\d)((?:19|20)\d\d)-?W(\d\d)(?!\d)", re.IGNORECASE)
_NAMES = re.compile(rf"\b({schema_check.MONTH_RE}|\w*day|\w*tag|poniedzial\w*|wtor\w*|srod\w*|czwart\w*|piat\w*|sobot\w*|niedziel\w*|\w*dagur)\b|[\d\W_]+")


@dataclass
class Space:
    label: str  # the address with {} where the value stands
    unit: str  # month | day | week | number
    members: dict[int, tuple[str, str]] = field(default_factory=dict)  # order -> (address, value as written)


def _step(value: str) -> tuple[str, int] | None:
    """'2031-05' -> ('month', 24377): what the value counts and where it stands."""
    if m := _WEEK.fullmatch(value):
        return "week", int(m[1]) * 53 + int(m[2])
    if m := _DATE.fullmatch(value):
        months = int(m[1]) * 12 + int(m[3]) - 1
        return ("day", months * 31 + int(m[4])) if m[4] else ("month", months)
    return ("number", int(value)) if re.fullmatch(r"-?\d{1,9}", value) else None


def slots(url: str) -> list[tuple[str, str, int, str]]:
    """(label, unit, order, value) for every place of the address that holds a date or a number."""
    sp = urllib.parse.urlsplit(url)
    pairs = urllib.parse.parse_qsl(sp.query, keep_blank_values=True)
    out = []
    for i, (key, value) in enumerate(pairs):
        if step := _step(value):
            rest = [f"{k}={'{}' if j == i else v}" for j, (k, v) in enumerate(pairs)]
            out.append((f"{sp.path}?{'&'.join(rest)}", *step, f"{key}={value}"))
    for m in [*_DATE.finditer(sp.path), *_WEEK.finditer(sp.path), *re.finditer(r"(?<=/)\d{1,9}(?=/?$)", sp.path)]:
        if step := _step(m[0]):
            out.append((f"{sp.path[:m.start()]}{{}}{sp.path[m.end():]}" + (f"?{sp.query}" if sp.query else ""), *step, m[0]))
    return out


def is_calendar_link(url: str) -> bool:
    """A link to a month, week or day of a calendar: Google asks for nofollow on those (G-URL-STRUCTURE-17)."""
    return any(unit != "number" and ("=" in value or urllib.parse.urlsplit(url).path.rstrip("/").endswith(value)) for _, unit, _, value in slots(url))


def _links_in(site) -> dict[str, set[str]]:
    """target -> pages that link to it without rel=nofollow."""
    out: dict[str, set[str]] = defaultdict(set)
    for page in site.pages.values():
        found = [(u, a.get("rel", "")) for u, a in page.links()]
        found += [(x.get("href", ""), x.get("rel", "")) for x in (page.render_facts or {}).get("links") or []]
        for url, rel in found:
            own = site.on_site(url) if url.lower().startswith("http") and "nofollow" not in rel.lower().split() else None
            if own:
                out[clean_url(drop_tracking(own))].add(page.url)
    return out


def _spaces(urls: list[str]) -> list[Space]:
    found: dict[tuple[str, str], Space] = {}
    for url in urls:
        for label, unit, order, value in slots(url):
            found.setdefault((label, unit), Space(label, unit)).members[order] = (url, value)
    return [s for s in found.values() if len(s.members) >= MIN_ADDRESSES]


def _chained(space: Space, linked: dict[str, set[str]]) -> dict[int, tuple[str, str]]:
    """Members that only pages with a neighbouring value link to."""
    def near(source: str, order: int) -> bool:
        return any(unit == space.unit and abs(o - order) <= 2 for _, unit, o, _ in slots(source))

    return {o: m for o, m in space.members.items() if linked.get(m[0]) and all(near(s, o) for s in linked[m[0]])}


def _same_text(site, members: dict[int, tuple[str, str]]) -> bool:
    """At least half of the pages say the same once dates and numbers are left out."""
    texts = Counter(_NAMES.sub(" ", schema_check._fold(p.main_text)).strip() for url, _ in members.values() if (p := site.pages.get(url)))
    return bool(texts) and texts.most_common(1)[0][1] * 2 >= sum(texts.values())


def _open(site, space: Space, members: dict[int, tuple[str, str]], linked: dict[str, set[str]]) -> bool:
    """The last or first page links on to a value that was not read any more, or the dates run more than two years ahead."""
    low, high = min(members), max(members)
    ahead = {"month": site.today.year * 12 + site.today.month + 24, "week": (site.today.year + 2) * 53 + 53, "day": (site.today.year * 12 + site.today.month + 24) * 31}
    if space.unit in ahead and high > ahead[space.unit]:
        return True
    ends = {members[low][0], members[high][0]}
    for target, sources in linked.items():
        known = site.other.get(target)
        if sources & ends and target not in site.pages and (known is None or known.status in (0, 200)) \
                and any(label == space.label and unit == space.unit and (o < low or o > high) for label, unit, o, _ in slots(target)):
            return True
    return False


def _held(site, urls: set[str]) -> bool:
    """Every page of the space has a robots nofollow of its own: Google does not go on from it."""
    return all(any("nofollow" in v.lower() or "none" in v.lower() for v in site.pages[u].robots_values) for u in urls)


def _find(site) -> list[tuple[Space, dict[int, tuple[str, str]]]]:
    linked = _links_in(site)
    found = []
    for space in _spaces([u for u in site.pages if site.robots.can_fetch("Googlebot", u)]):
        members = _chained(space, linked)
        if len(members) >= max(MIN_ADDRESSES, 0.8 * len(space.members)) and _open(site, space, members, linked) and _same_text(site, members):
            found.append((space, space.members))  # the month linked from the menu belongs to the row too
    return sorted(found, key=lambda x: -len(x[1]))


def check_endless(site) -> None:
    site.ran.add("site.endless_space")
    endless = _find(site)
    if not endless:
        return
    urls = {u for _, members in endless for u, _ in members.values()}
    members = endless[0][1]
    first, last = members[min(members)][1], members[max(members)][1]
    share = len(urls) / len(site.pages)
    more = f" ({len(urls)} together with {len(endless) - 1} more such row(s))" if len(endless) > 1 else ""
    if _held(site, urls):
        severity = "low"
        fix = "Only the robots nofollow of these pages keeps Google out. Before you remove it, put rel=\"nofollow\" on the previous/next links or block the address in robots.txt"
    else:
        severity = "medium" if share >= LARGE_SHARE or len(urls) >= 100 else "low"
        fix = "Google can crawl it for ever: put rel=\"nofollow\" on the previous/next links, stop them where there is no content, or block the address in robots.txt"
    site.add("site.endless_space", severity, sorted({path_of(m[min(m)][0]).split("?")[0] for _, m in endless}),
             f"Address space without an end: {len(members)} addresses from {first} to {last}{more}, {share:.0%} of all pages read, each linked only from its neighbour. {fix}",
             " | ".join(f"{s.label} {m[min(m)][1]} \u2026 {m[max(m)][1]} ({len(m)})" for s, m in endless))
