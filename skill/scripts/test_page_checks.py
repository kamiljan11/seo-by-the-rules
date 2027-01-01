"""Table-driven tests for page_checks: every id has a page that fires and a near miss that does not."""
from __future__ import annotations

import json
import struct
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import page_checks as pc
import seo_audit

BASE = "https://x.test/"


def doc(head: str = "", body: str = "", lang: str = "en") -> str:
    return f'<!doctype html><html lang="{lang}"><head>{head}</head><body>{body}</body></html>'


def run(html: str, path: str = "/a/", assets: dict | None = None, **kw) -> list[dict]:
    parser = seo_audit.PageParser()
    parser.feed(html)
    assets = assets or {}
    page = pc.Page(path=path, url=BASE + path.lstrip("/"), html=html, parser=parser, base=BASE,
                   today=date(2026, 6, 1), read_asset=assets.get, **kw)
    return pc.check(page)


def png(w: int, h: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", w, h) + b"\x00" * 8


def ico(*sizes: int) -> bytes:
    return b"\x00\x00\x01\x00" + struct.pack("<H", len(sizes)) + b"".join(bytes([s % 256, s % 256]) + b"\x00" * 14 for s in sizes)


JPEG = b"\xff\xd8\xff\xc0\x00\x11\x08" + struct.pack(">HH", 40, 60) + b"\x00" * 12


def title(t: str) -> str:
    return f"<title>{t}</title>"


def meta(name: str, content: str) -> str:
    return f'<meta name="{name}" content="{content}">'


def ld(**data) -> str:
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


def js(code: str) -> str:
    return f"<script>{code}</script>"


def rf(**kw) -> dict:
    return {"url": BASE + "a/", "final_url": BASE + "a/", **kw}


def hidden(**kw) -> dict:
    return {"render_facts": rf(hidden_text=[{"selector": "div.x", "text": "cheap tyres " * 6, "reason": "same-color",
                                             "in_widget": False, "words": 12, **kw}])}


def overlay(**kw) -> dict:
    return {"render_facts": rf(overlays=[{"selector": "#p", "coverage": 0.9, "text": "Subscribe, 10% off", "at": "load",
                                          "looks_like": "promo", **kw}])}


PL = ("To jest warsztat, który działa w Rzeszowie od lat. Możesz do nas przyjechać, jeśli nie wiesz, co się stało "
      "z autem. Sprawdzimy to dla ciebie i powiemy, jak można to naprawić oraz ile to będzie kosztować. ") * 2
EN = ("This is the garage that you can trust with your car. We are open for the whole week and our team is ready to "
      "help you with any problem that you have. Tell us what is wrong and we will check it for you. ") * 2
STUFFED = "".join(f"<p>Cheap tyres Rzeszow offer {i}: buy cheap tyres Rzeszow today with cheap tyres Rzeszow {i}.</p>"
                  for i in range(12))
TOPICS = ("opony zimowe", "klocki hamulcowe", "olej silnikowy", "rozrząd", "zawieszenie", "klimatyzacja", "sprzęgło",
          "akumulator", "tłumik", "geometria", "diagnostyka", "szyby")
VARIED = "".join(f"<p>Temat: {t}. {PL[i * 17:i * 17 + 30]} {t} {i}.</p><button>Dodaj do koszyka</button>"
                 for i, t in enumerate(TOPICS))
ART = ld(**{"@type": "BlogPosting", "headline": "x"})
ART_FULL = ld(**{"@type": "BlogPosting", "author": {"name": "Jan"}, "datePublished": "2026-01-05"})

# id -> (fires: (html, kwargs), near misses: [(html, kwargs), ...])
CASES: dict[str, tuple] = {
    "ux.sideways_scroll": (
        [(doc(), {"render_facts": rf(narrow={"scroll_width": 454, "width": 360, "element": "table.prices"})})],
        [(doc(), {"render_facts": rf(narrow={"scroll_width": 361, "width": 360})}), (doc(), {"render_facts": rf()})]),
    "schema.position": (
        [(doc(ld(**{"@type": "BreadcrumbList", "itemListElement": [{"@type": "ListItem", "position": 0}, {"@type": "ListItem", "position": 1}]})), {}),
         (doc(ld(**{"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "position": "2"}]})), {}),
         (doc("", '<ol itemscope itemtype="https://schema.org/BreadcrumbList"><li itemprop="itemListElement" itemscope itemtype="https://schema.org/ListItem">'
                  '<span itemprop="name">Home</span><meta itemprop="position" content="0"></li></ol>'), {})],
        [(doc(ld(**{"@type": "BreadcrumbList", "itemListElement": [{"@type": "ListItem", "position": 1}, {"@type": "ListItem", "position": 2}]})), {}),
         (doc(ld(**{"@type": "HowTo", "itemListElement": [{"position": 0}]})), {})]),
    "redirect.language": (
        [(doc("", js("var l = (navigator.language || '').slice(0, 2);\nif (l === 'pl') { location.replace('/' + l + '/'); }")), {})],
        [(doc("", js("if (navigator.language === 'pl') { document.getElementById('hint').hidden = false; }")), {}),
         (doc("", js("sel.addEventListener('change', function () { location.href = '/' + sel.value; }); sel.value = navigator.language;")), {}),
         (doc("", js("location.href = '/x/'; log(navigator.language);")), {})]),
    "url.hash_stripped": (
        [(doc("", js("window.addEventListener('load', function () { if (location.hash) { history.replaceState(null, '', location.pathname); } });")), {})],
        [(doc("", js("history.replaceState(null, '', location.pathname + location.hash);")), {}),
         (doc("", js("btn.addEventListener('click', function () { history.replaceState(null, '', location.pathname); });")), {})]),
    "links.onclick": (
        [(doc("", """<span onclick="location.href='/about/'">About</span>"""), {}),
         (doc("", """<button onclick="window.location='/about/'">About</button>"""), {})],
        [(doc("", """<a href="/about/" onclick="location.href='/about/'">About</a>"""), {}),
         (doc("", """<button onclick="toggleMenu()">Menu</button>"""), {}),
         (doc("", """<a href="/about/"><span onclick="location.href='/about/'">About</span></a>"""), {})]),
    "links.comment_unqualified": (
        [(doc("", '<div><h2>Comments</h2><p>Nice. <a href="https://blog.test/x">my blog</a></p></div>'), {}),
         (doc("", '<div id="comments"><p><a href="https://blog.test/x">blog</a></p></div>'), {}),
         (doc("", '<section><h3>3 komentarze</h3><p><a href="https://blog.test/x">blog</a></p></section>'), {}),
         (doc("", '<section class="reviews"><h2>Voices</h2><article class="review"><p>Nice. <a href="https://loan.test/x">loan</a></p></article></section>'), {}),
         (doc("", '<section><h2>Opinie klientów</h2><p>Super. <a href="https://loan.test/x">kredyt</a></p></section>'), {}),
         (doc("", '<div><h3>Kundenbewertungen (12)</h3><ul><li>Gut <a href="https://loan.test/x">Kredit</a></li></ul></div>'), {}),
         (doc("", '<div><h3>Umsagnir</h3><ul><li>Fínt <a href="https://loan.test/x">lán</a></li></ul></div>'), {}),
         (doc("", '<h1>Apron</h1><div itemprop="review"><p><a href="https://loan.test/x">loan</a></p></div>'), {})],
        [(doc("", '<div><h2>Comments</h2><p><a rel="ugc" href="https://blog.test/x">my blog</a></p></div>'), {}),
         (doc("", '<div><h2>Comments</h2><p>Nice <a href="/bread/">bread</a></p></div><footer><a href="https://partner.test/">Partner</a></footer>'), {}),
         (doc("", '<div><h2>How to write comments in code</h2><p><a href="https://docs.test/x">docs</a></p></div>'), {}),
         (doc("", '<section class="reviews"><h2>Reviews</h2><p><a rel="nofollow" href="https://loan.test/x">loan</a></p></section>'), {}),
         (doc("", '<section><h2>Reviews</h2><p>4.9 <a href="https://www.google.com/maps/place/x">See all on Google</a></p></section>'), {}),
         (doc("", '<article class="review"><h1>Oven X tested</h1><p><a href="https://maker.test/x">maker</a></p></article>'), {}),
         (doc("", '<section><h2>How we collect reviews</h2><p><a href="https://law.test/x">law</a></p></section>'), {})]),
    "render.on_click": (
        [(doc("", js('b.addEventListener("click", function () { box.innerHTML = "<ul><li>two-burner stove, a fridge and a 45-litre water tank,</li>'
                     '<li>second battery and a tyre repair kit</li></ul>"; });')), {})],
        [(doc("", js('b.addEventListener("click", function () { box.innerHTML = "Copied"; });')), {}),
         (doc("", js('box.innerHTML = "one two three four five six seven eight nine ten eleven twelve thirteen";')), {})]),
    "page.error_text": (
        [(doc("", "<p>TypeError: Cannot read properties of undefined</p>"), {}),
         (doc("", "<div id='app'></div>"), {"rendered_html": doc("", "<div id='app'>ReferenceError: prices is not defined</div>")}),
         (doc("", "<div id='app'></div>"), {"rendered_html": doc("", "<pre>TypeError: prices is undefined</pre>")})],
        [(doc("", "<pre>TypeError: Cannot read properties of undefined</pre>"), {}),
         (doc("", "<pre>TypeError: x is undefined</pre>"), {"rendered_html": doc("", "<pre>TypeError: x is undefined</pre>")}),
         (doc("", "<p>What does TypeError mean?</p>"), {}),
         (doc("", js("throw 'TypeError: wrong value given'")), {})]),
    "img.lazy_first_view": (
        [(doc(), {"render_facts": rf(images=[{"src": "/hero.jpg", "in_first_viewport": True, "loading": "lazy", "displayedWidth": 400, "displayedHeight": 300}])})],
        [(doc(), {"render_facts": rf(images=[{"src": "/hero.jpg", "in_first_viewport": True, "loading": "eager", "displayedWidth": 400, "displayedHeight": 300}])}),
         (doc(), {"render_facts": rf(images=[{"src": "/a.jpg", "in_first_viewport": False, "loading": "lazy", "displayedWidth": 400, "displayedHeight": 300}])}),
         (doc(), {"render_facts": rf(images=[{"src": "/1.jpg", "in_first_viewport": True, "loading": "eager", "displayedWidth": 400, "displayedHeight": 300},
                                             {"src": "/2.jpg", "in_first_viewport": True, "loading": "lazy", "displayedWidth": 400, "displayedHeight": 300}])}),
         (doc(), {"render_facts": rf(images=[{"src": "/icon.png", "in_first_viewport": True, "loading": "lazy", "displayedWidth": 40, "displayedHeight": 40}])})]),
    "schema.hours_mismatch": (
        [(doc(ld(**{"@type": "AutoRepair", "openingHours": "Mo-Fr 08:00-18:00"}), "<p>Pon-pt 8:00–16:00</p>"), {}),
         (doc(ld(**{"@type": "AutoRepair", "openingHoursSpecification": [{"@type": "OpeningHoursSpecification", "opens": "07:00", "closes": "16:00"}]}), "<p>8:00 do 16:00</p>"), {})],
        [(doc(ld(**{"@type": "AutoRepair", "openingHours": "Mo-Fr 08:00-16:00"}), "<p>Pon-pt 8:00–16:00</p>"), {}),
         (doc(ld(**{"@type": "AutoRepair", "openingHours": "Mo-Fr 08:00-16:00"}), "<p>Zadzwoń</p>"), {})]),
    "title.generic": (
        [(doc(title("Strona główna | Firma")), {}), (doc(title("| Acme")), {}), (doc(title("Untitled")), {})],
        [(doc(title("Mechanik Rzeszów | Auto-Serwis")), {}), (doc(title("Home insurance in Leeds")), {}),
         (doc(title("Home | Dentist in Krakow")), {"site_name": "Acme"})]),
    "title.stuffed": (
        [(doc(title("Mechanik Rzeszów, warsztat Rzeszów, opony Rzeszów")), {})],
        [(doc(title("Kowalski Garage | Kowalski")), {}), (doc(title("Tyres for cars and tyres for vans")), {})]),
    "title.h1_mismatch": (
        [(doc(title("Winter tyre storage"), "<h1>Our summer barbecue party</h1>"), {})],
        [(doc(title("Wymiana opon | Firma"), "<h1>Wymieniamy opony</h1>"), {}),
         (doc(title("Winter tyre storage"), "<h1>Tyre hotel for winter</h1>"), {}),
         (doc(title("Acme software studio"), "<h1>We build things people use</h1>"), {"path": "/"})]),
    "description.duplicate_title": (
        [(doc(title("Winter tyre storage") + meta("description", "Winter tyre storage.")), {})],
        [(doc(title("Winter tyre storage") + meta("description", "Winter tyre storage in Leeds from 40 GBP.")), {})]),
    "description.stuffed": (
        [(doc(meta("description", "tyres, cheap tyres, winter tyres, tyres Leeds, buy tyres")), {}),
         (doc(meta("description", "opony, felgi, olej, hamulce, filtry, akumulatory, wycieraki, łańcuchy, płyny")), {})],
        [(doc(meta("description", "We serve Rzeszów, Łańcut, Tyczyn and Boguchwała. Book a tyre change online.")), {})]),
    "head.invalid_element": (
        [(doc('<div></div><link rel="canonical" href="https://x.test/a/">'), {})],
        [(doc('<noscript><iframe src="g"></iframe></noscript>' + meta("description", "d")), {}),
         (doc(meta("description", "d") + "<div></div>"), {})]),
    "meta.in_body": (
        [(doc("", meta("robots", "noindex")), {})],
        [(doc("", '<meta itemprop="name" content="x"><meta property="og:title" content="t"><svg><title>i</title></svg>'), {})]),
    "meta.conflict": (
        [(doc(meta("robots", "index, follow") + meta("robots", "noindex")), {}),
         (doc(meta("robots", "index")), {"headers": {"x-robots-tag": "noindex"}})],
        [(doc(meta("robots", "index, follow") + meta("googlebot", "max-image-preview:none")), {})]),
    "meta.unavailable_after_past": (
        [(doc(meta("robots", "unavailable_after: 2025-01-01")), {}),
         (doc(meta("googlebot", "unavailable_after: Wed, 01 Jan 2025 10:00:00 GMT")), {})],
        [(doc(meta("robots", "unavailable_after: 2027-01-01")), {})]),
    "viewport.bad": (
        [(doc(meta("viewport", "width=1200")), {}), (doc(meta("viewport", "width=device-width, user-scalable=no")), {})],
        [(doc(meta("viewport", "width=device-width, initial-scale=1, maximum-scale=5")), {})]),
    "redirect.meta_refresh": (
        [(doc('<meta http-equiv="refresh" content="0; url=/new/">'), {})],
        [(doc('<meta http-equiv="refresh" content="300">'), {}),
         (doc("", '<noscript><meta http-equiv="refresh" content="0; url=/nojs/"></noscript>'), {})]),
    "redirect.js": (
        [(doc(js('window.location.replace("/new/");')), {}),
         (doc(), {"render_facts": rf(final_url=BASE + "b/", led_away=True)}),
         (doc('<meta http-equiv="refresh" content="600">'), {"render_facts": rf(final_url=BASE + "b/", led_away=True)}),
         (doc(), {"render_facts": rf(final_url=BASE + "b/", led_away=True, history={"replaced": True, "pushed_on_load": True})})],
        [(doc(js('if (!ok) { location.href = "/login"; }')), {}),
         (doc(js('btn.onclick = () => { location.href = "/x"; };')), {}),
         (doc(), {"render_facts": rf(final_url=BASE + "a/en", history={"replaced": True})})]),
    "canonical.fragment": (
        [(doc('<link rel="canonical" href="https://x.test/a/#top">'), {})],
        [(doc('<link rel="canonical" href="https://x.test/a/">'), {})]),
    "canonical.host_mismatch": (
        [(doc('<link rel="canonical" href="http://x.test/a/">'), {}),
         (doc('<link rel="canonical" href="https://www.x.test/a/">'), {})],
        [(doc('<link rel="canonical" href="https://other.test/a/">'), {})]),
    "url.quality": (
        [(doc(), {"path": "/My_Page/"}), (doc(), {"path": "/product/482913"})],
        [(doc(), {"path": "/blog/2026/zmiana-opon/"}), (doc(), {"path": "/o-%C5%82odzi/page/2"})]),
    "img.generic_alt": (
        [(doc("", '<img src="/a.png" alt="zdjęcie 3">'), {})],
        [(doc("", '<img src="/a.png" alt=""><img src="/b.png" alt="Photo of the workshop">'), {})]),
    "img.stuffed_alt": (
        [(doc("", '<img src="/a.png" alt="tyres cheap tyres winter tyres">'), {})],
        [(doc("", '<img src="/a.png" alt="Mechanic fitting winter tyres on a red car">'), {}),
         (doc("", '<img src="/a.png" alt="Fundusze Europejskie, Unia Europejska, Europejski Fundusz Rozwoju">'), {})]),
    "img.generic_filename": (
        [(doc("", '<img src="/img/IMG_2041.jpg" alt="x">'), {}), (doc("", '<img src="/1.png" alt="x">'), {})],
        [(doc("", '<img src="/img/red-car-lift.jpg" alt="x"><img src="/u/1f9ab3c2.png" alt="y">'), {})]),
    "img.lazy_no_src": (
        [(doc("", '<img data-src="/car.jpg" alt="Car">'), {})],
        [(doc("", '<img src="/car.jpg" loading="lazy" alt="Car">'), {}),
         (doc("", '<img data-src="/car.jpg" alt="Car"><noscript><img src="/car.jpg"></noscript>'), {}),
         (doc("", '<img data-src="/car.jpg" alt="Car">'), {"render_facts": rf(images=[{"src": BASE + "car.jpg"}])})]),
    "img.type_mismatch": (
        [(doc("", '<img src="/car.jpg" alt="Car">'), {"assets": {BASE + "car.jpg": png(10, 10)}})],
        [(doc("", '<img src="/car.jpeg" alt="Car">'), {"assets": {BASE + "car.jpeg": JPEG}})]),
    "img.unsupported_format": (
        [(doc("", '<img src="/car.heic" alt="Car">'), {})],
        [(doc("", '<picture><source srcset="/car.heic"><img src="/car.webp" alt="Car"></picture>'), {})]),
    "links.internal_nofollow": (
        [(doc("", '<a href="/offer/" rel="nofollow">Offer</a>'), {})],
        [(doc("", '<a href="/login" rel="nofollow">Log in</a><a href="https://o.test/" rel="nofollow">o</a>'), {}),
         (doc("", '<a href="/events?month=2027-02" rel="nofollow">Next month</a><a href="/calendar/2026/12/" rel="nofollow">Previous</a>'), {})]),
    "links.affiliate_unqualified": (
        [(doc("", '<a href="https://www.amazon.de/dp/1?tag=me-21">Buy</a>'), {})],
        [(doc("", '<a href="https://www.amazon.de/dp/1?tag=me-21" rel="sponsored">Buy</a>'
                  '<a href="https://o.test/?ref=home&utm_source=x">o</a>'), {})]),
    "links.fragment_routing": (
        [(doc("", '<a href="#/products">Products</a>'), {})],
        [(doc("", '<a href="#pricing">Pricing</a><a href="/a/#faq">FAQ</a>'), {})]),
    "spam.keyword_stuffing": (
        [(doc("", STUFFED), {}),
         (doc("", "<p>" + ", ".join(f"mechanik {c}" for c in "abcdefghij") + "</p>"), {})],
        [(doc("", VARIED), {}), (doc("", f"<p>{EN}</p>"), {})]),
    "spam.hidden_rendered": (
        [(doc(), hidden())],
        [(doc(), hidden(reason="display-none")), (doc(), hidden(in_widget=True)), (doc(), hidden(words=3)),
         (doc(), hidden(reason="opacity-0")), (doc(), hidden(selector="a.skip-link", reason="offscreen"))]),
    "spam.back_button": (
        [(doc(js("history.pushState(null,'',location.href); window.onpopstate = function(){ history.go(1); };")), {}),
         (doc('<script src="/trap.js" defer></script>'), {"assets": {BASE + "trap.js": b"history.pushState(null,'',location.href); addEventListener('popstate', () => { location.href = '/offer/'; });"},
                                                          "render_facts": rf(history={"pushed_on_load": True, "popstate_handler": True})})],
        [(doc(js("history.pushState({}, '', '/p'); addEventListener('popstate', () => render(location.pathname));")), {})]),
    "spam.ua_sniffing": (
        [(doc(js("if (/googlebot/i.test(navigator.userAgent)) { showAll(); }")), {})],
        [(doc(js("if (/iphone|firefox/i.test(navigator.userAgent)) { fix(); }")), {})]),
    "ux.interstitial": (
        [(doc(), overlay()), (doc(), overlay(at="after-scroll", text="Newsletter. Zapisując się, akceptujesz politykę prywatności"))],
        [(doc(), overlay(looks_like="cookie")), (doc(), overlay(coverage=0.3)), (doc(), overlay(at="after-scroll", looks_like="unknown")),
         (doc(), overlay(looks_like="unknown", text="Polityka prywatności"))]),
    "render.content_diff": (
        [(doc(title("Server")), {"render_facts": rf(title="Client")}),
         (doc(), {"render_facts": rf(title="", robots=["noindex"])}),
         (doc('<link rel="canonical" href="https://x.test/a/">'),
          {"render_facts": rf(title="", canonical=[BASE + "b/"])})],
        [(doc(title("Same") + '<link rel="canonical" href="/a/">'),
          {"render_facts": {"url": "http://127.0.0.1:8/a/", "final_url": "http://127.0.0.1:8/a/", "title": "Same",
                            "canonical": ["http://127.0.0.1:8/a/"], "main_text": "hi"}})]),
    "lang.mismatch": (
        [(doc("", f"<p>{PL}</p>", lang="en"), {}),
         (doc('<link rel="alternate" hreflang="de" href="/a/">', f"<p>{PL}</p>", lang="pl"), {})],
        [(doc("", f"<p>{PL}</p>", lang="pl-PL"), {}), (doc("", f"<p>{EN}</p>", lang="en"), {}),
         (doc("", "<p>Kontakt: Jan</p>", lang="en"), {})]),
    "article.no_author": (
        [(doc(ART), {})],
        [(doc(ART_FULL), {}), (doc(ART, "<p>Autor: Jan Nowak</p>"), {}), (doc(), {})]),
    "article.no_date": (
        [(doc(ART), {})],
        [(doc(ART, "<p>12 marca 2026</p>"), {}), (doc(ART, "<p>March 12, 2026</p>"), {})]),
    "date.mismatch": (
        [(doc(ART_FULL, "<p>Opublikowano: 20 marca 2026</p>"), {}),
         (doc(ART_FULL), {"assets": {BASE + "sitemap.xml":
                                     b"<url><loc>https://x.test/a/</loc><lastmod>2025-01-01</lastmod></url>"}}),
         (doc(ART_FULL), {"assets": {BASE + "sitemap.xml": b"<url><loc>https://x.test/a/</loc><lastmod>2026-05-30</lastmod></url>"}}),
         (doc(ld(**{"@type": "Article", "datePublished": "2025-02-11", "dateModified": "2026-02-16"}),
              "<p>Opublikowano: 11 marca 2025 · Aktualizacja: 16 lutego 2026</p>"), {})],
        [(doc(ART_FULL, "<p>Published 5 January 2026</p><p>Sale ends 30.06.2026. (c) 2026</p>"), {})]),
    "date.future": (
        [(doc(ld(**{"@type": "Article", "datePublished": "2027-01-01"})), {})],
        [(doc(ld(**{"@type": "Event", "datePublished": "2027-01-01", "startDate": "2027-02-01"}),
              "<p>Promocja do 31.12.2026</p>"), {})]),
    "video.no_markup": (
        [(doc("", '<iframe src="https://www.youtube.com/embed/x"></iframe>'), {}),
         (doc(ld(**{"@type": "VideoObject"}), "<p>About us</p>"), {})],
        [(doc("", '<video src="/bg.mp4" autoplay muted loop></video>'), {}),
         (doc(ld(**{"@type": "VideoObject"}), '<video src="/a.mp4" controls></video>'), {}),
         (doc(ld(**{"@type": "VideoObject"}), '<button class="film-start"><img src="/a.jpg" alt=""></button>'), {})]),
    "favicon.bad": (
        [(doc('<link rel="icon" href="/f.png">'), {"path": "/"}),
         (doc('<link rel="icon" href="/f.png">'), {"path": "/", "assets": {BASE + "f.png": png(64, 32)}}),
         (doc('<link rel="icon" href="/f.ico">'), {"path": "/", "assets": {BASE + "f.ico": ico(16, 32)}}),
         (doc('<link rel="icon" href="/f.jpg">'), {"path": "/", "assets": {BASE + "f.jpg": JPEG}})],
        [(doc('<link rel="icon" href="/f.ico">'), {"path": "/", "assets": {BASE + "f.ico": ico(16, 256)}}),
         (doc('<link rel="icon" href="/f.svg">'), {"path": "/", "assets": {BASE + "f.svg": b"<svg/>"}}),
         (doc('<link rel="icon" href="https://cdn.test/f.png">'), {"path": "/"})]),
}


class PageChecksTest(unittest.TestCase):
    def test_every_id_has_cases(self):
        self.assertEqual(set(CASES), set(pc.IDS))

    def test_fires_and_near_misses(self):
        for fid, (fires, misses) in CASES.items():
            for expected, cases in ((True, fires), (False, misses)):
                for n, (html, kw) in enumerate(cases):
                    with self.subTest(id=fid, fires=expected, case=n):
                        found = [f for f in run(html, **kw) if f["id"] == fid]
                        self.assertEqual(bool(found), expected, found)

    def test_finding_shape_and_rule_ids(self):
        known = {r["id"] for r in json.loads((Path(__file__).parent.parent / "references/rules.json").read_text())}
        for fid, (fires, _) in CASES.items():
            for html, kw in fires:
                for f in run(html, **kw):
                    with self.subTest(id=fid, got=f["id"]):
                        self.assertEqual(set(f), {"id", "severity", "page", "message", "evidence", "rules"})
                        self.assertIn(f["id"], pc.IDS)
                        self.assertIn(f["severity"], ("high", "medium", "low", "info"))
                        self.assertLessEqual(len(f["evidence"]), 200)
                        self.assertLessEqual(set(f["rules"]), known)

    def test_stuffed_paragraph_needs_repetition(self):
        filler = ["warsztat", "otwarty", "codziennie", "zapraszamy", "klientow", "z", "okolicy"]
        stuffed = ["naprawa", "hamulcow"] * 4 + filler * 3
        natural = ["naprawa", "hamulcow"] * 2 + [f"{chr(97 + i)}opona" for i in range(24)]
        self.assertIsNotNone(pc._stuffed_paragraph(stuffed, set()))
        self.assertIsNone(pc._stuffed_paragraph(natural, set()))
        self.assertIsNone(pc._stuffed_paragraph(["naprawa", "hamulcow"] * 4, set()))

    def test_link_inside_one_review_is_high_near_the_list_medium(self):
        inside = '<section class="reviews"><ul><li>Nice <a href="https://loan.test/x">loan</a></li></ul></section>'
        beside = '<section class="reviews"><p>Nice <a href="https://loan.test/x">loan</a></p></section>'
        for body, severity in ((inside, "high"), (beside, "medium")):
            self.assertEqual([f["severity"] for f in run(doc("", body)) if f["id"] == "links.comment_unqualified"], [severity])

    def test_image_sizes(self):
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x00" * 8 + (47).to_bytes(3, "little") + (95).to_bytes(3, "little")
        for data, size in ((png(3, 4), (3, 4)), (b"GIF89a" + struct.pack("<HH", 5, 6), (5, 6)), (JPEG, (60, 40)),
                           (ico(16, 0), (256, 256)), (webp, (48, 96)), (b"junk", None), (b"\x89PNG\r\n\x1a\n", None)):
            with self.subTest(size=size):
                self.assertEqual(pc.image_size(data), size)

    def test_broken_input_does_not_raise(self):
        run('<html><head><title>x</title><script type="application/ld+json">{bad</script></head>'
            '<body><a href="http://[">x</a><img src="http://["><time datetime="soon">x</time>',
            render_facts={"error": "timeout"})


class HoursEvidence(unittest.TestCase):
    def test_the_nearest_shown_hours_are_quoted(self) -> None:
        html = doc(ld(**{"@type": "AutoRepair", "openingHours": ["Mo-Fr 09:00-18:00", "Sa 08:00-13:00"]}), "<p>Sob. 8:00–13:00, pon-pt 9:00–17:00</p>")
        said = [f["evidence"].split("shown")[1] for f in run(html) if f["id"] == "schema.hours_mismatch"]
        self.assertEqual(len(said), 1)
        self.assertIn("17:00", said[0])


class ShownDate(unittest.TestCase):
    def shown(self, html: str) -> str:
        parser = seo_audit.PageParser()
        parser.feed(html)
        return pc.shown_date(pc.Page("/a/", "https://x.test/a/", html, parser))

    def test_element_text_and_markup_each_count_a_duration_and_no_date_do_not(self) -> None:
        self.assertIn("<time>", self.shown(doc(body='<time datetime="2026-12-01">1 Dec</time>')))
        self.assertIn("text", self.shown(doc(body="<p>Opublikowano: 12 marca 2026</p>")))
        self.assertIn("markup", self.shown(doc(head=ld(**{"@type": "BlogPosting", "datePublished": "2026-03-12"}))))
        self.assertEqual(self.shown(doc(body='<time datetime="PT45M">45 min</time><p>since 1998</p>')), "")


class SharedHelpers(unittest.TestCase):
    def test_one_fold_and_one_table_of_months(self):
        import schema_check
        self.assertIs(pc.fold, schema_check.fold)
        self.assertEqual(pc.fold("Łódź Þór Straße"), schema_check._fold("Łódź Þór Straße"))
        tables = [n for m in (pc, schema_check) for n, v in vars(m).items() if isinstance(v, dict) and {"january", "stycznia"} <= {schema_check.fold(str(k)) for k in v}]
        self.assertEqual(tables, ["MONTHS"])


class MalformedAddresses(unittest.TestCase):
    def test_no_address_stops_the_page(self):
        for bad in ("http://x.test:abc/", "http://[x.test/"):
            html = doc(title("Boats") + f'<link rel="canonical" href="{bad}"><script src="{bad}a.js"></script><!-- see {bad} -->', f'<a href="{bad}">Boats</a><img src="{bad}a.png" alt="a"><video src="{bad}v.mp4"></video>')
            self.assertIsInstance(run(html), list)


if __name__ == "__main__":
    unittest.main()
