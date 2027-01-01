#!/usr/bin/env python3
"""Structured data checks (JSON-LD and microdata) for one page. Stdlib only.

API: check_page(html, page_url, props, today=None) -> list[finding dict]
     load_props(path=None) -> dict   (references/schema-props.json; see DESIGN-v3.md "props")
Precision first: when a value cannot be judged, no finding is emitted.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

from seo_audit import split_url

PROPS_FILE = Path(__file__).resolve().parent.parent / "references" / "schema-props.json"
MAX_DEPTH = 60
MAX_NODES = 5000

def _names(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Rule IDs for the checks that do not come from schema-props.json (all exist in references/rules.json).
RULES = {
    "format": ["G-INTRO-STRUCTURED-DATA-10"],
    "price": ["G-PRODUCT-SNIPPET-39"],
    "price_past": ["G-PRODUCT-SNIPPET-44"],
    "currency": ["G-PRODUCT-SNIPPET-42"],
    "rating": ["G-REVIEW-SNIPPET-39", "G-REVIEW-SNIPPET-48"],
    "rating_comma": ["G-REVIEW-SNIPPET-49"],
    "phone_cc": ["G-LOCAL-BUSINESS-42", "G-ORGANIZATION-52"],
    "sale_period": ["G-MERCHANT-LISTING-20"],
    "unknown_type": ["G-SD-POLICIES-24"],
    "not_visible": ["G-SD-POLICIES-13", "G-INTRO-STRUCTURED-DATA-05"],
    "self_serving": ["G-REVIEW-SNIPPET-26"],
    "wrong_Product": ["G-PRODUCT-SNIPPET-13", "G-MERCHANT-LISTING-30"],
    "wrong_Event": ["G-EVENT-14", "G-EVENT-105"],
    "wrong_JobPosting": ["G-JOB-POSTING-33", "G-JOB-POSTING-104"],
    "wrong_Recipe": ["G-SD-POLICIES-22"],
    "crumb_items": ["G-BREADCRUMB-10"],
    "author_name": ["G-ARTICLE-26"],
    "article_logo": ["G-ARTICLE-18", "G-ARTICLE-20"],
}

LOCAL_TYPES = _names("""LocalBusiness AnimalShelter AutomotiveBusiness AutoDealer AutoRepair AutoBodyShop AutoRental
AutoWash GasStation MotorcycleDealer MotorcycleRepair TireShop ChildCare Dentist DryCleaningOrLaundry EmergencyService
FireStation Hospital PoliceStation EmploymentAgency EntertainmentBusiness AmusementPark ArtGallery Casino ComedyClub
MovieTheater NightClub FinancialService AccountingService AutomatedTeller BankOrCreditUnion InsuranceAgency
FoodEstablishment Bakery BarOrPub Brewery CafeOrCoffeeShop Distillery FastFoodRestaurant IceCreamShop Restaurant Winery
GovernmentOffice PostOffice HealthAndBeautyBusiness BeautySalon DaySpa HairSalon HealthClub NailSalon TattooParlor
HomeAndConstructionBusiness Electrician GeneralContractor HVACBusiness HousePainter Locksmith MovingCompany Plumber
RoofingContractor InternetCafe LegalService Attorney Notary Library LodgingBusiness BedAndBreakfast Campground Hostel
Hotel Motel Resort SkiResort MedicalBusiness MedicalClinic Optician Pharmacy Physician ProfessionalService RadioStation
RealEstateAgent RecyclingCenter SelfStorage ShoppingCenter SportsActivityLocation BowlingAlley ExerciseGym GolfCourse
PublicSwimmingPool SportsClub StadiumOrArena TennisComplex Store AutoPartsStore BikeStore BookStore ClothingStore
ComputerStore ConvenienceStore DepartmentStore ElectronicsStore Florist FurnitureStore GardenStore GroceryStore
HardwareStore HobbyShop HomeGoodsStore JewelryStore LiquorStore MensClothingStore MobilePhoneStore MovieRentalStore
MusicStore OfficeEquipmentStore OutletStore PawnShop PetStore ShoeStore SportingGoodsStore TireShop ToyStore
WholesaleStore TelevisionStation TouristInformationCenter TravelAgency""")
ORG_TYPES = LOCAL_TYPES | _names("""Organization Airline Consortium Corporation EducationalOrganization
CollegeOrUniversity ElementarySchool HighSchool MiddleSchool Preschool School GovernmentOrganization LibrarySystem
MedicalOrganization NGO NewsMediaOrganization OnlineBusiness OnlineStore PerformingGroup DanceGroup MusicGroup
TheaterGroup PoliticalParty ResearchOrganization SportsOrganization SportsTeam WorkersUnion""")
KNOWN_TYPES = ORG_TYPES | _names("""Thing Action AggregateOffer AggregateRating AlignmentObject Answer Apartment
ApartmentComplex Article Accommodation AskAction AudioObject Audience BlogPosting Blog Book BookSeries Brand
BreadcrumbList BroadcastEvent BroadcastService BuyAction BusinessAudience BusStation BusStop Car Certification Chapter
City Claim ClaimReview Clip CollectionPage Comment Country ContactPage ContactPoint Course CourseInstance Courthouse
CreativeWork CreativeWorkSeason CreativeWorkSeries DataCatalog DataDownload Dataset DataFeed DataFeedItem
DefinedRegion DefinedTerm DefinedTermSet DiscussionForumPosting Distance Duration EducationalOccupationalCredential
EducationEvent EntryPoint EmployerAggregateRating Episode Event EventVenue FAQPage FinancialProduct GeoCoordinates
GeoCircle GeoShape Game HowTo HowToDirection HowToSection HowToStep HowToSupply HowToTip HowToTool ImageGallery
ImageObject Intangible InteractionCounter ItemList ItemPage JobPosting LearningResource Language ListItem
LocationFeatureSpecification Mass MathSolver MediaGallery MediaObject MemberProgram MemberProgramTier Menu MenuItem
MenuSection MerchantReturnPolicy MobileApplication MonetaryAmount Movie MusicAlbum MusicEvent MusicRecording
NewsArticle NutritionInformation Occupation Offer OfferCatalog OfferShippingDetails OpeningHoursSpecification
Organization Patient PeopleAudience Person Photograph Place PostalAddress Periodical PriceSpecification Product
ProductCollection ProductGroup ProductModel ProfessionalService ProfilePage PronounceableText PropertyValue
PublicationEvent PublicationIssue PublicationVolume QAPage QuantitativeValue Question Quiz Rating ReadAction
Recipe Report Residence Review ScholarlyArticle SearchAction Seek SeekToAction Service ServicePeriod
ShippingDeliveryTime ShippingRateSettings ShippingService ShippingConditions SiteNavigationElement
SoftwareApplication SoftwareSourceCode SolveMathAction SpeakableSpecification SpecialAnnouncement SportsEvent
State SuperEvent TechArticle TouristAttraction TouristDestination TouristTrip Thesis Trip UnitPriceSpecification
UserComments UserInteraction VacationRental VideoGame VideoObject ViewAction VirtualLocation WatchAction WebAPI
WebApplication WebPage WebPageElement WebSite WPHeader WPFooter WPSideBar ReportageNewsArticle OpinionNewsArticle
AnalysisNewsArticle BackgroundNewsArticle ReviewNewsArticle SocialMediaPosting LiveBlogPosting APIReference
AboutPage CheckoutPage SearchResultsPage Suite Room House SingleFamilyResidence CampingPitch Vehicle BusTrip
Flight FlightReservation Reservation Ticket Order Invoice ParcelDelivery Message EmailMessage DeliveryEvent
ExhibitionEvent Festival FoodEvent SaleEvent ScreeningEvent TheaterEvent VisualArtsEvent BusinessEvent ChildrensEvent
ComedyEvent DanceEvent LiteraryEvent SocialEvent Park Museum Zoo Aquarium Beach Church CivicStructure Airport
ParkingFacility Playground LandmarksOrHistoricalBuildings AdministrativeArea Church PlaceOfWorship Mosque Synagogue
Cemetery Crematorium TrainStation SubwayStation Bridge PostalCodeRangeSpecification GeospatialGeometry
NutritionInformation Energy Drug MedicalCondition MedicalWebPage VideoGameSeries RadioSeries TVSeries TVEpisode
TVSeason MovieSeries Painting Sculpture Poster Atlas Map Manuscript Guide Recommendation Statement Quotation
CategoryCode CategoryCodeSet OccupationalExperienceRequirements WarrantyPromise TypeAndQuantityNode
SizeSpecification SizeGroupEnumeration Schedule OrderItem LodgingReservation EventReservation""")

CURRENCIES = _names("""AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP
BYN BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ
GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD
MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR
RON RSD RUB RWF SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH
UGX USD UYU UZS VES VND VUV WST XAF XCD XCG XOF XPF YER ZAR ZMW ZWG BTC ETH XBT""")

DATE_KEYS = _names("""datePublished dateModified dateCreated datePosted uploadDate startDate endDate validFrom
validThrough priceValidUntil previousStartDate expires""")
# entries whose requirements hold wherever the item is nested
GOODS_ONLY = frozenset({"itemCondition", "priceValidUntil"})
ANYWHERE = frozenset({"AggregateRating", "Review", "BreadcrumbList", "VideoObject"})
URL_KEYS = frozenset({"url", "image", "logo", "sameAs", "thumbnailUrl", "contentUrl", "embedUrl"})
PRICE_KEYS = frozenset({"price", "lowPrice", "highPrice"})
ISO_DATE = re.compile(
    r"^(\d{4})-(\d\d)(?:-(\d\d)(?:[T ]([01]\d|2[0-4])(?::?[0-5]\d(?::?[0-6]\d(?:[.,]\d+)?)?)?"
    r"(?:Z|[+-]\d\d(?::?\d\d)?)?)?)?$")
ISO_DURATION = re.compile(r"^P(?!$)(\d+Y)?(\d+M)?(\d+W)?(\d+D)?(T(?=\d)(\d+H)?(\d+M)?(\d+(\.\d+)?S)?)?$")
NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


@dataclass(eq=False)
class Node:
    """One structured data item, from JSON-LD or microdata."""

    types: list[str] = field(default_factory=list)
    props: dict[str, list] = field(default_factory=dict)
    ident: str | None = None
    parent: Node | None = None
    via: str = ""  # property of the parent that holds this node

    def first(self, key: str):
        values = self.props.get(key)
        return values[0] if values else None


def load_props(path: str | Path | None = None) -> dict:
    """Read schema-props.json (or a packet file with a "props" key). Missing file -> {}."""
    target = Path(path) if path else PROPS_FILE
    if not path and not target.exists():
        return {}
    data = json.loads(target.read_text(encoding="utf-8"))
    data = data.get("props", data) if isinstance(data, dict) else {}
    return {k: v for k, v in data.items() if isinstance(v, dict)}


# ---------------------------------------------------------------- extraction


class _Page(HTMLParser):
    """Visible text, JSON-LD blocks and microdata items."""

    VOID = _names("area base br col embed hr img input link meta source track wbr")
    SKIP = frozenset({"script", "style", "noscript", "template", "svg", "head"})
    BLOCK = _names("address article aside br dd div dl dt h1 h2 h3 h4 h5 h6 li main nav p section td th tr")

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.jsonld: list[str] = []
        self.text: list[str] = []
        self.items: list[Node] = []
        self.tel: list[str] = []
        self.scripts = 0
        self._stack: list[tuple[str, Node | None, list | None]] = []  # tag, scope, text capture
        self._open: Counter[str] = Counter()  # open tags by name
        self._scopes: list[Node] = []  # open items, innermost last
        self._captures: list[list[str]] = []  # open properties that still collect text
        self._skip = 0
        self._ld: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "body":
            self._skip = 0
        if tag == "script":
            if a.get("type", "").strip().lower() == "application/ld+json":
                self._ld = []
            else:
                self.scripts += 1
        if tag in self.BLOCK:
            self.text.append(" ")
        if not self._skip:
            self.text.extend(f" {a[k]} " for k in ("alt", "aria-label") if a.get(k))
        if a.get("href", "").startswith("tel:"):
            self.tel.append(a["href"][4:])
        scope, capture = self._microdata(tag, a)
        if tag in self.VOID:
            return
        if tag in self.SKIP:
            self._skip += 1
        self._stack.append((tag, scope, capture))
        self._open[tag] += 1
        if scope is not None:
            self._scopes.append(scope)
        if capture is not None and len(self._captures) < MAX_DEPTH:
            self._captures.append(capture)

    def _microdata(self, tag: str, a: dict) -> tuple[Node | None, list | None]:
        parent = self._scopes[-1] if self._scopes else None
        names = a.get("itemprop", "").split()
        if "itemscope" in a:
            types = [t for t in map(_type_name, a.get("itemtype", "").split()) if t]
            node = Node(types=types, ident=a.get("itemid") or None)
            if parent is not None and names:
                node.parent, node.via = parent, names[0]
                for name in names:
                    parent.props.setdefault(name, []).append(node)
            elif len(self.items) < MAX_NODES:
                self.items.append(node)
            return node, None
        if parent is None or not names:
            return None, None
        attr = {"meta": "content", "a": "href", "link": "href", "area": "href", "img": "src", "video": "src",
                "audio": "src", "source": "src", "iframe": "src", "embed": "src", "object": "data",
                "data": "value", "meter": "value"}.get(tag)
        if "content" in a:
            attr = "content"
        elif tag == "time" and "datetime" in a:
            attr = "datetime"
        slot = [a.get(attr, "")] if attr else [""]
        for name in names:
            parent.props.setdefault(name, []).append(slot)
        return None, None if attr or tag in self.VOID else slot

    def handle_endtag(self, tag):
        if tag == "script" and self._ld is not None:
            self.jsonld.append("".join(self._ld))
            self._ld = None
        if tag in self.BLOCK:
            self.text.append(" ")
        if not self._open[tag]:
            return
        while self._stack:
            name, scope, capture = self._stack.pop()
            self._open[name] -= 1
            if scope is not None:
                self._scopes.pop()
            if capture is not None and self._captures and self._captures[-1] is capture:
                self._captures.pop()
            if name in self.SKIP and self._skip:
                self._skip -= 1
            if name == tag:
                break

    def handle_data(self, data):
        if self._ld is not None:
            self._ld.append(data)
            return
        if self._skip:
            return
        self.text.append(data)
        for capture in self._captures:
            if len(capture[0]) < 20000:
                capture[0] += data


def _type_name(raw) -> str:
    """'https://schema.org/Product' or 'schema:Product' -> 'Product'; other vocabularies -> ''."""
    text = str(raw).strip()
    match = re.match(r"^(?:https?://(?:www\.)?schema\.org/|schema:)(.*)$", text, re.IGNORECASE)
    if match:
        return match[1].strip("/")
    return "" if ":" in text else text


def _from_json(value, parent: Node | None, via: str, out: list[Node], depth: int):
    """JSON-LD value -> Node / scalar / list of them. Appends every node to `out`."""
    if depth > MAX_DEPTH or len(out) >= MAX_NODES:
        return None
    if isinstance(value, list):
        items = [_from_json(v, parent, via, out, depth + 1) for v in value]
        return [x for i in items for x in (i if isinstance(i, list) else [i]) if x is not None]
    if not isinstance(value, dict):
        return value
    if "@value" in value:
        return value["@value"]
    if "@list" in value:
        return _from_json(value["@list"], parent, via, out, depth + 1)
    raw = value.get("@type", [])
    types = [t for t in map(_type_name, raw if isinstance(raw, list) else [raw]) if t]
    ident = value.get("@id") if isinstance(value.get("@id"), str) else None
    node = Node(types=types, ident=ident, parent=parent, via=via)
    out.append(node)
    for key, child in value.items():
        if key == "@graph":
            _from_json(child, None, "", out, depth + 1)
        elif not key.startswith("@"):
            got = _from_json(child, node, key, out, depth + 1)
            node.props[key] = got if isinstance(got, list) else ([] if got is None else [got])
    return node


def _microdata_nodes(items: list[Node]) -> list[Node]:
    out, todo = [], list(items)
    while todo and len(out) < MAX_NODES:
        node = todo.pop(0)
        out.append(node)
        for key, values in node.props.items():
            node.props[key] = [" ".join(v[0].split()) if isinstance(v, list) else v for v in values]
            todo.extend(v for v in node.props[key] if isinstance(v, Node))
    return out


def extract(page: _Page) -> list[Node]:
    """All nodes of the page; @id references are resolved to the defining node."""
    nodes: list[Node] = []
    for raw in page.jsonld:
        try:
            _from_json(json.loads(raw.strip().removeprefix("<!--").removesuffix("-->")), None, "", nodes, 0)
        except (ValueError, RecursionError):
            continue  # seo_audit.py reports schema.jsonld_invalid
    nodes += _microdata_nodes(page.items)
    defined: dict[str, Node] = {}
    for n in nodes:
        if n.ident and (n.types or n.props):
            main = defined.setdefault(n.ident, n)
            if main is not n:
                main.types += [t for t in n.types if t not in main.types]
                for key, values in n.props.items():
                    main.props.setdefault(key, values)
    merged = {id(n) for n in nodes if n.ident in defined and defined[n.ident] is not n}
    for n in nodes:
        for key, values in n.props.items():
            n.props[key] = [defined.get(v.ident, v) if isinstance(v, Node) and v.ident else v for v in values]
    return [n for n in nodes if id(n) not in merged and (n.types or n.props)]


# ---------------------------------------------------------------- helpers


class _Ctx:
    def __init__(self, page: _Page, url: str, today: dt.date) -> None:
        self.url, self.today = url, today
        parts = urlsplit(url)
        self.host = (parts.hostname or "").removeprefix("www.")
        self.path = parts.path or "/"
        self.findings: list[dict] = []
        self._seen: dict[tuple, dict] = {}
        self.text = " ".join("".join(page.text).split())
        self.tel = page.tel
        self.thin = len(self.text.split()) < 30 and page.scripts > 0

    def add(self, check: str, severity: str, message: str, evidence, rules: list[str], prop: str = "") -> None:
        """One finding per (check, property or message, evidence); a repeat only adds its rule IDs."""
        key = (check, prop or message, str(evidence)[:200])
        if key in self._seen:
            known = self._seen[key]["rules"]
            known += [r for r in rules if r not in known]
            return
        self._seen[key] = finding = {}
        finding.update({"id": check, "severity": severity, "page": self.path, "message": message,
                              "evidence": str(evidence)[:200], "rules": list(rules)})
        self.findings.append(finding)


def _texts(value) -> list[str]:
    """Scalar strings of a value; for a node its url/contentUrl/name."""
    if isinstance(value, Node):
        value = value.first("url") or value.first("contentUrl") or value.first("name")
    if isinstance(value, bool) or value is None or isinstance(value, Node):
        return []
    return [str(value).strip()]


def _is_type(node: Node, group) -> bool:
    return any(t in group for t in node.types)


def _iso(value: str) -> dt.date | None:
    match = ISO_DATE.match(value)
    if not match:
        return None
    try:
        return dt.date(int(match[1]), int(match[2]), int(match[3] or 1))
    except ValueError:
        return None


def _num(value: str) -> float | None:
    text = value.strip()
    return float(text) if NUMBER.match(text) else None


def _absolute(value: str) -> bool:
    return bool(re.match(r"^(https?://[^\s/]+|data:|mailto:|tel:|urn:)", value, re.IGNORECASE))


# ---------------------------------------------------------------- props driven checks


def _entries_for(type_name: str, props: dict) -> list[tuple[str, dict]]:
    """The type's own entry plus every entry that lists it as a subtype."""
    return [(k, e) for k, e in props.items()
            if k == type_name or type_name in e.get("subtypes", []) or (k == "LocalBusiness" and type_name in LOCAL_TYPES)]


def _top(node: Node) -> bool:
    """Not nested, or the main entity of a page node."""
    return node.parent is None or (node.via == "mainEntity" and node.parent.parent is None)


def _nested_match(node: Node, entry: dict, props: dict) -> bool:
    if node.parent is None:
        return False
    parents = set(node.parent.types)
    for name in node.parent.types:
        parents |= {k for k, _ in _entries_for(name, props)}
    return bool(parents & set(entry.get("nested_in", [])))


def _state(node: Node, path: str) -> tuple[str, list]:
    """(state, values) of a dotted path: ok, missing, noparent, or unknown (parent is plain text)."""
    current, parts = [node], path.split(".")
    for i, part in enumerate(parts):
        found: list = []
        for n in current:
            got = [v for v in n.props.get(part, []) if v not in ("", None)]
            if not got:
                return "missing" if i == len(parts) - 1 else "noparent", []
            found += got
        if i == len(parts) - 1:
            return "ok", found
        current = [v for v in found if isinstance(v, Node) and v.types[:1] != ["AggregateOffer"]]
        if not current:
            break
    return "unknown", []


def _expect_ok(value, expect: str, props: dict) -> bool:
    kind, _, arg = expect.partition(":")
    if kind == "type":
        if not isinstance(value, Node) or not value.types:
            return True
        allowed = set(arg.split(","))
        for name in list(allowed):
            allowed |= set(props.get(name, {}).get("subtypes", []))
            allowed |= ORG_TYPES if name == "Organization" else LOCAL_TYPES if name == "LocalBusiness" else set()
        return bool(allowed & set(value.types))
    if isinstance(value, bool):
        return kind in ("boolean", "any", "text")
    if isinstance(value, Node):
        return kind not in ("number", "integer", "boolean", "date", "datetime", "duration")
    text = str(value).strip()
    if kind in ("url", "image"):
        return _absolute(text)
    if kind in ("date", "datetime"):
        return _iso(text) is not None
    if kind == "duration":
        return bool(ISO_DURATION.match(text))
    if kind in ("number", "integer"):
        return bool(re.match(r"^-?\d+$" if kind == "integer" else NUMBER, text))
    if kind == "boolean":
        return text.lower().rsplit("/", 1)[-1] in ("true", "false")
    if kind == "enum":
        return text.rsplit("/", 1)[-1].lower() in {a.strip().rsplit("/", 1)[-1].lower() for a in arg.split(",")}
    return True


def _test_ok(text: str, test: str, today: dt.date) -> bool:
    kind, _, arg = test.partition(":")
    if kind == "max_len":
        return len(text) <= int(arg)
    if kind in ("min", "max"):
        number = _num(text)
        return number is None or (number >= float(arg) if kind == "min" else number <= float(arg))
    if kind == "regex":
        return bool(re.search(arg, text))
    if kind == "enum":
        return _expect_ok(text, test, {})
    if kind == "iso8601":
        return _iso(text) is not None or bool(ISO_DURATION.match(text))
    if kind == "not_future":
        date = _iso(text)
        return date is None or date <= today + dt.timedelta(days=1)
    patterns = {"country": r"^[A-Z]{2,3}$", "language": r"^[a-z]{2,3}([-_][A-Za-z0-9]{2,8})*$"}
    if kind == "absolute_url":
        return _absolute(text)
    if kind == "currency":
        return text in CURRENCIES
    return kind not in patterns or bool(re.match(patterns[kind], text))


def _founding_year(path: str, value: object) -> bool:
    """A company may know only the year it was founded: ISO 8601 allows a bare year."""
    return path.rsplit(".", 1)[-1] == "foundingDate" and bool(re.fullmatch(r"(1\d|20)\d\d", str(value).strip()))


def _check_formats(ctx: _Ctx, node: Node, name: str, entry: dict, props: dict) -> None:
    for level in ("required", "recommended"):
        for path, spec in entry.get(level, {}).items():
            expect = spec.get("expect", "any")
            for value in _state(node, path)[1]:
                if not _expect_ok(value, expect, props) and not _founding_year(path, value):
                    shown = value.types if isinstance(value, Node) else value
                    ctx.add("schema.value", "medium", f"{name}.{path}: expected {expect}", shown,
                            spec.get("rules", []), path.split(".")[-1])
    for rule in entry.get("values", []):
        path = rule.get("prop", "")
        for value in _state(node, path)[1]:
            test = rule.get("test", "")
            # a nested object has no format of its own; only its URL can be tested
            if isinstance(value, Node) and test != "absolute_url":
                continue
            for text in _texts(value):
                if not _test_ok(text, test, ctx.today) and not _founding_year(path, text):
                    ctx.add("schema.value", rule.get("severity", "medium"),
                            f"{name}.{path}: fails {test}", text, rule.get("rules", []), path.split(".")[-1])


def _missing(node: Node, entry: dict, level: str) -> list[tuple[str, list[str]]]:
    """(property, rules) pairs of one level that the node lacks."""
    out = []
    listed = entry.get(level, {})
    for path, spec in listed.items():
        if node.parent is not None and path == "itemReviewed":
            continue  # implied by nesting
        state = _state(node, path)[0]
        parts = path.split(".")
        parent_listed = any(".".join(parts[:i]) in listed for i in range(1, len(parts)))
        # a sub-property of an absent optional object is only a suggestion, never a requirement
        if state == "missing" or (state == "noparent" and level == "recommended" and not parent_listed):
            out.append((path, spec.get("rules", [])))
    for group in entry.get("one_of", []):
        if group.get("level", "required") != level:
            continue
        states = {_state(node, p)[0] for p in group.get("props", [])}
        if "missing" in states and states <= {"missing", "noparent"}:
            out.append(("one of " + "/".join(group.get("props", [])), group.get("rules", [])))
    return out


def _check_node_type(ctx: _Ctx, node: Node, type_name: str, hit: tuple[str, dict], props: dict) -> dict:
    """Required and format findings for one entry; returns the missing recommended properties."""
    name, entry = hit
    nested = _nested_match(node, entry, props)
    anywhere = name in ANYWHERE and node.via != "itemReviewed"
    if not (_top(node) or nested or anywhere):
        return {}
    label = str(node.first("name") or node.first("headline") or node.ident or "")
    for path, rules in _missing(node, entry, "required"):
        ctx.add("schema.required", "high", f"{type_name}: missing required {path}",
                f"{type_name} {label}".strip(), rules)
    _check_formats(ctx, node, name, entry, props)
    missing = dict(_missing(node, entry, "recommended")) if _top(node) or nested else {}
    if name == "Offer" and node.parent and not set(node.parent.types) & {"Product", "ProductGroup"}:
        missing = {k: v for k, v in missing.items() if k not in GOODS_ONLY}  # a seat at a workshop has no condition
    return missing


def check_props(ctx: _Ctx, nodes: list[Node], props: dict) -> None:
    recommended: dict[str, dict[str, list[str]]] = {}
    for node in nodes:
        done = set()
        for type_name in node.types:
            for hit in _entries_for(type_name, props):
                if hit[0] not in done:
                    done.add(hit[0])
                    missing = _check_node_type(ctx, node, type_name, hit, props)
                    if missing:
                        recommended.setdefault(type_name, {}).update(missing)
    for type_name, missing in recommended.items():
        rules = sorted({r for group in missing.values() for r in group})
        names = sorted(missing)
        more = f" and {len(names) - 6} more" if len(names) > 6 else ""
        ctx.add("schema.recommended", "low", f"{type_name}: missing recommended {', '.join(names[:6])}{more}",
                type_name, rules)


# ---------------------------------------------------------------- generic value checks


def _check_rating(ctx: _Ctx, node: Node) -> None:
    raw = next(iter(_texts(node.first("ratingValue"))), None)
    if raw is None:
        return
    if re.match(r"^-?\d+,\d+$", raw):
        ctx.add("schema.value", "medium", "ratingValue uses a decimal comma", raw, RULES["rating_comma"],
                "ratingValue")
        return
    bounds = []
    for key, default in (("worstRating", 1.0), ("bestRating", 5.0)):
        given = next(iter(_texts(node.first(key))), None)
        bounds.append(default if given is None else _num(given))
    value = _num(raw)
    if value is None or None in bounds:
        return  # fractions and percentages imply their own scale
    low, high = bounds
    if low >= high or not low <= value <= high:
        ctx.add("schema.value", "high", f"ratingValue {raw} is outside worstRating..bestRating ({low:g}..{high:g})",
                raw, RULES["rating"], "ratingValue")


def _scalar_problem(ctx: _Ctx, key: str, text: str) -> tuple[str, str] | None:
    """(message, RULES key) when a date, URL, price or currency value is wrong."""
    if key in DATE_KEYS and text and not _iso(text):
        return "not an ISO 8601 date", "format"
    if key in URL_KEYS and text and not _absolute(text) and not text.startswith("#"):
        return "relative or invalid URL", "format"
    if key in PRICE_KEYS and _num(text) is None:
        return "must be a plain number (dot decimal, no currency or spaces)", "price"
    if key in ("priceCurrency", "salaryCurrency") and text not in CURRENCIES:
        return "not an ISO 4217 code", "currency"
    if key == "priceValidUntil" and (_iso(text) or ctx.today) < ctx.today:
        return "date is in the past", "price_past"
    return None


def _check_scalar(ctx: _Ctx, node: Node, key: str, text: str) -> None:
    label = f"{next((t for t in node.types if t in KNOWN_TYPES), 'item')}.{key}"  # a made-up type is a word of the site, not ours
    problem = _scalar_problem(ctx, key, text)
    if problem:
        ctx.add("schema.value", "medium", f"{label}: {problem[0]}", text, RULES[problem[1]], key)
    elif key == "telephone":
        _check_phone(ctx, node, label, text)


def _check_phone(ctx: _Ctx, node: Node, label: str, text: str) -> None:
    digits = re.sub(r"\D", "", text)
    if not re.match(r"^\+?[\d\s().\-/]+((ext\.?|x)\s*\d+)?$", text, re.IGNORECASE) or not 5 <= len(digits) <= 18:
        ctx.add("schema.value", "medium", f"{label}: malformed phone number", text, RULES["phone_cc"], "telephone")
    elif _is_type(node, ORG_TYPES) and not text.startswith(("+", "00")):
        ctx.add("schema.value", "low", f"{label}: no country code", text, RULES["phone_cc"], "telephone")


def check_values(ctx: _Ctx, nodes: list[Node]) -> None:
    for node in nodes:
        for key, values in node.props.items():
            for value in values:
                if not isinstance(value, (Node, bool)) and value is not None:
                    _check_scalar(ctx, node, key, str(value).strip())
        _check_rating(ctx, node)
        for start_key, end_key in (("startDate", "endDate"), ("validFrom", "validThrough"),
                                   ("validFrom", "priceValidUntil")):
            start, end = str(node.first(start_key) or ""), str(node.first(end_key) or "")
            first, last = _iso(start), _iso(end)
            same_day_times = first == last and "T" in start and "T" in end and start[10:] > end[10:] \
                and start[19:] == end[19:]
            if first and last and len(end) >= 10 and (last < first or same_day_times):
                rules = RULES["format"] if start_key == "startDate" else RULES["sale_period"]
                ctx.add("schema.value", "medium", f"{end_key} is before {start_key}", f"{start} > {end}", rules)


def check_types(ctx: _Ctx, nodes: list[Node]) -> None:
    lower = {t.lower(): t for t in KNOWN_TYPES}
    for node in nodes:
        for name in node.types:
            if name in KNOWN_TYPES:
                continue
            near = [lower[name.lower()]] if name.lower() in lower else \
                difflib.get_close_matches(name, KNOWN_TYPES, n=1, cutoff=0.88)
            if near:
                ctx.add("schema.unknown_type", "medium",
                        f"Unknown schema.org type {name!r}; did you mean {near[0]}?", name, RULES["unknown_type"])


# ---------------------------------------------------------------- markup vs visible text

def fold(text: str) -> str:
    """Lower case without diacritics (also Polish l and Icelandic letters)."""
    text = text.lower().translate(str.maketrans({"ł": "l", "ð": "d", "þ": "th", "æ": "ae", "ø": "o", "ß": "ss"}))
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


_fold = fold  # the name other modules use
_MONTH_WORDS = (
    "january jan stycznia styczeń sty januar janúar", "february feb lutego luty lut februar februarar febrúar",
    "march mar marca marzec mars", "april apr kwietnia kwiecień kwi apríl", "may maja maj mai maí",
    "june jun czerwca czerwiec cze juni júní", "july jul lipca lipiec lip juli júlí",
    "august aug sierpnia sierpień sie agust ágúst", "september sep sept września wrzesień wrz",
    "october oct października październik paź oktober okt október", "november nov listopada listopad lis novem nóvember",
    "december dec grudnia grudzień gru desember des dezember dez")
MONTHS = {fold(w): i for i, line in enumerate(_MONTH_WORDS, 1) for w in line.split()}  # folded name -> number
MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))
# the same names as they are written, for text that is not folded; look the match up as MONTHS[fold(word)]
MONTH_AS_WRITTEN_RE = "|".join(sorted({*MONTHS, *" ".join(_MONTH_WORDS).split()}, key=len, reverse=True))


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _fold(text))


def _numbers(text: str) -> set[float]:
    """Every number in the text under each plausible reading of its separators."""
    out: set[float] = set()
    for raw in re.findall(r"\d+(?:[ \u00a0\u202f.,'’]\d{3})*(?:[.,]\d+)?|\d+", text):
        compact = re.sub(r"[ \u00a0\u202f'’]", "", raw)
        readings = [compact.replace(",", "."), compact.replace(".", "").replace(",", "."), compact.replace(",", "")]
        readings += re.findall(r"\d+(?:[.,]\d+)?", raw)
        for reading in readings:
            number = _num(reading.replace(",", "."))
            if number is not None:
                out.add(number)
    return out


def _dates(text: str) -> set[tuple[int | None, int, int]]:
    """(year or None, month, day) found in EN/PL/IS/numeric writing."""
    folded, out = _fold(text), set()
    for y, m, d in re.findall(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", folded):
        out.add((int(y), int(m), int(d)))
    for a, b, y in re.findall(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d\d)\b", folded):
        year = int(y) + (2000 if len(y) == 2 else 0)
        out |= {(year, int(b), int(a)), (year, int(a), int(b))}
    day_first = rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\.?\s+(?:of\s+)?({MONTH_RE})\b\.?,?\s*(\d{{4}})?"
    for d, month, y in re.findall(day_first, folded):
        out.add((int(y) if y else None, MONTHS[month], int(d)))
    month_first = rf"\b({MONTH_RE})\b\.?\s+(\d{{1,2}})(?!\d)(?:st|nd|rd|th)?,?\s*(\d{{4}})?"
    for month, d, y in re.findall(month_first, folded):
        out.add((int(y) if y else None, MONTHS[month], int(d)))
    return out


class _Visible:
    """Matchers against the visible text."""

    def __init__(self, ctx: _Ctx) -> None:
        self.words = set(_tokens(ctx.text))
        self.joined = " " + " ".join(_tokens(ctx.text)) + " "
        self.squashed = self.joined.replace(" ", "")
        self.numbers = _numbers(ctx.text)
        self.dates = _dates(ctx.text)
        runs = re.findall(r"\+?\d[\d\s().\-/]{4,}\d", ctx.text) + ctx.tel
        self.phones = [re.sub(r"\D", "", r) for r in runs]

    def words_present(self, value: str, share: float = 0.6, ignore: tuple = ()) -> bool:
        tokens = [t for t in _tokens(value) if t not in ignore]
        if not tokens or not value.isprintable() or "".join(tokens) in self.squashed:
            return True
        return sum(t in self.words for t in tokens) / len(tokens) >= share

    def passage(self, value: str) -> bool:
        tokens = _tokens(re.sub(r"<[^<>]*>", " ", value))
        if len(tokens) < 6:
            return self.words_present(" ".join(tokens), 0.5)
        grams = [" " + " ".join(tokens[i:i + 3]) + " " for i in range(len(tokens) - 2)]
        return sum(g in self.joined for g in grams) / len(grams) >= 0.3

    def number(self, value: str) -> bool:
        number = _num(value)
        if not number:  # unparsable (reported as schema.value) or zero ("free")
            return True
        return number in self.numbers or (number % 1 != 0 and round(number, 1) in self.numbers)

    def phone(self, value: str) -> bool:
        digits = re.sub(r"\D", "", value)
        return len(digits) < 7 or any(digits[-7:] in p for p in self.phones)

    def date(self, value: str) -> bool:
        date = _iso(value)
        if not date or len(value) < 10 or not any(y for y, _, _ in self.dates):
            return True  # the page shows no full date that could be compared
        return bool({(date.year, date.month, date.day), (None, date.month, date.day)} & self.dates)


NAMED = ORG_TYPES - {"Organization"} | {"Product", "Recipe", "Event", "Book", "Movie", "Course", "ProductGroup"}
ARTICLES = {"Article", "NewsArticle", "BlogPosting"}


def _claims(node: Node, visible: _Visible):
    """(label, severity, value, is visible) for every fact of the node that a reader must see."""
    def each(key):
        for value in node.props.get(key, []):
            if not isinstance(value, (Node, bool)) and str(value).strip():
                yield str(value).strip()

    for key in ("price", "lowPrice", "highPrice"):
        if _is_type(node, {"Offer", "AggregateOffer", "UnitPriceSpecification"}):
            yield from (("price", "high", v, visible.number(v)) for v in each(key))
    if _is_type(node, {"AggregateRating", "Rating"}):
        yield from (("rating value", "high", v, visible.number(v)) for v in each("ratingValue"))
        for key in ("reviewCount", "ratingCount"):
            yield from (("review count", "high", v, visible.number(v)) for v in each(key))
    if _is_type(node, {"PostalAddress"}):
        street = ("ul", "ulica", "al", "aleja", "st", "street", "road", "rd", "avenue", "ave")
        yield from (("address", "medium", v, visible.words_present(v, 0.5, street)) for v in each("streetAddress"))
        yield from (("postal code", "medium", v, visible.words_present(v, 1.0)) for v in each("postalCode"))
    yield from (("phone", "medium", v, visible.phone(v)) for v in each("telephone"))
    if _is_type(node, NAMED):
        other = any(visible.words_present(v) for v in each("alternateName"))  # the page shows the name in its own language
        yield from (("name", "medium", v, other or visible.words_present(v)) for v in each("name"))
    if _is_type(node, {"JobPosting"}):
        yield from (("name", "medium", v, visible.words_present(v)) for v in each("title"))
        yield from (("date", "medium", v, visible.date(v)) for v in each("datePosted"))
    if _is_type(node, {"Person"}) and node.via == "author":
        yield from (("author", "medium", v, visible.words_present(v, 0.5)) for v in each("name"))
    if _is_type(node, ARTICLES):
        modified = any(visible.date(str(v)) for v in node.props.get("dateModified", []))
        yield from (("date", "medium", v, visible.date(v) or modified) for v in each("datePublished"))
    if _is_type(node, {"Event"}):
        yield from (("date", "medium", v, visible.date(v)) for v in each("startDate"))
    if _is_type(node, {"Answer"}) and node.parent and _is_type(node.parent, {"Question"}):
        yield from (("FAQ answer", "medium", v, visible.passage(v)) for v in each("text"))


def check_visible(ctx: _Ctx, nodes: list[Node]) -> None:
    if ctx.thin:
        return  # text is probably rendered by JavaScript: cannot decide
    visible = _Visible(ctx)
    for node in nodes:
        for label, severity, value, shown in _claims(node, visible):
            if not shown:
                ctx.add("schema.not_visible", severity, f"Marked-up {label} is not in the visible page text",
                        value, RULES["not_visible"])


# ---------------------------------------------------------------- page level policy checks


def _own(ctx: _Ctx, node: Node) -> bool:
    url = next(iter(_texts(node.first("url"))), "")
    host = (split_url(url).hostname or "").removeprefix("www.") if url else ""
    return not host or host == ctx.host


def check_self_serving(ctx: _Ctx, nodes: list[Node]) -> None:
    orgs = [n for n in nodes if _is_type(n, ORG_TYPES)]
    rated = [n for n in orgs if (n.props.get("review") or n.props.get("aggregateRating")) and _own(ctx, n)]
    names = {_fold(str(n.first("name") or "")) for n in rated}
    if len(names) != 1:
        return  # several rated businesses on one page: a directory, not the site itself
    node = rated[0]
    ctx.add("schema.self_serving_review", "medium",
            f"{node.types[0]} rates itself on its own site: no review stars for LocalBusiness/Organization",
            str(node.first("name") or node.types[0]), RULES["self_serving"])


def _listed(node: Node) -> bool:
    """Main entity: top level, or a member of an ItemList."""
    parent = node.parent
    if parent is None or (node.via in ("mainEntity", "item") and parent.parent is None):
        return True
    return node.via in ("item", "itemListElement") and _is_type(parent, {"ItemList", "ListItem"})


def check_wrong_page(ctx: _Ctx, nodes: list[Node]) -> None:
    for kind in ("Product", "Recipe", "JobPosting", "Event"):
        key = "title" if kind == "JobPosting" else "name"
        names = []
        for node in nodes:
            is_kind = kind in node.types or (kind == "Event" and any(t.endswith("Event") for t in node.types))
            name = str(node.first(key) or "")
            if is_kind and name and _listed(node) and name not in names:
                names.append(name)
        if len(names) < 2:
            continue
        common = set(_tokens(names[0]))
        for name in names[1:]:
            common &= set(_tokens(name))
        if kind == "Product" and common:
            continue  # probably variants of one product
        ctx.add("schema.wrong_page", "medium",
                f"{len(names)} unrelated {kind} items on one page: mark up only on each item's own page",
                " | ".join(names[:4]), RULES[f"wrong_{kind}"])


_ROLE = re.compile(r"\b(mgr|inż|dr|prof|lek|mistrz|ekspert(ka)?|redaktor(ka)?|autor(ka)?|właściciel(ka)?|specjalist(a|ka)|prezes|dyrektor|"
                   r"owner|founder|ceo|editor|expert|author|written by|posted by|manager)\b", re.IGNORECASE)


def check_quality(ctx: _Ctx, nodes: list[Node]) -> None:
    """Google's own notes on three properties: a breadcrumb of one step, a job title in the author's name, a logo as the picture."""
    logos = {u for n in nodes for v in n.props.get("logo", []) for u in _texts(v)}
    for node in nodes:
        if _is_type(node, {"BreadcrumbList"}) and len(node.props.get("itemListElement", [])) == 1:
            step = node.first("itemListElement")
            ctx.add("schema.value", "medium", "BreadcrumbList needs at least two steps, here is one",
                    str(step.first("name") if isinstance(step, Node) else step), RULES["crumb_items"])
        if not _is_type(node, ARTICLES):
            continue
        for author in node.props.get("author", []):
            name = str(author.first("name") or "") if isinstance(author, Node) and _is_type(author, {"Person"}) else ""
            if _ROLE.search(name):
                ctx.add("schema.value", "low", "author.name holds more than the name: job title goes to jobTitle, company to publisher",
                        name, RULES["author_name"])
        for picture in (u for v in node.props.get("image", []) for u in _texts(v)):
            if picture in logos or re.search(r"(^|[-_/])logo([-_.]|$)", split_url(picture).path.rsplit("/", 1)[-1], re.IGNORECASE):
                ctx.add("schema.value", "low", "The picture of the article is a logo: give a picture that shows what the article is about",
                        picture, RULES["article_logo"])


def read_nodes(html: str) -> list[Node]:
    """Every item of the page, JSON-LD and microdata."""
    page = _Page()
    page.feed(html)
    page.close()
    return extract(page)


def positions(html: str) -> list[tuple[str, list[str]]]:
    """(type, positions in order) of every breadcrumb trail and list, from JSON-LD and microdata."""
    return [("BreadcrumbList" if _is_type(n, {"BreadcrumbList"}) else "ItemList",
             [str(i.first("position") or "") if i.first("position") != 0 else "0" for i in n.props.get("itemListElement", []) if isinstance(i, Node)])
            for n in read_nodes(html) if _is_type(n, {"BreadcrumbList", "ItemList"})]


def check_page(html: str, page_url: str, props: dict, today: dt.date | None = None) -> list[dict]:
    """All schema.* findings of one page."""
    page = _Page()
    page.feed(html)
    page.close()
    nodes = extract(page)
    if not nodes:
        return []
    ctx = _Ctx(page, page_url, today or dt.datetime.now(tz=dt.UTC).date())
    check_props(ctx, nodes, props)
    check_values(ctx, nodes)
    check_types(ctx, nodes)
    check_visible(ctx, nodes)
    check_self_serving(ctx, nodes)
    check_wrong_page(ctx, nodes)
    check_quality(ctx, nodes)
    return ctx.findings
