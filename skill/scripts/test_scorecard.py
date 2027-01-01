#!/usr/bin/env python3
"""The scorecard must reward a real fix and must not reward deleting pages, skipping questions or breaking something else."""
from __future__ import annotations

import ast
import contextlib
import datetime as dt
import importlib.util
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import review
import scorecard
import site_audit
import test_site_audit as sites


def score(before, after=None, *more: str) -> tuple[int, dict]:
    args = ["--before", str(before), *(["--after", str(after)] if after else []), *more]
    with contextlib.redirect_stdout(io.StringIO()):
        rc = scorecard.main(args)
    return rc, {} if rc == 4 else json.loads(((after or before) / "scorecard.json").read_text(encoding="utf-8"))


def snap(files: dict[str, str]):
    return sites.run(files)[2] / "snap"


def fault(check: str, page: str, text: str = "x") -> dict:
    return {"check": check, "severity": "high", "page": page, "text": text}


def side(**changes) -> dict:
    empty: dict = {"pages": ["/a/", "/b/"], "found": [], "rules": {}, "asked": {}, "finding_rules": {}, "severity": {}, "off": [], "faults": [], "barred": [], "problems": [], "blind": [], "known": [], "wording": [], "counters": [],
                   "failed": {}, "asked_state": {}, "measured": ["title.long", "site.broken_link", "ux.interstitial"]}
    return {**empty, **changes}


class Scorecard(unittest.TestCase):
    def setUp(self):
        self.bad = snap(sites.MUTATIONS["canonical.target_missing"])
        self.good = snap(sites.healthy())

    def test_fix_is_visible(self):
        _, data = score(self.bad, self.good)
        self.assertTrue(any("canonical" in x["check"] for x in data["diff"]["fixed"]))
        self.assertEqual(data["diff"]["new"], [])
        broken = {r for r, s in data["before"]["rules"].items() if s == "broken"}
        self.assertTrue(broken)
        self.assertEqual({data["after"]["rules"][r] for r in broken}, {"met"})

    def card(self, *more: str) -> tuple[str, str]:
        """(the section for the owner, the whole card)"""
        score(self.bad, self.good, *more)
        text = (self.good / "scorecard.md").read_text(encoding="utf-8")
        return text.split("## Czeka na Ciebie")[1].split("\n## ")[0], text

    def test_a_fault_of_older_work_is_not_left_by_this_one(self):
        parts = self.good / "seo-map.json"
        parts.write_text(json.dumps({"keywords": {"status": "todo", "checked": "2026-01-01", "evidence": "x", "plain": "Stara uwaga."}, "content": {"status": "todo", "checked": "2026-12-20", "evidence": "x", "plain": "Nowa uwaga."}}), encoding="utf-8")
        left = self.card("--map", str(parts), "--since", "2026-12-10")[1].split("## Zostało do zrobienia")[1].split("\n## ")[0]
        self.assertEqual(("Stara" in left, "Nowa" in left), (False, True), left)

    def test_a_question_about_a_fault_waits_for_the_owner(self):
        parts = self.good / "seo-map.json"
        parts.write_text(json.dumps({"content": {"status": "todo", "evidence": "x", "plain": "Dwie podstrony mówią o tym samym.", "ask": "Która podstrona ma zostać?"}}), encoding="utf-8")
        mine, text = self.card("--map", str(parts))
        self.assertIn("Która podstrona ma zostać?", mine)
        self.assertNotIn("Dwie podstrony", mine)
        self.assertIn("Dwie podstrony", text)

    def test_the_verdict_says_why(self):
        nothing = {"new": [], "lost": [], "fixed": [], "left": [], "revealed": [], "gone": [], "newly_broken_rules": [], "unread": [], "lost_rules": []}
        for changed, word in (({"gone": ["/a", "/b"]}, "2"), ({"newly_broken_rules": ["R-1"]}, "Zasady Google, które wcześniej były spełnione")):
            with self.subTest(word):
                self.assertIn(word, scorecard.summary({**nothing, **changed}, "pl"))

    def test_the_owner_is_told_the_one_thing_to_do(self):
        text = self.card("--later", "planned")[0]
        self.assertIn("28 dni przed zmianą", text)
        self.assertNotIn("Nic nie musisz", text)

    def test_the_card_names_what_waits_for_the_owner(self):
        """The owner reads the card only; open questions stood on the screen of whoever ran the gate."""
        review.main(["sheet", "--snap", str(self.good)])
        review.main(["sheet", "--snap", str(self.bad)])
        sheet = json.loads((self.good / "answers.json").read_text(encoding="utf-8"))
        questions = review.load_questions(scorecard.REFERENCES / "questions.json")
        qid = next(q for q in sheet["answers"] if questions[q]["evidence"] == "owner")
        sheet["answers"][qid]["plain"] = "Podaj, kto ma dostęp do konta Search Console."
        (self.good / "answers.json").write_text(json.dumps(sheet), encoding="utf-8")
        other = json.loads((self.bad / "answers.json").read_text(encoding="utf-8"))
        other["answers"][qid] |= {"verdict": "pass", "evidence": [{"owner": "Anna Nowak has the account, 2026-01-15"}]}
        sheet["answers"][next(q for q in sheet["answers"] if q != qid)]["verdict"] = "pass"  # both sides count as answered
        (self.good / "answers.json").write_text(json.dumps(sheet), encoding="utf-8")
        (self.bad / "answers.json").write_text(json.dumps(other), encoding="utf-8")
        parts = self.good / "seo-map.json"
        parts.write_text(json.dumps({"off-site": {"status": "owner", "evidence": "x", "plain": "Przyślij listę partnerów."},
                                     "urls": {"status": "done", "evidence": "x", "plain": "nie pokazuj"},
                                     "local": {"status": "unmeasured", "evidence": "x"}, "keywords": {"status": "todo", "evidence": "x", "plain": "Nie ma podstrony o chlebie."}, "content": {"status": "todo", "evidence": "x"}}), encoding="utf-8")
        mine, text = self.card("--map", str(parts), "--later", "missing")
        self.assertIn("(4)", mine)  # with the number before the change
        for words in ("Podaj, kto ma dostęp", "Przyślij listę partnerów.", "Nikt jeszcze nie sprawdzi"):
            self.assertIn(words, mine)
        self.assertNotIn("nie pokazuj", text)
        left = text.split("## Zostało do zrobienia")[1].split("\n## ")[0]
        self.assertIn("Nie ma podstrony o chlebie.", left)
        self.assertEqual((left.count("\n- "), "zostało: 2," in text, "zapytaj Claude" in left), (2, True, True), left)
        unseen = next(line for line in text.splitlines() if "nikt nie sprawdził (" in line)
        self.assertIn("wizytówka Google", unseen)
        for settled in ("adresy i przekierowania", "polecenia i linki"):
            self.assertNotIn(settled, text)

    def test_every_part_of_seo_has_a_plain_name(self):
        self.assertEqual(set(json.loads((scorecard.REFERENCES / "plain-words.json").read_text(encoding="utf-8"))["pl"]["parts"]), set(scorecard.seo_map.parts()))

    def test_what_waits_for_the_owner_stays_when_only_one_side_has_answers(self):
        review.main(["sheet", "--snap", str(self.good)])
        sheet = json.loads((self.good / "answers.json").read_text(encoding="utf-8"))
        questions = review.load_questions(scorecard.REFERENCES / "questions.json")
        qid = next(q for q in sheet["answers"] if questions[q]["evidence"] == "owner")
        sheet["answers"][qid]["plain"] = "Podaj, kto ma dostęp do konta Search Console."
        sheet["answers"][next(q for q in sheet["answers"] if q != qid)]["verdict"] = "pass"
        (self.good / "answers.json").write_text(json.dumps(sheet), encoding="utf-8")
        self.assertIn("kto ma dostęp do konta Search Console", self.card()[0])

    def test_the_card_says_when_nothing_waits(self):
        mine, text = self.card("--later", "planned")
        self.assertIn("2, 4, 8, 12 i 26 tygodniach", text)  # also on a card of one round
        self.assertIn("(1)", mine)  # only the number nobody but the owner has
        self.assertIn("(0)", self.card()[0])
        self.assertIn("sprawdzi się sam", mine)
        self.assertNotIn("sprawdzi", self.card()[0])

    def test_a_change_not_yet_on_the_site_waits_for_the_owner(self):
        """The card said "nothing to do" although the later check starts only when the owner has merged."""
        mine = self.card("--later", "after-live")[0]
        self.assertIn("(2)", mine)
        self.assertIn("28 dni przed zmianą", mine)
        self.assertIn("wgraj je na stronę", mine)
        self.assertNotIn("PR", mine)
        self.assertNotIn("nic nie musisz robić", mine)

    def test_a_settled_question_is_not_asked_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts = Path(tmp) / "map.json"
            for status, asked in (("todo", 1), ("owner", 1), ("unmeasured", 1), ("done", 0), ("na", 0)):
                parts.write_text(json.dumps({"content": {"status": status, "ask": "Która podstrona ma zostać?"}}), encoding="utf-8")
                self.assertEqual(len(scorecard.owner_lines({"owner": []}, parts, None, "pl")), asked, status)

    def test_the_number_before_the_change_is_asked_until_it_is_there(self):
        """Nobody can count it later, so the card without a later check has to ask for it too."""
        with tempfile.TemporaryDirectory() as tmp:
            parts = Path(tmp) / "map.json"
            for evidence, asked in (("", True), ("Search Console is open", True), ("enquiries before: 12 (28 days, source: owner, 2027-01-01)", False)):
                parts.write_text(json.dumps({"measurement": {"status": "done", "evidence": evidence}}), encoding="utf-8")
                for later in ("planned", "after-live", "missing"):
                    said = " ".join(scorecard.owner_lines({"owner": []}, parts, later, "pl"))
                    self.assertEqual("28 dni przed zmianą" in said, asked, (later, evidence))

    def test_the_number_before_the_change_is_asked_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            parts = Path(tmp) / "map.json"
            asks = scorecard.TEXT["pl"]["count_now"]
            for entry, lines in (({"status": "owner", "plain": "Ile czasu zajmuje Wam odpowiedź na zapytanie klienta?"}, 2), ({"status": "owner", "plain": "Daj Claude dostęp do Search Console."}, 2),
                                 ({"status": "owner", "plain": "Brak liczby.", "evidence": "Enquiries before: unknown (source: owner, 2027-01-01)"}, 1), ({"status": "owner", "plain": "Formularz nie zapisuje zapytań od klientów."}, 2),
                                 ({"status": "todo", "plain": "Ile zapytań przyszło?"}, 1), ({"status": "done", "plain": "Liczymy zapytania z formularza."}, 1)):
                parts.write_text(json.dumps({"measurement": entry}), encoding="utf-8")
                said = scorecard.owner_lines({"owner": []}, parts, "planned", "pl")
                self.assertEqual(len(said), lines, entry)
                self.assertEqual(f"- {asks}" in said, "evidence" not in entry, entry)

    def test_pages_closed_to_the_program_wait_for_the_owner(self):
        line = '2 address(es) that robots.txt opens to Google and closes to this program, e.g. "/a/": they were not read'
        for problems, told in (([line], True), ([], False)):
            said = scorecard.owner_lines({"owner": [], "problems": problems}, None, None, "pl")
            self.assertEqual(f"- {scorecard.TEXT['pl']['own_site']}" in said, told)

    def test_every_problem_of_the_audit_has_plain_words(self):
        """A new problem line went to the Polish card as an English program sentence."""
        source = (Path(__file__).parent / "site_audit.py").read_text(encoding="utf-8")
        lines = [(n, n.func.value.id) for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                 and n.func.attr == "append" and isinstance(n.func.value, ast.Name) and n.func.value.id in ("problems", "out")]
        lines += [(n, "not_measured") for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and ast.unparse(n.func) == "rep.not_measured.append"]
        other = json.loads((Path(__file__).parent.parent / "references" / "plain-words.json").read_text(encoding="utf-8"))["pl"]["other_reason"]
        names = {f.name: f for f in ast.parse(source).body if isinstance(f, ast.FunctionDef)}
        unread = {n.lineno for n in ast.walk(names["unread"]) if isinstance(n, ast.Call)}
        seen = 0
        for call, name in lines:
            if name == "out" and call.lineno not in unread:
                continue
            text = re.sub(r"\{[^{}]*\}", "7", ast.unparse(call.args[0])).strip("f'\"")
            seen += 1
            self.assertNotIn(scorecard.plain_reason(text, "pl"), (text, other), text)
        self.assertGreater(seen, 10)
        for text in ("2 page(s) failed in the browser: \"/a/\"", "check_links: too slow, so this comparison of pages is not complete", "sitemap \"/s.xml\" gave no usable answer: 503",
                     "7 address(es) not read: the pages read already hold 100 million characters of HTML, so this is a partial measurement",
                     "robots.txt could not be fetched: HTTP 503", "the sitemaps were not read to the end: too slow", "browser did not finish in time and was stopped"):
            self.assertNotIn(scorecard.plain_reason(text, "pl"), (text, other))
        self.assertEqual(scorecard.plain_reason("a sentence nobody translated", "pl"), other)
        slow = '"/parts/%s/": took too much computing time, this page was not checked'
        self.assertEqual(scorecard.plain_reason(slow % "speed--limit-sign", "pl"), scorecard.plain_reason(slow % "about", "pl"))
        self.assertEqual(scorecard.plain_reason("a sentence nobody translated", "en"), "a sentence nobody translated")

    def test_a_new_site_is_not_called_unpublished(self):
        """A live site that Google does not show yet was told: visitors do not see the changes."""
        mine = self.card("--later", "launch")[0]
        self.assertIn("To nowa strona", mine)
        self.assertNotIn("na stronie jeszcze ich nie widać", mine)
        self.assertNotIn("28 dni przed", mine)

    def test_the_card_counts_the_rules_no_page_shows(self):
        self.assertIn(f"program ich nie sprawdził: {site_audit.off_page()[0]} ", self.card("--later", "planned")[1])

    def test_faults_of_pages_the_owner_let_us_read_are_no_new_problems(self):
        """Nothing was edited, the owner only said "read all pages", and the card said: something got worse."""
        files = sites.healthy()
        after = snap({**files, sites.CONTACT: re.sub(r'<meta name="?description"?[^>]*>', "", files[sites.CONTACT])})
        found = ("meta.description_missing", "/contact/")
        before = snap({k: v for k, v in files.items() if k != sites.CONTACT})
        for barred, where, other in ((["/contact/"], "revealed", "new"), ([], "new", "revealed"), (["/other/"], "new", "revealed"), (None, "new", "revealed")):
            saved = {k: v for k, v in json.loads((before / "snapshot.json").read_text(encoding="utf-8")).items() if k != "barred"}
            (before / "snapshot.json").write_text(json.dumps(saved if barred is None else {**saved, "barred": barred}), encoding="utf-8")
            diff = score(before, after)[1]["diff"]
            self.assertIn(found, {(f.get("check"), f.get("page")) for f in diff[where]}, barred)  # a page nobody knew of may be one this work has made
            self.assertNotIn(found, {(f.get("check"), f.get("page")) for f in diff[other]}, barred)

    def test_old_faults_of_a_page_that_was_hidden_are_no_new_problems(self):
        """Opening a page to Google looked like damage: nobody checks a noindex page, so its old faults came up as new."""
        files = sites.healthy()
        plain = re.sub(r'<meta name="?description"?[^>]*>', "", files[sites.CONTACT])
        self.assertNotEqual(plain, files[sites.CONTACT])
        hidden = {**files, sites.CONTACT: plain.replace("<head>", '<head><meta name="robots" content="noindex">')}
        before, after = snap(hidden), snap({**files, sites.CONTACT: plain})
        data = score(before, after)[1]
        self.assertEqual((data["diff"]["new"], data["diff"]["newly_broken_rules"]), ([], []))
        self.assertIn(("meta.description_missing", "/contact/"), {(f["check"], f["page"]) for f in data["diff"]["revealed"]})
        text = (after / "scorecard.md").read_text(encoding="utf-8")
        self.assertIn("## Tego wcześniej nikt nie sprawdził", text)
        self.assertNotIn("gorzej", text.split("\n## ")[0])
        self.assertIn("mogą być stare albo nowe", text.split("\n## ")[0])  # the verdict must not promise that this work did not cause them
        self.assertTrue(score(snap(files), after)[1]["diff"]["new"])  # the same fault on a page that was open before is new

    def test_a_point_nobody_could_measure_before_brings_no_new_problem(self):
        """The refused counter of visits was named only after the first round: the old layer over the page came up as damage of this work."""
        fault = {"check": "ux.interstitial", "severity": "high", "page": "/a/", "text": "x"}
        after = side(found=["/a/", "/b/"], faults=[fault])
        for before, where in ((side(blind=["ux.interstitial"], measured=[]), "revealed"), (side(), "new"), (side(blind=["title.long"]), "new"),
                              (side(blind=["ux.interstitial"], faults=[{**fault, "page": "/b/"}]), "new")):
            diff = scorecard.compare({**before, "found": ["/a/", "/b/"]}, after)
            self.assertEqual([k for k in ("new", "revealed") if diff[k]], [where])

    def test_what_an_update_of_the_skill_added_is_not_called_damage(self):
        fault = {"check": "ux.interstitial", "severity": "high", "page": "/a/", "text": "x"}
        for known, where in ((["title.long"], "revealed"), (["title.long", "ux.interstitial"], "new"), ([], "new")):
            diff = scorecard.compare(side(known=known), side(known=["title.long", "ux.interstitial"], faults=[fault]))
            self.assertEqual([k for k in ("new", "revealed") if diff[k]], [where], known)

    def test_a_question_first_answered_now_is_not_called_damage(self):
        failed = {"Q-X-01": {"severity": "high", "topic": "x", "ask": "?", "plain": "x", "rules": ["G-1"]}}
        after = side(failed=failed, asked_state={"Q-X-01": "failed"}, rules={"G-1": "broken"}, asked={"G-1": "broken"})
        met = {"rules": {"G-1": "met"}, "asked": {"G-1": "met"}}
        for state, wording, where in (("missing", ["Q-X-01"], "revealed"), ("refused", ["Q-X-01"], "revealed"), ("passed", ["Q-X-01"], "new"), ("na", ["Q-X-01"], "new"),
                                      (None, ["Q-X-01"], "new"), (None, ["Q-Y-01"], "revealed"), (None, [], "new")):
            diff = scorecard.compare(side(asked_state={"Q-X-01": state} if state else {}, wording=wording, **met), after)
            self.assertEqual([k for k in ("new", "revealed") if diff[k]], [where], (state, wording))
            self.assertEqual(bool(diff["newly_broken_rules"]), where == "new", (state, wording))

    def test_a_fault_on_a_page_added_since_is_new_even_when_nobody_could_measure_the_point_before(self):
        fault = {"check": "ux.interstitial", "severity": "high", "page": "/added/", "text": "x"}
        diff = scorecard.compare(side(blind=["ux.interstitial"], measured=[]), side(pages=["/a/", "/b/", "/added/"], faults=[fault]))
        self.assertEqual([k for k in ("new", "revealed") if diff[k]], ["new"])

    def test_a_page_the_first_run_may_have_left_unread_is_not_called_worse(self):
        fault = {"check": "title.long", "severity": "high", "page": "/late/", "text": "x"}
        later = side(pages=["/a/", "/b/", "/late/"], faults=[fault])
        for problems, where in (([], "new"), (["1 page(s) not read"], "revealed")):
            diff = scorecard.compare(side(problems=problems), later)
            self.assertEqual([k for k in ("new", "revealed") if diff[k]], [where])

    def test_card_tells_the_owner_which_addresses_were_taken_for_counters(self):
        for counters, seen in ((["/api/count"], True), ([], False)):
            text = "\n".join(scorecard.gap_lines({**side(), "gaps": {}, "no_answers": False, "unanswered": [], "counters": counters}, "pl"))
            self.assertEqual("/api/count" in text, seen)

    def test_regression_sets_exit_two(self):
        rc, data = score(self.good, self.bad)
        self.assertEqual(rc, 2)
        self.assertTrue(data["diff"]["new"])

    def test_deleting_a_page_is_not_an_improvement(self):
        files = {n: t for n, t in sites.without_links_to(sites.CONTACT).items() if n != sites.CONTACT}
        files["sitemap.xml"] = sites.sitemap([sites.HOME, sites.BREAD, sites.CAKES])
        rc, data = score(self.good, snap(files))
        self.assertEqual((rc, data["diff"]["gone"]), (2, ["/contact/"]))
        for line, expected in (("/contact/ -> /", []), ("/contact/ -> gone: the owner closed it", []), ("/contact/ -> /nowhere/", None), ("/contact/ -> gone: old", None)):
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "removed.txt").write_text(f"# removed on purpose\n\n{line}\n")
                rc, data = score(self.good, snap(files), "--removed", str(Path(tmp) / "removed.txt"))
                self.assertEqual((rc == 4, data["diff"]["gone"] if data else None), (expected is None, expected), line)

    def test_a_line_of_earlier_work_breaks_nothing(self):
        """removed.txt stays between two pieces of work; the page it points to may be gone by then."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "removed.txt").write_text("/very-old/ -> /also-gone/\n")
            self.assertNotEqual(score(self.bad, self.good, "--removed", str(Path(tmp) / "removed.txt"))[0], 4)

    def test_the_card_of_the_owner_shows_no_program_names(self):
        rows = [{"check": "site.duplicate_description", "severity": "high", "page": "/", "text": "Two pages share one description"},
                {"question": "Q-SPAM-03", "severity": "high", "topic": "spam", "ask": "", "plain": "Ten tekst powtarza się na trzech stronach"}]
        for lang in scorecard.TEXT:
            text = "\n".join(scorecard.lines(rows, lang))
            self.assertIn("powtarza", text)
            self.assertNotRegex(text, r"Q-[A-Z]|[a-z]+\.[a-z_]+\b")

    def test_the_card_names_the_days_on_which_somebody_looks(self):
        guide = (scorecard.REFERENCES / "measurement.md").read_text(encoding="utf-8")
        days = [int(n) for pair in re.findall(r"`seo-watch`: (\d+) and (\d+) days", guide) for n in pair]
        self.assertEqual(len(days), 2)
        weeks = [round(n / 7) for n in days]
        self.assertIn(f"{weeks[0]} i {weeks[1]} tygodniach", scorecard.TEXT["pl"]["later"])
        for text in (scorecard.TEXT["en"]["later"], guide):
            self.assertIn(f"{weeks[0]} and {weeks[1]} weeks", text)
        watch = Path.home() / ".local/share/seo-watch/verdict.py"
        if not watch.is_file():
            self.skipTest("seo-watch is not on this computer")
        spec = importlib.util.spec_from_file_location("verdict", watch)
        assert spec is not None and spec.loader is not None
        verdict = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {"verdict": verdict}):
            spec.loader.exec_module(verdict)
        start = dt.date(2027, 1, 1)
        self.assertEqual([(verdict.due(start, name) - start).days for name in verdict.CHECKS], days)

    def test_the_card_says_what_nobody_counts(self):
        self.assertIn("zamówień od klientów nikt nie liczy", scorecard.TEXT["pl"]["later"])
        self.assertIn("nobody counts enquiries", scorecard.TEXT["en"]["later"])

    def test_a_part_looked_at_before_this_work_was_not_checked_now(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "m.json"
            file.write_text(json.dumps({n: {"status": "done", "checked": "2020-01-01" if n == "on-page" else "2027-01-02"} for n in scorecard.seo_map.parts()}), encoding="utf-8")
            self.assertEqual(scorecard.part_lines(file, "pl")[:-1], [])  # the last line counts the rules no page shows
            self.assertEqual(scorecard.part_lines(file, "en", "2027-01-01")[:-1], ["- Parts of SEO nobody checked (1): titles, descriptions and internal links"])

    def test_unanswered_questions_are_never_a_full_result(self):
        rc, data = score(self.good)
        self.assertEqual(rc, 3)
        self.assertFalse(data["before"]["complete"])

    def test_answers_on_one_side_only_are_left_out_of_both(self):
        for root in (self.good, self.bad):
            with contextlib.redirect_stdout(io.StringIO()):
                review.main(["sheet", "--snap", str(root)])
        self.assertFalse(scorecard.has_answers(self.good))  # a fresh sheet holds no answer
        sheet = json.loads((self.good / "answers.json").read_text(encoding="utf-8"))
        next(iter(sheet["answers"].values())).update(verdict="na", note="this site sells nothing, so the question has no subject here")
        (self.good / "answers.json").write_text(json.dumps(sheet), encoding="utf-8")
        _, data = score(self.bad, self.good)
        self.assertEqual(set(data["before"]["rules"]), set(data["after"]["rules"]))
        self.assertIn("Tylko jedna strona", (self.good / "scorecard.md").read_text(encoding="utf-8"))

    def test_a_fault_nobody_looked_at_again_is_not_repaired(self):
        fault = {"severity": "high", "topic": "title", "ask": "", "plain": "what is wrong"}
        for state, where in (("missing", "lost"), ("unmeasured", "lost"), ("passed", "fixed"), ("na", "removed")):
            diff = scorecard.compare(side(failed={"Q-A-01": fault}), side(asked_state={"Q-A-01": state}))
            self.assertEqual({k: len(diff[k]) for k in ("fixed", "lost", "removed")}, {k: int(k == where) for k in ("fixed", "lost", "removed")}, state)

    def test_a_fault_that_spreads_is_new(self):
        before, after = side(faults=[fault("title.long", "/a/")]), side(faults=[fault("title.long", "/a/"), fault("title.long", "/b/")])
        diff = scorecard.compare(before, after)
        self.assertEqual(([f["page"] for f in diff["new"]], diff["fixed"]), (["/b/"], []))

    def test_fixing_one_page_of_two_is_no_new_problem(self):
        before, after = side(faults=[fault("title.long", "/a/"), fault("title.long", "/b/")]), side(faults=[fault("title.long", "/b/")])
        diff = scorecard.compare(before, after)
        self.assertEqual(([f["page"] for f in diff["fixed"]], diff["new"], len(diff["left"])), (["/a/"], [], 1))

    def test_a_second_fault_on_the_same_page_is_new(self):
        one = fault("site.broken_link", "/a/")
        self.assertEqual(len(scorecard.compare(side(faults=[one]), side(faults=[one, one]))["new"]), 1)

    def test_one_fault_swapped_for_another_is_fixed_and_new(self):
        link = "site.broken_link"
        before = side(faults=[fault(link, "/a/", "/x is missing"), fault(link, "/a/", "/y is missing")])
        after = side(faults=[fault(link, "/a/", "/y is missing"), fault(link, "/a/", "/z is missing")])
        diff = scorecard.compare(before, after)
        self.assertEqual([[f["text"][:2] for f in diff[k]] for k in ("fixed", "left", "new")], [["/x"], ["/y"], ["/z"]])

    def test_the_same_fault_with_another_count_is_still_open(self):
        before, after = (side(faults=[fault("title.long", "/a/", f"Title has {n} characters")]) for n in (72, 71))
        diff = scorecard.compare(before, after)
        self.assertEqual((diff["fixed"], diff["new"], len(diff["left"])), ([], [], 1))

    def test_numbers_inside_addresses_tell_faults_apart(self):
        before, after = (side(faults=[fault("site.broken_link", "/a/", f"/post/{n} is missing")]) for n in (1, 2))
        self.assertEqual(len(scorecard.compare(before, after)["new"]), 1)

    def test_a_page_that_was_not_read_is_neither_deleted_nor_repaired(self):
        before = side(found=["/a/", "/b/"], faults=[fault("title.long", "/b/")])
        diff = scorecard.compare(before, side(pages=["/a/"], problems=["1 address(es) not read: --limit 1 reached"]))
        self.assertEqual((diff["removed"], diff["gone"], len(diff["lost"]), diff["unread"]), ([], [], 1, ["/b/"]))

    def test_a_rule_that_broke_without_a_listed_fault_is_named(self):
        before, after = (side(rules={"G-X-01": s}, asked={"G-X-01": s}, severity={"G-X-01": "high"}, site="https://x.test/", created="2027-01-01",
                              complete=True, lighthouse={}, gaps={}, no_answers=False, unanswered=[], topics={}) for s in ("met", "broken"))
        diff = scorecard.compare(before, after)
        self.assertIn("(1): G-X-01", scorecard.markdown({"before": before, "after": after}, diff, "pl").split("NOWE PROBLEMY")[1].split("##")[0])

    def test_answers_are_judged_as_strictly_as_in_the_gate(self):
        with contextlib.redirect_stdout(io.StringIO()):
            review.main(["sheet", "--snap", str(self.good)])
        seen = []
        real = review.gate

        def spy(*args):
            seen.append(args)
            return real(*args)

        with mock.patch.object(review, "gate", spy):
            scorecard.load(self.good)
        self.assertEqual(seen[0][4], review.load_traces(scorecard.REFERENCES / "question-traces.json"))
        self.assertTrue(seen[0][4])

    def test_the_card_opens_with_site_date_and_result(self):
        score(self.bad, self.good)
        head = (self.good / "scorecard.md").read_text(encoding="utf-8").split("| |")[0]
        for part in ("https://", "przed: 20", "Jest lepiej", "Search Console", "NIEPEŁNY POMIAR"):
            self.assertIn(part, head)

    def test_reasons_for_gaps_are_plain_polish_without_lists_of_ids(self):
        score(self.good)
        last = (self.good / "scorecard.md").read_text(encoding="utf-8").split("## Niesprawdzone")[1]
        self.assertIn("To nie są wykryte błędy", last)
        self.assertNotRegex(last, r"not part of this run|server|Q-[A-Z]")

    def test_a_check_that_did_not_run_repairs_nothing(self):
        diff = scorecard.compare(side(faults=[fault("ux.interstitial", "/a/")]), side(measured=[]))
        self.assertEqual((diff["fixed"], len(diff["lost"])), ([], 1))

    def test_a_fault_on_a_deleted_page_is_not_called_fixed(self):
        diff = scorecard.compare(side(faults=[fault("title.long", "/b/")]), side(pages=["/a/"]))
        self.assertEqual((diff["fixed"], len(diff["removed"])), ([], 1))

    def test_a_rule_known_only_from_a_finding_stays_in_the_count(self):
        before = side(faults=[fault("title.long", "/a/")], rules={"G-X-01": "broken"}, finding_rules={"G-X-01": ["title.long"]}, severity={"G-X-01": "high"})
        after = side()
        scorecard.compare(before, after)
        self.assertEqual(after["rules"], {"G-X-01": "met"})
        unmeasured = side(measured=[])
        scorecard.compare(before, unmeasured)
        self.assertEqual(unmeasured["rules"], {"G-X-01": "not checked"})

    def test_a_rule_open_on_both_sides_is_not_lost(self):
        before = side(rules={"G-X-01": "broken"}, asked={"G-X-01": "not checked"})
        after = side(rules={"G-X-01": "not checked"}, asked={"G-X-01": "not checked"})
        self.assertEqual(scorecard.compare(before, after)["lost_rules"], [])

    def test_every_check_and_topic_has_plain_polish_words(self):
        words = review.read_json(scorecard.REFERENCES / "plain-words.json")["pl"]
        topics = {q["topic"] for q in review.load_questions(scorecard.REFERENCES / "questions.json").values()}
        self.assertEqual((set(site_audit.ALL_IDS) - set(words["checks"]), topics - set(words["topics"])), (set(), set()))

    def test_the_card_speaks_polish(self):
        score(self.good, self.bad)
        card = (self.bad / "scorecard.md").read_text(encoding="utf-8")
        self.assertIn("Adres, który podstrona wskazuje Google, prowadzi do podstrony, której nie ma", card)

    def test_broken_input_and_bad_arguments_exit_four(self):
        (self.good / "answers.json").write_text("[]", encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(scorecard.main(["--before", str(self.good)]), 4)
            with self.assertRaises(SystemExit) as stop:
                scorecard.main(["--nonsense"])
        self.assertEqual(stop.exception.code, 4)

    def test_a_vanished_page_that_was_kept_out_of_google_is_no_loss(self):
        files = sites.healthy()
        files[sites.CONTACT] = files[sites.CONTACT].replace("<head>", '<head><meta name="robots" content="noindex">')
        self.assertNotIn("/contact/", scorecard.load(snap(files))["found"])

    def test_lighthouse_shows_the_weakest_page(self):
        (self.good / "lighthouse").mkdir()
        for name, value in (("a", 0.6), ("b", 1)):
            (self.good / "lighthouse" / f"{name}.json").write_text(json.dumps({"finalDisplayedUrl": name, "categories": {"seo": {"score": value}}}))
        _, data = score(self.good)
        self.assertEqual(data["before"]["lighthouse"]["seo"], {"lowest": 60, "page": "a", "average": 80, "pages": 2})


if __name__ == "__main__":
    unittest.main()
