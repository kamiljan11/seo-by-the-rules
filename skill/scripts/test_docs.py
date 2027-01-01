#!/usr/bin/env python3
"""The instructions describe ONE gate, and the commands in them run."""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import site_audit

ROOT = Path(__file__).resolve().parent.parent
GATE_FILES = ("SKILL.md",)
ORDER = ("seo-map.json", "keywords.md", "site_audit.py", "review.py gate", "seo_map.py check", "scorecard.py", "later check")
STUB = "import sys\nprint('ran', *sys.argv[1:])\nsys.exit(3)\n"


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def gate_block(name: str) -> str:
    return next(b for b in re.findall(r"(?ms)^ *```bash\n(.*?)^ *```$", read(name)) if "gate.py" in b)


def commands(block: str) -> list[str]:
    """The block without comments, indentation and the translated messages."""
    lines = (re.sub(r'echo "[^$]*?"', "echo", re.sub(r"(^|\s)# .*", "", line)).strip() for line in block.splitlines())
    return [line for line in lines if line]


class OneGate(unittest.TestCase):
    def test_every_file_shows_the_same_block(self):
        for name in GATE_FILES[1:]:
            self.assertEqual(commands(gate_block(name)), commands(gate_block("SKILL.md")), name)

    def test_build_procedure_names_the_steps_in_order(self):
        build = read("references/workflows.md").split("## build")[1]
        places = [build.find(step) for step in ORDER]
        self.assertNotIn(-1, places)
        self.assertEqual(places, sorted(places))

    def test_checklist_is_a_writing_aid(self):
        self.assertIn("NOT a second gate", read("references/build-checklist.md"))

    def test_commands_use_the_placeholder(self):
        for path in (ROOT / "SKILL.md", *(ROOT / "integration").glob("*.md"), ROOT / "references/workflows.md", ROOT / "references/measurement.md"):
            self.assertNotIn("example.com", path.read_text(encoding="utf-8"), path.name)

    def test_off_page_count_is_the_generated_one(self):
        self.assertEqual(re.findall(r"lists (\d+) Google rules", read("SKILL.md")), [str(site_audit.off_page()[0])])


class GateBlock(unittest.TestCase):
    """The block runs under `set -e` too, hands on the code of the gate, and only warns when the skill is off."""

    def run_block(self, home: Path, name: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["bash", "-ec", gate_block(name) + "\necho after"], cwd=home, env={"HOME": str(home), "PATH": os.environ["PATH"]},
                              capture_output=True, text=True, check=False)

    def test_block(self):
        for name in GATE_FILES:
            with tempfile.TemporaryDirectory() as tmp:
                off = self.run_block(Path(tmp), name)
                self.assertEqual(off.returncode, 0, name)
                self.assertRegex(off.stdout, "(?s)seo.*after")
                scripts = Path(tmp, ".claude/skills/seo/scripts")
                scripts.mkdir(parents=True)
                (scripts / "gate.py").write_text(STUB)
                on = self.run_block(Path(tmp), name)
                self.assertEqual((on.returncode, on.stdout), (3, "ran --dist dist --base https://<DOMENA>/\n"), name)


if __name__ == "__main__":
    unittest.main()
