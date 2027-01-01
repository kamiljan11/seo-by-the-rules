# Technical SEO rules (Google + Bing + standards)

Each line: rule -> source ID (`sources.md`). Script check id in `backticks` where automated. Full extracts: `research/A-google.md`, `research/C-bing-standards-ai.md`.

## Minimum to be eligible at all (G-TECH)

1. Googlebot not blocked (robots.txt, login, WAF) `robots.googlebot_blocked`, `ai.waf_block`.
2. Page returns HTTP 200 `http.status`.
3. Indexable content: supported file type, no spam violation, no `noindex` `meta.noindex`, `http.x_robots_noindex`.
Meeting these guarantees nothing (G-ESSENTIALS).

## robots.txt (RFC9309, G-ROBOTS)

- One file per scheme+host+port at `/robots.txt`, UTF-8; Google parses 500 KiB `robots.size`.
- Named group replaces `*` entirely (no inheritance); same-name groups merge; longest match wins, tie -> Allow. Script implements this (`Robots` class).
- Status: 4xx (except 429) = allow all; 5xx/429 = Google stops crawling 12 h, then last good copy up to 30 days `robots.5xx`.
- Fields Google supports: user-agent, allow, disallow, sitemap. `crawl-delay` ignored by Google (Bing, ClaudeBot, CCBot honour it) `robots.crawl_delay`. `Noindex:` unsupported `robots.noindex_rule`.
- robots.txt controls crawling, not indexing: a blocked URL can still be indexed without snippet; to remove use `noindex` on a crawlable page (G-ROBOTS, G-ROBOTSMETA).
- Never block CSS/JS needed for rendering (G-ROBOTS, G-STARTER).
- Robots.txt is a request, not security: private content behind login (C §6.2, CF-PPLX).

## Indexing controls (G-ROBOTSMETA)

- `noindex`, `nofollow`, `none`, `nosnippet`, `max-snippet`, `max-image-preview`, `max-video-preview`, `noimageindex`, `notranslate`, `unavailable_after`, `indexifembedded` (only with noindex); `data-nosnippet` attribute (don't toggle it with JS). Most restrictive wins on conflict.
- `noarchive`, `nocache` ignored by Google; Bing uses them for Copilot until 2027-03-01 (BING-AIPREF) `meta.noarchive_nocache`.
- `noindex` in raw HTML blocks rendering: JS cannot remove it later (G-JS).

## Canonicals and duplicates (G-CANONICAL, RFC6596)

- Signal strength: redirect > rel=canonical > sitemap; signals add up. Use self-canonical, absolute URL, one method, link internally to the canonical `canonical.*`.
- Don't use robots.txt, noindex or Removals for canonicalisation; no canonical to `#fragment`.
- Canonical with hreflang points to the same-language page. Google may pick another canonical: check URL Inspection (G-GSC).
- Syndication partners: noindex on their side, not canonical (G-CANONICAL troubleshooting).

## HTTP and redirects (G-HTTP, G-REDIRECTS, RFC9110)

- 301/308 = strong signal (permanent), 302/303/307 = weak `http.temp_redirect`. Server-side preferred; JS redirect last resort. Google follows up to 10 hops; aim ≤3 `http.redirect_chain`.
- 4xx (not 429) -> URL dropped; 429/5xx/timeouts slow crawling, persistent -> drop. Don't use 401/403 for rate limiting.
- Deleted pages: 404/410 is fine; don't mass-redirect to home (soft 404) (G-REDIRECTS, G-HTTP).
- Bing: 302 only for very short moves (<2 days) (BING-WMG).
- Googlebot processes the first 2 MB of HTML (each CSS/JS resource too; PDF 64 MB) `http.over_2mb` (G-GOOGLEBOT).
- HTTPS everywhere `http.no_https`, no mixed content `http.mixed_content` (G-PAGEEXP).

## Sitemaps (SITEMAPS, G-SITEMAP, INDEXNOW)

- ≤50,000 URLs and ≤50 MB uncompressed per file; index file for more `sitemap.limits`. UTF-8, absolute, canonical URLs only, same host `sitemap.cross_host`.
- Google ignores `priority`, `changefreq` `sitemap.ignored_tags`; uses `lastmod` only if consistently true `sitemap.no_lastmod`.
- Reference it in robots.txt `robots.no_sitemap` and submit in GSC / Bing Webmaster Tools.
- IndexNow: instant ping to Bing, Yandex, Seznam, Naver, Yep, Amazon etc. (not Google); ≤10,000 URLs/POST, same URL at most every ~5 min, only real changes.

## URLs and site structure (G-URL, G-LINKS, G-STARTER)

- Readable words in the audience's language, hyphens, few parameters, case-sensitive; no content via `#fragment` (use History API).
- Only `<a href>` links are reliably crawled `links.not_crawlable`; every important page has ≥1 internal link `links.no_internal`; descriptive anchors (not "kliknij tutaj"); image link anchor = alt.
- Outbound: `rel="sponsored"` paid, `rel="ugc"` user content, `rel="nofollow"` untrusted.
- Faceted filters, session IDs, infinite calendars -> crawl traps; block in robots.txt. Crawl budget only matters for very large sites (G-CRAWLBUDGET).

## Multilingual / multi-country (G-HREFLANG, G-URL, WHATWG-HTML)

- Separate URL per language/country version (ccTLD, subdirectory `/pl/`, subdomain). Content switching by cookie, JS or a parameter on the same URL that canonicalises to one version = other versions are not indexed (manual check).
- hreflang: one method (HTML link, HTTP header or sitemap), each version lists itself and all others, reciprocal (else ignored), `x-default` fallback, ISO 639-1 [+ ISO 3166-1 region], `GB` not `UK` `hreflang.*`.
- Google does not detect language from hreflang or `lang`; it reads the content. Translating only the template = duplicate.
- `<html lang>` still required for accessibility `html.lang` (W3C-WCAG 3.1.1).

## JavaScript sites — Lovable, React SPA (G-JS)

- Crawl -> render -> index; only 200 pages get rendered. SSR/prerender still recommended: many bots (incl. most AI crawlers) don't run JS `render.client_side`.
- Real `<a href>` + History API routing; no soft 404 (return real 404 or inject noindex).
- Canonical in source HTML and not changed by JS. JSON-LD injected by JS works for Google, but product markup is more reliable in initial HTML (G-SD-ARTICLE product-snippet).
- Don't depend on localStorage/cookies/WebSocket for content; test with URL Inspection live test.

## Mobile, page experience, CWV (G-MOBILE, G-PAGEEXP, G-CWV)

- Mobile version is indexed: same content, title, headings, structured data, robots as desktop; responsive recommended `html.viewport`.
- No single page-experience signal; CWV are used in ranking, relevance still wins. Good (p75, field): LCP ≤2.5 s, INP <200 ms, CLS <0.1 `cwv.*`. Source of truth: GSC CWV report / CrUX (PSI field data). Lab = hint.
- No intrusive interstitials; legal ones (age, consent) as overlays, not redirects.
- Images: width/height to avoid CLS `img.no_dimensions`.

## On-page (G-TITLE, G-SNIPPET, G-IMAGES, G-STARTER, WHATWG-HTML)

- Unique, descriptive, concise `<title>` per page, brand short with separator, same language as content `title.*`. No length limit, but truncated.
- Meta description unique, specific; no length limit, truncated; Google may rewrite `meta.description_*`. `meta keywords` unused `meta.keywords`.
- One clear main heading `headings.no_h1`. Heading order/count don't matter to Google Search (G-STARTER) but matter for accessibility (WCAG 1.3.1) `headings.skip`.
- Images: `<img src>` (CSS backgrounds not indexed), descriptive alt and file names, near related text `img.no_alt`.
- Favicon `<link rel=icon>` on home page, square ≥48 px recommended `html.no_favicon`; site name via WebSite structured data (G-SITENAME).
- No min/max word count (G-STARTER, G-HELPFUL).

## Structured data (G-SD-*, SCHEMA)

- JSON-LD preferred; Google's docs decide eligibility, not schema.org `schema.jsonld_invalid`, `schema.none`.
- Markup must match visible content; no fake reviews; most specific type. Manual action for SD removes rich results only.
- Supported (2026-10): Article, Breadcrumb (desktop only), Carousel, Course list, Discussion forum, Education Q&A, Employer rating, Event, Image metadata, Job posting, Local business, Math solver, Movie, Organization, Product (snippet + merchant listing), Profile page, Q&A, Recipe, Review snippet, Software app, Speakable, Subscription/paywalled, Vacation rental, Video.
- Gone: FAQ (2026-05-07), HowTo, Book Actions*, Course Info, Claim Review, Estimated Salary, Learning Video, Special Announcement, Vehicle Listing, Practice problem, Sitelinks search box `schema.limited_types`.
- Small business set: Organization or LocalBusiness subtype (name, address required for LB; telephone, openingHours, geo, url, sameAs), WebSite (site name), BreadcrumbList, Article/BlogPosting (author Person with url, datePublished, dateModified with timezone), Event (only real bookable public events), Product/Offer for shops.
- Reviews about your own business (incl. Google/Facebook widgets) give no stars (G-SD-ARTICLE review-snippet).

## Manual actions and updates (G-GSC, G-RANKING, G-STATUS)

- Manual action types: unnatural links to/from, thin content, cloaking/sneaky redirects, hidden text/keyword stuffing, UGC spam, spammy free host, structured data issue, back button hijacking, site abused with third-party spam, major spam problems, AMP mismatch, sneaky mobile redirects, News/Discover. Fix ALL pages, then reconsideration request.
- Traffic drop: check Status Dashboard for core/spam updates; compare a week after the update ended vs a week before; small drops need no action; no quick fixes (G-RANKING). January 2027 core update announced 2026-12-16.
- Google reviews no third-party SEO tools; give SEO contractors read-only GSC access; "guaranteed #1" = red flag (G-HIRESEO).
