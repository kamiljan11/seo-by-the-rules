"""Return period in days: do all pages and merchantReturnDays in the markup give the same one? Stdlib only."""
from __future__ import annotations

import re

import page_checks
import schema_check
from site_source import path_of

# all patterns run on text without diacritics (schema_check._fold)
_DAYS = r"(?P<{}>\d{{1,3}})\s*[- ]?\s*(?:dni\w*|days?|tage?n?|daga|dogum|dagar)(?:\s+(?:roboczych|kalendarzowych|working|calendar))?"
_RETURN = (r"(?:zrezygn\w+|zwrot(?!\w*\s+(?:pieniedzy|srodk|koszt|platnosc|naleznosc|kwot|kaucj))\w*|zwroc(?:ic|isz)\b|oddac\b|oddasz\b|odstapi\w+|odstapien\w+"
           r"|returns?\b|return(?:ed|ing)\b|send (?:it|them) back|bring (?:it|them) back|withdraw\w*"
           r"|ruckgabe\w*|zuruckgeben|zuruckschicken|zurucksenden|widerruf\w*|umtausch\w*"
           r"|skila\b|skilad\b|skilafrest\w*|skilarett\w*|voruskil\w*)")
_PERIOD = re.compile(rf"{_DAYS.format('a')}[^.;:\n]{{0,45}}?\b{_RETURN}|\b{_RETURN}[^.;\n]{{0,60}}?{_DAYS.format('b')}")
# the days until the money comes back, of a warranty, a complaint, a rental: other periods
_OTHER = re.compile(
    r"\b(reklamacj\w*|gwarancj\w*|rekojm\w*|zwrac(amy|ane|any)|zwroci(my|lismy)|zwrot\w*\s+(pieniedzy|srodk\w*|koszt\w*|platnosc\w*|naleznosc\w*|kwot\w*|kaucj\w*)|na konto|wypozycz\w*|wynaj\w*|rezerwacj\w*"
    r"|refunds? (is|are|will|within|in|takes?|may)|(we|will|be) refund(ed)?|money back|warrant\w*|complain\w*|claims?|rental|hire|booking|deposit"
    r"|erstatt\w*|ruckerstattung\w*|ruckzahl\w*|garantie\w*|gewahrleist\w*|reklamation\w*|miet\w*|kaution"
    r"|endurgreid\w*|endurgreitt|abyrgd\w*|leig\w*|bokun\w*)\b")


def periods(text: str) -> dict[int, str]:
    """days -> the sentence that names them."""
    out: dict[int, str] = {}
    for sentence in re.split(r"(?<=[^\d\s][.!?])\s+|\n", text):
        folded = schema_check._fold(sentence)
        if _OTHER.search(folded):
            continue
        for m in _PERIOD.finditer(folded):
            days = int(m["a"] or m["b"])
            if 3 <= days <= 366:
                out.setdefault(days, " ".join(sentence.split()))
    return out


def _marked(html: str) -> set[int]:
    values = [n.first("merchantReturnDays") for n in schema_check.read_nodes(html)]
    return {int(str(v)) for v in values if re.fullmatch(r"[0-9]{1,6}", str(v))}


def check_return_days(site) -> None:
    said: dict[str, dict[int, str]] = {}
    marked: dict[str, set[int]] = {}
    for p in site.indexable():
        if found := _marked(p.html):
            marked[p.url] = found
        view = page_checks.Page(p.path, p.url, p.html, p.parser)
        if not page_checks._is_article(view) and (days := periods("\n".join(t for _, t in view.scan.blocks))):
            said[p.url] = days
    if len(said) + len(marked) < 2 and not set(said) & set(marked):
        site.na["site.return_days"] = "fewer than two places name a return period in days"
        return
    site.ran.add("site.return_days")
    pairs = [(a, b, set(said[a]), set(said[b]), said[b][min(said[b])]) for i, a in enumerate(said) for b in list(said)[i + 1:]]
    pairs += [(a, b, set(said[a]), marked[b], f"merchantReturnDays {min(marked[b])}") for b in marked for a in ([b] if b in said else said)]
    bad = [x for x in pairs if not x[2] & x[3]]
    if not bad:
        return
    a, b, ours, theirs, other = bad[0]
    site.add("site.return_days", "medium", sorted({u for x in bad for u in x[:2]}),
             f"The site names different return periods: {', '.join(map(str, sorted(ours)))} days on {path_of(a)}, {', '.join(map(str, sorted(theirs)))} days on {path_of(b)}. "
             "Verify which one is right and use it everywhere", f"{said[a][min(ours)]} | {other}")
