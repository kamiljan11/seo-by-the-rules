"""Tests for seo_audit.py --manual-sheet (rule selection) and coverage.py manual-gate (verdict gate)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import coverage as cov
import seo_audit as sa

G = "https://developers.google.com"
TABLE = {"rules": [
    {"match": "/structured-data/event", "when": "schema:Event"},
    {"match": "/structured-data/sd-policies", "when": "any_schema"},
    {"match": "/appearance/video", "when": "feature:video"},
    {"match": "/crawling-indexing/site-move", "when": "feature:site-move"},
    {"match": "/essentials", "when": "always"},
]}
RULES = [
    {"id": "G-ESS-01", "page": G + "/search/docs/essentials", "check": "manual", "kind": "must"},
    {"id": "G-ESS-02", "page": G + "/search/docs/essentials", "check": "auto:http.status", "kind": "must"},
    {"id": "G-ESS-03", "page": G + "/search/docs/essentials", "check": "manual", "kind": "fact"},
    {"id": "G-EVENT-01", "page": G + "/search/docs/appearance/structured-data/event", "check": "manual", "kind": "must"},
    {"id": "G-SDP-01", "page": G + "/search/docs/appearance/structured-data/sd-policies", "check": "manual", "kind": "must_not"},
    {"id": "G-VIDEO-01", "page": G + "/search/docs/appearance/video", "check": "manual", "kind": "should"},
    {"id": "G-MOVE-01", "page": G + "/search/docs/crawling-indexing/site-move-with-url-changes", "check": "manual", "kind": "must"},
    {"id": "G-AGG-01", "page": G + "/search/docs/appearance/aggregator-feature", "check": "manual", "kind": "must"},
]


def html_facts(html: str) -> dict:
    rep = sa.Report(target="https://ex.test/", fetched_at="t")
    sa.check_html(rep, html, "https://ex.test/")
    return rep.facts


class DetectFeatures(unittest.TestCase):
    def test_plain_page(self):
        f = sa.detect_features(html_facts("<html lang=en><title>x</title><body><p>" + "word " * 300 + "</p></body></html>"))
        self.assertEqual(f, {})

    def test_schema_video_images_multilingual_article(self):
        html = ('<html lang=en><head><title>x</title><link rel=alternate hreflang=en href=https://ex.test/>'
                '<link rel=alternate hreflang=pl href=https://ex.test/pl/>'
                '<script type="application/ld+json">{"@type":"Article","headline":"h"}</script></head>'
                '<body><img src=a.png alt=a><iframe src="https://www.youtube.com/embed/x"></iframe><p>' + "word " * 300 + "</p></body></html>")
        f = sa.detect_features(html_facts(html))
        # <img>/<iframe> keep lazy-loading rules in; a JSON-LD block is data, so it must not switch on the JavaScript rules
        self.assertEqual(set(f), {"any_schema", "images", "video", "multilingual", "article", "lazy-loading"})
        scripted = sa.detect_features(html_facts(html.replace("</head>", "<script>go()</script></head>")))
        self.assertIn("javascript", scripted)

    def test_microdata_product_is_ecommerce(self):
        html = ('<html><title>x</title><body><div itemscope itemtype="https://schema.org/Product"><span itemprop=name>p</span></div>'
                '<p>' + "word " * 300 + "</p></body></html>")
        f = sa.detect_features(html_facts(html))
        self.assertIn("ecommerce", f)
        self.assertIn("any_schema", f)

    def test_a_price_of_a_course_is_no_shop(self):
        def kinds(outer: str) -> dict:
            data = json.dumps({"@type": outer, "name": "x", "offers": {"@type": "Offer", "price": "90"}})
            return sa.detect_features(html_facts('<html><title>x</title><script type="application/ld+json">' + data + "</script><body><p>" + "word " * 300 + "</p></body></html>"))
        self.assertIn("ecommerce", kinds("Product"))
        for outer in ("Course", "Event", "Service"):
            self.assertNotIn("ecommerce", kinds(outer), outer)

    def test_js_shell(self):
        f = sa.detect_features(html_facts('<html><title>x</title><body><div id=root></div><script src=app.js></script></body></html>'))
        self.assertIn("javascript", f)


class ManualSheet(unittest.TestCase):
    def test_selection(self):
        facts = {"jsonld_types": ["Event"], "target": "https://ex.test/"}
        s = sa.manual_sheet(facts, [], RULES, TABLE)
        self.assertEqual(s["rule_ids"], ["G-ESS-01", "G-EVENT-01", "G-SDP-01"])  # auto rule and fact excluded, video/site-move not used
        self.assertEqual(s["info_ids"], ["G-ESS-03"])
        self.assertIn(G + "/search/docs/appearance/video", s["excluded_pages"])
        # unmatched page needs an explicit feature named after its last path segment
        self.assertEqual(s["excluded_pages"][G + "/search/docs/appearance/aggregator-feature"], "feature:aggregator-feature")

    def test_given_features(self):
        s = sa.manual_sheet({}, ["site-move", "aggregator-feature"], RULES, TABLE)
        self.assertEqual(s["rule_ids"], ["G-ESS-01", "G-MOVE-01", "G-AGG-01"])

    def test_unknown_condition_raises(self):
        with self.assertRaises(ValueError):
            sa.manual_sheet({}, [], RULES[:1], {"rules": [{"match": "/essentials", "when": "sometimes"}]})

    def test_real_table_is_valid(self):
        table = json.loads(Path(sa.APPLICABILITY_FILE).read_text(encoding="utf-8"))
        rules = json.loads(Path(sa.RULES_FILE).read_text(encoding="utf-8"))
        s = sa.manual_sheet({"jsonld_types": ["Organization"], "images": 3}, [], rules, table)
        self.assertGreater(s["count"], 100)
        ids = {r["id"] for r in rules}
        self.assertTrue(set(s["rule_ids"]) <= ids)


class ManualGate(unittest.TestCase):
    IDS = ("G-A-01", "G-A-02", "G-A-03")
    KNOWN = frozenset({"G-A-01", "G-A-02", "G-A-03"})

    def test_all_decided(self):
        v = {"G-A-01": {"verdict": "yes", "evidence": "https://ex.test/ <title>"},
             "G-A-02": {"verdict": "n/a", "evidence": "no video on site"},
             "G-A-03": {"verdict": "yes", "evidence": "src/app.tsx:12"}}
        self.assertEqual(cov.manual_gate({"rule_ids": list(self.IDS)}, v, set(self.KNOWN)), [])

    def test_missing_no_and_bad(self):
        v = {"G-A-01": {"verdict": "no", "evidence": "title missing"},
             "G-A-02": {"verdict": "maybe", "evidence": ""}}
        probs = cov.manual_gate({"rule_ids": list(self.IDS)}, v, set(self.KNOWN))
        joined = "\n".join(probs)
        self.assertIn("G-A-01: rule NOT met", joined)
        self.assertIn("G-A-02: verdict must be one of", joined)
        self.assertIn("G-A-02: evidence missing", joined)
        self.assertIn("G-A-03: no verdict", joined)

    def test_stale_id(self):
        probs = cov.manual_gate({"rule_ids": ["G-GONE-01"]}, {"G-GONE-01": {"verdict": "yes", "evidence": "x.html:1"}}, set(self.KNOWN))
        self.assertTrue(any("not in references/rules.json" in p for p in probs))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            rules = json.loads((cov.ROOT / "references" / "rules.json").read_text(encoding="utf-8"))
            rid = next(r["id"] for r in rules if r["check"] == "manual")
            sheet, ver = Path(d, "s.json"), Path(d, "v.json")
            sheet.write_text(json.dumps({"rule_ids": [rid], "count": 1}))
            ver.write_text("{}")
            cmd = [sys.executable, str(Path(cov.__file__)), "manual-gate", str(sheet), str(ver)]
            self.assertEqual(subprocess.run(cmd, capture_output=True, check=False).returncode, 2)
            ver.write_text(json.dumps({rid: {"verdict": "yes", "evidence": "https://ex.test/#main"}}))
            self.assertEqual(subprocess.run(cmd, capture_output=True, check=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
