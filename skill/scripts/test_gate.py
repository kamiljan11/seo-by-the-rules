#!/usr/bin/env python3
"""The gate gives 0 only when everything is done, notices another build, and never judges old pages."""
from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import gate
import site_source

BASE = "https://shop.boats.test"
KEYWORDS = """| Group | Queries | What they want | Page | Main words | Gap |
|---|---|---|---|---|---|
| boats | buy a boat | prices | / | boat | - |
"""
WATCH = """import sys
print("shop: numbers up to {known}")
print("  #1 launch waits for the start: start strony" if "{state}" == "waits" else "  #1 edit waits for the change since {state}: titles".replace("merge ", "") if "{state}".startswith("merge") else "  #1 edit {state}: titles")
"""

REAL_AUDIT = gate.site_audit.main
REAL_PARTS = ((gate.review, gate.review.main), (gate.seo_map, gate.seo_map.main))


class Gate(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dist = self.root / "dist"
        self.dist.mkdir()
        (self.dist / "index.html").write_text("<h1>Boats</h1>")
        self.review = self.root / "review"
        self.codes = {"site_audit": 0, "sheet": 0, "gate": 0, "seo_map": 0, "scorecard": 0}
        self.calls: list[list[str]] = []
        self.findings: list[dict] = []
        self.today = dt.datetime.now(tz=dt.UTC).date().isoformat()
        self.problems: list[str] = []
        self.watch("waits")
        for name in ("site_audit", "review", "scorecard"):
            self.enterContext(mock.patch.object(getattr(gate, name), "main", self.program(name)))
        real = gate.seo_map.main
        self.enterContext(mock.patch.object(gate.seo_map, "main", lambda argv: real(argv) if argv[0] == "init" else self.program("seo_map")(argv)))

    def watch(self, state: str, address: str = BASE + "/", known: str = "") -> None:
        folder = self.root / "watch"
        folder.mkdir(exist_ok=True)
        (folder / "seo_watch.py").write_text(WATCH.replace("{state}", state).replace("{known}", known or dt.datetime.now(tz=dt.UTC).date().isoformat()))
        (folder / "sites.json").write_text(json.dumps({"shop": {"address": address}}))
        self.enterContext(mock.patch.object(gate, "WATCH", folder / "seo_watch.py"))

    def program(self, name: str):
        def run(argv: list[str], **_: int) -> int:
            self.calls.append([name, *argv])
            if name == "site_audit":
                snap = Path(argv[argv.index("--out") + 1])
                snap.mkdir(parents=True, exist_ok=True)
                print_ = site_source.DistSource(str(self.dist), BASE).fingerprint if "--dist" in argv else ""
                (snap / "snapshot.json").write_text(json.dumps({"base": BASE + "/", "mode": "dist" if "--dist" in argv else "site", "fingerprint": print_, "options": {"preview": "--preview" in argv},
                                                                "created": self.today + "T00:00:00+00:00"}))
                (snap / "report.json").write_text(json.dumps({"findings": self.findings, "problems": self.problems, "unmeasured": {}, "partial": {}}))
            if name == "review" and argv[0] == "sheet":
                (Path(argv[2]) / "answers.json").write_text("{}")
            return self.codes[argv[0] if name == "review" else name]
        return run

    def go(self, *extra: str, where: tuple[str, ...] = ()) -> tuple[int, str]:
        self.calls.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = gate.main([*(where or ("--dist", str(self.dist), "--base", BASE)), "--review", str(self.review), *extra])
        return code, out.getvalue()

    def names(self) -> list[str]:
        return [" ".join(c[:2]) if c[0] == "review" else c[0] for c in self.calls]

    def ready(self) -> None:
        """Map, keywords and a first round with a sheet."""
        self.go()
        (self.review / "keywords.md").write_text(KEYWORDS)
        self.go()

    def test_no_step_before_the_last_gives_zero(self):
        code, out = self.go()
        self.assertEqual((code, self.calls), (2, []))
        self.assertIn("keywords.md", out)
        (self.review / "keywords.md").write_text("later")
        self.assertEqual((self.go()[0], self.calls), (2, []))
        (self.review / "keywords.md").write_text(KEYWORDS)
        code, out = self.go()
        self.assertEqual((code, self.names()), (2, ["site_audit", "review sheet"]))
        self.assertIn("answers.json", out)
        code, out = self.go()
        self.assertEqual((code, self.names()), (0, ["review gate", "seo_map", "scorecard"]))
        self.assertIn("SEO GATE: DONE", out)

    def test_faults_of_the_audit_stop_before_the_questions(self):
        self.go()
        (self.review / "keywords.md").write_text(KEYWORDS)
        for fault, expected in ((2, 2), (3, 2), (4, 4)):
            self.codes["site_audit"] = fault
            self.assertEqual((self.go()[0], self.names()), (expected, ["site_audit"]), fault)
        self.assertFalse((self.review / "seo-2").exists())

    def test_the_last_code_is_the_worst_one(self):
        self.ready()
        for name, code, expected in (("gate", 3, 3), ("seo_map", 3, 3), ("scorecard", 3, 3), ("gate", 2, 2), ("seo_map", 2, 2), ("scorecard", 2, 2), ("gate", 4, 4), ("scorecard", 1, 2)):
            with mock.patch.dict(self.codes, {name: code}):
                self.assertEqual(self.go()[0], expected, (name, code))
                self.assertEqual(self.names(), ["review gate", "seo_map", "scorecard"])

    def test_another_build_starts_a_new_round(self):
        self.ready()
        (self.dist / "index.html").write_text('<meta name="robots" content="noindex"><h1>Boats</h1>')
        code, out = self.go()
        self.assertEqual((code, self.names()), (2, ["site_audit", "review sheet"]))
        self.assertIn("New round seo-2", out)
        self.assertEqual(self.calls[1][-2:], ["--previous", str(self.review / "seo-1")])
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.calls[2][:5], ["scorecard", "--before", str(self.review / "seo-1"), "--after", str(self.review / "seo-2")])

    def build(self, text: str) -> None:
        (self.dist / "index.html").write_text(f"<h1>{text}</h1>")
        self.go()
        self.go()

    def card(self) -> list[str]:
        return [Path(x).name for x in self.calls[2][2:5:2]]

    def test_the_card_compares_with_the_start_of_the_work(self):
        """Three rounds used to end in a card of the last two: what the first repairs gave was gone."""
        self.ready()
        self.build("second")
        self.build("third")
        self.assertEqual(self.card(), ["seo-1", "seo-3"])
        (self.dist / "index.html").write_text("<h1>new work</h1>")
        self.go("--before")
        self.assertEqual(self.marks(), ["seo-4"])
        self.build("fifth")
        self.assertEqual(self.card(), ["seo-4", "seo-5"])

    def marks(self, name: str = "untouched") -> list[str]:
        return sorted(p.parent.name for p in self.review.glob(f"seo-*/{name}"))

    def test_new_work_on_an_unchanged_site_starts_from_it(self):
        """The second work used to be compared with the start of the first one, and an old log entry closed it."""
        self.codes["gate"] = 2
        self.go("--before")
        (self.review / "keywords.md").write_text(KEYWORDS)
        self.codes["gate"] = 0
        self.build("repaired")
        self.assertEqual((self.marks(), self.marks("finished")), (["seo-1"], ["seo-2"]))
        for p in self.review.glob("seo-*/untouched"):
            p.write_text("2026-11-01")
        self.watch("2026-11-20")
        self.assertEqual(self.go("--before")[0], 3)
        self.assertEqual((self.marks(), self.marks("finished"), self.card()[0]), (["seo-1", "seo-2"], [], "seo-2"))
        self.assertEqual(self.calls[1][3:], ["--since", dt.datetime.now(tz=dt.UTC).date().isoformat(), "--first-round", "2"])
        self.build("second work")
        self.assertEqual(self.card(), ["seo-2", "seo-3"])

    def test_a_second_run_in_the_same_folder_is_refused(self):
        """Both wrote one round from two builds, and nothing said so."""
        with gate.alone(self.review):
            code, out = self.go("--before")
        self.assertEqual((code, self.calls), (4, []))
        self.assertIn("another run works in", out)
        self.assertEqual(self.go("--before")[0], 2)

    def test_before_in_the_middle_of_the_work_does_not_move_its_start(self):
        self.go("--before")
        (self.review / "keywords.md").write_text(KEYWORDS)
        (self.dist / "index.html").write_text("<h1>half repaired</h1>")
        out = self.go("--before")[1]
        self.assertIn("seo-1 is not finished", out)
        self.assertEqual(self.marks(), ["seo-1"])
        self.go("--before")
        self.assertEqual((self.marks(), self.card()), (["seo-1"], ["seo-1", "seo-2"]))
        (self.review / "seo-1/untouched").unlink()
        self.go("--before")
        self.assertEqual(self.marks(), ["seo-2"])

    def test_a_start_that_was_not_measured_in_full_gives_way_to_a_full_one(self):
        """It used to stay the start for good, and the card could never be complete."""
        self.go("--before")
        report = self.review / "seo-1/report.json"
        report.write_text(json.dumps({**json.loads(report.read_text()), "problems": ["the browser did not run"]}))
        out = self.go("--before", "--new-round")[1]
        self.assertIn("seo-1 was not measured in full, so the card now compares with seo-2", out)
        self.assertEqual(self.marks(), ["seo-2"])

    def test_a_round_with_a_limit_is_not_the_whole_site(self):
        self.ready()
        path = self.review / "seo-1/snapshot.json"
        saved = json.loads(path.read_text())
        path.write_text(json.dumps({**saved, "options": {"preview": False, "limit": 20}}))
        self.assertEqual(self.go("--limit", "20")[0], 0)
        self.assertIn("another --limit", self.go()[1])

    def test_the_card_is_told_about_the_map_and_the_later_check(self):
        self.ready()
        for missing, word in (("", "planned"), ("", "after-live"), ("nobody looks", "missing")):
            with mock.patch.object(gate, "later_check", return_value=(word, missing)):
                self.go()
            card = self.calls[2]
            self.assertEqual((card[card.index("--map") + 1], card[card.index("--later") + 1]), (str(self.review / "seo-map.json"), word))

    def test_no_numbers_from_google_is_no_later_check(self):
        """An entry for a site Google never gave numbers for used to pass as "checked automatically later"."""
        for state, known, missing, word in (("waits", "none yet", True, ""), ("waits", "2026-01-01", True, ""), ("waits", "", False, "launch"), ("merge 2026-12-01", "", False, "after-live")):
            self.watch(state, known=known)
            self.assertEqual("no fresh numbers" in gate.later_check(BASE + "/", "2026-12-01")[1], missing, (state, known))
            self.assertEqual(gate.later_check(BASE + "/", "2026-12-01")[0], word or "missing", (state, known))

    def test_a_switched_off_watcher_promises_nothing(self):
        self.watch("2026-12-02")
        said = gate.WATCH.read_text(encoding="utf-8")
        gate.WATCH.write_text("print('SWITCHED OFF: the file x is there')\n" + said, encoding="utf-8")
        word, why = gate.later_check(BASE + "/", "2026-12-01")
        self.assertEqual((word, "switched off (the file x is there)" in why), ("missing", True))

    def test_an_old_entry_that_still_waits_is_not_about_this_work(self):
        """Work that was never merged left an entry, and the card of the next work promised an automatic check because of it."""
        for state, word in (("merge 2026-11-30", "missing"), ("merge 2026-12-01", "after-live"), ("2026-11-30", "missing"), ("2026-12-02", "planned")):
            self.watch(state)
            self.assertEqual(gate.later_check(BASE + "/", "2026-12-01")[0], word, state)

    def test_one_log_entry_is_enough_for_one_piece_of_work(self):
        self.ready()
        self.watch("2999-01-02")
        self.today = "2999-02-10"
        self.build("read again a month later")
        self.assertEqual(self.go()[0], 0)

    def test_the_hosting_file_and_the_flags_belong_to_the_round(self):
        """A noindex in ../vercel.json, or a round read with --preview, used to be judged as the clean build."""
        self.ready()
        (self.root / "vercel.json").write_text('{"headers": [{"source": "/(.*)", "headers": [{"key": "X-Robots-Tag", "value": "noindex"}]}]}')
        self.assertIn("New round seo-2", self.go()[1])
        self.assertIn("--preview is used differently", self.go("--preview")[1])

    def test_old_pages_of_a_running_site_are_read_again(self):
        self.go()
        (self.review / "keywords.md").write_text(KEYWORDS)
        where = ("--site", BASE)
        self.today = "2026-12-01"
        self.go(where=where)
        self.assertIn("days ago", self.go(where=where)[1])
        self.codes["gate"] = 2
        self.today = dt.datetime.now(tz=dt.UTC).date().isoformat()
        self.go("--new-round", where=where)
        self.assertIn("deploy it and run this with --new-round", self.go(where=where)[1])

    def test_pages_removed_on_purpose_are_passed_on(self):
        self.ready()
        (self.review / "removed.txt").write_text("/old/ -> /\n")
        self.go()
        self.assertEqual(self.calls[2][3:5], ["--removed", str(self.review / "removed.txt")])

    def test_an_incomplete_round_asks_for_a_new_one(self):
        self.codes["site_audit"], self.problems = 3, ["browser did not run"]
        self.assertIn("--new-round", self.go("--before")[1])
        self.codes["gate"] = 2
        self.assertIn("--new-round", self.go("--before")[1].splitlines()[-1])

    def test_a_missing_part_is_broken_not_a_crash(self):
        here = Path(gate.__file__).parent
        for p in here.glob("*.py"):
            if p.name != "cpu_limit.py":
                shutil.copy(p, self.root)
        done = subprocess.run([sys.executable, "-B", "gate.py", "--help"], cwd=self.root, capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 4)
        self.assertIn("not complete", done.stderr)

    def test_the_same_files_with_other_dates_are_the_same_build(self):
        self.ready()
        (self.dist / "index.html").write_text("<h1>Boats</h1>")
        self.assertEqual(self.go()[0], 0)
        (self.dist / "robots.txt").write_text("User-agent: *\nDisallow: /\n")
        self.assertEqual(self.names(), ["review gate", "seo_map", "scorecard"])
        self.go()
        self.assertEqual(self.names(), ["site_audit", "review sheet"])

    def test_a_round_from_before_the_fingerprint_is_read_again(self):
        self.ready()
        path = self.review / "seo-1/snapshot.json"
        path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "fingerprint"}))
        self.go()
        self.assertEqual(self.names(), ["site_audit", "review sheet"])

    def test_an_unfinished_round_is_repeated_in_its_folder(self):
        self.ready()
        (self.review / "seo-2").mkdir()
        self.go()
        self.assertEqual(self.calls[0][self.calls[0].index("--out") + 1], str(self.review / "seo-2"))
        self.assertEqual(self.calls[1][-1], str(self.review / "seo-1"))

    def test_before_goes_on_with_faults_and_without_keywords(self):
        for fault in (2, 3):
            self.codes["site_audit"] = fault
            (self.review / "seo-1/answers.json").unlink(missing_ok=True)
            self.assertEqual((self.go("--before")[0], self.names()), (2, ["site_audit", "review sheet"]), fault)
        self.assertTrue((self.review / "seo-map.json").is_file())

    def test_high_findings_block_even_with_good_answers(self):
        self.findings = [{"severity": "high"}, {"severity": "low"}]
        self.ready()
        code, out = self.go()
        self.assertEqual(code, 2)
        self.assertIn("1 high", out)

    def test_running_site(self):
        self.go()
        (self.review / "keywords.md").write_text(KEYWORDS)
        where = ("--site", BASE, "--own-site")
        self.go(where=where)
        self.assertIn("--own-site", self.calls[0])
        code, out = self.go(where=where)
        self.assertEqual(code, 0)
        self.assertIn("--new-round", out)
        self.go("--new-round", where=where)
        self.assertEqual(self.names(), ["site_audit", "review sheet"])

    def test_done_needs_somebody_who_comes_back(self):
        self.ready()
        for state, expected in (("waits", 0), ("2999-01-02", 0), ("2026-12-30", 3)):
            self.watch(state)
            self.assertEqual(self.go()[0], expected, state)
        self.watch("waits", "https://other.boats.test/")
        code, out = self.go()
        self.assertEqual(code, 3)
        self.assertIn("nobody will look", out)
        with mock.patch.object(gate, "WATCH", self.root / "none.py"):
            self.assertEqual(self.go()[0], 3)

    def test_another_list_of_admitted_sites_is_another_round(self):
        self.ready()
        path = self.review / "seo-1/snapshot.json"
        saved = json.loads(path.read_text())
        path.write_text(json.dumps({**saved, "options": {**saved["options"], "load_from": ["cdn.boats.test"]}}))
        self.assertEqual(self.go("--load-from", "cdn.boats.test")[0], 0)
        self.assertIn("--load-from is used differently", self.go()[1])

    def test_another_list_of_counters_is_another_round(self):
        self.ready()
        path = self.review / "seo-1/snapshot.json"
        saved = json.loads(path.read_text())
        path.write_text(json.dumps({**saved, "options": {**saved["options"], "counters": ["/api/count"]}}))
        self.assertEqual(self.go("--counter", "/api/count")[0], 0)
        self.assertIn("--counter is used differently", self.go()[1])

    def test_the_owners_yes_reads_the_closed_pages(self):
        """The card asks for it; the gate used to keep the round in which those pages were not read."""
        self.ready()
        live = ["--site", BASE + "/"]
        self.assertEqual(gate.changed(self.saved_live(own_site=False), gate.parse_args([*live, "--own-site"])), "--own-site was not used in this round, so pages closed to this program were not read")
        for options, more in (({"own_site": True}, ["--own-site"]), ({"own_site": True}, []), ({}, ["--own-site"])):
            self.assertEqual(gate.changed(self.saved_live(**options), gate.parse_args([*live, *more])), "", (options, more))

    def saved_live(self, **options) -> Path:
        snap = self.review / "seo-1"
        (snap / "snapshot.json").write_text(json.dumps({"base": BASE + "/", "mode": "site", "options": {"preview": False, **options}, "created": dt.datetime.now(tz=dt.UTC).isoformat()}))
        return snap

    def test_a_stop_is_not_done(self):
        with mock.patch.object(gate, "_main", side_effect=KeyboardInterrupt), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(gate.main([]), 4)
        self.go()
        (self.review / "keywords.md").write_text(KEYWORDS)
        with mock.patch.object(gate.site_audit, "main", REAL_AUDIT), mock.patch.object(gate.site_audit, "_main", side_effect=KeyboardInterrupt):
            self.assertEqual(self.go()[0], 4)  # the audit alone would answer 3

    def test_a_stop_while_judging_leaves_no_finished_mark(self):
        self.ready()
        (self.review / "seo-1/finished").unlink(missing_ok=True)
        for part, main in REAL_PARTS:
            with self.subTest(part.__name__), mock.patch.object(part, "main", main), mock.patch.object(part, "_main", side_effect=KeyboardInterrupt):
                self.assertEqual(self.go()[0], 4)
                self.assertFalse((self.review / "seo-1/finished").exists())

    def test_what_was_not_measured_is_said_at_the_end(self):
        self.ready()
        self.watch("waits")
        path = self.review / "seo-1/report.json"
        report = json.loads(path.read_text())
        path.write_text(json.dumps({**report, "unmeasured": {"ux.sideways_scroll": "x"}, "partial": {"site.orphan (part)": "x", "https.missing": gate.site_audit.NO_SERVER, "perf.psi": gate.site_audit.NOT_ASKED + ": x"}}))
        code, out = self.go()
        self.assertEqual(code, 0)
        self.assertIn("2 checks could not be measured", out)
        self.assertIn("1 checks need the running site", out)
        self.assertIn("speed was not measured", out)
        self.assertNotIn("in order", out)

    def test_what_stays_open_is_also_said_when_something_waits(self):
        self.ready()
        self.watch("waits", "https://other.boats.test/")
        path = self.review / "seo-1/report.json"
        report = json.loads(path.read_text())
        path.write_text(json.dumps({**report, "partial": {"https.missing": gate.site_audit.NO_SERVER}}))
        code, out = self.go()
        self.assertEqual(code, 3)
        last = out.strip().splitlines()[-1]
        self.assertIn("later check", last)
        self.assertIn("1 checks need the running site", last)
        self.assertIn("speed was not measured", last)

    def test_a_speed_result_ends_the_reminder(self):
        self.ready()
        self.watch("waits")
        (self.review / "seo-1/lighthouse").mkdir()
        (self.review / "seo-1/lighthouse/home.json").write_text(json.dumps({"runtimeError": {"code": "NO_FCP"}, "categories": {"performance": {"score": None}}}))
        self.assertTrue(any("speed was not measured" in x for x in gate.open_points(self.review / "seo-1")))
        (self.review / "seo-1/lighthouse/home.json").write_text(json.dumps({"categories": {"performance": {"score": 0.9}}}))
        self.assertNotIn("speed was not measured", self.go()[1])

    def test_open_medium_findings_are_counted_at_the_end(self):
        self.ready()
        self.watch("waits")
        path = self.review / "seo-1/report.json"
        report = json.loads(path.read_text())
        medium = {"id": "title.long", "severity": "medium", "url": BASE + "/", "message": "long", "rules": [], "evidence": "x"}
        path.write_text(json.dumps({**report, "findings": [*report["findings"], medium]}))
        self.assertIn("medium findings stay open", self.go()[1])

    def test_broken_files_and_arguments(self):
        self.ready()
        (self.review / "seo-1/snapshot.json").write_text("{")
        self.assertEqual(self.go()[0], 4)
        for wrong in (("--dist", str(self.dist)), ("--site", BASE, "--dist", "x")):
            with self.assertRaises(SystemExit) as stop:
                self.go(where=wrong)
            self.assertEqual(stop.exception.code, 4)


if __name__ == "__main__":
    unittest.main()
