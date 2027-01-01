# 1. Google's rules are data, not code

Accepted, 2026-12-31.

**Context.** Google's advice changes often, and general SEO advice mixes its rules with opinion.

**Decision.** Every rule is an entry in `skill/references/rules.json` with an ID, a source address and a date. Programs and questions point at IDs. A test fails when a rule that a site can break is covered by neither.

**Consequences.** A finding can always be traced to its source. When a page changes, entries are replaced and the questions that used them are looked at again.
