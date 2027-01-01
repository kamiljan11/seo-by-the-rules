# Measuring: was it done well, and did it work?

Two separate verdicts, always reported separately:
1. **Done correctly** = our own audit before and after. Known the same day.
2. **It worked** = more of the right people see, click and enquire. Known after weeks or months, sometimes "cannot tell". Only seeing and clicking in Google are counted by a program (`seo-watch`). Enquiries are not: say so, and ask the owner for two numbers, enquiries (form, phone, e-mail) in the 28 days before the change and in days 14-41 after it, with "how did you find us?" noted for each. Under 30 altogether = cannot tell.
   Both numbers live in part `measurement` of `seo-map.json`, in its evidence: `enquiries before: 12 (28 days, source: owner, 2027-01-01)`, later `enquiries after: 19 (28 days, source: owner, 2027-02-14)`. The owner does not know: `enquiries before: unknown (source: owner, 2027-01-01)` and a second proof, for example the number of the seo-watch entry. The card asks for the first one by itself until it is there, so do not write that question into the map. `seo-watch` asks for the second one with its first result, about 6 weeks after the change; without `seo-watch` put that day in the calendar. When the owner answers: write the number down, compare, tell them the result in one sentence.

There is no official Google score for a whole site. Lighthouse SEO 100 = basics passed, nothing about ranking. Domain Authority, Domain Rating and "SEO scores" from tools are not Google's.

## 1. Same day: before and after

```bash
S=~/.claude/skills/seo/scripts   # set it again in every new shell call
# gate.py does this by itself: the round read with --before (else the first one) against the newest -> review/card.md.
# Two other rounds by hand:
python3 $S/scorecard.py --before review/seo-1 --after review/seo-3 --lang pl --out review/card-1-3.md
```

- Same tool version, same page limit, same questions on both sides. If the tool changed in between, measure the old version again.
- Lighthouse: mobile, median of 3 runs per page, the home page and one page of each kind, results as JSON in `$SNAP/lighthouse/`; the scorecard picks them up, and the gate says when they are missing. For a built folder:

```bash
(   # one call, in brackets: a free port, so no other server is measured by mistake, and the exit code of the measurement is kept
  SNAP=review/seo-N   # the folder of this round, as gate.py printed it
  P=$(python3 -c 'import socket; s = socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')
  python3 -m http.server "$P" --bind 127.0.0.1 -d DIST & SERVER=$!    # an app with its own server: start that one on port $P instead
  trap 'kill $SERVER' EXIT; sleep 2; kill -0 $SERVER || exit 4
  mkdir -p "$SNAP/lighthouse"
  for n in 1 2 3; do npx lighthouse "http://127.0.0.1:$P/" --chrome-flags=--headless=new --output=json --output-path="/tmp/home-$n.json"; done   # then copy the middle one to $SNAP/lighthouse/home.json
)   # 4 = the server did not start
```

  Both sides with the same server and the same pages. Lab numbers move a few points between runs.
- Scorecard exit codes: SKILL.md, The gate. The card opens with the site, both dates and the result in one sentence; give the owner that file.
- The scorecard shows rules met, broken and not checked. "Not checked" is never "met".

## 2. Weeks later: did it help?

`seo-watch` is an optional tool that is NOT part of this repository. Without it use the dates below and a calendar.

Log every change before the PR is handed over, otherwise nobody can judge it later. With `--when-live` the calendar starts by itself on the day the first of `--pages` shows that text, whoever merges and whenever:

```bash
python3 "$SEO_WATCH_TOOL" log SITE --what "New titles in the glossary" --pages /slowniczek/ --control /blog/ --when-live "Słowniczek AI: 60 pojęć"
python3 "$SEO_WATCH_TOOL" drop SITE NUMBER # takes back an entry that still waits for its change
python3 "$SEO_WATCH_TOOL" launch SITE      # new site: starts when Google can see it
```

- One entry per piece of work is enough. Reading the site again later needs no new entry; a second one on the same pages would spoil the answer.
- Who and when: the session that made the change runs `log` before its report. The text must be new (it is refused when the page shows it already) and in the HTML the server sends, for example the new title. Already live: leave `--when-live` out, or `--date YYYY-MM-DD`. A change still missing after 30 days is told to the owner once.
- SITE is a name from its `sites.json`. A new site = one entry there: `"short-name": {"name": "...", "property": "sc-domain:<DOMENA>", "address": "https://<DOMENA>/", "brand": "regex of the brand name"}`. The property must already be verified in Search Console for the owner's account; then run `seo_watch.py daily` and `seo_watch.py status short-name`: "numbers up to <a date of the last days>" proves the access, "none yet" means Google gave nothing and no check will come. The gate reads the same line.

The card tells the owner what to write to you. What each sentence asks for (not clear which site is meant: ask):
- „włącz późniejsze sprawdzanie tej strony w Google”: do this section; when the site is not verified in Search Console yet, tell the owner exactly where to click.
- „to moja strona, przeczytaj wszystkie podstrony”: the owner lets you read what `robots.txt` closes to this program. Run the gate again with `--own-site`; it starts a new round by itself.
- „wgraj je na stronę”: the changes wait in a pull request. Merge and deploy by the rules of that repository, then look at the live page yourself: the new text has to be there.
- „otwórz stronę dla Google”: the site is unpublished or hidden. Find what hides it (password, `noindex` in the HTML or the `X-Robots-Tag` header, `robots.txt`), show the owner what the public will see, and after their yes take off only that, deploy, and check the live address with `gate.py --site`.

seo-watch returns by itself and reports to the owner. Without it (another computer, no Search Console access): export 16 months from Search Console, put the dates below in a calendar, say who checks.

- `--control` = similar pages left alone. Without them the best possible verdict is "consistent with working".
- One change at a time per group of pages. A ranking update, a season, a campaign or a second change in the window = "cannot tell".

| What | How long (Google) |
|---|---|
| New page found and indexed | about a week, no guarantee |
| Change on an existing page read again | days to weeks |
| Effect of an SEO change | hours to several months; wait a few weeks before judging |
| Better content | days to months, sometimes only at the next core update |
| After a core update | wait a full week after it ends, compare with the week before it began |
| Search Console numbers | 2-3 days late, history 16 months |

House rules (ours, no source): existing pages after about 6 and 10 weeks (`seo-watch`: 44 and 72 days); a new site in weeks 2, 4, 8, 12, 26. Noise check: a difference in clicks below 2 x sqrt(A + B) is chance.

## 3. Reading the stages

Fetched -> indexed -> shown -> position -> clicked -> useful visit or enquiry. The first stage that fails tells what to fix:

| Stops at | Usual cause | Do |
|---|---|---|
| not fetched or indexed | robots, noindex, no links, thin or duplicate page | parts 4, 5, 7 of seo-map.md |
| indexed, not shown | nobody searches these words, or the page does not answer them | parts 2, 3, 7 |
| shown, low position | others answer better or are better known | parts 7, 14 |
| shown, not clicked | title and description, or the answer is already in the results | part 6 |
| clicked, no enquiry | wrong visitors or an unclear offer | parts 1, 3 |

Average position can fall while things improve: new queries usually enter low. Judge the same queries.

## 4. Can it be done right in one go?

The technical part, titles, markup and page map: yes, and the audit proves it. Position and traffic: no. They come in rounds: change, wait, read the queries, improve the pages that almost rank. Promise the first, never the second.

## 5. Alarms

Manual action or security issue in Search Console; important pages leaving the index; a stray noindex or robots block after a release; a sudden drop on all pages. Check the technical cause and the Google status dashboard before touching content.

Sources opened 2026-12-31.
