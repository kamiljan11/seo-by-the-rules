#!/usr/bin/env python3
"""The SEO gate: one command, run again after every step; it knows where you are and says what comes next.

    gate.py --dist DIR --base URL                     built folder (the normal case)
    gate.py --site URL [--base URL] [--own-site] ...  running site
    gate.py ... --before                              the untouched site, at the start of each piece of work: faults are the result, not a stop;
                                                      the card for the owner compares with this round
    gate.py ... --new-round                           read the site again although nothing looks changed (running site after a deploy)

Files live in review/ (--review): seo-map.json, keywords.md and one folder per round, seo-1, seo-2, ...
Exit 0 only when everything is done; 3 done here, but somebody else has to act; 2 not done yet (the last line says what is next);
4 wrong command line, broken files, or stopped before the end.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import os
import re
import subprocess
import sys
import urllib.parse
from collections.abc import Iterator
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

try:
    import review
    import scorecard
    import seo_audit as sa
    import seo_map
    import site_audit
    import site_source
except ImportError as exc:
    print(f"gate.py: the skill is not complete, install it again (README.md): {exc}", file=sys.stderr)
    sys.exit(4)

WATCH = Path(os.environ.get("SEO_WATCH_TOOL", Path.home() / ".local/share/seo-watch/seo_watch.py"))
WATCH_TIMEOUT = 60
STALE_DAYS = 14      # Google's own numbers are 2-3 days late
FRESH_DAYS = 2  # pages of a running site read longer ago say nothing about the site today
DONE, NOT_YET, WAITS, BROKEN = 0, 2, 3, 4
SERIOUS = ("blocker", "high")
UNTOUCHED = "untouched"  # file in the round that was there before the work; holds the day the work began
FINISHED = "finished"  # empty file in the round that closed a piece of work


def say(word: str, text: str, code: int) -> int:
    print(f"\nSEO GATE: {word}. {text}", flush=True)
    return code


def rounds(folder: Path) -> list[int]:
    return sorted(int(m[1]) for p in folder.glob("seo-*") if p.is_dir() and (m := re.fullmatch(r"seo-([1-9]\d*)", p.name)))


def refuse_links(folder: Path) -> None:
    """The site's repository can bring its own rounds: this tool would write and delete through a link in one."""
    for snap in (folder / f"seo-{n}" for n in rounds(folder)):
        for path in (snap, *snap.iterdir()):
            if path.is_symlink():
                raise ValueError(f"{path} is a link, and this tool writes there. Delete the link and run this again")


def answered(snap: Path) -> bool:
    return (snap / "answers.json").is_file()


def start_of_work(folder: Path, known: list[int]) -> Path:
    """The round the owner compares with: the newest one read with --before, else the first one."""
    done = [folder / f"seo-{n}" for n in known if answered(folder / f"seo-{n}")]
    return next((snap for snap in reversed(done) if (snap / UNTOUCHED).is_file()), done[0])


def began(start: Path) -> str:
    """The day the work began, YYYY-MM-DD: an old round can be the start of new work."""
    mark = start / UNTOUCHED
    day = mark.read_text(encoding="utf-8").strip() if mark.is_file() else ""
    return day or review.read_json(start / "snapshot.json")["created"][:10]


def open_work(folder: Path) -> Path | None:
    """The marked start of work that no later round has finished."""
    known = rounds(folder)
    start = next((n for n in reversed(known) if (folder / f"seo-{n}" / UNTOUCHED).is_file()), None)
    if start is None or any((folder / f"seo-{n}" / FINISHED).is_file() for n in known if n >= start):
        return None
    return folder / f"seo-{start}"


def incomplete(snap: Path) -> bool:
    """Something in this round was not measured: a card that starts from it can never be complete."""
    return bool(review.read_json(snap / "report.json")["problems"])


def mark_start(snap: Path) -> None:
    """--before: this round is what the owner compares with, unless work is going on: then its start stays."""
    going_on = open_work(snap.parent)
    if going_on is None:
        (snap / UNTOUCHED).write_text(dt.datetime.now(tz=dt.UTC).date().isoformat(), encoding="utf-8")
        (snap / FINISHED).unlink(missing_ok=True)
    elif going_on != snap and incomplete(going_on) and not incomplete(snap):
        (snap / UNTOUCHED).write_text(dt.datetime.now(tz=dt.UTC).date().isoformat(), encoding="utf-8")  # first: the newest mark counts
        (going_on / UNTOUCHED).unlink()
        print(f"{going_on.name} was not measured in full, so the card now compares with {snap.name}. What was repaired between the two is not on the card")
    elif going_on != snap:
        print(f"The work that began with {going_on.name} is not finished, so the card still compares with {going_on.name}. "
              f"Is this a new piece of work? Delete {going_on / UNTOUCHED} and run this again")


def changed(snap: Path, a: argparse.Namespace) -> str:
    """Why the saved pages are not the site as it is now, or ''. A running site cannot be compared without reading it again."""
    saved = review.read_json(snap / "snapshot.json")
    base = site_source.origin_of(a.base or a.site)
    if saved.get("base") != base + "/":
        return f"the address changed: {review.one_line(saved.get('base'))} -> {base}/"
    if (saved.get("mode") == "dist") != bool(a.dist):
        return "the site is read in another way than in this round"
    options = saved.get("options") or {}
    if bool(options.get("preview")) != a.preview:
        return "--preview is used differently than in this round"
    if a.site and a.own_site and not options.get("own_site", True):
        return "--own-site was not used in this round, so pages closed to this program were not read"
    if list(a.load_from) != list(options.get("load_from") or []):
        return "--load-from is used differently than in this round"
    if list(a.counter) != list(options.get("counters") or []):
        return "--counter is used differently than in this round"
    if (a.limit or site_audit.PAGES_TO_READ) != options.get("limit", site_audit.PAGES_TO_READ):
        return "another --limit"
    if a.site and (age := (dt.datetime.now(tz=dt.UTC) - dt.datetime.fromisoformat(saved["created"])).days) > FRESH_DAYS:
        return f"the pages were read {age} days ago"
    if a.dist and saved.get("fingerprint") != site_source.DistSource(a.dist, a.base).fingerprint:
        return f"{a.dist} or the vercel.json beside it is not what this round was made from"
    return ""


def audit_args(a: argparse.Namespace, snap: Path) -> list[str]:
    out = ["--dist", a.dist] if a.dist else ["--site", a.site]
    out += ["--base", a.base] if a.base else []
    out += [f"--{name.replace('_', '-')}" for name in ("own_site", "allow_private", "preview") if getattr(a, name)]
    return [*out, *(["--limit", str(a.limit)] if a.limit else []), *(["--load-from", ",".join(a.load_from)] if a.load_from else []), *(["--counter", ",".join(a.counter)] if a.counter else []), "--out", str(snap), "--fail-on", "high"]


def read_site(a: argparse.Namespace, snap: Path, previous: Path | None) -> int:
    code = site_audit.main(audit_args(a, snap), stopped=BROKEN)
    if code == BROKEN:
        return code
    if code == WAITS and not (a.before and (snap / "snapshot.json").is_file()):
        return say("NOT DONE", "The site was not fully measured: repair what the NOT MEASURED lines name (a big site: --limit) and run this again", NOT_YET)
    if code == WAITS:
        print("\nThis round is incomplete. Repair what the NOT MEASURED lines name BEFORE you answer, then run this again with --new-round")
    if code and not a.before:
        return say("NOT DONE", f"Fix the high findings in {snap}/report.md, build, run this again", NOT_YET)
    if code := review.main(["sheet", "--snap", str(snap), *(["--previous", str(previous)] if previous else [])]):
        return code
    if a.before:
        mark_start(snap)
    return say("NOT DONE", f"Next: read {snap}/report.md, {snap}/off-page.md (rules no page shows: what applies goes into the map) and {snap}/review/, answer in {snap}/answers.json, run this again", NOT_YET)


def serious_left(snap: Path) -> int:
    return sum(f["severity"] in SERIOUS for f in review.read_json(snap / "report.json")["findings"])


def later_check(base: str, since: str) -> tuple[str, str]:
    """(word for the card, what is missing so that somebody comes back in a few weeks or ''). since = the day the work began: one log entry after it is enough."""
    if not WATCH.is_file():
        return "missing", "no seo-watch here: put the check dates of references/measurement.md in a calendar and say who looks"
    sites = review.read_json(WATCH.parent / "sites.json")
    host = urllib.parse.urlsplit(base).hostname
    name = next((k for k, v in sites.items() if urllib.parse.urlsplit(str(v.get("address"))).hostname == host), None)
    if name is None:
        return "missing", f"{host} is not in {WATCH.parent / 'sites.json'} (references/measurement.md, section 2): nobody will look whether this helped"
    try:
        done = subprocess.run([sys.executable, str(WATCH), "status", name], capture_output=True, text=True, timeout=WATCH_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return "missing", "seo-watch did not answer"
    if done.returncode:
        return "missing", f"seo-watch failed: {review.one_line(done.stderr)}"
    if off := re.match(r"SWITCHED OFF: (.+)", done.stdout):
        return "missing", f"seo-watch is switched off ({off[1]}): nobody will look until somebody switches it on"
    known = re.search(r"(?m)^\S.*: numbers up to (\d{4}-\d\d-\d\d)$", done.stdout)
    if known is None or known[1] < (dt.datetime.now(tz=dt.UTC).date() - dt.timedelta(days=STALE_DAYS)).isoformat():
        return "missing", f"Google has given seo-watch no fresh numbers for {name}: check that the property in sites.json is verified for the owner's account, then run `seo_watch.py daily` and `status {name}`"
    days = re.findall(r"(?m)^ +#\d+ \w+ (?:(\d{4}-\d\d-\d\d)|waits for the (?:(start)|change since (\d{4}-\d\d-\d\d)))", done.stdout)
    # an entry older than this work belongs to other work, also when it still waits; a site that has not started yet has one entry for everything
    if any(start for _, start, _ in days):
        return "launch", ""
    if any(waits >= since for _, _, waits in days if waits):
        return "after-live", ""
    if any(day >= since for day, _, _ in days):
        return "planned", ""
    return "missing", f"run now, it starts by itself when the change is on the site: seo_watch.py log {name} --what \"...\" --pages /... --control /... --when-live \"text only the new page has\" (new site: launch {name})"


def judge(snap: Path, start: Path, map_file: Path, a: argparse.Namespace) -> int:
    removed = map_file.parent / "removed.txt"
    saved = review.read_json(snap / "snapshot.json")
    word, later = later_check(saved["base"], began(start))
    parts = {"questions": review.main(["gate", "--snap", str(snap)]), "seo-map": seo_map.main(["check", str(map_file), "--since", began(start), "--first-round", start.name.removeprefix("seo-")]),
             "scorecard": scorecard.main(["--before", str(start), *(["--after", str(snap)] if start != snap else []), *(["--removed", str(removed)] if removed.is_file() else []), "--map", str(map_file), "--since", began(start), "--later", word, "--lang", a.lang, "--out", str(map_file.parent / "card.md")])}
    left = serious_left(snap)
    parts["audit"] = NOT_YET if left else DONE
    parts["later check"] = WAITS if later else DONE
    print("\n" + ", ".join(f"{name} {code}" for name, code in parts.items()))
    if later:
        print(f"WAITS later check: {later}")
    codes = set(parts.values())
    if BROKEN in codes:
        return say("BROKEN", "See the error above", BROKEN)
    if codes - {DONE, WAITS}:
        if review.read_json(snap / "report.json").get("problems"):
            return say("NOT DONE", "The site was not fully measured: repair what the NOT MEASURED lines name, then run this with --new-round", NOT_YET)
        again = "build and run this again" if a.dist else "deploy it and run this with --new-round"
        open_parts = ", ".join(name for name, code in parts.items() if code not in (DONE, WAITS))
        return say("NOT DONE", f"Open: {open_parts}{f' ({left} high findings)' if left else ''}. After a fix {again}. Only an audit was asked for? It is complete when QUESTIONS FINISHED and MAP FINISHED both say yes", NOT_YET)
    if not a.before:
        (snap / FINISHED).touch()
    rest = open_points(snap)
    if WAITS in codes:
        return say("DONE HERE, WAITS", "; ".join(["Name what waits: " + ", ".join(n for n, c in parts.items() if c == WAITS), *rest]), WAITS)
    return say("DONE", "; ".join(["The work of this round is complete", *rest]) if rest else "Everything this run checks is in order", DONE)


def open_points(snap: Path) -> list[str]:
    """What the last line has to name although it does not keep the gate closed."""
    report = review.read_json(snap / "report.json")
    medium = sum(f["severity"] == "medium" for f in report["findings"])
    reasons = [(name.split(" ")[0], str(why)) for name, why in [*report["unmeasured"].items(), *report["partial"].items()]]
    unseen = len({name for name, why in reasons if not why.startswith((site_audit.NO_SERVER, site_audit.NOT_ASKED))})
    live = len({name for name, why in reasons if why.startswith(site_audit.NO_SERVER)})
    speed = "performance" in scorecard.lighthouse(snap / "lighthouse")  # a failed run leaves a file without a score
    return [*([f"{medium} medium findings stay open: fix them, or tell the owner why not"] if medium else []),
            *([f"{unseen} checks could not be measured, or only in part: read \"Not measured\" in report.md, repair what you can, tell the owner the rest"] if unseen else []),
            *([f"{live} checks need the running site: after the deploy run this with --site and --new-round, and seo_audit.py URL --bot-access --own-site"] if live else []),
            *([] if speed else [f"speed was not measured: put Lighthouse results into {snap}/lighthouse (references/measurement.md, section 1) and run this again"])]


def step(a: argparse.Namespace) -> int:
    map_file = a.review / "seo-map.json"
    if not map_file.exists():
        if code := seo_map.main(["init", str(map_file)]):
            return code
        if not a.before:
            return say("NOT DONE", f"Next: write {a.review}/keywords.md (references/seo-map.md), then titles and texts, then run this again", NOT_YET)
    if not a.before and (why := seo_map.keywords_problem(a.review / "keywords.md")):
        return say("NOT DONE", f"{why}. Keywords come before titles and texts", NOT_YET)
    known = rounds(a.review)
    last = known[-1] if known else 1
    snap = a.review / f"seo-{last}"
    if answered(snap):
        why = "asked for with --new-round" if a.new_round else changed(snap, a)
        if not why:
            if not a.dist:
                print(f"Judging the pages read on {review.read_json(snap / 'snapshot.json')['created'][:10]}; deployed since? Run with --new-round")
            if a.before:
                mark_start(snap)
            return judge(snap, start_of_work(a.review, known), map_file, a)
        last += 1
        print(f"New round seo-{last}: {why}", flush=True)
    previous = next((a.review / f"seo-{n}" for n in reversed(known) if n < last and answered(a.review / f"seo-{n}")), None)
    return read_site(a, a.review / f"seo-{last}", previous)


@contextlib.contextmanager
def alone(folder: Path) -> Iterator[None]:
    """Two runs at once would write one round from two builds."""
    folder.mkdir(parents=True, exist_ok=True)
    if fcntl is None:  # Windows
        yield
        return
    handle = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"another run works in {folder}: wait for it, or give this one its own --review") from None
        yield
    finally:
        os.close(handle)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    ap = sa.ArgParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    where = ap.add_mutually_exclusive_group(required=True)
    where.add_argument("--dist", help="folder with the built site (needs --base)")
    where.add_argument("--site", help="address of a running site")
    ap.add_argument("--base", help="public address of the site (https://...)")
    ap.add_argument("--review", type=Path, default=Path("review"), help="folder of the map, the keywords and the rounds (default review)")
    ap.add_argument("--lang", choices=sorted(scorecard.TEXT), default="pl", help="language of the card for the owner (review/card.md)")
    ap.add_argument("--limit", type=int, help="most pages to read, see site_audit.py")
    ap.add_argument("--load-from", type=site_audit.hosts_named, default=(), metavar="HOST[,HOST]", help="other sites the pages may load parts from, see site_audit.py")
    ap.add_argument("--counter", type=site_audit.counters_named, default=(), metavar="PATH[,PATH]", help="paths of the site that only count visits, see site_audit.py")
    for name, text in (("own-site", "your own or a client's site"), ("allow-private", "allow localhost"), ("preview", "noindexed on purpose"),
                       ("before", "the untouched site: go on with faults, without keywords"), ("new-round", "read the site again")):
        ap.add_argument(f"--{name}", action="store_true", help=text)
    a = ap.parse_args(argv)
    if a.dist and not a.base:
        ap.error("--dist needs --base (the public address)")
    return a


def _main(argv: list[str] | None) -> int:
    a = parse_args(argv)
    try:
        with alone(a.review):
            refuse_links(a.review)
            return step(a)
    except (review.Broken, OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        print(f"gate.py: broken input: {review.one_line(repr(exc), 400)}", file=sys.stderr)
        return BROKEN


def main(argv: list[str] | None = None) -> int:
    return sa.guarded(lambda: _main(argv), stopped=BROKEN)  # 3 would say that all work here is done


if __name__ == "__main__":
    sys.exit(main())
