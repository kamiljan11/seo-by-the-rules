"""Checks of the merged reference files. Run: python3 -m unittest discover -s work/q -p test_merge.py"""
import ast
import json
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent


def load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_ids() -> set[str]:
    """CHECK_IDS of seo_audit.py (read from source, not imported) plus the ids listed in DESIGN-v3.md."""
    tree = ast.parse((ROOT / "scripts/seo_audit.py").read_text(encoding="utf-8"))
    names: dict[str, list[str]] = {}
    for node in tree.body:
        if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple)):
            continue
        target = node.targets[0]
        if isinstance(target, ast.Name) and target.id.endswith("_IDS"):
            found: list[str] = []
            for el in node.value.elts:
                if isinstance(el, ast.Constant):
                    found.append(str(el.value))
                elif isinstance(el, ast.Starred) and isinstance(el.value, ast.Name):
                    found += names[el.value.id]
            names[target.id] = found
    section = (ROOT / "DESIGN-v3.md").read_text(encoding="utf-8").split("## Check IDs")[1].split("## Finding")[0]
    return set(names["CHECK_IDS"]) | set(re.findall(r"`([a-z0-9]+\.[a-z0-9_]+)`", section))


class MergeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.questions = load(ROOT / "references/questions.json")["questions"]
        cls.props = load(ROOT / "references/schema-props.json")
        cls.map = load(ROOT / "references/rule-map.json")
        cls.wanted = {r["id"] for x in "ABCDEFGH" for r in load(HERE / f"in-{x}.json")}
        design = (ROOT / "DESIGN-v3.md").read_text(encoding="utf-8")
        body = design.split("## Feature vocabulary")[1].split("\n", 1)[1].split("\n\n")[0]
        cls.features = {f.strip() for f in body.replace("\n", " ").split(",") if f.strip()}

    def test_every_rule_in_exactly_one_part(self):
        self.assertEqual(len(self.wanted), 2826)
        seen: dict[str, list[str]] = {}
        for part in ("scripted", "props", "questions", "na"):
            for rule in self.map[part]:
                seen.setdefault(rule, []).append(part)
        self.assertEqual(sorted(self.wanted - set(seen)), [], "missing")
        self.assertEqual(sorted(set(seen) - self.wanted), [], "unknown")
        self.assertEqual({r: p for r, p in seen.items() if len(p) > 1}, {})

    def test_questions_and_map_agree(self):
        pairs = [(r, q["id"]) for q in self.questions for r in q["rules"]]
        self.assertEqual(len(pairs), len({r for r, _ in pairs}), "a rule is behind two questions")
        self.assertEqual(dict(pairs), self.map["questions"])

    def test_props_and_map_agree(self):
        found = set()
        for entry in self.props.values():
            for level in ("required", "recommended"):
                found.update(r for s in entry.get(level, {}).values() for r in s["rules"])
            for key in ("one_of", "values"):
                found.update(r for s in entry.get(key, []) for r in s["rules"])
        self.assertEqual(found, set(self.map["props"]))

    def test_merged_props_lose_no_property_or_rule(self):
        for x in "EF":
            for name, entry in load(HERE / f"out-{x}.json")["props"].items():
                merged = self.props[name]
                grouped = {p for g in merged.get("one_of", []) for p in g["props"]}
                for level in ("required", "recommended"):
                    for prop in entry.get(level, {}):
                        self.assertTrue(prop in merged["required"] or prop in merged["recommended"]
                                        or prop in grouped, f"{name}.{prop}")
                for key in ("applies_if", "skip_if"):
                    if key in entry:
                        self.assertEqual(merged[key], entry[key])

    def test_alternatives_are_not_also_single_properties(self):
        shared = set.intersection(*(set(load(HERE / f"out-{x}.json")["props"]) for x in "EF"))
        for name in sorted(shared):
            entry = self.props[name]
            for group in entry.get("one_of", []):
                for level in ("required", "recommended"):
                    self.assertEqual(sorted(set(group["props"]) & set(entry.get(level, {}))), [], f"{name}.{level}")

    def test_questions_well_formed(self):
        ids = [q["id"] for q in self.questions]
        self.assertEqual(len(ids), len(set(ids)))
        for q in self.questions:
            with self.subTest(q["id"]):
                self.assertRegex(q["id"], r"^Q-[A-Z0-9-]+-\d{2}$")
                self.assertLessEqual(len(q["ask"]), 450)
                self.assertGreaterEqual(len(q["ask"]), 40)
                self.assertTrue(1 <= len(q["rules"]) <= 15, len(q["rules"]))
                self.assertIn(q["scope"], ("page", "site", "owner"))
                self.assertIn(q["severity"], ("blocker", "high", "medium", "low"))
                self.assertIn(q["evidence"], ("quote", "absence", "owner"))
                self.assertEqual(q["scope"] == "owner", q["evidence"] == "owner")
                if q["evidence"] == "absence":
                    re.compile(q["hint"])
                when = q["when"]
                self.assertTrue(
                    when == "always"
                    or (when.startswith("feature:") and when[8:] in self.features)
                    or re.fullmatch(r"schema:[A-Z]\w*(,[A-Z]\w*)*", when), when)

    def test_scripted_ids_exist(self):
        known = check_ids()
        for rule, checks in self.map["scripted"].items():
            self.assertTrue(checks, rule)
            self.assertEqual(sorted(set(checks) - known), [], rule)


if __name__ == "__main__":
    unittest.main()
