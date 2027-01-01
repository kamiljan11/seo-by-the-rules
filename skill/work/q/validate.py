"""Gate for one packet: every rule assigned exactly once, questions well formed. Usage: python3 -I validate.py A"""
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
design = (ROOT / "DESIGN-v3.md").read_text(encoding="utf-8")
CHECKS = set(re.findall(r"`([a-z0-9]+\.[a-z0-9_]+)`", design))
CHECKS |= set(re.findall(r'"([a-z]+\.[a-z0-9_]+)"', (ROOT / "scripts/seo_audit.py").read_text(encoding="utf-8").split("CHECK_IDS = ")[0].split("ROBOTS_IDS = ")[1]))
FEATURES = {f.strip() for f in design.split("## Feature vocabulary")[1].split("\n", 1)[1].split("\n\n")[0].replace("\n", " ").split(",") if f.strip()}
KEYS = {"id", "topic", "scope", "when", "ask", "evidence", "hint", "severity", "rules"}
EXPECT = re.compile(r"^(text|url|image|date|datetime|duration|number|integer|boolean|any|enum:.+|type:.+)$")
TEST = re.compile(r"^(max_len:\d+|min:-?[\d.]+|max:-?[\d.]+|regex:.+|enum:.+|iso8601|absolute_url|not_future|currency|country|language)$")


def main() -> int:
    x = sys.argv[1]
    want = {r["id"] for r in json.loads((HERE / f"in-{x}.json").read_text(encoding="utf-8"))}
    d = json.loads((HERE / f"out-{x}.json").read_text(encoding="utf-8"))
    err: list[str] = []
    where: dict[str, list[str]] = {}

    def put(rid: str, place: str) -> None:
        where.setdefault(rid, []).append(place)

    qids = set()
    for q in d.get("questions", []):
        i = q.get("id", "?")
        if i in qids:
            err.append(f"{i}: duplicate question id")
        qids.add(i)
        if not re.fullmatch(rf"Q-{x}-[A-Z0-9-]+", i):
            err.append(f"{i}: id must look like Q-{x}-TOPIC-01")
        if set(q) - KEYS or (KEYS - {"hint"}) - set(q):
            err.append(f"{i}: keys {sorted(set(q) ^ KEYS)}")
            continue
        if q["scope"] not in ("page", "site", "owner"):
            err.append(f"{i}: scope {q['scope']}")
        if q["evidence"] not in ("quote", "absence", "owner"):
            err.append(f"{i}: evidence {q['evidence']}")
        if (q["scope"] == "owner") != (q["evidence"] == "owner"):
            err.append(f"{i}: scope owner <=> evidence owner")
        if q["severity"] not in ("blocker", "high", "medium", "low"):
            err.append(f"{i}: severity {q['severity']}")
        w = q["when"]
        if not (w == "always" or (w.startswith("feature:") and w[8:] in FEATURES) or re.fullmatch(r"schema:[A-Z]\w*(,[A-Z]\w*)*", w)):
            err.append(f"{i}: when {w!r} not allowed")
        if not 40 <= len(q["ask"]) <= 600:
            err.append(f"{i}: ask has {len(q['ask'])} chars (40-600)")
        if not 1 <= len(q["rules"]) <= 15:
            err.append(f"{i}: {len(q['rules'])} rules (1-15)")
        if q["evidence"] == "absence":
            try:
                if not q.get("hint"):
                    raise ValueError("needs a regex in hint")
                re.compile(q["hint"])
            except (re.error, ValueError) as e:
                err.append(f"{i}: absence hint: {e}")
        for r in q["rules"]:
            put(r, i)
    for r, ids in d.get("scripted", {}).items():
        put(r, "scripted")
        if not ids or set(ids) - CHECKS:
            err.append(f"{r}: unknown check {sorted(set(ids) - CHECKS)}")
    for r, why in d.get("na", {}).items():
        put(r, "na")
        if len(why) < 15:
            err.append(f"{r}: na needs a reason")
    for t, p in d.get("props", {}).items():
        seen: list[str] = []
        for lvl in ("required", "recommended"):
            for name, spec in p.get(lvl, {}).items():
                seen += spec["rules"]
                if not EXPECT.match(spec.get("expect", "")):
                    err.append(f"props {t}.{name}: expect {spec.get('expect')!r}")
        for o in p.get("one_of", []):
            seen += o["rules"]
        for v in p.get("values", []):
            seen += v["rules"]
            if not TEST.match(v.get("test", "")):
                err.append(f"props {t}.{v.get('prop')}: test {v.get('test')!r}")
        for r in dict.fromkeys(seen):
            if "props" not in where.get(r, []):
                put(r, "props")
    err += [f"{r}: missing" for r in sorted(want - set(where))]
    err += [f"{r}: not in the packet" for r in sorted(set(where) - want)]
    err += [f"{r}: assigned {len(p)} times {p}" for r, p in where.items() if len(p) > 1]
    n = d.get("questions", [])
    print(f"{x}: {len(want)} rules; questions {len(n)} (always {sum(q.get('when') == 'always' for q in n)}); scripted {len(d.get('scripted', {}))}; "
          f"props types {len(d.get('props', {}))}; na {len(d.get('na', {}))}; problems {len(err)}")
    print("\n".join(err[:60]))
    return 2 if err else 0


sys.exit(main())
