# Brief: turn a packet of Google rules into review questions

You turn `work/q/in-<X>.json` (Google Search Central rules: id, kind, text, check, severity, page) into `work/q/out-<X>.json`.
Working dir: the folder of this skill. Read `DESIGN-v3.md` in full first: formats, check IDs, feature vocabulary, scopes.

Why: today a reviewer gets 755 rule IDs without text and stamps "yes". After your work the reviewer (an AI reading a real site) gets a few
dozen concrete questions, each naming what counts as a pass and as a fail, and every rule is still behind exactly one question.

How to write a question
1. Read every rule of the packet yourself. Group rules decided by the SAME look at the SAME thing. A "yes" must mean every listed rule holds.
2. `ask`: English, concrete, self-contained. Say what to open, what passes, what fails, with a small example when the rule is abstract
   ("Fail example: 'Best plumber Berlin plumber cheap plumber'"). No "ensure SEO best practices", no "check that the page follows the guideline".
   Keep every number, limit and exception from the rules (sizes, lengths, dates, "unless ...").
3. `when`: the narrowest honest condition. An ordinary small-business or course site must not be asked about AMP, News sitemaps, separate mobile
   URLs, 401 crawl rates, custom elements and so on. But if the condition can only be known by looking, keep `always` and put it in the question.
4. `scope`: `owner` only when the site's pages, code and headers really cannot show it. `site` for one answer per site. `page` for content judgments.
5. `evidence`: `absence` for "must not contain X" where a regex over HTML/visible text would find X (put that regex in `hint`; Python syntax, case-insensitive);
   otherwise `quote` (reviewer quotes the site), `owner` for scope owner.
6. `scripted` only when the listed check decides the whole rule. Rules that already carry `check: auto:<id>` are often only partly tested: then a question.
7. `severity`: consequence of a fail for the site's visibility: blocker = removed from Google/manual action/not indexable, high = clear loss, medium, low.
   Do not inflate.
8. Never drop or soften a rule. Never invent a rule that is not in the packet.
Aim: `always` questions as few as honesty allows. Do not write a generator that groups rules mechanically: judge each rule by reading it.
You may write the JSON in parts with small Python scripts. Touch only `work/q/out-<X>.json` (and own temp files in `work/q/tmp-<X>/`).
Do not spawn agents. No network needed.
Done = `python3 -I work/q/validate.py <X>` exits 0. Then reread 15 random questions against their rules and fix what does not match.
Final answer (<= 12 lines): the validator line, count of `always` questions, the 3 weakest groupings, rules you were unsure about.
