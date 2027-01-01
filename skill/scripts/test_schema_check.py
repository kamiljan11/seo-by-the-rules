"""Tests for schema_check.py: each check fires on a seeded defect and is silent on the correct page."""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import schema_check as sc

TODAY = dt.date(2026, 6, 1)
URL = "https://shop.example/p/chair"
RULES_JSON = Path(__file__).resolve().parent.parent / "references" / "rules.json"

PROPS = {
    "Product": {"nested_in": [], "required": {"name": {"rules": ["R-NAME"], "expect": "text"}},
                "recommended": {"image": {"rules": ["R-IMG"], "expect": "image"},
                                "brand.name": {"rules": ["R-BRAND"], "expect": "text"}},
                "one_of": [{"props": ["offers", "review"], "rules": ["R-ONE"], "level": "required"}],
                "values": [{"prop": "name", "test": "max_len:40", "rules": ["R-LEN"], "severity": "medium"}]},
    "LocalBusiness": {"subtypes": ["Restaurant"], "required": {"address": {"rules": ["R-ADDR"]}}},
    "Offer": {"nested_in": ["Product"], "required": {"price": {"rules": ["R-PRICE"], "expect": "number"}},
              "recommended": {"availability": {"rules": ["R-AV"], "expect": "enum:InStock,OutOfStock"}}},
}

PRODUCT = {
    "@context": "https://schema.org", "@type": "Product", "name": "Oak Chair",
    "image": "https://shop.example/c.jpg", "brand": {"@type": "Brand", "name": "Acme"},
    "offers": {"@type": "Offer", "price": "1299.00", "priceCurrency": "PLN",
               "availability": "https://schema.org/InStock", "priceValidUntil": "2026-12-31"},
    "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.8", "reviewCount": "27"},
}
BODY = "<h1>Oak Chair</h1><p>Acme. Price: 1 299,00 zł. Rated 4,8 of 5 from 27 reviews. In stock today.</p>"


def page(data, body: str = BODY) -> str:
    blocks = data if isinstance(data, list) else [data]
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(d)}</script>' for d in blocks)
    return f"<html><head><title>t</title>{scripts}</head><body>{body}</body></html>"


def run(data, body: str = BODY, url: str = URL, props=PROPS) -> list[dict]:
    return sc.check_page(page(data, body), url, props, TODAY)


def ids(findings) -> set[str]:
    return {f["id"] for f in findings}


def changed(**kw) -> dict:
    data = json.loads(json.dumps(PRODUCT))
    for path, value in kw.items():
        *parents, last = path.split("__")
        target = data
        for p in parents:
            target = target[p]
        if value is None:
            del target[last]
        else:
            target[last] = value
    return data


class PropsChecks(unittest.TestCase):
    def test_correct_page_is_silent(self):
        self.assertEqual(run(PRODUCT), [])

    def test_required_and_one_of(self):
        found = run(changed(name=None, offers=None, aggregateRating=None))
        req = [f for f in found if f["id"] == "schema.required"]
        self.assertEqual({r for f in req for r in f["rules"]}, {"R-NAME", "R-ONE"})
        self.assertTrue(all(f["severity"] == "high" and f["page"] == "/p/chair" for f in req))

    def test_nested_required(self):
        self.assertIn("R-PRICE", [r for f in run(changed(offers__price=None)) for r in f["rules"]])

    def test_recommended_one_per_type(self):
        found = [f for f in run(changed(image=None, brand=None)) if f["id"] == "schema.recommended"]
        self.assertEqual(len(found), 1)
        self.assertIn("brand.name, image", found[0]["message"])
        self.assertEqual(found[0]["severity"], "low")

    def test_a_seat_at_a_workshop_has_no_condition(self):
        props = {"Offer": {"nested_in": ["Product", "Event"], "recommended": {k: {"rules": ["R"]} for k in ("itemCondition", "priceValidUntil", "url")}}}
        for outer, wanted in (("Event", {"url"}), ("Product", {"url", "itemCondition", "priceValidUntil"})):
            found = [f["message"] for f in run({"@type": outer, "name": "Oak Chair", "offers": {"@type": "Offer", "price": "9"}}, props=props) if f["id"] == "schema.recommended"]
            self.assertEqual(len(found), 1, outer)
            self.assertEqual({k for k in props["Offer"]["recommended"] if k in found[0]}, wanted, outer)

    def test_props_value_and_expect(self):
        long = changed(name="Oak Chair " * 8)
        self.assertIn("R-LEN", [r for f in run(long, BODY + "Oak Chair " * 8) for r in f["rules"]])
        self.assertIn("R-AV", [r for f in run(changed(offers__availability="Maybe")) for r in f["rules"]])

    def test_types_lacking_in_props_and_empty_props(self):
        self.assertEqual(run({"@type": "Recipe", "name": "Oak Chair"}), [])
        self.assertEqual(run(PRODUCT, props={}), [])

    def test_subtype_of_entry(self):
        data = {"@type": "Restaurant", "name": "Oak Chair"}
        self.assertIn("schema.required", ids(run(data)))

    def test_optional_parent_is_not_required(self):
        props = {"Product": {"required": {"weight.unitCode": {"rules": ["R"]}},
                             "one_of": [{"props": ["geo.lat", "geo.lon"], "rules": ["R"]}]}}
        self.assertEqual(run(PRODUCT, props=props), [])
        self.assertIn("schema.required", ids(run(changed(weight={"value": 1}), props=props)))

    def test_nested_rating_and_own_subtype_entry(self):
        props = {"AggregateRating": {"required": {"bestRating": {"rules": ["R-BEST"]}}},
                 "LocalBusiness": {"subtypes": ["Restaurant"], "required": {"address": {"rules": ["R-ADDR"]}}},
                 "Restaurant": {"nested_in": ["ItemList"], "recommended": {"menu": {"rules": ["R-MENU"]}}}}
        self.assertIn("schema.required", ids(run(PRODUCT, props=props)))
        found = run({"@type": "Restaurant", "name": "Oak Chair"}, props=props)
        self.assertEqual({r for f in found for r in f["rules"]}, {"R-ADDR", "R-MENU"})
        organizer = {"@type": "Event", "name": "Oak Chair", "organizer": {"@type": "Restaurant", "name": "Acme"}}
        self.assertEqual(run(organizer, props=props), [])

    def test_load_props(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.json"
            path.write_text(json.dumps({"packet": "E", "props": PROPS}), encoding="utf-8")
            self.assertEqual(set(sc.load_props(path)), set(PROPS))
        self.assertIsInstance(sc.load_props(), dict)


class ValueChecks(unittest.TestCase):
    def test_a_company_may_give_only_its_founding_year(self):
        props = {"Organization": {"values": [{"prop": "foundingDate", "test": "iso8601", "rules": ["R-F"], "severity": "low"}]}}
        for value, bad in (("2009", False), ("2009-04-01", False), ("in 2009", True), ("09", True)):
            data = {"@context": "https://schema.org", "@type": "Organization", "name": "Oak Chair", "foundingDate": value}
            self.assertEqual("schema.value" in ids(run(data, props=props)), bad, value)

    def assert_value(self, rule: str, **kw):
        found = [f for f in run(changed(**kw), props={}) if f["id"] == "schema.value"]
        self.assertTrue(found, kw)
        self.assertIn(sc.RULES[rule][0], found[0]["rules"])

    def test_defects(self):
        self.assert_value("format", offers__priceValidUntil="31.12.2026")
        self.assert_value("format", image="/c.jpg")
        self.assert_value("price", offers__price="1299 zł")
        self.assert_value("currency", offers__priceCurrency="zł")
        self.assert_value("price_past", offers__priceValidUntil="2025-01-01")
        self.assert_value("rating", aggregateRating__ratingValue="7")
        self.assert_value("rating_comma", aggregateRating__ratingValue="4,8")
        self.assert_value("sale_period", offers__validFrom="2027-01-01", offers__priceValidUntil="2026-12-31")

    def test_same_defect_reported_once_and_object_values_not_tested(self):
        props = {"Product": {"values": [{"prop": "offers.price", "test": "regex:^[0-9.]+$", "rules": ["R-P"]},
                                        {"prop": "brand", "test": "regex:^Brand$", "rules": ["R-B"]}]}}
        found = run(changed(offers__price="12 zł"), BODY, props=props)
        values = [f for f in found if f["id"] == "schema.value"]
        self.assertEqual(len(values), 1)
        self.assertEqual(set(values[0]["rules"]), {"R-P", *sc.RULES["price"]})

    def test_custom_scale_and_fraction_are_fine(self):
        for extra in ({"ratingValue": "8", "bestRating": "10"}, {"ratingValue": "96%"}):
            data = changed(aggregateRating={"@type": "AggregateRating", "reviewCount": 27, **extra})
            self.assertNotIn("schema.value", ids(run(data, BODY + " 8 96%")))

    def test_event_end_before_start(self):
        event = {"@type": "Event", "name": "Oak Chair", "startDate": "2026-07-02T19:00+02:00",
                 "endDate": "2026-07-01"}
        self.assertIn("schema.value", ids(run(event, props={})))
        event["endDate"] = "2026-07-02T21:00+02:00"
        self.assertNotIn("schema.value", ids(run(event, props={})))

    def test_phone(self):
        for number, bad in (("call us", True), ("581 2345", True), ("+354 581 2345", False)):
            data = {"@type": "LocalBusiness", "name": "Oak Chair", "telephone": number}
            self.assertEqual("schema.value" in ids(run(data, BODY + " 581 2345", props={})), bad, number)


class PolicyChecks(unittest.TestCase):
    def test_unknown_type(self):
        found = run({"@type": "LocalBussiness", "name": "Oak Chair"}, props={})
        self.assertEqual(ids(found), {"schema.unknown_type"})
        self.assertIn("LocalBusiness", found[0]["message"])
        for real in ("Plumber", "https://schema.org/Dentist", "ex:Custom", ["Product", "IndividualProduct"]):
            self.assertNotIn("schema.unknown_type", ids(run({"@type": real}, props={})), real)

    def test_not_visible(self):
        cases = {"offers__price": "999", "aggregateRating__ratingValue": "3.1",
                 "aggregateRating__reviewCount": "500", "name": "Velvet Sofa"}
        for key, value in cases.items():
            found = [f for f in run(changed(**{key: value})) if f["id"] == "schema.not_visible"]
            self.assertEqual(len(found), 1, key)
            self.assertEqual(found[0]["severity"], "medium" if key == "name" else "high")

    def test_number_formats(self):
        for shown in ("1,299.00 PLN", "1.299,- zł", "kr. 1.299", "1 299"):
            body = f"Oak Chair {shown}, 4.8 (27)"
            self.assertNotIn("schema.not_visible", ids(run(PRODUCT, body)), shown)

    def test_address_phone_diacritics(self):
        data = {"@type": "LocalBusiness", "name": "Kawiarnia Łódź", "telephone": "+48 601-234-567",
                "address": {"@type": "PostalAddress", "streetAddress": "ul. Długa 5", "postalCode": "90-001"}}
        good = "KAWIARNIA LODZ, Długa 5, 90-001. Tel. 601 234 567"
        self.assertNotIn("schema.not_visible", ids(run(data, good, props={})))
        bad = [f for f in run(data, "Something else entirely 12", props={}) if f["id"] == "schema.not_visible"]
        self.assertEqual(len(bad), 4)

    def test_dates_and_author(self):
        data = {"@type": "BlogPosting", "datePublished": "2026-03-12", "author": {"@type": "Person", "name": "Jón Þórsson"}}
        for shown in ("12 March 2026", "March 12th, 2026", "12 marca 2026", "12. mars 2026", "12.03.2026"):
            self.assertNotIn("schema.not_visible", ids(run(data, f"By Jón Þórsson, {shown}", props={})), shown)
        found = run(data, "By Anna Kowalska, 4 May 2025", props={})
        self.assertEqual(len([f for f in found if f["id"] == "schema.not_visible"]), 2)
        self.assertNotIn("date", str(run(data, "By Jón Þórsson, two days ago", props={})))

    def test_faq_answer(self):
        answer = "<p>We deliver to every address in Reykjavik within two working days.</p>"
        data = {"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": "Delivery?",
                "acceptedAnswer": {"@type": "Answer", "text": answer}}]}
        self.assertEqual(run(data, "Delivery? " + answer, props={}), [])
        self.assertIn("schema.not_visible", ids(run(data, "Delivery? Ask our staff about shipping.", props={})))

    def test_js_shell_is_not_judged(self):
        self.assertNotIn("schema.not_visible", ids(run(PRODUCT, '<div id="root"></div><script src="a.js"></script>')))

    def test_self_serving(self):
        data = {"@type": "Restaurant", "name": "Oak Chair",
                "aggregateRating": {"@type": "AggregateRating", "ratingValue": 4.8, "reviewCount": 27}}
        self.assertIn("schema.self_serving_review", ids(run(data, props={})))
        other = dict(data, url="https://elsewhere.example/")
        self.assertNotIn("schema.self_serving_review", ids(run(other, props={})))
        self.assertNotIn("schema.self_serving_review", ids(run([data, dict(data, name="Chair Oak")], props={})))
        self.assertNotIn("schema.self_serving_review", ids(run(PRODUCT)))

    def test_wrong_page(self):
        def item(name):
            return {"@type": "Product", "name": name}
        body = "Oak Chair Velvet Sofa Oak Table"
        found = run([item("Oak Chair"), item("Velvet Sofa")], body, props={})
        self.assertEqual(ids(found), {"schema.wrong_page"})
        self.assertEqual(run([item("Oak Chair"), item("Oak Table")], body, props={}), [])
        single = dict(PRODUCT, isRelatedTo=[item("Velvet Sofa")])
        self.assertNotIn("schema.wrong_page", ids(run(single, BODY + " Velvet Sofa", props={})))


class QualityChecks(unittest.TestCase):
    def values(self, data) -> set[str]:
        return {f["evidence"] for f in run(data, props={}) if f["id"] == "schema.value"}

    def test_breadcrumb_needs_two_steps(self):
        steps = [{"@type": "ListItem", "position": i, "name": n} for i, n in ((1, "Home"), (2, "Bread"))]
        self.assertEqual(self.values({"@type": "BreadcrumbList", "itemListElement": steps[:1]}), {"Home"})
        self.assertEqual(self.values({"@type": "BreadcrumbList", "itemListElement": steps}), set())

    def test_author_name_is_only_a_name(self):
        for name, bad in (("mistrz mechaniki Marek Kowalczyk", True), ("Jane Doe, CEO", True), ("Marek Kowalczyk", False), ("Marta Mistrzak", False)):
            self.assertEqual(self.values({"@type": "Article", "author": {"@type": "Person", "name": name}}), {name} if bad else set())

    def test_article_picture_is_not_a_logo(self):
        base = "https://x.example/img/"
        for picture, bad in (("firma-logo.png", True), ("mark.png", True), ("logopedia-w-domu.jpg", False), ("camp.jpg", False)):
            data = {"@graph": [{"@type": "Organization", "name": "X", "logo": base + "mark.png"}, {"@type": "Article", "image": base + picture}]}
            self.assertEqual(self.values(data), {base + picture} if bad else set(), picture)


class Extraction(unittest.TestCase):
    def test_graph_and_id_references(self):
        data = {"@context": "https://schema.org", "@graph": [
            {"@type": ["Product", "Car"], "name": "Oak Chair", "offers": {"@id": "#o"}, "image": "https://a.example/x",
             "brand": {"@type": "Brand", "name": "Acme"}},
            {"@type": "Offer", "@id": "#o", "price": "1299", "availability": "InStock"}]}
        self.assertEqual(run(data), [])

    def test_microdata_nested(self):
        body = """<div itemscope itemtype="https://schema.org/Product"><h1 itemprop="name">Oak <b>Chair</b></h1>
        <img itemprop="image" src="https://shop.example/c.jpg" alt="">
        <div itemprop="brand" itemscope itemtype="https://schema.org/Brand"><span itemprop="name">Acme</span></div>
        <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
        <span itemprop="price" content="{price}">1 299 zł</span><meta itemprop="priceCurrency" content="PLN">
        <link itemprop="availability" href="https://schema.org/InStock"></div></div>"""
        good = sc.check_page(body.format(price="1299"), URL, PROPS, TODAY)
        self.assertEqual(good, [])
        bad = sc.check_page(body.format(price="999"), URL, PROPS, TODAY)
        self.assertEqual(ids(bad), {"schema.not_visible"})

    def test_hostile_input_does_not_crash(self):
        deep = "[" * 100_000 + "]" * 100_000
        nested = '{"a":' * 500 + "1" + "}" * 500
        for raw in ("", "   ", "{", "null", "[1,2]", '"x"', deep, nested, '{"@type": 5, "name": {"@value": "x"}}',
                    '{"@id":"a","@type":"Product","offers":{"@id":"a"}}'):
            sc.check_page(f'<script type="application/ld+json">{raw}</script>', URL, PROPS, TODAY)
        sc.check_page("<div itemscope itemprop=x>" * 5000, URL, PROPS, TODAY)


class RuleIds(unittest.TestCase):
    def test_every_module_rule_exists(self):
        known = {r["id"] for r in json.loads(RULES_JSON.read_text(encoding="utf-8"))}
        emitted = {rule for group in sc.RULES.values() for rule in group}
        self.assertEqual(emitted - known, set())


if __name__ == "__main__":
    unittest.main()
