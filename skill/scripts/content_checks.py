"""Page-level SEO checks that compare what a page says with what its markup, links and pictures say.

check(page) -> list of finding dicts, same contract as page_checks.py. Texts are matched in Polish, English, German and Icelandic.
A check that cannot decide because a file cannot be read writes the reason to page.unmeasured. Stdlib only.
"""
from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from html.parser import HTMLParser
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import page_checks as pc
import schema_check
import seo_audit
from page_checks import Page, finding
from schema_check import Node

IDS: tuple[str, ...] = (
    "schema.timezone", "img.scroll_only", "img.css_background", "schema.logo_small", "video.content_url", "img.preferred_logo",
    "links.paid_unqualified", "schema.availability_mismatch", "event.rescheduled", "title.year_mismatch", "title.language",
    "headings.promo_h1",
)
RENDER_IDS = ("img.scroll_only",)  # decided by the browser only
MARKUP_IDS = ("schema.timezone", "img.css_background", "schema.logo_small", "video.content_url", "schema.availability_mismatch",
              "event.rescheduled", "title.year_mismatch")  # nothing to compare without structured data

EVENTS = frozenset(["Event", "BusinessEvent", "ChildrensEvent", "ComedyEvent", "CourseInstance", "DanceEvent", "EducationEvent", "ExhibitionEvent", "Festival", "FoodEvent", "LiteraryEvent", "MusicEvent", "SaleEvent", "ScreeningEvent", "SocialEvent", "SportsEvent", "TheaterEvent", "VisualArtsEvent"])
_CONTENT = EVENTS | schema_check.ARTICLES | {"Product", "ProductGroup", "Recipe", "HowTo", "VideoObject", "Course"}

# ---------------------------------------------------------------- the page as blocks of text

_VOID = pc._VOID
_BREAKS = pc._BLOCK - {"a", "button", "label", "br"}
_QUIET = frozenset(["script", "style", "noscript", "template", "svg", "title", "select", "textarea"])
_STRUCK = frozenset(["s", "del", "strike"])
_CSS_URL = re.compile(r"background(?:-image)?\s*:[^;}]*?url\(\s*['\"]?([^'\")]+)", re.IGNORECASE)


@dataclass(frozen=True, slots=True, eq=False)
class _Box:
    """An open element. Blocks share the chain of elements around them: a copy for each block would fill the memory."""
    mark: tuple[int, str, str]
    parent: _Box | None


@dataclass
class Block:
    text: str  # struck-out text left out, <br> kept as a line break
    links: list[tuple[dict, str]]
    box: _Box | None  # the element it stands in
    sections: int  # headings h2-h6 between the h1 and this block; -1 = before the h1

    @property
    def boxes(self) -> list[tuple[int, str, str]]:
        """(number, tag, id and class) of every element around it, the outermost first."""
        out, box = [], self.box
        while box:
            out.append(box.mark)
            box = box.parent
        return out[::-1]

    @property
    def folded(self) -> str:
        return schema_check._fold(self.text)

    def inside(self, pattern: re.Pattern, tags: frozenset[str] = frozenset()) -> bool:
        return any(tag in tags or pattern.search(marks) for _, tag, marks in self.boxes)


@dataclass
class _Flow(HTMLParser):
    blocks: list[Block] = field(default_factory=list)
    h1s: list[Block] = field(default_factory=list)
    backgrounds: list[str] = field(default_factory=list)
    css: list[str] = field(default_factory=list)
    pictures: set[str] = field(default_factory=set)
    boxes: list[_Box] = field(default_factory=list)
    open: seo_audit.TagStack = field(default_factory=seo_audit.TagStack)
    linked: set[int] = field(default_factory=set)  # boxes that hold a link
    count: int = 0
    sections: int = -1
    _buf: list[str] = field(default_factory=list)
    _links: list[tuple[dict, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        super().__init__(convert_charrefs=True)

    def handle_starttag(self, tag: str, attrs: list) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in _BREAKS:
            self.flush()
        if tag == "br":
            self._buf.append("\n")
        self.backgrounds += _CSS_URL.findall(a.get("style", ""))
        if tag in ("img", "source"):
            srcset = [part.split()[0] for key in ("srcset", "data-srcset") for part in a.get(key, "").split(",") if part.split()]
            self.pictures.update(v for v in (a.get("src", ""), *(a.get(k, "") for k in pc._LAZY_ATTRS), *srcset) if v)
        if tag == "a" and a.get("href"):
            self._links.append((a, self.get_starttag_text() or "<a>"))
            for number in (b.mark[0] for b in reversed(self.boxes)):
                if number in self.linked:
                    break  # everything around a marked box is marked too
                self.linked.add(number)
        if tag not in _VOID:
            self.count += 1
            self.open.push(tag)
            self.boxes.append(_Box((self.count, tag, f"{a.get('id', '')} {a.get('class', '')}".strip()), self.boxes[-1] if self.boxes else None))

    def handle_endtag(self, tag: str) -> None:
        if tag in _BREAKS:
            self.flush(tag)
        if closed := self.open.close(tag):
            del self.boxes[-len(closed):]

    def handle_data(self, data: str) -> None:
        if "style" in self.open:
            self.css.append(data)
        elif not self.open.any_of(_QUIET | _STRUCK):
            self._buf.append(re.sub(r"\s+", " ", data))

    def flush(self, closing: str = "") -> None:
        text = "\n".join(" ".join(line.split()) for line in "".join(self._buf).split("\n")).strip()
        links, self._buf, self._links = self._links, [], []
        if text or links:
            block = Block(text, links, self.boxes[-1] if self.boxes else None, self.sections)
            self.blocks.append(block)
            if closing == "h1":
                self.h1s.append(block)
        if closing == "h1" and self.sections < 0:
            self.sections = 0
        elif re.fullmatch(r"h[2-6]", closing) and self.sections >= 0:
            self.sections += 1


def flow(page: Page) -> _Flow:
    return page.once("flow", lambda: _read_flow(page.html))


def _read_flow(html: str) -> _Flow:
    f = _Flow()
    f.feed(html)
    f.close()
    f.flush()
    return f


def things(page: Page) -> list[Node]:
    """Every structured data item, JSON-LD and microdata."""
    return page.once("things", lambda: schema_check.read_nodes(page.html))


def _events(page: Page) -> list[Node]:
    return [n for n in things(page) if set(n.types) & EVENTS and n.first("startDate")]


def _only_event(page: Page) -> Node | None:
    """The event of a page about one event; a list of dates cannot be compared with the text."""
    found = _events(page)
    return found[0] if len({str(n.first("startDate")) for n in found}) == 1 else None


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[^\d\s][.!?])\s+|\n", text) if s.strip()]


def _full(page: Page, url: str) -> str:
    return seo_audit.resolve_url(page.url, url.strip()) or ""


def _host(url: str) -> str:
    return (seo_audit.split_url(url).hostname or "").removeprefix("www.")


def _unqualified(page: Page, links: list[tuple[dict, str]]) -> list[str]:
    """Links to other sites without sponsored, nofollow or ugc."""
    own = _host(page.base or page.url)
    out = []
    for a, raw in links:
        host = _host(_full(page, a.get("href", "")))
        if host and host != own and not host.endswith("." + own) and not {"sponsored", "nofollow", "ugc"} & set(a.get("rel", "").lower().split()):
            out.append(raw)
    return out


# ---------------------------------------------------------------- time zone of an event

# countries with one legal time on their whole (mainland) territory: ISO code and names -> zone
_ZONES = {
    "Europe/Warsaw": "pl polska poland polen polland", "Europe/Berlin": "de deutschland germany niemcy thyskaland",
    "Atlantic/Reykjavik": "is island iceland islandia", "Europe/Vienna": "at austria osterreich", "Europe/Zurich": "ch switzerland schweiz szwajcaria sviss",
    "Europe/Prague": "cz czechia czechy tschechien", "Europe/Bratislava": "sk slovakia slowacja slowakei", "Europe/Budapest": "hu hungary wegry ungarn",
    "Europe/Rome": "it italy italia wlochy italien", "Europe/Paris": "fr france francja frankreich frakkland", "Europe/Brussels": "be belgium belgia belgien",
    "Europe/Amsterdam": "nl netherlands holandia niederlande holland", "Europe/Luxembourg": "lu luxembourg luksemburg", "Europe/Copenhagen": "dk denmark danmark dania danemark",
    "Europe/Oslo": "no norway norge norwegia norwegen noregur", "Europe/Stockholm": "se sweden sverige szwecja schweden svithjod",
    "Europe/Helsinki": "fi finland finlandia finnland", "Europe/London": "gb uk england scotland wales anglia", "Europe/Dublin": "ie ireland irlandia irland",
    "Europe/Vilnius": "lt lithuania litwa litauen", "Europe/Riga": "lv latvia lotwa lettland", "Europe/Tallinn": "ee estonia estland",
    "Europe/Bucharest": "ro romania rumunia rumanien", "Europe/Sofia": "bg bulgaria bulgarien", "Europe/Athens": "gr greece grecja griechenland",
    "Europe/Zagreb": "hr croatia chorwacja kroatien", "Europe/Ljubljana": "si slovenia slowenia slowenien", "Asia/Tokyo": "jp japan japonia",
}
_ZONE_OF = {name: zone for zone, names in _ZONES.items() for name in names.split()}
_ZONED = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d)(?::\d\d(?:\.\d+)?)?([+-])(\d\d):?(\d\d)$")


def _country(node: Node) -> str:
    """Country of the place where the event happens; "" when online, missing or given twice."""
    if "Online" in str(node.first("eventAttendanceMode") or ""):
        return ""
    found = set()
    for place in node.props.get("location", []):
        address = place.first("address") if isinstance(place, Node) else None
        country = address.first("addressCountry") if isinstance(address, Node) else None
        found.add(str((country.first("name") if isinstance(country, Node) else country) or ""))
    return found.pop().strip() if len(found) == 1 else ""


def _wrong_offset(value: str, zone: ZoneInfo) -> str:
    """The right offset when the written one never applies there on that day, else ""."""
    m = _ZONED.match(value)
    if not m or m[3] + m[4] == "0000":  # Z and +00:00 name a moment in UTC, which is right anywhere
        return ""
    try:
        local = datetime.fromisoformat(m[1])
    except ValueError:
        return ""
    minutes = int(m[3]) * 60 + int(m[4])
    written = timedelta(minutes=minutes if m[2] == "+" else -minutes)
    right = [local.replace(tzinfo=zone, fold=fold).utcoffset() for fold in (0, 1)]
    if written in right or right[0] is None:
        return ""
    total = int(right[0].total_seconds() // 60)
    return f"{'+' if total >= 0 else '-'}{abs(total) // 60:02d}:{abs(total) % 60:02d}"


def _timezone(page: Page) -> list[dict]:
    wrong: list[str] = []
    for event in _events(page):
        country = _country(event)
        name = _ZONE_OF.get(schema_check._fold(country))
        if not name:
            continue
        try:
            zone = ZoneInfo(name)
        except (ZoneInfoNotFoundError, OSError):
            page.unmeasured["schema.timezone"] = "this computer has no time zone data"
            return []
        offers = [o for o in event.props.get("offers", []) if isinstance(o, Node)]
        for node, keys in [(event, ("startDate", "endDate", "doorTime", "previousStartDate")), *((o, ("validFrom", "validThrough")) for o in offers)]:
            for key in keys:
                value = str(node.first(key) or "")
                if right := _wrong_offset(value, zone):
                    wrong.append(f'"{key}": "{value}" in {country}: that day is {right}')
    wrong = list(dict.fromkeys(wrong))
    if not wrong:
        return []
    return [finding(page, "schema.timezone", "high", f"{len(wrong)} event time(s) with a UTC offset that the country does not use on that date: Google shows a wrong hour",
                    " | ".join(wrong), "G-EVENT-25", "G-EVENT-29")]


# ---------------------------------------------------------------- pictures


def _scroll_only(page: Page) -> list[dict]:
    """Facts of render.mjs: pictures that got no address on load nor in a very tall window (how Google looks at a page)."""
    bad = [i for i in (page.render_facts or {}).get("images_no_src") or [] if i.get("alt", "").strip() and not i.get("chrome")
           and i.get("data_src") not in page.scan.noscript_srcs]
    if not bad:
        return []
    return [finding(page, "img.scroll_only", "high", f"{len(bad)} picture(s) get their address only after a scroll or a click: Google does neither, so it never sees them",
                    f"{bad[0].get('selector', 'img')}: {bad[0]['data_src']}", "G-LAZY-LOADING-03", "G-MOBILE-SITES-MOBILE-FIRST-INDEXING-10")]


def _stem(url: str) -> str:
    """Name of a picture without folder, size, crop and file type: other sizes of one picture are the same picture."""
    name = urllib.parse.unquote(seo_audit.split_url(url).path).rsplit("/", 1)[-1].rsplit(".", 1)[0].lower()
    return re.sub(r"([-_@](\d+x\d+|\d+x|\d{2,4}w?))+$", "", name)


def _styles(page: Page) -> tuple[set[str], list[str]]:
    """-> (full addresses of background pictures, stylesheets that could not be read)"""
    f, unread = flow(page), []
    found = {_full(page, u) for u in f.backgrounds} | {_full(page, u) for css in f.css for u in _CSS_URL.findall(css)}
    for link in page.parser.rel("stylesheet")[:10]:
        url = _full(page, link.get("href", ""))
        if "font" in _host(url):
            continue
        data = page.read_asset(url)
        if data is None:
            unread.append(url)
            continue
        found |= {seo_audit.resolve_url(url, u.strip()) or "" for u in _CSS_URL.findall(data.decode("utf-8", "replace"))}
    return found, unread


def _css_background(page: Page) -> list[dict]:
    named: dict[str, Node] = {}
    for node in things(page):
        if set(node.types) & (_CONTENT | schema_check.ORG_TYPES):
            named |= {_full(page, u): node for key in ("image", "photo") for v in node.props.get(key, []) for u in schema_check._texts(v)}
    shown = flow(page).pictures | {i.get("src", "") for i in (page.render_facts or {}).get("images") or []} | page.scan.noscript_srcs
    stems = {_stem(u) for u in shown}
    missing = {u: n for u, n in named.items() if u and _stem(u) not in stems}
    if not missing:
        return []
    backgrounds, unread = _styles(page)
    paths = {seo_audit.split_url(u).path for u in backgrounds}
    hit = next(((u, n) for u, n in missing.items() if seo_audit.split_url(u).path in paths), None)
    if hit is None:
        if unread:
            page.unmeasured["img.css_background"] = f"stylesheet {seo_audit.shown(unread[0])} could not be read"
        return []
    severity = "high" if set(hit[1].types) & _CONTENT else "medium"
    return [finding(page, "img.css_background", severity, "The picture named in the markup is shown only as a CSS background: Google does not index CSS pictures, use <img>",
                    f"{hit[1].types[0]} image {hit[0]}", "G-GOOGLE-IMAGES-03")]


def own_logos(nodes: list[Node], url: str) -> set[str]:
    """Full addresses of the logos that organizations in the markup name."""
    found = {u for n in nodes if set(n.types) & schema_check.ORG_TYPES for v in n.props.get("logo", []) for u in schema_check._texts(v)}
    return {full for u in found if (full := seo_audit.resolve_url(url, u))}


def _logo_small(page: Page) -> list[dict]:
    out = []
    for url in sorted(own_logos(things(page), page.url)):
        data = page.read_asset(url)
        if data is None:
            page.unmeasured["schema.logo_small"] = f"logo {seo_audit.shown(url)} could not be read"
            continue
        if pc.sniff(data) == "svg":
            continue
        size = pc.image_size(data)
        if size is None:
            page.unmeasured["schema.logo_small"] = f"pixel size of logo {seo_audit.shown(url)} could not be read"
        elif min(size) < 112:
            out.append(finding(page, "schema.logo_small", "high", f"The logo in the markup is {size[0]}x{size[1]} px: Google needs at least 112x112",
                               url, "G-ORGANIZATION-39"))
    return out


_LOGO_FILE = re.compile(r"(^|[-_])logo([-_.]|$)", re.IGNORECASE)


def _named_logo(url: str) -> bool:
    return bool(_LOGO_FILE.search(seo_audit.split_url(url).path.rsplit("/", 1)[-1]))


def _preferred_logo(page: Page) -> list[dict]:
    """A logo as the picture shown for the page. A logo in the article markup that its name gives away is schema.value (schema_check)."""
    here = own_logos(things(page), page.url)
    logos = here | set(page.site_logos)
    content = any(set(n.types) & _CONTENT for n in things(page))
    out = []
    for url in {_full(page, v) for v in page.parser.meta_prop("og:image") if v.strip()}:
        if url in logos or _named_logo(url):
            out.append(finding(page, "img.preferred_logo", "medium" if content else "low", "og:image is the site logo: name a picture that shows what this page is about",
                               url, "G-GOOGLE-IMAGES-17", "G-GOOGLE-DISCOVER-17"))
    for node in things(page):
        images = {_full(page, u) for v in node.props.get("image", []) for u in schema_check._texts(v)} if set(node.types) & schema_check.ARTICLES else set()
        out += [finding(page, "img.preferred_logo", "medium", "The article picture in the markup is the site logo: name a picture that shows what the article is about",
                        url, "G-ARTICLE-18", "G-GOOGLE-IMAGES-17") for url in sorted(images & (logos - here)) if not _named_logo(url)]
    return out


_WATCH_PAGE = re.compile(r"^https?://((www\.|m\.)?youtube\.com/(watch|embed|shorts)|youtu\.be/|(www\.)?vimeo\.com/\d+|(www\.)?(dailymotion|facebook)\.com/)", re.IGNORECASE)


def _content_url(page: Page) -> list[dict]:
    for node in things(page):
        for value in node.props.get("contentUrl", []) if "VideoObject" in node.types else []:
            url = _full(page, str(value))
            if not url:
                continue
            if pc._norm_url(url) == pc._norm_url(page.url):
                what = "the address of this page"
            elif _WATCH_PAGE.search(url) or re.search(r"\.(html?|php|aspx?)$", seo_audit.split_url(url).path, re.IGNORECASE) or _is_html(page.read_asset(url)):
                what = "a web page"
            else:
                continue
            return [finding(page, "video.content_url", "medium", f"contentUrl of the video is {what}, not the video file: Google cannot fetch the video",
                            f'"contentUrl": "{value}"', "G-VIDEO-46")]
    return []


def _is_html(data: bytes | None) -> bool:
    return bool(data and re.match(rb"(\xef\xbb\xbf)?\s*(<!--.*?-->\s*)?<(!doctype html|html)", data[:500], re.IGNORECASE | re.DOTALL))


# ---------------------------------------------------------------- paid placement

# patterns below run on text without diacritics (schema_check._fold)
_PAID = re.compile(
    r"\b(material\w* sponsorowan\w*|(artykul|wpis|tekst|post|akapit|odcinek)\w* sponsorowan\w*|sponsorowan\w* (artykul|wpis|tekst|post|akapit|material)\w*"
    r"|platn\w+ (wspolprac|reklam|promocj)\w*|wspolprac\w+ (platn|reklamow|komercyjn)\w*"
    r"|sponsored (post|content|article|section|paragraph|link|review|placement)|paid (partnership|placement|promotion|post|advertisement)"
    r"|(post|article|video|episode|section|paragraph) (is|was) sponsored"
    r"|bezahlte (anzeige|partnerschaft|werbung|kooperation)|gesponsert\w* (beitrag|artikel|post|inhalt|link)\w*"
    r"|kostad efni|kostud (umfjollun|kynning|faersla|grein)|(faerslan|greinin|umfjollunin|faersla|grein) er kostud|kostad af|greitt samstarf|greidd (auglysing|kynning))\b")
_LABEL = re.compile(r"^\W*(anzeige|werbung|reklama|advertisement|auglysing|sponsored|sponsorowane|gesponsert|kostad)\s*($|[:|\u2013\u2014-])")
_NOT_PAID = re.compile(r"\b(nie|bez|zadn\w+|not|no|never|without|don.t|isn.t|kein\w*|nicht|ohne|ekki|engin\w*|an)\b(\s+\w+){0,3}\s*$")


def _says_paid(text: str) -> bool:
    if _LABEL.search(text):
        return True
    return any(not _NOT_PAID.search(text[max(0, m.start() - 80):m.start()]) for m in _PAID.finditer(text))


_WHOLE = re.compile(r"\b(artykul|wpis|tekst|post|material|odcinek|recenzja|(this )?(article|post|review|story)|(dieser )?(artikel|beitrag)|greinin|faerslan)\b")


def _paid_article(page: Page, blocks: list[Block]) -> list[dict]:
    """The article as a whole is declared paid: its link to the named partner stands in another paragraph."""
    said = next((b for b in blocks if len(b.text.split()) <= 40 and _WHOLE.search(b.folded) and _says_paid(b.folded)), None)
    if not said or not pc._is_article(page):
        return []
    named = {w for w in re.findall(r"[^\W\d_]{4,}", said.folded) if not _PAID.search(w)}
    links = [(raw, link) for b in blocks if not b.inside(_OTHER_ITEMS, frozenset(["nav", "footer", "aside"])) for link in b.links for raw in _unqualified(page, [link])]
    declared = any({"sponsored", "nofollow"} & set(a.get("rel", "").lower().split()) for b in blocks for a, _ in b.links)
    only = not declared and len({seo_audit.split_url(x[1][0]["href"]).netloc for x in links}) == 1
    for raw, (attrs, _) in links:
        host = seo_audit.split_url(attrs["href"]).netloc.lower()
        around = next((b.folded for b in blocks for a, _ in b.links if a is attrs), "")
        if sum(w in host for w in named) or sum(w in around for w in named - {"wspolpracy", "wspolpraca"}) >= 2 or only:
            return [finding(page, "links.paid_unqualified", "medium", "The article says it is paid, but its link to the partner has no rel=\"sponsored\" (or nofollow). Verify that the link leads to the partner",
                            f"{raw} vs: {said.text}", "G-QUALIFY-OUTBOUND-LINKS-02", "G-LINKS-CRAWLABLE-20", "G-SPAM-POLICIES-37")]
    return []


def _paid_links(page: Page) -> list[dict]:
    blocks = flow(page).blocks
    for b in blocks:
        if not _says_paid(b.folded):
            continue
        links = _unqualified(page, b.links)
        inner = b.boxes[-2] if b.boxes and b.boxes[-1][1] in ("p", "span", "strong", "small", "h2", "h3", "h4", "h5", "h6") and len(b.boxes) > 1 else b.boxes[-1] if b.boxes else None
        if not links and inner and len(b.text.split()) <= 6 and inner[1] in ("div", "aside", "section", "li", "figure"):
            around = [x for x in blocks if inner in x.boxes]  # a label above the advert: look at the whole box
            if sum(len(x.text.split()) for x in around) <= 150:
                links = [raw for x in around for raw in _unqualified(page, x.links)]
        if links:
            return [finding(page, "links.paid_unqualified", "medium", "The text says this placement is paid, but its link has no rel=\"sponsored\" (or nofollow). "
                            "Verify that the link belongs to the paid part", f"{links[0]} in: {b.text}", "G-QUALIFY-OUTBOUND-LINKS-02", "G-LINKS-CRAWLABLE-20", "G-SPAM-POLICIES-37")]
    return _paid_article(page, blocks)


# ---------------------------------------------------------------- sold out, moved, other year

_SOLD_OUT = re.compile(
    r"\b(wyprzedan[aeyo]\w*|brak (wolnych )?miejsc|nie ma (juz )?(wolnych )?miejsc|brak w magazynie|(produkt|towar) (jest )?(chwilowo |obecnie )?niedostepny|chwilowo niedostepn\w+"
    r"|(zapisy|rezerwacj[ae]|rejestracja)( \w+){0,3} (sa|jest|zostaly|zostala)?\s*(juz )?(zamkniet|zakonczon)\w+"
    r"|sold out|out of stock|no (places|seats|spots|tickets|spaces) (are )?(left|available|remaining)|fully booked|(registration|booking|bookings) (is |are |has |have )?(now )?(been )?closed"
    r"|ausverkauft|ausgebucht|nicht (mehr )?(lieferbar|vorratig|auf lager)|keine (freien )?platze( mehr)?|anmeldung (ist )?(bereits )?geschlossen"
    r"|uppselt|ekki til a lager|fullbokad|engin (laus )?(saeti|plass)|skraningu (er )?lokid|skraning (er )?lokud)\b")
_IFS = re.compile(r"\b(if|when|once|unless|jesli|jezeli|gdy|kiedy|wenn|falls|sobald|ef|thegar|not|nie sa|nie jest|jeszcze nie|noch nicht|nicht ausverkauft|nicht ausgebucht|ekki uppselt"
                  r"|last|previous|earlier|poprzedni\w*|ubiegl\w*|zeszl\w*|ostatni\w*|letzte\w*|vorig\w*|sidast\w*|often|usually|czesto|zwykle|oft|meist)\b")
_THIS = re.compile(r"\b(this|ten|ta|to|tym|tego|ta edycj\w+|dies\w+|thess\w*|thett\w*)\b")
_OTHER_ITEMS = re.compile(r"related|similar|recommend|upsell|cross-?sell|polecan|podobn|powiazan|ahnlich|carousel|slider|review|opini|comment|komentarz|faq", re.IGNORECASE)
_ASIDE = frozenset(["nav", "footer", "aside", "details", "option"])


def _in_stock(page: Page) -> Node | None:
    """The one product or event of the page whose every offer says InStock."""
    main = [n for n in things(page) if set(n.types) & (EVENTS | {"Product"}) and n.via not in ("isRelatedTo", "isSimilarTo", "itemListElement", "item", "hasVariant")]
    if len({(tuple(n.types), str(n.first("name"))) for n in main}) != 1:
        return None
    offers = [o for o in main[0].props.get("offers", []) if isinstance(o, Node)]
    inner = [x for o in offers for x in o.props.get("offers", []) if isinstance(x, Node)]
    states = {str(o.first("availability") or "").rsplit("/", 1)[-1] for o in inner or offers}
    return main[0] if states == {"InStock"} else None


def _sold_out(page: Page) -> list[dict]:
    item = _in_stock(page)
    if item is None:
        return []
    f, start = flow(page), schema_check._iso(str(item.first("startDate") or ""))
    for b in f.blocks:
        card = next((n for n, tag, _ in reversed(b.boxes) if tag == "li"), None)
        if b.sections < 0 or card in f.linked or b.inside(_OTHER_ITEMS, _ASIDE):
            continue
        for sentence in _sentences(b.text):
            folded = schema_check._fold(sentence)
            if not _SOLD_OUT.search(folded) or _IFS.search(folded):
                continue
            days = {(m, d) for _, m, d in schema_check._dates(sentence)}
            same_day = bool(start and (start.month, start.day) in days)
            if (days and not same_day) or (b.sections > 0 and not same_day and not _THIS.search(folded)):
                continue
            return [finding(page, "schema.availability_mismatch", "medium", "The markup says InStock, the page says it is sold out or closed. Verify which is true and correct the other",
                            f"{item.types[0]} InStock vs: {sentence}", "G-SD-POLICIES-11", "G-EVENT-68" if set(item.types) & EVENTS else "G-MERCHANT-LISTING-84")]
    return []


_DAY = rf"(\d{{1,2}}(st|nd|rd|th)?\.?\s+(of\s+)?({schema_check.MONTH_RE})\b|\d{{1,2}}[./]\d{{1,2}}([./]\d{{2,4}})?|({schema_check.MONTH_RE})\.?\s+\d{{1,2}}\b|\d{{4}}-\d\d-\d\d)"
_TO_DAY = rf"\b(to|until|till|for|on|na|auf|til|jest|is|ist|er)\s*:?\s+((the|den|dzien|dem)\s+)?([^\W\d]+,?\s+)?{_DAY}"
_MOVED = re.compile(
    r"\b(moved|rescheduled|postponed|shifted|new date|przenosimy|przesuwamy|przekladamy|przeniesli\w*|przeniesion\w*|przesunel\w*|przesuniet\w*|przelozyli\w*|przelozon\w*|zmian\w+ terminu|nowy termin|nowa data"
    rf"|verschoben|verlegt|neuer termin|neues datum|frestad|faert|faerdur|faerd|ny dagsetning|ny timasetning)\b[^\n]{{0,90}}?({_TO_DAY}|:\s*{_DAY})"
    rf"|\bauf (den )?([^\W\d]+,?\s+)?{_DAY}[^\n]{{0,30}}\b(verschoben|verlegt)\b")
_MAYBE = re.compile(r"\b(if|can|could|may be|might|jesli|jezeli|gdy|mozna|mozesz|wenn|falls|kann|konnen|ef|haegt|getur)\b")
_WHEN = re.compile(r"^(termin|data|kiedy|date|when|datum|wann|hvenaer|dagsetning)\b[^\n:]{0,20}:\s*(.+)")


def _rescheduled(page: Page) -> list[dict]:
    event = _only_event(page)
    if not event:
        return []
    start = schema_check._iso(str(event.first("startDate")))
    status = str(event.first("eventStatus") or "")
    if not start or re.search(r"Rescheduled|Postponed|Cancelled|MovedOnline", status):
        return []
    marked = f'"startDate": "{event.first("startDate")}", eventStatus: {status.rsplit("/", 1)[-1] or "missing"}'
    blocks = [b for b in flow(page).blocks if not b.inside(_OTHER_ITEMS, frozenset(["nav", "footer"]))]
    for sentence in (s for b in blocks for s in _sentences(b.text)):
        folded = schema_check._fold(sentence)
        if _MOVED.search(folded) and not _MAYBE.search(folded):
            return [finding(page, "event.rescheduled", "medium", "The text says the event was moved to another date, the markup does not (EventRescheduled, previousStartDate, new startDate). "
                            "Verify the date", f"{marked} vs: {sentence}", "G-EVENT-56", "G-EVENT-84", "G-EVENT-51")]
    everywhere = schema_check._dates(" ".join(b.text for b in blocks))
    if not {(start.year, start.month, start.day), (None, start.month, start.day)} & everywhere:
        return []  # the day of the markup is nowhere on the page: schema.not_visible reports it
    for line in (ln for b in blocks for ln in b.text.split("\n")):
        m = _WHEN.match(schema_check._fold(line))
        days = {(mo, d) for _, mo, d in schema_check._dates(m[2])} if m else set()
        numbers = re.findall(r"\b\d{1,2}\b", re.sub(r"\d{1,2}:\d\d", " ", m[2])) if m else []
        if days and (start.month, start.day) not in days and str(start.day) not in {n.lstrip("0") for n in numbers}:
            return [finding(page, "event.rescheduled", "medium", "The date shown for the event is not the startDate of the markup. Verify which one is right",
                            f"{marked} vs: {line}", "G-EVENT-51", "G-SD-POLICIES-11")]
    return []


def _title_year(page: Page) -> list[dict]:
    title = page.parser.title
    seasons = {m[1][:2] + m[2][-2:] for m in re.finditer(r"\b(20\d\d)\s*[-\u2013/]\s*((?:20)?\d\d)\b(?![-/.]\d)", title)}
    years = seasons | set(re.findall(r"\b(20\d\d)\b", re.sub(r"(?i)\b(od|since|seit|síðan|from|est\.?)\s+20\d\d|20\d\d\s*[-\u2013/]\s*(20)?\d\d", " ", title)))
    events = _events(page)
    dated = [*events, *(n for n in things(page) if set(n.types) & {"CourseInstance", "Schedule"})]
    held = {str(v)[:4] for n in dated for key in ("startDate", "endDate") for v in n.props.get(key, []) if re.match(r"20\d\d", str(v))}
    named = " ".join([*(str(n.first("name")) for n in events), *(b.text for b in flow(page).h1s)])
    if not years or not held or years & held or any(y in named for y in years) or (seasons and max(years) > min(held)):  # an edition may keep the year of its name
        return []
    return [finding(page, "title.year_mismatch", "medium", f"The title says {', '.join(sorted(years))}, the dates on the page are in {', '.join(sorted(held))}. Verify the year",
                    title, "G-TITLE-LINK-24")]


# ---------------------------------------------------------------- language of the title, first h1

_SMALL = {  # short words that belong to one of these languages only
    "en": "the and of for with your how our are you best buy near",
    "pl": "z w i na dla oraz jak od po się nie czy za bez przy ze we które",
    "de": "der das und mit für aus von zum zur bei auf ein eine wie den ihre",
    "is": "og í á að með fyrir frá við hjá hvernig þú úr",
}
_SMALL_SETS = {k: frozenset(v.split()) for k, v in _SMALL.items()}


def title_core(title: str, site_name: str) -> list[str]:
    """Words of the title without the site name."""
    parts = [p for p in pc._SEP.split(title) if p.strip()]
    brand = pc._squash(site_name)
    kept = [p for p in parts if pc._squash(p) != brand] or parts
    return re.findall(r"[^\W_]+", " ".join(kept).lower())


def _title_language(page: Page) -> list[dict]:
    body = pc.detect_language(" ".join(t for _, t in page.scan.blocks))
    core = title_core(page.parser.title, page.site_name)
    if not body or len(core) < 3:
        return []
    heads = {w for lvl, t in page.parser.headings if lvl == 1 for w in re.findall(r"[^\W_]+", t.lower())}
    if sum(w in heads for w in core) * 2 >= len(core):
        return []  # the page itself is about something with this name
    own = set(core) & _SMALL_SETS.get(body, frozenset())
    twin = next(((lang, path) for title, lang, path in page.site_titles if lang != body and list(title[:len(core)]) == core
                 and not own and set(core) & _SMALL_SETS.get(lang, frozenset())), None)  # a name alone ("Berlin Food Week") has no language
    if twin:
        found, why = twin[0], f"the same words are the title of {seo_audit.shown(twin[1])} ({twin[0]})"
    else:
        hits = sorted(((len(set(core) & s), k) for k, s in _SMALL_SETS.items() if k != body), reverse=True)
        if body not in _SMALL_SETS or own or hits[0][0] < 2 or hits[1][0]:
            return []
        found, why = hits[0][1], "its short words belong to that language"
    return [finding(page, "title.language", "medium", f"The title reads as '{found}', the page as '{body}'. Verify the title: {why}",
                    page.parser.title, "G-TITLE-LINK-28")]


_PROMO = re.compile(r"(^|[\s_-])(promo\w*|banner|announce\w*|top-?bar|ribbon|sale|notice|newsletter|rabat|pasek|cookie\w*)($|[\s_-])", re.IGNORECASE)


def _promo_h1(page: Page) -> list[dict]:
    h1s = [b for b in flow(page).h1s if b.text]
    if len(h1s) < 2:
        return []
    title = {w[:5] for w in pc.content_words(page.parser.title)}
    shared = [bool(title & {w[:5] for w in pc.content_words(b.text)}) for b in h1s]
    box = h1s[0].inside(_PROMO)
    if not box and (shared[0] or not any(shared[1:])):
        return []
    why = "stands in a promotion block" if box else "shares no word with the title"
    return [finding(page, "headings.promo_h1", "medium", f"{len(h1s)} h1 on the page and the first one {why}: Google may take it as the title link. Verify which one names the page",
                    f"first h1: {h1s[0].text} | next: {h1s[1].text}", "G-TITLE-LINK-12")]


_CHECKS: tuple[Callable[[Page], list[dict]], ...] = (
    _timezone, _scroll_only, _css_background, _logo_small, _preferred_logo, _content_url, _paid_links, _sold_out, _rescheduled,
    _title_year, _title_language, _promo_h1,
)


def check(page: Page) -> list[dict]:
    return [f for run in _CHECKS for f in run(page)]


# ---------------------------------------------------------------- what one page must know about the others


def site_context(pages: Iterable, site_name: str) -> dict:
    """Logos of the whole site and the titles and h1 of every page with its language (read from the text, else the declared one)."""
    logos: set[str] = set()
    titles: list[tuple[tuple[str, ...], str, str]] = []
    for p in pages:
        logos |= own_logos(schema_check.read_nodes(p.html), p.url)
        lang = pc.detect_language(p.parser.visible_text) or (p.parser.lang or "").lower().split("-")[0]
        heads = [p.parser.title, *(t for lvl, t in p.parser.headings if lvl == 1)]
        titles += [(tuple(title_core(t, site_name)), lang, p.path) for t in heads if t and lang]
    return {"site_logos": frozenset(logos), "site_titles": tuple(titles)}
