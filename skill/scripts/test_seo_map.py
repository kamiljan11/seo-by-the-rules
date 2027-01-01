#!/usr/bin/env python3
"""The map must not let a part of SEO disappear silently."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import seo_map

HEAD = "| Group | Queries (volume, source, date) | What they want | Page (one) | Main words for title and H1 | Gap |\n|---|---|---|---|---|---|\n"
ROW = "| courses | ai course 1300 (DataForSEO, 2026-12-30) | compare | / | AI courses | - |\n"


class SeoMap(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.file = self.dir / "seo-map.json"
        self.names = seo_map.parts()
        self.data = {n: {"status": "done", "evidence": f"{n}: see seo/report.md"} for n in self.names}
        (self.dir / "seo").mkdir()
        (self.dir / "seo" / "report.md").write_text("# Report\n", encoding="utf-8")
        self.table = self.dir / "keywords.md"
        self.table.write_text(HEAD + ROW, encoding="utf-8")

    def since(self, day: str, first: str = "1") -> tuple[int, str]:
        self.file.write_text(json.dumps(self.data), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return seo_map.main(["check", str(self.file), "--since", day, "--first-round", first]), out.getvalue()

    def test_a_map_of_the_last_work_is_open_again(self):
        today = dt.datetime.now(tz=dt.UTC).date().isoformat()
        self.assertEqual(self.since("2026-12-01")[0], 2)  # no day at all
        for day, code in (("2026-12-20", 0), ("2026-11-30", 2), ("soon", 2), ("2999-01-01", 2), (today, 0)):
            self.data = {n: {**e, "checked": day} for n, e in self.data.items()}
            self.assertEqual(self.since("2026-12-01")[0], code, day)
        (self.dir / "seo-1").mkdir()
        (self.dir / "seo-1/report.md").write_text("# Report\n")
        self.data["urls"]["evidence"] = "addresses: see seo-1/report.md"
        self.assertEqual(self.since("2026-12-01")[0], 0)
        code, out = self.since("2026-12-01", "2")
        self.assertEqual((code, "seo-1, a round before this work" in out), (2, True))

    def test_an_audit_is_finished_with_parts_to_do_but_not_with_gaps(self):
        self.data["content"] = {"status": "todo", "evidence": "two pages for one query group", "plain": "Dwie podstrony mówią o tym samym."}
        self.assertIn("MAP FINISHED: yes", self.check()[1])
        del self.data["urls"]
        self.assertIn("MAP FINISHED: NO", self.check()[1])

    def test_a_question_for_the_owner_is_in_plain_words(self):
        part = {"status": "todo", "evidence": "two pages for one query group", "plain": "Dwie podstrony mówią o tym samym."}
        for ask, fine in (("Która podstrona ma zostać?", True), ("x", False)):
            self.data["content"] = {**part, "ask": ask}
            self.assertEqual("'ask' is a question" not in self.check()[1], fine, ask)

    def test_missing_keywords_say_where_and_how(self):
        self.table.unlink()
        out = self.check()[1]
        self.assertIn(str(self.table), out)
        self.assertIn("seo-map.md", out)

    def check(self) -> tuple[int, str]:
        self.file.write_text(json.dumps(self.data), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return seo_map.main(["check", str(self.file)]), out.getvalue()

    def test_eighteen_parts_and_all_done(self):
        self.assertEqual(len(self.names), 18)
        self.assertEqual(self.check()[0], 0)

    def test_every_part_is_required(self):
        for name in self.names:
            entry = self.data.pop(name)
            rc, out = self.check()
            self.assertEqual((rc, name in out), (2, True), name)
            self.data[name] = entry

    def test_refused_entries(self):
        for entry in ({"status": "done", "evidence": "ok"}, {"status": "na", "evidence": "we did not feel like doing it"},
                      {"status": "todo", "evidence": "two pages for one query group"}, {"status": "fine", "evidence": "x" * 30},
                      {"status": "done", "evidence": self.data["urls"]["evidence"]}):
            self.data["content"] = entry
            self.assertEqual(self.check()[0], 2, entry)

    def test_optional_part_may_not_apply(self):
        self.data["local"] = {"status": "na", "evidence": "online courses only, no premises for visitors"}
        self.assertEqual(self.check()[0], 0)

    def test_owner_and_unmeasured_are_not_done(self):
        self.data["off-site"] = {"status": "owner", "evidence": "list of partners must come from the owner", "plain": "Please send the list of partners who link to you."}
        self.assertEqual(self.check()[0], 3)
        self.data["off-site"]["plain"] = "see docs/partners.md and seo_map.py"
        self.assertEqual(self.check()[0], 2)
        del self.data["off-site"]["plain"]
        code, out = self.check()
        self.assertEqual((code, "needs 'plain'" in out), (2, True))
        self.data["off-site"] = {"status": "unmeasured", "evidence": "the site is not public yet, no links to count"}
        self.assertEqual(self.check()[0], 3)

    def test_keywords_need_the_table(self):
        (self.dir / "keywords.md").unlink()
        self.assertEqual(self.check()[0], 2)

    def test_done_needs_something_to_check(self):
        (self.dir / "empty.md").touch()
        cases = {"checked the content part, looks fine": 2, "checked 18 pages on 2026-12-30, all fine": 2, "see report.md, all described there": 2,
                 "see empty.md, all described there": 2, "see seo-map.json, all described there": 2, f"see {self.dir}/seo/report.md": 2,
                 "1900 searches (source: DataForSEO, 2026-13-40)": 2, "1900 searches (source: DataForSEO, 2999-01-01)": 2,
                 "many searches (source: DataForSEO, 2026-12-30)": 2, "1900 searches (source: 2026-12-30)": 2,
                 "1900 searches (source: DataForSEO, 2026-12-30)": 0, "1900 wyszukiwań (źródło: DataForSEO, 30.12.2026)": 0,
                 "described in seo/report.md:12, and nowhere else.": 0, "https://search.google.com/test/rich-results?id=1": 0}
        for evidence, expected in cases.items():
            self.data["content"] = {"status": "done", "evidence": evidence}
            rc, out = self.check()
            self.assertEqual(rc, expected, (evidence, out))

    def test_keywords_need_the_documented_columns_and_a_filled_row(self):
        for text, expected in (("|a|\n|-|\n|b|\n", 2), (HEAD, 2), (HEAD + "| | | | | | |\n", 2), (HEAD + "| courses | - | - | - | - | - |\n", 2), (ROW * 3, 2),
                               (HEAD.replace(" Gap |", "") + ROW, 2), ("Source: notes.\n\n" + HEAD + ROW, 0),
                               ("| Grupa | Zapytania (ile, źródło, data) | Czego chcą | Strona (jedna) | Główne słowa w tytule i H1 | Luka |\n|---|---|---|---|---|---|\n" + ROW, 0)):
            self.table.write_text(text, encoding="utf-8")
            self.assertEqual(self.check()[0], expected, text)

    def test_wrong_command_line_and_unexpected_error_exit_4(self):
        for argv in ([], ["check"], ["settle", "x"]):
            with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(io.StringIO()):
                seo_map.main(argv)
            self.assertEqual(stop.exception.code, 4, argv)
        with mock.patch.object(seo_map, "problems", side_effect=RecursionError("deep")):
            self.assertEqual(self.check()[0], 4)

    def test_broken_file_and_no_overwrite(self):
        self.file.write_text("[1]", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(seo_map.main(["check", str(self.file)]), 4)
            self.assertEqual(seo_map.main(["init", str(self.file)]), 4)
        self.assertEqual(self.file.read_text(encoding="utf-8"), "[1]")


if __name__ == "__main__":
    unittest.main()
