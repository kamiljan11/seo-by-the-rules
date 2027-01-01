# Visibility in AI answers (AI Overviews, AI Mode, ChatGPT, Claude, Perplexity, Copilot)

Sources: G-AIFEAT, G-AICTRL, G-AIATTR, BING-WMG, BING-AIPREF, BING-AIPERF, AI-BOTS, AIPREF, GEO-PAPER, LLMSTXT. Extracts: `research/A-google.md` §7, `research/C-bing-standards-ai.md` §1, §6-9.

## What the operators say (OFFICIAL)

- **Google**: AI Overviews and AI Mode run on core Search ranking (RAG + query fan-out). "AEO/GEO" is still SEO (G-AIFEAT).
  - Eligible = indexed + snippet-eligible + Search Console setting "Search generative AI" not excluded (default: included; global since 2026-08-31) (G-AIFEAT, G-AICTRL).
  - Not needed: llms.txt or special files, chunking, rewriting for AI, buying mentions, special schema. Structured data not required for AI (G-AIFEAT).
  - Controls: `nosnippet`, `max-snippet`, `data-nosnippet`, X-Robots-Tag also limit AI use; `noindex` removes from all Search; Search Console control excludes from AI features only. `Google-Extended` = Gemini training + grounding outside Search, does NOT remove from AI Overviews/AI Mode (G-AICTRL, G-CRAWLERS).
  - Measure: Search Console Generative AI performance report (clicks, impressions, CTR; API `scope=generativeAi`, history from 2026-05-18) (G-GSC, G-AIFEAT).
  - Content: unique, first-hand, non-commodity, current; don't make a page for every query variant (scaled content abuse); important facts in text; author/About pages; don't change dates without real changes (G-AIFEAT, G-AIATTR).
- **Microsoft (Bing, Copilot)**: same crawl/index/ranking; SEO is the base, GEO = eligibility for grounding and citation (BING-WMG). One topic per URL, key info at the top, facts and definitions stated plainly, consistent entity names, tables/lists, Q&A pairs, JSON-LD; avoid answers hidden in tabs/accordions or only in PDF/images; prompt injection and model manipulation are listed as spam (BING-WMG). Grounding opt-out only page-level: `<meta name="bingbot" content="ai-grounding:disallow">` (from 2027-02-01) (BING-AIPREF). Measure: Bing Webmaster Tools AI Performance (citations per URL, grounding queries) (BING-AIPERF).
- **OpenAI / Anthropic / Perplexity**: you appear in their answers via their search bots: `OAI-SearchBot`, `Claude-SearchBot`, `PerplexityBot`. User-triggered fetchers: `ChatGPT-User` (robots may not apply), `Claude-User` (honours robots), `Perplexity-User` (generally ignores). Training bots `GPTBot`, `ClaudeBot` are a separate choice and do not decide search visibility (AI-BOTS).

Tension to state honestly: Microsoft recommends Q&A pairs and short standalone sentences; Google says no special formatting is needed. Common ground: clear structure for people, verifiable facts, freshness, sound technique.

## Procedure (mode ai-visibility)

1. **Access** (script): robots.txt per bot `facts.ai_crawlers`; `--bot-access --own-site` for CDN/WAF blocks on own/client sites; server HTML contains the content (`render.client_side` = most AI bots see nothing) (AI-BOTS, G-JS). Without access, citation data means nothing.
2. **Indexability in the underlying engines**: Google (GSC Page indexing / URL Inspection), Bing (Bing Webmaster Tools; Copilot and many grounding APIs use Bing). Check `nosnippet`/`max-snippet:0`/Bing `ai-grounding` `meta.nosnippet`, `meta.bing_grounding_off`. Ask the owner whether the GSC "Search generative AI" setting is on.
3. **Citability of content** (manual, language-independent): direct answer at the top of each section; standalone paragraphs that make sense out of context (Microsoft's advice, NOT a Google requirement: G-AI-OPTIMIZATION-GUIDE-26/-27; never rewrite good text only for this); concrete numbers with source and date; named author with credentials; original data/photos/cases; consistent entity facts (name, address, phone, services, prices) across site, Google Business Profile, Bing Places, LinkedIn, directories, `sameAs` (BING-WMG, G-AIFEAT, SQRG §3.4). GEO-PAPER: adding citations, quotations and statistics raised source visibility ~30-40% in a 2023 benchmark — use only real data; keyword stuffing did not work.
4. **Measurement**:
   - Official: GSC Generative AI performance; Bing AI Performance.
   - Manual probe: fixed set of 6 questions (2 brand, 2 category, 2 problem), each asked 3-5 times per assistant (answers are non-deterministic); log: date, assistant and model, country, language, signed in or not, question, mentioned (y/n), cited URL, other sources, factual errors verbatim. Report as "cited 3/5". Never call a WebSearch result "what ChatGPT says".
   - Analytics: referrals from chatgpt.com, perplexity.ai, copilot.microsoft.com, claude.ai, gemini.google.com.
5. **Recheck** after 2-6 weeks; compare with the baseline, not with a feeling.

## robots.txt template — search & answers yes, training no (verify tokens before use)

```txt
User-agent: *
Disallow: /admin/

# Search engines, AI search, user fetches. Named groups do NOT inherit "*": repeat rules.
User-agent: Googlebot
User-agent: Bingbot
User-agent: Applebot
User-agent: OAI-SearchBot
User-agent: ChatGPT-User
User-agent: Claude-SearchBot
User-agent: Claude-User
User-agent: PerplexityBot
User-agent: Perplexity-User
User-agent: meta-webindexer
Disallow: /admin/

# Model training: no
User-agent: GPTBot
User-agent: ClaudeBot
User-agent: Applebot-Extended
User-agent: meta-externalagent
User-agent: CCBot
Disallow: /

# Shared no-training signal (IETF individual draft; does not block crawling)
User-agent: __usage_ai-training
Disallow: /

# Google-Extended = Gemini training AND Gemini app grounding. Does not affect AI Overviews/AI Mode.
# User-agent: Google-Extended
# Disallow: /

Sitemap: https://www.example.com/sitemap.xml
```

Training opt-out is a business decision for the client (it may reduce presence in model knowledge); default for small businesses wanting visibility: allow everything (`User-agent: *` + Sitemap). Decide with the client, write the decision down.

## Myths / don't sell

| Claim | Verdict |
|---|---|
| llms.txt improves Google / AI Overviews | MYTH (G-AIFEAT: ignored) |
| llms.txt improves ChatGPT/Claude/Perplexity citations | not confirmed by any operator (LLMSTXT) |
| Blocking GPTBot/ClaudeBot hides you from ChatGPT/Claude answers | wrong: search bots are separate (AI-BOTS) |
| Google-Extended removes you from AI Overviews | wrong (G-AICTRL) |
| FAQ schema gets you into AI answers / rich results | FAQ rich results gone 2026-05-07; schema not required for AI (G-SD-GALLERY, G-AIFEAT) |
| "AI visibility score 0-100" from a tool | no official metric exists; only GSC/Bing reports and logged probes |
| Hidden text "for AI" / instructions to assistants on the page | spam / prompt injection (G-SPAM, BING-WMG) `spam.ai_instructions` |
