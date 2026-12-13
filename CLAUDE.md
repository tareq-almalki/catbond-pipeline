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

## Local environment
- Virtualenv: `%USERPROFILE%\.venvs\catbond` (short path outside the repo, same convention as cat-in-a-box).
- `SEC_USER_AGENT` comes from the environment, `.env`, or the Windows user environment. Never commit it.
