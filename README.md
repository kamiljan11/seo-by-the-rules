# seo-by-the-rules

A [Claude Code](https://claude.com/claude-code) skill that audits and repairs the SEO of a website against what Google actually publishes, rule by rule, instead of generic SEO advice.

Every finding names the rule it comes from (for example `G-SPAM-POLICIES-07`), and every rule links to the page of Google Search Central it was taken from.

> Independent project. Not affiliated with, endorsed by or sponsored by Google. No tool can promise a ranking, and this one does not.

## What is inside

| Part | What it does |
|---|---|
| Rule catalogue | 5117 entries from 195 pages of Google Search Central (read on 2026-12-31), each with an ID, its strength (must, should, don't) and a link |
| Site audit | Reads a built folder or a running site, renders every page in Chromium at phone size, and decides 206 rules by program |
| Structured data check | 57 schema types, 485 more rules |
| Review questions | 588 questions for the 2134 rules that need a reader. Only those that apply to the site are asked, and each answer needs a quote or a pattern that the program checks again |
| Map of 18 parts | From keywords and crawling to links, local search, AI answers and measurement, so that no part is silently skipped |
| Gate | One command that says what is still missing, and refuses to say "done" before it is |
| Card for the owner | Before and after in plain words (English and Polish) |

Of the 5117 entries, 2826 are rules that a website can break. The rest are explanations, or concern things outside the site; 475 of those are listed for the owner. What the program could not check is reported as "not checked", never as "passed".

It also covers Bing, robots.txt (RFC 9309), AI crawlers and the legal pages required in Poland and the EU. The legal part is not legal advice.

## Install

Needs Python 3.14 and Node 20.11 or newer. The Python part has no dependencies.

```bash
git clone https://github.com/kamiljan11/seo-by-the-rules.git
cp -r seo-by-the-rules/skill ~/.claude/skills/seo
cd ~/.claude/skills/seo && npm install && npx playwright install chromium
```

Then, in the repository of your site, tell Claude Code: "do SEO" or "SEO audit".

## Use it without Claude

```bash
# one page, or a draft
python3 skill/scripts/seo_audit.py https://your-site.example/
python3 skill/scripts/seo_audit.py --file draft.html --base https://your-site.example/post

# a whole built site, step by step
python3 skill/scripts/gate.py --dist dist --base https://your-site.example/
```

The audit only reads. It obeys `robots.txt` on a running site unless you say that the site is yours (`--own-site`), sends no forms, and refuses private addresses unless you allow them.

## Limits, said plainly

- It measures whether the work follows the rules. Whether it brings visitors shows in Search Console after weeks; `skill/references/measurement.md` says how to judge that honestly.
- The later check in Google is done by a separate tool that is not in this repository. Without it the gate ends with "done here, somebody has to look later" and you need a calendar.
- The catalogue is a snapshot. Google changes its pages; the linked page is always right, not this copy.
- The raw pages and the extraction tools are not included, so the catalogue cannot be regenerated from this repository alone.
- Trigger phrases and the check names in plain words were written for Polish users first. The program itself speaks English.
- Tested on Linux.

## Tests

```bash
cd skill/scripts && python3 -m unittest        # needs the browser from "Install"; run_tests.py 1/6 runs a sixth of them
cd .. && python3 -m unittest discover -s work/q -p test_merge.py
```

The audit opens strange pages, so it never starts Chromium without its sandbox. If it says "No usable sandbox" on Ubuntu 23.10 or newer, install Google Chrome: the audit then uses Chrome's sandbox helper.

Without Playwright some tests are skipped and the ones in `test_hostile_site.py` fail: install the browser first.

## Licence

Code: [MIT](LICENSE). The rule catalogue contains text from Google's documentation under CC BY 4.0: see [NOTICE.md](NOTICE.md).

Found a rule that is wrong or out of date? Open an issue with its ID.
