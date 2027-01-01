# Working on this repository

- `skill/` is the whole skill; everything else describes it. Read `skill/SKILL.md` › Maintenance first.
- A rule is data (`skill/references/rules.json`), never a sentence in code. Do not invent rule IDs.
- `questions.json` and `rule-map.json` are generated: edit the packets in `skill/work/q/` and run `merge.py`.
- A check without a test that fails without it does not go in. Run the tests from README › Tests before every commit.
- What the program could not measure is "not measured", never "passed".
