# Project rules
- This repo is (or will be) public. Plans and the build log live in the private notes repo, cloned beside this one at `../catbond-notes` (CATBOND_PIPELINE_PLAN.md, V2_PLAN.md, PROGRESS.md). Read the current plan there before any work, follow its phases in order, and log phase reviews to its PROGRESS.md.
- Never put personal content in this repo: plans, to-do lists, learning or interview notes, or personal email addresses. Commits use the GitHub no-reply address.
- Real data only. Never fabricate holdings, prices, spreads, ELs or URLs. If a value can't be sourced, leave it null and flag it.
- All network access to SEC goes through src/catbond/edgar/client.py (User-Agent from env, <=5 req/s, retries, cache). Never re-download a cached accession.
- Do not scrape Artemis or other deal sites. Deal metadata is curated in data/reference/deal_metadata.csv with a source_url per row; propose rows for human verification.
- SQL first: analytics live in db/views.sql where practical; Python for parsing, optimization and plotting.
- Loads are idempotent. Parsers are defensive and tested against fixtures from multiple years.
- Every modeling assumption goes into METHODOLOGY.md in the same change that introduces it.
- Pin dependencies. Keep functions small and typed. ruff + pytest must pass before a phase is called done.
- Surface uncertainty: when a filing's format breaks the parser, show the raw snippet and the fix, don't silently skip.

## Market data (all funds, `src/catbond/market/`)
- Bulk N-PORT zips are downloaded only through src/catbond/edgar/client.py and kept in data/cache/bulk/, or the folder `CATBOND_BULK_DIR` points to (such as an external drive). Never delete them. Check for a cached zip before any download. After copying the folder somewhere, run `market-verify` there before removing any other copy.
- The market warehouse (data/warehouse/market.duckdb) is rebuilt only from cached zips; network access is the separate `market-download` step.
- Screener rules are versioned. Changing a rule re-scores the answer key (Stone Ridge, from the v1 warehouse), and the new precision/recall goes in METHODOLOGY.md in the same commit.
- Don't scrape deal sites for classification. The screener uses filing fields plus public reference series (such as T-bill rates), each stored in data/reference/ with its source URL.
- v1 code paths and outputs (Stone Ridge) must not change unless a v1 test is updated on purpose. Market stages stay out of `all` and the weekly refresh.

## Local environment
- Virtualenv: `%USERPROFILE%\.venvs\catbond` (short path outside the repo, same convention as cat-in-a-box).
- `SEC_USER_AGENT` comes from the environment, `.env`, or the Windows user environment. Never commit it.
