# Test vectors ported from google/robotstxt robots_test.cc (https://github.com/google/robotstxt), Copyright Google LLC, Apache License 2.0. Ported to Python; adapted to Robots.can_fetch.
"""Google's robots.txt matcher test vectors, run against seo_audit.Robots.

Tests named ``google_only`` (and the comments below) mark Googlebot behaviour that goes beyond
RFC 9309. They are kept on purpose: they describe what the real crawler does.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seo_audit as sa


class RobotsUnittest(unittest.TestCase):
    # Every expectation runs in its own subTest, so one mismatch does not hide the following ones.
    def allowed(self, robotstxt: str, ua: str, url: str) -> None:
        with self.subTest(robotstxt=_short(robotstxt), ua=ua, url=_short(url), expected=True):
            self.assertTrue(sa.Robots(robotstxt).can_fetch(ua, url))

    def disallowed(self, robotstxt: str, ua: str, url: str) -> None:
        with self.subTest(robotstxt=_short(robotstxt), ua=ua, url=_short(url), expected=False):
            self.assertFalse(sa.Robots(robotstxt).can_fetch(ua, url))

    def test_google_only_system_test(self):
        robotstxt = "user-agent: FooBot\ndisallow: /\n"
        self.allowed("", "FooBot", "")
        self.allowed(robotstxt, "", "")
        # Google: an empty URL is treated as "/".
        self.disallowed(robotstxt, "FooBot", "")
        self.allowed("", "", "")

    def test_id_line_syntax_line(self):
        correct = "user-agent: FooBot\ndisallow: /\n"
        incorrect = "foo: FooBot\nbar: /\n"
        # Google: a missing colon is assumed.
        incorrect_accepted = "user-agent FooBot\ndisallow /\n"
        url = "http://foo.bar/x/y"
        self.disallowed(correct, "FooBot", url)
        self.allowed(incorrect, "FooBot", url)
        self.disallowed(incorrect_accepted, "FooBot", url)

    def test_id_line_syntax_groups(self):
        robotstxt = (
            "allow: /foo/bar/\n"
            "\n"
            "user-agent: FooBot\n"
            "disallow: /\n"
            "allow: /x/\n"
            "user-agent: BarBot\n"
            "disallow: /\n"
            "allow: /y/\n"
            "\n"
            "\n"
            "allow: /w/\n"
            "user-agent: BazBot\n"
            "\n"
            "user-agent: FooBot\n"
            "allow: /z/\n"
            "disallow: /\n"
        )
        url_w = "http://foo.bar/w/a"
        url_x = "http://foo.bar/x/b"
        url_y = "http://foo.bar/y/c"
        url_z = "http://foo.bar/z/d"
        url_foo = "http://foo.bar/foo/bar/"
        self.allowed(robotstxt, "FooBot", url_x)
        self.allowed(robotstxt, "FooBot", url_z)
        self.disallowed(robotstxt, "FooBot", url_y)
        self.allowed(robotstxt, "BarBot", url_y)
        self.allowed(robotstxt, "BarBot", url_w)
        self.disallowed(robotstxt, "BarBot", url_z)
        self.allowed(robotstxt, "BazBot", url_z)
        # Rules outside groups are ignored.
        self.disallowed(robotstxt, "FooBot", url_foo)
        self.disallowed(robotstxt, "BarBot", url_foo)
        self.disallowed(robotstxt, "BazBot", url_foo)

    def test_id_line_syntax_groups_other_rules(self):
        url = "http://foo.bar/"
        for other in (
            "User-agent: BarBot\nSitemap: https://foo.bar/sitemap\n",
            "User-agent: FooBot\nInvalid-Unknown-Line: unknown\n",
        ):
            robotstxt = other + "User-agent: *\nDisallow: /\n"
            self.disallowed(robotstxt, "FooBot", url)
            self.disallowed(robotstxt, "BarBot", url)

    def test_id_rep_line_names_case_insensitive(self):
        variants = (
            "USER-AGENT: FooBot\nALLOW: /x/\nDISALLOW: /\n",
            "user-agent: FooBot\nallow: /x/\ndisallow: /\n",
            "uSeR-aGeNt: FooBot\nAlLoW: /x/\ndIsAlLoW: /\n",
        )
        for robotstxt in variants:
            self.allowed(robotstxt, "FooBot", "http://foo.bar/x/y")
        for robotstxt in variants:
            self.disallowed(robotstxt, "FooBot", "http://foo.bar/a/b")

    def test_id_verify_valid_user_agents_to_obey(self):
        self.skipTest("no equivalent of RobotsMatcher::IsValidUserAgentToObey (token validation)")

    def test_id_user_agent_value_case_insensitive(self):
        # Google: only the leading product token of "FOO BAR" counts, so agent "Foo" matches.
        variants = tuple(f"User-Agent: {name}\nAllow: /x/\nDisallow: /\n" for name in ("FOO BAR", "foo bar", "FoO bAr"))
        for ua in ("Foo", "foo"):
            for robotstxt in variants:
                self.allowed(robotstxt, ua, "http://foo.bar/x/y")
            for robotstxt in variants:
                self.disallowed(robotstxt, ua, "http://foo.bar/a/b")

    def test_google_only_accept_user_agent_up_to_first_space(self):
        # The IsValidUserAgentToObey("Foobot Bar") assertion is not ported (no such function).
        robotstxt = "User-Agent: *\nDisallow: /\nUser-Agent: Foo Bar\nAllow: /x/\nDisallow: /\n"
        url = "http://foo.bar/x/y"
        self.allowed(robotstxt, "Foo", url)
        self.disallowed(robotstxt, "Foo Bar", url)

    def test_id_global_groups_secondary(self):
        global_ = "user-agent: *\nallow: /\nuser-agent: FooBot\ndisallow: /\n"
        only_specific = (
            "user-agent: FooBot\nallow: /\n"
            "user-agent: BarBot\ndisallow: /\n"
            "user-agent: BazBot\ndisallow: /\n"
        )
        url = "http://foo.bar/x/y"
        self.allowed("", "FooBot", url)
        self.disallowed(global_, "FooBot", url)
        self.allowed(global_, "BarBot", url)
        self.allowed(only_specific, "QuxBot", url)

    def test_id_allow_disallow_value_case_sensitive(self):
        url = "http://foo.bar/x/y"
        self.disallowed("user-agent: FooBot\ndisallow: /x/\n", "FooBot", url)
        self.allowed("user-agent: FooBot\ndisallow: /X/\n", "FooBot", url)

    def test_id_longest_match(self):
        url = "http://foo.bar/x/page.html"
        head = "user-agent: FooBot\n"
        self.disallowed(head + "disallow: /x/page.html\nallow: /x/\n", "FooBot", url)

        robotstxt = head + "allow: /x/page.html\ndisallow: /x/\n"
        self.allowed(robotstxt, "FooBot", url)
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/x/")

        # Equivalent allow and disallow patterns: allow wins.
        self.allowed(head + "disallow: \nallow: \n", "FooBot", url)
        self.allowed(head + "disallow: /\nallow: /\n", "FooBot", url)

        robotstxt = head + "disallow: /x\nallow: /x/\n"
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/x")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/x/")

        self.allowed(head + "disallow: /x/page.html\nallow: /x/page.html\n", "FooBot", url)

        robotstxt = head + "allow: /page\ndisallow: /*.html\n"
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/page.html")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/page")

        robotstxt = head + "allow: /x/page.\ndisallow: /*.html\n"
        self.allowed(robotstxt, "FooBot", url)
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/x/y.html")

        robotstxt = "User-agent: *\nDisallow: /x/\nUser-agent: FooBot\nDisallow: /y/\n"
        self.allowed(robotstxt, "FooBot", "http://foo.bar/x/page")
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/y/page")

    def test_id_encoding(self):
        # Contract: the caller percent-encodes the URL; the parser encodes only the rules.
        head = "User-agent: FooBot\nDisallow: /\n"
        self.allowed(
            head + "Allow: /foo/bar?qux=taz&baz=http://foo.bar?tar&par\n",
            "FooBot",
            "http://foo.bar/foo/bar?qux=taz&baz=http://foo.bar?tar&par",
        )
        for rule in ("/foo/bar/ツ", "/foo/bar/%E3%83%84"):
            robotstxt = head + f"Allow: {rule}\n"
            self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/%E3%83%84")
            self.disallowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/ツ")
        # Percent-encoded unreserved ASCII is compared literally by Google (no decoding).
        robotstxt = head + "Allow: /foo/bar/%62%61%7A\n"
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/baz")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/%62%61%7A")

    def test_id_special_characters(self):
        head = "User-agent: FooBot\n"
        robotstxt = head + "Disallow: /foo/bar/quz\nAllow: /foo/*/qux\n"
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/quz")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/quz")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo//quz")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/bax/quz")

        robotstxt = head + "Disallow: /foo/bar$\nAllow: /foo/bar/qux\n"
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/foo/bar")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/qux")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/")
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/bar/baz")

        robotstxt = head + "# Disallow: /\nDisallow: /foo/quz#qux\nAllow: /\n"
        self.allowed(robotstxt, "FooBot", "http://foo.bar/foo/bar")
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/foo/quz")

    def test_google_only_index_html_is_directory(self):
        # Google: a pattern ending in "/index.html" also allows the bare directory.
        robotstxt = "User-Agent: *\nAllow: /allowed-slash/index.html\nDisallow: /\n"
        self.allowed(robotstxt, "foobot", "http://foo.com/allowed-slash/")
        self.disallowed(robotstxt, "foobot", "http://foo.com/allowed-slash/index.htm")
        self.allowed(robotstxt, "foobot", "http://foo.com/allowed-slash/index.html")
        self.disallowed(robotstxt, "foobot", "http://foo.com/anyother-url")

    def test_google_only_line_too_long(self):
        # Google: lines are cut off after 8 * 2083 bytes.
        eol_len = len("\n")
        max_line_len = 2083 * 8

        longline = "/x/"
        longline += "a" * (max_line_len - len(longline) - len("disallow: ") + eol_len - len(longline))
        robotstxt = f"user-agent: FooBot\ndisallow: {longline}/qux\n"
        self.allowed(robotstxt, "FooBot", "http://foo.bar/fux")
        self.disallowed(robotstxt, "FooBot", f"http://foo.bar{longline}/fux")

        max_length = max_line_len - len("/x/") - len("allow: ") + eol_len
        longline_a = "/x/" + "a" * (max_length - len("/x/"))
        longline_b = "/x/" + "b" * (max_length - len("/x/"))
        robotstxt = f"user-agent: FooBot\ndisallow: /\nallow: {longline_a}/qux\nallow: {longline_b}/qux\n"
        self.disallowed(robotstxt, "FooBot", "http://foo.bar/")
        self.allowed(robotstxt, "FooBot", f"http://foo.bar{longline_a}/qux")
        # Matches the cut-off allow rule.
        self.allowed(robotstxt, "FooBot", f"http://foo.bar{longline_b}/fux")

    def test_google_only_documentation_checks(self):
        def check(allow: str, yes: tuple[str, ...], no: tuple[str, ...]) -> None:
            robotstxt = f"user-agent: FooBot\ndisallow: /\nallow: {allow}\n"
            for path in no[:1]:
                self.disallowed(robotstxt, "FooBot", "http://foo.bar" + path)
            for path in yes:
                self.allowed(robotstxt, "FooBot", "http://foo.bar" + path)
            for path in no[1:]:
                self.disallowed(robotstxt, "FooBot", "http://foo.bar" + path)

        fish = (
            "/fish", "/fish.html", "/fish/salmon.html", "/fishheads",
            "/fishheads/yummy.html", "/fish.html?id=anything",
        )
        check("/fish", fish, ("/bar", "/Fish.asp", "/catfish", "/?id=fish"))
        check("/fish*", fish, ("/bar", "/Fish.bar", "/catfish", "/?id=fish"))
        check(
            "/fish/",
            ("/fish/", "/fish/salmon", "/fish/?salmon", "/fish/salmon.html", "/fish/?id=anything"),
            ("/bar", "/fish", "/fish.html", "/Fish/Salmon.html"),
        )
        check(
            "/*.php",
            (
                "/filename.php", "/folder/filename.php", "/folder/filename.php?parameters",
                "//folder/any.php.file.html", "/filename.php/", "/index?f=filename.php/",
            ),
            ("/bar", "/php/", "/index?php", "/windows.PHP"),
        )
        check(
            "/*.php$",
            ("/filename.php", "/folder/filename.php"),
            (
                "/bar", "/filename.php?parameters", "/filename.php/", "/filename.php5",
                "/php/", "/filename?php", "/aaaphpaaa", "//windows.PHP",
            ),
        )
        check("/fish*.php", ("/fish.php", "/fishheads/catfish.php?parameters"), ("/bar", "/Fish.PHP"))

        # "Order of precedence for group-member records".
        head = "user-agent: FooBot\n"
        self.allowed(head + "allow: /p\ndisallow: /\n", "FooBot", "http://example.com/page")
        self.allowed(head + "allow: /folder\ndisallow: /folder\n", "FooBot", "http://example.com/folder/page")
        self.disallowed(head + "allow: /page\ndisallow: /*.htm\n", "FooBot", "http://example.com/page.htm")
        robotstxt = head + "allow: /$\ndisallow: /\n"
        self.allowed(robotstxt, "FooBot", "http://example.com/")
        self.disallowed(robotstxt, "FooBot", "http://example.com/page.html")

    def test_id_lines_numbers_are_counted_correctly(self):
        self.skipTest("no parse handler / line metadata (ReportingRobots)")

    def test_id_utf8_byte_order_mark_is_skipped(self):
        self.skipTest("asserts only parse-handler directive counts (ReportingRobots)")

    def test_id_non_standard_line_example_sitemap(self):
        self.skipTest("Robots does not expose Sitemap lines (parse handler only)")

    def test_get_path_params_query(self):
        self.skipTest("no equivalent of GetPathParamsQuery")

    def test_maybe_escape_pattern(self):
        self.skipTest("no equivalent of MaybeEscapePattern")


def _short(text: str, limit: int = 160) -> str:
    """Keep failure reports readable for the multi-kilobyte vectors."""
    return text if len(text) <= limit else f"{text[:60]}...({len(text)} chars)...{text[-40:]}"


if __name__ == "__main__":
    unittest.main()
