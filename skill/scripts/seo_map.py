#!/usr/bin/env python3
"""Keeps an SEO job honest about its scope: every part of references/seo-map.md needs a status with evidence.

    seo_map.py init  FILE            write an empty seo-map.json (never overwrites)
    seo_map.py check FILE [--since YYYY-MM-DD] [--first-round N]
                                     exit 0 all parts settled; 2 a part missing, without evidence or still todo;
                                     3 only owner or unmeasured parts open; 4 wrong command line, file or map broken, stopped, unexpected error

"done" must point to something another person can open or look up: a file next to the map (path relative to it), a URL,
or a number with "source: NAME, YYYY-MM-DD".
"checked" is the day somebody looked at the part. With --since (the gate passes the day the work began) an older day is not accepted, nor is
evidence from a round before --first-round: a map of the last work says nothing about the site today.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from os.path import isfile, samefile
from pathlib import Path

import review
import seo_audit as sa

MAP = Path(__file__).resolve().parent.parent / "references" / "seo-map.md"
STATUSES = ("done", "todo", "na", "owner", "unmeasured")
MIN_EVIDENCE = 20
STILL_TO_DO = ": still to do: "
# Skipping these would make "SEO done" untrue for any site, so "na" is refused.
CORE = ("goal", "keywords", "page-map", "crawl-index", "urls", "on-page", "content", "speed-mobile", "safety", "measurement")
URL = re.compile(r"https?://[\w-]+(\.[\w-]+)+")
TOKEN = re.compile(r"[^\s,;:()\[\]\"'`<>|]+")
SOURCE = re.compile(r"(?i)\b(?:source|źródło)\s*:\s*([^\n;)]+)")
ROUND = re.compile(r"\bseo-([1-9]\d*)/")
# keywords.md: how each column of references/seo-map.md may start (English or Polish)
COLUMNS = (("group", "grupa"), ("queries", "zapytania"), ("what they want", "czego chcą"), ("page", "strona"),
           ("main words", "główne słowa"), ("gap", "luka"))


class Broken(Exception):
    pass


def parts() -> list[str]:
    found = re.findall(r"^\| \d+ \| ([a-z-]+) \|", MAP.read_text(encoding="utf-8"), re.MULTILINE)
    if len(found) < len(CORE) or set(CORE) - set(found):
        raise Broken(f"{MAP.name}: the table of parts cannot be read")
    return found


def load(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
        raise Broken("expected an object of parts")
    return data


def points_to_file(text: str, map_file: Path) -> bool:
    """A file that exists, is not empty and is not the map itself; the path is relative to the map."""
    for token in TOKEN.findall(text):
        path = map_file.parent / token.rstrip(".")
        if not token.startswith(("/", "~")) and isfile(path) and path.stat().st_size and not (isfile(map_file) and samefile(path, map_file)):
            return True
    return False


def dated_number(text: str) -> bool:
    """A number outside the source note, and in the note a name and a real date: "1900 a month (source: DataForSEO, 2026-12-30)"."""
    note = SOURCE.search(text)
    name = review.without_date(note[1]) if note else None
    return bool(note and name and re.search(r"[^\W\d_]{2,}", name) and re.search(r"\d", text[:note.start()] + text[note.end():]))


def cells(row: str) -> list[str]:
    return [c.strip() for c in row.strip().removeprefix("|").removesuffix("|").split("|")]


def keywords_problem(table: Path) -> str | None:
    """keywords.md needs the documented columns and one row that says something."""
    if not table.is_file():
        return f"write {table}: the table and an example are in references/seo-map.md, 'keywords.md (parts 2 and 3, required)'"
    rows = [cells(r) for r in table.read_text(encoding="utf-8").splitlines() if r.lstrip().startswith("|")]
    head = next((i for i, row in enumerate(rows) if len(row) >= len(COLUMNS)
                 and all(c.lower().startswith(names) for c, names in zip(row, COLUMNS, strict=False))), None)
    if head is None:
        return "keywords.md lacks the table Group | Queries (volume, source, date) | What they want | Page (one) | Main words | Gap"
    filled = [row for row in rows[head + 1:] if len(row) >= len(COLUMNS) and row[5] and all(re.search(r"[\w/]", c) for c in row[:5])]
    return None if filled else "keywords.md has no filled row (every column needs a value, Gap may be '-')"


def looked_at(entry: dict, since: str | None, first_round: int) -> str | None:
    """Why this entry does not speak about the site of the present work."""
    if since is None:
        return None
    try:
        day = dt.date.fromisoformat(str(entry.get("checked") or ""))
    except ValueError:
        return "'checked' needs the day somebody looked at this part (YYYY-MM-DD)"
    if day < dt.date.fromisoformat(since):
        return f"checked on {day}, before this work began ({since}): look again, then change the day"
    if day > dt.datetime.now(tz=dt.UTC).date() + dt.timedelta(days=1):
        return f"checked on {day}, a day that has not come yet"
    old = [m[0].rstrip("/") for m in ROUND.finditer(str(entry.get("evidence"))) if int(m[1]) < first_round]
    return f"the evidence is from {old[0]}, a round before this work" if old else None


def problems(data: dict, names: list[str], map_file: Path, since: str | None = None, first_round: int = 1) -> tuple[list[str], list[str]]:
    bad = [f"{name}: unknown part" for name in data if name not in names]
    waiting: list[str] = []
    seen: dict[str, str] = {}
    for name in names:
        entry = data.get(name) or {}
        status, evidence = entry.get("status"), str(entry.get("evidence") or "").strip()
        if status not in STATUSES:
            bad.append(f"{name}: no status ({' / '.join(STATUSES)})")
        elif len(evidence) < MIN_EVIDENCE:
            bad.append(f"{name}: evidence missing or too short")
        elif evidence in seen:
            bad.append(f"{name}: same evidence as {seen[evidence]}")
        elif status == "na" and name in CORE:
            bad.append(f"{name}: applies to every site, 'na' is not accepted")
        elif (old := looked_at(entry, since, first_round)):
            bad.append(f"{name}: {old}")
        elif entry.get("ask") is not None and (why := review.plain_problem(str(entry["ask"]), "'ask' is a question for the owner, in his language")):
            bad.append(f"{name}: {why}")
        elif status == "todo":
            why = review.plain_problem(str(entry.get("plain") or ""), "'todo' needs 'plain': what is wrong, in the owner's language")
            bad.append(f"{name}: {why}" if why else f"{name}{STILL_TO_DO}{evidence}")
        elif status == "done" and not (URL.search(evidence) or points_to_file(evidence, map_file) or dated_number(evidence)):
            bad.append(f"{name}: 'done' needs something to check: a file that exists (path relative to this map), a URL, "
                       "or a number with (source: NAME, YYYY-MM-DD)")
        elif status == "owner" and (why := review.plain_problem(str(entry.get("plain") or ""), "'owner' needs 'plain': what the owner has to do or tell, in his language")):
            bad.append(f"{name}: {why}")
        elif status in ("owner", "unmeasured"):
            waiting.append(f"{name} ({status}): {evidence}")
        if evidence:
            seen.setdefault(evidence, name)
    if any((data.get(n) or {}).get("status") == "done" for n in ("keywords", "page-map")):
        problem = keywords_problem(map_file.parent / "keywords.md")
        if problem:
            bad.append(f"keywords: {problem}")
    return bad, waiting


def main(argv: list[str] | None = None) -> int:
    return sa.guarded(lambda: _main(argv), stopped=4)  # 3 = waits for the owner


def _main(argv: list[str] | None) -> int:
    parser = sa.ArgParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("init", "check"))
    parser.add_argument("file", type=Path)
    parser.add_argument("--since", help="the day this work began: parts checked earlier are open again")
    parser.add_argument("--first-round", type=int, default=1, help="number of the round this work began with")
    args = parser.parse_args(argv)
    try:
        names = parts()
        if args.command == "init":
            args.file.parent.mkdir(parents=True, exist_ok=True)
            with args.file.open("x", encoding="utf-8") as out:
                json.dump({n: {"status": "", "checked": "", "evidence": ""} for n in names}, out, indent=2)
            print(f"{args.file}: {len(names)} parts to settle")
            return 0
        bad, waiting = problems(load(args.file), names, args.file, args.since, args.first_round)
    except (Broken, OSError, ValueError) as exc:
        print(f"seo_map.py: {exc}", file=sys.stderr)
        return 4
    for line in bad:
        print(f"OPEN  {line}")
    for line in waiting:
        print(f"WAITS {line}")
    print(f"{len(names)} parts, {len(bad)} open, {len(waiting)} waiting")
    print(f"MAP FINISHED: {'yes' if all(STILL_TO_DO in line for line in bad) else 'NO'} (every part has a status with evidence; 'todo' counts)")
    return 2 if bad else 3 if waiting else 0


if __name__ == "__main__":
    sys.exit(main())
