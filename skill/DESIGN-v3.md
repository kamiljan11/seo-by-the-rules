# SEO skill v3: contract (read before writing any file)

Goal: "rób SEO" on a whole site, no Google rule silently skipped, and an answer that cannot be rubber-stamped.
Measured problems of v2: audits ONE page; asks for 755 separate verdicts by rule ID without the rule text; accepts
`{"verdict":"yes","evidence":"okok"}` for all of them; no rendered DOM; required schema properties left to the reader.

## Pieces
| File | Owner | Job |
|---|---|---|
| `scripts/seo_audit.py` | main | page-level checks (exists) |
| `scripts/site_audit.py` | main | whole site: `--dist DIR --base https://x/` or `--site https://x/`; page checks on every page + cross-page checks; writes a snapshot dir |
| `scripts/cpu_limit.py` | main | computing time of one page (30 s) and of one check between pages (300 s); a page or check that runs over, or whose text raises an error, is named under NOT MEASURED and the audit goes on |
| `scripts/render.mjs` | render agent | Playwright: DOM after JS, hidden text, overlays |
| `scripts/schema_check.py` + `references/schema-props.json` | schema agent | JSON-LD/microdata: required/recommended properties, value formats, markup vs visible text; every finding names the exact rule IDs |
| `references/questions.json` | question agents, merged by main | every rule a script cannot fully decide -> exactly one question |
| `scripts/review.py` | main | builds review packets, gate that re-checks evidence against the snapshot |

Where to change what (each file = one decision that may change; nothing below imports a file above it in its group):
| You want to change | File | Its parts, top to bottom |
|---|---|---|
| how a site is read (folder, live, memory and page limits) | `site_source.py` | Hit, DistSource, LiveSource, crawl |
| what is wrong on one page | `page_checks.py` (head, links, images, spam) · `content_checks.py` (rendered page, claims in text) · `schema_check.py` (structured data) | one `check_*` function per group of IDs |
| what is wrong between pages | `site_checks.py` (+ `claim_checks.py` markup against text · `url_spaces.py` endless calendars and counters · `return_days.py` return period) | sitemap, links, duplicates, canonical, hreflang, robots |
| running all of it, snapshot, report.md, exit code | `site_audit.py` | collect, render, balance, markdown, main |
| the questions, evidence rules, gate | `review.py` | snapshot, applicability, sheet, carry-over, evidence, gate, main |
| the order of the steps, rounds, another build, later check | `gate.py` | step, changed, judge, later_check |
| the site on one sheet · before/after card · A-Z map | `overview.py` · `scorecard.py` (+ `references/plain-words.json`) · `seo_map.py` | |
| browser: pages · network walls · text from data files | `render.mjs` · `render-net.mjs` · `render-match.mjs` | |

Limits of a whole run (each one is named under NOT MEASURED when it is reached): waiting for a live site 60 minutes (`site_source.WAIT_SECONDS`), browser 60 minutes (`site_audit.BROWSER_SECONDS`) and 4 GB of memory where systemd can hold it (`site_audit.MEMORY`), HTML after JavaScript 200 million characters (`SITE_CHARS` in `render.mjs`), headers of one answer 64 KB (`seo_audit.MAX_HEADERS`), computing time of one sheet or gate 10 minutes (`review.WORK_SECONDS`, exit 4).

Words of a page or a server never become words of this program: an error thrown by a page is told through the fixed list `site_audit.BROWSER_FAULTS`, an error of a check or a connection through its type. An address from a page goes through `seo_audit.shown`: encoded, cut at 80 characters, in quotation marks. Quotes from a page stay quotes, inside a finding.
Limits for a strange site: computing time per page, for the checks, for saving and for the sheet (`cpu_limit.py`); 4 GB of memory for the sheet, the gate and `seo_audit.py` (`cpu_limit.memory_cap`); robots.txt is read up to the size Google reads. Private addresses and the public addresses of this computer are refused without `--allow-private`. What a page shows is measured in a world of its own inside the browser (`ownWorld` in `render.mjs`), where scripts of the page cannot replace the functions used; only the three history flags come from the world of the page and can be forged. Every page, sitemap or address that was not read is named, and the audit then ends with exit 3; the same for an address that robots.txt opens to Google and closes to this program. Known gaps: Chromium moves its main process out of the 4 GB scope, so the scope holds the processes that draw pages, not that one; `site_audit.py` itself has time limits but no memory limit; other devices at home that have a public IPv6 address, and a router that answers on the public IPv4 address of the home, are not recognised as private.

Size: `seo_audit.py`, `page_checks.py`, `review.py`, `schema_check.py`, `site_audit.py`, `site_checks.py`, `render.mjs`, `content_checks.py`, `coverage.py`, `site_source.py` and `scorecard.py` are over the house limit of 400 lines. Decided 2027-01-01: not split in this version. They hold many short, independent functions (one per check), the tests reach them by module name, and a split changes no behaviour. Split when one of them gets a second reason to change; `review.py` first, into sheet and evidence/gate.

What the browser measures: our functions run in a world of their own, so scripts of the page cannot replace what they call. Names of form fields and pictures still shadow properties there (`form.parentElement`), so an element that may be a form, and the document, are read only through `prop()` and `ask()` (`render-probe.mjs`). Three history flags come from the page's world and can be forged.
Other sites: the browser loads only the site itself. A style sheet, script or data request that another site did not answer is kept as `not_loaded` and makes the checks it can spoil unmeasured, with the name of the site (`render_gaps`); the same holds for a part the audited site itself refuses (403, 429, 5xx, broken connection, a check page in place of a style sheet), a request without a complete answer after 5 s and a WebSocket that did not open. A page that answers the browser with anything but 200, or sends it elsewhere, after the crawl got it counts as not opened; only a script that leads to a 404 or 410 is the fault of the page. Known gaps: a wall that answers 200 at the same address cannot be told from the page, an HTML answer with 200 to a data request (fetch) is not called a refusal, because pages also load their own HTML that way, and a data request asked for less than 5 s before the end is not named (a WebSocket to the site itself or to an admitted host is opened as a visitor would; only requests with other methods than GET, HEAD and OPTIONS are held back); without its style sheet a page gets no findings about its look. Pictures, films, frames, plain fonts and visitor counters are left out. `--load-from HOST` (also in `gate.py`, kept in the snapshot options) admits a named site; private addresses stay refused unless the site itself is local.

Pages that leave by themselves (`led_away`: a script or a refresh tag asked for another address): the browser facts then describe the OTHER page, so the look of the first one counts as not seen. Ending on a 404 is a high finding, except when a script left after a request this program blocked or that got no answer: then `redirect.js` is unmeasured, because a visitor may stay. A page of this site that only such a script or tag opens (no link, no sitemap) is named as not read: exit 3 (`led_to_unread`), by the address it was answered at (fact `led_to`, every stop of a chain), not by what it calls itself later; not when the page that opens it is noindex (an account page that sends strangers to the login) or the opened page is (the login itself); on a `--preview` noindex says nothing, so both are named. The same address with another query and the same title, text (numbers aside) and links is the page loading itself again; such a view whose canonical is a page already read is no page of its own either (another path is: a wrong canonical must not hide it). Known gaps: an app that sends one empty shell for every query looks the same way; a page that reloads itself with other words each time (a changing quote) and has no canonical is named as another page; a page that first downloads an address and then opens it. A download that starts by itself is no other page. Requests asked for after the page led away belong to the next page and are not recorded (`seen.left` in `watchPage`). In a built folder a 404 to a data request of the site itself counts the same way: a folder has no server. Of such a page only `LEAVING_FACTS` are kept; `rendered/*.html` is then the page as sent, so no link, word or quote of the other page is credited to it.

A page whose own style sheet, script or data request got lost on the way (no answer at all) is opened once more, and the second visit counts, unless it went wrong itself (an error, a 429 or 503 instead of the page, or a file missing that the first visit had): then the first one stays. The reason is in `render_facts.reopened`, in the line of the log and in report.md. What is still lost stays `not_loaded`; the browser's own reason is in `snapshot.json` › `pages[].render_facts.failed_requests[].why`.
`--counter PATH`: the program refuses every POST, so a page with its own counter of visits looks incomplete. The operator reads the code and names that path; only a POST to exactly this path of the site is then forgotten. The program cannot check the word of the operator, so the report and the owner's card both print the path. What the first round could not see is never called a new problem: a point it could not measure, or a page it may have left unread because it did not finish. A page added since a finished first round is different: its faults are new.

Words in shadow roots, in drawings (`<svg>`), in long spare texts of `<object>`, `<canvas>`, `<video>` and `<audio>` (30 words and more in one element) and in frames of the same site or built by the page (srcdoc, blob:, data:) are not judged: they are counted (`unseen_words`) and, from 10 words up, named as a partial measurement of hidden text and broken links. Frames of other hosts, choices of a list (`<option>`) and words in a text field are not counted. A layer over the page in a shadow root, open or closed, is found in the browser's own snapshot (`shadowLayers` in `render.mjs`) by the same signs as any other layer. Known gaps: a layer drawn by CSS alone (`body::before`), and one that lets clicks through (`pointer-events: none`, usually decoration). Addresses written by the page are split only with `seo_audit.split_url`. Text drawn by CSS (`::before { content }`) is neither judged nor counted, and the same holds for `<noscript>` and for the name and description of a drawing (`<svg><title>`, `<desc>`), unless a style or a script makes the browser draw them: drawn words are always counted. A page that ends the whole browser run is left out and named; the run goes on without it (`RESTARTS`).
A built folder: only files that really lie in it are read. Links out of it are named and the audit ends with 3. In `_redirects` only 301, 302, 303, 307 and 308 are redirects; 404 and 410 rules are ignored.

## Check IDs (site-level, new)
page: `title.generic` (Home/Untitled/half-empty " | Brand") · `title.stuffed` (repeated words) · `title.h1_mismatch` (no shared words) ·
`description.duplicate_title` · `description.stuffed` · `head.invalid_element` (element that ends <head> early, metadata after it) ·
`meta.in_body` · `meta.conflict` (contradicting robots values) · `meta.unavailable_after_past` · `viewport.bad` (no width=device-width, zoom blocked) ·
`redirect.meta_refresh` · `redirect.js` · `canonical.fragment` · `canonical.host_mismatch` (http/https/www differs from site) ·
`url.quality` (uppercase, underscores, spaces, session ids, very long, IDs only) · `img.generic_alt` · `img.stuffed_alt` · `img.generic_filename` ·
`img.lazy_no_src` (data-src only) · `img.type_mismatch` (extension vs bytes) · `img.unsupported_format` · `links.internal_nofollow` ·
`links.affiliate_unqualified` (affiliate parameter/partner wording without rel=sponsored/nofollow) · `links.fragment_routing` (#/route) ·
`spam.keyword_stuffing` · `spam.hidden_rendered` (text invisible after rendering: colour=background, size 0, off-screen, opacity 0, not a UI widget) ·
`spam.back_button` (history manipulation) · `spam.ua_sniffing` (code branches on search bots) · `ux.interstitial` (overlay covering the content on load) ·
`render.content_diff` (title/canonical/robots/main text/links only exist or change after JS) · `lang.mismatch` (<html lang> or hreflang code vs language of the text) ·
`article.no_author` · `article.no_date` · `date.mismatch` (visible date vs markup vs sitemap) · `date.future` · `video.no_markup` · `favicon.bad` (missing file, not square, < 48 px)
cross-page: `site.duplicate_title` · `site.duplicate_description` · `site.near_duplicate` (near-identical main text: doorway/duplicate) ·
`site.broken_link` · `site.link_to_redirect` · `site.broken_asset` · `site.broken_fragment` · `site.orphan` · `site.deep_page` (> 4 clicks) ·
`site.mixed_url_variants` (same page linked with and without slash/index.html/http) · `site.soft_404` · `site.no_404` ·
`canonical.target_missing` · `canonical.target_noindex` · `canonical.chain` · `canonical.many_to_one` · `hreflang.no_return` · `hreflang.target_missing` ·
`hreflang.to_noncanonical` · `hreflang.duplicate` · `robots.blocks_page` (sitemap/linked page disallowed) · `robots.blocks_assets` · `robots.noindex_blocked`
(noindex page also disallowed, so never seen) · `sitemap.page_missing` · `sitemap.bad_url` (404, redirect, noindex, non-canonical, disallowed) ·
`sitemap.lastmod_bad` (invalid, future, all identical) · `sitemap.relative_url` · `redirect.chain` · `redirect.loop`
structured data: `schema.required` · `schema.recommended` · `schema.value` (type/format) · `schema.not_visible` (marked-up fact not in the visible text) ·
`schema.self_serving_review` · `schema.wrong_page` (e.g. several main entities, list page marked as detail) · `schema.unknown_type`
Existing ids of `seo_audit.py` (CHECK_IDS) stay.

## Finding (all modules emit dicts)
`{"id": check id, "severity": "high|medium|low|info", "page": "/path/", "message": str, "evidence": exact snippet, "rules": [rule IDs violated], "tested": optional}`.
Precision first: a finding a careful SEO would call wrong costs more than a missed low one. `high` only when certain.

## Question
```json
{"id": "Q-LINKS-03", "topic": "links", "scope": "page|site|owner", "when": "always | feature:<name> | schema:<Type,Type>",
 "ask": "what to look at, what counts as pass and as fail (English, <= 450 chars, self-contained, concrete)",
 "evidence": "quote | absence | owner", "hint": "optional: where to look or regex that finds the violation",
 "severity": "blocker|high|medium|low", "rules": ["G-..."]}
```
- scope `page` = judged on page content; `site` = one answer per site; `owner` = cannot be seen in the site (Search Console, process, logs, business facts).
- One question = one decision. Merge rules that say the same thing or are decided by the same look; never merge unrelated ones to save space
  (a "yes" must mean every listed rule holds). Typical size 2-10 rules, max 15.
- `when` = the narrowest honest condition. A rule about something an ordinary site does not have must not be `always`.
- evidence `absence` = pass means "nothing like this on the site": the gate will demand a regex and run it itself.

## Feature vocabulary (use only these after `feature:`; read by review.py, an empty or missing list is an error)
images, lazy-loading, video, javascript, multilingual, geo-variants, ecommerce, product-variants, shipping-returns, reviews-content, article, news, discover, author-pages,
ugc, forum, comments, ads, affiliate, paid-links, embeds, ai-content, paywall, login-wall, interstitials, pagination, faceted-navigation, internal-search,
url-parameters, large-site, separate-mobile-urls, amp, web-stories, site-move, redirects, custom-robots-rules, hosted-platform, waf-cdn, app, explicit, ymyl, local-business,
multi-location, jobs, events, recipes, image-license, pdf-files, dates-shown, sponsored-content, third-party-content, expired-domain, pause-business,
security-incident, troubleshooting, monitoring, remove-content, redacted-documents, traffic-drop, website-testing, google-agent, ad-network-and-translation, aggregator-feature,
supplier-feature, top-places-list, ecosystem-carousel, favorites, package-tracking, ugc-fresh-data-program, bot-verification, structured-data, search-profile-badge,
child-directed, video-sitemap

## Packet output: `work/q/out-<X>.json` (question agents)
```json
{"packet": "A",
 "questions": [ ...Question... ],
 "scripted": {"G-RULE-01": ["title.missing"]},
 "props": { ...only packets E and F, see below... },
 "na": {"G-RULE-09": "reason why no site owner can ever break or meet it (max 160 chars)"}}
```
Every rule ID of `in-<X>.json` is in exactly ONE of questions / scripted / props / na.
- `scripted` = the listed check IDs (Existing or new IDs of this file) decide the WHOLE rule. If the script sees only part, the rule goes to a question.
- `na` is rare (rule addressed to Google's partners, a pure description that slipped in). When in doubt: a question with a narrow `when`.
Gate: `python3 -I work/q/validate.py <X>` must exit 0.

## props (packets E, F -> `references/schema-props.json`, used by `schema_check.py`)
```json
{"LocalBusiness": {"page": "search/docs/appearance/structured-data/local-business", "subtypes": ["Restaurant"], "nested_in": [],
  "required": {"name": {"rules": ["G-LOCAL-BUSINESS-08"], "expect": "text"}},
  "recommended": {"geo.latitude": {"rules": ["..."], "expect": "number"}},
  "one_of": [{"props": ["review", "aggregateRating", "offers"], "rules": ["..."], "level": "required"}],
  "values": [{"prop": "priceRange", "test": "max_len:100", "rules": ["..."], "severity": "medium"}]}}
```
`expect`: text | url | image | date | datetime | duration | number | integer | boolean | enum:A,B | type:Person,Organization | any. Dotted path = property of the nested object.
`test`: max_len:N | min:N | max:N | regex:... | enum:A,B | iso8601 | absolute_url | not_future | currency | country | language.
A rule goes to props only when presence/format decides it completely; "must match the visible page", "use only for..." rules are questions.

## Snapshot (written by site_audit.py, read by review.py)
```
SNAP/snapshot.json  {"base": "https://x/", "mode": "dist|site", "source": "<dist path or url>", "fingerprint": "sha256 of the build"|"", "created": iso,
   "pages": [{"path": "/a/", "url": "https://x/a/", "status": 200, "html": "pages/0001.html", "text": "pages/0001.txt",
              "rendered": "rendered/p0001.html"|null, "render_facts": "rendered/p0001.json"|null, "title": "", "lang": "pl",
              "indexable": true, "canonical": "url|null", "types": ["Article"], "words": 412}],
   "files": {"robots.txt": "files/robots.txt", "sitemap.xml": "files/sitemap.xml"},
   "features": {"images": "why it was detected"}, "types": ["Article", "Organization"]}
SNAP/snapshot.json  ... "barred": ["/path/"]  addresses robots.txt closed to this program; on the card only their faults count as "nobody looked before", a page nobody knew of counts as new
SNAP/report.json    {"findings": [Finding...], "ran": ["title.missing", ...], "na": {"check id": "reason"}, "unmeasured": {"check id": "reason"}, "problems": ["what was not measured"]}
```
All files UTF-8, paths relative to SNAP. `text` = visible text of the page (title and alt texts are only in html).

## page_checks.py (page agent)
`check(page: Page) -> list[Finding dict]`, `IDS: tuple[str, ...]` = every check id it can emit, `Page` dataclass:
`path, url, html, parser (seo_audit.PageParser, already fed), headers: dict, rendered_html: str|None, render_facts: dict|None,
 base: str (site origin with slash), today: date, read_asset: Callable[[str], bytes|None] (absolute same-site URL -> bytes or None), site_name: str`.
Does NOT repeat checks that seo_audit.py already has (CHECK_IDS).

## review.py (gate agent)
`review.py sheet --snap SNAP [--previous OLD_SNAP] [--feature X ...] [--no-feature X=reason ...]` -> SNAP/review.md (readable, grouped by topic) + SNAP/answers.json (template)
`review.py gate --snap SNAP [--answers F] [--json]` -> exit 0 all applicable questions answered with evidence that holds and no "fail"; 2 something fails, is missing or is refused, or report.json lists `problems` (not measured);
3 only owner / live-server questions are open; 4 wrong command line, broken input, unexpected error.
`na` needs evidence (quote, or regex + control that matches nothing in pages and files and shares a word with the question or its rules) for `always`, a detected feature or type, or next to a high/medium finding.
Answer: `{"verdict": "pass|fail|na", "evidence": [...], "note": "", "fix": "", "plain": ""}` (`plain` = the sentence for the owner, required for a fail and for an owner question nobody has answered yet); evidence items:
 `{"page": "/a/", "quote": "verbatim text or html"}` · `{"file": "robots.txt", "quote": "..."}` · `{"regex": "...", "control": "a string that WOULD be a violation"}` · `{"owner": "who said what, when"}`

## Added after the exams (rounds 4 and 5)
- Checks written after an exam showed a miss are extra to `rule-map.json`: their rules stay in the questions too, so a rule is never dropped because a narrow check covers one case of it. The check names its rules in `CROSS_PAGE_RULES` (site_audit.py) or in the finding itself (page_checks.py).
- `references/question-traces.json`: `{question id: {"regex", "control", "what"}}` for questions about ONE named property or tool (priceValidUntil, Google Tag Manager). No match in any saved page or file = the question is not asked and is listed as such. A pattern that is broken or misses its own control never removes a question. Do not add topics that people write in words (cars, sales, livestreams): a word list cannot prove absence.
- `review.py sheet` also writes `SNAP/review/<topic>.md` (small topics share `other-N.md`), the same questions in parts.
- `review.py gate` prints two results: QUESTIONS FINISHED (every answer accepted) and SITE IN ORDER (nothing fails). Exit codes did not change.
- `Hit.stands_in` (site_source.py): the hosting rule answers 200 with another page. Such an address is no page of the site; links to it are broken links and the section is a soft 404.
- `render_facts.data_requests`: addresses the page's scripts fetched; used for robots.txt against content loaded later.
