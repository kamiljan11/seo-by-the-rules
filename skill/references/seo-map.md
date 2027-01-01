# SEO from A to Z: the 18 parts

Google's rules are one part of SEO, not the whole. Every `audit`, `do-seo` and `build` goes through ALL parts below. Record each in `seo-map.json` (`scripts/seo_map.py`), so that a skipped part is visible.

`owner` needs one more field, `plain`: what the owner has to tell or do, in the owner's language, 20-200 characters, no file names or code; the card shows it under "Waiting for you".

Status per part: `done` (checked; the evidence names something another person can open or look up: an existing file with its path relative to `seo-map.json`, e.g. `seo-1/report.md`; a URL; or a number with `(source: NAME, YYYY-MM-DD)`) · `todo` (problem found; `plain` says what is wrong in the owner's language and stands on the card under "still open"; a question for the owner about the same part goes into the field `ask`, same rules as `plain`, and stands under "Waiting for you") · `na` (does not apply, with a fact about this site) · `owner` (only the owner can do or answer it) · `unmeasured` (could not check, say why).

`checked` per part = the day somebody looked at it (`YYYY-MM-DD`). New work = look again: the gate does not accept a day from before the work began, or evidence from an older round (`seo-1/...`).

| # | Part | Question it answers | How it is checked | Rules, files | Who |
|---|---|---|---|---|---|
| 1 | goal | Who should come, from which country and language, and do what? | brief or owner; one main action per page type | workflows.md#content-plan 1 | owner |
| 2 | keywords | Which words do these people really type, and what do they want? | `keywords.md`: queries with source and volume | G-SEO-STARTER-GUIDE-30, G-BUBBLE-CHART-ANALYSIS-16, G-VISUAL-ELEMENTS-GALLERY-12 | AI |
| 3 | page-map | Does every group of queries have exactly one page, and every page a purpose? | `keywords.md` compared with the page list in the snapshot | workflows.md#content-plan 4, G-SPAM-POLICIES | AI |
| 4 | crawl-index | Can Google fetch and index the pages that matter, and only those? | `site_audit.py` (robots, noindex, status, sitemap, broken links); after launch Search Console | technical.md, G-ROBOTS-TXT-SPEC, G-BLOCK-INDEXING, G-BUILD-SITEMAP | program |
| 5 | urls | One address per page, readable, redirects right? | `site_audit.py` (canonical, redirects, duplicates) | G-URL-STRUCTURE, G-CONSOLIDATE-DUPLICATE-URLS, G-SITE-MOVE-WITH-URL-CHANGES | program |
| 6 | on-page | Do title, description, H1 and internal links say what the page is about, in the reader's words? | `site_audit.py` + questions + `keywords.md` | G-TITLE-LINK, G-SNIPPET, G-LINKS-CRAWLABLE, G-SITELINKS-04 | program + AI |
| 7 | content | Is the page better than what already ranks? True, first-hand, with a named author? | content-quality.md on the main pages; look at the current top results for the main query | G-CREATING-HELPFUL-CONTENT, G-USING-GEN-AI-CONTENT | AI |
| 8 | structured-data | Does the markup describe what is visible, with the required fields? | `site_audit.py` (57 types); Rich Results Test when public | G-SD-POLICIES, type pages | program |
| 9 | media | Are images and films findable and described? | `site_audit.py` + questions | G-GOOGLE-IMAGES, G-VIDEO | program + AI |
| 10 | speed-mobile | Fast and comfortable on a phone, usable by everyone? | Lighthouse (lab), PageSpeed field data when it exists, `render.mjs` | G-CORE-WEB-VITALS, G-PAGE-EXPERIENCE, G-MOBILE-SITES-MOBILE-FIRST-INDEXING | program |
| 11 | languages | Does each language version have its own address and hreflang? | `site_audit.py` | G-LOCALIZED-VERSIONS, G-MANAGING-MULTI-REGIONAL-SITES | program |
| 12 | local | Local business: Google Business Profile, same name, address and phone everywhere? | owner's profile; address on the site | G-ESTABLISH-BUSINESS-DETAILS-01, G-GET-ON-GOOGLE-13, G-LOCAL-BUSINESS | owner |
| 13 | shop | Products or paid offers: price, availability, product data? | `site_audit.py`, Merchant Center | G-PRODUCT, G-MERCHANT-LISTING, G-WHERE-ECOMMERCE-DATA-CAN-APPEAR-ON-GOO-12 | program + owner |
| 14 | off-site | Who recommends or links to us, and how do people hear about new pages? | list of real channels and partners; Search Console links report | G-SEO-STARTER-GUIDE-49; never G-SPAM-POLICIES-27 | owner |
| 15 | ai-answers | Can assistants read and cite us? | `seo_audit.py URL --bot-access`, ai-visibility.md | G-AI-OPTIMIZATION-GUIDE, G-GEN-AI-CONTROLS | program + AI |
| 16 | safety | No spam practice, legal labels in place, site not hacked? | questions on spam, legal-pl-eu.md; Search Console manual actions and security | G-SPAM-POLICIES, G-MALWARE | AI + owner |
| 17 | measurement | Did it work, and when do we look again? | scorecard before/after, change log with a control group, dated checks | measurement.md | program |
| 18 | upkeep | Who updates facts, and what happens when traffic drops? | recheck date, owner, drop procedure | G-DEBUGGING-SEARCH-TRAFFIC-DROPS-15/-25, G-CORE-UPDATES | owner |

Order of work: 1-3 decide WHAT the pages should be about, 4-13 make them readable and good, 14-15 make them known, 16 keeps them safe, 17-18 tell whether it worked. A technically perfect site nobody searches for brings nobody: never report "SEO done" when 2, 3 or 7 were skipped.

## keywords.md (parts 2 and 3, required)

| Group | Queries (volume, source, date) | What they want | Page (one) | Main words for title and H1 | Gap |
|---|---|---|---|---|---|

The file lies next to `seo-map.json`. `seo_map.py check` wants this table (headers in English or Polish) and at least one filled row; Gap may be `-`.

- Sources, cheapest first: Search Console queries (for a site registered in seo-watch: `python3 "$SEO_WATCH_TOOL" queries SITE`) -> research already paid for (search the notes first) -> customer questions -> Google autocomplete and related searches with the date -> Google Trends -> paid keyword API only with the owner's OK for the cost.
- No volume known = write "unknown", never a guess. An odd number (a niche phrase with tens of thousands) is checked against a second source.
- One page per group of queries with the same intent. Never one page per variant of a phrase (G-SPAM-POLICIES, doorways and scaled content).
- Words go where they help the reader: title, H1, first paragraph, link text. No repeating for density.
- Two pages for one group = pick one, link or merge the other. A group without a page = a proposal for the owner, not an invented page.

## Expert practice beyond Google's rules

Compared with published methods of SEO practitioners on 2026-12-31 (`research/experts/EXPERTS.md`). The last column says how strong the evidence is; only "Google" rows are rules. Use the rows that fit the site.

| Part | Do | When | Evidence |
|---|---|---|---|
| 6, 17 | Save the Search Console numbers and the list of changed addresses BEFORE touching titles, templates or page elements; agree when to revert | site already has traffic | tests by one vendor: some title rewrites lost traffic |
| 6 | List the 5-10 pages that matter most, count links to them from the text of related pages, add the missing ones where they help the reader | every site with more than about 20 pages | tests on large sites, one inconclusive |
| 14 | Earn the first links from other sites: partners, associations, profiles, communities. List target, date, result. Never buy or swap | new site | Google: G-ESSENTIALS-08, G-CRAWLING-INDEX-FAQ-04 |
| 2, 6 | From Search Console: shown often but rarely clicked; pages losing clicks between two equal periods | access to Search Console | practice; Google suggests comparing click rates (G-AI-OPTIMIZATION-GUIDE-31) |
| 3 | Two own pages shown for the same query: merge, make them different, or leave with a reason | access to Search Console | practice; not a spam matter (G-SEO-STARTER-GUIDE-19) |
| 7 | For each main query look at the live results: what type of page wins, what do we lack? Note date and place of the check | every main page | practice |
| 7, 18 | Old pages: keep, update, merge with a redirect, or remove. Removal comes last | site with old content | practice; limit G-CORE-UPDATES-14 |
| 5 | Dead addresses that still have links or visits: redirect to the closest real equivalent, otherwise leave 404. Never everything to the home page | every existing site | practice; G-REDIRECTS |
| 16 | "Best X" lists where the owner's own firm is first: publish the method and the interest, or rework | such lists exist | correlation only |
| 10 | Back button opens the page at once (Chrome DevTools > Application > Back/forward cache) | main templates | web.dev, not a ranking rule |
| 18 | Every month: audit again, compare with the last snapshot, check links to other sites | after launch | practice |

Advice we reject because Google says otherwise: fixed lengths of titles and descriptions (G-TITLE-LINK-06, G-SNIPPET-06), a meta keywords field (G-SEO-STARTER-GUIDE-52), chasing a perfect speed score (G-PAGE-EXPERIENCE-11), rewriting text for AI (G-AI-OPTIMIZATION-GUIDE-26/-27).

## Existing content and films

Improve what an audit finding or a keyword gap justifies; do not rewrite for the sake of it. Text, titles, descriptions, transcripts and materials around a finished film can change freely. A film is never re-rendered for SEO: note the problem for its next edition.
