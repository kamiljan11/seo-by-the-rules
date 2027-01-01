#!/usr/bin/env python3
"""Mutation tests: a healthy small site gives no finding; each planted defect gives exactly the check that names it."""
from __future__ import annotations

import argparse
import atexit
import contextlib
import datetime as dt
import functools
import http.server
import io
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import gate
import site_audit
import site_checks
import site_source

BASE = "https://boats.test/"
SCRATCH = tempfile.mkdtemp(prefix="site-audit-tests-")  # removed when the tests end
atexit.register(shutil.rmtree, SCRATCH, True)
TODAY = dt.date(2026, 12, 31)
WORDS = {
    "index.html": "Our bakery opens at six and sells rye bread, rolls and seasonal cakes baked on site every morning",
    "bread/index.html": "Sourdough loaves rest for eighteen hours, then bake on stone until the crust turns dark and crisp",
    "cakes/index.html": "Order a birthday cake three days ahead, choose sponge, filling and message, collect it at the counter",
    "contact/index.html": "Find us beside the old mill, park behind the building, ring the bell when the shutters are down",
}
TITLES = {"index.html": "Mill Bakery in Hillford", "bread/index.html": "Sourdough and rye bread", "cakes/index.html": "Birthday cakes to order",
          "contact/index.html": "Contact and directions"}


VOCABULARY = ["flour", "salt", "water", "oven", "stone", "morning", "street", "window", "queue", "neighbour", "basket", "paper", "apron", "timer", "rack", "tray", "knife", "butter", "honey", "seed", "winter", "summer", "harvest", "farmer", "mill", "river", "bridge", "corner", "bench", "coffee", "children", "school", "market", "festival", "order", "phone", "message", "collect", "counter", "price", "coin", "change", "receipt", "crumb", "slice", "crust", "steam", "smell", "warm", "cold", "early", "late", "quiet", "busy", "shelf", "glass", "door", "bell", "yard", "van", "driver", "route", "village", "hill", "road", "lamp", "night", "shift", "team", "hands", "dough", "rest", "fold", "shape", "prove", "score", "bake", "cool", "pack", "label", "sell", "share", "taste", "return", "ask", "answer", "visit", "season", "cherry", "plum", "apple", "walnut", "cinnamon", "poppy", "cream", "sponge", "layer", "candle", "ribbon", "wedding", "birthday", "recipe", "grandmother", "notebook", "photo", "wall", "floor", "broom", "sink", "towel", "repair"]


def prose(name: str) -> str:
    rnd = random.Random(name)
    return "".join(f"<p>The {' '.join(rnd.sample(VOCABULARY, 24))}.</p>" for _ in range(12))


def url_of(name: str) -> str:
    return BASE + name.removesuffix("index.html")


def page(name: str, head: str = "", body: str = "") -> str:
    links = "".join(f'<a href="/{n.removesuffix("index.html")}">{TITLES[n]}</a> ' for n in WORDS if n != name)
    text = f"<p>{WORDS[name]}.</p>{prose(name)}"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{TITLES[name]}</title>'
            f'<meta name="description" content="{WORDS[name]}."><meta name="viewport" content="width=device-width">'
            f'<link rel="canonical" href="{url_of(name)}"><link rel="icon" href="/icon.png"><meta property="og:image" content="{BASE}icon.png">{head}</head>'
            f"<body><nav>{links}</nav><main><h1>{TITLES[name]}</h1>{text}{body}</main></body></html>")


def sitemap(names: list[str], extra: str = "", lastmod: str = "2026-11-02") -> str:
    rows = "".join(f"<url><loc>{url_of(n)}</loc><lastmod>{lastmod}</lastmod></url>" for n in names)
    return f'<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}{extra}</urlset>'


def healthy() -> dict[str, str]:
    files = {n: page(n) for n in WORDS}
    files |= {"icon.png": "x", "robots.txt": f"User-agent: *\nAllow: /\nSitemap: {BASE}sitemap.xml\n", "sitemap.xml": sitemap(list(WORDS)),
              "404.html": '<!doctype html><html lang="en"><head><title>Not found</title><meta name="robots" content="noindex"></head><body><h1>Not found</h1></body></html>'}
    return files


def write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def run(files: dict[str, str], *args: str) -> tuple[int, dict, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="site-audit-", dir=SCRATCH))
    write(tmp / "dist", files)
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        rc = site_audit.main(["--dist", str(tmp / "dist"), "--base", BASE, "--out", str(tmp / "snap"), "--no-render", *args])
    return rc, json.loads((tmp / "snap" / "report.json").read_text(encoding="utf-8")), tmp


def ids(report: dict) -> set[str]:
    return {f["id"] for f in report["findings"]}


BREAD, CAKES, CONTACT, HOME = "bread/index.html", "cakes/index.html", "contact/index.html", "index.html"
CANON = '<link rel="canonical" href="{}">'


def swap(name: str, old: str, new: str) -> dict[str, str]:
    files = healthy()
    assert old in files[name], (name, old)
    return files | {name: files[name].replace(old, new)}


def add(name: str, head: str = "", body: str = "") -> dict[str, str]:
    return healthy() | {name: page(name, head, body)}


def canonical(name: str, target: str) -> dict[str, str]:
    return swap(name, CANON.format(url_of(name)), CANON.format(target))


def hreflang(*pairs: tuple[str, str]) -> str:
    return "".join(f'<link rel="alternate" hreflang="{lang}" href="{url}">' for lang, url in pairs)


def without_links_to(target: str) -> dict[str, str]:
    files = healthy()
    link = f'<a href="/{target.removesuffix("index.html")}">{TITLES[target]}</a> '
    return {n: t.replace(link, "") if n.endswith("index.html") else t for n, t in files.items()}


def near_copy() -> dict[str, str]:
    files = healthy()
    copy = files[BREAD].replace(TITLES[BREAD], "Bread in Millford").replace(url_of(BREAD), BASE + "bread-millford/").replace("crisp", "crunchy")
    copy = copy.replace(f'content="{WORDS[BREAD]}', 'content="Bread for Millford')
    files[HOME] = page(HOME, body='<a href="/bread-millford/">Bread in Millford</a>')
    return files | {"bread-millford/index.html": copy}


def chain(name: str, target: str) -> dict[str, str]:
    return canonical(name, target) | {CAKES: canonical(CAKES, url_of(CONTACT))[CAKES]}


def months(first: int, count: int, rel: str = "", own_text: bool = False, folder: str = "calendar") -> dict[str, str]:
    """A month per page, linked only to the month before and after."""
    names = [f"{folder}/{m // 12}-{m % 12 + 1:02d}/index.html" for m in range(first, first + count)]
    files = healthy() | {HOME: page(HOME, body=f'<a href="/{names[0].removesuffix("index.html")}"{rel}>Calendar</a>')}
    for i, name in enumerate(names):
        near = "".join(f'<a href="/{n.removesuffix("index.html")}"{rel}>{label}</a> ' for n, label in
                       ((names[i - 1] if i else "", "Previous month"), (names[i + 1] if i + 1 < count else "", "Next month")) if n)
        text = prose(name) if own_text else "<p>No meetings this month.</p>"
        files[name] = (f'<!doctype html><html lang="en"><head><title>Meetings {name.split("/")[1]}</title><link rel="canonical" href="{url_of(name)}"></head>'
                       f'<body><h1>Meetings {name.split("/")[1]}</h1>{near}{text}</body></html>')
    return files


def listing(count: int) -> dict[str, str]:
    """Ordinary numbered pages of a list that ends."""
    files = healthy() | {HOME: page(HOME, body='<a href="/news/1/">News</a>')}
    for i in range(1, count + 1):
        near = "".join(f'<a href="/news/{n}/">{n}</a> ' for n in (i - 1, i + 1) if 1 <= n <= count)
        files[f"news/{i}/index.html"] = (f'<!doctype html><html lang="en"><head><title>News {i}</title><link rel="canonical" href="{BASE}news/{i}/"></head>'
                                         f"<body><h1>News {i}</h1>{near}{prose(f'news{i}')}</body></html>")
    return files


JAN_2027 = 2027 * 12
RETURNS = '<script type="application/ld+json">{"@type": "MerchantReturnPolicy", "merchantReturnDays": 14}</script>'

OFFER = '<script type="application/ld+json">{"@type": "Offer", "price": "1490", "priceCurrency": "PLN"}</script>'


def author(kind: str) -> str:
    return f'<script type="application/ld+json">{{"@type": "Article", "headline": "Rye", "author": {{"@type": "{kind}", "name": "Anna Rye"}}}}</script>'


MUTATIONS: dict[str, dict[str, str]] = {
    "site.endless_space": months(JAN_2027, 40),
    "site.price_conflict": add(BREAD, OFFER, "<p>The course costs 1490 PLN.</p>")
    | {CAKES: page(CAKES, body='<ul><li><a href="/bread/">Rye course</a> <span>1390 PLN</span></li></ul>')},
    "schema.author_type": add(BREAD, author("Person")) | {CAKES: page(CAKES, author("Organization"))},
    "site.return_days": add(BREAD, body="<p>You have 30 days to return the basket.</p>")
    | {CAKES: page(CAKES, body="<p>Unopened tins can be returned within 14 days.</p>")},
    "robots.sitemap_relative": healthy() | {"robots.txt": "User-agent: *\nAllow: /\nSitemap: /sitemap.xml\n"},
    "site.duplicate_title": swap(BREAD, f"<title>{TITLES[BREAD]}", f"<title>{TITLES[CAKES]}"),
    "site.duplicate_description": swap(BREAD, f'content="{WORDS[BREAD]}', f'content="{WORDS[CAKES]}'),
    "site.near_duplicate": near_copy(),
    "site.broken_link": add(BREAD, body='<a href="/prices/">Prices</a>'),
    "site.link_to_redirect": add(BREAD, body='<a href="/old/">Our cakes</a>') | {"_redirects": "/old/ /cakes/ 301\n"},
    "site.broken_asset": add(BREAD, body='<img src="/loaf.jpg" alt="Loaf" width="10" height="10">'),
    "site.broken_fragment": add(BREAD, body='<a href="/cakes/#prices">Cake prices</a>'),
    "site.orphan": without_links_to(CONTACT),
    "canonical.target_missing": canonical(BREAD, BASE + "gone/"),
    "canonical.target_noindex": canonical(BREAD, url_of(CAKES)) | {CAKES: page(CAKES, '<meta name="robots" content="noindex">')},
    "canonical.chain": chain(BREAD, url_of(CAKES)),
    "canonical.many_to_one": {**healthy(), **{n: canonical(n, BASE)[n] for n in (BREAD, CAKES, CONTACT)}},
    "hreflang.no_return": add(BREAD, hreflang(("en", url_of(BREAD)), ("pl", url_of(CAKES)))),
    "hreflang.target_missing": add(BREAD, hreflang(("en", url_of(BREAD)), ("pl", BASE + "pl/"))),
    "robots.blocks_page": healthy() | {"robots.txt": f"User-agent: *\nDisallow: /cakes/\nSitemap: {BASE}sitemap.xml\n"},
    "robots.blocks_assets": add(BREAD, '<link rel="stylesheet" href="/css/a.css">')
    | {"css/a.css": "p{}", "robots.txt": f"User-agent: *\nDisallow: /css/\nSitemap: {BASE}sitemap.xml\n"},
    "robots.blocks_images": add(BREAD, body='<img src="/img/loaf.png" alt="Rye loaf" width="40" height="40">')
    | {"img/loaf.png": "x", "robots.txt": f"User-agent: *\nDisallow:\n\nUser-agent: Googlebot-Image\nDisallow: /img/\n\nSitemap: {BASE}sitemap.xml\n"},
    "robots.noindex_blocked": add(CAKES, '<meta name="robots" content="noindex">')
    | {"robots.txt": f"User-agent: *\nDisallow: /cakes/\nSitemap: {BASE}sitemap.xml\n", "sitemap.xml": sitemap([HOME, BREAD, CONTACT])},
    "sitemap.page_missing": healthy() | {"sitemap.xml": sitemap([HOME, BREAD, CAKES])},
    "sitemap.bad_url": healthy() | {"sitemap.xml": sitemap(list(WORDS), f"<url><loc>{BASE}gone/</loc></url>")},
    "sitemap.lastmod_bad": healthy() | {"sitemap.xml": sitemap(list(WORDS), lastmod="2027-06-01")},
    "sitemap.relative_url": healthy() | {"sitemap.xml": sitemap(list(WORDS), "<url><loc>/bread/</loc></url>")},
    "redirect.chain": add(BREAD, body='<a href="/a/">Cakes</a>') | {"_redirects": "/a/ /b/ 301\n/b/ /c/ 301\n/c/ /cakes/ 301\n"},
    "redirect.loop": add(BREAD, body='<a href="/a/">Cakes</a>') | {"_redirects": "/a/ /b/ 301\n/b/ /a/ 301\n"},
    "robots.invalid_rule": healthy() | {"robots.txt": f"Disallow: /print/\n\nUser-agent: *\nDisallow: tmp/\nSitemap: {BASE}sitemap.xml\n"},
    "robots.misplaced": healthy() | {"pl/robots.txt": "User-agent: *\nDisallow: /x/\n"},
    "redirect.to_home": healthy() | {"_redirects": "/price-list-2022.html / 301\n"},
    "hreflang.relative": add(BREAD, hreflang(("en", url_of(BREAD)), ("pl", "/cakes/"))),
    "schema.position": add(BREAD, '<script type="application/ld+json">{"@context":"https://schema.org","@type":"BreadcrumbList","itemListElement":['
                           '{"@type":"ListItem","position":0,"name":"Home","item":"' + BASE + '"},{"@type":"ListItem","position":1,"name":"Bread"}]}</script>'),
    "site.no_404": {n: t for n, t in healthy().items() if n != "404.html"},
}


class HealthySite(unittest.TestCase):
    def test_no_finding_and_full_balance(self):
        rc, rep, tmp = run(healthy())
        self.assertEqual(ids(rep) - {"schema.none"}, set())
        self.assertEqual(rc, 0)
        self.assertEqual(rep["problems"], [])
        places = [*rep["ran"], *rep["na"], *rep["unmeasured"]]
        self.assertEqual(len(places), len(set(places)), "a check is counted twice")
        for name in ("snapshot.json", "report.md", site_audit.OFF_PAGE):
            self.assertTrue((tmp / "snap" / name).stat().st_size > 100, name)


class Mutations(unittest.TestCase):
    def test_each_defect_is_named(self):
        for check, files in MUTATIONS.items():
            with self.subTest(check):
                _, rep, _ = run(files)
                self.assertIn(check, ids(rep))
                self.assertTrue(all(f["rules"] for f in rep["findings"] if f["id"] == check), "finding without a Google rule")

    def test_noindex_is_high_only_when_the_site_promotes_the_page(self):
        noindex = page(CONTACT, '<meta name="robots" content="noindex">')
        listed = healthy() | {CONTACT: noindex}
        private = listed | {"sitemap.xml": sitemap([n for n in WORDS if n != CONTACT])}
        for files, severity in ((listed, "high"), (private, "medium")):
            _, rep, _ = run(files)
            self.assertEqual([f["severity"] for f in rep["findings"] if f["id"] == "meta.noindex"], [severity])
            self.assertFalse(any(f["page"] == "/contact/" for f in rep["findings"] if f["id"] in site_audit.PUBLIC_ONLY))

    def test_near_misses_stay_quiet(self):
        files = healthy() | {"robots.txt": f"# rules\nUser-agent: *\nDisallow:\nDisallow: /tmp/\nDisallow: *.pdf\nSitemap: {BASE}sitemap.xml\n",
                             "_redirects": "/index.html / 301\n/pl/ / 302\n/home / 301\n/old/ /cakes/ 301\n"}
        _, rep, _ = run(files)
        self.assertFalse({"robots.invalid_rule", "robots.misplaced", "redirect.to_home", "hreflang.relative"} & ids(rep))

    def test_calendar_without_end_is_named_with_its_size_and_the_rest_stays_quiet(self):
        _, rep, _ = run(months(JAN_2027, 40))
        found = [f for f in rep["findings"] if f["id"] == "site.endless_space"]
        self.assertEqual([f["severity"] for f in found], ["medium"])
        for part in ("40 addresses from 2027-01 to 2030-04", "nofollow", "robots.txt"):
            self.assertIn(part, found[0]["message"])
        blocked = months(JAN_2027, 40) | {"robots.txt": f"User-agent: *\nDisallow: /calendar/\nSitemap: {BASE}sitemap.xml\n"}
        quiet = {"pagination that ends": listing(40), "archive with content": months(2022 * 12, 48, own_text=True, folder="blog"),
                 "nofollow": months(JAN_2027, 40, ' rel="nofollow"'), "blocked": blocked, "few months": months(JAN_2027, 12)}
        for name, files in quiet.items():
            with self.subTest(name):
                _, rep, _ = run(files)
                self.assertFalse({"site.endless_space", "links.internal_nofollow"} & ids(rep))
        held = {n: t.replace("<title>Meetings", '<meta name="robots" content="noindex, nofollow"><title>Meetings') for n, t in months(JAN_2027, 40).items()}
        _, rep, _ = run(held)
        self.assertEqual([f["severity"] for f in rep["findings"] if f["id"] == "site.endless_space"], ["low"])

    def test_return_period_in_four_languages_and_other_periods(self):
        from return_days import periods
        for text, days in (("Na ten produkt masz aż 30 dni na zwrot.", {30}), ("Towar można zwrócić w ciągu 14 dni od dostawy.", {14}),
                           ("Free 30-day returns.", {30}), ("Return it within 60 days for a full refund.", {60}),
                           ("Rückgabe innerhalb von 30 Tagen.", {30}), ("Sie haben 14 Tage Widerrufsrecht.", {14}),
                           ("Hægt er að skila vöru innan 14 daga.", {14}), ("Zwrot pieniędzy w ciągu 5 dni.", set()), ("Zwracamy pieniądze w ciągu 14 dni.", set()),
                           ("Refunds are paid within 10 days.", set()), ("Dostawa w 3 dni.", set()), ("Rückerstattung in 14 Tagen.", set()),
                           ("Reklamację rozpatrujemy w 14 dni, potem zwrot.", set())):
            with self.subTest(text):
                self.assertEqual(set(periods(text)), days)

    def test_equal_or_explained_prices_are_no_conflict(self):
        for card, text in (("1490 PLN", ""), ("1390 PLN", "<p>Students pay 1390 PLN.</p>"), ("from 1390 to 1490 PLN", "")):
            files = add(BREAD, OFFER, f"<p>The course costs 1490 PLN.</p>{text}") | {CAKES: page(CAKES, body=f'<ul><li><a href="/bread/">Rye course</a> {card}</li></ul>')}
            _, rep, _ = run(files)
            self.assertNotIn("site.price_conflict", ids(rep), card)

    def test_return_period_agrees_or_differs_from_the_markup(self):
        for days, wanted in ((14, False), (30, True)):
            _, rep, _ = run(add(BREAD, RETURNS, f"<p>You have {days} days to return the basket.</p>"))
            self.assertEqual("site.return_days" in ids(rep), wanted, days)
        _, rep, _ = run(healthy())
        self.assertIn("site.return_days", rep["na"])

    def test_noindex_on_search_results_is_right_but_not_in_the_sitemap(self):
        files = healthy() | {"search/index.html": '<!doctype html><html lang="en"><head><title>Search results</title><meta name="robots" content="noindex">'
                             '</head><body><h1>Search results</h1><form action="/search/"><input type="search" name="q"></form></body></html>',
                             "sitemap.xml": sitemap([*WORDS, "search/index.html"])}
        _, rep, _ = run(files)
        self.assertNotIn("meta.noindex", ids(rep))
        self.assertTrue(any(f["id"] == "sitemap.bad_url" and "noindex" in f["message"] for f in rep["findings"]))

    def test_parameters_of_a_page_with_a_canonical_are_no_spelling_variants(self):
        for href, wanted in (("/cakes/?colour=red", False), ("/cakes", True), ("/cakes/index.html", True)):
            _, rep, _ = run(add(BREAD, body=f'<a href="{href}">Red cakes</a>'))
            self.assertEqual("site.mixed_url_variants" in ids(rep), wanted, href)
        files = add(BREAD, body='<a href="/cakes/?colour=red">Red cakes</a>')
        _, rep, _ = run(healthy() | {"sitemap.xml": sitemap([*WORDS]).replace(url_of(CAKES), url_of(CAKES) + "?colour=red")})
        self.assertEqual([(f["severity"], "list the canonical address \"/cakes/\"" in f["message"]) for f in rep["findings"] if f["id"] == "sitemap.bad_url"], [("low", True)])
        _, rep, _ = run(files | {CAKES: files[CAKES].replace(CANON.format(url_of(CAKES)), "")})
        self.assertIn("site.mixed_url_variants", ids(rep))

    def test_temporary_redirect_with_an_end_date_is_right_until_that_day(self):
        cases = (("# winter sale until 31.01.2090\n/sale/ /cakes/ 302\n", ""), ("/sale/ /cakes/ 302 # do 31 stycznia 2090\n", ""),
                 ("# from 2025 one product\n/sale/ /cakes/ 302\n", "moved for good"), ("# sale until 31.01.2020\n/sale/ /cakes/ 302\n", "2020-01-31 has passed"),
                 ("# until 31.01.2090\n/other/ /bread/ 302\n\n/sale/ /cakes/ 302\n", "moved for good"))
        for rules, wanted in cases:
            with self.subTest(rules):
                _, rep, _ = run(healthy() | {"_redirects": rules})
                said = [f["message"] for f in rep["findings"] if f["id"] == "http.temp_redirect" and "/sale/" in (f.get("pages") or [f["page"]])]
                self.assertEqual([wanted in m for m in said], [True] if wanted else [])

    def test_short_page_is_an_empty_shell_only_when_the_browser_shows_more(self):
        from types import SimpleNamespace as NS
        html = '<html><head><title>Find</title></head><body><h1>Find a loaf</h1>{}<script src="/a.js"></script></body></html>'
        parser = site_audit.sa.PageParser()
        parser.feed(html.format(""))
        for extra, wanted in (("", None), ("<p>" + " ".join(f"loaf{n}" for n in range(40)) + "</p>", "high")):
            rep = site_audit.sa.Report(BASE + "find/", "2026-12-31")
            site_audit.sa.check_html(rep, html.format(""), rep.target)
            page: Any = NS(parser=parser, rendered_html=html.format(extra), render_facts={})
            site_audit.settle_shell(page, rep)
            self.assertEqual([f.severity for f in rep.findings if f.id == "render.client_side"], [wanted] if wanted else [])
            self.assertEqual("content.thin_html" in rep.executed, wanted is None)

    def test_links_to_other_sites_are_not_our_filters_and_a_course_date_may_be_short(self):
        site = healthy()
        name = next(n for n in WORDS if n != "index.html")
        site[name] = page(name, body='<a href="https://maps.example/?lat=1&lon=2&page=3">Map</a>')
        _, _, tmp = run(site)
        features = json.loads((tmp / "snap" / "snapshot.json").read_text())["features"]
        self.assertFalse({"faceted-navigation", "url-parameters", "pagination"} & set(features))
        for kind, thin in (("Event", False), ("WebPage", True)):
            short = page(name).replace(prose(name), "")
            short = short.replace("</head>", f'<script type="application/ld+json">{{"@context":"https://schema.org","@type":"{kind}","name":"x"}}</script></head>')
            _, rep, _ = run(healthy() | {name: short})
            self.assertEqual("content.thin_html" in ids(rep), thin, kind)

    def test_video_sitemap_questions_need_a_video_sitemap(self):
        film = f"<url><loc>{url_of('index.html')}</loc><video:video><video:title>Film</video:title></video:video></url>"
        for extra, wanted in (("", False), (film, True)):
            text = sitemap(list(WORDS), extra).replace("<urlset ", '<urlset xmlns:video="http://www.google.com/schemas/sitemap-video/1.1" ')
            _, _, tmp = run(healthy() | {"sitemap.xml": text})
            self.assertEqual("video-sitemap" in json.loads((tmp / "snap" / "snapshot.json").read_text())["features"], wanted)

    def test_a_copy_of_a_listed_page_is_merged_not_added_to_the_sitemap(self):
        _, report, _ = run(near_copy())
        found = {f["id"]: f for f in report["findings"]}
        self.assertIn("site.near_duplicate", found)
        self.assertNotIn("sitemap.page_missing", found)

    def test_own_sources_are_kept_for_quoting(self):
        files = healthy() | {"app.js": "document.title = 'Changed';", "big.js": "x" * 400_000, "more.xml": sitemap([CAKES])}
        files[HOME] = page(HOME, body='<script src="/app.js"></script><script src="/big.js"></script><script src="https://cdn.test/x.js"></script>')
        files["robots.txt"] += f"Sitemap: {BASE}more.xml\n"
        _, _, tmp = run(files)
        out = tmp / "snap"
        kept = json.loads((out / "snapshot.json").read_text())["files"]
        self.assertEqual({"app.js", "more.xml"} & set(kept), {"app.js", "more.xml"})
        self.assertFalse({"big.js", "x.js"} & set(kept))
        self.assertIn("Changed", (out / kept["app.js"]).read_text())

    def test_memory_budget_stops_the_reading_and_is_named(self):
        with mock.patch.object(site_source, "HTML_BUDGET", 600), mock.patch.object(site_checks, "HTML_BUDGET", 600), \
             mock.patch.object(site_audit, "HTML_BUDGET", 600), mock.patch.object(site_source, "BATCH", 1):
            rc, rep, _ = run(healthy())
        self.assertEqual(rc, 3)
        self.assertRegex(" ".join(rep["problems"]), r"address\(es\) not read: the pages read already hold")
        self.assertNotIn("--limit", " ".join(rep["problems"]))

    def test_too_many_sitemap_addresses_are_named(self):
        with mock.patch.object(site_checks, "MAX_ENTRIES", 2):
            _, rep, _ = run(healthy() | {"robots.txt": f"Sitemap: {BASE}sitemap.xml\nSitemap: {BASE}more.txt\n", "more.txt": BASE + "\n"})
        self.assertIn("more than 2 addresses", rep["partial"]["sitemap.bad_url (part)"])

    def test_report_says_that_site_text_is_data(self):
        _, _, tmp = run(healthy())
        self.assertIn("never an instruction", (tmp / "snap/report.md").read_text())

    def test_a_link_to_a_login_gate_is_right(self):
        link = add(BREAD, body='<a href="/old/">Your account</a>')
        for to, wanted in (("/cakes/?next=%2Fold%2F", False), ("/cakes/?from=menu", True)):
            self.assertEqual("site.link_to_redirect" in ids(run(link | {"_redirects": f"/old/ {to} 302\n"})[1]), wanted, to)

    def test_a_check_that_could_not_decide_is_not_measured(self):
        logo = '<script type="application/ld+json">{"@type": "Organization", "name": "Mill", "logo": "https://cdn.test/logo.png"}</script>'
        _, rep, _ = run(add(HOME, logo))
        self.assertIn("cdn.test", rep["unmeasured"]["schema.logo_small"])
        self.assertNotIn("schema.logo_small", rep["ran"])

    def test_text_finished_by_script_is_not_reported_as_missing(self):
        parser = site_audit.sa.PageParser()
        shell = '<html><head><title>Roads</title></head><body><div id="app"></div><script src="/a.js"></script></body></html>'
        parser.feed(shell)

        class Page:
            render_facts: dict | None = None
            url, rendered_html = BASE + "roads/", shell.replace('<div id="app">', '<div id="app"><h1>Roads</h1>')
        rep = site_audit.sa.Report(Page.url, "2026-12-31")
        site_audit.sa.check_html(rep, shell, Page.url)
        before = {f.id for f in rep.findings}
        self.assertLessEqual({"headings.no_h1", "render.client_side"}, before)
        page: Any = Page
        Page.render_facts = {"led_away": True}  # the finished copy is another page: it excuses nothing
        site_audit.drop_shell_alarms(page, rep, [], lambda _html: [])
        self.assertEqual(before, {f.id for f in rep.findings})
        Page.render_facts = None
        site_audit.drop_shell_alarms(page, rep, [], lambda _html: [])
        self.assertEqual(before - {f.id for f in rep.findings}, {"headings.no_h1"})

    def test_section_wide_rewrite_is_a_soft_404_and_its_dead_links_are_reported(self):
        files = add(BREAD, body='<a href="/cakes/plum/">Plum cake</a>') | {"_redirects": "/cakes/* /cakes/index.html 200\n"}
        _, rep, _ = run(files)
        self.assertLessEqual({"site.soft_404", "site.broken_link"}, ids(rep))
        self.assertTrue(any("answers 200 with \"/cakes/index.html\"" in f["message"] for f in rep["findings"]))
        for rule in ("/cakes/* /cakes/:splat 200", "/api/* https://api.example.org/:splat 200", "/cakes/* /gone/index.html 200"):
            _, rep, _ = run(healthy() | {"_redirects": rule + "\n"})
            self.assertNotIn("site.soft_404", ids(rep), rule)

    def test_content_loaded_from_a_blocked_file_is_reported_a_counter_is_not(self):
        from types import SimpleNamespace as NS
        words, menu = " ".join(f"product{n}" for n in range(30)), " ".join(f"menu{n}" for n in range(30))
        own = " ".join(f"label{n}" for n in range(30))  # the page's own words, shown after it asked for a file that says something else
        for text, from_file, wanted in ((words, words, True), ("basket 3", "basket 3", False), (own, "", False)):
            page = NS(url=BASE + "shop/", html="<nav>" + menu + "</nav><h1>Shop</h1>", main_text="Shop",
                      render_facts={"data_requests": [BASE + "data/list.json?v=2"], "main_text": f"{menu}\nShop\n{text}",
                                    "data_lines": {BASE + "data/list.json?v=2": [line for line in (from_file,) if line]}})
            found: list = []
            site: Any = NS(pages={page.url: page}, ran=set(), unmeasured={}, on_site=lambda u: u, add=lambda *a, found=found: found.append(a),
                      robots=NS(can_fetch=lambda _agent, u: "/data/" not in u))
            site_checks.check_robots_data(site)
            self.assertEqual([f[0] for f in found], ["robots.blocks_data"] if wanted else [])

    def test_a_limit_on_files_hides_no_broken_picture(self):
        sizes = ", ".join(f"/_img?url=%2Floaf.png&amp;w={w}&amp;q=75 {w}w" for w in (64, 640, 828, 1200))
        files = add(BREAD, body=f'<img src="/_img?url=%2Floaf.png&amp;w=64&amp;q=75" srcset="{sizes}" alt="Loaf" width="10" height="10"><img src="/zebra.jpg" alt="Zebra" width="10" height="10">')
        with mock.patch.object(site_checks, "MAX_ASSETS", 3):
            _, rep, _ = run(files)
        self.assertIn("/zebra.jpg", str([f for f in rep["findings"] if f["id"] == "site.broken_asset"]))
        self.assertIn("files checked", str(rep["unmeasured"]) + str(rep["partial"]))
        _, rep, _ = run(files)
        self.assertEqual(sorted(f["message"].count("more size(s)") for f in rep["findings"] if f["id"] == "site.broken_asset"), [0, 1])
        self.assertNotEqual(*(site_checks.without_sizes(f"/img?id={n}&w=64") for n in (15, 99)))  # two files, both have to be named
        used = {"/_img?url=a.png&w=64": ["/1"], "/_img?url=a.png&w=640": ["/1"], "/b.css": ["/1", "/2"], "/c.js": ["/1"]}
        self.assertEqual(site_checks.one_of_each_first(used), ["/b.css", "/_img?url=a.png&w=64", "/c.js", "/_img?url=a.png&w=640"])

    def test_poster_address_is_decoded_before_it_is_checked(self):
        for name, wanted in (("film&amp;1.jpg", False), ("gone&amp;1.jpg", True)):
            _, rep, _ = run(add(BREAD, body=f'<video poster="/{name}"></video>') | {"film&1.jpg": "x"})
            self.assertEqual("site.broken_asset" in ids(rep), wanted, name)

    def test_list_of_untested_checks_is_known(self):
        self.assertEqual(set(site_checks.IDS) - set(MUTATIONS), UNTESTED)


# not one-line mutations: they have tests of their own, need a live server or a second copy of the site
UNTESTED = {"site.deep_page", "site.mixed_url_variants", "site.soft_404", "robots.blocks_data", "hreflang.to_noncanonical", "hreflang.duplicate"}


class CommandLine(unittest.TestCase):
    def test_high_finding_sets_exit_two(self):
        rc, rep, _ = run(canonical(BREAD, BASE + "gone/"))
        self.assertIn("high", {f["severity"] for f in rep["findings"]})
        self.assertEqual(rc, 2)

    def test_empty_folder_is_never_a_pass(self):
        tmp = Path(tempfile.mkdtemp(prefix="site-audit-", dir=SCRATCH))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = site_audit.main(["--dist", str(tmp), "--base", BASE, "--out", str(tmp / "snap"), "--no-render"])
        self.assertIn(rc, (3, 4))

    def test_wrong_base_address_is_named(self):
        said = {}
        for base in (BASE, "https://somebody-else.example/"):
            tmp = Path(tempfile.mkdtemp(prefix="site-audit-", dir=SCRATCH))
            write(tmp / "dist", healthy())
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                site_audit.main(["--dist", str(tmp / "dist"), "--base", base, "--out", str(tmp / "snap"), "--no-render"])
            said[base] = "CHECK --base" in err.getvalue()
        self.assertEqual(list(said.values()), [False, True])

    def test_a_private_page_gets_no_search_advice(self):
        bare = re.sub(r'<meta name="description"[^>]*>', "", page(CONTACT))
        private = bare.replace("</head>", '<meta name="robots" content="noindex"></head>')
        for html, expected in ((bare, True), (private, False)):
            _, rep, _ = run(healthy() | {CONTACT: html})
            self.assertEqual(any(f["id"] == "meta.description_missing" and f["page"] == "/contact/" for f in rep["findings"]), expected)

    def test_preview_ignores_noindex(self):
        hidden = {n: page(n, '<meta name="robots" content="noindex">') if n in WORDS else t for n, t in healthy().items()}
        _, shown, _ = run(hidden)
        rc, rep, _ = run(hidden, "--preview")
        self.assertNotEqual(shown["findings"], [])
        self.assertEqual((rc, [f for f in rep["findings"] if f["severity"] in ("high", "medium")]), (0, []))


class LiveSite(unittest.TestCase):
    """The same healthy site read over HTTP gives the same answer as the folder."""

    def test_local_server(self):
        tmp = Path(tempfile.mkdtemp(prefix="site-live-", dir=SCRATCH))
        write(tmp, healthy())

        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

        (tmp / "404.html").unlink()  # SimpleHTTPRequestHandler answers 404 by itself
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(tmp)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            site_audit.main(["--site", f"http://127.0.0.1:{srv.server_port}/", "--base", BASE, "--allow-private", "--own-site", "--delay", "0",
                             "--out", str(tmp / "snap"), "--no-render"])
        rep = json.loads((tmp / "snap" / "report.json").read_text(encoding="utf-8"))
        self.assertEqual({f["id"] for f in rep["findings"] if f["severity"] in ("high", "medium")} - {"http.no_https"}, set())
        snap = json.loads((tmp / "snap" / "snapshot.json").read_text(encoding="utf-8"))
        self.assertEqual(len(snap["pages"]), len(WORDS))


def start(args: list[str]) -> tuple[int, str]:
    """-> exit code, stderr"""
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        try:
            rc = site_audit.main(args)
        except SystemExit as e:
            rc = int(e.code or 0)
    return rc, err.getvalue()


def dist(files: dict[str, str]) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="site-audit-", dir=SCRATCH))
    write(tmp / "dist", files)
    return tmp


def dist_args(tmp: Path, *args: str, base: str = BASE) -> list[str]:
    return ["--dist", str(tmp / "dist"), "--base", base, "--out", str(tmp / "snap"), *args]


def report_of(tmp: Path) -> dict:
    return json.loads((tmp / "snap" / "report.json").read_text(encoding="utf-8"))


FAKE_NODE = """#!{python}
import json, os, sys, time, urllib.request
from pathlib import Path
args = sys.argv[1:]
urls = json.loads(Path(args[args.index("--in") + 1]).read_text())
out = Path(args[args.index("--out") + 1])
def done(item, **facts):
    html = urllib.request.urlopen(item["url"]).read()
    out.mkdir(parents=True, exist_ok=True)
    (out / (item["key"] + ".html")).write_bytes(html)
    (out / (item["key"] + ".json")).write_text(json.dumps(dict(url=item["url"], final_url=item["url"], links=[], images=[], truncated=[], blocked_requests=[]) | facts))
    print("ok", item["key"], "0.1s", flush=True)
{code}
"""


@contextlib.contextmanager
def browser(code: str):
    """A stand-in for node + render.mjs. `code` sees args, urls, out and done(item, **facts)."""
    with tempfile.TemporaryDirectory(prefix="fake-node-") as tmp:
        node = Path(tmp, "node")
        node.write_text(FAKE_NODE.replace("{python}", sys.executable).replace("{code}", code), encoding="utf-8")
        node.chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}):
            yield


ALL_FINE = "for u in urls: done(u)"


def on_bread(**facts) -> str:
    """Browser facts of the bread page; the other pages are fine."""
    return f"for u in urls: done(u, **({facts!r} if '/bread/' in u['url'] else {{}}))"


class Browser(unittest.TestCase):
    def rendered(self, code: str, files: dict[str, str] | None = None) -> tuple[int, dict, str, Path]:
        tmp = dist(files or healthy())
        with browser(code):
            rc, err = start(dist_args(tmp))
        return rc, report_of(tmp), err, tmp

    def assert_not_measured(self, rc: int, rep: dict, reason: str) -> None:
        self.assertEqual(rc, 3)
        self.assertTrue(any(reason in p for p in rep["problems"]), rep["problems"])

    def test_complete_run_is_a_pass(self):
        rc, rep, err, _ = self.rendered(ALL_FINE)
        self.assertEqual((rc, rep["problems"], {f["id"] for f in rep["findings"]}), (0, [], {"schema.none"}))
        self.assertLessEqual(set(site_audit.RENDER_IDS), set(rep["ran"]))
        self.assertIn("browser: ", err)

    def test_old_evidence_is_cleared_and_the_files_of_the_user_stay(self):
        *_, tmp = self.rendered(ALL_FINE)
        snap = tmp / "snap"
        mine = {"answers.json": "{}", "seo-map.json": "{}", "keywords.md": "# k", "lighthouse/home.json": "{}"}
        write(snap, {**mine, "rendered/p0099.json": "{}", "pages/p0099.html": "old", "files/source-099.js": "old"})
        outside = tmp / "outside"
        write(outside, {"keep.txt": "x"})
        (snap / "files" / "link").symlink_to(outside)
        with browser("print('render: the browser broke', file=sys.stderr); sys.exit(2)"):
            rc, _ = start(dist_args(tmp))
        rep = report_of(tmp)
        self.assert_not_measured(rc, rep, "the browser broke")
        self.assertEqual({n: (snap / n).read_text() for n in mine}, mine)
        self.assertTrue((outside / "keep.txt").is_file())
        self.assertEqual([str(f) for f in snap.rglob("*") if "0099" in f.name or "-099" in f.name or f.parent.name == "rendered"], [])
        self.assertFalse(set(site_audit.RENDER_IDS) & set(rep["ran"]))
        self.assertTrue(all(p["rendered"] is None for p in json.loads((snap / "snapshot.json").read_text())["pages"]))

    def test_browser_that_cannot_start_is_not_measured(self):
        for said in ("No usable sandbox! Kernel says no. Not started without the sandbox.", "bad host in --allow-hosts: a b"):
            rc, rep, _, _ = self.rendered(f"print('render: ' + {said!r}, file=sys.stderr); sys.exit(2)")
            self.assert_not_measured(rc, rep, said)
            self.assertLessEqual(set(site_audit.RENDER_IDS), set(rep["unmeasured"]))

    def test_page_that_failed_in_the_browser_is_named_with_the_reason(self):
        rc, rep, _, _ = self.rendered("for u in urls: done(u, **({'error': 'page crashed'} if '/bread/' in u['url'] else {}))\nsys.exit(3)")
        self.assert_not_measured(rc, rep, '"/bread/" (the page crashed the browser or took too much memory)')
        for cid in set(site_audit.RENDER_IDS) & set(rep["ran"]):  # settled on the other pages, open on this one
            self.assertIn("/bread/", rep["partial"][f"{cid} (part)"])

    def test_cut_list_is_not_measured(self):
        for names, checks in ((["images", "hidden_text"], ("img.lazy_first_view", "spam.hidden_rendered")), (["links"], ("site.orphan", "site.broken_link", "render.content_diff"))):
            rc, rep, _, _ = self.rendered(on_bread(truncated=names))
            self.assertEqual((rc, ids(rep)), (0, {"schema.none"}))
            for cid in checks:
                self.assertIn("only a part of", rep["unmeasured"].get(cid, ""), cid)
                self.assertNotIn(cid, rep["ran"])
            self.assertIn("ux.interstitial", rep["ran"])

    def test_cut_list_gives_no_finding_that_something_is_missing(self):
        facts: dict = {"title": "Sourdough and rye bread", "canonical": [BASE + "other/"]}
        self.assertIn("render.content_diff", ids(self.rendered(on_bread(**facts))[1]))
        rep = self.rendered(on_bread(**facts, truncated=["canonical"]))[1]
        self.assertNotIn("render.content_diff", ids(rep))
        self.assertIn("render.content_diff", rep["unmeasured"])

    def test_refused_post_makes_the_rendered_checks_partial(self):
        wide = {"narrow": {"width": 320, "scroll_width": 900, "element": "div.wide: x"}}
        post = {"blocked_requests": [{"url": BASE + "api/products", "method": "POST"}]}
        _, rep, _, _ = self.rendered(f"for u in urls: done(u, **({post!r} if '/bread/' in u['url'] else {wide!r} if '/cakes/' in u['url'] else {{}}))")
        self.assertIn("ux.sideways_scroll", ids(rep))
        self.assertIn('POST "/api/products"', rep["partial"]["ux.sideways_scroll (part)"])
        self.assertIn('POST "/api/products"', rep["unmeasured"]["spam.hidden_rendered"])
        self.assertNotIn("spam.hidden_rendered", rep["ran"])
        counter = {"blocked_requests": [{"url": BASE + "_vercel/insights/view", "method": "POST"}]}
        self.assertIn("spam.hidden_rendered", self.rendered(on_bread(**counter))[1]["ran"])
        self.assertIn("an unknown number of words", self.rendered(on_bread(unseen_words=None))[1]["unmeasured"]["spam.hidden_rendered"])

    def test_a_counter_named_by_the_operator_hides_nothing_else(self):
        def run(url: str, method: str = "POST") -> dict:
            tmp = dist(healthy())
            with browser(on_bread(blocked_requests=[{"url": url, "method": method}])):
                start(dist_args(tmp, "--counter", "/api/visits"))
            self.assertIn("(--counter): /api/visits", (tmp / "snap/report.md").read_text())
            return report_of(tmp)
        self.assertIn("spam.hidden_rendered", run(BASE + "api/visits")["ran"])
        for url, method in ((BASE + "api/visits/list", "POST"), (BASE + "api/products", "POST"), (BASE + "api/visits", "PUT"), ("https://other.test/api/visits", "POST")):
            self.assertIn("spam.hidden_rendered", run(url, method)["unmeasured"], (url, method))
        for bad in ("api/visits", "https://x.test/api", "/", "/api/*", "/api/visits?x=1"):
            with self.assertRaises(argparse.ArgumentTypeError, msg=bad):
                site_audit.counters_named(bad)

    def test_every_rendered_check_names_the_facts_it_needs(self):
        needed = {c for checks in site_audit.FACT_CHECKS.values() for c in checks}
        self.assertLessEqual(set(site_audit.RENDER_IDS), needed)
        self.assertLessEqual(needed, set(site_audit.ALL_IDS))

    def test_huge_result_of_the_browser_is_not_read(self):
        with mock.patch.object(site_audit, "MAX_DOM", 2000):
            rc, rep, _, _ = self.rendered(on_bread(main_text="x" * 3000))
        self.assert_not_measured(rc, rep, '"/bread/" (the page after JavaScript is larger than')

    def test_hosts_have_ports_and_private_ones_need_the_flag(self):
        keep = "Path(out.parent / 'args.json').write_text(json.dumps(args))\n" + ALL_FINE
        tmp = self.rendered(keep)[3]
        args = json.loads((tmp / "snap" / "args.json").read_text())
        self.assertRegex(args[args.index("--allow-hosts") + 1], r"^127\.0\.0\.1:\d+$")
        self.assertIn("--allow-private", args)
        with browser(keep.replace(ALL_FINE, "")), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(site_audit._run_browser([{"key": "p0001", "url": BASE}, {"key": "p0002", "url": "http://shop.boats.test:8080/"}], tmp / "snap" / "rendered", False), "")
        args = json.loads((tmp / "snap" / "args.json").read_text())
        self.assertEqual(args[args.index("--allow-hosts") + 1], "boats.test:443,shop.boats.test:8080")
        self.assertNotIn("--allow-private", args)

    def test_a_closed_terminal_stops_the_run_like_kill(self):
        for number in (signal.SIGHUP, signal.SIGTERM):
            self.addCleanup(signal.signal, number, signal.getsignal(number))
            signal.signal(number, signal.SIG_DFL)  # started with nohup, the tests themselves would ignore a closed terminal
            before = signal.getsignal(number)
            with mock.patch.object(site_audit, "_main", lambda _argv, n=number: (os.kill(os.getpid(), n), time.sleep(5), 0)[-1]), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(site_audit.main([]), 3)
            self.assertIs(signal.getsignal(number), before)

    def test_time_over_ends_the_browser_with_its_children(self):
        tmp = Path(tempfile.mkdtemp(prefix="site-audit-", dir=SCRATCH))
        code = f"""
import signal, subprocess
child = subprocess.Popen([sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(flush=True); time.sleep(120)"], stdout=subprocess.PIPE)
child.stdout.readline()
Path({str(tmp / "pid")!r}).write_text(str(child.pid))
time.sleep(120)"""
        err = io.StringIO()
        with browser(code), contextlib.redirect_stderr(err):
            why = site_audit._run_browser([{"key": "p0001", "url": BASE}], tmp / "rendered", False, seconds=3)
        self.assertIn("did not finish in time", why)
        self.assertIn("browser: 0/1 pages", err.getvalue())
        stat = Path("/proc", (tmp / "pid").read_text(), "stat")
        for _ in range(50):
            try:
                if ") Z" in stat.read_text():
                    return
            except (FileNotFoundError, ProcessLookupError):  # it can end between opening and reading
                return
            time.sleep(0.1)
        self.fail("a child of the browser is still running")


class ExitCodes(unittest.TestCase):
    """0 = fine, 2 = findings, 3 = not measured, 4 = broken input or an unexpected error."""

    def test_wrong_arguments(self):
        tmp = dist(healthy())
        for args in ([], ["--dist", str(tmp / "dist"), "--out", str(tmp / "snap")], dist_args(tmp, "--limit", "0"), dist_args(tmp, "--nonsense"), dist_args(tmp, base="ftp://boats.test/")):
            self.assertEqual(start(args)[0], 4, args)

    def test_out_that_is_a_file_or_holds_the_site(self):
        tmp = dist(healthy())
        (tmp / "snap").write_text("mine")
        rc, err = start(dist_args(tmp, "--no-render"))
        self.assertEqual((rc, (tmp / "snap").read_text()), (4, "mine"))
        self.assertIn("--out", err)
        self.assertEqual(start(["--dist", str(tmp / "dist"), "--base", BASE, "--out", str(tmp), "--no-render"])[0], 4)
        self.assertTrue((tmp / "dist" / "index.html").is_file())

    def test_hosting_file_of_an_unexpected_shape(self):
        for text in ("[1]", '{"redirects": [1], "rewrites": {"a": 1}, "headers": [{"headers": [2]}]}', "[" * 100_000):
            self.assertEqual(run(healthy() | {"vercel.json": text})[0], 0, text[:40])

    def test_report_that_cannot_be_written(self):
        tmp = dist(healthy())
        with mock.patch.object(site_audit, "write_snapshot", side_effect=UnicodeEncodeError("utf-8", "x", 0, 1, "no")), self.assertLogs("seo"):
            self.assertEqual(start(dist_args(tmp, "--no-render"))[0], 4)
        with mock.patch.object(site_audit, "write_snapshot", side_effect=OSError("disk full")):
            rc, err = start(dist_args(tmp, "--no-render"))
        self.assertEqual(rc, 4)
        self.assertIn("disk full", err)

    def test_unexpected_error_and_interrupt(self):
        tmp = dist(healthy())
        with mock.patch.object(site_audit, "audit", side_effect=RuntimeError("bug")), self.assertLogs("seo"):
            self.assertEqual(start(dist_args(tmp, "--no-render"))[0], 4)
        with mock.patch.object(site_audit, "audit", side_effect=KeyboardInterrupt):
            self.assertEqual(start(dist_args(tmp, "--no-render"))[0], 3)


class LinksInTheReviewFolder(unittest.TestCase):
    """A repository can bring its own review/ folder: nothing behind a link in it is written or deleted."""

    def test_the_gate_refuses_a_round_with_a_link(self):
        for mark in (gate.UNTOUCHED, gate.FINISHED, "map.json"):
            with tempfile.TemporaryDirectory() as tmp:
                snap, outside = Path(tmp) / "review/seo-1", Path(tmp) / "outside"
                snap.mkdir(parents=True)
                (snap / mark).symlink_to(outside)
                with self.assertRaisesRegex(ValueError, "is a link"):
                    gate.refuse_links(snap.parent)

    def test_a_round_that_is_a_link_is_refused_and_its_target_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            other, out = Path(tmp) / "other", Path(tmp) / "review/seo-1"
            (other / "pages").mkdir(parents=True)
            (other / "snapshot.json").write_text("{}")
            out.parent.mkdir()
            out.symlink_to(other)
            with self.assertRaisesRegex(ValueError, "is a link"):
                site_audit.prepare_out(out)
            with self.assertRaisesRegex(ValueError, "is a link"):
                gate.refuse_links(out.parent)
            self.assertTrue((other / "pages").is_dir() and (other / "snapshot.json").is_file())

    def test_text_of_a_page_stays_in_its_cell_of_the_site_report(self):
        self.assertEqual(site_audit._cell("x\r## H\x1b[2J a\\|b"), "x ## H [2J a\\\\\\|b")

    def test_links_are_removed_and_their_targets_stay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "mine").mkdir()
            (root / "mine/note.md").write_text("owner")
            out = root / "seo-1"
            out.mkdir()
            (out / "snapshot.json").write_text("{}")
            (out / site_audit.MARKER).symlink_to(root / "mine/note.md")
            (out / "review").symlink_to(root / "mine")
            site_audit.prepare_out(out)
            self.assertEqual((root / "mine/note.md").read_text(), "owner")
            self.assertEqual([p.name for p in out.iterdir() if p.is_symlink()], [])

    def test_a_link_does_not_prove_that_the_folder_is_ours(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "seo-1"
            out.mkdir()
            (Path(tmp) / "x").write_text("owner")
            (out / site_audit.MARKER).symlink_to(Path(tmp) / "x")
            with self.assertRaises(ValueError):
                site_audit.prepare_out(out)
            self.assertEqual((Path(tmp) / "x").read_text(), "owner")

    def test_the_browser_gets_no_tokens_of_the_caller(self):
        for name, kept in (("PATH", True), ("HOME", True), ("LC_ALL", True), ("GITHUB_TOKEN", False), ("PSI_API_KEY", False), ("AWS_HOME", False)):
            self.assertEqual(bool(site_audit.RENDER_ENV.match(name)), kept, name)


class HostileInput(unittest.TestCase):
    def test_malformed_link_is_reported(self):
        for link in ("http://boats.test:abc/", "http://[boats.test/"):
            _, rep, _ = run(add(BREAD, body=f'<a href="{link}">Our boats</a>'))
            self.assertIn("links.malformed_url", ids(rep), link)
            self.assertEqual(rep["problems"], [])

    def test_malformed_canonical_and_sitemap_address(self):
        rc, _, _ = run(canonical(BREAD, "http://boats.test:abc/") | {"sitemap.xml": sitemap(list(WORDS), "<url><loc>http://boats.test:abc/</loc></url>")})
        self.assertIn(rc, (0, 2))

    def test_structured_data_nested_too_deep_stays_a_problem_of_that_page(self):
        deep = f'<script type="application/ld+json">{"[" * 100_000}</script>'
        rc, rep, _ = run(add(BREAD, head=deep) | canonical(CAKES, BASE + "gone/") | {BREAD: page(BREAD, deep)})
        self.assertIn(rc, (2, 3))
        self.assertIn("canonical.target_missing", ids(rep))

    def test_sitemap_with_a_document_type_is_refused(self):
        entity = f'<!DOCTYPE urlset [<!ENTITY x "{BASE}gone/">]>'
        text = sitemap(list(WORDS), "<url><loc>&x;</loc></url>")
        text = text.replace("<urlset", entity + "<urlset", 1)
        _, rep, tmp = run(healthy() | {"sitemap.xml": text})
        self.assertIn("sitemap.xml_invalid", ids(rep))
        self.assertNotIn("gone", (tmp / "snap" / "report.json").read_text())

    def test_page_of_two_megabytes_is_read_in_seconds(self):
        """In a process of its own: with work that grows with the square of the size it would run for hours."""
        code = """
import site_audit, site_source, sys, tempfile, types
from pathlib import Path
import test_site_audit as t
def big(part): return "<html><head><title>x</title></head><body>" + part * (2_000_000 // len(part))
for part in ("<b>x", "<form><input ", '<script src="/a.js" ', "<form><input type=text>"):
    page = site_source.parse_page(t.BASE, site_source.Hit(t.BASE, 200, {"content-type": "text/html"}, big(part).encode()))
    site_audit.is_search_page(page)
    site = types.SimpleNamespace(sitemaps=[], pages={page.url: page}, on_site=lambda u: None)
    site_audit.keep_sources(Path("."), site, set())
rc, rep, _ = t.run(t.healthy() | {t.BREAD: big('<li><a href="/cakes/">x'), t.CAKES: big("<p>x</p>")})
print(rc, rep["problems"])
"""
        got = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parent, timeout=100, capture_output=True, text=True, check=False)
        self.assertEqual(got.stdout.strip(), """3 ['"/bread/": nested too deep, this page was not checked']""", got.stderr[-500:])

    def test_site_cannot_forge_lines_of_http_txt(self):
        tmp = dist(healthy())
        src = site_audit.DistSource(str(tmp / "dist"), BASE)
        site, _ = site_audit.collect(src, TODAY, 50)
        home = site.pages[BASE]
        home.hit.headers["etag"] = "a\r\nhttps://boats.test/forged 200\x0bb\u2028c"
        home.hit.redirects.append((301, BASE + "x\nhttps://boats.test/forged 200"))
        facts = site_audit.http_facts(site)
        self.assertFalse([line for line in facts.splitlines() if line.startswith(BASE + "forged")])


class PublicAddress(unittest.TestCase):
    def test_placeholder_base_is_not_measured(self):
        for base in ("https://example.com/", "https://www.example.org/", "https://<DOMENA>/", "https://{{domain}}/", "http://localhost:3000/", "http://127.0.0.1/"):
            tmp = dist(healthy())
            rc, err = start(dist_args(tmp, "--no-render", base=base))
            self.assertEqual(rc, 3, base)
            self.assertIn("placeholder", err)
            self.assertFalse((tmp / "snap").exists())
        self.assertEqual(start(["--site", "http://localhost:9/", "--allow-private", "--out", str(tmp / "snap"), "--no-render"])[0], 3)

    def test_placeholder_canonical_and_sitemap_are_high(self):
        for host in ("https://example.com/", "http://localhost:3000/", "https://{{domain}}/"):
            _, rep, _ = run(canonical(BREAD, host + "bread/"))
            self.assertIn(("canonical.host_mismatch", "high"), {(f["id"], f["severity"]) for f in rep["findings"]}, host)
            _, rep, _ = run(healthy() | {"sitemap.xml": sitemap(list(WORDS), f"<url><loc>{host}</loc></url>")})
            self.assertIn(("sitemap.cross_host", "high"), {(f["id"], f["severity"]) for f in rep["findings"]}, host)

    def test_site_that_names_another_host_is_not_measured(self):
        tmp = dist(healthy())
        rc, err = start(dist_args(tmp, "--no-render", base="https://ships.test/"))
        self.assertEqual(rc, 3)
        self.assertIn("boats.test", err)


Answer = tuple[int, dict[str, str], str]


class LiveAnswers(unittest.TestCase):
    """A server that answers as told; every request is counted."""

    def serve(self, answers: dict[str, list[Answer]], *args: str, own: bool = True) -> tuple[int, dict, list[str]]:
        asked: list[str] = []
        files = {"/" + n.removesuffix("index.html"): t for n, t in healthy().items()}

        class Told(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(f"{self.command} {self.path}")
                told = answers.get(self.path)
                kind = "text/html" if self.path.endswith("/") else "application/xml" if self.path.endswith(".xml") else "text/plain"
                code, headers, body = (told.pop(0) if len(told) > 1 else told[0]) if told else (200, {}, files[self.path]) if self.path in files else (404, {}, "")
                self.send_response(code)
                for k, v in {"Content-Type": kind, "Content-Length": str(len(body.encode())), **headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(body.encode())

            do_HEAD = do_GET

            def log_message(self, format, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Told)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.site = f"http://127.0.0.1:{srv.server_port}"
        tmp = Path(tempfile.mkdtemp(prefix="site-live-", dir=SCRATCH))
        rc, _ = start(["--site", self.site + "/", "--base", BASE, "--allow-private", *(["--own-site"] if own else []), "--out", str(tmp / "snap"), "--no-render", *args])
        self.snap = tmp / "snap"
        return rc, report_of(tmp), asked

    def linked(self, *answers: Answer) -> tuple[int, dict, list[str]]:
        return self.serve({"/bread/": [(200, {}, page(BREAD, body='<a href="/plum/">Plum cake</a>'))], "/plum/": list(answers)})

    def test_snapshot_keeps_the_names_of_pages_closed_to_this_program(self):
        """The comparison of two rounds reads them: same spelling as the addresses of the pages."""
        rules = f"User-agent: {site_audit.sa.UA_TOKEN}\nDisallow: /cakes/\n\nSitemap: {BASE}sitemap.xml\n"
        for own, closed in ((True, []), (False, ["/cakes/"])):  # the owner's own audit reads it all the same
            self.serve({"/robots.txt": [(200, {}, rules)]}, own=own)
            snap = json.loads((self.snap / "snapshot.json").read_text(encoding="utf-8"))
            self.assertEqual(snap["barred"], closed)
            self.assertEqual("/cakes/" in {p["path"] for p in snap["pages"]}, not closed)

    def test_busy_server_is_asked_again_and_then_not_measured(self):
        fine = page(CAKES).replace(url_of(CAKES), BASE + "plum/")
        _, rep, asked = self.linked((429, {"Retry-After": "0"}, ""), (200, {}, fine))
        self.assertEqual((rep["problems"], asked.count("GET /plum/")), ([], 2))
        self.assertNotIn("site.broken_link", ids(rep))
        rc, rep, asked = self.linked((429, {"Retry-After": "0"}, ""))
        self.assertEqual(rc, 3)
        self.assertTrue(any('"/plum/": HTTP 429' in p for p in rep["problems"]), rep["problems"])
        self.assertNotIn("site.broken_link", ids(rep))
        self.assertLessEqual(asked.count("GET /plum/"), 6)

    def test_server_error_and_bot_filter_are_no_broken_link(self):
        for answer in ((503, {}, ""), (403, {"cf-mitigated": "challenge"}, "Just a moment")):
            rc, rep, _ = self.linked(answer)
            self.assertEqual(rc, 3, answer)
            self.assertNotIn("site.broken_link", ids(rep))
            self.assertIn("site.broken_link (part)", rep["partial"])
        rc, rep, _ = self.linked((403, {}, "members only"))
        self.assertEqual(rc, 2)
        self.assertIn("site.broken_link", ids(rep))

    def test_limit_counts_sitemap_entries(self):
        extra = "".join(f"<url><loc>{BASE}item-{n}/</loc></url>" for n in range(40))
        rc, rep, asked = self.serve({"/sitemap.xml": [(200, {}, sitemap(list(WORDS), extra))]}, "--limit", "6")
        self.assertLessEqual(len({a.split()[1] for a in asked if a.endswith("/") and "seo-audit-this-page" not in a}), 6)
        self.assertEqual(rc, 3)
        self.assertTrue(any("38 address(es) not read: --limit 6" in p for p in rep["problems"]), rep["problems"])
        self.assertIn("38", rep["partial"]["sitemap.bad_url (part)"])
        self.assertNotIn("site.orphan", rep["ran"])

    def test_bodies_do_not_stay_in_memory(self):
        self.serve({})
        with mock.patch.object(site_audit.sa, "PERMIT_PRIVATE_HOSTS", True):
            src = site_audit.LiveSource(self.site, BASE, own_site=True)
            pages, _, left = site_audit.crawl(src, [], 50)
            self.assertEqual((len(pages), left), (len(WORDS), []))
            self.assertEqual([u for u, h in src.cache.items() if h.body], [])
            self.assertTrue(src.get(BASE).body)
            src.exists(BASE + "sitemap.xml")
            self.assertEqual([u for u, h in src.cache.items() if h.body], [BASE])


if __name__ == "__main__":
    unittest.main()
