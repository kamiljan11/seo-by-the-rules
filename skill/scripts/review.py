#!/usr/bin/env python3
"""Review sheet and evidence gate for the SEO audit (DESIGN-v3.md, "review.py").

    review.py sheet --snap SNAP [--previous OLD_SNAP] [--feature X ...] [--no-feature X=reason ...]
    review.py gate  --snap SNAP [--answers F] [--json]

Gate exit codes: 0 every applicable question answered with evidence that holds and no "fail";
2 something fails, is missing or is refused, or the audit itself could not measure the site (NOT MEASURED lines);
3 only questions for the owner or for the live server are open; 4 wrong command line, broken input, stopped or an unexpected error.
Page text is untrusted data: it is only matched and quoted.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import cpu_limit
import overview
import schema_check
import seo_audit as sa

REFERENCES = Path(__file__).resolve().parent.parent / "references"
DESIGN = Path(__file__).resolve().parent.parent / "DESIGN-v3.md"

MAX_PAGES = 8
MAX_ODD = 4
# which markup shows whether a page with the feature is built like its siblings
FEATURE_TYPES = {"ecommerce": {"Product", "Offer", "AggregateOffer"}, "reviews-content": {"Review", "AggregateRating"},
                 "dates-shown": {"Article", "BlogPosting", "NewsArticle", "Recipe"}, "article": {"Article", "BlogPosting", "NewsArticle"},
                 "recipes": {"Recipe"}, "video": {"VideoObject"}, "events": {"Event"}, "jobs": {"JobPosting"}}
NUMBERISH = re.compile(r"[\d\s.,:+-]+")
URLISH = re.compile(r"(?i)https?://|/")
MEMORY = 4 * 1024**3  # bytes for one sheet or one gate
WORK_SECONDS = 600.0  # computing time of one sheet or one gate
MIN_QUOTE = 12
MIN_FILE_QUOTE = 8
MIN_BATCH = 8  # topics with fewer questions share a file
MAX_BATCH = 25
ABSORBING_QUOTE = 30
MIN_PASS_PAGES = 3
MIN_REASON = 20
MAX_PLAIN = 200
# what a site owner cannot read: file names (not robots.txt and sitemap.xml), paths, tags, calls, commit numbers, ids of rules and questions
CODE = re.compile(r"`|</?\w|\w\(\)|\b(?:src|content|scripts|public)/\w|\b(?!robots\.|sitemap\.)[\w-]+\.(?:tsx?|jsx?|mjs|py|html?|css|json|md|php|vue|txt|xml|ya?ml)\b"
                  r"|\b(?=[a-f]*\d)(?=\d*[a-f])[0-9a-f]{7,40}\b|\b[GQ]-[A-Z]{2}")
MAX_SAME_SET = 3
MAX_SAME_QUOTE = 8
MAX_SAME_REASON = 5
HINT_OVERRIDE_NOTE = 40
REGEX_TIMEOUT = 10.0
SERIOUS = ("high", "medium")
VERDICTS = ("pass", "fail", "na")
CHANGED_QUESTION = "the question has changed since it was answered"
ANSWER_KEYS = ("verdict", "evidence", "note", "fix", "plain")
EVIDENCE_KINDS = ("quote", "absence", "owner")
SCOPES = ("page", "site", "owner")

# Runs in a separate interpreter so that a catastrophic pattern can be killed.
REGEX_WORKER = r"""
import json, re, sys
job = json.load(sys.stdin)
try:
    rx = re.compile(job["pattern"], re.IGNORECASE)
except (re.error, OverflowError, RecursionError) as exc:
    print(json.dumps({"error": str(exc)}))
    raise SystemExit(0)
out = {"control": bool(rx.search(job["control"])) if job["control"] else False, "count": 0, "hits": []}
for path, text in job["docs"]:
    match = rx.search(text)
    if match:
        out["count"] += 1
        if len(out["hits"]) < 5:
            out["hits"].append([path, text[max(0, match.start() - 30):match.end() + 30][:160]])
print(json.dumps(out))
"""


class Broken(Exception):
    """Questions, rules, answers file or snapshot cannot be used (exit 4)."""


class Usage(Exception):
    """Wrong command line (exit 4)."""


# ---------------------------------------------------------------- loading

def normalise(text: str) -> str:
    """Entity, unicode and whitespace normalisation used on both quotes and documents."""
    return " ".join(unicodedata.normalize("NFC", html.unescape(text)).split())


def one_line(text: object, limit: int = 160) -> str:
    """Untrusted text made safe for a terminal line."""
    return sa.message(text, limit)


def read_json(path: Path) -> Any:
    def unique(pairs: list[tuple[str, object]]) -> dict:
        keys = Counter(k for k, _ in pairs)
        doubled = [k for k, n in keys.items() if n > 1]
        if doubled:
            raise Broken(f"{path.name}: duplicate key {one_line(doubled[0], 40)!r}")
        return dict(pairs)

    try:
        return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise Broken(f"cannot read {path}: {exc}") from exc


def feature_vocabulary() -> set[str]:
    """The names listed in DESIGN-v3.md. An empty list would turn every valid name into "unknown", so it is an error."""
    try:
        section = DESIGN.read_text(encoding="utf-8").split("\n## Feature vocabulary")[1]
    except (OSError, IndexError) as exc:
        raise Broken(f"{DESIGN}: the section 'Feature vocabulary' cannot be read") from exc
    body = section.partition("\n")[2].split("\n\n")[0].split("\n#")[0].replace("\n", " ")
    names = {f.strip() for f in body.split(",") if f.strip()}
    if not names:
        raise Broken(f"{DESIGN}: the section 'Feature vocabulary' is empty")
    return names


def check_question(q: object) -> dict:
    if not isinstance(q, dict):
        raise Broken("a question is not an object")
    for key in ("id", "topic", "scope", "when", "ask", "evidence", "severity"):
        if not isinstance(q.get(key), str) or not q[key]:
            raise Broken(f"question {one_line(q.get('id'), 40)}: field {key!r} missing")
    if q["scope"] not in SCOPES or q["evidence"] not in EVIDENCE_KINDS:
        raise Broken(f"question {q['id']}: unknown scope or evidence type")
    if not (q["when"] == "always" or q["when"].startswith(("feature:", "schema:"))):
        raise Broken(f"question {q['id']}: unknown condition {q['when']!r}")
    if not isinstance(q.get("rules"), list) or not q["rules"]:
        raise Broken(f"question {q['id']}: no rules")
    return q


def load_questions(path: Path) -> dict[str, dict]:
    data = read_json(path)
    items = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        raise Broken(f"{path}: no questions")
    out: dict[str, dict] = {}
    for item in items:
        q = check_question(item)
        if q["id"] in out:
            raise Broken(f"{path}: duplicate question id {q['id']}")
        out[q["id"]] = q
    return out


def load_rule_map(path: Path) -> dict[str, set[str]] | None:
    """Rule ids decided by script / props / declared not applicable. None when there is no file."""
    if not path.exists():
        return None
    data = read_json(path)
    if not isinstance(data, dict):
        raise Broken(f"{path}: not an object")
    groups: dict[str, set[str]] = {"script": set(), "props": set(), "na": set()}
    aliases = {"scripted": "script", "script": "script", "props": "props", "na": "na"}
    if any(k in data for k in aliases):
        for key, group in aliases.items():
            groups[group] |= set(data.get(key) or [])
        return groups
    for rule, value in (data.get("rules") or data).items():
        kind = value
        if isinstance(value, dict):
            kind = value.get("by") or value.get("route") or value.get("kind") or next(iter(value), "")
        if str(kind) in aliases:
            groups[aliases[str(kind)]].add(rule)
    return groups


@dataclass
class Snapshot:
    root: Path
    pages: list[dict]
    files: dict[str, str]
    features: dict[str, str]
    types: list[str]
    findings: list[dict]
    sha: str
    live: bool = True
    problems: list[str] = field(default_factory=list)  # what site_audit.py could not measure
    cache: dict[str, str] = field(default_factory=dict)

    def read(self, rel: str) -> str:
        if rel not in self.cache:
            path = (self.root / rel).resolve()
            if not path.is_relative_to(self.root.resolve()):
                raise Broken(f"snapshot path leaves the snapshot: {one_line(rel)}")
            try:
                self.cache[rel] = path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                raise Broken(f"snapshot file missing: {one_line(rel)}") from exc
        return self.cache[rel]

    def page(self, path: str) -> dict | None:
        return next((p for p in self.pages if p["path"] == path), None)

    def docs(self, page: dict) -> list[str]:
        return [self.read(page[k]) for k in ("html", "rendered", "text") if page.get(k)]


def measured_live(data: dict) -> bool:
    """False for a built folder or a local server: TLS, host variants, caching and field speed do not exist there."""
    source, base = str(data.get("source") or ""), str(data.get("base") or "")
    return data.get("mode") != "dist" and (not source.startswith("http") or source.rstrip("/") == base.rstrip("/"))


KINDS = (
    (schema_check.ORG_TYPES, "Organization"), (schema_check.LOCAL_TYPES, "LocalBusiness"),
    (frozenset(t for t in schema_check.KNOWN_TYPES if t.endswith("Article")), "Article"),
    (frozenset(t for t in schema_check.KNOWN_TYPES if t.endswith("Event")) - {"DeliveryEvent", "PublicationEvent", "BroadcastEvent", "SuperEvent"} | {"Festival"}, "Event"),
)


def with_kinds(types: list[str]) -> list[str]:
    """A Dentist is a LocalBusiness and an Organization: questions about the wider type concern it too."""
    return sorted({*types, *(kind for members, kind in KINDS if members & set(types))})


def load_snapshot(root: Path) -> Snapshot:
    data = read_json(root / "snapshot.json")
    report = read_json(root / "report.json")
    try:
        pages = list(data["pages"])
        if not pages or not all(isinstance(p["path"], str) and p["html"] for p in pages):
            raise Broken("snapshot.json: no pages, or a page without path/html")
        problems = report.get("problems") or []
        if not isinstance(problems, list):
            raise Broken("report.json: 'problems' is not a list")
        raw = json.dumps(pages, sort_keys=True, ensure_ascii=False).encode()
        for page in pages:
            page["types"] = with_kinds(page.get("types") or [])
        return Snapshot(
            root=root, pages=pages, files=dict(data.get("files") or {}),
            features=dict(data.get("features") or {}), types=with_kinds(data.get("types") or []),
            findings=list(report["findings"]), sha=hashlib.sha256(raw).hexdigest(),
            live=measured_live(data), problems=[str(p) for p in problems],
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise Broken(f"snapshot.json or report.json has the wrong shape: {exc!r}") from exc


# ---------------------------------------------------------------- applicability and pages

def applies(q: dict, snap: Snapshot, added: set[str], off: set[str]) -> str | None:
    """Why the question applies, or None."""
    when = q["when"]
    if when == "always":
        return "applies to every site"
    kind, _, value = when.partition(":")
    if kind == "schema":
        found = [t for t in value.split(",") if t in snap.types]
        return f"structured data type found: {', '.join(found)}" if found else None
    if value in off:
        return None
    if value in snap.features:
        return f"feature '{value}' detected: {one_line(snap.features[value])}"
    return f"feature '{value}' declared with --feature" if value in added else None


def load_traces(path: Path) -> dict[str, dict]:
    """Questions about one named property or tool: asked only when that name occurs anywhere in the saved site."""
    return read_json(path) if path.exists() else {}


def without_trace(applicable: dict[str, str], traces: dict[str, dict], snap: Snapshot) -> dict[str, str]:
    """{question id: what was looked for} for questions whose subject does not occur. A broken pattern never removes a question."""
    out = {}
    for qid, t in traces.items():
        if qid in applicable:
            found = run_regex(t["regex"], t["control"], snap)
            if "error" not in found and found["control"] and not found["count"]:
                out[qid] = t["what"]
    return out


def page_keys(page: dict) -> set[str]:
    path = page["path"].strip("/")
    section = path.split("/")[0] if "/" in path else ""
    return {f"section:{section}"} | {f"type:{t}" for t in page.get("types") or []}


def question_pages(q: dict, snap: Snapshot) -> list[dict]:
    """The pages the question is about: those with the feature or the markup it names."""
    pool = [p for p in snap.pages if p.get("status", 200) == 200] or snap.pages
    kind, _, value = q["when"].partition(":")
    if kind == "schema":
        pool = [p for p in pool if set(value.split(",")) & set(p.get("types") or [])] or pool
    elif kind == "feature":
        pool = [p for p in pool if value in (p.get("features") or [])] or pool
    return sorted(pool, key=lambda p: (p["path"] != "/", p["path"]))


def value_shape(value: object, prefix: str, out: set[str]) -> None:
    """Which properties are there, how many values, what kind of value; never the value itself."""
    if isinstance(value, dict):
        for key, inner in value.items():
            value_shape(inner, f"{prefix}.{key}", out)
    elif isinstance(value, list):
        out.add(f"{prefix}[{'many' if len(value) > 1 else len(value)}]")
        for inner in value:
            if isinstance(inner, dict):  # one item without a property differs even when its neighbours have it
                out.add(f"{prefix}[]{{{','.join(sorted(inner))}}}")
            value_shape(inner, f"{prefix}[]", out)
    else:
        text = str(value).strip()
        kind = "empty" if not text else "number" if NUMBERISH.fullmatch(text) else "url" if URLISH.match(text) else "text"
        out.add(f"{prefix}={kind}")


def nodes_of(data: object, wanted: set[str]) -> list[dict]:
    if isinstance(data, list):
        return [n for item in data for n in nodes_of(item, wanted)]
    if not isinstance(data, dict):
        return []
    kinds = data.get("@type")
    kinds = {str(k).rsplit("/", 1)[-1] for k in (kinds if isinstance(kinds, list) else [kinds])}
    return ([data] if kinds & wanted else []) + [n for v in data.values() for n in nodes_of(v, wanted)]


def json_ld(page_html: str) -> Iterator[str]:
    """Each script is looked at once: a pattern over the whole page takes hours on a page made for that."""
    for part in re.split(r"(?i)<script\b", page_html)[1:]:
        tag, _, rest = part.partition(">")
        if "application/ld+json" in tag.lower():
            yield re.split(r"(?i)</script", rest, maxsplit=1)[0]


def markup_shape(page: dict, wanted: set[str], snap: Snapshot) -> frozenset[str]:
    out: set[str] = set()
    for block in json_ld(snap.read(page["html"])):
        try:
            for node in nodes_of(json.loads(block), wanted):
                value_shape(node, "", out)
        except (ValueError, RecursionError):
            out.add("unreadable")
    return frozenset(out)


def unusual_pages(q: dict, pool: list[dict], snap: Snapshot) -> list[dict]:
    """Pages whose markup is built differently from most of the others: a single broken page is one of these."""
    kind, _, value = q["when"].partition(":")
    wanted = set(value.split(",")) if kind == "schema" else FEATURE_TYPES.get(value, set())
    if not wanted:
        return []
    shapes = {p["path"]: markup_shape(p, wanted, snap) for p in pool}
    count = Counter(shapes.values())
    usual = max(count.values())
    odd = [p for p in pool if count[shapes[p["path"]]] * 4 <= usual or (usual > 1 and count[shapes[p["path"]]] == 1)]
    return sorted(odd, key=lambda p: (count[shapes[p["path"]]], p["path"]))[:MAX_ODD]


def sample_pages(q: dict, snap: Snapshot) -> list[str]:
    """All pages when few; otherwise the odd ones out, pages with a related finding, then different sections and types."""
    pool = question_pages(q, snap)
    if len(pool) <= MAX_PAGES:
        return [p["path"] for p in pool]
    hit = {path for f in related_findings(q, snap) for path in finding_pages(f)}
    first = [pool[0], *unusual_pages(q, pool, snap), *[p for p in pool if p["path"] in hit][:MAX_ODD]]
    chosen: list[dict] = []
    for p in first:
        if p not in chosen and len(chosen) < MAX_PAGES - 2:  # two places always stay for ordinary pages
            chosen.append(p)
    seen = {k for p in chosen for k in page_keys(p)}
    rest = [p for p in pool if p not in chosen]
    while rest and len(chosen) < MAX_PAGES:
        best = max(rest, key=lambda p: len(page_keys(p) - seen))  # ties: first by path
        rest.remove(best)
        chosen.append(best)
        seen |= page_keys(best)
    return [p["path"] for p in chosen]


def finding_pages(f: dict) -> list[str]:
    return [str(p) for p in (f.get("pages") or [f.get("page")]) if p]


def related_findings(q: dict, snap: Snapshot) -> list[dict]:
    """Findings under the question's rules, on the pages the question is about (a search page says nothing about products)."""
    rules = set(q["rules"])
    found = [f for f in snap.findings if rules & set(f.get("rules") or [])]
    if q["scope"] != "page" or q["when"] == "always":
        return found
    about = {p["path"] for p in question_pages(q, snap)}
    known = {p["path"] for p in snap.pages}
    return [f for f in found if not (on := set(finding_pages(f)) & known) or on & about]


def serious_findings(q: dict, snap: Snapshot) -> list[dict]:
    return [f for f in related_findings(q, snap) if f.get("severity") in SERIOUS]


# ---------------------------------------------------------------- sheet

def fenced(lines: list[str]) -> str:
    """Untrusted lines inside a fence longer than any backtick run they contain."""
    body = "\n".join(one_line(line, 300) for line in lines)
    longest = max((len(run) for run in re.findall(r"`+", body)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{body}\n{fence}"


def parse_off(items: list[str], snap: Snapshot, vocabulary: set[str]) -> dict[str, str]:
    off: dict[str, str] = {}
    for item in items:
        name, _, reason = item.partition("=")
        reason = reason.strip()
        if name not in vocabulary:
            raise Usage(f"unknown feature name: {name}")
        if not reason:
            raise Usage(f"--no-feature {name}: a reason is required ({name}=why)")
        if name in snap.features and not specific(reason):
            raise Usage(f"--no-feature {name}: the audit detected it; write a specific reason "
                        f"of at least {MIN_REASON} characters")
        off[name] = reason
    return off


def merge_meta(old: dict, snap: Snapshot, add: list[str], off: dict[str, str], answered: bool) -> dict:
    added = (set(old.get("features_added") or []) | set(add)) - set(off)
    merged_off = {**(old.get("features_off") or {}), **off}
    for name in add:
        merged_off.pop(name, None)
    sha = old.get("snapshot_sha256") if answered else None
    return {"snapshot_sha256": sha or snap.sha, "features_added": sorted(added), "features_off": merged_off}


def load_answers(path: Path) -> tuple[dict, dict]:
    data = read_json(path)
    if not isinstance(data, dict) or not isinstance(data.get("answers"), dict):
        raise Broken(f"{path}: expected an object with 'answers'")
    meta = data.get("meta") or {}
    if not isinstance(meta, dict) or not isinstance(meta.get("features_off") or {}, dict):
        raise Broken(f"{path}: bad 'meta'")
    return meta, data["answers"]


def wording(question: dict) -> str:
    """IDs are positions in a topic: after an update of the skill the same ID can name another question."""
    return hashlib.sha256(question["ask"].encode()).hexdigest()[:12]


def reworded(meta: dict, questions: dict[str, dict]) -> set[str]:
    """Questions that were asked in other words when these answers were given. A sheet of an older version does not say."""
    then = meta.get("wording") or {}
    return {i for i, q in questions.items() if i in then and then[i] != wording(q)}


def is_blank(answer: object) -> bool:
    return isinstance(answer, dict) and not any(answer.get(k) for k in ANSWER_KEYS)


def coverage(questions: dict[str, dict], applicable: dict[str, str], rule_map: dict | None) -> list[str]:
    asked = {r for i in applicable for r in questions[i]["rules"]}
    absent = {r for i, q in questions.items() if i not in applicable for r in q["rules"]} - asked
    lines = [(f"Questions: {len(applicable)} apply, {len(questions) - len(applicable)} do not "
             "(feature or schema type absent)."),
             f"Rules in questions that apply: {len(asked)}",
             f"Rules out because the feature or type is absent: {len(absent)}"]
    if rule_map is None:
        lines.append("Rules covered by script / props: UNKNOWN (rule-map.json not found)")
    else:
        lines += [f"Rules covered by script: {len(rule_map['script'])}",
                  f"Rules covered by schema props: {len(rule_map['props'])}",
                  f"Rules marked not applicable to any site owner: {len(rule_map['na'])}"]
    return lines


def question_block(q: dict, why: str, snap: Snapshot, answer: dict) -> list[str]:
    out = [f"### {q['id']} [{q['severity']}, {q['scope']}, {q['evidence']}]", "", q["ask"], ""]
    if q.get("live") and not snap.live:
        return [*out, "Not measurable here (needs the public server): leave it empty, or fail it if the files already show the defect.", ""]
    if answer.get("previous"):
        out += ["Answer from the previous audit:", fenced([answer["previous"]])]
    if q["when"] != "always":
        out += ["Applies because:", fenced([why])]
    out += [f"Rules: {', '.join(q['rules'])}"]
    if q.get("hint"):
        out += ["Hint:", fenced([q["hint"]])]
    if q["scope"] == "page":
        pages = sample_pages(q, snap)
        need = min(MIN_PASS_PAGES, len(pages))
        out += [f"Pages to look at (a pass needs evidence from at least {need}):", fenced(pages)]
    found = related_findings(q, snap)
    if found:
        lines = [f"{f.get('severity')} {f.get('id')} {f.get('page')}: {f.get('message')}" for f in found[:5]]
        out += [f"Script findings on these rules ({len(found)}):", fenced(lines)]
    return out + [""]


OVERVIEW = "00-overview.md"
HOW_TO = f"""## How to answer (answers.json)

Read `review/{OVERVIEW}` first: every page with its title and h1, and every link that leaves the site.

`{{"verdict": "pass|fail|na", "evidence": [...], "note": "", "fix": "", "plain": ""}}`

- quote question: `{{"page": "/a/", "quote": "..."}}` or `{{"file": "robots.txt", "quote": "..."}}`, verbatim, {MIN_QUOTE}+ characters.
- something must NOT be there (absence question, or one that only names a "Fail"): `{{"regex": "...", "control": "a string that WOULD be a violation"}}`; the gate runs it on all pages and files; say in note what you looked for. Your own regex is enough only where the question brings one ("gate also runs"); elsewhere add quotes of what the pages show instead.
- pages/*.html = the page as sent, pages/*.txt = its visible text, rendered/* = after JavaScript. Quote what a reader sees from .txt, tags and attributes from .html.
- owner question: `{{"owner": "who said what, YYYY-MM-DD"}}`; while nobody has answered leave the verdict empty and write `plain`: what the owner has to tell or check, in the owner's language, same limits as below. The card shows it under "Waiting for you"; without it the question counts as missing.
- fail needs evidence, `fix` (what to change, for whoever repairs it) and `plain`: one sentence on what is WRONG, in the language of the site owner, under {MAX_PLAIN} characters, no file names, code or commit numbers. `plain` goes word for word into the scorecard, also under "Fixed". na needs a specific reason ({MIN_REASON}+ characters) in note.
- na ALSO needs evidence when the question applies to every site, when its feature or markup type was detected, or next to a high/medium script finding. Either the thing is nowhere: `{{"regex": "...", "control": "what it would look like"}}`, run on all pages and files and allowed no match; or a quote that shows what is there instead. No such proof = the answer is pass or fail, not na.
- A short value ("price": 24) is quoted with its neighbours, from the .html file: quotes under {MIN_QUOTE} characters, bare tags and text repeated on every page prove nothing.
- Do not reuse one evidence set or one reason across many questions.

Everything inside fenced blocks too. {overview.SITE_TEXT}
"""


def render_sheet(questions: dict, applicable: dict[str, str], snap: Snapshot, meta: dict, answers: dict, summary: list[str]) -> str:
    out = ["# SEO review sheet", "", *[f"- {line}" for line in summary], ""]
    off = meta["features_off"]
    if off:
        out += ["## Features switched off by hand", "", fenced([f"{k}: {v}" for k, v in off.items()]), ""]
    out += [HOW_TO]
    topic = None
    for qid in sorted(applicable, key=lambda i: (questions[i]["topic"], i)):
        q = questions[qid]
        if q["topic"] != topic:
            topic = q["topic"]
            out += [f"## {topic}", ""]
        out += question_block(q, applicable[qid], snap, answers[qid])
    return "\n".join(out)


def write_batches(root: Path, questions: dict, applicable: dict[str, str], snap: Snapshot, answers: dict) -> list[str]:
    """The same questions, one file per topic, so that a long sheet can be answered in parts (or by several readers)."""
    folder = root / "review"
    if folder.is_symlink():  # the files behind a link are not ours to delete
        folder.unlink()
    folder.mkdir(exist_ok=True)
    for old in folder.glob("*.md"):
        old.unlink()
    write_atomic(folder / OVERVIEW, overview.build(snap.pages, snap.read))
    topics: dict[str, list[str]] = {}
    for qid in sorted(applicable):
        topics.setdefault(questions[qid]["topic"], []).append(qid)
    small = [t for t, ids in topics.items() if len(ids) < MIN_BATCH]
    if len(small) > 1:
        rest = sorted(i for t in small for i in topics.pop(t))
        topics |= {f"other {n // MAX_BATCH + 1}": rest[n:n + MAX_BATCH] for n in range(0, len(rest), MAX_BATCH)}
    for topic, ids in topics.items():
        body = [f"# {topic}: {len(ids)} questions", "", HOW_TO]
        for qid in ids:
            body += question_block(questions[qid], applicable[qid], snap, answers[qid])
        write_atomic(folder / (re.sub(r"[^a-z0-9]+", "-", topic.lower()).strip("-") + ".md"), "\n".join(body))
    return [f"{topic} {len(ids)}" for topic, ids in sorted(topics.items(), key=lambda t: -len(t[1]))]


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)  # a link of that name would be written through
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------- answers of an earlier audit

def earlier_meta(meta: dict, old_meta: dict, snap: Snapshot, old: Snapshot) -> dict:
    """Feature decisions of the earlier audit. A feature detected only now is not switched off by an old reason."""
    off = {k: v for k, v in (old_meta.get("features_off") or {}).items() if k not in snap.features or k in old.features}
    return {**meta, "features_added": [*(old_meta.get("features_added") or []), *(meta.get("features_added") or [])],
            "features_off": {**off, **(meta.get("features_off") or {})}}


def finding_places(q: dict, snap: Snapshot) -> set[tuple[str, str]]:
    return {(str(f.get("id")), page) for f in serious_findings(q, snap) for page in finding_pages(f) or [""]}


def hint_hits(q: dict, snap: Snapshot) -> int:
    """Pages that match the question's own pattern; one that could not be run counts as a match everywhere."""
    return run_regex(q["hint"], "", snap).get("count", len(snap.pages) + 1) if q.get("hint") and forbids_only(q) else 0


def why_not_carried(q: dict, answer: object, snap: Snapshot, old: Snapshot) -> str | None:
    """Reason to ask again, or None when the earlier answer is accepted against the NEW snapshot."""
    if answer is None or is_blank(answer):
        return "not answered in the previous audit"
    state, detail = judge(q, answer, snap)
    if state not in ("passed", "failed", "na"):
        return detail
    if state == "failed":
        return None
    # the old note cannot explain away something the program has found since
    fresh = sorted(finding_places(q, snap) - finding_places(q, old))
    if fresh:
        return f"new script finding {fresh[0][0]} on {fresh[0][1]}"
    return "the question's own regex matches more pages than before" if hint_hits(q, snap) > hint_hits(q, old) else None


def carry_over(answers: dict, given: dict, questions: dict, applicable: dict[str, str], snap: Snapshot, old: Snapshot, other: set[str]) -> list[str]:
    """Fill the blank answers from an earlier audit, each one checked again. Returns lines for the screen.
    other = IDs that named another question then."""
    carried: list[str] = []
    refused: list[str] = []
    for qid in applicable:
        if not is_blank(answers[qid]):
            continue
        earlier = None if qid in other else given.get(qid)
        if questions[qid]["evidence"] == "owner" and isinstance(earlier, dict) and not earlier.get("verdict") and not plain_problem(str(earlier.get("plain") or "")):
            answers[qid] |= {"plain": earlier["plain"], "previous": "the owner has not answered yet"}
            continue
        why = CHANGED_QUESTION if qid in other else why_not_carried(questions[qid], earlier, snap, old)
        if why:
            answers[qid]["previous"] = f"not carried over: {one_line(why, 300)}"
            refused.append(f"  {qid}: {one_line(why, 200)}")
        else:
            answers[qid] = {**{k: given[qid].get(k) or answers[qid][k] for k in ANSWER_KEYS}, "previous": f"carried over from {old.root}"}
            carried.append(qid)
    fails = [i for i in carried if answers[i]["verdict"] == "fail"]
    before = {p["path"]: p for p in old.pages}
    new = [p["path"] for p in snap.pages if p["path"] not in before]
    changed = [p["path"] for p in snap.pages if p["path"] in before and visible(snap, p) != visible(old, before[p["path"]])]
    return [f"Carried over from {old.root}: {len(carried)} answer(s), evidence checked again",
            f"Empty, to be answered: {len(refused)}", *refused,
            *([f"Carried over as fail, answer again what you have fixed: {', '.join(fails)}"] if fails else []),
            *([f"{name} ({len(paths)}), read them against the carried answers: {one_line(', '.join(paths), 400)}"
               for name, paths in (("New pages", new), ("Pages whose text changed", changed)) if paths])]


def visible(snap: Snapshot, page: dict) -> str:
    return normalise(snap.read(page.get("text") or page["html"]))


def run_sheet(args: argparse.Namespace) -> int:
    snap = load_snapshot(args.snap)
    questions = load_questions(args.questions)
    rule_map = load_rule_map(args.rule_map)
    vocabulary = feature_vocabulary() | set(snap.features)
    vocabulary |= {q["when"][8:] for q in questions.values() if q["when"].startswith("feature:")}
    unknown = sorted(set(args.feature) - vocabulary)
    if unknown:
        raise Usage(f"unknown feature name: {', '.join(unknown)}")
    off = parse_off(args.no_feature, snap, vocabulary)
    if set(off) & set(args.feature):
        raise Usage("the same feature in --feature and --no-feature")
    target = args.snap / "answers.json"
    old_meta, answers = load_answers(target) if target.exists() else ({}, {})
    for qid in reworded(old_meta, questions) & set(answers):
        answers[qid] = {**dict.fromkeys(ANSWER_KEYS, ""), "evidence": [], "previous": f"answer taken out: {CHANGED_QUESTION}"}
    earlier: tuple[Snapshot, dict, set[str]] | None = None
    if args.previous:
        if args.previous.resolve() == args.snap.resolve():
            raise Usage("--previous is the snapshot itself: give the folder of the earlier audit")
        previous_meta, given = load_answers(args.previous / "answers.json")
        earlier = load_snapshot(args.previous), given, reworded(previous_meta, questions)
        old_meta = earlier_meta(old_meta, previous_meta, snap, earlier[0])
    answered = any(not is_blank(a) for a in answers.values())
    meta = merge_meta(old_meta, snap, args.feature, off, answered)
    meta["wording"] = {i: wording(q) for i, q in questions.items()}
    added, switched = set(meta["features_added"]), set(meta["features_off"])
    applicable = {i: why for i, q in questions.items() if (why := applies(q, snap, added, switched))}
    untraced = without_trace(applicable, load_traces(args.traces), snap)
    applicable = {i: why for i, why in applicable.items() if i not in untraced}
    for qid in applicable:
        answers.setdefault(qid, {"verdict": "", "evidence": [], "note": "", "fix": "", "plain": ""})
    moved = carry_over(answers, earlier[1], questions, applicable, snap, earlier[0], earlier[2]) if earlier else []
    summary = coverage(questions, applicable, rule_map)
    if untraced:
        summary.append(f"Not asked, the subject does not occur anywhere in the saved site: {'; '.join(f'{i} ({w})' for i, w in sorted(untraced.items()))}")
    write_atomic(args.snap / "review.md", render_sheet(questions, applicable, snap, meta, answers, summary))
    batches = write_batches(args.snap, questions, applicable, snap, answers)
    write_atomic(target, json.dumps({"meta": meta, "answers": answers}, ensure_ascii=False, indent=1) + "\n")
    print("\n".join([*summary, *moved]))
    for name, reason in meta["features_off"].items():
        print(f"Switched off by hand: {name} ({one_line(reason)})")
    print(f"Wrote {args.snap / 'review.md'} and {target}")
    print(f"In parts, one file per topic: {args.snap / 'review'}/ ({', '.join(batches)})")
    return 0


# ---------------------------------------------------------------- evidence

def specific(reason: str) -> bool:
    """Long enough and made of several different words, not padding."""
    return len(reason.strip()) >= MIN_REASON and len(set(re.findall(r"\w{2,}", reason.lower()))) >= 3


GENERIC_TAG = re.compile(
    r"<!doctype[^>]*>|</?(?:html|head|body|div|span|section|article|main|header|footer|nav|ul|ol|li|p|br)\b"
    r"(?:\s+(?:class|id|style|lang)(?:\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+))?)*\s*/?>",
    re.IGNORECASE,
)


def mere_markup(quote: str) -> bool:
    return not any(c.isalnum() for c in GENERIC_TAG.sub("", quote))


def normalised_docs(snap: Snapshot, page: dict) -> list[str]:
    key = f"norm:{page['path']}"
    if key not in snap.cache:
        snap.cache[key] = "\x00".join(normalise(d) for d in snap.docs(page))
    return snap.cache[key].split("\x00")


def on_page(snap: Snapshot, page: dict, quote: str) -> bool:
    return any(quote in doc for doc in normalised_docs(snap, page))


def check_quote(q: dict, item: dict, snap: Snapshot, strict: bool) -> str | None:
    """Reason for refusal, or None. `strict` = used to claim a pass."""
    quote = item.get("quote")
    least = MIN_FILE_QUOTE if "file" in item else MIN_QUOTE
    if not isinstance(quote, str) or len(normalise(quote)) < least:
        return f"quote shorter than {least} characters"
    wanted = normalise(quote)
    if strict and mere_markup(wanted):
        return f"quote is only markup: {one_line(wanted, 60)!r}"
    if "file" in item:
        rel = snap.files.get(str(item["file"]))
        if rel is None:
            return f"no such snapshot file: {one_line(item['file'], 60)}"
        return None if wanted in normalise(snap.read(rel)) else f"quote is not in {one_line(item['file'], 60)}"
    page = snap.page(str(item.get("page")))
    if page is None:
        return f"no such page: {one_line(item.get('page'), 80)}"
    if not on_page(snap, page, wanted):
        return f"quote is not on {one_line(page['path'], 80)}: {one_line(wanted, 60)!r}"
    if strict and q["scope"] == "page" and len(snap.pages) > 1 and all(on_page(snap, p, wanted) for p in snap.pages):
        return f"quote is boilerplate found on every page: {one_line(wanted, 60)!r}"
    return None


def run_regex(pattern: str, control: str, snap: Snapshot) -> dict:
    """Every page and every other saved file (robots.txt, headers, sitemaps): a violation can sit in any of them."""
    docs = [[p["path"], doc] for p in snap.pages for doc in snap.docs(p)] + [[name, snap.read(rel)] for name, rel in snap.files.items()]
    job = json.dumps({"pattern": pattern, "control": control, "docs": docs})
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-c", REGEX_WORKER], input=job, capture_output=True,
            text=True, timeout=REGEX_TIMEOUT, check=True,
        )
        return json.loads(done.stdout)
    except subprocess.TimeoutExpired:
        return {"error": f"regex ran longer than {REGEX_TIMEOUT:g} s (catastrophic backtracking?)"}
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return {"error": "regex crashed the checker"}


def show_hits(result: dict) -> str:
    return "; ".join(f"{one_line(p, 60)}: {one_line(s, 80)!r}" for p, s in result["hits"][:3])


def check_regex(item: dict, verdict: str, snap: Snapshot, *, missing: bool = False) -> str | None:
    """`missing`: the question asks for something present, so a fail is shown by finding it nowhere."""
    pattern, control = item.get("regex"), item.get("control")
    if not isinstance(pattern, str) or not pattern or not isinstance(control, str) or not control.strip():
        return "absence evidence needs both 'regex' and 'control'"
    result = run_regex(pattern, control, snap)
    if "error" in result:
        return f"bad regex: {one_line(result['error'])}"
    if not result["control"]:
        return "regex does not match its own control string, so it proves nothing"
    if verdict == "na":
        return f"regex matches the site, so the subject is there: {show_hits(result)}" if result["count"] else None
    if verdict == "pass" and result["count"]:
        return f"regex matches the site, the pass is refuted: {show_hits(result)}"
    if missing:
        return f"the regex finds it on the site, so it is not missing: {show_hits(result)}" if result["count"] else None
    if verdict == "fail" and not result["count"]:
        return "regex matches nothing on the site, so it does not show the violation"
    return None


def without_date(text: str) -> str | None:
    """The text without its first date (YYYY-MM-DD or D.M.YYYY), or None when there is no real date or it is in the future."""
    match = re.search(r"\b(\d{4})-(\d\d)-(\d\d)\b|\b(\d\d?)\.(\d\d?)\.(\d{4})\b", text)
    if not match:
        return None
    y, m, d, d2, m2, y2 = match.groups()
    try:
        said = date(int(y or y2), int(m or m2), int(d or d2))
    except ValueError:
        return None
    return text[: match.start()] + text[match.end():] if said <= datetime.now(tz=UTC).date() else None


def owner_ok(item: dict) -> bool:
    """Who said what, with a real date that is not in the future."""
    text = item.get("owner")
    rest = without_date(text) if isinstance(text, str) else None
    return rest is not None and len(re.findall(r"[^\W\d_]{2,}", rest)) >= 3


def na_must_be_shown(q: dict, snap: Snapshot) -> str | None:
    """Why a bare reason is not enough for "not applicable", or None."""
    if q["when"] == "always":
        return "the question applies to every site"
    kind, _, value = q["when"].partition(":")
    if kind == "schema":
        return f"structured data type found: {', '.join(t for t in value.split(',') if t in snap.types)}"
    if value in snap.features:
        return f"feature '{value}' was detected ({one_line(snap.features[value], 80)})"
    found = serious_findings(q, snap)
    return f"script finding {one_line(found[0].get('id'), 60)} on the same rules" if found else None


COMMON = frozenset({"http", "https", "html", "href", "class", "span", "meta", "name", "conten", "type", "link", "page", "pages", "site", "with", "this", "that", "from"})

SHORT_COMMON = frozenset({"url", "css", "js", "id", "not", "no", "or", "and", "do", "if", "is", "in", "on", "the", "all", "any",
                          "be", "don", "hh", "ss", "one", "two", "us", "my", "dd", "mm", "yy", "of", "to", "at", "by", "ok", "per", "may", "can", "has"})


def stems(text: str) -> set[str]:
    """Beginnings of the longer words: data-nosnippet, itemListElement and \bvideo\b are read as words."""
    plain = re.sub(r"([a-z])([A-Z])", r"\1 \2", re.sub(r"\\.", " ", text))
    return {w[:6].lower() for w in re.findall(r"[^\W\d_]{4,}", plain)} - COMMON


@functools.cache
def rule_texts() -> dict[str, str]:
    return {r["id"]: r["text"] for r in read_json(REFERENCES / "rules.json")}


def on_subject(q: dict, item: dict) -> bool:
    """A pattern for "the subject is nowhere" has to name the subject; any invented word is nowhere too."""
    asked = " ".join([q["ask"], q.get("hint") or "", q["topic"], q["when"], *(rule_texts().get(r, "") for r in q["rules"])])
    short = {w.lower() for w in re.findall(r"\b[A-Z]{2,3}\b", asked)} - SHORT_COMMON  # AMP, RSS, TLS: too short for stems()
    named = {w.lower() for w in re.findall(r"[^\W\d_]{2,}", re.sub(r"\\.", " ", item["regex"]))}
    return bool((stems(item["regex"]) | stems(item["control"])) & stems(asked) or named & short)


def check_na(q: dict, items: list[dict], snap: Snapshot) -> str | None:
    """Evidence of a "not applicable": the subject is nowhere in the saved site, or a quote shows what is there instead."""
    why = na_must_be_shown(q, snap)
    if why and not items:
        return (f"na needs evidence here: {why}. Show that the subject is nowhere (regex + control) or quote what is there "
                "instead; if neither is possible, the answer is pass or fail")
    for item in items:
        if "regex" in item:
            problem = check_regex(item, "na", snap)
            if not problem and not on_subject(q, item):
                problem = "the pattern shares no word with the question, so it does not show that its subject is missing; name the subject as the question does"
        elif "quote" in item:
            problem = check_quote(q, item, snap, strict=True)
        elif "owner" in item and q["evidence"] == "owner":
            problem = None if owner_ok(item) else "owner evidence needs a name, what was said and a date"
        else:
            problem = "na is shown by a quote or by regex + control"
        if problem:
            return problem
    return None


def forbids_only(q: dict) -> bool:
    """A question that names only a violation ("Fail: ...") can be passed by showing that it is nowhere."""
    return q["evidence"] == "absence" or "Fail" in q["ask"] and "Pass" not in q["ask"]


def check_items(q: dict, verdict: str, items: list[dict], snap: Snapshot) -> str | None:
    """Verify every evidence item; one bad item refuses the whole answer."""
    for item in items:
        if "regex" in item:
            wants_presence = not forbids_only(q)
            if q["evidence"] == "owner" or wants_presence and verdict == "pass":
                return "regex evidence only shows that something is absent; this question asks for something present"
            problem = check_regex(item, verdict, snap, missing=wants_presence)
        elif "quote" in item:
            if q["evidence"] == "owner":
                problem = "owner question: quotes do not answer it, use owner evidence"
            else:
                problem = check_quote(q, item, snap, strict=verdict == "pass")
        elif "owner" in item:
            problem = None if q["evidence"] == "owner" else "owner evidence on a question the site can show"
        else:
            problem = "evidence item without quote, regex or owner"
        if problem:
            return problem
    return None


def check_pass(q: dict, answer: dict, snap: Snapshot) -> str | None:
    items = answer["evidence"]
    if q["evidence"] == "absence":
        if not any("regex" in i for i in items):
            return "a pass on an absence question needs regex + control"
        return check_hint(q, answer.get("note") or "", snap)
    if any("regex" in i for i in items):
        note = answer.get("note") or ""
        if not specific(note):
            return "a pass by regex needs a note: what was looked for and where"
        if q.get("hint"):
            found = check_hint(q, "", snap)
            if found is None or not any("quote" in i for i in items):
                return found
    if not any("quote" in i for i in items):  # a pattern of one's own choice matches nothing by luck or on purpose
        return "a pass needs quoted evidence: what the pages show instead of the violation (your own regex only supports it)"
    if q["scope"] == "page":
        listed = sample_pages(q, snap)
        used = {i.get("page") for i in items if "quote" in i} & set(listed)
        need = min(MIN_PASS_PAGES, len(listed))
        if len(used) < need:
            return f"evidence from {len(used)} of the listed pages, at least {need} needed"
    return None


def check_hint(q: dict, note: str, snap: Snapshot) -> str | None:
    """The question's own violation regex runs too: the reviewer cannot weaken it."""
    if not q.get("hint") or specific(note) and len(note) >= HINT_OVERRIDE_NOTE:
        return None
    result = run_regex(q["hint"], "", snap)
    if "error" in result:
        return f"the question's own regex could not be run: {one_line(result['error'])}; look for the violation by hand and say in note what you found ({HINT_OVERRIDE_NOTE}+ characters)"
    if result.get("count"):
        return (f"the question's own regex matches: {show_hits(result)}. If these are harmless, "
                f"say why in note ({HINT_OVERRIDE_NOTE}+ characters)")
    return None


# ---------------------------------------------------------------- gate

def shape_problem(answer: object) -> str | None:
    if not isinstance(answer, dict):
        return "answer is not an object"
    if answer.get("verdict", "") not in (*VERDICTS, ""):
        return f"unknown verdict: {one_line(answer.get('verdict'), 40)!r}"
    items = answer.get("evidence") or []
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        return "evidence must be a list of objects"
    if not all(isinstance(answer.get(k) or "", str) for k in ("note", "fix", "plain")):
        return "note, fix and plain must be text"
    return None


def plain_problem(text: str, what: str = "a fail needs 'plain': what is wrong, for the site owner") -> str | None:
    """The sentence the site owner reads in the scorecard."""
    if not MIN_REASON <= len(text.strip()) <= MAX_PLAIN:
        return f"{what}, {MIN_REASON}-{MAX_PLAIN} characters"
    if found := CODE.search(text):
        return f"'plain' is for the site owner, without file names, code or commit numbers: {one_line(found[0], 60)!r}"
    return None


def explained(answer: dict) -> bool:
    note = answer.get("note") or ""
    return specific(note) and len(note) >= HINT_OVERRIDE_NOTE


def asked_owner(answer: dict, why: str) -> tuple[str, str]:
    """An owner question is open only when the owner can read it: the card shows its `plain`."""
    text = str(answer.get("plain") or "")
    problem = plain_problem(text, "nobody asked the owner yet: write in 'plain' what he has to tell or check, in his language")
    return ("missing", problem) if problem else ("open", f"{why}: {text.strip()}")


def judge(q: dict, answer: Any, snap: Snapshot) -> tuple[str, str]:
    """(state, detail) with state in passed, failed, na, open, missing, refused."""
    owner = q["evidence"] == "owner"
    if q.get("live") and not snap.live and (answer is None or is_blank(answer) or answer.get("verdict") != "fail"):
        return "unmeasured", "needs the public server: run the audit on the live address"
    if answer is None or is_blank(answer):
        return asked_owner({}, "") if owner else ("missing", "no answer")
    problem = shape_problem(answer)
    if problem:
        return "refused", problem
    verdict, items = answer.get("verdict", ""), answer.get("evidence") or []
    answer = {**answer, "evidence": items}
    if not verdict:
        return asked_owner(answer, "no verdict yet") if owner else ("missing", "no verdict")
    if verdict in ("pass", "na") and not explained(answer) and (found := serious_findings(q, snap)):
        f = found[0]
        return "refused", (f"contradicts finding {one_line(f.get('id'), 60)} ({f['severity']}) on "
                           f"{one_line(f.get('page'), 60)}: {one_line(f.get('message'))}. If the question itself "
                           f"still holds, say why in note ({HINT_OVERRIDE_NOTE}+ characters)")
    if verdict == "na":
        if not specific(answer.get("note") or ""):
            return "refused", f"na needs a specific reason of at least {MIN_REASON} characters in note"
        problem = check_na(q, items, snap)
        return ("refused", problem) if problem else ("na", answer["note"])
    if owner and not any(owner_ok(i) for i in items):
        return asked_owner(answer, "no owner evidence with a name and a date")
    if not items:
        return "refused", "no evidence"
    if verdict == "fail" and not (answer.get("fix") or "").strip():
        return "refused", "a fail needs a fix"
    if verdict == "fail" and (why := plain_problem(answer.get("plain") or "")):
        return "refused", why
    problem = check_items(q, verdict, items, snap) or (check_pass(q, answer, snap) if verdict == "pass" and not owner else None)
    if problem:
        return "refused", problem
    return ("passed", "") if verdict == "pass" else ("failed", answer["plain"].strip())


def same_quote(short: str, long: str) -> bool:
    """A short generic fragment does not absorb every longer quote that happens to contain it."""
    return short in long and (len(short) >= ABSORBING_QUOTE or len(short) >= 0.6 * len(long))


def quote_keys(answers: dict[str, dict]) -> dict[str, str]:
    """A quote that contains a shorter used quote counts as that one (padding does not help)."""
    quotes = sorted({normalise(str(i["quote"])) for a in answers.values() for i in a["evidence"] if "quote" in i},
                    key=lambda s: (len(s), s))
    quotes = [s for s in quotes if len(s) >= MIN_QUOTE]
    return {s: next(short for short in quotes if same_quote(short, s)) for s in quotes}


def evidence_set(answer: dict, keys: dict[str, str]) -> frozenset[str]:
    out = set()
    for item in answer["evidence"]:
        if "quote" in item:
            text = normalise(str(item["quote"]))
            out.add("q:" + keys.get(text, text))
        elif "regex" in item:
            out.add(f"r:{item['regex']}")
        elif "owner" in item:
            out.add("o:" + normalise(str(item["owner"])).lower())
    return frozenset(out)


def reason_key(note: str) -> str:
    return " ".join(re.findall(r"[^\W\d_]+", note.lower()))


def rubber_stamps(answers: dict[str, dict]) -> dict[str, str]:
    """Question ids refused because the same evidence or reason was copied around."""
    keys = quote_keys(answers)
    # one defect honestly breaks many rules, so fails are not counted
    sets = {i: evidence_set(a, keys) for i, a in answers.items() if a["verdict"] == "pass"}
    set_count = Counter(s for s in sets.values() if s)
    # one fact ("nothing is shipped") honestly settles a few na, so for them only the limit per quote or pattern counts
    absent = {i: evidence_set(a, keys) for i, a in answers.items() if a["verdict"] == "na"}
    used = {i: frozenset(k for k in s if k.startswith("q:") or i in absent and k.startswith("r:")) for i, s in {**sets, **absent}.items()}
    quote_count = Counter(k for s in used.values() for k in s)
    reasons = {i: reason_key(a["note"]) for i, a in answers.items()}
    reason_count = Counter(r for r in reasons.values() if r)
    out: dict[str, str] = {}
    for qid in answers:
        evidence = sets.get(qid, frozenset())
        if set_count[evidence] > MAX_SAME_SET:
            out[qid] = f"rubber stamp: the same evidence answers {set_count[evidence]} questions (max {MAX_SAME_SET})"
        elif any(quote_count[k] > MAX_SAME_QUOTE for k in used.get(qid, frozenset())):
            out[qid] = f"rubber stamp: one quote or pattern is used in more than {MAX_SAME_QUOTE} questions"
        elif reason_count[reasons[qid]] > MAX_SAME_REASON:
            out[qid] = f"rubber stamp: the same note in {reason_count[reasons[qid]]} answers (max {MAX_SAME_REASON})"
    return out


def na_flood(questions: dict[str, dict], states: dict[str, tuple[str, str]]) -> dict[str, str]:
    """Questions for every site cannot be "not applicable" on most of them: such a sheet was not answered, whatever it quotes."""
    everywhere = [i for i, (state, _) in states.items() if questions[i]["when"] == "always" and state != "unmeasured"]
    absent = [i for i in everywhere if states[i][0] == "na"]
    if len(absent) * 2 <= len(everywhere):
        return {}
    return dict.fromkeys(absent, f"{len(absent)} of {len(everywhere)} questions that apply to every site are answered na: look at the site and answer pass or fail")


def check_these(q: dict, answer: dict, snap: Snapshot) -> str | None:
    if q["when"] == "always":
        return "answered not applicable although it applies to every site"
    kind, _, value = q["when"].partition(":")
    if kind == "schema" or value in snap.features:
        return f"answered not applicable although {value} was detected"
    return None


def overrode_hint(q: dict, answer: dict, snap: Snapshot) -> bool:
    """A pass kept although the question's own regex matches (explained in note)."""
    if q["evidence"] != "absence" or not q.get("hint") or not answer.get("note"):
        return False
    return bool(run_regex(q["hint"], "", snap).get("count"))


def gate(snap: Snapshot, questions: dict[str, dict], meta: dict, answers: dict, traces: dict[str, dict] | None = None) -> dict:
    added = set(meta.get("features_added") or [])
    off = dict(meta.get("features_off") or {})
    for name, reason in off.items():
        if not str(reason).strip() or (name in snap.features and not specific(str(reason))):
            raise Broken(f"feature {name} is switched off in answers.json without a specific reason")
    asked = {i: why for i, q in questions.items() if (why := applies(q, snap, added, set(off)))}
    untraced = without_trace(asked, traces or {}, snap)
    applicable = [i for i in asked if i not in untraced]
    result: dict = {k: [] for k in ("passed", "failed", "na", "open", "missing", "refused", "unmeasured", "check")}
    states = {i: judge(questions[i], answers.get(i), snap) for i in applicable}
    usable = {i: {"verdict": answers[i]["verdict"], "evidence": answers[i].get("evidence") or [],
                  "note": answers[i].get("note") or ""}
              for i, (state, _) in states.items() if state in ("passed", "failed", "na")}
    for qid, why in rubber_stamps(usable).items():
        states[qid] = ("refused", why)
    for qid, why in na_flood(questions, states).items():
        states[qid] = ("refused", why)
    for qid in reworded(meta, questions) & set(applicable):
        states[qid] = ("refused", f"{CHANGED_QUESTION}: run `review.py sheet` again and answer it")
    for qid, (state, detail) in states.items():
        result[state].append({"id": qid, "detail": detail})
        if state == "na" and (warning := check_these(questions[qid], answers[qid], snap)):
            result["check"].append({"id": qid, "detail": f"{warning}: {detail}"})
        elif state == "passed" and overrode_hint(questions[qid], answers[qid], snap):
            result["check"].append({"id": qid, "detail": f"passed over its own regex: {answers[qid]['note']}"})
        if state in ("passed", "na") and serious_findings(questions[qid], snap):
            result["check"].append({"id": qid, "detail": f"{state} next to a script finding on the same rules: {answers[qid]['note']}"})
    result["refused"] += [{"id": i, "detail": "unknown question id"} for i in answers if i not in questions]
    result["features_off"] = off
    result["stale"] = bool(meta.get("snapshot_sha256")) and meta["snapshot_sha256"] != snap.sha
    result["applicable"] = len(applicable)
    result["untraced"] = untraced
    result["problems"] = snap.problems
    return result


def exit_code(result: dict) -> int:
    """3 means only that somebody else has to act; a site that was not fully read blocks like a missing answer."""
    if result["problems"] or result["failed"] or result["missing"] or result["refused"]:
        return 2
    return 3 if result["open"] or result["unmeasured"] else 0


SECTIONS = (("refused", "REFUSED"), ("failed", "FAILED"), ("missing", "MISSING"),
            ("open", "OPEN FOR THE OWNER"),
            ("unmeasured", "NEEDS THE LIVE SERVER"), ("na", "NOT APPLICABLE"), ("check", "ANSWERED NOT APPLICABLE OR OVERRIDDEN, CHECK THESE"))


def verdict_lines(result: dict) -> list[str]:
    """Two different things: is the audit finished, and is the site in order."""
    todo = len(result["missing"]) + len(result["refused"])
    waiting = [f"{len(result[k])} {what}" for k, what in (("open", "for the owner"), ("unmeasured", "for the live server")) if result[k]]
    gaps = result["problems"]
    site = f"NO, {len(result['failed'])} failed" if result["failed"] else ("not known yet" if todo or gaps else "yes, in what was asked")
    unfinished = [*([f"{todo} answer(s) missing or refused"] if todo else []), *(["the site was not fully measured, run site_audit.py again"] if gaps else [])]
    return [f"QUESTIONS FINISHED: {'NO, ' + '; '.join(unfinished) if unfinished else 'yes'}"
            + (f" (waiting: {', '.join(waiting)})" if waiting else ""), f"SITE IN ORDER: {site}"]


def print_summary(result: dict, code: int) -> None:
    for problem in result["problems"]:
        print(f"NOT MEASURED: {one_line(problem, 400)}")
    if result["stale"]:
        print("STALE: the snapshot changed since these answers were started; all evidence was re-checked "
              "against the new one. Re-read pages that changed.")
    answered = len(result["passed"]) + len(result["failed"]) + len(result["na"])
    print(f"Applicable {result['applicable']}: answered {answered}, passed {len(result['passed'])}, "
          f"failed {len(result['failed'])}, not applicable {len(result['na'])}, refused {len(result['refused'])}, "
          f"missing {len(result['missing'])}, open for owner {len(result['open'])}, "
          f"needs the live server {len(result['unmeasured'])}")
    for name, reason in result["features_off"].items():
        print(f"Switched off by hand: {one_line(name, 40)} ({one_line(reason)})")
    for key, title in SECTIONS:
        if result[key]:
            print(f"\n{title} ({len(result[key])})")
            for row in result[key]:
                print(f"  {one_line(row['id'], 60)}: {one_line(row['detail'], 400)}")
    print("\n" + "\n".join(verdict_lines(result)))
    print(f"\nexit {code}")


def run_gate(args: argparse.Namespace) -> int:
    snap = load_snapshot(args.snap)
    questions = load_questions(args.questions)
    meta, answers = load_answers(args.answers or args.snap / "answers.json")
    result = gate(snap, questions, meta, answers, load_traces(args.traces))
    code = exit_code(result)
    if args.json:
        print(json.dumps({**result, "exit": code}, ensure_ascii=False, indent=1))
    else:
        print_summary(result, code)
    return code


def build_parser() -> argparse.ArgumentParser:
    parser = sa.ArgParser(description="SEO review sheet and evidence gate.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("sheet", "gate"):
        p = sub.add_parser(name)
        p.add_argument("--snap", type=Path, required=True)
        p.add_argument("--questions", type=Path, default=REFERENCES / "questions.json")
        p.add_argument("--traces", type=Path, default=REFERENCES / "question-traces.json")
    sheet = sub.choices["sheet"]
    sheet.add_argument("--rule-map", type=Path, default=REFERENCES / "rule-map.json")
    sheet.add_argument("--previous", type=Path, metavar="OLD_SNAP", help="earlier snapshot: take over its answers whose evidence still holds")
    sheet.add_argument("--feature", action="append", default=[])
    sheet.add_argument("--no-feature", action="append", default=[], metavar="X=reason")
    sub.choices["gate"].add_argument("--answers", type=Path)
    sub.choices["gate"].add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    return sa.guarded(lambda: _main(argv), stopped=4)  # 3 = waits for the owner


def _main(argv: list[str] | None) -> int:
    args = build_parser().parse_args(argv)
    try:
        with cpu_limit.memory_cap(MEMORY), cpu_limit.cpu_limit(WORK_SECONDS):
            return run_sheet(args) if args.command == "sheet" else run_gate(args)
    except cpu_limit.TooSlow:
        print("review.py: a page of this site took too much computing time, nothing was judged", file=sys.stderr)
        return 4
    except MemoryError:
        print(f"review.py: the pages of this site need more than {MEMORY // 1024**3} GB of memory, nothing was judged", file=sys.stderr)
        return 4
    except (Broken, Usage) as exc:
        print(f"review.py: {one_line(exc, 400)}", file=sys.stderr)
        return 4
    except (OSError, KeyError, TypeError, AttributeError, ValueError) as exc:
        print(f"review.py: broken input: {one_line(repr(exc), 400)}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
