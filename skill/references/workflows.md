# Workflows

## audit

Steps 2, 3 and 8 are `gate.py --before` (SKILL.md, The gate), run again after each of them.

1. **Scope.** One URL or a site? Owner access to Search Console / Bing Webmaster Tools? (GSC data beats any crawler: G-GSC.)
2. **Map and whole site**: the first run makes `review/seo-map.json` and reads the site. Say how many pages were read and what was not measured.
3. **Questions**: `review.py sheet` (an earlier audit exists: `--previous` its folder), answers from the saved pages, `review.py gate`.
4. **CWV**: `--psi` with key (field data p75 for URL and origin) or lab fallback `cwv_lab.js` (G-CWV).
5. **Index reality**: `site:domain` gives only a rough sample (not a count); the truth is GSC Page indexing report + URL Inspection (G-GSC). Without access: say "index status not verified".
6. **Outside the site** (no program sees it): NAP consistency for local businesses, Google Business Profile, reputation search (`brand -site:brand.com`), content quality vs `content-quality.md`.
7. **AI layer**: `ai-visibility.md` steps 1-3.
8. **The other parts**: settle all 18 parts of `seo-map.md` (keywords, page map and the fitting rows of "Expert practice" included), `seo_map.py check`, then `scorecard.py` (one snapshot, or two after a re-audit).
   No access and no keyword data (offline audit): the keyword parts get `owner` with the question for the owner, never `done`.
9. **Done** = "Audit finished" in SKILL.md (gate exit 2 with faults listed is a finished audit). **Report** per SKILL.md output contract. `schema.recommended` rows are optional fields: one summary line, not a list that hides real faults. Group: Blockers (not crawlable/indexable) -> High -> Medium -> Low -> Info. Quick wins first.

## content-plan

Result = `keywords.md` in the format of `seo-map.md`.

1. **Business goal + audience + locale** (language and country are separate: G-HREFLANG; SQRG §12.3).
2. **Real queries, not guesses.** Sources in order: GSC Performance report (queries already showing impressions), customer questions (emails, calls, reviews), Google autocomplete / "People also ask" / related searches (manual, note date), Bing Webmaster Tools keyword research. Paid keyword APIs only with the owner's OK (cost).
3. **Classify intent** per query: Know / Know Simple / Do / Website / Visit-in-Person (SQRG §12.7). Multi-part queries: one page must satisfy all parts (§12.7.6).
4. **One page per intent cluster**, not per keyword variant (scaled-content and doorway risk: G-SPAM). Map: query cluster -> page type -> URL -> existing page or new.
5. **Differentiator per page** (what we have that others don't: first-hand experience, data, photos, prices, local detail) — required for anything above "Medium" (SQRG §7.1, §13.3).
6. **YMYL flag** -> named expert author, sources, review date (SQRG §2.3, §3.4.1).
7. **Structure**: descriptive title, H1, answer first, scannable sections, internal links from relevant pages with descriptive anchors (G-STARTER, G-LINKS), structured data matching visible content (G-SD-GUIDE).
8. **Cadence and maintenance**: update when facts change, not to fake freshness (SQRG §9.4; G-HELPFUL).

Output: table | Cluster | Example queries | Intent | Page (new/existing) | Differentiator | YMYL | Priority |.

## pre-publish

1. If HTML exists: `seo_audit.py --file draft.html --base <final URL>`.
2. Title/H1/description match the content; no clickbait (SQRG §5.2).
3. 22-item checklist in `content-quality.md` -> each item pass/fail/n.a. with the line or paragraph as evidence.
4. Legal checklist in `legal-pl-eu.md` (sponsorship, affiliate, reviews, AI disclosure, promo price).
5. Images: descriptive file names, `alt`, width/height, modern format (G-IMAGES, G-CWV).
6. Links: descriptive anchors; paid/affiliate `rel="sponsored"`; UGC `rel="ugc"` (G-LINKS).
7. Structured data (Article/BlogPosting with author, datePublished, dateModified) matches visible content (G-SD-ARTICLE).
8. After publishing: in sitemap with accurate `lastmod`; request indexing via URL Inspection if urgent; IndexNow ping for Bing/Yandex etc. (G-SITEMAP, INDEXNOW).

## do-seo ("rób SEO", "zrób SEO", "zoptymalizuj pod Google") — audit -> fix in code -> re-audit

`review/` in every command below = the one folder given to `gate.py --review`; in a worktree that is the folder of the main checkout, write its full path.
Precondition: a repo of the site (or the user's explicit OK to only report). Never edit production directly.

1. **Project type first** (CLAUDE.md rule): `grep -i lovable package.json` + `ls src/integrations/supabase/` = Lovable (deploy = push to GitHub; no vercel.json, no manual supabase/migrations). Otherwise read the repo's CLAUDE.md for branch/PR rules.
2. **Isolate**: new branch `seo/<date>-<short>` in a fresh `git worktree` from `origin/<default>` (`git fetch origin` first). One topic per branch; existing open SEO PR -> push there instead (PR rule).
3. **Map, keywords and page map** (before any title or text changes): build the untouched site, then the gate with `--before` (it makes `review/seo-map.json`), then write `review/keywords.md` per `seo-map.md` from data that already exists; paid sources only with the owner's OK.
4. **Baseline (before)**: on the same untouched build, the gate block of SKILL.md with `--before` (faults are expected; answer the sheet: it becomes `review/seo-1`, in later work the next free number; use the number the gate printed wherever a command below says seo-1). Ask the owner how many enquiries (form, phone, e-mail) came in the last 28 days and write it into the evidence of part `measurement` in `seo-map.json` as `enquiries before: 12 (28 days, source: owner, 2027-01-01)` (`measurement.md`): after the change it is gone. Measure the speed of the same build (Lighthouse, `measurement.md` section 1) into `review/seo-1/lighthouse/`. Read the `blocker` and `high` lists of `off-page.md` in the snapshot and put what applies into the map. Search Console data if available = context, not a gate; on a site with traffic save it now, with the list of addresses you will change (`seo-map.md`, Expert practice). Compare `keywords.md` with the pages: two pages for one group, a group without a page, a title without the words people use = entries on the list below.
5. **List**: every finding and every failed question with rule IDs. Table: | Rule ID | Status before | Evidence (file:line / URL) | Fix |. Fix the source (template, component, data), not one page at a time.
6. **Fix in code, smallest change per rule**, typical places:
   - `<title>`, meta description, canonical, robots meta, OG: route `head()`/`<Head>`/`index.html` per page; unique per URL (G-TITLE-LINK, G-SNIPPET).
   - `<html lang>`; hreflang alternates only if separate language URLs exist (G-LOCALIZED-VERSIONS). Language via query param/cookie on one URL -> propose separate URLs as its own PR (structural change, ask).
   - Headings: one clear H1; alt on content images; width/height (G-GOOGLE-IMAGES, CWV).
   - `public/robots.txt` (RFC 9309; keep search + AI search bots allowed unless the owner decided otherwise) and `sitemap.xml` generation with canonical URLs and true `lastmod` (G-BUILD-SITEMAP).
   - JSON-LD: Organization/LocalBusiness/Person + WebSite on home, Article/BlogPosting on posts, BreadcrumbList; only visible facts (G-SD-POLICIES).
   - Links: real `<a href>`, descriptive anchors, `rel="sponsored"` on paid/affiliate (G-LINKS-CRAWLABLE, G-QUALIFY-OUTBOUND-LINKS).
   - Performance: image formats/sizes, preload LCP image, no layout shift (CWV).
   - Never: hidden text, doorway/location pages per keyword, fake reviews/authors/dates, meta keywords, FAQ/HowTo for rich results.
7. **Verify**: repo's own build/lint/tests green; visual-loop if layout touched.
8. **Log it, before the last run of the gate** (if the re-audit then changes that text or the pages: `seo_watch.py drop SITE NUMBER`, log again) (`measurement.md` section 2): `seo_watch.py log ... --when-live "text only the new page has"`, with pages left alone for comparison. It starts by itself when the owner has merged and the text is on the site; without an entry the gate ends with 3 and says so. Tell the owner the date of the first check and that the effect is not known before it. Once a month while the work goes on: the gate with `--new-round` on the live site. The card says what the log says at that moment: after a later entry run the gate again, before you commit `docs/seo/`.
9. **After (re-audit)**: the gate without `--before` on the new build. It sees the other build, reads it into the next round and carries over the answers whose evidence still holds. Measure the speed of the new build the same way, into `lighthouse/` of the new round. Fill the answers that came back empty, run the gate again: it ends with the card, the untouched site against now (`review/card.md`). Report its table (fixed / still open + reason / not checked). Live after-audit only after deploy: `--site ... --new-round`, then `seo_audit.py URL --bot-access --own-site` (does a firewall keep search or AI bots out?) and, with a PageSpeed key, `--psi`; put both results into the report.
10. **Ship**: commit (English, Conventional Commits) on the branch, with the three files of `docs/seo/` (SKILL.md, The gate); PR per repo rules. The PR text holds a table of every changed title, H1 and description, old -> new, so the owner sees the new wording before it is public. Do not push or merge without the owner's rules allowing it; Lovable main = production -> PR + owner merge.
- Done gate = "Site in order" in SKILL.md: `gate.py` 0, or 3 with what waits named. Quote its last lines. Otherwise the report says "not done".

## build (automatic during any new site / rebuild)

Used inside a build: write `## SEO` per page into copy.md (intent, title, description, H1, slug); `references/build-checklist.md` is a writing aid while coding, not a second gate. After launch: submit sitemap in Search Console + Bing Webmaster Tools, IndexNow for Bing ecosystem.

The gate = the one block of SKILL.md, next to visual-loop:
1. First run: creates `review/seo-map.json`; write `review/keywords.md` BEFORE titles and texts.
2. Site built: it runs `site_audit.py` (high findings or "not measured" = BLOCK) and writes the question sheet.
3. Sheet and map filled in: it runs `review.py gate`, `seo_map.py check`, `scorecard.py` and looks whether the later check is set (new site: `seo_watch.py launch`).
4. After fixes: build and run it again; the new round starts by itself.
- Done gate = "Site in order" in SKILL.md: `gate.py` 0, or 3 with what waits named. Quote its last lines. Otherwise the report says "not done".
