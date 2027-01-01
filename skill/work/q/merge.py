#!/usr/bin/env python3
"""Merge the question packets into references/{questions,schema-props,rule-map}.json.

Usage: python3 -I work/q/merge.py   (re-runnable; every decision is in merge-decisions.json)
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REFS = HERE.parent.parent / "references"
PACKETS = "ABCDEFGH"
SEVERITY = ("blocker", "high", "medium", "low")
LEVELS = ("required", "recommended")
# questions that a built folder or a local copy cannot answer (certificate, host variants, caching, bots, field speed)
LIVE = frozenset({"SPAM-01", "INDEX-01", "DUPLICATES-01", "STATUS-01", "CACHING-01", "HTTPS-01", "UX-02", "JAVASCRIPT-01"})


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def strictest(values) -> str:
    return min(values, key=SEVERITY.index)


def build_questions(packets: dict, decisions: dict) -> list[dict]:
    source = {q["id"][2:]: q for x in PACKETS for q in packets[x]["questions"]}  # "Q-A-X-01" -> "A-X-01"
    items: list[dict] = []
    by_source: dict[str, dict] = {}
    for spec in decisions["merge"]:
        parts = [source[s] for s in spec["from"]]
        item = {k: spec[k] for k in ("topic", "scope", "when", "ask", "evidence", "hint") if k in spec}
        item["severity"] = strictest(p["severity"] for p in parts)
        item["rules"] = [r for p in parts for r in p["rules"]]
        for s in spec["from"]:
            if s in by_source:
                raise SystemExit(f"{s}: merged twice")
            by_source[s] = item
        items.append(item)
    for key, q in source.items():
        if key in by_source or key in decisions["dissolved"]:
            continue
        item = {k: v for k, v in q.items() if k != "id"}
        item["rules"] = list(q["rules"])
        item.update(decisions["override"].get(key, {}))
        by_source[key] = item
        items.append(item)
    origin = {r: q for q in source.values() for r in q["rules"]}
    for rule, target in decisions["move"].items():
        item = by_source[target]
        item["rules"].append(rule)
        item["severity"] = strictest((item["severity"], origin[rule]["severity"]))
    for key in decisions["dissolved"]:
        lost = set(source[key]["rules"]) - set(decisions["move"])
        if lost:
            raise SystemExit(f"{key}: dissolved, but these rules have no target: {sorted(lost)}")
    # always first, then feature, then schema; stable inside a group
    items.sort(key=lambda q: (0 if q["when"] == "always" else 1 if q["when"].startswith("feature:") else 2, q["when"]))
    count: dict[str, int] = {}
    out = []
    for item in items:
        topic = re.sub(r"[^A-Z0-9]+", "-", item["topic"].upper()).strip("-")
        count[topic] = count.get(topic, 0) + 1
        short = f"{topic}-{count[topic]:02d}"
        out.append({"id": f"Q-{short}", **item, **({"live": True} if short in LIVE else {})})
    return out


def less_strict(old: str, new: str) -> str:
    return max((old, new), key=SEVERITY.index)


Props = dict[str, tuple[str, dict]]  # name -> (level, rules and expected type)


def joined_props(name: str, a: dict, b: dict, log: list[str]) -> Props:
    props: Props = {}
    for entry in (a, b):
        for level in LEVELS:
            for prop, spec in entry.get(level, {}).items():
                if prop not in props:
                    props[prop] = (level, {"rules": list(spec["rules"]), "expect": spec["expect"]})
                    continue
                old_level, have = props[prop]
                have["rules"] = list(dict.fromkeys(have["rules"] + spec["rules"]))
                if have["expect"] != spec["expect"]:
                    log.append(f"{name}.{prop}: expect {have['expect']} vs {spec['expect']} -> any")
                    have["expect"] = "any"
                if old_level != level:
                    # the type's own page (b) decides what is required; another page only relaxes, never tightens
                    keep = "required" if level == "required" else "recommended"
                    log.append(f"{name}.{prop}: {old_level} vs {level} -> {keep}")
                    props[prop] = (keep, have)
    return props


def joined_groups(name: str, a: dict, b: dict, props: Props, log: list[str]) -> tuple[list[dict], list[dict]]:
    """(the "one of" groups, value tests that came from separate properties). Takes the members of a group out of props."""
    one_of: list[dict] = []
    moved_values: list[dict] = []
    for group in a.get("one_of", []) + b.get("one_of", []):
        group = dict(group, rules=list(group["rules"]))
        single = {p: props[p] for p in group["props"] if p in props}
        # alternatives live in the group only, at the level of the text that states "one of";
        # a number format carried by the separate property survives as a value test
        for prop, (level, spec) in list(single.items()):
            if level == "recommended":
                del props[prop], single[prop]
                group["rules"] = list(dict.fromkeys(group["rules"] + spec["rules"]))
                if spec["expect"] == "number":
                    moved_values.append({"prop": prop, "test": "regex:^\\s*\\d+(\\.\\d+)?\\s*$",
                                         "rules": spec["rules"], "severity": "medium"})
                log.append(f"{name}.{prop}: separate recommended property -> one_of({'|'.join(group['props'])}), "
                           f"level {group.get('level', 'required')}")
        # a member required by one packet is only an alternative in the other
        for prop, (level, spec) in single.items():
            if level == "required":
                del props[prop]
                group["rules"] = list(dict.fromkeys(group["rules"] + spec["rules"]))
                log.append(f"{name}.{prop}: required vs one of {'|'.join(group['props'])} -> one_of")
        one_of.append(group)
    return one_of, moved_values


def relax_alternatives(name: str, b: dict, props: Props, log: list[str]) -> None:
    """A property outside the group that the other packet only allows through an alternative."""
    for prop, (level, spec) in list(props.items()):
        alternative_values = any(v["prop"] == prop for v in b.get("values", []))
        listed_in_b = any(prop in b.get(lv, {}) for lv in LEVELS)
        if level == "required" and b.get("one_of") and alternative_values and not listed_in_b:
            props[prop] = ("recommended", spec)
            log.append(f"{name}.{prop}: required vs not required (alternative: merchantReturnLink) -> recommended")


def joined_values(name: str, every: list[dict], log: list[str]) -> list[dict]:
    values: list[dict] = []
    for given in every:
        rule: dict[str, Any] = {**given, "rules": list(given["rules"])}
        kind = rule["test"].split(":")[0]
        for have in values:
            have_kind = have["test"].split(":")[0]
            same = have["prop"] == rule["prop"] and (
                have["test"] == rule["test"] or {have_kind, kind} == {"regex", "enum"} and rule["prop"] != "ratingValue")
            if not same:
                continue
            have["rules"] = list(dict.fromkeys(have["rules"] + rule["rules"]))
            if have["test"] != rule["test"]:
                keep = have["test"] if have_kind == "enum" else rule["test"]
                log.append(f"{name}.{rule['prop']}: regex vs enum -> enum (accepts bare name or any URL form)")
                have["test"] = keep
            if have["severity"] != rule["severity"]:
                log.append(f"{name}.{rule['prop']}: severity {have['severity']} vs {rule['severity']} -> "
                           f"{less_strict(have['severity'], rule['severity'])}")
                have["severity"] = less_strict(have["severity"], rule["severity"])
            break
        else:
            values.append(rule)
    return values


def merge_entry(name: str, a: dict, b: dict, log: list[str]) -> dict:
    """Union of two props entries for one type; a disagreement keeps the less strict requirement."""
    out = {"page": b["page"]}  # b = packet F, the type's own documentation page
    for key in ("subtypes", "nested_in"):
        out[key] = list(dict.fromkeys(a.get(key, []) + b.get(key, [])))
    props = joined_props(name, a, b, log)
    one_of, moved_values = joined_groups(name, a, b, props, log)
    relax_alternatives(name, b, props, log)
    for level in LEVELS:
        out[level] = {p: spec for p, (lv, spec) in props.items() if lv == level}
    if one_of:
        out["one_of"] = one_of
    if values := joined_values(name, a.get("values", []) + moved_values + b.get("values", []), log):
        out["values"] = values
    return out


def build_props(packets: dict, log: list[str]) -> dict:
    out = dict(packets["E"]["props"])
    for name, entry in packets["F"]["props"].items():
        out[name] = merge_entry(name, out[name], entry, log) if name in out else entry
    return dict(sorted(out.items()))


def props_index(props: dict) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for name, entry in props.items():
        pairs = [(p, s["rules"]) for level in LEVELS for p, s in entry.get(level, {}).items()]
        pairs += [("|".join(g["props"]), g["rules"]) for g in entry.get("one_of", [])]
        pairs += [(v["prop"], v["rules"]) for v in entry.get("values", [])]
        for prop, rules in pairs:
            for rule in rules:
                label = f"{name}.{prop}"
                if label not in index.setdefault(rule, []):
                    index[rule].append(label)
    return dict(sorted(index.items()))


def dump(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> int:
    packets = {x: load(HERE / f"out-{x}.json") for x in PACKETS}
    decisions = load(HERE / "merge-decisions.json")
    questions = build_questions(packets, decisions)
    log: list[str] = []
    props = build_props(packets, log)
    rule_map = {
        "scripted": dict(sorted((r, c) for x in PACKETS for r, c in packets[x].get("scripted", {}).items())),
        "props": props_index(props),
        "questions": dict(sorted((r, q["id"]) for q in questions for r in q["rules"])),
        "na": dict(sorted((r, w) for x in PACKETS for r, w in packets[x].get("na", {}).items())),
    }
    dump(REFS / "questions.json", {"version": 3, "questions": questions})
    dump(REFS / "schema-props.json", props)
    dump(REFS / "rule-map.json", rule_map)
    print(f"questions {len(questions)}; always {sum(q['when'] == 'always' for q in questions)}; "
          f"owner {sum(q['scope'] == 'owner' for q in questions)}; types {len(props)}; "
          + "; ".join(f"{k} {len(v)}" for k, v in rule_map.items()))
    print("\n".join(dict.fromkeys(log)))
    return 0


sys.exit(main())
