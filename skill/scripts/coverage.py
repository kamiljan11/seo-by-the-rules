#!/usr/bin/env python3
"""Rule catalogue tooling.

  coverage.py batches  --inventory research/inventory.json --n 10   # write research/batches/batch-XX.json (page -> rule-ID prefix)
  coverage.py check    --inventory research/inventory.json          # coverage gate: exit 1 if any page lacks rules or a zero-rule reason
  coverage.py manual-gate SHEET VERDICTS                            # exit 2 unless every manual rule of the site sheet is decided with evidence
                                                                    # (also exit 2 when either file is missing, unreadable or not a seo_audit sheet)
  coverage.py build                                                 # merge rules/*.json -> references/rules.json, rules.md, catalogue-meta.json
  coverage.py sample   --k 15 --seed N                              # random pages for the verifier

The research dir is $SEO_RESEARCH_DIR, else <root>/research when it has rules/, else the staging checkout.
All commands but manual-gate regenerate data: they refuse to run from an installed copy (under ~/.claude)
unless --force. build also refuses empty input and a catalogue < 90% of references/rules.json (--allow-shrink).
A wrong command line ends with 4.

Rule file format (rules/<slug>.json):
{"page": URL, "last_updated": "YYYY-MM-DD", "title": str, "prefix": "G-XXX",
 "zero_rule_reason": null | "description only, no recommendations",
 "rules": [{"id": "G-XXX-01", "kind": "must|must_not|should|should_not|avoid|may|fact",
            "text": "near-verbatim wording (CC BY 4.0, attributed)", "anchor": "#section-id",
            "check": "auto:<seo_audit check id>|manual|n/a", "severity": "blocker|high|medium|low"}]}
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import random
import re
import sys
from pathlib import Path
from typing import Any, NoReturn

ROOT = Path(__file__).resolve().parent.parent
STAGING = "~/seo-research"


def research_dir() -> Path:
    env = os.environ.get("SEO_RESEARCH_DIR")
    if env:
        return Path(env).expanduser().resolve()
    local = ROOT / "research"
    return local if (local / "rules").is_dir() else Path(STAGING).expanduser() / "research"


RESEARCH = research_dir()
RULES = RESEARCH / "rules"
MIN_KEPT = 0.9  # build refuses a catalogue smaller than this share of the existing one
KINDS = {"must", "must_not", "should", "should_not", "avoid", "may", "fact"}
SEVERITIES = {"blocker", "high", "medium", "low"}


def live_pages(inv: dict) -> dict[str, dict]:
    """Unique 200 pages keyed by final path (redirect aliases collapsed)."""
    out = {}
    for e in inv["pages"].values():
        if e.get("status") == 200 and e.get("text_file") and not re.search(r"\.(png|jpe?g|gif|svg|webp|pdf)$", e["final_url"]):
            out[e["final_url"]] = e
    return out


def slug_of(url: str) -> str:
    return url.split("developers.google.com/", 1)[1].strip("/").replace("/", "__")


def prefixes(urls: list[str]) -> dict[str, str]:
    """Deterministic short rule-ID prefix per page, e.g. G-SPAM-POLICIES; collisions get the parent segment."""
    out, used = {}, set()
    for u in sorted(urls):
        segs = [s for s in u.split("developers.google.com/", 1)[1].strip("/").split("/") if s not in ("docs",)]
        p = "G-ROOT"
        for depth in range(1, len(segs) + 1):
            p = "G-" + "-".join(segs[-depth:]).upper().replace("_", "-")
            p = re.sub(r"[^A-Z0-9-]", "", p)[:40]
            if p not in used:
                break
        used.add(p)
        out[u] = p
    return out


def is_installed_copy() -> bool:
    """True when this script lives under ~/.claude (the installed skill), by literal or resolved path."""
    claude = Path.home() / ".claude"
    pairs = ((ROOT, claude.resolve()), (Path(os.path.abspath(__file__)), claude))
    return any(path.is_relative_to(base) for path, base in pairs)


def fail(msg: str) -> int:
    print(f"ERROR: {msg}", file=sys.stderr)
    return 1


def catalogue_problem(files: list[Path]) -> str | None:
    """Why these rule files cannot be gated (none, or not a single rule), else None. Invalid JSON is left to the caller."""
    if not files:
        return f"empty catalogue: no rule files in {RULES}"
    for f in files:
        if not f.is_file():
            return f"missing rule file {f}"
        try:
            if json.loads(f.read_text(encoding="utf-8")).get("rules"):
                return None
        except json.JSONDecodeError:
            return None
    return f"empty catalogue: 0 rules in {len(files)} files under {RULES}"


def validate(data: dict, path: Path) -> list[str]:
    errs = []
    rules = data.get("rules", [])
    if not rules and not data.get("zero_rule_reason"):
        errs.append(f"{path.name}: 0 rules and no zero_rule_reason")
    ids = set()
    for r in rules:
        rid = r.get("id", "")
        if not rid.startswith(data.get("prefix", "?") + "-"):
            errs.append(f"{path.name}: id {rid!r} does not use prefix {data.get('prefix')}")
        if rid in ids:
            errs.append(f"{path.name}: duplicate id {rid}")
        ids.add(rid)
        if r.get("kind") not in KINDS:
            errs.append(f"{path.name}: {rid} bad kind {r.get('kind')!r}")
        if r.get("severity") not in SEVERITIES:
            errs.append(f"{path.name}: {rid} bad severity {r.get('severity')!r}")
        if not r.get("text", "").strip():
            errs.append(f"{path.name}: {rid} empty text")
        if not str(r.get("check", "")).startswith(("auto:", "manual", "n/a")):
            errs.append(f"{path.name}: {rid} bad check {r.get('check')!r}")
        elif r["check"].startswith("auto:") and r["check"][5:] not in audit_check_ids():
            errs.append(f"{path.name}: {rid} check {r['check']!r} is not emitted by seo_audit.py")
    return errs


def audit_check_ids() -> set[str]:
    """Finding ids seo_audit.py can emit: its CHECK_IDS plus the CWV metrics."""
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import seo_audit  # lazy: manual-gate and build of manual-only rules work without it

    return set(seo_audit.CHECK_IDS) | {"cwv.lcp", "cwv.inp", "cwv.cls"}


def cmd_batches(a) -> int:
    inv = json.loads(Path(a.inventory).read_text(encoding="utf-8"))
    pages = live_pages(inv)
    pre = prefixes(list(pages))
    out = RESEARCH / "batches"
    out.mkdir(parents=True, exist_ok=True)
    urls = sorted(pages)
    size = -(-len(urls) // a.n)
    for i in range(a.n):
        chunk = urls[i * size:(i + 1) * size]
        if not chunk:
            continue
        items = [{"url": u, "prefix": pre[u], "last_updated": pages[u].get("last_updated"), "title": pages[u].get("title"),
                  "text_file": str(RESEARCH / "raw-docs" / pages[u]["text_file"]),
                  "rules_file": str(RULES / f"{slug_of(u)}.json")} for u in chunk]
        (out / f"batch-{i + 1:02d}.json").write_text(json.dumps(items, indent=1), encoding="utf-8")
    print(f"{len(urls)} pages -> {a.n} batches of <= {size}")
    return 0


def cmd_check(a) -> int:
    problem = catalogue_problem(sorted(RULES.glob("*.json")))
    if problem:
        return fail(problem)
    inv = json.loads(Path(a.inventory).read_text(encoding="utf-8"))
    pages = live_pages(inv)
    if not pages:
        return fail(f"no live pages in inventory {a.inventory}")
    cov, errs, missing = {}, [], []
    for u in sorted(pages):
        f = RULES / f"{slug_of(u)}.json"
        if not f.exists():
            missing.append(u)
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            errs.append(f"{f.name}: invalid JSON {e}")
            continue
        errs += validate(data, f)
        if data.get("last_updated") != pages[u].get("last_updated"):
            errs.append(f"{f.name}: last_updated {data.get('last_updated')} != inventory {pages[u].get('last_updated')}")
        cov[u] = {"rules": len(data.get("rules", [])), "zero_rule_reason": data.get("zero_rule_reason"), "last_updated": data.get("last_updated")}
    total = sum(v["rules"] for v in cov.values())
    zero = [u for u, v in cov.items() if v["rules"] == 0]
    (RESEARCH / "coverage.json").write_text(json.dumps({"pages": len(pages), "covered": len(cov), "rules": total, "zero_rule_pages": {u: cov[u]["zero_rule_reason"] for u in zero}, "missing": missing, "errors": errs, "per_page": cov}, indent=1), encoding="utf-8")
    print(f"{len(pages)} pages, {len(cov)} with rule files, {total} rules, {len(zero)} zero-rule pages (all with reason: {all(cov[u]['zero_rule_reason'] for u in zero)}), {len(missing)} missing, {len(errs)} errors")
    for line in (missing[:20] + errs[:40]):
        print("  ", line)
    return 1 if (missing or errs) else 0


def shrink_problem(new_count: int, existing: Path) -> str | None:
    if not existing.exists():
        return None
    try:
        old_count = len(json.loads(existing.read_text(encoding="utf-8")))
    except json.JSONDecodeError:
        return f"{existing} is not valid JSON, cannot compare sizes (use --allow-shrink to overwrite)"
    if new_count < MIN_KEPT * old_count:
        return f"new catalogue has {new_count} rules, existing {old_count}: below {MIN_KEPT:.0%} (use --allow-shrink if intended)"
    return None


def duplicate_ids(allr: list[dict], files: list[str]) -> list[str]:
    """One line per rule id used more than once, naming the files (files[i] is the source of allr[i])."""
    seen: dict[str, list[str]] = {}
    for r, name in zip(allr, files, strict=True):
        seen.setdefault(r["id"], []).append(name)
    return [f"{rid} in {', '.join(names)}" for rid, names in sorted(seen.items()) if len(names) > 1]


def cmd_build(a, out_dir: Path | None = None) -> int:
    out_dir = out_dir or ROOT / "references"
    problem = catalogue_problem(sorted(RULES.glob("*.json")))
    if problem:
        return fail(f"{problem}; nothing written")
    allr, md = [], ["# Google Search Central — full rule catalogue", "",
                    "Generated by scripts/coverage.py build. Text near-verbatim from developers.google.com, licensed CC BY 4.0 (Google). Each rule: ID · kind · severity · check · text · source.", ""]
    sources: list[str] = []
    for f in sorted(RULES.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        md.append(f"## {data.get('title')} — {data['page']} (updated {data.get('last_updated')})")
        if not data.get("rules"):
            md.append(f"_No rules: {data.get('zero_rule_reason')}_")
        for r in data.get("rules", []):
            allr.append({**r, "page": data["page"], "last_updated": data.get("last_updated")})
            sources.append(f.name)
            kind = f"{r['kind']} (ambiguous)" if r.get("ambiguous") else r["kind"]
            md.append(f"- **{r['id']}** · {kind} · {r['severity']} · {r['check']} — {r['text']} ([src]({data['page']}{r.get('anchor', '')}))")
        md.append("")
    if not allr:
        return fail(f"empty catalogue: 0 rules under {RULES}; nothing written")
    dups = duplicate_ids(allr, sources)
    if dups:
        return fail(f"duplicate rule ids ({len(dups)}): {'; '.join(dups[:10])}; nothing written")
    problem = None if a.allow_shrink else shrink_problem(len(allr), out_dir / "rules.json")
    if problem:
        return fail(f"{problem}; nothing written")
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(allr, indent=1, ensure_ascii=False).encode("utf-8")
    (out_dir / "rules.json").write_bytes(payload)
    meta = {"count": len(allr), "sha256": hashlib.sha256(payload).hexdigest(),
            "built_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")}
    (out_dir / "catalogue-meta.json").write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    write_checklist(allr, out_dir)
    (out_dir / "rules.md").write_text("\n".join(md), encoding="utf-8")
    print(f"{len(allr)} rules -> references/rules.json, references/rules.md, references/catalogue-meta.json")
    return 0


CORE_PATHS = ("/search/docs/essentials", "/search/docs/fundamentals", "/search/docs/crawling-indexing", "/crawling/docs",
              "/search/docs/appearance/title-link", "/search/docs/appearance/snippet", "/search/docs/appearance/google-images",
              "/search/docs/appearance/favicon", "/search/docs/appearance/site-names", "/search/docs/appearance/page-experience",
              "/search/docs/appearance/core-web-vitals", "/search/docs/appearance/avoid-intrusive", "/search/docs/specialty/international",
              "/search/docs/appearance/structured-data/intro", "/search/docs/appearance/structured-data/sd-policies",
              "/search/docs/appearance/structured-data/organization", "/search/docs/appearance/structured-data/local-business",
              "/search/docs/appearance/structured-data/article", "/search/docs/appearance/structured-data/breadcrumb")


# core pages whose rules only matter in a given situation (video, news, AMP, site move, error triage)
SITUATIONAL = ("video-sitemaps", "news-sitemap", "image-sitemaps", "/amp", "site-move", "dns-network", "troubleshoot",
               "multi-regional", "mobile-sites-mobile-first")


def write_checklist(allr: list[dict], out_dir: Path) -> None:
    """Three tiers: A = automated checks (seo_audit.py), B = minimum manual blocker/high list from core pages,
    C = index of feature/situational pages whose full rule list (rules.md) is loaded only when the site uses it."""
    live = [r for r in allr if r.get("check") != "n/a"]

    def is_core(r: dict) -> bool:
        return any(c in r["page"] for c in CORE_PATHS) and not any(x in r["page"] for x in SITUATIONAL)

    auto: dict[str, list[str]] = {}
    for r in live:
        if r["check"].startswith("auto:"):
            auto.setdefault(r["check"][5:], []).append(r["id"])
    manual = [r for r in live if r["check"] == "manual" and r["severity"] in ("blocker", "high") and is_core(r)]
    feature: dict[str, int] = {}
    for r in live:
        if not is_core(r):
            feature[r["page"]] = feature.get(r["page"], 0) + 1
    md = ["# Build / do-seo checklist (generated by coverage.py build from rules.json)", "",
          "A writing aid for every new site and every `rób SEO` run: what to get right in the code before the first build. It is NOT a second gate and nobody fills it in.",
          "The one gate of a site is `gate.py` (SKILL.md, The gate).", "",
          "## A. Automated: `seo_audit.py` (finding id -> Google rule ids it enforces)", "",
          "For one page or a draft: `python3 scripts/seo_audit.py --file page.html --base <final URL> --fail-on high` exit 0. Each finding prints its rule ids.",
          "`auto:` = the script tests part of the rule (e.g. robots block, presence of lastmod); a rule passes only when the check passes AND its full text holds (accurate dates, every page, rendered DOM).", ""]
    md += [f"- `{k}`: {', '.join(sorted(v))}" for k, v in sorted(auto.items())]
    md += ["", f"## B. Manual, blocker/high from core pages: the minimum, not the full list ({len(manual)} rules)", "",
           "The complete list for a site is the question sheet of `review.py sheet`, closed by `review.py gate`.",
           "It adds rules for the features the site uses and can leave out rules below that do not apply to it.",
           "Read it while writing; the answers that count are the ones in the sheet.", ""]
    page = None
    for r in sorted(manual, key=lambda x: (x["page"], x["id"])):
        if r["page"] != page:
            page = r["page"]
            md += ["", f"### {page}"]
        md.append(f"- **{r['id']}** ({r['severity']}) {r['text']}")
    md += ["", "## C. Feature / situational pages: load the page's section in rules.md when the site uses it", "",
           "Examples: Product/Offer markup -> merchant-listing + product pages; Event markup -> event; video on page -> video + video-sitemaps;",
           "domain or URL change -> site-move pages; medium/low rules of core pages also live in rules.md.", ""]
    md += [f"- {pg} ({n} rules)" for pg, n in sorted(feature.items())]
    (out_dir / "build-checklist.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"checklist: A {len(auto)} auto checks, B {len(manual)} manual rules, C {len(feature)} feature pages -> references/build-checklist.md")


NORMATIVE = re.compile(
    r"\b(must|should|shouldn't|don't|do not|avoid|required|recommended|we recommend|make sure|be sure|never|"
    r"need to|can't|cannot|isn't supported|not supported|doesn't support|ignores?|is no longer)\b", re.IGNORECASE)


def normative_sentences(text: str) -> list[str]:
    """Prose sentences of a saved page that carry an instruction word (code-like lines dropped)."""
    prose = [ln.strip() for ln in text.splitlines()[3:]
             if ln.strip() and not ln.lstrip().startswith(("<", "{", "}", "[#", "\"", "//"))
             and ln.count(";") < 2 and ln.count("{") == 0]
    joined = " ".join(prose)
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z\-])|\s-\s", joined)
    return [x for x in sentences if NORMATIVE.search(x)]


STOP = frozenset(["that", "this", "with", "your", "from", "have", "will", "they", "them", "their", "there", "which", "when", "what", "about", "into", "than", "then", "more", "most", "also", "only", "such", "these", "those", "other", "some", "page", "pages", "google", "search", "site", "sites", "content", "example", "using", "use", "used"])


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z0-9_-]{3,}", text.lower()) if w not in STOP}


def unmatched_sentences(sentences: list[str], rules: list[dict], min_cover: float) -> list[str]:
    """Sentences whose content words are not covered (>= min_cover) by any single rule text of the page."""
    rule_words = [_words(r.get("text", "") + " " + r.get("note", "")) for r in rules]
    out = []
    for sent in sentences:
        w = _words(sent)
        if len(w) < 3:
            continue
        best = max((len(w & rw) / len(w) for rw in rule_words), default=0.0)
        if best < min_cover:
            out.append(sent)
    return out


LEDGER = RESEARCH / "verify" / "adjudicated.json"


def sentence_key(sentence: str) -> str:
    return hashlib.sha1(" ".join(sentence.split()).encode()).hexdigest()[:12]


def cmd_density(a) -> int:
    """Mechanical whole-catalogue check: every normative sentence of every page must match a rule
    (word overlap) or carry a verdict in research/verify/adjudicated.json (covered/added/not_rule)."""
    problem = catalogue_problem(sorted(RULES.glob("*.json")))
    if problem:
        return fail(problem)
    inv = json.loads(Path(a.inventory).read_text(encoding="utf-8"))
    ledger: dict[str, dict] = json.loads(LEDGER.read_text(encoding="utf-8")) if LEDGER.exists() else {}
    for part in sorted((RESEARCH / "verify" / "adj").glob("part-*.json")):  # written by parallel adjudicators
        for slug, verdicts in json.loads(part.read_text(encoding="utf-8")).items():
            ledger.setdefault(slug, {}).update(verdicts)
    rows = []
    for final_url, page in live_pages(inv).items():
        slug = slug_of(final_url)
        txt = RESEARCH / "raw-docs" / page["text_file"]
        rf = RULES / f"{slug}.json"
        if not txt.exists() or not rf.exists():
            continue
        sents = normative_sentences(txt.read_text(encoding="utf-8"))
        rules = json.loads(rf.read_text(encoding="utf-8"))["rules"]
        done = ledger.get(slug, {})
        ids = {r["id"] for r in rules}
        bad = [k for k, v in done.items() if v.get("verdict") in ("covered", "added") and v.get("rule_id") not in ids]
        if bad:
            print(f"  ledger error {slug}: verdict points to missing rule id ({len(bad)})")
        miss = [x for x in unmatched_sentences(sents, rules, a.min_cover) if sentence_key(x) not in done]
        n_norm, n_rules = len(sents), len(rules)
        ratio = n_rules / n_norm if n_norm else None
        flag = (n_norm >= a.min_norm and n_rules < a.threshold * n_norm) or len(miss) > a.max_unmatched
        rows.append({"slug": slug, "normative": n_norm, "rules": n_rules, "ratio": round(ratio, 2) if ratio else None,
                     "unmatched": len(miss), "unmatched_sentences": [{"key": sentence_key(x), "text": x} for x in miss],
                     "adjudicated": len(done), "flag": flag})
    if not rows:
        return fail(f"nothing to measure: no inventory page has both a text file and a rule file under {RESEARCH}")
    rows.sort(key=lambda r: -r["unmatched"])
    out = RESEARCH / "verify" / "density.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    flagged = [r for r in rows if r["flag"]]
    md = ["| page | normative sentences | rules | rules/sentences | sentences without a matching rule | flag |",
          "|---|---|---|---|---|---|"]
    md += [f"| {r['slug']} | {r['normative']} | {r['rules']} | {r['ratio']} | {r['unmatched']} | {'RE-EXTRACT' if r['flag'] else ''} |"
           for r in rows]
    (RESEARCH / "verify" / "density.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"{len(rows)} pages, {len(flagged)} flagged (rules < {a.threshold} x normative sentences, min {a.min_norm})")
    for r in flagged:
        print(f"  {r['slug']}: {r['normative']} sentences, {r['rules']} rules, {r['unmatched']} unmatched")
    return 1 if flagged else 0


KINDS2 = RESEARCH / "verify" / "kinds2"
ROWS = {f"D{i}" for i in range(1, 13)}
ROW_KINDS = {"D1": {"must"}, "D2": {"must_not"}, "D3": {"must"}, "D4": {"must", "must_not"}, "D5": {"must", "must_not"},
             "D6": {"should"}, "D7": {"should_not", "avoid"}, "D8": {"should", "should_not", "avoid"}, "D9": {"may"},
             "D10": {"fact"}, "D11": {"should", "may"}, "D12": {"must_not"}}


def _norm_text(t: str) -> str:
    t = t.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(re.sub(r"[^\w'%./:-]+", " ", t.lower()).split())


def in_scope(rule: dict) -> bool:
    return rule.get("kind") != "may"


def kinds_gate(part_files: list[Path], slugs: list[str] | None) -> list[str]:
    """Validate strength verdicts: quote copied from the page, decision row, rule kind consistent with verdict."""
    verdicts: dict[str, dict] = {}
    for pf in part_files:
        verdicts.update(json.loads(pf.read_text(encoding="utf-8")))
    probs: list[str] = []
    files = [RULES / f"{s}.json" for s in slugs] if slugs else sorted(RULES.glob("*.json"))
    for rf in files:
        slug = rf.stem
        rules = {r["id"]: r for r in json.loads(rf.read_text(encoding="utf-8"))["rules"]}
        page = _norm_text((RESEARCH / "raw-docs" / f"{slug}.txt").read_text(encoding="utf-8"))
        for rid, r in rules.items():
            v = verdicts.get(rid)
            if v is None:
                if in_scope(r) and "split from" not in r.get("note", ""):
                    probs.append(f"{rid}: no verdict")
                continue
            q = _norm_text(v.get("quote", ""))
            if len(q.split()) < 3 or q not in page:
                probs.append(f"{rid}: quote not found verbatim in page text")
            if v.get("row") not in ROWS:
                probs.append(f"{rid}: bad row {v.get('row')!r}")
            verdict = v.get("verdict")
            if verdict not in ("kept", "changed", "split", "ambiguous"):
                probs.append(f"{rid}: bad verdict {verdict!r}")
            elif verdict == "ambiguous":
                if not r.get("ambiguous") or r.get("kind") not in ("should", "should_not", "avoid"):
                    probs.append(f"{rid}: ambiguous verdict but rule not flagged / kind not should")
            else:
                if verdict in ("kept", "changed") and r.get("kind") not in ROW_KINDS.get(v.get("row") or "", set()):
                    probs.append(f"{rid}: kind {r.get('kind')} does not fit row {v.get('row')}")
                if verdict == "split":
                    nid = v.get("new_id")
                    if nid not in rules or rules[nid].get("kind") not in ("must", "must_not"):
                        probs.append(f"{rid}: split new_id {nid!r} missing or not must")
    return probs


def cmd_kinds_gate(a) -> int:
    parts = [Path(a.part)] if a.part else sorted(KINDS2.glob("part-*.json"))
    slugs = None
    if a.part:
        todo = Path(a.part).with_name(Path(a.part).name.replace("part-", "todo-"))
        slugs = json.loads(todo.read_text(encoding="utf-8"))
    problem = catalogue_problem([RULES / f"{s}.json" for s in slugs] if slugs else sorted(RULES.glob("*.json")))
    if problem:
        return fail(problem)
    probs = kinds_gate(parts, slugs)
    for x in probs[:60]:
        print("  " + x)
    scope = "part" if a.part else "catalogue"
    print(f"kinds-gate ({scope}): {len(probs)} problems")
    return 1 if probs else 0


def cmd_sample(a) -> int:
    inv = json.loads((RESEARCH / "inventory.json").read_text(encoding="utf-8"))
    urls = sorted(live_pages(inv))
    for u in random.Random(a.seed).sample(urls, min(a.k, len(urls))):
        print(u)
    return 0


MANUAL_VERDICTS = ("yes", "no", "n/a")


def manual_gate(sheet: dict, verdicts: dict, known_ids: set[str]) -> list[str]:
    """Every rule in the manual sheet needs {verdict: yes|no|n/a, evidence: non-empty}; 'no' = rule broken (blocks done)."""
    probs: list[str] = []
    for rid in sheet.get("rule_ids", []):
        v = verdicts.get(rid)
        if rid not in known_ids:
            probs.append(f"{rid}: not in references/rules.json (stale sheet? rebuild it)")
        if not isinstance(v, dict):
            probs.append(f"{rid}: no verdict")
            continue
        if v.get("verdict") not in MANUAL_VERDICTS:
            probs.append(f"{rid}: verdict must be one of {MANUAL_VERDICTS}, got {v.get('verdict')!r}")
        if len(str(v.get("evidence", "")).strip()) < 4:
            probs.append(f"{rid}: evidence missing (URL, selector, file:line or screenshot path)")
        if v.get("verdict") == "no":
            probs.append(f"{rid}: rule NOT met — fix it, then set yes with evidence")
    extra = set(verdicts) - set(sheet.get("rule_ids", []))
    if extra:
        probs.append(f"{len(extra)} verdicts for IDs not in the sheet (ignored): {sorted(extra)[:5]}")
    return probs


def _load_json(path: str, what: str) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as e:
        raise ValueError(f"cannot read {what} file {path}: {e.strerror}") from e
    except ValueError as e:  # bad JSON or bad UTF-8
        raise ValueError(f"{what} file {path} is not valid JSON: {e}") from e


def load_gate_inputs(sheet_path: str, verdicts_path: str) -> tuple[dict, dict]:
    """Sheet and verdicts, or ValueError/TypeError when the gate would have nothing trustworthy to check."""
    sheet = _load_json(sheet_path, "sheet")
    ids = sheet.get("rule_ids") if isinstance(sheet, dict) else None
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError(f"sheet {sheet_path} has no rule_ids list of strings (not a seo_audit.py --manual-sheet file?)")
    if sheet.get("count") != len(ids):
        raise ValueError(f"sheet {sheet_path}: count {sheet.get('count')!r} != {len(ids)} rule_ids (truncated or edited; regenerate it)")
    if not ids and "features_detected" not in sheet:
        raise ValueError(f"sheet {sheet_path} is empty and has no features_detected: not produced by seo_audit.py")
    verdicts = _load_json(verdicts_path, "verdicts")
    if not isinstance(verdicts, dict):
        raise TypeError(f"verdicts file {verdicts_path} must hold an object: rule id -> {{verdict, evidence}}")
    return sheet, verdicts


def cmd_manual_gate(a) -> int:
    try:
        sheet, verdicts = load_gate_inputs(a.sheet, a.verdicts)
    except (ValueError, TypeError) as e:
        print(f"manual-gate: REFUSED: {e}", file=sys.stderr)
        return 2
    rules_file = ROOT / "references" / "rules.json"
    known = {r["id"] for r in json.loads(rules_file.read_text(encoding="utf-8"))}
    probs = manual_gate(sheet, verdicts, known)
    blocking = [p for p in probs if "(ignored)" not in p]
    for p in probs:
        print(p)
    done = sum(1 for rid in sheet["rule_ids"] if isinstance(verdicts.get(rid), dict) and verdicts[rid].get("verdict") in ("yes", "n/a"))
    print(f"manual-gate: {done}/{len(sheet['rule_ids'])} decided and met, {len(blocking)} problems")
    return 2 if blocking else 0


class ArgParser(argparse.ArgumentParser):
    """A wrong command line is 4: argparse's own 2 means "rules not decided" in manual-gate. This file stands alone, so no import."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(4, f"{self.prog}: error: {message}\n")


def main() -> int:
    ap = ArgParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    maint = ArgParser(add_help=False)
    maint.add_argument("--force", action="store_true", help="run even from an installed copy under ~/.claude")
    b = sub.add_parser("batches", parents=[maint])
    b.add_argument("--inventory", default=str(RESEARCH / "inventory.json"))
    b.add_argument("--n", type=int, default=10)
    c = sub.add_parser("check", parents=[maint])
    c.add_argument("--inventory", default=str(RESEARCH / "inventory.json"))
    bd = sub.add_parser("build", parents=[maint])
    bd.add_argument("--allow-shrink", action="store_true", help="accept a catalogue < 90%% of references/rules.json")
    dn = sub.add_parser("density", parents=[maint])
    dn.add_argument("--inventory", default=str(RESEARCH / "inventory.json"))
    dn.add_argument("--threshold", type=float, default=0.6)
    dn.add_argument("--min-norm", type=int, default=5)
    dn.add_argument("--min-cover", type=float, default=0.5, help="share of a sentence's content words one rule must contain")
    dn.add_argument("--max-unmatched", type=int, default=0)
    kg = sub.add_parser("kinds-gate", parents=[maint])
    kg.add_argument("--part", help="one part file; default: all parts, whole catalogue")
    s = sub.add_parser("sample", parents=[maint])
    s.add_argument("--k", type=int, default=15)
    s.add_argument("--seed", type=int, default=1)
    mg = sub.add_parser("manual-gate", help="exit 2 unless every manual rule in the sheet has yes/n/a + evidence")
    mg.add_argument("sheet")
    mg.add_argument("verdicts")
    a = ap.parse_args()
    if a.cmd != "manual-gate":  # manual-gate only reads references/rules.json and must work in the install
        if is_installed_copy() and not a.force:
            return fail(f"installed copy: regenerate only in staging {STAGING} (or pass --force)")
        print(f"research dir: {RESEARCH}", flush=True)
    return {"manual-gate": cmd_manual_gate, "batches": cmd_batches, "check": cmd_check, "build": cmd_build, "sample": cmd_sample, "density": cmd_density, "kinds-gate": cmd_kinds_gate}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
