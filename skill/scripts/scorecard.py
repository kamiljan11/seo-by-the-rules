#!/usr/bin/env python3
"""Before/after scorecard of a site's SEO: which Google rules that apply to this site are met, broken or not checked.

    scorecard.py --before SNAP [--after SNAP] [--out FILE.md] [--lang pl|en]

SNAP is a folder written by site_audit.py and answered with review.py. Lighthouse reports are read from SNAP/lighthouse/*.json.
It invents no points: every number is a count of rules listed in scorecard.json. A question covers several rules; when it fails, all its
rules count as broken, so the result can be too low, never too high.
Exit 0 = nothing got worse; 2 = something got worse; 3 = on one side pages were not read or questions have no accepted answer; 4 = broken input.
Checks that could not run at all (a built folder has no server) and questions for the owner are listed under "not checked"; they set no exit code.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import NoReturn

import review
import seo_map
import site_audit

REFERENCES = Path(__file__).resolve().parent.parent / "references"
MET, BROKEN, OPEN, UNUSED = "met", "broken", "not checked", "optional, not used"
IMPORTANT = frozenset({"blocker", "high"})
COUNTED = frozenset({"high", "medium", "low"})  # info findings are notes, not broken rules
OPTIONAL = frozenset({"schema.recommended", "schema.none"})  # recommended by Google where it applies; leaving it out breaks nothing
HINTS = frozenset({"content.thin_html"})  # asks a person to look; the review question on content decides
QUESTION_STATE = {"passed": MET, "failed": BROKEN, "open": OPEN, "missing": OPEN, "refused": OPEN, "unmeasured": OPEN}
ANSWERED = frozenset({"passed", "failed", "na"})
SHOWN_PAGES = 3
# 72 or 71 characters is the same fault; a number inside an address is part of its name
_COUNTS = re.compile(r"(?<![\w/.#?=&-])\d[\d.,]*(?![\w/-])")
PROPERTY_CHECKS = ("schema.required", "schema.recommended", "schema.value")
SEVERITIES = ("blocker", "high", "medium", "low", "info")
LIGHTHOUSE = ("seo", "performance", "accessibility", "best-practices")
TEXT = {
    "en": {"title": "SEO scorecard", "before": "before", "after": "after", "pages": "Pages checked", "applies": "Google rules that apply to this site",
           "met": "met", "broken": "broken", "open": "not checked", "unused": "optional fields not used", "important": "Important rules (blocker, high)", "minor": "Other rules",
           "all": "All", "fixed": "Fixed", "revealed": "Nobody checked this before (the page was closed to Google or to our program, or the point could not be measured): these may be old or new", "new": "NEW PROBLEMS", "left": "Still open", "lost": "Not checked this time", "removed": "Gone together with its page or feature", "more": "more", "rules": "rules", "gone": "Pages that disappeared",
           "none": "none", "unread": "Pages not read this time", "verdict": {"better": "Better", "worse": "Something got worse", "same": "No change", "mixed": "Partly better, partly worse", "open": "Cannot be judged yet: nothing was found fixed or worse, but not everything was checked again"},
           "sum": "{verdict}. Fixed: {fixed}, still open: {left}, new problems: {new}, not checked again: {lost}.",
           "later": "These are checks of the site itself. Whether Google shows it more often is read from Search Console about 6 and 10 weeks after the change is live (a new site: after 2, 4, 8, 12 and 26 weeks). Only views and clicks in Google are counted: nobody counts enquiries or orders from customers.",
           "counters": "The program does not send data to the site. We took these addresses for counters of visits after reading the code; if one of them brings content, the result is not complete",
           "gaps": "Nobody could check these points this time. They are not faults that were found: each name says what is looked for.",
           "redo": "The run has to be repeated before this card counts as a full result. Reasons are in the last section.", "lh": "Lighthouse (Google), lowest page / average", "warn": "NOT FULLY MEASURED",
           "uneven": "Only one side has the reviewer's answers, so both show the program's checks alone. Answer the questions on both sides for the full card.",
           "severity": {"blocker": "Most serious", "high": "Important", "medium": "Medium", "low": "Minor", "info": "Note"},
           "yours": "Waiting for you", "planned": "The result in Google is checked automatically on the dates given at the top and appears on the board \"Czeka na Ciebie\". Without untouched pages to compare with, the best answer is \"it is better\", not \"this work did it\".", "off_page": "Google rules that no page shows, so the program did not check them: {n} (settings in Google accounts, product feeds, bought links, moving a site)", "after_live": "The changes are ready but visitors do not see them yet. Write to Claude: put them on the site. The days to the check in Google are counted from then; the check itself starts alone.", "not_planned": "Nobody will check yet whether Google shows the site more often. Write to Claude: \"switch on the later check in Google for this site\".",
           "own_site": "The site's robots.txt keeps our program out of some pages. Is this your site? Tell Claude: read all pages, this is my site.",
           "count_now": "One thing only you can do, if it is not done yet: tell Claude how many enquiries and orders came in the 28 days before the change. Without that number they cannot be compared later.",
           "launch": "This is a new site, and the days to the check in Google are counted from the day Google may show it; that starts alone. Not published yet, or still hidden from Google? Write to Claude: open the site to Google.",
           "rules_worse": "Google rules broken now and not before", "part_todo": "a fault was found, ask Claude which one", "part_unseen": "Parts of SEO nobody checked",
           "parts": {"page-map": "which page answers which search", "crawl-index": "access for Google", "urls": "addresses and redirects", "on-page": "titles, descriptions and internal links", "off-site": "links and mentions elsewhere", "upkeep": "who looks after the site later"},
           "unasked": "The review questions have no answers yet", "waiting": "Questions without an accepted answer",
           "note": "A rule counts as met only when a program or an accepted quote from the page shows it. A failed question counts all its rules as broken, so one item on the list below can mean several broken rules in the table."},
    "pl": {"title": "Karta wyników SEO", "before": "przed", "after": "po", "pages": "Sprawdzone podstrony", "applies": "Zasady Google, które dotyczą tej strony",
           "met": "spełnione", "broken": "złamane", "open": "niesprawdzone", "unused": "nieobowiązkowe dodatki, nieużyte", "important": "Ważniejsze zasady (oznaczone „Najpoważniejsze” i „Ważne”)", "minor": "Pozostałe zasady",
           "all": "Wszystkie", "fixed": "Naprawione", "revealed": "Tego wcześniej nikt nie sprawdził (podstrona była zamknięta przed Google albo przed naszym programem, albo nie dało się tego zmierzyć): mogą być stare albo nowe", "new": "NOWE PROBLEMY", "left": "Zostało do zrobienia", "lost": "Tym razem niesprawdzone", "removed": "Zniknęło razem z podstroną lub funkcją", "more": "więcej", "rules": "zasady",
           "gone": "Podstrony, które zniknęły", "none": "brak", "unread": "Podstrony, których tym razem nie odczytano", "verdict": {"better": "Jest lepiej", "worse": "Coś się pogorszyło", "same": "Bez zmian", "mixed": "Częściowo lepiej, częściowo gorzej", "open": "Jeszcze nie wiadomo: nic nie jest naprawione ani gorsze, ale nie wszystko sprawdzono ponownie"},
           "sum": "{verdict}. Naprawione: {fixed}, zostało: {left}, nowe problemy: {new}, niesprawdzone ponownie: {lost}.",
           "later": "To wynik sprawdzenia samej strony. Czy Google pokazuje ją częściej, widać w Search Console po około 6 i 10 tygodniach od wgrania zmian (nowa strona: po 2, 4, 8, 12 i 26 tygodniach). Liczone są tylko wyświetlenia i kliknięcia w Google: zapytań i zamówień od klientów nikt nie liczy.",
           "counters": "Program nie wysyła danych do strony. Te adresy uznaliśmy za liczniki odwiedzin po przeczytaniu kodu; jeśli któryś przynosi treść, wynik nie jest pełny",
           "gaps": "Tych punktów nie dało się tym razem sprawdzić. To nie są wykryte błędy. Każda nazwa mówi, czego szukamy, a nie co znaleźliśmy: „Podstrona zwraca błąd” znaczy tu tylko, że nie wiemy, czy jakaś zwraca.",
           "redo": "Pomiar trzeba dokończyć, zanim ta karta będzie pełnym wynikiem. Powody są w ostatniej części.", "lh": "Lighthouse (Google), najsłabsza podstrona / średnia", "warn": "NIEPEŁNY POMIAR",
           "uneven": "Tylko jedna strona ma odpowiedzi oceniającego, więc obie pokazują sam wynik programu. Pełna karta wymaga odpowiedzi po obu stronach.",
           "severity": {"blocker": "Najpoważniejsze", "high": "Ważne", "medium": "Średnie", "low": "Drobne", "info": "Informacja"},
           "yours": "Czeka na Ciebie", "planned": "Wynik w Google sprawdzi się sam w terminach podanych na górze i pojawi się na tablicy „Czeka na Ciebie”. Gdy nie ma niezmienianych podstron do porównania, najlepsza odpowiedź to „jest lepiej”, a nie „to zasługa tej pracy”.", "off_page": "Zasady Google, których nie widać na żadnej stronie, więc program ich nie sprawdził: {n} (ustawienia na kontach Google, pliki z produktami, kupowane linki, przenosiny strony)", "after_live": "Zmiany są gotowe, ale na stronie jeszcze ich nie widać. Napisz do Claude: wgraj je na stronę. Od tego dnia liczy się czas do sprawdzenia wyniku w Google; samo sprawdzenie ruszy bez Ciebie.", "not_planned": "Nikt jeszcze nie sprawdzi, czy Google pokazuje stronę częściej. Napisz do Claude: „włącz późniejsze sprawdzanie tej strony w Google”. Jeśli brakuje do tego Twojego konta Google, Claude powie, co kliknąć.",
           "own_site": "Ustawienia strony (plik robots.txt) nie wpuszczają naszego programu na część podstron. To Twoja strona? Napisz do Claude: to moja strona, przeczytaj wszystkie podstrony.",
           "count_now": "Jedno możesz zrobić tylko Ty, jeśli to jeszcze nie zrobione: napisz do Claude, ile zapytań i zamówień przyszło przez 28 dni przed zmianą. Bez tej liczby nie da się ich potem porównać.",
           "launch": "To nowa strona, więc czas do sprawdzenia wyniku w Google liczy się od dnia, gdy Google może ją pokazywać; to ruszy samo. Strona nie jest jeszcze opublikowana albo jest ukryta przed Google? Napisz do Claude: otwórz stronę dla Google.",
           "rules_worse": "Zasady Google, które wcześniej były spełnione, a teraz nie są", "part_todo": "znaleziony błąd, zapytaj Claude jaki", "part_unseen": "Części SEO, których nikt nie sprawdził",
           "unasked": "Pytania kontrolne nie mają jeszcze odpowiedzi", "waiting": "Pytania bez przyjętej odpowiedzi",
           "note": "Zasada jest spełniona tylko wtedy, gdy pokazał to program albo przyjęty cytat ze strony. Niezdane pytanie liczy wszystkie swoje zasady jako złamane, więc jeden punkt z listy niżej to czasem kilka złamanych zasad w tabeli."},
}


def measured(report: dict, check: str) -> bool:
    gaps = {k.split(" ")[0] for k in [*report["unmeasured"], *report["partial"]]}
    return check in report["ran"] and check not in gaps


def rule_states(report: dict, types: set[str], questions: dict, result: dict | None) -> tuple[dict[str, str], dict[str, str]]:
    """(rule id -> state, the same without the findings). Rules that do not apply to this site are left out."""
    maps = review.read_json(REFERENCES / "rule-map.json")
    off = set(report["na"])
    states: dict[str, str] = {}
    scripted: dict[str, set[str]] = {r: set(c) for r, c in maps["scripted"].items()}
    for check, rules in site_audit.CROSS_PAGE_RULES.items():
        for rule in rules:
            scripted.setdefault(rule, set()).add(check)
    for rule, checks in scripted.items():
        live = [c for c in checks if c not in off]
        if live:
            states[rule] = MET if all(measured(report, c) for c in live) else OPEN
    for rule, props in maps["props"].items():
        if types & {p.split(".")[0] for p in props}:  # finding the type proves nothing unless its fields were checked
            states[rule] = MET if all(measured(report, c) for c in PROPERTY_CHECKS) else OPEN
    for qid, state in question_states(result).items():
        if state != "na":
            states |= dict.fromkeys(questions[qid]["rules"], QUESTION_STATE[state]) if qid in questions else {}
    asked = dict(states)
    for f in sorted(report["findings"], key=lambda f: f["id"] not in OPTIONAL):  # a real defect overrides an unused option
        if f["severity"] in COUNTED and f["id"] not in HINTS:
            states |= {r: UNUSED if f["id"] in OPTIONAL else BROKEN for r in f["rules"] if r.startswith("G-")}
    return states, asked


def same_rules(one: dict, other: dict) -> None:
    """A rule known only from a finding would vanish once it is fixed: give `other` the state its own run supports."""
    for rule, checks in one["finding_rules"].items():
        if rule not in other["rules"] and (live := [c for c in checks if c not in other["off"]]):
            state = MET if all(c in other["measured"] for c in live) else OPEN
            other["rules"][rule] = other["asked"][rule] = state
            other["severity"][rule] = one["severity"][rule]


def question_states(result: dict | None) -> dict[str, str]:
    return {row["id"]: state for state in (*QUESTION_STATE, "na") for row in (result or {}).get(state, [])}


def lighthouse(folder: Path) -> dict[str, dict]:
    scores: dict[str, list[tuple[float, str]]] = {}
    for f in sorted(folder.glob("*.json")):
        data = review.read_json(f)
        for name in LIGHTHOUSE:
            score = data.get("categories", {}).get(name, {}).get("score")
            if score is not None:
                scores.setdefault(name, []).append((round(score * 100), data.get("finalDisplayedUrl") or f.stem))
    return {n: {"lowest": min(v)[0], "page": min(v)[1], "average": round(sum(s for s, _ in v) / len(v)), "pages": len(v)} for n, v in scores.items()}


def has_answers(root: Path) -> bool:
    """a fresh sheet is a file full of empty verdicts: nobody has answered yet"""
    f = root / "answers.json"
    return f.exists() and any(a.get("verdict") for a in review.read_json(f).get("answers", {}).values())


def load(root: Path, asked_too: bool = True) -> dict:
    """asked_too=False leaves the reviewer's answers out: the program's checks alone"""
    snap = review.load_snapshot(root)
    raw, report = review.read_json(root / "snapshot.json"), review.read_json(root / "report.json")
    questions = review.load_questions(REFERENCES / "questions.json")
    answers = root / "answers.json"
    result = review.gate(snap, questions, *review.load_answers(answers), review.load_traces(REFERENCES / "question-traces.json")) if asked_too and answers.exists() else None
    severity = {r["id"]: r["severity"] for r in review.read_json(REFERENCES / "rules.json")}
    states, base = rule_states(report, set(review.with_kinds(raw["types"])), questions, result)
    asked = question_states(result)
    waiting = [row["id"] for row in (result or {}).get("open", []) if row["id"] in questions]
    given = review.load_answers(answers)[1] if waiting else {}
    advice = {row["id"]: row["detail"] for row in (result or {}).get("failed", [])}
    real = [f for f in report["findings"] if f["severity"] in COUNTED and f["id"] not in OPTIONAL | HINTS]
    finding_rules: dict[str, list[str]] = {}
    for f in real:
        for rule in f["rules"]:
            if rule.startswith("G-") and f["id"] not in finding_rules.setdefault(rule, []):
                finding_rules[rule].append(f["id"])
    checks = {f["id"] for f in real} | set(report["ran"])
    paths = [p["path"] for p in raw["pages"]]
    incomplete = result is None or result["missing"] or result["refused"] or result["unmeasured"] or report["problems"]
    return {"site": raw["base"], "created": raw.get("created", ""), "pages": sorted(paths), "found": sorted(p["path"] for p in raw["pages"] if p.get("indexable", True)),
            "rules": states, "asked": base, "finding_rules": finding_rules, "severity": {r: severity.get(r, "low") for r in states},
            "measured": sorted(c for c in checks if measured(report, c)), "off": sorted(report["na"]),
            "faults": [{"check": f["id"], "severity": f["severity"], "page": page, "text": f["message"]}
                       for f in real for page in f.get("pages") or [f["page"]]],
            "failed": {q: {"severity": questions[q]["severity"], "topic": questions[q]["topic"], "ask": questions[q]["ask"], "rules": questions[q]["rules"], "plain": advice.get(q, "")}
                       for q, s in asked.items() if s == "failed" and q in questions},
            "owner": [{"topic": questions[q]["topic"], "plain": given[q]["plain"].strip()} for q in waiting],
            "asked_state": asked, "gaps": {**report["unmeasured"], **report["partial"]}, "problems": list(report["problems"]),
            "known": sorted(checks | {k.split(" ")[0] for part in ("na", "unmeasured", "partial") for k in report[part]}),
            "wording": sorted(review.load_answers(answers)[0].get("wording") or {}) if result is not None else [],
            "blind": sorted(k.split(" ")[0] for k in report["unmeasured"]), "counters": list((raw.get("options") or {}).get("counters") or []),
            "barred": list(raw.get("barred") or []),
            "unanswered": [q for q, s in asked.items() if s not in ANSWERED and q not in waiting], "no_answers": result is None,
            "topics": {q: questions[q]["topic"] for q in asked if q in questions},
            "complete": not incomplete, "lighthouse": lighthouse(root / "lighthouse")}


def count(side: dict, important: bool | None) -> Counter:
    return Counter(state for rule, state in side["rules"].items() if important is None or (side["severity"][rule] in IMPORTANT) == important)


def by_place(side: dict) -> dict[tuple[str, str], list[dict]]:
    out: dict[tuple[str, str], list[dict]] = {}
    for f in side["faults"]:
        out.setdefault((f["check"], f["page"]), []).append(f)
    return out


def pair(old: list[dict], new: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Faults of one check on one page -> (gone, still there, new), told apart by what they say."""
    gone, left, rest = [], [], list(new)
    for f in old:
        says = _COUNTS.sub("#", f["text"])
        match = next((n for n in rest if _COUNTS.sub("#", n["text"]) == says), None)
        if match is None:
            gone.append(f)
        else:
            rest.remove(match)
            left.append(match)
    return gone, left, rest


def not_answered(before: dict, question: str) -> bool:
    """Nobody had an accepted answer then, or the question did not exist: what it finds now may be old."""
    state = before["asked_state"].get(question)
    return state not in (*ANSWERED, None) or (state is None and bool(before["wording"]) and question not in before["wording"])


def compare(before: dict, after: dict) -> dict:
    """Compared page by page. Fixed means: the same check ran again on that page and found nothing."""
    same_rules(before, after)
    same_rules(after, before)
    out: dict[str, list] = {k: [] for k in ("new", "lost", "fixed", "left", "removed")}
    a, b = by_place(before), by_place(after)
    vanished = set(before["pages"]) - set(after["pages"])
    for place, faults in a.items():
        gone, left, new = pair(faults, b.get(place, []))
        out["left"] += left
        out["new"] += new
        if place[1] in vanished:
            out["lost" if after["problems"] else "removed"] += gone  # a run with problems cannot tell a deleted page from an unread one
        elif place[0] in after["off"]:
            out["removed"] += gone
        else:
            out["fixed" if place[0] in after["measured"] else "lost"] += gone
    out["new"] += [f for place, faults in b.items() if place not in a for f in faults]
    for qid, q in before["failed"].items():
        state = after["asked_state"].get(qid)
        row = {"question": qid, **q}
        if state != "failed":
            out["fixed" if state == "passed" else "removed" if state in (None, "na") else "lost"].append(row)
    out["new"] += [{"question": i, **q} for i, q in after["failed"].items() if i not in before["failed"]]
    out["left"] += [{"question": i, **q} for i, q in after["failed"].items() if i in before["failed"]]
    shown_now = (set(before["pages"]) - set(before["found"])) & set(after["found"])  # most checks leave a hidden page alone, so its old faults come up only now
    shown_now |= set(before["barred"]) & set(after["pages"])  # known by name and not read then; a page nobody knew of may be a new one
    unknown = set(after["known"]) - set(before["known"]) if before["known"] else set()  # a check the program did not have then
    blind = (set(before["blind"]) | unknown) - {f["check"] for f in before["faults"]}  # not measured at all: what it finds now may have been there
    added = set(after["pages"]) - set(before["pages"])  # a page made since then had no old faults
    if before["problems"]:  # a run with problems cannot tell a page that was not there from one it did not read
        shown_now, added = shown_now | added, set()
    first_seen = [not_answered(before, f["question"]) if "question" in f else f.get("page") in shown_now or (f.get("check") in blind and f.get("page") not in added) for f in out["new"]]
    out["revealed"] = [f for f, first in zip(out["new"], first_seen, strict=True) if first]
    out["new"] = [f for f, first in zip(out["new"], first_seen, strict=True) if not first]
    asked_now = {r for f in out["revealed"] for r in f.get("rules", [])} - {r for k in ("new", "left") for f in out[k] for r in f.get("rules", [])}
    only_revealed = {f["check"] for f in out["revealed"] if "check" in f} - {f["check"] for f in out["new"] if "check" in f}
    # a rule that nobody had checked before either is not lost
    unchecked = [r for r, s in before["asked"].items() if s != OPEN and after["rules"].get(r) == OPEN]
    broke = [r for r, s in before["rules"].items() if s == MET and after["rules"].get(r) == BROKEN
             and not (r in asked_now and not set(after["finding_rules"].get(r, [])) - only_revealed)
             and (after["asked"].get(r) == BROKEN or not set(after["finding_rules"].get(r, [])) or set(after["finding_rules"][r]) - only_revealed)]
    missing = [p for p in before["found"] if p not in after["pages"]]
    return {**out, "lost_rules": unchecked, "newly_broken_rules": broke, "gone": [] if after["problems"] else missing,
            "unread": missing if after["problems"] else []}


def on_purpose(path: Path, diff: dict, after: dict) -> list[str]:
    """Pages a person removed: `/old/ -> /new/` (a page that was read) or `/old/ -> gone: reason`. Takes them off the list of lost pages."""
    rows = {}
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        old, _, new = (part.strip() for part in line.partition("->"))
        if old not in diff["gone"]:  # a line of earlier work: its new page may be gone again by now
            continue
        if not (new in after["pages"] or new.startswith("gone:") and len(new.split()) >= 4):
            raise ValueError(f"{path.name} line {n}: write '/old/ -> /new/' with a page that exists, or '/old/ -> gone: reason in three words or more'")
        rows[old] = new
    accepted = [f"{p} -> {rows[p]}" for p in diff["gone"] if p in rows]
    diff["gone"] = [p for p in diff["gone"] if p not in rows]
    return accepted


def lines(rows: list[dict], lang: str) -> list[str]:
    """One line per kind of fault, worst first, in words a site owner understands."""
    t, words = TEXT[lang], review.read_json(REFERENCES / "plain-words.json").get(lang, {"checks": {}, "topics": {}})
    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(r.get("question") or r["check"], []).append(r)
    out = []
    for name, group in sorted(groups.items(), key=lambda g: (min(SEVERITIES.index(r["severity"]) for r in g[1]), g[0])):
        first = group[0]
        mark = t["severity"][min((r["severity"] for r in group), key=SEVERITIES.index)]
        if "question" in first:
            topic = words["topics"].get(first["topic"], first["topic"])
            out.append(f"- **{mark}** {topic}: {first['plain'] or first['ask']}")
            continue
        pages = list(dict.fromkeys(r["page"] for r in group))
        more = f", +{len(pages) - SHOWN_PAGES} {t['more']}" if len(pages) > SHOWN_PAGES else ""
        text = words["checks"].get(name) or first["text"]
        out.append(f"- **{mark}** {text}: {', '.join(f'`{p}`' for p in pages[:SHOWN_PAGES])}{more}")
    return out


def cell(c: Counter) -> str:
    total = c[MET] + c[BROKEN] + c[OPEN]
    return f"{c[MET]} / {total} ({c[MET] * 100 // total}%)" if total else "-"


def table(sides: dict[str, dict], t: dict) -> list[str]:
    out = ["| | " + " | ".join(t[s] for s in sides) + " |", "|---|" + "---|" * len(sides)]
    out.append(f"| {t['pages']} | " + " | ".join(str(len(s["pages"])) for s in sides.values()) + " |")
    out.append(f"| {t['applies']} | " + " | ".join(str(len(s["rules"])) for s in sides.values()) + " |")
    for label, important in ((t["important"], True), (t["minor"], False), (t["all"], None)):
        out.append(f"| **{label}: {t['met']}** | " + " | ".join(cell(count(s, important)) for s in sides.values()) + " |")
        for state, name in ((BROKEN, t["broken"]), (OPEN, t["open"]), (UNUSED, t["unused"])):
            out.append(f"| {name} | " + " | ".join(str(count(s, important)[state]) for s in sides.values()) + " |")
    for name in LIGHTHOUSE:
        rows = [s["lighthouse"].get(name) for s in sides.values()]
        if any(rows):
            out.append(f"| {t['lh']}: {name} | " + " | ".join(f"{r['lowest']} / {r['average']}" if r else "-" for r in rows) + " |")
    return out


def plain_reason(why: str, lang: str) -> str:
    """The reason in the owner's words; a program sentence nobody translated yet never reaches the card."""
    words = review.read_json(REFERENCES / "plain-words.json").get(lang, {})
    said = re.sub(r'"(?:[^"\\]|\\.)*"', '""', why)  # an address of the site must not choose the sentence
    for pattern, text in words.get("reasons", []):
        if re.search(pattern, said):
            return text
    return words.get("other_reason", why)


def gap_lines(side: dict, lang: str) -> list[str]:
    """What was not checked, one line per reason; the ids are in scorecard.json."""
    t, words = TEXT[lang], review.read_json(REFERENCES / "plain-words.json").get(lang, {"checks": {}, "topics": {}})
    out = [f"- {plain_reason(x, lang)}" for x in side["problems"]]
    reasons: dict[str, list[str]] = {}
    for check, why in side["gaps"].items():
        name = check.split(" ")[0]
        reasons.setdefault(plain_reason(why, lang), []).append(words["checks"].get(name, name))
    out += [f"- {why} ({len(names)}): {'; '.join(names)}" for why, names in reasons.items()]
    if side["counters"]:
        out.append(f"- {t['counters']}: {review.one_line(', '.join(side['counters']), review.MAX_PLAIN)}")
    if side["no_answers"]:
        out.append(f"- {t['unasked']}")
    if side["unanswered"]:
        topics = Counter(words["topics"].get(side["topics"].get(q, q), side["topics"].get(q, q)) for q in side["unanswered"])
        out.append(f"- {t['waiting']} ({len(side['unanswered'])}): {', '.join(f'{name} {n}' for name, n in topics.most_common())}")
    return out


def summary(diff: dict, lang: str, todo: int = 0) -> str:
    """The result in one sentence; the numbers count kinds of fault, as the lists below do."""
    t = TEXT[lang]
    n = {k: len({r.get("question") or r["check"] for r in diff[k]}) for k in ("new", "lost", "fixed", "left", "revealed")}
    n["left"] += todo
    worse = bool(diff["new"] or diff["gone"] or diff["newly_broken_rules"])
    unsure = bool(diff["lost"] or diff["unread"] or diff["lost_rules"])
    verdict = "mixed" if worse and diff["fixed"] else "worse" if worse else "better" if diff["fixed"] else "open" if unsure else "same"
    why = [f" {t['gone']}: {len(diff['gone'])}."] if diff["gone"] else []
    if diff["newly_broken_rules"] and not diff["new"]:
        why.append(f" {t['rules_worse']}: {len(diff['newly_broken_rules'])}.")
    return t["sum"].format(verdict=t["verdict"][verdict], **n) + "".join(why) + (f" {t['revealed']} ({n['revealed']})." if n["revealed"] else "")


def owner_lines(side: dict, map_file: Path | None, later: str | None, lang: str) -> list[str]:
    """What only the owner can tell or do; the card is the one page he reads."""
    topics = review.read_json(REFERENCES / "plain-words.json").get(lang, {"topics": {}})["topics"]
    out = [f"- {topics.get(q['topic'], q['topic'])}: {q['plain']}" for q in side["owner"]]
    parts = review.read_json(map_file) if map_file else {}
    out += [f"- {review.one_line(e['plain'], review.MAX_PLAIN)}" for e in parts.values() if e.get("status") == "owner" and e.get("plain")]
    out += [f"- {review.one_line(e['ask'], review.MAX_PLAIN)}" for e in parts.values() if e.get("ask") and e.get("status") not in ("done", "na")]
    last = {"missing": "not_planned", "after-live": "after_live", "launch": "launch"}.get(later or "")
    told = parts.get("measurement") or {}
    counted = "enquiries before:" in str(told.get("evidence") or "").lower()  # other texts are not guessed at: to ask twice is better than never
    count = [f"- {TEXT[lang]['count_now']}"] if later and later != "launch" and not counted else []  # a new site has no days before
    barred = [f"- {TEXT[lang]['own_site']}"] if any("closes to this program" in x for x in side.get("problems", ())) else []
    return [*out, *barred, *([f"- {TEXT[lang][last]}"] if last else []), *count]


def todo_lines(map_file: Path | None, lang: str, since: str | None = None) -> list[str]:
    """Faults found outside the checks of the program (bought links, no page for a group of words): open work like any other fault."""
    parts = review.read_json(map_file) if map_file else {}
    names = review.read_json(REFERENCES / "plain-words.json").get(lang, TEXT[lang]).get("parts", {})
    return [f"- {names.get(n, n.replace('-', ' '))}: {review.one_line(e.get('plain') or TEXT[lang]['part_todo'], review.MAX_PLAIN)}" for n, e in parts.items() if e.get("status") == "todo" and str(e.get("checked") or "") >= (since or "")]


def part_lines(map_file: Path | None, lang: str, since: str | None = None) -> list[str]:
    """Parts of SEO nobody looked at or finished: the report knows only its own checks, and the owner reads only the card."""
    unseen = f"- {TEXT[lang]['off_page'].format(n=site_audit.off_page()[0])}"
    if not map_file:
        return [unseen]
    data, names = review.read_json(map_file), review.read_json(REFERENCES / "plain-words.json").get(lang, TEXT[lang]).get("parts", {})
    entries = {name: data.get(name) or {} for name in seo_map.parts()}
    status = {name: e.get("status") if str(e.get("checked") or "") >= (since or "") else "" for name, e in entries.items()}  # looked at before this work = nobody looked now
    groups = {"part_unseen": [n for n, s in status.items() if s not in ("done", "na", "owner", "todo")]}
    out = [f"- {TEXT[lang][key]} ({len(found)}): {'; '.join(names.get(n, n.replace('-', ' ')) for n in found)}" for key, found in groups.items() if found]
    return [*out, unseen]


def markdown(sides: dict[str, dict], diff: dict | None, lang: str, uneven: bool = False, yours: list[str] | None = None, planned: bool = False, parts: list[str] | None = None, todo: list[str] | None = None) -> str:
    t, todo = TEXT[lang], todo or []
    none = [f"- {t['none']}"]
    last = list(sides.values())[-1]
    dates = ", ".join(f"{t[name]}: {s['created'][:10]}" for name, s in sides.items() if s["created"])
    out = [f"# {t['title']}: {last['site']}", "", *([dates, ""] if dates else [])]
    if diff:
        out += [f"**{summary(diff, lang, len(todo))}**", ""]
    out += [t["later"], ""]
    for name, side in sides.items():
        if not side["complete"]:
            out += [f"**{t['warn']}** ({t[name]}). {t['redo']}", ""]
    out += [*([f"**{t['uneven']}**", ""] if uneven else []), *table(sides, t), "", t["note"]]
    yours = yours or []
    out += ["", f"## {t['yours']} ({len(yours)})", "", *(yours or none), *(["", t["planned"]] if planned else [])]
    if diff:
        body = {k: lines(diff[k], lang) for k in ("new", "revealed", "lost", "fixed", "left", "removed")}
        body["left"] += todo
        body["gone"] = [f"- `{p}`" for p in diff["gone"]]
        body["removed"] += [f"- `{review.one_line(row)}`" for row in diff.get("on_purpose", [])]
        if diff["newly_broken_rules"] and not diff["new"]:
            body["new"].append(f"- {t['rules']} ({len(diff['newly_broken_rules'])}): {', '.join(diff['newly_broken_rules'])}")
        if diff["unread"]:
            body["lost"].append(f"- {t['unread']} ({len(diff['unread'])}): {', '.join(f'`{p}`' for p in diff['unread'][:SHOWN_PAGES])}")
        if diff["lost_rules"]:
            body["lost"].append(f"- {t['rules']} ({len(diff['lost_rules'])}): {', '.join(diff['lost_rules'])}")
        for key in ("new", "gone", *(["revealed"] if body["revealed"] else []), "lost", "fixed", "left", "removed"):
            out += ["", f"## {t[key]} ({len(body[key])})", "", *(body[key] or none)]
    else:
        found = lines([*last["faults"], *({"question": i, **q} for i, q in last["failed"].items())], lang) + todo
        out += ["", f"## {t['left']} ({len(found)})", "", *(found or none)]
    gaps = (parts or []) + gap_lines(last, lang)
    return "\n".join([*out, "", f"## {t['open'].capitalize()}", "", *([t["gaps"], "", *gaps] if gaps else none)]) + "\n"


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(4, f"{self.prog}: error: {message}\n")


def main(argv: list[str] | None = None) -> int:
    p = Parser(description="Before/after SEO scorecard.")
    p.add_argument("--before", type=Path, required=True)
    p.add_argument("--after", type=Path)
    p.add_argument("--removed", type=Path, help="text file with the pages removed on purpose: /old/ -> /new/ or /old/ -> gone: reason")
    p.add_argument("--map", type=Path, help="seo-map.json: its parts with status owner go under 'Waiting for you', open ones under 'not checked'")
    p.add_argument("--since", help="the day this work began: parts of SEO looked at earlier count as not checked")
    p.add_argument("--later", choices=("planned", "after-live", "launch", "missing"), help="is a later look at Search Console planned? after-live: it starts when the owner has put the change on the site; launch: when Google may show the new site")
    p.add_argument("--out", type=Path)
    p.add_argument("--lang", choices=sorted(TEXT), default="pl")
    args = p.parse_args(argv)
    try:
        roots = {"before": args.before} | ({"after": args.after} if args.after else {})
        answered = {name for name, root in roots.items() if has_answers(root)}
        uneven = bool(answered) and answered != set(roots)  # answers on one side only: two different tests, not a change
        sides = {name: load(root, not uneven) for name, root in roots.items()}
        diff = compare(sides["before"], sides["after"]) if args.after else None
        if diff and args.removed:
            diff["on_purpose"] = on_purpose(args.removed, diff, sides["after"])
        newest = load(list(roots.values())[-1]) if uneven else list(sides.values())[-1]  # what waits for the owner does not depend on the other side
        out = args.out or (args.after or args.before) / "scorecard.md"
        for path in (out, out.with_suffix(".json")):
            if path.is_symlink():  # never write through a link
                path.unlink()
        out.write_text(markdown(sides, diff, args.lang, uneven, owner_lines(newest, args.map, args.later, args.lang), args.later == "planned", part_lines(args.map, args.lang, args.since), todo_lines(args.map, args.lang, args.since)), encoding="utf-8")
        out.with_suffix(".json").write_text(json.dumps({**sides, "diff": diff}, ensure_ascii=False, indent=1), encoding="utf-8")
    except (review.Broken, OSError, LookupError, TypeError, AttributeError, ValueError, RecursionError) as exc:
        print(f"scorecard: broken input: {exc!r}", file=sys.stderr)
        return 4
    print("\n".join([*([TEXT[args.lang]["uneven"]] if uneven else []), *table(sides, TEXT[args.lang])]))
    print(f"\n{out}")
    if diff and (diff["new"] or diff["gone"] or diff["unread"] or diff["lost"] or diff["lost_rules"] or diff["newly_broken_rules"]):
        return 2
    return 0 if all(s["complete"] for s in sides.values()) else 3


if __name__ == "__main__":
    sys.exit(main())
