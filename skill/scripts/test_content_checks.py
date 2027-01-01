"""Table-driven tests for content_checks: every id has a page that fires and near misses that do not."""
from __future__ import annotations

import json
import time
import unittest
from datetime import date

import content_checks as cc
import page_checks as pc
import seo_audit
from test_page_checks import BASE, EN, PL, doc, js, ld, png, rf, title

DE = ("Das ist die Werkstatt, die Sie für Ihr Auto brauchen. Wir sind die ganze Woche für Sie da und unser Team ist bereit, "
      "bei jedem Problem zu helfen. Sagen Sie uns, was nicht stimmt, und wir prüfen es für Sie. ") * 2


def view(html: str, assets: dict | None = None, **kw) -> pc.Page:
    parser = seo_audit.PageParser()
    parser.feed(html)
    kw.setdefault("read_asset", (assets or {}).get)
    return pc.Page(path="/a/", url=BASE + "a/", html=html, parser=parser, base=BASE, today=date(2026, 12, 31), **kw)


def run(html: str, assets: dict | None = None, **kw) -> list[dict]:
    return cc.check(view(html, assets, **kw))


def event(country: str = "PL", start: str = "2027-06-12T10:00:00+02:00", **kw) -> str:
    place = {"@type": "Place", "name": "Hall", "address": {"@type": "PostalAddress", "addressCountry": country}}
    return ld(**{"@context": "https://schema.org", "@type": "Event", "name": "Bread workshop", "startDate": start, "location": place, **kw})


def stock(state: str = "InStock", **kw) -> dict:
    return {"offers": {"@type": "Offer", "price": "10", "availability": f"https://schema.org/{state}", **kw}}


def product(**kw) -> str:
    return ld(**{"@context": "https://schema.org", "@type": "Product", "name": "Linen apron", **stock(), **kw})


def article(**kw) -> str:
    return ld(**{"@context": "https://schema.org", "@type": "BlogPosting", "headline": "Flour", **kw})


def org(logo: str) -> str:
    return ld(**{"@context": "https://schema.org", "@type": "Organization", "name": "X", "logo": logo})


def og(url: str) -> str:
    return f'<meta property="og:image" content="{url}">'


def no_src(**kw) -> dict:
    return {"render_facts": rf(images_no_src=[{"data_src": "/img/loaf.jpg", "alt": "Loaf on a board", "selector": "img.scroll", "chrome": False, **kw}])}


EXT = '<a href="https://partner.test/mill">Mill</a>'
SPONSORED = '<a rel="sponsored" href="https://partner.test/mill">Mill</a>'
CASES: dict[str, tuple[list, list]] = {
    "schema.timezone": (
        [(doc(event(start="2027-06-12T10:00:00+01:00")), {}),
         (doc(event("Deutschland", "2027-01-12T10:00:00+02:00")), {}),
         (doc(event("Ísland", "2027-06-12T10:00:00+02:00")), {}),
         (doc(event("PL", "2027-06-12T10:00", offers={"@type": "Offer", "validFrom": "2027-05-01T08:00:00+01:00"})), {})],
        [(doc(event()), {}), (doc(event("PL", "2027-01-12T10:00:00+01:00")), {}), (doc(event("IS", "2027-06-12T10:00:00+00:00")), {}),
         (doc(event(start="2027-06-12T08:00:00Z")), {}), (doc(event("US", "2027-06-12T10:00:00+05:00")), {}),
         (doc(event(start="2027-06-12T10:00:00+01:00", eventAttendanceMode="https://schema.org/OnlineEventAttendanceMode")), {})]),
    "img.scroll_only": (
        [(doc(body='<img class="scroll" data-src="/img/loaf.jpg" alt="Loaf on a board">'), no_src())],
        [(doc(), no_src(alt="")), (doc(), no_src(chrome=True)), (doc(), {"render_facts": rf(images_no_src=[])}),
         (doc(body='<noscript><img src="/img/loaf.jpg" alt="Loaf on a board"></noscript>'), no_src())]),
    "img.css_background": (
        [(doc(ld(**{"@type": "Recipe", "name": "Rolls", "image": [BASE + "img/rolls-16x9.jpg", BASE + "img/rolls-4x3.jpg"]}),
              "<div style=\"background-image:url('/img/rolls-4x3.jpg')\"></div>"), {}),
         (doc(product(image="/img/apron.webp") + "<style>.hero{background:#fff url(/img/apron.webp) center}</style>", '<div class="hero"></div>'), {}),
         (doc(product(image="/img/apron.webp") + '<link rel="stylesheet" href="/css/site.css">', '<div class="hero"></div>'),
          {"assets": {BASE + "css/site.css": b".hero{background-image:url(../img/apron.webp)}"}})],
        [(doc(ld(**{"@type": "Recipe", "name": "Rolls", "image": BASE + "img/rolls-16x9.jpg"}),
              "<div style=\"background-image:url('/img/rolls-16x9.jpg')\"></div><img src=\"/img/rolls-800w.jpg\" alt=\"Rolls\">"), {}),
         (doc(product(image="/img/apron.webp"), "<div style=\"background:url(/img/linen-texture.webp)\"></div>"), {}),
         (doc("", "<div style=\"background:url(/img/apron.webp)\"></div>"), {})]),
    "schema.logo_small": (
        [(doc(org("/logo.png")), {"assets": {BASE + "logo.png": png(80, 80)}}), (doc(org("/logo.png")), {"assets": {BASE + "logo.png": png(400, 90)}})],
        [(doc(org("/logo.png")), {"assets": {BASE + "logo.png": png(112, 112)}}), (doc(org("/logo.svg")), {"assets": {BASE + "logo.svg": b"<svg xmlns='http://www.w3.org/2000/svg'/>"}})]),
    "video.content_url": (
        [(doc(ld(**{"@type": "VideoObject", "name": "Folding", "contentUrl": BASE + "a/"})), {}),
         (doc(ld(**{"@type": "VideoObject", "name": "Folding", "contentUrl": "https://www.youtube.com/watch?v=abc"})), {}),
         (doc(ld(**{"@type": "VideoObject", "name": "Folding", "contentUrl": "/films/folding/"})), {"assets": {BASE + "films/folding/": b"<!doctype html><html></html>"}})],
        [(doc(ld(**{"@type": "VideoObject", "name": "Folding", "contentUrl": "/v/folding.mp4", "embedUrl": BASE + "a/"})), {}),
         (doc(ld(**{"@type": "VideoObject", "name": "Folding", "contentUrl": "https://cdn.test/v/123"})), {})]),
    "img.preferred_logo": (
        [(doc(article() + og("/img/logo.png")), {}), (doc(article() + og("/img/mark.png") + org("/img/mark.png")), {}),
         (doc(article(image="/img/mark.png")), {"site_logos": frozenset({BASE + "img/mark.png"})})],
        [(doc(article(image="/img/flour.jpg") + og("/img/flour.jpg") + org("/img/logo.png")), {}), (doc(article() + og("/img/catalogos-de-pan.jpg")), {})]),
    "links.paid_unqualified": (
        [(doc("", f"<p>This is a sponsored post. We bake with flour from {EXT}.</p>"), {}),
         (doc("", f"<p>Tekst powstał w ramach płatnej współpracy z partnerem. Polecamy: {EXT}.</p>"), {}),
         (doc("", f"<p>Dieser Beitrag ist eine bezahlte Partnerschaft: {EXT}</p>"), {}), (doc("", f"<p>Kostuð umfjöllun: {EXT}</p>"), {}),
         (doc("", f'<div class="box"><span>Anzeige</span><p>Bestes Mehl aus der Region: {EXT}</p></div>'), {})],
        [(doc("", f"<p>This is a sponsored post. We bake with flour from {SPONSORED}.</p>"), {}),
         (doc("", f"<p>This is not a sponsored post, we simply like {EXT}.</p>"), {}),
         (doc("", f"<p>To nie jest materiał sponsorowany, lubimy {EXT}.</p>"), {}),
         (doc("", f"<p>Sponsored post.</p><p>{'word ' * 20}</p><footer><p>Site by {EXT}</p></footer>"), {}),
         (doc("", f"<p>Reklama w internecie kosztuje, pisze {EXT}.</p>"), {})]),
    "schema.availability_mismatch": (
        [(doc(product(), "<h1>Linen apron</h1><p class=\"notice\">Sold out until spring.</p>"), {}),
         (doc(event(**stock()), "<h1>Warsztaty</h1><p>Komplet – brak wolnych miejsc na 12 czerwca.</p>"), {}),
         (doc(event(**stock()), "<h1>Kurs</h1><p>Ausgebucht.</p>"), {}), (doc(product(), "<h1>Svunta</h1><p>Uppselt</p>"), {}),
         (doc(event(**stock()), "<h1>Warsztaty</h1><h2>Zapisy</h2><p>Zapisy na ten termin są zamknięte.</p>"), {})],
        [(doc(product(**stock("SoldOut")), "<h1>Linen apron</h1><p>Sold out until spring.</p>"), {}),
         (doc(product(), "<h1>Linen apron</h1><p>If it is sold out, write to us.</p>"), {}),
         (doc(product(), "<h1>Linen apron</h1><p>In stock.</p><section class=\"related\"><p>Cotton apron: sold out</p></section>"), {}),
         (doc(event(**stock()), "<h1>Warsztaty</h1><p>Termin 3 maja: brak wolnych miejsc.</p><p>12 czerwca: są miejsca.</p>"), {}),
         (doc(product(), "<h1>Linen apron</h1><h2>Colours</h2><p>The blue one is sold out.</p>"), {})]),
    "event.rescheduled": (
        [(doc(event(), "<h1>Warsztaty</h1><p>Przenieśliśmy zajęcia z 12 czerwca na 22 lipca 2027.</p>"), {}),
         (doc(event(), "<h1>Workshop</h1><p>The class was moved to 22 July 2027.</p>"), {}),
         (doc(event(), "<h1>Kurs</h1><p>Der Kurs wurde auf den 22. Juli 2027 verschoben.</p>"), {}),
         (doc(event(), "<h1>Námskeið</h1><p>Námskeiðið var fært til 22. júlí 2027.</p>"), {}),
         (doc(event(), "<h1>Warsztaty</h1><p>Zapisy do 12 czerwca 2027.</p><p>Termin: sobota, <s>12 czerwca</s> <strong>22 lipca 2027</strong></p>"), {})],
        [(doc(event(eventStatus="https://schema.org/EventRescheduled"), "<h1>W</h1><p>The class was moved to 22 July 2027.</p>"), {}),
         (doc(event(), "<h1>W</h1><p>If you fall ill, your place can be moved to 22 July 2027.</p>"), {}),
         (doc(event(), "<h1>W</h1><p>Date: Saturday, 12 June 2027</p><p>We moved to a new hall in 2024.</p>"), {}),
         (doc(event(), "<h1>W</h1><p>Termin: 11-12 czerwca 2027</p>"), {})]),
    "title.year_mismatch": (
        [(doc(title("Bread workshop, Wrocław 2025") + event()), {})],
        [(doc(title("Bread workshop 2027") + event()), {}), (doc(title("Bread workshop, since 2012") + event()), {}),
         (doc(title("Season 2026/2027 workshop") + event()), {}), (doc(title("Bread workshop 2025")), {}),
         (doc(title("Bread Fest 2026") + event(name="Bread Fest 2026")), {})]),
    "title.language": (
        [(doc(title("How to find the best garage for your car"), f"<h1>Warsztat w Rzeszowie</h1><p>{PL}</p>"), {}),
         (doc(title("Koszyk rozrostowy z rattanu"), f"<h1>Gärkorb aus Rattan</h1><p>{DE}</p>"),
          {"site_titles": ((("koszyk", "rozrostowy", "z", "rattanu"), "pl", "/koszyk/"),)})],
        [(doc(title("Jak znaleźć warsztat dla auta"), f"<h1>Warsztat</h1><p>{PL}</p>"), {}),
         (doc(title("Voltar Pro"), f"<h1>Akumulator</h1><p>{PL}</p>"), {}),
         (doc(title("The Art of the Deal and the Craft"), f"<h1>The Art of the Deal and the Craft: recenzja</h1><p>{PL}</p>"), {}),
         (doc(title("Koszyk rozrostowy z rattanu"), f"<h1>Koszyk rozrostowy z rattanu</h1><p>{DE}</p>"),
          {"site_titles": ((("koszyk", "rozrostowy", "z", "rattanu"), "pl", "/koszyk/"),)}),
         (doc(title("Berlin Food Week"), f"<h1>Programm</h1><p>{DE}</p>"), {"site_titles": ((("berlin", "food", "week"), "en", "/en/"),)}),
         (doc(title("Garage for your car"), f"<h1>Garage</h1><p>{EN}</p>"), {})]),
    "headings.promo_h1": (
        [(doc(title("Sourdough bread from Hillford"), '<div class="promo"><h1>Free delivery from 50</h1></div><h1>Sourdough bread</h1>'), {}),
         (doc(title("Sourdough bread from Hillford"), "<h1>Welcome everybody</h1><h1>Sourdough bread</h1>"), {})],
        [(doc(title("Sourdough bread from Hillford"), "<h1>Sourdough bread</h1><h1>Welcome everybody</h1>"), {}),
         (doc(title("Sourdough bread"), '<div class="promo"><h1>Sourdough bread</h1></div>'), {}),
         (doc(title("About us"), "<h1>Rodzinny warsztat</h1><h1>Zespół</h1>"), {})]),
}


class ContentChecks(unittest.TestCase):
    def test_every_id_has_cases(self) -> None:
        self.assertEqual(set(CASES), set(cc.IDS))

    def test_defects_fire_and_near_misses_do_not(self) -> None:
        for cid, (bad, good) in CASES.items():
            for i, (html, kw) in enumerate(bad):
                with self.subTest(id=cid, fires=i):
                    self.assertIn(cid, {f["id"] for f in run(html, **kw)})
            for i, (html, kw) in enumerate(good):
                with self.subTest(id=cid, quiet=i):
                    self.assertNotIn(cid, {f["id"] for f in run(html, **kw)})

    def test_shape_of_findings(self) -> None:
        rules = {r["id"] for r in json.loads((pc.Path(cc.__file__).parent.parent / "references/rules.json").read_text(encoding="utf-8"))}
        for cid, (bad, _) in CASES.items():
            for html, kw in bad:
                for f in run(html, **kw):
                    with self.subTest(id=cid):
                        self.assertTrue(f["rules"])
                        self.assertLessEqual(set(f["rules"]), rules)
                        self.assertLessEqual(len(f["evidence"]), 200)

    def test_unreadable_files_are_reported_as_not_measured(self) -> None:
        for html, cid in ((doc(org("https://cdn.test/logo.png")), "schema.logo_small"),
                          (doc(product(image="/img/apron.webp") + '<link rel="stylesheet" href="https://cdn.test/a.css">'), "img.css_background")):
            page = view(html)
            self.assertNotIn(cid, {f["id"] for f in cc.check(page)})
            self.assertIn(cid, page.unmeasured)
        broken = view(doc(org("/logo.png")), {BASE + "logo.png": b"junk"})
        cc.check(broken)
        self.assertIn("schema.logo_small", broken.unmeasured)

    def test_broken_input_does_not_raise(self) -> None:
        run('<h1><p style="background:url(">' + event(start="soon") + js("x") + '<a href="http://[">Anzeige</a><img srcset=", ,">')

    def test_deep_nesting_is_read_in_linear_time(self) -> None:
        start = time.process_time()
        flow = cc._read_flow("<div>" * 30_000 + '<a href="/a">x</a>' * 3_000 + "</div>" * 30_000)
        self.assertLess(time.process_time() - start, 5)
        self.assertEqual(len(flow.linked), 30_000)


if __name__ == "__main__":
    unittest.main()
