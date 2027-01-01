"""Guards of coverage.py: build input/shrink, empty catalogue gates, installed-copy refusal, SEO_RESEARCH_DIR.

Every run uses a copy of the script inside a temp dir, so the real research/ and references/ are never touched.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import coverage as cov
import seo_audit as sa

SCRIPT = Path(__file__).resolve().parent / "coverage.py"
PAGE = "https://developers.google.com/search/docs/essentials"
SLUG = "search__docs__essentials"
OUTPUTS = ("rules.json", "rules.md", "build-checklist.md", "catalogue-meta.json")


def rule(n: int) -> dict:
    return {"id": f"G-ESS-{n:02d}", "kind": "must", "text": f"rule number {n}", "anchor": "#a",
            "check": "manual", "severity": "high"}


class Sandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.install(self.home / "staging")
        self.refs = self.root / "references"

    def install(self, root: Path) -> Path:
        (root / "scripts").mkdir(parents=True)
        (root / "references").mkdir()
        shutil.copy(SCRIPT, root / "scripts" / "coverage.py")
        return root

    def research(self, path: Path, n_rules: int | None) -> Path:
        """Research dir with an inventory and (unless n_rules is None) one rule file."""
        (path / "rules").mkdir(parents=True, exist_ok=True)
        page = {"status": 200, "text_file": f"{SLUG}.txt", "final_url": PAGE, "last_updated": "2026-01-01"}
        (path / "inventory.json").write_text(json.dumps({"pages": {PAGE: page}}))
        if n_rules is not None:
            data = {"page": PAGE, "prefix": "G-ESS", "title": "t", "last_updated": "2026-01-01",
                    "zero_rule_reason": None if n_rules else "description only",
                    "rules": [rule(i) for i in range(1, n_rules + 1)]}
            (path / "rules" / f"{SLUG}.json").write_text(json.dumps(data))
        return path

    def run_cov(self, *args: str, root: Path | None = None, research: Path | None = None):
        env = {k: v for k, v in os.environ.items() if k != "SEO_RESEARCH_DIR"}
        env["HOME"] = str(self.home)
        if research:
            env["SEO_RESEARCH_DIR"] = str(research)
        script = (root or self.root) / "scripts" / "coverage.py"
        return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, env=env, check=False)

    def existing(self, n: int) -> None:
        (self.refs / "rules.json").write_text(json.dumps([rule(i) for i in range(n)]))

    def written(self) -> list[str]:
        return sorted(p.name for p in self.refs.iterdir())


class BuildGuard(Sandbox):
    def test_missing_or_empty_input_writes_nothing(self):
        for n_rules in (None, 0):
            with self.subTest(n_rules=n_rules):
                self.research(self.root / "research", n_rules)
                r = self.run_cov("build", "--allow-shrink")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("empty catalogue", r.stderr)
                self.assertEqual(self.written(), [])

    def test_missing_research_dir(self):
        r = self.run_cov("build", research=self.home / "nowhere")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.written(), [])

    def test_shrink_refused_then_allowed(self):
        self.research(self.root / "research", 8)
        self.existing(10)
        before = (self.refs / "rules.json").read_text()
        r = self.run_cov("build")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("--allow-shrink", r.stderr)
        self.assertEqual((self.refs / "rules.json").read_text(), before)
        self.assertEqual(self.written(), ["rules.json"])
        r = self.run_cov("build", "--allow-shrink")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(json.loads((self.refs / "rules.json").read_text())), 8)

    def test_ninety_percent_passes_and_writes_all_outputs(self):
        self.research(self.root / "research", 9)
        self.existing(10)
        r = self.run_cov("build")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.written(), sorted(OUTPUTS))

    def test_corrupt_existing_catalogue_is_not_overwritten(self):
        self.research(self.root / "research", 3)
        (self.refs / "rules.json").write_text("{broken")
        self.assertEqual(self.run_cov("build").returncode, 1)
        self.assertEqual((self.refs / "rules.json").read_text(), "{broken")


class EmptyCatalogueGates(Sandbox):
    def test_empty_and_missing_catalogue_fail(self):
        for n_rules in (None, 0):
            self.research(self.root / "research", n_rules)
            for cmd in ("kinds-gate", "check", "density"):
                with self.subTest(cmd=cmd, n_rules=n_rules):
                    r = self.run_cov(cmd)
                    self.assertEqual(r.returncode, 1, r.stdout)
                    self.assertIn("empty catalogue", r.stderr)
                    self.assertNotIn("0 problems", r.stdout)

    def test_kinds_part_naming_a_missing_file(self):
        res = self.research(self.root / "research", 1)
        part = res / "part-01.json"
        part.write_text("{}")
        (res / "todo-01.json").write_text('["gone"]')
        r = self.run_cov("kinds-gate", "--part", str(part))
        self.assertEqual(r.returncode, 1)
        self.assertIn("missing rule file", r.stderr)

    def test_check_passes_on_a_real_catalogue(self):
        self.research(self.root / "research", 2)
        r = self.run_cov("check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_density_without_page_texts_fails(self):
        self.research(self.root / "research", 2)
        r = self.run_cov("density")
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing to measure", r.stderr)


class ResearchDir(Sandbox):
    def test_env_wins(self):
        self.research(self.root / "research", None)
        other = self.research(self.home / "elsewhere", 2)
        r = self.run_cov("check", research=other)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"research dir: {other}\n", r.stdout)
        self.assertTrue((other / "coverage.json").exists())
        self.assertFalse((self.root / "research" / "coverage.json").exists())

    def test_local_research_by_default(self):
        local = self.research(self.root / "research", 2)
        self.assertIn(f"research dir: {local}\n", self.run_cov("check").stdout)

    def test_falls_back_to_staging_without_local_rules(self):
        staging = self.research(self.home / "seo-research" / "research", 2)
        r = self.run_cov("check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"research dir: {staging}\n", r.stdout)


class InstalledCopy(Sandbox):
    def setUp(self):
        super().setUp()
        self.installed = self.install(self.home / ".claude" / "skills" / "seo")
        self.res = self.research(self.home / "res", 2)

    def test_maintenance_commands_refuse(self):
        for cmd in ("build", "check", "density", "kinds-gate", "sample", "batches"):
            with self.subTest(cmd=cmd):
                r = self.run_cov(cmd, root=self.installed, research=self.res)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("regenerate only in staging ~/seo-research", r.stderr)
        self.assertEqual(list((self.installed / "references").iterdir()), [])
        self.assertEqual(sorted(p.name for p in self.res.iterdir()), ["inventory.json", "rules"])

    def test_symlinked_install_refuses(self):
        link = self.home / ".claude" / "skills" / "linked"
        link.symlink_to(self.root)
        self.assertEqual(self.run_cov("sample", root=link, research=self.res).returncode, 1)

    def test_force(self):
        r = self.run_cov("build", "--force", root=self.installed, research=self.res)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((self.installed / "references" / "rules.json").exists())

    def test_manual_gate_works_without_research(self):
        (self.installed / "references" / "rules.json").write_text(json.dumps([rule(1)]))
        sheet, verdicts = self.home / "s.json", self.home / "v.json"
        sheet.write_text(json.dumps({"rule_ids": ["G-ESS-01"], "count": 1}))
        verdicts.write_text(json.dumps({"G-ESS-01": {"verdict": "yes", "evidence": "index.html:1"}}))
        r = self.run_cov("manual-gate", str(sheet), str(verdicts), root=self.installed)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class ManualGateInputs(Sandbox):
    OK = '{"G-ESS-01": {"verdict": "yes", "evidence": "index.html:1"}}'

    def gate(self, sheet: str | None, verdicts: str | None):
        (self.refs / "rules.json").write_text(json.dumps([rule(1)]))
        paths = []
        for name, text in (("s.json", sheet), ("v.json", verdicts)):
            path = self.home / name
            path.unlink(missing_ok=True)
            if text is not None:
                path.write_text(text)
            paths.append(str(path))
        return self.run_cov("manual-gate", *paths)

    def test_refuses_untrustworthy_input(self):
        good = '{"rule_ids": ["G-ESS-01"], "count": 1}'
        cases = {
            "no sheet": (None, self.OK), "bad sheet": ("{broken", self.OK), "empty object": ("{}", "{}"),
            "swapped": (self.OK, good), "list sheet": ("[]", "{}"), "ids not list": ('{"rule_ids": "G-ESS-01", "count": 8}', "{}"),
            "id not str": ('{"rule_ids": [{}], "count": 1}', "{}"), "no count": ('{"rule_ids": ["G-ESS-01"]}', self.OK),
            "count differs": ('{"rule_ids": ["G-ESS-01"], "count": 2}', self.OK),
            "empty not from audit": ('{"rule_ids": [], "count": 0}', "{}"),
            "no verdicts": ('{"rule_ids": [], "count": 0, "features_detected": {}}', None),
            "bad verdicts": (good, "{broken"), "list verdicts": (good, "[]"),
        }
        for name, (sheet, verdicts) in cases.items():
            with self.subTest(name):
                r = self.gate(sheet, verdicts)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("REFUSED", r.stderr)
                self.assertNotIn("Traceback", r.stderr)

    def test_empty_audit_sheet_passes_and_empty_verdicts_still_fail(self):
        r = self.gate('{"rule_ids": [], "count": 0, "features_detected": {}}', "{}")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.gate('{"rule_ids": ["G-ESS-01"], "count": 1}', "{}")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no verdict", r.stdout)


class CatalogueMeta(Sandbox):
    def test_meta_matches_written_rules(self):
        self.research(self.root / "research", 3)
        r = self.run_cov("build")
        self.assertEqual(r.returncode, 0, r.stderr)
        meta = json.loads((self.refs / "catalogue-meta.json").read_text())
        self.assertEqual(meta["count"], 3)
        self.assertEqual(meta["sha256"], hashlib.sha256((self.refs / "rules.json").read_bytes()).hexdigest())
        self.assertIn("T", meta["built_at"])

    def test_duplicate_id_across_files_writes_nothing(self):
        res = self.research(self.root / "research", 2)
        shutil.copy(res / "rules" / f"{SLUG}.json", res / "rules" / "other.json")
        r = self.run_cov("build")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("duplicate rule ids", r.stderr)
        self.assertIn(f"G-ESS-01 in other.json, {SLUG}.json", r.stderr)
        self.assertEqual(self.written(), [])


class AuditIds(unittest.TestCase):
    def test_check_ids_come_from_seo_audit(self):
        with mock.patch.object(sa, "CHECK_IDS", ("x.only",)):
            self.assertEqual(cov.audit_check_ids(), {"x.only", "cwv.lcp", "cwv.inp", "cwv.cls"})
        self.assertIn("extras.llms_txt", cov.audit_check_ids())
        literals = set(re.findall(r'rep\.add\(\s*"([a-z0-9_]+\.[a-z0-9_]+)"', Path(sa.__file__).read_text(encoding="utf-8")))
        self.assertLessEqual(literals, set(sa.CHECK_IDS))


class ChecklistTierB(unittest.TestCase):
    def test_header_says_minimum_not_every_site(self):
        with tempfile.TemporaryDirectory() as d:
            cov.write_checklist([{**rule(1), "page": PAGE}], Path(d))
            text = (Path(d) / "build-checklist.md").read_text(encoding="utf-8")
        self.assertIn("the minimum, not the full list (1 rules)", text)
        self.assertIn("`review.py gate`", text)
        self.assertNotIn("every site (", text)
        self.assertIn("NOT a second gate", text)
        self.assertNotIn("Mark each line", text)


class CommandLine(unittest.TestCase):
    def test_wrong_command_line_exits_4(self):
        for argv in ([], ["nonsense"], ["manual-gate"], ["build", "--n"]):
            with mock.patch.object(sys, "argv", ["coverage.py", *argv]), self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
                cov.main()
            self.assertEqual(stop.exception.code, 4, argv)


class Applicability(unittest.TestCase):
    TABLE = json.loads((cov.ROOT / "references" / "manual-applicability.json").read_text(encoding="utf-8"))["rules"]

    def first(self, page: str) -> str | None:
        return next((t["when"] for t in self.TABLE if t["match"] in page), None)

    def test_every_manual_page_matches_an_entry(self):
        rules = json.loads((cov.ROOT / "references" / "rules.json").read_text(encoding="utf-8"))
        unmatched = sorted({r["page"] for r in rules if r["check"] == "manual" and self.first(r["page"]) is None})
        self.assertEqual(unmatched, [])

    def test_lazy_loading_precedes_javascript(self):
        self.assertEqual(self.first("https://developers.google.com/search/docs/crawling-indexing/javascript/lazy-loading"), "feature:lazy-loading")


if __name__ == "__main__":
    unittest.main()
