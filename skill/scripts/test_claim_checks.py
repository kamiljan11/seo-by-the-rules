"""Table-driven tests for claim_checks: every id has a page that fires and near misses that do not."""
from __future__ import annotations

import unittest

import claim_checks as cl
import content_checks as cc
import page_checks as pc
from test_content_checks import event, view
from test_page_checks import PL, doc, js, ld, rf, title

CTX = "https://schema.org"


def job(text: str, **kw) -> str:
    markup = {"@context": CTX, "@type": "JobPosting", "title": "Teacher", "validThrough": "2027-02-01", **kw}
    return doc(title("Teacher") + ld(**markup), f"<main><h1>Teacher</h1><p>{text}</p></main>")


def video(**kw) -> str:
    return doc(title("Film") + ld(**{"@context": CTX, "@type": "VideoObject", "name": "Film", **kw}), "<h1>Film</h1>")


def listing(marked: str, shown: str, extra: str = "") -> str:
    items = [{"@type": "ListItem", "position": i + 1, "url": f"/kurs/{c}/"} for i, c in enumerate(marked)]
    links = "".join(f'<li><a href="/kurs/{c}/">Kurs {c}</a></li>' for c in shown)
    return doc(title("Kursy") + ld(**{"@context": CTX, "@type": "ItemList", "itemListElement": items}), f"<main><h1>Kursy</h1><ul>{links}</ul>{extra}</main>")


def listing_by_id(marked: str, shown: str) -> str:
    """The same list, each course nested and named only by its @id."""
    items = [{"@type": "ListItem", "position": i + 1, "item": {"@type": "Course", "@id": f"/kurs/{c}/", "name": c}} for i, c in enumerate(marked)]
    links = "".join(f'<li><a href="/kurs/{c}/">Kurs {c}</a></li>' for c in shown)
    return doc(title("Kursy") + ld(**{"@context": CTX, "@type": "ItemList", "itemListElement": items}), f"<main><h1>Kursy</h1><ul>{links}</ul></main>")


def say(text: str) -> str:
    return doc(title("Regulamin"), f"<main><h1>Regulamin</h1><p>{text}</p></main>")


def lost(words: int, tag: str = "div", text: str = "Terminy i ceny") -> dict:
    return {"render_facts": rf(desktop_only=[{"selector": f"{tag}.x", "tag": tag, "words": words, "text": text}])}


CANON = '<link rel="canonical" href="https://shop.test/a/">'
REMOTE = {"jobLocationType": "TELECOMMUTE"}
CASES: dict[str, tuple[list, list]] = {
    "video.expired": ([(video(expires="2026-06-30T23:59:00+02:00"), {})],
                      [(video(expires="2027-06-30"), {}), (video(), {}), (video(expires="soon"), {})]),
    "job.closed": (
        [(job("Rekrutacja na to stanowisko zakończyła się 18 grudnia 2026."), {}), (job("This position has been filled. Thank you."), {}),
         (job("Die Stelle ist bereits besetzt."), {})],
        [(job("Rekrutacja trwa do końca stycznia."), {}), (job("This position has been filled.", validThrough="2026-12-18"), {}),
         (job("Ogłoszenie zdejmiemy, gdy rekrutacja zostanie zakończona."), {}), (job("We answer when the position is filled."), {})]),
    "job.not_remote": (
        [(job("W każdy wtorek zajęcia stacjonarne w naszej szkole.", **REMOTE), {}), (job("Hybrid, two days in our office.", **REMOTE), {})],
        [(job("Praca w pełni zdalna.", **REMOTE), {}), (job("Zajęcia stacjonarne w naszej szkole."), {}),
         (job("Nie wymagamy obecności w naszym biurze.", **REMOTE), {}), (job("Dwa lata pracy w biurze lub recepcji.", **REMOTE), {})]),
    "schema.list_incomplete": (
        [(listing("abcde", "abcdef"), {}), (listing_by_id("abcde", "abcdef"), {})],
        [(listing_by_id("abcde", "abcde"), {}), (listing("abcde", "abcde"), {}), (listing("abc", "abcdefgh"), {}), (listing("ab", "abc"), {}),
         (listing("abcde", "abcde", '<p><a href="/blog/f/">Wpis</a></p>'), {}), (listing("abcdef", "abcde"), {})]),
    "snippet.wrong_element": (
        [(doc(title("A"), "<p class='x' data-nosnippet>Tekst</p>"), {}), (doc(title("A"), '<li data-nosnippet="">T</li>'), {})],
        [(doc(title("A"), "<div data-nosnippet>T</div><SPAN data-nosnippet>T</SPAN><section data-nosnippet>T</section>"), {}),
         (doc(title("A"), "<p>data-nosnippet</p>"), {})]),
    "canonical.rewritten": (
        [(doc(title("A") + CANON, js("document.querySelector('link[rel=\"canonical\"]').setAttribute('href', location.href);")), {}),
         (doc(title("A") + CANON, js("const c=document.querySelector('link[rel=canonical]');c.href = window.location.href")), {})],
        [(doc(title("A") + CANON, js("const c=document.querySelector('link[rel=canonical]').href;share(location.href)")), {}),
         (doc(title("A"), js("document.querySelector('link[rel=canonical]').href = location.href")), {})]),
    "reviews.rewarded": (
        [(say("Uczestnik, który wystawi szkole opinię z oceną pięć gwiazdek, otrzymuje 80 zł zniżki na kolejny semestr."), {}),
         (say("Leave us a review and get a 10% discount on your next order."), {}), (say("Get a free gift for your review."), {})],
        [(say("Za opinie nie dajemy rabatów."), {}), (say("Stali klienci otrzymują 10% rabatu. Przeczytaj opinie."), {}),
         (say("We do not give a discount for reviews."), {}), (say("Przeczytaj opinie naszych klientów."), {})]),
    "mobile.hidden_content": ([(say("x"), lost(14 + 6, "table")), (say("x"), lost(40))], [(say("x"), lost(8)), (say("x"), {"render_facts": rf()})]),
}


class Cases(unittest.TestCase):
    def test_every_id_has_cases(self) -> None:
        self.assertEqual(set(CASES), set(cl.IDS))

    def test_defects_fire_and_near_misses_do_not(self) -> None:
        for check, (bad, good) in CASES.items():
            for wanted, pages in ((True, bad), (False, good)):
                for i, (html, kw) in enumerate(pages):
                    with self.subTest(check=check, wanted=wanted, i=i):
                        self.assertEqual(check in {f["id"] for f in cl.check(view(html, **kw))}, wanted)

    def test_hidden_table_is_high(self) -> None:
        self.assertEqual([cl.check(view(say("x"), **lost(20, t)))[0]["severity"] for t in ("table", "div")], ["high", "medium"])

    def test_prices(self) -> None:
        for text, wanted in {"1 390 zł": {1390.0}, "1.390,50 PLN": {1390.5}, "€49.99": {49.99}, "od 99 zł do 120 zł": {99.0, 120.0}, "14 tygodni": set(), "12 000 kr.": {12000.0}}.items():
            with self.subTest(text=text):
                self.assertEqual(cl.prices(text), wanted)


class ExtendedPatterns(unittest.TestCase):
    """Wordings the third exam site used and the older checks missed."""

    def ids(self, html: str) -> set[str]:
        return {f["id"] for f in cc.check(view(html))}

    def test_paid_article_with_the_partner_link_elsewhere(self) -> None:
        def page(rel: str, note: str) -> str:
            markup = ld(**{"@context": CTX, "@type": "BlogPosting", "headline": "Norwegia"})
            return doc(title("Norwegia") + markup, f'<article><h1>Norwegia</h1><p>{PL}</p><p>Wyjazdy organizuje <a {rel} href="https://fiord-i-morze.test/x">biuro Fiord i Morze</a>.</p>'
                       f'<p>Kurs opisuje też <a href="https://urzad.test/">urząd</a>.</p><p>{note}</p></article>')
        note = "Artykuł powstał w ramach płatnej współpracy z biurem Fiord i Morze."
        self.assertIn("links.paid_unqualified", self.ids(page("", note)))
        self.assertNotIn("links.paid_unqualified", self.ids(page('rel="sponsored"', note)))
        self.assertNotIn("links.paid_unqualified", self.ids(page("", "Artykuł nie jest wynikiem płatnej współpracy.")))

    def test_postponed_in_the_present_tense(self) -> None:
        def page(text: str) -> str:
            return doc(title("Warsztat") + event(start="2027-01-23T10:00:00+01:00"), f"<main><h1>Warsztat</h1><p>{text}</p></main>")
        self.assertIn("event.rescheduled", self.ids(page("Warsztat zaplanowany na 23 stycznia przenosimy na sobotę 20 lutego 2027.")))
        self.assertNotIn("event.rescheduled", self.ids(page("23 stycznia 2027. Jeśli tempo Ci nie pasuje, przenosimy Cię do innej grupy.")))

    def test_last_season_in_the_title(self) -> None:
        course = ld(**{"@context": CTX, "@type": "Course", "name": "B2", "hasCourseInstance": {"@type": "CourseInstance", "startDate": "2027-02-01"}})
        self.assertIn("title.year_mismatch", self.ids(doc(title("Angielski B2 2025/2026: kurs") + course, "<h1>B2</h1>")))
        for good in ("Angielski B2 2026/2027: kurs", "Angielski B2 2027", "Angielski B2", "Angielski B2 2027/2028"):
            with self.subTest(good=good):
                self.assertNotIn("title.year_mismatch", self.ids(doc(title(good) + course, "<h1>B2</h1>")))

    def test_inflected_words_are_no_keyword_list(self) -> None:
        def stuffed(text: str) -> bool:
            return "description.stuffed" in {f["id"] for f in pc.check(view(doc(title("Kurs") + f'<meta name="description" content="{text}">')))}
        self.assertFalse(stuffed("Norweski od podstaw raz w tygodniu, w piątki po południu. Kurs dla osób, które jadą do pracy do Norwegii lub pracują z norweską firmą."))
        self.assertTrue(stuffed("Norweski kurs, norweski online, norweski tanio, kurs norweskiego"))


if __name__ == "__main__":
    unittest.main()
