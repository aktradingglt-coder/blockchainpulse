# DECISIONS.md

Every ambiguous choice, with date, decision, alternatives and reason (PROMPT §1.2). Newest last.
Rule of thumb applied throughout: prefer the option that is **safer, more testable and more reversible**.

---

### D-001 · 2026-10-21 · Working identity for all placeholders
**Decision.** Product name `Research Desk (working name)`; legal entity `Research Desk (Private) Limited — working name, not yet incorporated`, country Pakistan; domain `example.com`; support email `support@example.com`; logo = generated text wordmark (`apps/web/public/brand/wordmark.svg`). All values live only in `config/product.yaml`.
**Alternatives.** Inventing a brandable name/domain.
**Reason.** PROMPT §2 rule 1 forbids inventing real-world identities; `example.com` is IANA-reserved. Owner task in STATUS.md and the Owner Launch Checklist.

### D-002 · 2026-10-21 · Python 3.12, uv workspace, one lockfile
**Decision.** `requires-python = ">=3.12,<3.13"`; a uv workspace where each `packages/*` and `apps/*` directory is a member with its own `pyproject.toml`; one root `uv.lock`. Import names are prefixed `rd_` (`rd_core`, `rd_data`, …) to avoid collisions with generic names like `core`.
**Alternatives.** Single flat package; Poetry; Python 3.13.
**Reason.** Workspace members enforce dependency direction (quant cannot import agents); one lockfile keeps pins exact; 3.12 is the floor named in PROMPT §4.1 and has the widest wheel support for the quant stack.

### D-003 · 2026-10-21 · numpy + pandas (not polars) for quant
**Decision.** Pure functions take/return numpy arrays or small typed dataclasses; pandas is used for calendar alignment and resampling at the edges; `pandas-stubs` for mypy.
**Alternatives.** polars.
**Reason.** statsmodels, exchange_calendars and pandas_market_calendars are pandas-native; one dataframe library only (PROMPT §4.1 "pick one").

### D-004 · 2026-10-21 · Valkey instead of Redis server
**Decision.** Run `valkey/valkey` (BSD-3-Clause) as the Redis-protocol server. Client library remains `redis-py`. Env var keeps the name `REDIS_URL`.
**Alternatives.** Redis 7.4 (RSALv2/SSPL), Redis 8 (RSALv2/SSPLv1/AGPLv3 tri-licence).
**Reason.** The self-hosted edition ships the server in the buyer's compose bundle; a permissive licence removes redistribution doubt. Protocol compatible, so swapping back is a one-line image change.

### D-005 · 2026-10-21 · Job queue: Dramatiq on Redis-protocol broker; Postgres is the source of truth
**Decision.** Dramatiq (Redis broker) for transport, retries with exponential backoff and the built-in dead-letter queue. Every research run's state lives in Postgres and is persisted after each transition; queue messages carry only IDs, so a lost message is recoverable by a reconciler that re-enqueues runs stuck in a non-terminal state.
**Alternatives.** Arq (asyncio-native but in maintenance mode), Celery (heavier, more moving parts), Postgres-only queue.
**Reason.** Mature retries and dead-letter out of the box; async actors supported; DB-as-truth gives resumability and idempotency independent of the broker.

### D-006 · 2026-10-21 · Scheduler leader election via Postgres advisory lock + unique job keys
**Decision.** The scheduler process holds `pg_try_advisory_lock(<constant>)` on a dedicated connection; only the holder fires. Each fire inserts into `scheduled_job_runs` with a unique key `(job_type, date, session)` so even two leaders cannot double-fire.
**Reason.** Two independent guards; both testable without timing tricks.

### D-007 · 2026-10-21 · Agent runtime: Anthropic Python SDK + our own orchestrator (deviation from §4.1 default)
**Decision.** Agents run on the Messages API through `rd_agents.llm.LLMClient` (wrapping `anthropic` SDK), with our own typed tool registry, per-agent tool allow-lists, state machine and evidence ledger. The Claude Agent SDK is **not** used in the production worker.
**Alternatives.** `claude-agent-sdk` (PROMPT default).
**Reason (checked 2026-10-21, docs/vendor-notes/anthropic.md).** (1) The Agent SDK spawns the Claude Code CLI as a subprocess and ships built-in Bash/Read/Write/WebFetch tools; PROMPT §6.4 and §14 require that agents reading untrusted text have *no* shell, network or write tools — with our own loop the tool list is exactly what we register, nothing to disable. (2) `allowed_tools` auto-approves rather than restricts, and nested subagents are allowed by default; "only the Director dispatches" is simpler to guarantee when we own dispatch. (3) §6.5 byte-for-byte replay needs every request/response captured at the HTTP-call level, which `LLMClient` does directly. (4) Batch API and prompt caching are first-class in the Messages API. Reversible: `LLMClient` is an interface.

### D-008 · 2026-10-21 · Auth: decided at P7, constraint recorded now
**Decision (provisional).** Must be self-hostable (no SaaS-only auth), support email + OAuth, TOTP MFA for admins, orgs/teams. Candidate: Better Auth (MIT, Next.js) issuing JWTs verified by FastAPI via JWKS. Final choice recorded at P7.

### D-009 · 2026-10-21 · Container images pulled via `mirror.gcr.io`, pinned by digest
**Decision.** Compose and Dockerfiles reference `mirror.gcr.io/<repo>:<tag>@sha256:<digest>`. Digests in docs/vendor-notes/containers.md.
**Reason.** Docker Hub anonymous pulls are rate-limited (hit during the build). The digest pins content regardless of registry; the mirror is a public Google endpoint. Owners may swap the registry prefix with no other change.

### D-010 · 2026-10-21 · FRED adapter off by default
**Decision.** Build and test the FRED adapter, ship with `provider_fred: false`. Source US yields/macro from primary US-government publishers first.
**Reason.** FRED's legal terms (search snippet, 2026-10-21) prohibit using FRED content to develop or train software including LLMs/generative AI; our product feeds values to LLM agents. Legal opinion needed → STATUS.md Blocked on humans.

### D-011 · 2026-10-21 · Live vendor endpoints unreachable from the build sandbox → cassettes recorded in CI
**Decision.** Contract-test cassettes are recorded by a GitHub Actions workflow (`record-cassettes.yml`, manual trigger, open egress, public keyless sources only; keyed sources need repo secrets). Until a cassette has been recorded from the live source, its file carries `"provenance": "schema-derived"` and the contract test reports it as such; CI fails the release gate (P11) if any cassette is still schema-derived.
**Reason.** Honesty rule (§1.4): never pretend a hand-built response was recorded.

### D-012 · 2026-10-21 · Observability defaults
**Decision.** structlog JSON logs with a secret-redaction processor; OpenTelemetry SDK with OTLP/HTTP exporter only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (otherwise a no-op provider); Prometheus `/metrics` on the API; Sentry only when `SENTRY_DSN` is set.
**Reason.** Zero external dependency in dev and self-hosted, full telemetry when configured.

### D-013 · 2026-10-21 · Billing: Paddle sandbox default, Lemon Squeezy fallback
Per PROMPT §2 rule 10. Pakistan seller onboarding/payout not confirmed from official docs → owner task (docs/vendor-notes/billing.md).

### D-014 · 2026-10-21 · Frontend package manager: pnpm (pinned via `packageManager` field)
**Reason.** Strict, content-addressed lockfile; available in the toolchain.

### D-015 · 2026-10-21 · Secret scanning: gitleaks in pre-commit and CI
gitleaks binary pinned by version and SHA-256 (`make tools`) runs in pre-commit (staged changes), in CI over the full
git history, and over every committable file (`scripts/scan_committable.sh`, ignored files such as `.env` excluded).
`tests/test_secret_scanning.py` plants keys of several shapes (including `redis://:password@`) and proves they are
caught. Fixture and eval directories are covered by the same scan, so no separate regex test is needed.

### D-016 · 2026-10-21 · Dramatiq licence noted (LGPL-3.0)
**Decision.** Keep Dramatiq (D-005). It is used unmodified as an imported library, which LGPL-3.0 permits in proprietary
products; the self-hosted bundle must ship its licence text and allow replacement of the library (Python packages are
replaceable by design). Recorded for the P10 licence-notice bundle.

### D-017 · 2026-10-21 · Worker logs: launcher configures JSON logging before Dramatiq starts
**Decision.** The worker starts via `python -m rd_worker.main`, which configures structlog JSON logging (with
redaction) in the Dramatiq supervisor process and then runs Dramatiq's CLI with `--skip-logging`, so neither the
supervisor nor its children use Dramatiq's plain-text formatter.

### D-018 · 2026-10-21 · Compose stack runs via `make dev` only
**Decision.** `infra/compose/compose.yaml` paths are relative to the repo root and require the generated `.env`;
`make dev` passes `--project-directory .` and `--env-file .env`. A CA bundle for TLS-intercepting proxies is staged
(git-ignored) as a BuildKit secret and is empty by default, so builds elsewhere are unaffected.

### D-019 · 2026-10-21 · Brand theme and fonts (§2 rule 3)
**Decision.** Neutral theme in `config/design_tokens.yaml`: near-white/near-black surfaces, one blue accent
(#1D4ED8 light, #7CB2FB dark), semantic green/red/amber, light and dark variants; every listed text/background pair
≥ 4.5:1 (`packages/core/tests/test_design.py`). Fonts: Inter (sans) and JetBrains Mono (mono), both SIL OFL 1.1.
**Alternatives.** Brand-like saturated palettes; system fonts only.
**Reason.** Finance readers expect restraint; one accent keeps charts legible; OFL fonts are free to embed in PDFs and
self-hosted bundles. Brand review is an owner task (STATUS H1).

### D-020 · 2026-10-21 · Defaults: USD, UTC, 7-day trial, 70% margin, launch exclusions (§2 rules 4–8, 11)
**Decision.** Display currency USD; server time UTC with each reader's IANA timezone in the UI (captured from the
browser at sign-up, editable); trial 7 days; minimum gross margin 0.70; target users = the default list in §2;
excluded coverage at launch = Pakistan-listed securities until a legal opinion is filed in `docs/legal/`.
**Reason.** These are the values PROMPT §2 prescribes; recorded here so every value in `config/product.yaml` has a
decision behind it.

### D-021 · 2026-10-21 · Sales countries and blocked jurisdictions (§2 rule 5, §13.1)
**Decision.** Sales worldwide by default, filtered by `config/jurisdiction_rules.yaml` on the buyer's billing
country. Automatically blocked: CU, IR, KP, SY, RU, BY and the Crimea/Donetsk/Luhansk regions (UA-43, UA-14, UA-09).
Pakistan (`PK`) is `not_yet_cleared` (no sales) until counsel advises on SECP Research Analyst Regulations.
**Alternatives.** OFAC comprehensive list only (CU, IR, KP, SY, regions) — narrower.
**Reason.** Safer superset of comprehensive US/EU/UK programs; easier to unblock a country later than to unwind
sales made into a sanctioned one. Syria's US sanctions were largely lifted in 2025, but it stays blocked until counsel
confirms (EU/UK and residual measures). Counsel review is owner task H7.

### D-022 · 2026-10-21 · Credit costs (§12.1)
**Decision.** Deep dive: quick 3 / standard 5 / extended 10 credits; Ask the Desk 1 credit per answer; screener run 1.
Trial 3 credits (= one quick deep dive), Starter 20, Pro 100, Desk 400 pooled.
**Reason.** PROMPT §12.2 expects a deep dive to cost about $1–2 in LLM spend before caching; pricing 1 credit at
roughly $0.40–0.50 of LLM cost keeps a standard deep dive (5 credits) inside the per-credit value of every paid
tier. To be re-derived from measured token usage at P11.

### D-023 · 2026-10-21 · Proposed tier and licence prices (§2 rule 7) — revised after P0 review rounds 2 and 3
**Decision.** Starter $49/mo ($539/yr), Pro $179/mo ($2,090/yr), Desk $719/mo for 5 seats ($8,450/yr); self-hosted
$1,999 once with 12 months of updates and $599/yr renewal. Status `proposed`.
**Basis.** (1) Comparables checked 2026-10-21 (`docs/vendor-notes/pricing-comparables.md`). (2) Pre-measurement
unit economics, encoded in `config/product.yaml → commercial.cost_assumptions` and enforced by
`test_every_paid_tier_meets_margin_guardrail_monthly_and_annual`:
- p90 proxy: every credit spent, at the **upper** cost bound of $0.40 per credit (≈$2 per 5-credit deep dive before
  caching, PROMPT §12.2);
- amortised house research (R1/R3/R4/R5 generated once for everyone): $3 per seat per month, i.e. ≈$500/month of
  house reports spread over ≥170 paying seats. Below that scale the house-report cost is a launch investment and the
  per-tier guardrail does not hold — stated here rather than hidden;
- merchant-of-record fee ≈5% + $0.50 per transaction (monthly: 12 fees a year; annual: one).
Margin = (price − LLM − house − fee) / price for the billing period:
| Tier | Monthly price → margin | Annual price → margin | Annual discount |
| --- | --- | --- | --- |
| Starter (20 cr) | $49 → 71.5% | $539 → 70.4% | 8.3% |
| Pro (100 cr) | $179 → 70.7% | $2,090 → 70.3% | 2.7% |
| Desk (400 cr, 5 seats) | $719 → 70.6% | $8,450 → 70.1% | 2.1% |
History: round-1 draft ($39/$149/$599, annual = 10× monthly) ignored fees; round-2 revision ($169/$649) still failed
on annual plans and omitted house reports (P0 review round 3, N3). Prices are deliberately conservative because the
cost bound is pre-caching; P11's measured cost model (`scripts/cost_model.py`) replaces the assumptions and may
allow lower prices or larger annual discounts. **Owner task.** Pricing confirmation (STATUS H6).

### D-024 · 2026-10-21 · Market-data vendors contracted: none (§2 rule 9)
**Decision.** `{{DATA_VENDORS}}` = none. Free/public sources (CFTC, SEC EDGAR, EIA, US Treasury/BLS/BEA, one crypto
exchange via CCXT) are built live in P1; FRED is built but off (D-010); commercial adapters (Twelve Data first,
Databento later) are built behind feature flags with fixture-backed tests. Contracts are owner task H5.

### D-025 · 2026-10-21 · Package dependency direction enforced by import-linter
**Decision.** `[tool.importlinter]` contracts in `pyproject.toml` (run in `make lint`, pre-commit and CI) encode
ARCHITECTURE.md §3.1; each new package adds its contract when it is created.

### D-026 · 2026-10-21 · Web container logs: Next.js defaults until P7
**Decision.** The Next.js standalone server only prints start-up lines in P0 (no request handling beyond the landing
page and health route). Structured JSON request logging for the web app (via instrumentation hook and the same
redaction rules) is delivered with authentication in P7, when the web app starts handling user data.

### D-027 · 2026-10-21 · COT freshness measured from the scheduled release, not the position date
**Decision.** PROMPT §5.4's COT windows (stale after 8 days, blocked after 15) are measured from the scheduled
public release (the Friday after the Tuesday position date, 20:30 UTC), not from the position date.
**Alternatives.** Measure from the Tuesday position date (literal reading).
**Reason.** Measured from Tuesday, the newest available report would be labelled "stale" every Wednesday–Friday
before a newer one exists — telling readers data is out of date when it is the latest there is. From the release
date, "stale" means a weekly release was missed, which is what the label should convey. Holiday-delayed releases
only delay the label. Implemented in `rd_data.adapters.cftc.release_time`, tested in `test_adapters_unit.py`.

### D-028 · 2026-10-21 · Zlib licence added to the dependency allow-list
**Decision.** Add `Zlib` to the licence gate's allow-list (`scripts/check_licences.py`).
**Reason.** NumPy (pulled in by `exchange_calendars`/`pandas` for P1 trading calendars) declares
`BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0` for bundled components. Zlib is an OSI-approved permissive licence
(attribution in source distributions, altered versions marked); it imposes nothing on a proprietary hosted or
self-hosted product beyond the notice bundle produced in P10.

### D-029 · 2026-10-21 · CCXT exchange for P1: Kraken Futures
**Decision.** The one CCXT exchange adapter built in P1 is Kraken Futures (public perpetual OHLCV, funding, open
interest, mark/index prices).
**Alternatives.** Binance, Bybit, OKX.
**Reason.** Contract cassettes are recorded from GitHub Actions runners in the US (D-011); Binance and Bybit refuse
US IPs for derivatives endpoints, so their responses could not be recorded or drift-checked. Kraken Futures serves
public endpoints to US IPs and has perpetuals on the majors. Display terms remain unverified (crypto-exchanges.md):
the adapter's licence is `byo_key_only` until the owner confirms them.

### D-030 · 2026-10-21 · Freshness origin: bar close and release time; fixed-width bars
**Decision.** Freshness is always measured from when data *became* true. Bars are judged from their close (a 1h bar
labelled 10:00 is as of 11:00). Macro and inventory series are judged from their release: FRED from the series'
`last_updated` (for a daily series never more than 3 days past its newest observation, as `last_updated` moves with
revisions and metadata edits: a week-old yield was labelled fresh because the series was touched the day before, P1
review round 29), EIA weekly series from the scheduled release (petroleum Wednesday, natural gas Thursday, 15:30 UTC
after the week-ending Friday), capped at the time we retrieved the data. Bars of a fixed width other than one
session (1h, 4h, 1w) get a rule derived from the daily-bar row of §5.4: stale once the next bar is overdue
(close + width + delay + 5 min), blocked after three missed bars (close + 3 × width + delay + 30 min). Intraday bars
count open-market time of the instrument's calendar (a Friday 15:00 ET equity bar is not overdue over the weekend);
bars a day or wider count wall-clock time. The delay of a delayed feed comes from the provider's recorded licence
terms, never from the caller. Because an estimated release is capped at retrieval time, two guards keep the cap
from hiding bad rows: the newest record may not be dated in the future, and an estimated release more than 12 hours
after retrieval (data held before it was published) refuses the response.
**Alternatives.** Measure from the observation/period date (the literal timestamp on the record); treat intraday bars
as crypto funding/OI.
**Reason.** The independent P1 review showed the literal reading blocks monthly and quarterly releases on release
day, labels EIA data stale three days after its release, and makes 1h bars permanently stale and 4h bars blocked half
the time. §5.4 does not list fixed-width bars; the daily-bar rule (1 missed bar stale, 3 blocked) is its closest row.

### D-031 · 2026-10-21 · Bad prints vs genuine moves: what is quarantined
**Decision.** Price series (bar closes, highs and lows; Treasury par yields, which are daily market prices): an
extreme change (robust z > 10 on log returns, MAD with a mean-absolute-deviation fallback) that comes back within two
points is a bad print and is quarantined. An extreme move in the last two points, or in the first two, cannot be told
apart from a bad print and is quarantined as *unconfirmed* until later bars confirm it; confirmed level shifts are
kept with a warning. A move beyond ×2.5 in one bar (a Treasury par yield: 1.5 points in a day) is implausible, so
its run and its confirmation extend to five points (three bad ticks in a row are not a market move), and one that
is not such a short bad print is never confirmed: every point after it is quarantined until the series comes back to
where it was before the move (within half the move and within the implausible bound), or to the end of the series
when it never does, however many points share it and whatever moves follow inside it — a genuine expiry roll, or a
second slip part of the way back (round 27: the newest six Kraken bars ×1000, ×10, ×3 or ÷1000, and the whole curve
×2 or ÷10 on its latest three days, were served as confirmed shifts; round 28: the rule was switched off by any later
extreme move, so a COT shift spanning the E-mini S&P September roll, and bars, Treasury curves or EIA weeks shifted
and then slipped again, were served fresh). A block inside the window is held whole and the points either side are
served.
The largest daily move of any tenor in the recorded 2026 Treasury file is 0.16 point. Volume is quarantined only when
100× away from the series' median. Macro series: values outside the series' physical range and reverting outliers are quarantined. For *flow*
statistics (monthly/quarterly releases such as unemployment or GDP) an extreme *latest* release is kept with a
warning. *Levels* — EIA weekly quantities, COT open interest, and daily market series such as FRED yields, FX and
commodity prices — are judged on relative changes: an extreme latest move is held until later observations confirm
it (P1 review rounds 3 and 5), and the implausible-move rule above applies with each series' own bound: an EIA
catalogue series' largest possible weekly change (crude stocks 40,000 thousand barrels), 1.5 points in a day for a
daily FRED rate in percent (the Treasury par-yield bound), and ×2.5 otherwise (round 28: EIA and FRED had no such
rule, so the newest weeks of crude stocks ÷10 or a block of weeks ÷10 inside the window, and the 10-year yield ×3 or
×10 on its newest days, were served fresh). Open interest is held only beyond ×3/÷3 (expiry rolls of
20–40% are shown and flagged); a move beyond ×3 that stays holds every week after it, not only the week of the jump
(round 27: every field of the newest two weeks ×10, which still balances, served the second week fresh). Holding the
newest points can leave a response too old to serve: it is then refused as stale rather than served fresh.
Non-finite numbers are refused by every canonical schema.
**Alternatives.** Quarantine only interior two-sided spikes (the original rule); quarantine every extreme latest
value, macro included.
**Reason.** A bad print on the latest bar is the most damaging error a report can repeat; holding it until
confirmation costs at most two bars and the freshness label says so. Official statistics are revised rather than
mis-printed, and hiding a genuine record release (e.g. April 2020 unemployment) would misstate the data.

### D-032 · 2026-10-21 · Licence tags: display and derived rights are independent
**Decision.** Add `display_only` to the licence tags: raw values may be shown, analytics derived from them may not.
`ensure_displayable` passes `display_ok`/`display_only`; `ensure_derivable` passes `display_ok`/`derived_only`.
**Reason.** PROMPT §5.1 makes derived analytics conditional on `derived_data_allowed` alone; some exchange and vendor
terms allow display but forbid derived data, which the three-tag model could not represent (P1 review round 1).

### D-033 · 2026-10-21 · Physical bounds and consistency checks (P1 review round 2)
**Decision.** Values that cannot be true are quarantined, never shown:
- EIA weekly stocks: ≥ 0 and below round figures above total U.S. working storage for the product (crude excl. SPR
  800,000 thousand barrels; gasoline 400,000; distillate 300,000; Lower-48 working gas 6,000 Bcf). These are
  engineering ceilings, not market data shown to users; refine against EIA's *Working and Shell Storage Capacity*
  report when the host is reachable. A series mixing units is refused.
- Kraken perpetuals: prices > 0, open interest and volume ≥ 0, funding within ±1% per hourly interval, and mark within
  3% of index (otherwise mark, index and the funding derived from the mark are quarantined; every one of the 211
  recorded perpetuals is within 1.0%, and round 34 found a mark ×1.05 served under the old 10%; a slip of 3% or less
  is not told from a premium). A contract's index must sit within 0.3% of the other contracts' indexes on its pair
  (every recorded pair within 0.03%; round 35 found an index ×1.009 served under the old 1%). A perpetual's 24h
  contract volume must match its 24h quote volume (within 10^-6): × the 24h VWAP for a linear (PF_) contract, equal
  for an inverse (PI_) one, whose contract is worth one quote unit; both hold to float precision on every ticker of
  the recording; else the volume is quarantined (P1 review rounds 24–25). A requested symbol the exchange did not
  return is reported. The mark must also sit within ×1.5 of the median of the same ticker's last trade, bid and ask,
  and the index within ×1.5 of the index the exchange's other contracts on the same pair carry (on the 211
  perpetuals of the recording: the mark within ×1.24 of its quotes, an illiquid FX perpetual, and the pair's indexes
  within 0.03% of each other), else mark, index and funding are quarantined; and the funding rate served (absolute
  funding over the mark) must agree with the ticker's own relative funding within 5% and in sign (within 2.6% on
  every perpetual of the recording), else the funding rate is quarantined (round 29: mark and index ×10 together,
  every price of the ticker ÷10, and the absolute funding ×100 or sign-reversed alone were served). The exchange
  quotes trades, bids, asks and 24h prices on the instrument's tick grid (every one of the 211 recorded perpetuals):
  a ticker with such a price off the grid has every figure quarantined, and so has one whose mark, index, open
  interest, volume and last trade are another contract's in the same response (only untraded expiring futures
  share them on the recording; round 44: a single-contract pair's every price x0.1 or x1.5, and PF_JTOUSD's ticker
  under PF_RENDERUSD's name, were served). Open interest has
  no close anchor: its ratio to the 24h contract volume ranges from 0.013 to 2,814 across the 205 recorded PF_ perpetuals
  that traded (209 perpetual tickers traded in all) (to the 24h quote volume, from 5e-6 to 3.6e7), so a slipped open
  interest is not detected within 10^4 of that range; beyond it the open interest is held (round 66).
- Bars (every source): a high more than 3× the bar's larger of open and close, or a low under a third of the smaller,
  is a bad print even when every bar shares it (a column keyed in the wrong unit, which the field's own series cannot
  show): the recorded Kraken bars' widest wicks are +3.0% and −4.5%; a genuine flash-crash wick beyond 3× would be
  withheld, not served (fails closed) (P1 review round 26). A response whose every bar is quarantined is refused.
- Treasury yield-curve CSV: a body cut off is refused as an outage — a last row with missing fields or a number cut
  short (Treasury prints every yield with two decimals), or a year's file that starts after the 7th of January (the
  file runs newest first, so a cut between rows loses the year's oldest days) (P1 review round 24). A tenor's yield
  more than 1.0 percentage point outside the band its neighbouring tenors draw that day (an end tenor: farther from
  the nearer neighbour than the two nearest differ, by more than 1.0) is quarantined, even when every day's value of
  that tenor shares it (the 10-year divided by 10, the 2-year doubled). The same holds for a run of adjacent tenors
  all on one side of the band of the tenors around the run (at an end, all beyond the two nearest tenors outside it),
  judged smallest run first and only against tenors still on the curve, so tenors keyed in the wrong unit together
  do not vouch for each other (round 27: 7Y and 10Y doubled, 20Y and 30Y ÷10, 2Y–5Y ÷10, the bills doubled). Measured only on the recorded 2026 file (201
  days): genuine curves stay within 0.08 of the band; the Treasury host is not reachable from the build environment
  for a longer calibration (STATUS) (P1 review round 26). Tenors keyed wrong together vouch for each other when
  they are the majority: with every tenor from 2Y out ÷10, or from 1Y out ×2, the genuine bills were the run judged
  off the curve and the slipped majority was served (round 29). An off-curve run of 3 or more tenors at one end of
  the curve splits the day into two blocks the file cannot arbitrate, so that day's whole curve is held; one or two
  end tenors against the rest are still held alone. Not detected: a whole file keyed in the wrong unit (every tenor
  of every day ÷10 or ×2) has no anchor in the file, and at low rates (bills near zero) the 1.0-point band does not
  see the bills ×10 (the round-29 reviewer's synthetic 2021-style file). Both need an outside anchor (the previous
  year's file fetched every time, or another source's curve) or a longer calibration than the one recorded year.
- COT: both the long and the short side (with spreading) must sum to open interest; rows for another market are
  rejected. Each position must give the share of open interest the row prints for it (`pct_of_oi_*`, one decimal):
  on the six recorded cassettes (3,840 shares) the recomputed share is never more than 0.05 point off, so a gap over
  0.06 fails the row's validation and refuses the response. Long and short swapped (every net position reversed,
  every magnitude plausible) was served in every report type (round 29); a swap that leaves the shares in place is
  now caught unless a category's long and short differ by under about 0.1% of open interest. Swapped together with
  their shares, or one category's columns moved into another's, the shares agree again (round 31: 70 of 70 such
  seeds served), so each week's positions must also move from the week before by the changes the row prints
  (`change_in_*`, open interest's too): on the six recorded cassettes (4,484 changes, report gaps of 6 to 8 days)
  they agree exactly in the futures-only reports and within 1 contract in the combined ones, so a gap over 1.5
  contracts per week marks the week. A wrong week breaks its own change and the next week's; when the weeks either
  side reconcile through both weeks' printed changes only that week is held, otherwise every week from it on (a
  swap kept in later weeks is consistent with itself). A week's positions and open interest scaled with its shares
  left alone (round 31: ×2 was served) no longer follow from the week before, whether its printed changes are scaled
  with them or not, so that week is held too. Spreading
  positions are held to the same two checks (round 36: other reportables' spreading ×2, ×0 or ×1.8 was served, the
  balance tolerance being 1% of open interest): the CFTC spells their share and change columns irregularly
  (`pct_of_oi_noncomm_spread`, `change_in_noncomm_spead_all`), and on the recorded rows all 960 spreading shares are
  within 0.05 point and all 944 spreading changes within 1 contract. A row dated other than a Tuesday, or the Monday
  before a Tuesday holiday, is malformed (round 37: the newest week dated a Wednesday or Thursday was served as of
  that day); of the 360 recorded rows, 354 are Tuesdays and 6 Monday 2025-11-10, the day before Veterans Day. A
  Monday stands only before a fixed-date federal holiday (1 Jan, 19 Jun, 4 Jul, 11 Nov, 25 Dec), the only ones that
  can fall on a Tuesday.
  The date must be written YYYY-MM-DD, and a row's Socrata `id` must begin with its report date (YYMMDD) and market
  code, as on 360 of 360 recorded rows (round 38: a 45-week window dated a week early was served fresh, each week
  labelled as the one before).
- Kraken ticker identity (round 38): a ticker's `symbol`, past its prefix, must begin with its pair's base and quote
  (229 of 229 recorded, ignoring case), or it is a rejected row (two tickers with their symbols exchanged served
  ETH's mark and open interest as BTC's); a ticker whose index is off its pair's other contracts has every figure
  held, open interest and volume included, as it may be another contract's ticker. A SEC ticker-map CIK named for
  two registrants (none of the 8,029 recorded CIKs is) has its tickers left out with a warning (AAPL's row carrying
  MSFT's CIK resolved Apple to Microsoft's filings). A Treasury newest day without a core tenor the day before
  carried warns `missing_tenors` (it was dated back to the last full curve without a word).
- Kraken tickers CCXT cannot parse (round 37: one markPrice "NaN" or "Infinity" made CCXT's funding parse raise for
  every ticker, an outage on the breaker) are set aside one by one as rejected rows, a typed schema refusal like any
  malformed ticker. SEC company facts take JSON numbers only (round 37: "1_000" and " 42 " were read by float()), and
  a duration's start present but empty is malformed (it was served as an instant): every value of 45 filers' 1.38
  million facts is a number and every start a date. Ratios of SEC facts are taken as differences of logs, as a
  subnormal fact underflowed a quotient to 0 and the QA's own math error became an outage; round 51 found three more
  quotients (diluted EPS or diluted shares 5e-324: a math domain error, a ValueError, opened the breaker), taken
  apart the same way, and any ValueError from a check is now a typed data-quality refusal, never an outage.
- Rows copied forward (P1 review round 30, widened in round 31): a COT week whose every position and open interest
  repeat the week before, a Treasury day repeating any earlier day of the file in every tenor (round 35: older
  curves replayed as the newest days were served; of the 20,100 pairs of recorded days none share more than 12 of
  their 14 tenors), and a bar repeating the bar before in
  open, high, low and volume (its close touched or not; a bar without volume, as FX, only in full) are held. A
  Treasury copy with one tenor nudged is not caught: a genuine quiet day (2026-02-03) moved only two tenors, by 0.01.
  EIA's petroleum stocks (thousand barrels, which never repeat to the barrel) hold a week equal to the week before;
  catalogue series hold a week not dated the week-ending Friday; and their lower bounds are a small fraction of what
  U.S. storage holds in any week (10,000 thousand barrels for each petroleum stock, 50 Bcf for working gas), so the
  series keyed in million barrels under the same unit is refused (round 32). Natural gas storage (whole Bcf, where
  a week without net change can happen) is not checked for repeats.
- Calendars for bars (P1 review round 32): a Twelve Data daily bar dated a day the market does not trade (an
  equity on a day that is not an NYSE session, FX or a commodity on a Saturday) is held. Kraken's candles chain,
  each opening at the previous close (59 of 59 recorded): where at least 90% of a response's adjacent candles
  chain, a break holds the candle before it and every candle to the next break or to the end (a block keyed off, a
  slipped close, a level shifted from there on), among candles no other check held. A slipped close on the newest
  candle has no successor to show it; it is caught only beyond the price-spike bounds. A suspended Kraken contract
  is quarantined. Unadjusted splits in Twelve Data equity bars stay a warning (no corporate-actions source yet). A
  candle time Kraken sends twice is reported (CCXT keeps one; round 34 found it dropped without a word). A COT row
  whose commodity code is not the first three characters of the market code asked for (true of every recorded row)
  is another market's row re-keyed and is rejected, and a response carrying several names for one code reports them
  (round 35). (none in the recorded COT weeks of 6 series, the 200 recorded Treasury days or the
  recorded Kraken bars); bars also hold every close inside a run of 5 or more identical closes anywhere in the window
  (the stale-quote check saw only the end). Macro series (FRED, EIA) are not checked for repeats: a policy rate stays
  the same for weeks. A Treasury row dated a Saturday or a Sunday is refused (never published), and one dated a
  weekday exchange holiday other than Good Friday (Labor Day, Thanksgiving) is held, not refused, as the bond market
  opens on Good Friday and on some unscheduled exchange closures (round 30: a weekend row made a blocked response
  look merely stale). A Kraken contract's index must sit within 0.3% of the median index of the pair's other
  contracts (they agree within 0.03% on the recording), so a whole ticker scaled together (its mark, index, quotes
  and funding consistent with each other) is held.
- Corporate actions: an unexplained split-ratio jump blocks the series only when split dates come from a
  corporate-actions source; without one (Twelve Data today) it is a warning, because a genuine −33% or ×2 day cannot
  be told from an unadjusted split.
- EIA catalogue series also carry a maximum weekly change (crude 40,000 kbbl, gasoline and distillate 25,000 kbbl,
  working gas 500 Bcf — above any recorded weekly build or draw); a week beyond it is held, and so is every week
  after it until the series comes back (D-031), wherever the move sits (round 28: only the latest week was checked,
  so the newest weeks or a block of weeks inside the window ÷10 were served).
- Treasury curves: a row is read from quotes at about 15:30 New York time, so a row dated a day that has not reached
  that time at retrieval has not happened yet and is refused, as CFTC and EIA refuse their future rows (round 28).
- Percent series (FRED) have a floor of −100% and no ceiling: hyperinflation and some lending rates exceed 100%.
**Reason.** P1 review round 2 seeded each of these through the adapters and they passed QA; the bounds are wide
enough that no genuine value approaches them.

### D-034 · 2026-10-21 · Circuit-breaker probes cover a whole fetch; bounded responses
**Decision.** In half-open state the single admitted probe belongs to one *fetch* (a context token), so providers
that need several HTTP calls per fetch (FRED: series + observations; Kraken: instruments + data) can complete it and
close the circuit. Success is recorded only after a body parses and clears the last error shown on the status page. A probe that ends
without a verdict (rate-limited, bad request) is given back at once. HTTP 401/403 count as failures, so a revoked
key shows the source as down.
Responses above 64 MB are refused without buffering, and one call waits at most 60 s in total between retries
(a longer `Retry-After` is reported as `RateLimited` with the hint, for the caller or scheduler to honour).
**Reason.** P1 review round 3 showed a multi-call provider could never recover once its circuit opened (the second
call met the taken probe), and that `Retry-After` × retries could stall a fetch for minutes. A parser error is a
typed `ProviderDown` counted on the breaker for every error class a body can raise: round 33 found a `RecursionError`
from deeply nested JSON (D-037) and round 34 a `csv.Error` from a field past the CSV reader's limit (a 200 KB HTML
page where Treasury's CSV should be) escaping untyped; both are now in the malformed set. A body can also carry a
number a client library spends unbounded memory or CPU expanding before it raises anything (round 63: a Kraken
precision of 3e9 raised `MemoryError` after 69 s, a mark of "1e99999999" took 430 s of CPU on the event loop); the
error classes cover what a parser raises, not what it costs, so a Kraken body is first checked against the bounds
its numbers keep (D-036, round 63), and "bounded responses" bounds size and waits, not parse time on its own.

### D-035 · 2026-10-21 · QA always sees at least 30 points of history
**Decision.** Every series adapter fetches at least `QA_CONTEXT` = 30 points (bars, weeks, days) whatever window was
asked for, runs every quality check on that history, and trims the response to the request afterwards. For a
`since` window the extra history is sized by how many bars the window can hold by now (an incremental poll "since
the last stored bar" may hold only a few). Gap checks block only on gaps inside the returned window. Early in a
year the Treasury adapter also fetches the previous year's file as context (never returned). A series still too
short to check reports "bad prints could not be checked" as a warning rather than passing silently. Week-on-week
open-interest moves are held only beyond ×3/÷3 (expiry rolls of 20–40% are shown, flagged). EIA supports weekly
series only until monthly/quarterly periods and release calendars are modelled; unlisted weekly series assume the
earliest (Wednesday) release so a genuine release is never refused as "not yet published".
**Reason.** P1 review round 4: with a short window (`limit=2`, `weeks=4`, a six-day January file) the bad-print and
stock-move checks had fewer than the 11 points they need, so a ×50 latest close passed as fresh.

### D-036 · 2026-10-21 (rev. 2026-11-12, round 26) · SEC company facts: scale errors, not restatements
**Decision.** An XBRL fact entered at the wrong scale (thousands as units and the like) is exactly a power of 1000 off,
and nothing in the filing marks it. `rd_data.adapters.sec_scale` finds such facts from the rest of the same EDGAR
response, and holds them (quarantine) or flags them (kept, with a warning). The evidence, in turn:
1. *Neighbouring periods.* The median of the 4 nearest periods of the same concept, unit and duration, as reported by
   other filings, within 5 years of the fact (a filer's figures from decades ago say little about today's scale).
   - A fact more than 10^3.5 away is held.
   - On a stable concept (typical distance under 10^0.15), a fact more than 10^2.5 away and within 10^0.5 of a power
     of 1000 is held.
   - Anything else more than 10^2.5 away in the 4 newest filings is flagged.
2. *The same period in several filings.* Facts are grouped by scale. The group clearly nearest its neighbours (by
   ≥ 10^1, judged without the disputing filings' own values) is kept; groups a power of 1000 from it are held. When
   the neighbours do not decide, a group two or more filings report beats a single filing's value; otherwise both
   filings' facts of that concept are held. A filing is held whole when most of what it shares with
   other filings is a power of 1000 off. Currency amounts of $1M or more with four significant digits that two filings
   report exactly 10 or 100 apart (within 10^0.0005) are a slipped decimal too, judged by half a step (round 27: the
   newest filing's comparative equity, assets and revenue ×10 or ÷10 were served); per-share amounts and share counts
   are restated exactly by splits, and WFC's fees rounded to $1M and $10M sit exactly 10 apart in clean data.
3. *Sums across periods.* Year to date = earlier year to date + latest quarter, the parts usually from different
   filings. A sum that rescaling one filing's facts by 10, 100, 1/10 or 1/100 makes hold exactly (within 0.1% of its
   smallest term) holds that filing's facts when they sit on the slip's side of their history and the other filing's
   do not sit the step off theirs: a second quarter's statement keyed in the wrong unit breaks its half-year against
   the first quarter's genuine filing. Only figures of four or more significant digits beyond their rounding unit
   count (GE's $5M and $10M NCI shares of OCI add up after such a rescale by chance), and the tolerance is the
   smallest term's (a restated BRK 2022 half-year a tenth of which nearly matched two offsetting quarters, judged
   against the largest term, held two genuine facts) (P1 review round 26). A single fact slipped on its own (the
   quarter ×10, a tenth or sign-reversed beside its filing's genuine year to date, which a whole-filing rescale
   cannot repair) is held when rescaling or flipping that one fact alone makes the sum hold exactly, it sits that
   step (or opposes its history in sign) from its history, and no other single fact of the sum does; its table
   sibling (the same filing's other figure of that concept to the same date) is held with it (round 32: MRK's third
   quarter revenue ×10, 9M 50,978 = H1 32,893 + Q3 18,085, was served, as were single quarters at 13 of 30
   out-of-sample filers). A slipped figure with no sum to repair it (an annual 10-K figure whose fourth quarter is
   not tagged) is not caught this way.
4. *The same year.* A year-to-date fact against the same year's shorter year-to-date from other filings, judged on the
   ratio the concept shows in other years (at least 3 years, spread under 10^0.3).
5. *The filing's own comparatives.* A newest-period cell about a power of 1000 from the prior years the same filing
   reports beside it (at least two, agreeing within 10^0.5).
6. *Exact relations within one filing and period*, solved together where they share facts:
   - US-GAAP identities: income tax = current + deferred = federal + state + foreign (and each part's breakdown),
     taxes paid, pre-tax domestic + foreign, SG&A, liabilities and equity = assets;
   - statutory tax = statutory rate × pre-tax income;
   - statement identities, each term under whichever of its usual tags the filing uses: change in cash (either cash
     tag) = operating + investing + financing (+ FX, under any of three tags, when reported); comprehensive income =
     net income + OCI (parent portion, or total); comprehensive income including NCI = profit + OCI, and = the
     parent's + the NCI's, and (for filers with no profit line) = net income + NCI share + OCI, in total (843 of 855
     clean instances within 0.1%) or as the parent's and the NCI's (384 of 439); profit = net income + NCI share; net income = income from continuing operations + discontinued operations, the parent's
     shares (355 of 437: C 149 of 149, MMM 32 of 32, GOOGL 11 of 11, GE 163 of 245); income from continuing operations
     including NCI = the parent's + the NCI's share, of continuing operations (155 of 201: C 69 of 74, GE 86 of 127) or
     tagged as the NCI's share of net income (288 of 406: C 149 of 149, GE 135 of 233, MMM 4 of 24); income from
     continuing operations (or profit, or net
     income) = pre-tax income − tax, with equity-method income added after tax where the pre-tax line excludes it;
     pre-tax income = revenue − costs and expenses, and = operating income + non-operating income (1,327 of 1,383
     clean instances within 0.1%: AAPL 228, MSFT 221, MMM 225, AMZN 225, GOOGL 143, NVDA 123 of as many, META 162
     of 178, GE 0 of 40; round 27); operating income = gross profit − operating expenses, and =
     revenue − costs and expenses; a bank's revenue = net interest income + noninterest income (588 of 588 clean
     instances within 0.1%), and so is its net revenue where tagged as such (223 of 223, JPM and WFC); a bank's
     pre-tax income = net revenue (either total, or its two parts) − provision for credit losses − noninterest expense
     (223 of 223 with net revenue, 365 of 373 with `Revenues`, 637 of 645 with the parts; every miss is a BAC 2010–11
     filing); a bank's net interest income = interest income − interest expense (892 of 892: JPM 227, WFC 225, BAC
     225, C 215; it applies at no other filer); net interest income after the provision = net interest income −
     provision (with the total provision 370 of 478: 365 of 365 at JPM and WFC, 5 of 113 at C; with the loan-loss
     provision alone 178 of 198: 176 of 176 at C, 2 of 22 at JPM; with the loans' credit-loss expense, as C tags its
     provision since CECL, 42 of 75: 39 of 39 at C, 3 of 36 at JPM; an instance that does not close is left alone); revenue = contract revenue + other revenue (90 of 90, one filer); liabilities and equity
     = liabilities + equity (including NCI, or the parent's and the NCI apart) + temporary equity where reported (in
     total, or the parent's and the redeemable NCI apart; clean instances closing per variant: 1,710 and 1,736 of
     1,762 with total equity, 849 and 889 of 889 with the parent's and the NCI apart); equity including NCI =
     the parent's + NCI (934 of 935); equity = common stock + paid-in capital (or the two as one line, or, for a
     filing with no paid-in-capital line, no-par common stock alone, as XOM tags it) + preferred (at par, or
     including its paid-in capital as JPM and BAC tag it) − treasury stock + AOCI + retained earnings (1,195 of 1,347
     with the lines apart; 305 of 394 with one line; AMZN 138 of 138, JPM 130 of 140, C 132 of 132; WFC (21 of 138)
     and most BAC filings (8 of 96) do not close). With treasury stock tagged as a negative amount (a convention filers do
     use: GE re-tagged it so in 2015) the same relation is kept as a veto only: where it closes exactly as reported,
     its facts are taken as consistent, and neither a rescale nor a flip of them counts as a repair. AOCI has no such
     convention in the calibration set (the opposite sign closes 1 clean instance of 1,741, by coincidence), so AOCI
     flips are repaired. The NCI's share of OCI tagged with the opposite sign (C's 2011–14 filings) is likewise a
     veto only: as an ordinary identity it held 29 genuine Citi facts; cash-flow-hedge and
     AFS OCI
     rollforwards; gross profit; current + noncurrent assets and liabilities. Several of these do not fit every
     filer's statements (a net-income line that includes discontinued operations, costs that include non-operating
     items, total OCI that includes the NCI's share): a relation that no repair below explains is left alone, and one
     that closes only loosely never vetoes a sign repair;
   - changes = closing − opening balance (goodwill, cash);
   - relations whose lines and signs vary by filer (rate reconciliation, OCI and its parts, the unrecognized tax
     benefit rollforward): the signs are learned from the filing's own table, and the relation is used only if they
     close it in all its years but at most one (and in at least two). Among sign assignments closing the same years,
     the one with the smallest residual wins: a line tiny next to the table's balance closes it within the tolerance
     with either sign, but only its true sign leaves no residual. Tables of more than 12 lines are not learned.

   A relation counts as broken evidence only if rescaling a minimal group of its facts by a power of 1000 closes it,
   and only if the rescaled facts and the rest are both needed for it to close. That group is held if its own history
   (other filings, or failing that its own comparatives as evidence against it) blames it. Otherwise the facts of the
   relations it closes are held. A relation that closes exactly as reported (within 0.1%) must stay exact under a
   repair, not merely within 1%. Statement identities and footnote tables are searched for rescales as separate
   systems (joined, the tax table would be too large to search whole). When no rescale explains a broken relation,
   flipping the sign of one fact may, closing it exactly (within 0.1%: reported figures are exact up to rounding, and
   a flip that lands inside the 1% tolerance is a coincidence) without breaking any relation of the joined system
   that closes exactly as reported, so a total another identity confirms is never the one flipped. Relations that
   close only loosely, and relations whose signs were learned from the filing (they adapt to a sign error carried
   through a whole filing, as a flipped tax total in every column of a 10-K), do not veto a flip. The fact is held when its sign opposes
   most of its (at least two) neighbouring periods, or when it is the only fact whose flip closes that relation;
   otherwise nothing is held. Headline totals over trailing periods are also checked: trailing twelve months = the
   last fiscal year + this year to date − last year to date, each part from the same filing where it reports it.
   These relations chain periods together, so each is checked on its own: a flip that closes one exactly, without
   breaking any relation that closes exactly as reported, is held as above. A slipped decimal (one fact typed 10× or
   100× off, or a tenth or a hundredth) is found the same way: when no power-of-1000 rescale explains a broken
   relation, rescaling one fact by 10, 100, 1/10 or 1/100 that closes it exactly (within 0.1%) without breaking any
   relation that closes exactly as reported explains it. The facts whose rescale closes it and that sit about that
   far from their own history are held; with no history to decide, every one of them is. Relations whose signs were
   learned from the filing are not repaired this way (on clean data one JPM 2013 tax-benefit line closed so by
   coincidence). Several facts slipped together (two totals, a revenue and its cost) are found by the same group
   search as power-of-1000 rescales, with steps of 10 and 100 that must close exactly; it runs over statement
   identities and footnote tables joined (a pair such as assets and liabilities-and-equity still equal each other,
   but each breaks its own statement identity), and history blames a side by half the step. Every fact of such a
   group that has history must sit about the step from it (within 10^0.5): without that, groups of small lines whose
   rescale happened to land inside the 0.1% tolerance of a large relation held 31 genuine JPM 2009 and GE facts.
   A whole statement keyed 10× or 100× off, or with every sign reversed, inside a column that is otherwise genuine
   (an income or cash-flow statement is 30–50% of its flow column, so the column's median does not move) is too large
   for that group search. It is grown from a term of a broken relation along the relations that close exactly as
   reported (their terms add up with it, so they share its scale or sign); 60% of the grown facts with history must
   sit the step off it (within 10^0.5) or, for a flip, have the opposite sign to it; the period's other facts that
   moved too, and are tied by no relation that closes as reported to a fact left out, join it. The statement is held
   when rescaling or flipping it closes the broken relation exactly (within 0.1%), needing both sides. Where the
   relation ties a flow statement to balances it does not contain (the change in cash against closing minus opening
   cash, with or without disposal-group cash, as GE and TSLA tag it), that exact closure is the evidence: a rescaled
   statement need only sit on the slip's side of its history at the median (a fast grower's genuine flows sit far
   above theirs: NVDA's cash flows at a tenth of their value sit only 10^-0.2 to 10^-0.6 below their history), and a
   flipped one need not oppose its history at all (financing and exchange flows change sign on their own). Flips are
   tried only there: tables and rollforwards change sign conventions between filings in clean data, and trying flips
   on them held 231 genuine C, GE and TSLA facts. A slipped cash-flow statement also takes its period's cash-flow lines by element
   name (proceeds, payments, repayments, working-capital changes), which swing so far on their own that a slipped one
   can sit on its history (XOM debt repayments genuinely 10^1.0 above theirs). This search runs before the smaller
   groups, which could otherwise split the statement (two balances close a cash change across two years). Facts that
   close a relation exactly with held facts are held with them when both sit off the rest of their column on the same
   side (by 10^0.25 or more at the median): a slipped figure cannot add up exactly with genuine ones of its size
   (GOOGL 2026 pre-tax income and tax, 10^0.3-0.5 below their history beside a held net income). Measured against
   their history instead of their column, AMZN's genuine 2025 growth (every flow 10^0.3-0.5 above its history)
   carried one held tax line into 17 genuine lines. Income to common stock equal to a held net income of the same
   filing and period (within 10^0.05) is held with it, so the EPS ratio weighs EPS and shares against it; on clean
   data this adds the two META 2012 figures beside its held net income (337 clean holds). A change in cash that no
   statement closes around as reported (MMM's 2026 statement leaves a discontinued-operations flow untagged, so its
   own identity breaks every year) is grown from itself alone: it takes only the period's facts that moved with it,
   not every cash-flow line by name; MMM's statement 10×, 100× or ÷10 off, or flipped, then holds all but the 2–3
   lines that sit on their history at the slipped value. A lone term of another rollforward is left alone: trying
   flips on GE's and TSLA's goodwill rollforwards (filers report the goodwill change under either sign) held 34
   genuine facts.
   Before restricted cash joined the statement (filings before 2018), the change in cash runs between cash and cash
   equivalents alone, and that tie is checked too (969 of 987 clean instances close), as is GE's to its cash including
   discontinued operations (40 of 40; round 27: whole cash-flow statements ÷10 in 2015 and 2019 as-of snapshots were
   served at AAPL, GOOGL, XOM, TSLA, GE and others). A lone change in cash is rescaled by any step its moved siblings
   share: it swings too far for its own history to show the slip's side (TSLA's 2015 change ÷10 still sits 10^0.27
   above it). The bottom of
   an income statement flipped together (net and comprehensive income, OCI, EPS) closes its own relations and breaks
   only net income = pre-tax income − tax: a flip is tried there from net, comprehensive or continuing-operations
   income, grown along the relations that close as reported, and held when it closes that relation exactly. A held
   non-operating line does not carry the relations it closes into its totals (it swings on its own, and a slipped
   one is repaired by its relation): AMZN's genuine 2026 non-operating income, held beside an earlier filing ÷1000,
   otherwise carried its whole genuine half-year statement. Relations that balance within 1% but not exactly are tried
   too, for rescales only (flips only where a relation is broken beyond 1%: GE's genuine 2015 loss, its OCI tagged
   twice, closed a merely inexact relation once flipped and held 126 genuine facts): a small NCI share keeps MMM's
   profit = net income + NCI share within 1% when net income and profit slipped ×10 together.
   A broken relation that nothing above explains, in a relation the filer's other filings close (at least four other
   instances, 95% of them within 1%), shows a figure entered wrong by some other factor (assets ×1.5 beside
   liabilities and equity), but it cannot be told from the filer's own tagging of that period: holding such breaks
   held 201 more genuine facts on clean data (GOOGL's newest equity components, JPM 2009 totals, BRK comprehensive
   income). Its facts in the
   four most recent filings are flagged instead (kept, and named in the quality report for review); on clean data
   the flag marks 19 recent facts at 2 of the 15 filers (MMM cash-flow totals beside a disposal-group line, GOOGL's
   newest equity components) (P1 review round 26).
6a. *Ratios at the filer's own level.* EPS × weighted shares = income to common stock (diluted and basic, and
   diluted EPS × basic shares for filers that tag no diluted share count, as XOM; income available to common stock
   where the filing tags it, else net income), and cash is nearly all of cash including restricted cash (either
   total's tag), hold at a level of the filer's own rather than exactly. EPS: preferred dividends still move the level
   of a bank that tags no income to common stock by up to 10^1.5 (C, 2009), so an instance is a slipped decimal only
   when its level sits 10 or 100 times (within 10^0.1) from the filer's median level; no clean instance of the 15
   filers sits there, EPS of any size included. Against net income, BAC's genuine FY2011 EPS ($0.01 on $1.4B of net
   income, nearly all of it preferred dividends) sat 10^-1.09 from the level its 2012 10-K's history showed and was
   held in the 2012–14 10-Ks; against income to common stock it sits at 10^0.09 (round 26 regression check) (three 2008–10 NVDA filings sit exactly 10^3 off, shares tagged in thousands, which this rule leaves
   to the power-of-1000 checks). Stock splits move EPS and shares together and leave the level alone. Cash: its share
   of the total moves at most 10^0.27 from a filer's level in clean data (META, 2026), so any move of 10^0.5 or more
   is a slip. A term confirmed by an exact relation of its own filing (net income, the cash total) is not blamed; of
   the others, the one clearly farthest from its history is held, else all of them. An EPS instance at its usual
   level (within 10^0.3, EPS × shares of net income's sign) although one of its terms is held moved with that term
   (net income and EPS slipped together): of EPS and shares, the one history clearly blames (by 10^0.25 over the
   other) is held with it. Looser, this held 29 genuine NVDA 2008–10 and META 2012 EPS facts next to held share
   counts and income. When an EPS ratio slips while net income's identities close, and net income's whole flow
   column sits within 10^0.5 of that step off its history, the statement was keyed in the wrong unit: the column is
   held, not EPS, also when a size bound held net income first (a fast grower's genuine column sits up to 10^0.4
   above its neighbours, NVDA 2026, too far for the column rule of rule 11 alone).
   A balance that the cash ratio blames by a step of 10 or 100 takes with it the balances of its filing and date that
   sit the same step off their history: a balance sheet keyed in the wrong unit beside a genuine cash total need not
   break any exact relation (GOOGL leaves $18B of its equity untagged; seeded ÷10, its assets $92.2B were served).
   Diluted EPS sits within 10^0.3 of basic EPS in clean data (cents rounding of small EPS), so a move of 10^0.5
   between them is a slip, and basic EPS beside a held diluted EPS it agrees with is held with it. An income that
   another EPS instance of its period agrees with (at its usual level) is vouched for: it is neither blamed nor taken
   for a slipped statement, and the EPS that disagrees moved (AMZN's genuine 2026 income sits 10^0.5–0.7 above its
   history, where a statement keyed 10× off would, so its diluted EPS ÷10 held the genuine income statement; GOOGL's
   diluted EPS ÷10 blamed its genuine income to common, its EPS history broken by the 2022 split). Income to common
   beside a held net income it does not equal is not what an EPS keyed with that net income agrees with: the
   instance is weighed against the held net income instead (GOOGL 2026, net income and both EPS a tenth of their
   value beside a genuine $174.7B to common, served its EPS).
6b. *Parts over their totals.* A never-negative part more than twice its never-negative total in one filing and
   period (current assets, cash, PP&E, goodwill, intangibles, inventory, receivables, loans and securities of total
   assets or of liabilities and equity; deposits, current liabilities, payables and long-term debt of total
   liabilities; cash, inventory and receivables of current assets; payables of current liabilities; cost of revenue of
   costs and expenses): one of the two slipped. No clean part exceeds its total by more than 6% (MMM's Q3-2022 cost
   of revenue over its costs and expenses; one BAC 2008 total of assets tagged 0) and genuine shares reach 0.84, so a
   decimal slip of a large part lands far past the bound; a part under a fifth of its total ×10 does not (round 34:
   59% of clean inventory and 41% of payables sit below 0.2 of their totals), and rule 11a judges those. History blames one, else both are held; a held total takes the
   twin it equals (assets, liabilities and equity) with it, as no identity sees two totals slipped together where
   neither has parts tagged that close. Whichever check holds one twin, the other, equal to it and more than 10^0.5
   from its own history, is held too. Round 55: an asset part x10 landing between 1 and 2 times total assets was
   served at 25 of 39 filers (MSFT's goodwill 1,196B for 120B beside assets of 779B). No genuine part of total
   assets, of liabilities and equity, of current assets or of current liabilities exceeds its total on 123 filers
   (a shell whose only asset is cash reaches 1.000; PP&E 0.992, securities 0.979, goodwill 0.795), so a part of one
   of these totals over 1.01 times it is held (at 1.1 BA's goodwill x10, 1.041 times its assets, was still served);
   the other totals keep the bound of 2 (cost of revenue reaches 1.059 of costs and expenses). The 45 calibration
   filers hold 1,478 -> 1,478 facts.
7. *Impossible size.* A currency fact is held when it exceeds a multiple of the company's total assets. Total assets
   is the median of the 4 nearest period ends, from other filings, held facts left out. The multiples were measured on
   the 15 filers below with the bound itself switched off:

   | Lines | Held above | Largest clean value |
   | --- | --- | --- |
   | Tax amounts (expense and parts, reconciliation, taxes paid, deferred and uncertain tax) | 1× | 0.43× (about 30,000 facts) |
   | Changes in balances (working capital, period increases) and OCI | 1× | 0.34×, 0.61× and 0.14× |
   | Cash-flow lines (gross proceeds, payments, repayments; net cash by activity) | 2× | 0.96× (AAPL purchases of securities) and 0.72× |
   | Revenue, cost and purchase lines | 20× | 2.34× (AMZN 2011 pro-forma revenue; 2.33× reported revenue) |
   | Everything else | 3× | 1.51× (XOM gross PP&E) |

   The only clean values above 3× outside revenue and cost lines are option intrinsic values that were themselves
   entered at the wrong scale (NVDA FY2012–13, up to 14.9×; MMM Q1-2022, 4.1×): they are now held. Revenue and cost lines get a wide bound because asset turnover is higher for low-margin distributors
   and traders than for any calibration filer; a ×1000 error still lands far above it. Exempt:
   - companies under $10M of assets;
   - derivative notionals and client assets under management, custody or fiduciary care;
   - cumulative equity balances (paid-in capital, retained earnings or deficit, total equity, treasury stock), as
     instants only: their flows and AOCI are bounded;
   - dei market values.
8. *Spreading.* A held fact's siblings in the same table, a filing's column once mostly held, one statement of one
   of a filing's periods once mostly held (its cash-flow statement — the lines named as cash-flow lines or as the
   non-cash adjustments to net income — or its income statement and notes, apart), and relations that close around a
   held fact whose other facts are off their own history too, repeated until nothing more is held (round 28: a
   cash-flow statement held ×10 served its deferred taxes and other non-cash items, and an income statement held for
   reversed signs served its continuing operations, pre-tax income and EPS).
9. *Balance jumps.* A balance in a recent filing that moved more than 10^2 from the previous period end is flagged.
10. *Impossible signs.* A negative value of a balance or total that cannot be negative is held: assets, liabilities,
    their current parts, liabilities and equity, cash, PP&E, goodwill, intangibles, inventory, receivables, payables,
    long-term debt, contract revenue, cost of revenue and of goods sold, a bank's interest income and noninterest
    expense, common stock at par and share counts, and (round 26) operating expenses and their lines (costs and
    expenses, R&D, SG&A, G&A, selling and marketing, advertising, labour, share-based compensation expense, a bank's
    operating and deposit interest expense), depreciation and amortization, capital expenditure, dividends paid and
    interest paid, and (round 27) 33 balance-sheet lines (non-current and current debt, non-current liabilities,
    lease liabilities and right-of-use assets, accrued, other and employee liabilities, other assets, deferred revenue,
    marketable and held-to-maturity securities, trading securities, commercial paper and short-term borrowings,
    deposits, net loans, paid-in capital and repurchase agreements; equity, retained earnings, treasury stock,
    minority interest and deferred taxes are reported negative by some) (77 concepts before round 33; of 66,747 clean facts in 10-K and
    10-Q filings and their amendments (66,322 and 425),
    counted in every taxonomy before the adapter's own filters, one is negative: a
    Citi Q4-2020 cost of revenue of −$46M, held with its annual figure;
    total `Revenues` and a bank's net revenue are left out, as asset managers can report them negative). A flow held
    here (a flow or a balance) seeds the search for a statement keyed with every sign reversed, whose identities still close: the facts
    grown from it along the relations that close as reported are held with it when 60% of those with history oppose
    it in sign (XOM's 2026 first quarter seeded with every sign reversed: revenue at −$85.1B is reached from costs
    and expenses through pre-tax income), and an EPS whose product with shares has the sign of a held net income that
    opposes its history follows it. For headline totals (net, operating and
    pre-tax income, tax expense, net cash flows, revenue, a bank's net revenue, cost of revenue, operating expenses,
    comprehensive income) and equity balances (equity, equity including NCI, retained earnings, AOCI: where two clean
    filings report one period with opposite signs, they report different amounts, a restatement this rule ignores, as
    AOCI at AAPL 2008 and XOM 2011),
    filings that report the same amount with opposite signs, and half-year or year-to-date sums that one filing's
    flip closes, are held on the side that one filing alone reports or that opposes most of its neighbouring periods'
    signs; undecided cases are left alone. Other lines are not sign-checked across filings: their sign conventions
    flip between filings so often (OCI, hedges, allowances) that checking them held 1,900 clean facts. Round 33 adds
    the diluted and the combined basic-and-diluted weighted share counts, the cover page's shares outstanding, and
    dividends declared and paid per share (82 concepts): none is negative in 41,000+ facts of 45 filers (data to
    2026-12-29). The list had named "share counts" but held only shares outstanding and the basic weighted count.
11a. *Lines against their totals* (round 33, widened in round 34). A line keyed 10x or a tenth on its own, in no
    relation that could repair it, is held when its ratio to a total of its own filing for the same date sits a power
    of 10 (within 10^0.25) from that ratio in the filer's earlier periods of the same length (a quarter to a year for
    flows, as capex is reported year to date; earlier dates for balances) and it sits the same power from the
    prior-year figure its own filing prints: growth or an acquisition moves the line and its total together. The lines
    and totals: revenue, capex, R&D and SG&A against total assets; inventory against current assets; accounts payable
    against current liabilities; long-term debt against total liabilities. On the 45 filers' clean data (3,712
    revenue, 1,836 capex, 2,082 R&D, 3,561 SG&A, 3,971 inventory, 4,336 payables and 3,399 long-term debt facts) no
    fact meets both within 10^0.25 (TSLA's 2013 revenue ramp, the nearest, at 10^0.73 and 10^1.18; JNJ's 2025 R&D
    at 10^0.3); inventory, payables and long-term debt reach neither within 10^0.4. Through the adapter, on revenue
    and capex, it holds two genuine TSLA 2012 revenue facts (its sales ramp, in a 2013 filing) and nothing else on
    clean data. A slipped capex is still served where the filer's genuine capex ratio rises fast (MSFT, GOOGL, ORCL's
    AI build-out moved it 10^0.6 in a year, so a slip lands past 10^1.25); widening the window to reach them would
    hold ORCL's genuine 2025–26 capex. Not judged this way, as genuine data reaches the window on both counts:
    operating cash flow, income tax and equity (a swing or a buyback: BA and MCD 2016), dividends (a special
    dividend is 10x the regular one), and long-term debt against assets rather than liabilities (AMZN 2012).
11b. *Thousandfold slips against assets* (round 35). A large line (revenue, current assets and liabilities, total
    liabilities, equity, PP&E, goodwill, inventory, receivables, payables, long-term debt, cash, costs, retained
    earnings, lease assets) keyed 1000x or a thousandth on its own is held when it sits 10^3 (within 10^0.25) from its
    ratio to total assets in earlier periods and from the comparative its filing prints, or from that comparative
    alone when the filer has fewer than two earlier periods (AMZN's newest PP&E a thousandth, with one comparative,
    was served). None of 1.31 million genuine facts of 45 filers is held by it; over every line (not only the large
    ones) 76 genuine facts would be, small or swinging lines such as securities sold in a quarter.
11c. *Copied columns* (round 35). A filing's current column is held whole when at least half of the lines that print
    a comparative (at least 10) equal it exactly: the prior period keyed into the current one. On the 3,058 genuine
    current columns of 45 filers with that many lines, the largest share is 0.15 (GAP). Each part of the column (its
    balances, its quarter's flows, its longer flows) is also judged alone, so a statement copied while the rest of
    the column is genuine is held (round 37: balance sheets set to the prior year-end's were served at 41 of 43
    filers); largest genuine share by part: balances 0.222, quarter flows 0.25, longer flows 0.113. A part is also
    held when at least 60% of its lines (at least 10) equal the previous original filing's current figures: a
    statement carried forward a quarter (round 37: the previous quarter's flows keyed again were served at 37 of 37
    filers). Largest genuine share against the previous filing, leaving out same-period re-filings: balances 0.413
    (GAP, whose unchanged balances repeat quarter to quarter), quarter flows 0.296, longer flows 0.077.
    Quarter flows are compared with the last earlier original 10-Q's instead, held at 50% (round 40: a first-quarter
    10-Q's previous original is the 10-K, which has no quarter flows, and MSFT's April quarter carried into its
    September 10-Q was served, as were NKE's and CSCO's in part). Of 2,174 genuine 10-Qs the largest share is 0.333,
    0.276 after a 10-K; none is held.
11g. *Filings dated back* (round 37). An original 10-Q or 10-K whose current column ends less than 60 days after
    that of the original filed on the latest earlier day (or before it) is held whole, unless at least 90% of its
    current lines equal that filing's (a re-filing): its periods were dated back (a newest filing's dates moved back a
    quarter served the next quarter's figures as the last one's at 43 of 43 filers; DIS's 53-week year moved back
    three months still ended 6 days after its last quarter). Of 2,992 genuine pairs of consecutive original filings
    of 45 filers, 3 end on the same day, and each re-files the same figures (LLY 2010, 66 of 66 lines; T 2014, 149 of
    149; T 2019, 144 of 144); every other gap is at least 84 days (COST's 12-week quarters; 129 pairs at 80–89 days).
    Filings of one day are not ordered against each other. A month's shift leaves a quarter about 60 days after the
    filing before it, held only below 60 (D-039).
11d. *Units relabelled* (round 36). A fact whose concept the filer reported only in its reporting currency in at
    least two earlier filings, now in another unit with no reporting-currency fact for it in the same filing, is held
    (a 10-Q's USD facts relabelled EUR, revenue relabelled shares, were served). Of 1.31 million genuine facts none is
    held: 12 concepts gained a second currency, 11 beside the usual one, and GE's damages sought moved from euros
    into dollars.
    That check reads a concept's units across filings, so a concept the filing still reports in its reporting
    currency for any period is left to the next one: a fact at the filing's current period end, in another currency,
    in shares or (for a headline line) in any other unit, whose concept the filing reports in its reporting currency
    for other periods but not for this one, is held (round 40: the current cell relabelled alone, AAPL's revenue in
    EUR x1000, NVDA's in JPY x150, revenue in shares, was served). Of 552,004 genuine concept-filing pairs, 28 carry a
    period only in another currency, all footnote amounts and none at the current end; six counts and durations
    ('item', 'pure') beside dollar figures of their concept are not judged.
    A concept reported in at least two earlier filings in shares (or, for a per-share concept, per share) and never in
    a currency, that now carries a currency fact, has its currency facts held even beside the old unit (round 38:
    diluted shares and EPS served as USD). Of 73 genuine unit moves none takes shares or a per-share figure into a
    currency; PEP's acquisition share price (ZAR per share, then ZAR) and 3M's businesses acquired (a count, then
    USD) are not such concepts and are served.
    A money headline (revenue, cost, gross and operating income, net income and its
    kin, tax, the cash-flow totals, the headline balances, long-term debt) in any unit but its filing's reporting
    currency is held, whatever stands beside it (round 56: the newest filing's current revenue, net income, assets
    or operating cash flow copied into EUR, GBP, JPY, 'usd', 'USD/shares' or 'pure', at any factor, beside the
    dollar figure, was served fresh at HD, AAPL and KO). Of 302,749 genuine money-headline cells (one concept, period
    and filing) of 123 filers, 5 carry a second unit, all PEP's current debt in euros and Canadian dollars beside its
    dollar total; long-term debt in another currency is therefore served when its reporting-currency total stands
    beside it. The dollar figure is served, the copy held.
11h. *Lengths unpaired* (round 38). A headline flow of a filing's current column (revenue, cost of revenue, gross
    profit, operating and net income, every `NetCashProvidedByUsedIn*` total) is held when its length has no
    comparative of that length a year earlier in the same filing while a comparative's length has no current figure
    (nine-month cash flows labelled as the quarter, a quarter's revenue as the trailing year, a 10-K's year as its
    fourth quarter were served). Of 21,417 genuine headline concept-filings of 45 filers (5,329 10-K, 16,088 10-Q)
    none breaks the pairing on both sides; a genuine fourth quarter printed beside the current year (Ford 2011,
    Hasbro 2013) keeps the year's pairing. Footnote flows break it 63 times and are not judged (D-039).
11k. *Dates moved a few days* (round 40). A headline fact (the NEVER_ZERO totals but the share count, the paired
    flows, EPS, every NetCashProvidedByUsedIn* total) of an original 10-Q or 10-K whose period ends 1 to 60 days off
    its filing's current column is held: the date moved hid a slipped value from every check that pairs it with its
    column (AAPL's revenue x10 dated a day early, MSFT's net income x10, served fresh; a moved start is 11m). Of 109,868 genuine headline
    facts of original filings of 45 filers none ends 1 to 79 days off (PEP's 12-week quarters, 80 to 84); TSLA's 2021
    share count, cover-dated a day before its year, is why the share count is left out. Ends further off are
    common in genuine filings (a 10-Q's prior year-end balances, 90 days and more): a cell moved that far is 11o's.
11l. *Period type changed* (round 41). A headline flow reported at a date, or a headline balance over a period,
    is held: every check pairs a fact with others of its kind, so a slipped value with its period type changed was
    served (AAPL's revenue x10 with no start, AAPL's equity x10 with one, the revenue beside its genuine cell). Of
    the 175,695 genuine headline facts of the 10-K and 10-Q filings of 45 filers, amendments included, none is.
11m. *A period of its own* (round 41). A headline flow whose period no other line of its filing reports, within 40
    days (start and end offsets added) of a period at least three lines report, is held: its start or end moved a
    few days (MSFT's, AMZN's and KO's quarter net income x10 with the start a day off, diluted EPS x10, served
    fresh). No genuine headline fact of the 10-K and 10-Q filings of 45 filers is so; genuine periods of their own
    (ORCL's fourth-quarter revenue in its 10-K) lie a quarter or more from the filing's periods.
11n. *Current figures moved to another tag* (round 41). In an original 10-Q or 10-K, the current cells of a headline
    flow with no comparative a year earlier, while another headline flow of the same unit and length has comparatives
    but no current cell, are held (AAPL's and MSFT's revenue x10 moved to Revenues, served). None of 2,795 genuine
    original filings of 45 filers is so. Since round 44 the lost line may be a headline balance (its comparative is any earlier
    date the filing reports it on), and the moved cells may sit under any tag of its family, the tag's leading word
    (EPS diluted x10 moved to EarningsPerShareBasicAndDiluted at 19 of 19 filers, cash x10 to Cash at 16 of 16,
    equity x10 to the tag including minority interest at 4 of 12, served). A lost headline line beside lines of
    other families with a current cell and no comparative is genuine (HAS's revenue beside hedge reclassifications,
    BAC's liabilities beside securities maturities, GOOGL's EPS beside option prices: 61 footnote facts at 6 filers)
    and holds nothing.
11o. *Current cells moved onto an earlier period* (round 42). In an original 10-Q or 10-K, a headline fact of an
    earlier period whose line has no cell of that length (or no balance) at the current period end while at least
    three other lines do is held when fewer than three lines of the filing report its period, or when it differs
    from what an earlier filing reported for that period by 2x or more, or in sign: the current cell was dated a
    quarter or years back, out of reach of 11k and 11m (GE's quarter net income x10 dated the quarter before, AMZN's,
    TSLA's and GOOGL's revenue, AAPL's annual revenue three years back, equity x10 at the last quarter end, served
    fresh). Of 102,056 genuine headline facts of earlier periods in original filings of 45 filers one is held: HAS's
    third-quarter 2015 revenue, dated as its second quarter (the quarter has no other revenue cell), a filer error of
    this shape. The 17 genuine restated cells of lines missing from their current column differ from the earlier
    filing by at most 1.69x (HAS) and never in sign (NFLX's restated cost of revenue, 3% to 5%).
11p. *Filings dated off their fiscal year* (round 45). A whole newest filing moved 1 to 6 months forward, values and
    lag kept, was served fresh under the next period's dates (XOM's first quarter as its third, MSFT's, KO's, ADBE's
    10-Qs, AAPL's 10-K a month on), and a filing whose current and comparative columns were exchanged served last
    year's figures as current (AAPL's 2026 10-K: revenue 416.2B for 478.8B; KO, COST, MSFT 10-Qs). Every fact of an
    original 10-Q or 10-K is held when, within 450 days of the previous original 10-K's period end, it reports
    neither a balance on that date nor a flow starting the day after it (within 3 days), unless a transition report
    (10-KT or 10-QT, a change of fiscal year) was filed between them: 6,052 of 6,057 genuine filings of 123 filers
    touch it, and the 5 others follow a transition report (VFC 2018, MG 2017, RGLD 2022), so none is held. It is
    also held when three-quarters of at least 10 of its current flows, or of its balances, equal
    what an earlier original filing first reported for the comparative period it reports them against: on 6,301
    genuine filings of 123 filers the largest shares are 0.25 of flows and 0.53 of balances (a blank-check company's
    15), and an exchanged column reaches about 1. A shift of about a year lands on a year end again and keys no
    comparative exactly, so last year's filing re-dated a year on (round 47: AAPL's 2025 10-K served 416.2B of
    revenue for 478.8B, NVDA's nine-month revenue 147.8B for 293.7B, JPM's and HD's 10-Qs) is held when half or
    more of at least 20 current cells equal what an earlier original first reported for the same line a year
    earlier (ending 358 to 372 days before, of a length within 7 days): of 6,025 genuine filings of 123 filers the
    largest share is 0.19 (a blank-check company's 26 cells), and a re-dated filing's is about 1.
11q. *Filings and histories without a level* (round 46). Four seeds broke no relation because the filing, or the
    whole history, moved together:
    - A newest filing with every value 0 served its 200-odd non-headline facts (EPS, goodwill, debt) as zeros. A
      filing 0.35 or more of whose current column (50 currency facts or more) is 0 is held whole: of 6,379 genuine
      original filings of 123 filers with 50 or more current-column facts, the largest share of zeros is 0.289 (a
      blank-check company's 83; the next are 0.275 and 0.269); smaller columns are not judged (a shell company's 33
      of 35 are 0). The bound was one half until round 65, when columns 40% and 45% zeroed were served.
    - Another registrant's newest 10-Q spliced in under the filer's accession (META's under GOOGL's, IBM's under
      CVX's, WFC's under JPM's) was served. A filing 0.9 or more of whose comparatives (50 or more dollar facts for
      earlier periods an earlier original filing reported) agree with none of those earlier figures, within 1% or a
      million dollars, is held whole: of 5,912 genuine filings of 123 filers the largest share is 0.71 (GE's 2023 10-K
      after the GE HealthCare spin-off); without the tolerance TSLA's 2019 change from thousands to millions reads
      as 0.98. A whole original filing keyed by a non-decimal factor (×2, ×0.8) is held the same way; an
      amendment is judged against its original by 11s.
    - The whole company-facts history rescaled (AAPL's ×1000, KO's ×10, JPM's ×0.001) was served: the size bounds are
      multiples of the filer's own total assets, which slipped too. Every fact of a company is held when the median,
      over its filings, of log10(diluted EPS x diluted weighted shares / net income) lies beyond 0.65 (at least 4
      filings; at 117 of 123 filers reporting the three the largest is 0.35, an Up-C structure measured against its
      income to common, the nearest of net income, income to common and profit), or when half or more of its
      filings reporting total assets carry an impossible headline: total assets over 50 trillion dollars (ten
      times JPM's 5.09 trillion) or revenue over 10 trillion (fourteen times AMZN's 717 billion). Fewer such filings
      slipped against the company's others, which the scale checks hold cell by cell.
    - A fact dated before 1900-01-01 (a start of 0001-01-01 overflowed the checks and refused every fact of the
      company) is set aside as malformed: the earliest of 2.53 million genuine facts is a 1900-01-01 placeholder.
11r. *A split keyed into the current column alone* (round 48). EPS divided and share counts multiplied by 10 in the
    newest filing's current column, its comparatives left as reported, stay consistent with each other and with net
    income, and were served fresh at 42 of 42 filers (AAPL's diluted EPS 0.898 for 8.98, PG's cover count 23.18B for
    2.318B). A genuine split restates the filing's comparatives with it, so the current share counts and per-share
    figures of a filing (and its cover counts) are held when a current weighted-average share count lies 10^0.75 or
    more from its own comparative of the same length a year earlier (SPLIT_JUMP), and EPS of the same kind moved
    the other way against net income by 10^0.5 or more (SPLIT_EPS_MOVE; or cannot be compared). A share count
    slipped alone, EPS as filed, leaves EPS where net income puts it; the EPS identity holds that count alone and its
    genuine EPS is served. Of 17,249 genuine current cells of
    123 filers none of the 45 calibrated reaches 10^0.5 unrestated, and the 19 filings at 10^0.75 or more are at 9
    small filers outside them (shells and reverse mergers, up to 10^1.12), whose share figures of those filings are
    held: 294 share and per-share facts of older filings at 8 of the 78 filers outside the calibration, no fact of a
    newest filing and no freshness changed. A split keyed into the current column and its comparatives together
    cannot be told from a genuine split (D-039).
11s. *Amendments judged against their originals* (round 49). The whole-filing rules of 11p and 11q judge original
    10-Qs and 10-Ks, so the same seeds filed as a 10-Q/A or 10-K/A beside the genuine original were served (AMZN's
    every dollar fact ×0.43: assets 534.7B for 1,243.4B; ×2 and ×0.8 at AAPL; columns exchanged; last year's
    figures re-dated; also at PG and MSFT). Every fact of an amendment is held when 0.6 or more of 50 or more of
    its dollar facts disagree, by more than 1% and a million dollars, with what an original filed earlier first
    reported for the same concept, unit and period (AMENDED_SHARE): of 65 genuine amendments of 123 filers with 50
    or more such facts the largest share is 0.35 (AAPL's 2010 10-K/A, restating revenue recognition), the next
    0.23. An amendment with fewer such facts is not judged (D-039).
11t. *A line relabelled across its whole history* (round 49). One changed key of the company facts moves every
    filing's facts of a line to another unit, so no earlier filing keeps the old unit to compare with (_unit_slips)
    and no comparative stays in dollars (_relabelled_cells): AAPL's net income as EUR or shares, its assets as
    shares, AMZN's diluted shares as USD were served. A share count (weighted average, outstanding, issued, the
    cover count) in a currency, EPS in a currency or in shares, and a money headline (the balance-sheet and income
    totals, revenue, cost of revenue, gross profit, operating income, income tax, long-term debt, the three
    cash-flow totals) in anything but its filing's reporting currency with no fact in that currency beside it for
    the same period are held. Of 2.53 million genuine facts of 123 filers none is: EPS is in a currency per share
    or, in 10 filers' 2009-2010 filings, 'pure'; PEP's current debt in euros and Canadian dollars sits beside its
    dollar total.
11u. *One line keyed by a power of ten across its whole history* (round 50). Every check that compares a line with its
    own history, its comparatives or its earlier ratios moves with it, so cash a tenth (33 of 43 filers, AAPL 3.6B
    for 36.3B) and revenue ten times (15 of 43, WMT's nine months 5,545B) were served. Three anchors outside the
    line's own history: cash is most of cash and restricted cash (of 89 genuine filers of 123 reporting both, the
    lowest median share is 0.495; single dates reach 0.118), so a median below 0.25 holds both lines; a revenue line
    whose median annualised turnover of total assets exceeds 10 is held (the highest genuine filer median is 3.8,
    single periods reach 22.7); and a revenue line is held when the income statement's own sum (operating income =
    revenue - a set of the operating lines the filer tags, within 0.5% of revenue) closes under half of its periods
    as filed but 0.8 or more with revenue a power of ten off (of 186 genuine revenue lines of 123 filers, 136 close
    0.8 or more as filed and none more than 0.15 rescaled). On the 45 filers, revenue ×10 across its history is now
    served in the newest filing at 6 of 43 (GE, LLY, PFE, CVX, MRK, DIS; 8 with every revenue tag scaled, adding
    BRK and GM), ÷10 at 6 (SBUX for DIS), and cash a tenth
    at 3 (INTC, LLY, ORCL, which report cash and restricted cash together on fewer than 4 dates). A line with no
    such anchor stays a stated limit (D-039).
11v. *A filing relabelled as the other form* (round 50). The facts' form keyed 10-K for a 10-Q (MSFT, PG, AMZN) or
    10-Q for a 10-K (AAPL) was served with genuine values under the wrong form. An annual report ends on its fiscal
    year end and a quarterly report never does: a 10-K whose period ends more than 10 days from an anniversary of
    the last 10-K that itself ended on the year end, or a 10-Q that ends within 10 days of it, is held whole. Of
    1,445 genuine 10-Ks of 123 filers, 3 end off it and of 4,650 10-Qs, 2 end on it, all at the 3 filers that moved
    their fiscal year; a later 10-K ending off the old year end shows the move and exempts them, so none is held.
    A 10-K held this way is no year end for later filings (year_end_touch skips it).
    A transition report (10-KT, 10-QT) counts only at the company's own size, a fifth of the median dollar facts of
    its 10-Qs and 10-Ks or more (round 51: one stray cover fact under form 10-KT switched the check off and the
    relabelled filing was served whole at 13 of 13 filers; the 3 genuine transition reports of 123 filers carry 0.76
    to 2.5 times their filer's median).
    Round 55: part of a filing relabelled to the other form was served under it (AAPL's 10-K headline lines as a
    10-Q's, FY2026 diluted EPS of 8.98 among them; KO's 10-Q half relabelled, 316 facts as a 10-K's). A filing has one
    form, and none of 16,596 genuine accessions of 123 filers carries two; which is true is not known, so a filing
    whose facts name two forms is held whole.
11w. *Balance-sheet totals keyed by a power of ten across their whole history* (round 51). Total assets and total
    liabilities and equity x10 in every filing agree with each other and with their own history, and the identity
    liabilities and equity = liabilities + equity, broken in every filing, read as the filer's convention (served
    at 43 of 43 filers, AAPL 4,045B for 404.5B). Two anchors outside the lines' own history: a signed identity that
    closes under half of a filer's periods as filed but 0.8 or more with one term a power of ten off (that term a
    tenth of the largest or more, as shrinking a small term closes anything) holds that term across its history
    (of 1,467 identity lines of 122 genuine filers none closes more than 0.17 so); and either balance-sheet total
    closing under half of its dates as filed against a set of the filer's own balance-sheet lines (up to 6 of the
    10 most present, within 0.5%) but half or more a power of ten off holds both twins (98 of 122 genuine filers
    close liabilities and equity and 30 close assets 0.8 or more as filed, INTC 0.51 and MCD 0.79; none closes
    either more than 0.28 rescaled). AMZN tags no total liabilities, so only the second anchors it.
11x. *A stub filing* (round 51). A "10-Q" under a new accession carrying a cover share count, total assets at the last
    year end as filed and a made-up total for a later quarter made a stale company fresh and served the made-up
    figure (XOM, C). An original 10-Q or 10-K with under a fifth of the median dollar facts of the filer's previous
    8 originals of its form (3 or more) is held whole: of 5,738 genuine originals of 119 filers the smallest is 0.41
    of it, and a filer small throughout (a shell company) is small against itself.
11y. *A filer reporting in another currency* (round 52). The rules that count or compare dollar facts (11s, 11u,
    11w, 11x, the turnover, thousand-step, operating-above-revenue and EPS-level checks) read the unit USD, so at
    Imperial Oil and Enbridge, which file 10-Qs and 10-Ks in CAD, a stub filing, an amendment x0.43, cash /10 and
    the balance sheet x10 across their history and a newest SG&A x10 were served. Every check now judges a company
    in its reporting currency, its most common currency unit: the facts are judged with that currency and USD named
    for each other (per share too), a one-to-one exchange that leaves every other comparison of units as it was, and
    the transition-report size (11v) is counted in it. Every seed above is then held at Imperial Oil (Enbridge's stub
    refused stale), and Enbridge's genuine facts held fall from 1,477 to 16; the 123 USD filers are unchanged.
11z. *A line keyed a power of ten under a sibling tag* (rounds 53 and 54). A newest filing's revenue moved to a
    revenue tag the filer never used, or reported again under it beside its own tag, times 10, was served (AAPL
    4,788B for 479B; 17 of 38 filers moved, 5 of 14 added beside), as was cost of sales, operating cash flow or cash
    moved so: no check compared a tag with no history. Tags of one line (SIBLING_TAGS: the four revenue tags and
    revenue net of interest expense; cost of revenue and of goods; each cash-flow total and its continuing-operations
    tag; cash, plain cash and cash with restricted cash; equity with and without minority interest; net income,
    profit and income to common; the two pre-tax income tags) report the same period as the same figure or near it.
    Long-term debt is left out: its tags name a total, its noncurrent part or a single issue (PFE's 2020 10-K: 4,000M
    of one issue beside noncurrent debt of 37,133M). A fact is weighed when any other figure of the line reports its
    period, unit and sign (its own tag in another filing included); it is off when it sits a power of ten from a
    figure under another tag (within 12%, as a part sits below its total: KO's cash x10, 134,540M, is 9.52 times
    cash with restricted cash) and agrees with none (within 5%, as a later comparative restates the period: BAC's
    2025 third quarter 28,088M as filed, 29,040M a year later). A lone fact, which no other figure of the line
    reports, under a tag no other filing uses, is weighed against the line's latest earlier period of the same
    length and sign in another filing, at most 400 days before it, and is off more than 3.16 times from it (round
    54: the newest
    filing's current revenue alone moved to an unused tag x10, the comparatives removed, was served at 22 of 38
    filers, cash at 6 of 21); so is a fact under such a tag that agrees with no figure of its period (GM's cash x10,
    232B, beside cash with restricted cash 8.6 times smaller). A filing's line is held whole when most of its weighed
    facts are off. A same-tag comparative alone stays with the comparative checks, and a genuine line whose other
    figures agree with its history outweighs one figure set beside a slip (the filing before a seeded one is not
    held; Caterpillar's filings that agree on cost of revenue of 41,350M are not held for one sibling figure of
    413M). A restated figure of the other sign is no slip (Urban One's 2011 operating cash flow, 2.1M as filed and
    -0.2M as amended). Judging every lone figure against its history, its own tag included, fires on 107 genuine
    facts at 17 of 122 filers (newest filings at 3), as small filers' lines move more than 5 times in a year; it is
    kept to tags never used before. Measured on the 122 genuine filers, the rule fires on 25 facts at 9, the newest
    filing only at Zura Bio (its profit in thousands beside its net income in dollars, as in round 53). The others
    are old filings: the filer's own slips (Trio-Tech's 2012 10-Qs; Big Sky's 2016 profit of -67M beside net income of
    -2M and -14M; SHF's 2024 equity with minority interest, 2.5M under a tag used once) and over-holds of figures
    that are parts or first amounts of the line (AT&T's 2012 Cash of 482M beside cash and equivalents of 4,868M;
    XCF's 2025 cost of goods of 2.74M beside cost of revenue of 24.59M; ADM Endeavors' 2017 cost restated from 27K to
    2.1M after its merger; GoHealth's first 10-Q, cash of $1 before its offering; Titan's 2024 10-K, 2023 operating
    cash flow restated from -3.2M to -23.9M under a new tag). Clean data: the 45 calibration
    filers hold 1,477 -> 1,478 (the AT&T fact; newest filings 10 -> 10; unchanged by round 54), and the other 78 hold
    8 more old facts at 4 of them (Big Sky, ADM Endeavors, SHF, XCF; newest filings 193 -> 193). Seeds (rounds 53's and 54's scripts on the new code):
    revenue moved to each unused revenue tag x10 or /10 held at all 38 filers that have one (156 of 156), x1 served;
    revenue added beside its own tag x10, /10 or x100 held (20 of 20); cost, cash flow, cash, equity and net income
    moved x10 held (6 of 6). The current cell alone, comparatives removed, moved to an unused tag of revenue, net
    income, cash or operating cash flow x10 or /10 at 43 filers: 178 of 180 held (was 22 of 38 revenue and 6 of 21
    cash served), the 2 served BA's cash flow after a negative year (D-039); the 90 x1 controls served.
11i. *Headlines at zero* (round 39). A 0 has no logarithm, so the scale and relation checks skipped it: revenue,
    net income, operating income, assets, cash or equity set to 0 in a newest filing were served fresh. The headline
    totals of `NEVER_ZERO` (balance-sheet totals, revenue, cost and income lines, the three cash-flow totals, shares
    outstanding on the balance sheet) are held at 0, -0.0 included. The cover page's share count is not: 86 of 5,909
    genuine cover counts of 123 filers are 0 (a cooperative and an LLC with no common stock, and single share
    classes at BRK, KO, MRK and T). A whole filing at 0 is 11q's. Of 184,903 genuine facts of them in 45 filers one is 0: BAC's 2008 assets
    in a 2011 10-K, now held (the baseline gained it). Lines genuinely reported as 0 (dividends, debt, leases,
    amortization, EPS, income tax) are not listed.
11j. *Filings split* (round 39). Filings of one form (an amendment counts as its form) filed the same day for the same
    current period are held whole unless one re-files the other (90% of its current lines equal): lines moved to an
    accession of their own escaped every relation of their filing (AAPL's revenue x10, net income flipped and assets
    /10 each served). Of 3,059 genuine filings of 45 filers, one pair shares day, form and period (CVX's 10-Q and
    10-Q/A of 2022-05-04, equal on all 141 lines) and none is held. A fact's accession and form must be non-empty
    strings, as on all 1.38 million genuine facts (an accession of null or 5 made a filing of its own; a null form
    was dropped unreported), and since round 55 an accession is EDGAR's ten digits, two and six, as on all 2,622,988
    genuine facts of 123 filers and 28,010 filings-list rows of 15 ("not-an-accession" was served, 633 facts at KO,
    with filing links built on it); a fact or row with any other is refused as malformed.
11e. *Periods relabelled* (round 36). A 10-Q currency flow whose period is neither a quarter (80–100 days), a
    trailing year nor a year to date (from a fiscal-year start the filer's 10-Ks show, or one or two years on) is held
    when it is not, within 1%, a longer period of the filer ending that day less that period's earlier part (KO's
    third-quarter revenue re-labelled April to October was served as six months). Of 453,221 genuine 10-Q currency
    flows, 313 have such periods (monthly and since-acquisition figures) and none breaks the subtraction.
11f. *Cash flows tied before exchange rates* (round 36). The change in cash before exchange-rate effects (HD tags only
    that one) equals operating plus investing plus financing cash flows. When more than half of a relation's terms
    slipped together, the search for the slipped side also takes the larger side when each of its facts sits the
    decimal step from its history and the smaller side does not (HD's three totals ×10 with the change genuine were
    served). A cash-flow line in no relation, in a filing period whose total is held as a decimal slip, is held with it
    when it sits within 10^0.25 of that total's step from its own history.
11. *Shifted columns.* A filing's column for one date is held whole when at least 10 of its currency facts can be
    compared with the same periods in other filings, their neighbouring periods, or (a line no other filing reports)
    the filing's own other periods within 400 days, and the column sits a power of 1000 from them (median within
    10^0.5, 60% of facts within 10^1), or, more tightly, a power of 10 or 100 (median within 10^0.3, 60% of facts
    within 10^0.5: no clean column comes near; the closest, a 2010 META comparative, has its median at 10^-0.57 with
    52% of its facts within 10^0.5 of 10^-1). Balances and flows are separate columns, as the balance sheet and the
    other statements are keyed apart (and a mostly held column is held whole on the same split). For a young filer
    this is often the only evidence; it adds no clean holds.
12. *Shifted statements.* A filing's face statement for one period — the facts its statement identities relate: the
    balance sheet, the income statement, the cash-flow statement (with its period's cash-flow lines by name, and in
    any period that reports a cash-flow total, as WFC's change in cash forms no identity) — is held when at least 6 of
    its facts have history and a comparative in their own filing, and the statement sits the same power of 10 or 100
    from both (its medians from its history and from those comparatives within 10^0.3, and half its facts within
    10^0.5 of the step on both: a bank's cash flows swing so far that only 56% of JPM's 2012 statement ×10 sits that
    close), or, for a balance sheet, 60% of its facts oppose both in sign. Such a statement closes every identity, and its footnotes keep the column's median where it was, so only its history shows it (round 28: WFC's
    first-quarter 2017 balance sheet ÷10 and its cash flows ×10, and JPM's 2012 cash flows ×10, were served whole). The
    own-filing comparative is what tells a slip from fast growth: NVDA's genuine 2026 income statement sits 10^1 above
    its history but not above the prior-year column printed beside it (without that test the rule held 41 genuine NVDA
    facts). Income statements are not judged on sign: a genuine loss reverses a whole income statement (C's fourth
    quarter and BRK's first quarter of 2009). With both tests it adds no clean holds (335 before and after, none in a
    newest filing).
    A slip repeated over consecutive filings puts the later slipped quarters into each one's history on both sides
    (the four nearest periods), so no slipped statement stood a clean step from its history. The faces are therefore
    also taken in filing order against their earlier history alone, leaving out the facts already held and each face
    this pass holds: the first slipped statement stands against genuine history and each later one against the
    genuine periods before the run (round 29: three consecutive 10-Q balance sheets ÷10 served the newest at 13 of 14
    calibration filers, BA and F among the out-of-sample ones). That pass also takes each filing's whole balance-sheet
    column for a period end (every currency balance there), as some filers tag too few identity facts for a face to
    be judged (HAS: liabilities, equity and their total). In both passes a fact counts toward a decimal step
    only if it keeps the sign of its own comparative: a decimal slip never changes a sign, while a genuine collapse
    into a loss sits 10^1 below a profitable history and its comparative with the opposite sign (round 29: MRK's
    nine months to September 2026, a −$510M loss, had 16 genuine facts of its newest 10-Q held; the one-sided pass
    also held 12 genuine lines of PFE's second-quarter 2026 loss).

All checks run on every concept the company reports; a `concepts` filter narrows only what is returned, and the
returned concepts alone date the response (a concept last reported years ago is as old as its last report).

A filing's current-period column is its currency facts outside the cover page (`dei`; the served taxonomies are us-gaap, srt and invest, D-040) for its latest period end reported with at least half as
many facts as its busiest one (a cover public float, a footnote amount dated after the quarter or a cover-only
amendment does not move it; a 10-K's prior-year end with more facts does not either). When that column
is held entirely, whether the whole filing or only the column is wrong, the filing no longer makes older figures
current: the response's as-of date is the newest filing whose own column is shown, the figures are judged stale a week
after the held filing arrived (blocked 120 days after their own filing), and a note names both filings. Its
comparatives may still be served. Facts that are undated, filed more than 8 days after today (EDGAR dates an
evening acceptance up to a holiday break ahead, round 52) or filed before their period ended are set aside with a
warning.

**Alternatives.**
- Quarantine every cross-filing disagreement: rejected, it hides restatements.
- MAD per concept (PROMPT §5.3's robust z-score): rejected for company facts, as genuine one-offs sit up to 10^3
  from their neighbours; outliers are caught instead by the relations of rules 6 and 6a, which a slipped decimal
  breaks (held where a rescale or flip explains the break; flagged for review where nothing does, rule 6). A slip in
  a line that is in no relation (and under the 10^2.5 flag) is not detected (see Limits).
- A size bound on tax lines against the line's own history: measured and rejected (a genuine Meta tax line is 39× that
  yardstick, while Microsoft's GILTI ×1000 lands at 30×). Against total assets the same lines separate cleanly (rule 7).
- One size bound for every line (100×, 10× when flagged): too loose; ×1000 tax and cash-flow lines landed at 1.4–8.2×
  total assets and were served (round 12).
- A step-from-last-year rule for flows: measured and rejected (10 genuine 10^2–10^3 moves in the newest AMZN filings).
- A "part ≤ total" bound for every line: measured and rejected. Genuine parts reach 815× their total when the other
  parts offset (GE, Citi). Rule 6b keeps it only for never-negative parts of never-negative totals, at 2×.
- A fixed-sign rate reconciliation: it closes in 50 of 360 clean instances, and once held genuine Apple facts by
  chance.

**Reason: measured.** Calibration used the recorded AMZN company facts (the contract cassette) and the full company
facts of 14 more large filers: AAPL, MSFT, NVDA, JPM, C, WFC, BAC, BRK, XOM, GE, MMM, TSLA, META and GOOGL. These came
from a public EDGAR cache; they were used for measurement only and are not committed.

On clean data:
- AMZN: 10 facts held, all in its FY2014 10-K, which reports the 2013–14 quarterly and annual income-tax expense with
  the opposite sign to every other filing of those periods (a real error in the recorded data); 4 genuine one-offs
  flagged.
- The 15 filers together: 335 historical facts held, **none in any filer's newest filing**. These are a mix, not yet
  classified, of real errors in old filings (share counts; NVDA's and MMM's option intrinsic values; sign
  inconsistencies such as TSLA's positive 2010–11 domestic pre-tax income beside a pre-tax loss, or goodwill
  "increases" in periods goodwill fell) and genuine values withheld. Before the round-11 changes the same data held
  3,789.
- The 59 AMZN 10-K and 10-Q filing dates since 2012, each as an as-of date: from 2015-01-30 on, every snapshot holds
  the FY2014 10-K's 10 sign-flipped tax facts (at the four 2015 dates also 2–5 of that filing's rate-reconciliation
  lines held with them, and at 04-24 and 07-24 two tax-expense facts of other filings; at the filing's own date its 2014 tax figures are withheld until the next filing restates
  them); besides that filing, 10 snapshots hold 1–4 genuine facts in 3 concepts (purchase obligations, OCI translation,
  noncurrent restricted cash). No wrong value is served at any date. The cost is withholding, which is the side these
  rules err on (P2 backtests must treat held facts as missing).

Each USD concept's current-period facts in one filing were seeded one at a time, in the full company facts as recorded
(later 10-Qs are present for AAPL, NVDA and JPM; the round-12 reviewer found re-running as of each 10-K's own filing
date changes the counts by at most 4). Counts are held / flagged / missed; seeds whose value is zero (unchanged by any
scaling) are counted separately in every row.

| Filing (USD concepts) | ÷1000 | ×1000 | Zero values |
| --- | --- | --- | --- |
| AMZN 10-Q 26-000026 (159) | 142 / 11 / 5 | 150 / 5 / 3 | 1 |
| AMZN 10-K 26-000004 (245) | 213 / 24 / 7 | 233 / 6 / 5 | 1 |
| AAPL 10-K FY2025 (174) | 160 / 13 / 1 | 171 / 2 / 1 | 0 |
| MSFT 10-K FY2026 (232) | 198 / 18 / 11 | 218 / 6 / 3 | 5 |
| NVDA 10-K FY2026 (196) | 156 / 19 / 16 | 186 / 3 / 2 | 5 |
| JPM 10-K FY2025 (387) | 351 / 16 / 10 | 357 / 13 / 7 | 10 |

Every ×1000 miss lands below its tier's size bound (for example MSFT's FDII line at 0.8× total assets, JPM's tax
contingencies at 0.1×), so size alone cannot tell it apart. Mis-scaled current columns are held entirely in
the newest filing of all 15 filers (both factors, rounds 12–13) and, through rule 11, in young filers' early filings
(reviewer round 14 found them served for filers with 1–7 earlier filings before it). A whole filing mis-scaled in a
company's very first filing has nothing in the response to be compared with, beyond the size bounds.

**Limit (stated, not hidden).** The remaining misses are of four kinds:
- *Rate reconciliations the filing's own years cannot vouch for.* NVDA FY2026 does not close as tagged (15% off with
  the learned signs) and AAPL's does not either (the $10.2B EU state-aid charge uses Apple's own tag). AMZN's and JPM's
  have 13 lines, beyond the 12 whose signs are learned (the round-13 reviewer found one assignment closing 2 of 3
  years within 0.9% for each, probably by chance among 8,192). MSFT FY2026 reports its new table for one year only, so
  there is nothing to learn the signs from. A wrong line in such a table cannot be told apart from the table itself.
- *Lines whose relation is defined only in the filing's XBRL calculation linkbase*: cash-flow details (working-capital
  changes, gross investing and financing flows), footnote rollforwards with filer-specific lines, and new single-year
  tables. The company-facts API P1 uses does not carry which lines make up each section or their weights, and guessing
  them from element names could hold real data.

- *Sign errors in lines outside the identities of rule 6 and the sign-checked totals and balances of rule 10.*
  Filers flip sign conventions between filings for many lines (OCI flows, hedges, allowances, treasury stock) in
  clean data, so a flipped sign there cannot be told from a convention change within this source; and a flip that
  moves an exact identity by less than its 1% tolerance is not distinguishable from rounding.
- *Slipped decimals in lines outside the relations of rules 6 and 6a.* A line 10× or 100× off that no relation of
  its filing contains, under the 10^2.5 flag of rule 3, is served: genuine moves of that size are common in such
  lines (10 genuine 10^2–10^3 moves in the newest AMZN filings alone), so history cannot tell them apart. Measured
  on the newest filing's current cells of 11 headline lines at all 15 filers (×10, ÷10, ×100: 462 seeds), 456 are
  held; the 6 served are GE revenue, GE cash including restricted cash and MMM operating cash flow, lines that no
  relation closes in those filings (round 24). Slips across several facts or a whole column are held through the
  same relations and rule 11: of 124 seeded groups at the 15 filers (assets with liabilities and equity, revenue with
  cost of revenue, net income with one or both EPS, net income with comprehensive income, ×10 or ÷10), 123 are held,
  and 120 of 120 whole current columns (all facts or flows only, ×10, ÷10, ×100, ÷100); the one served is GE's
  comparative revenue, the GE revenue line above (round 25). A whole income or cash-flow statement of the newest
  filing ×10, ÷10 or ×100 (with or without EPS; 3,603 seeded facts at the 15 filers) is held but for 90 facts: 28
  are BAC's cash-flow statement ÷10, whose change in cash is under 1% of its cash balances, so no relation shows the
  slip; the rest are non-operating, other non-cash and noncontrolling-interest lines outside the relations (round 26,
  on 90b3e53). With every sign reversed, 8 of 465 cash-flow facts, 18 of 343 income-statement facts and 18 of 393
  with EPS are served, the same kinds of line, and C's annual income statement, which has no never-negative expense
  line to seed it (on 9d6726e).
- *Slips that history and the filing's own comparatives cannot show.* Measured on the round-28 reviewer's harnesses
  (round 29, on c09cd78): of 3,168 facts seeded into the then-newest 10-Q's face balance sheet, income statement and
  cash-flow statement in as-of snapshots (2012, 2017, 2021; ×10, ÷10, ×100, sign reversed), 79 are served, against
  407 before. Statements mostly served: GE's first-quarter 2017 income statement ×10, ÷10 or ×100 (16 of 18 facts).
  The rest are single lines outside any relation (loan-loss provisions, non-operating and minority-interest lines).
  Of the cash-flow statements as of 2015 and 2019 that round 28 found served, TSLA's as of 2015-08-10 ×10 or ÷10
  still serves 17 of 24 facts; XOM's (2015, 2019), AAPL's and MMM's (2015) are held. Of 2,148 facts seeded into
  the newest filings' face balance sheets and income statements of 8 calibration filers, 30 are served (C's and
  MMM's income statements with every sign reversed, which a genuine loss also does, and single lines of GE and MSFT);
  round 28's ledger row gave 2 of 528, which counted two of those filers only.
- *Slips repeated over consecutive filings* (round 29 reviewer's harness, the three newest 10-Qs' balance columns ×10
  or ÷10, on 1b88aa3): of 3,808 facts seeded at the 14 calibration filers that harness reads, none are served at ×10
  and 73 at ÷10, all of NVDA's newest balance sheet (a fast grower ÷10 sits 10^-0.7 from its genuine history, outside
  the step window); of 5,889 at 30 filers outside the calibration set, none (before: 1,404 and 2,625 served at ×10).
- *Dates (P1 review round 30).* A fact whose period starts after it ends is never valid (the schema refuses it; the
  adapter leaves it out and reports it: none in 1.31 million facts of 45 filers). A filing whose facts disagree on its
  filing date (none of 3,066 accessions do) or that is dated less than 7 days after its own current column's period
  end (the shortest genuine gap is 10 days, on 3,055 filings, and still on 3,059 with data to 2026-12-29) has all its
  facts left out: their point-in-time key is in doubt (round 33: every fact re-dated 2 or 5 days after the quarter
  end was served). A 10-Q dated more than 200 days or a 10-K more than 150 days after that period end is left out
  the same way (round 35: an old 10-Q re-dated to December was served as current; genuine gaps reach 133 and 66
  days on 3,037 filings; amendments are not bounded). In the filings list, a row accepted more than 8 days (a holiday
  break: round 51, a Citigroup 424B2 accepted 6 days before its date across Christmas refused its whole list at 5)
  before its filing date or dated more than 8 days after today (round 52: EDGAR dates an acceptance after 17:30
  Eastern on the next business day, and 1,014 of 28,010 genuine rows were accepted 21:00 to 24:00 UTC 1 to 6 days
  before their date, 846 the day before, so a list or company facts fetched that evening was refused whole as dated
  in the future; a response is now dated no later than today), or accepted after retrieval (round 35: acceptance in
  2031), is held (round 57, below). A company fact valued true, or past a float's range, fails the schema instead of
  being served as 1.0 or escaping as an overflow. Not detected: a filing date moved within those bounds; the filings
  index carries the true date and is not yet cross-checked against
  company facts.
- *Amendments (P1 review round 36).* A response is dated by the original filings whose figures it shows; an
  amendment dates it only when nothing else is shown (a stale filer's last 10-Q relabelled 10-Q/A and re-dated was
  served fresh). In the filings list, a report date after the filing date (round 36: a 10-Q reporting five months
  after it was filed) is held, save a proxy or information statement's or a redemption notice's (below). A row must
  also bear out its form (round 44: a Form 144 relabelled 10-K, a 424B2 or an 8-K relabelled 10-Q, a Form 4
  relabelled 8-K and a 10-Q relabelled 10-K were served, and a 10-Q or 10-K with no report date passed): a 10-Q or
  10-K carries a report date and a description naming neither the other periodic form nor an 8-K, and an 8-K lists
  its items. Round 51: the primary-document column shifted a row gave 10-Qs and 10-Ks other filings' documents (a
  Form 4 rendering xslF345X03/..., an 8-K, a prospectus) and was served; a 10-Q's or 10-K's primary document is a
  web page or text file (or not named), no xsl rendering and not named for another form (8-K, 424B, DEF 14A, 13D/G,
  FWP, 11-K, 20-F, 40-F), as all 4,586 of 122 filers' lists are, and one that is not refuses the list: half of all
  8-Ks' documents are date-named as 10-Qs' are, so the rows given those show nothing wrong. The accession column
  shifted the same way is a stated limit (D-039). Round 54: a row relabelled as its own amendment or original was
  served (AAPL's newest 10-K as a 10-K/A, KO's 10-Q/A as a 10-Q); a 10-Q's or 10-K's description names "/A" only on
  an amendment and an amendment's is never its original's bare name ("10-K", "FORM 10-Q"), on all 4,586. Round 55: a
  primary document given as another site's address ("https://evil.example/x.htm") was placed in the filing's link; a
  primary document must name a file, or a rendering's folder and file, in the filing's folder (letters, digits,
  dots, hyphens and underscores, at most one slash), as all 29,011 genuine rows of 16 filers do; such a row, or a
  malformed accession, fails the schema. A 10-K, 10-Q or 8-K accepted more than 2 days after its filing date is held
  (round 55: a 10-Q accepted 3 days later was served): of 17,802 such genuine rows of 122 filers, one (a TRIO-TECH
  10-K at 23:14 Eastern the next day) is 2 days late, 7 a day, the rest none; later acceptances belong to other forms.
- *Filings rows held, not lists refused (P1 review round 57).* The row checks above were calibrated on 15 to 16
  large filers. On the submissions of all 122 filers (149,478 rows, fetched 2026-12-31) they refused 41 lists whole,
  as any row failing them failed the schema: 10-Qs and 10-Ks with no description (261 rows) or a generic one
  ("QUARTERLY REPORT", a company name), filed as text or before 2001 with no document, 8-K/As described "8-K" (46),
  10-Qs reporting on their filing date (20), late filers' catch-up 10-Qs and 10-Ks filed up to 544 days after their
  period (Lodging Fund REIT III; 7 filers past round 55's 200 and 150 days), a TRIO-TECH 10-K accepted 2 days late,
  SEC orders on applications accepted months before their date. Now a row that parses but fails a check is held (the
  `filing_rows` check names how many; the list is served without them), and the checks hold none of the 149,478: the
  description is read only for a 10-Q's or 10-K's naming another form or "/A"; 8-K and other forms' amendment markers
  are not read (genuine 8-K, 8-K/A, 4/A, SC 13G, 425, SD/A, S-4/A, DEFA14C and PRE 14A rows break them); a 10-Q or 10-K
  reports on or before its filing date and an original at most 700 days before. Report dates are bounded by form
  (round 57: a 13F-HR reporting 120 or 365 days after its filing, an 8-K's event moved back two years, a Form 3's ten,
  an 11-K's five and a 13F-HR's two were served): only proxy and information statements (DEF/PRE 14A and 14C,
  PREM14A) and redemption notices (N-23C-2) report after filing, 874 of 76,003 genuine rows with a report date, at
  most 86 days ahead, bound at 120; an 8-K, 8-K/A, Form 3, 3/A, 5, 5/A, 11-K, 11-K/A, 13F-HR, 13F-HR/A, NT 10-Q or
  NT 10-K reports at most 450, 600, 1,800, 3,000, 1,100, 1,100, 250, 700, 120, 650, 120 or 200 days before it, above
  the longest genuine lags (371, 505, 1,469, 2,441, 889, 773, 195, 569, 55, 523, 57 and 123). Original 10-Qs and
  10-Ks report on periods in their filing order, both forms together, on all 4,421 of the 122 lists; a later-filed
  one reporting on a period no later than an earlier one's is held with it (round 55's and 57's newest 10-Q moved
  back 150 or 730 days and 10-K 120 or 366 days, where an earlier periodic row is listed: at 6 of 120 lists the 10-K
  is the oldest periodic row of the recent page and is served, D-039). The reviewer's seeds on the 122 lists: an 8-K moved back 730 days,
  a Form 3 ten years, an 11-K five, a 13F-HR two years back or 120 and 365 days ahead and the 10-Q moved 150 days
  back are held wherever the form is listed; a DEF 14A moved 365 days ahead at 115 of 116; the 10-K moved 120 days
  back at 114 of 120 (stated limits: D-039). An unparseable CFTC spreading figure now fails the schema with its row,
  as long and short do (it was served as missing).
- *Filings checks before the forms filter, forms as written, dated documents (P1 review round 58).* A `forms`
  filter dropped rows before the checks ran, so the out-of-order check saw only the forms asked for (the first 10-Q
  of a year moved between the previous 10-Q's period and the 10-K's was held unfiltered and served with forms=10-Q,
  at 10 of 10 lists) and a shifted document column was served to forms=8-K or forms=4 (121 and 120 of 122): every
  check now runs on the whole list and the filter applies after, as company facts' concepts filter does. A form
  written otherwise than EDGAR's own spelling ("10-q", "10-Q ", a full-width digit) escaped the periodic checks, which
  compare exactly, while the filter upper-cased it (a 10-Q relabelled "10-q" with its report date moved back three
  years served at 121 of 121): all 149,478 genuine forms are upper-case ASCII without outer space, and a row not so
  written is held (forms spelled otherwise: round 59). A shifted document column was served unfiltered where no periodic row borrowed a document named for a
  listed form (TechTarget's 10-Qs given a 425's and an NT 10-Q's documents, SunocoCorp's a ticker-dated 8-K's): a
  periodic document named for a 425 or an NT 10-Q or 10-K is another form's (none of 4,586 genuine), and one named
  for its ticker and a date (aapl-20260627.htm) carries its report date (all 1,967 genuine; the 25 dated otherwise,
  such as fhb-20200508x10q.htm, are not read). One periodic row failing the document rule is held (a moved report
  date or a relabelled row); two or more refuse the list as shifted: a shift either way leaves at least 3 on each of
  the 121 lists with periodic rows (242 of 242 shifts refused), no genuine list has one.
- *Forms relabelled outside their family, unserved forms in company facts (P1 review round 59).* Round 58 held a
  form not written in EDGAR's case, spacing or characters, but a 10-Q relabelled "10Q", "10 -Q", "S-8", "NT 10-Q" or
  "10QSB", or a 10-K "10-K405" or "ARS", with its report date moved back three years, escaped every periodic check
  (121 of 121 lists), and a Form 4 relabelled 4/A was served at 26 of 26. On the 122 lists: no row outside the 10-Q
  and 10-K family (with 10-QT, 10-KT, 10-K405, 10QSB, 10KSB and the late notices) has a description naming either (0
  of 149,478), so one is held; the core type is the form itself, or XBRL, LETTER, REDACTED EXHIBIT, ORDER or an
  exhibit's code, on every row, so a row whose core type names another form is held; no row of a form that never
  carries XBRL (ARS, NT 10-Q and 10-K, 10-K405, 10QSB, 10KSB, Forms 3, 4, 5 and 144: 60,517 rows) is flagged as
  XBRL, so one that is is held; and the family's other forms are bound as periodic reports (report on or before
  the filing date, at most 700 days before; their longest genuine lag is 435 days, a 10KSB). The reviewer's seeds are
  held on every list but the 10-QT relabel with its dates kept (D-039). In company facts, a filing whose form is
  not served (a 10-Q relabelled "10Q", "8-K" or "20-F") was left out without a word and the older figures served
  fresh (COST): a filing in a form not served that was filed after every 10-K and 10-Q and reports a later us-gaap
  period supersedes the figures shown, which are judged stale a week after it, with a note naming it (none of 123
  filers' company facts holds one: their 8-Ks, proxies, registrations, 20-Fs and 6-Ks with us-gaap facts report
  earlier periods or were filed earlier); and a fact whose form is not upper-case ASCII without outer space fails
  the schema, as none of 2,622,988 genuine facts is.
- *A newest filing left out as misdated (P1 review round 60).* A filing whose facts disagree on its filing date, or
  dated less than 7 days after its own period end, is left out whole (round 30), but what remained was dated by the
  filing before it: one fact of COST's newest 10-Q dated a day later, or the whole 10-Q dated two days after its
  period end, served the 10-K's figures fresh (JPM, BAC, WFC and BRK likewise at a May clock). A filing left out
  for dates that cannot be a filing's (misdated, or a fact filed before its period ended), not dated more than 8
  days ahead, filed after every filing served and reporting a later us-gaap period now supersedes the figures as
  a filing in a form not served does (round 59): they are stale a week after it, with a note. On the 45-filer
  baseline and the 78 others, no response's freshness changes.
- *Zero EPS, EPS at a filer whose shares changed unit (P1 review round 61).* A 0 has no logarithm, so the EPS ratio,
  level and split checks skipped a zero EPS, and the newest filing's diluted and basic EPS set to 0 were served at 42
  of 42 filers. Of 431 genuine zero EPS facts of 123 filers (46,041 EPS facts), none sits beside income of $1M or
  more that its own filing's weighted shares put at $0.10 or more a share (none at $1M or more reaches $0.10; the
  largest at all is $0.07 on $8,000 of income, a shell; NKE's genuine quarter is $0.48): such a zero is held. A zero
  EPS of a quarter genuinely under $0.10 a share is not judged. MCD counts its weighted shares in millions in its recent filings, 10^6 from the rest
  of its history, so the EPS ratio's whole-history level could not judge them (a level 10^5 off is no step of 10 or
  100) and both EPS x10 were served: an instance more than 10^2.5 from the whole history's level whose 8 nearest
  earlier instances agree within 10^1 on a level that far off too is judged against them (clean-data effect: ledger
  row 65). Net income and its EPS slipped together at COST, whose filing tags no
  pre-tax income line, stay a stated limit (D-039).
- *A combined COT report as futures only; filings-list dates shifted a row (P1 review round 62).* A COT row's id is
  its report date, market code and report kind, F or C, on 360 of 360 recorded rows; the futures-and-options
  combined window relabelled futures only was served fresh with 16% to 45% more open interest, and an id that is not
  exactly date, code and kind now makes the row malformed. An accession number names the year EDGAR accepted it
  in: the acceptance year in New York matches it on 149,478 of 149,478 genuine rows of 122 lists (6 accepted after
  midnight UTC on 1 January, still 31 December there). The filing and acceptance dates shifted a row together were
  served on 122 of 122 lists; any row accepted outside its accession's year now refuses the list, which refuses 121
  of the 122 shifted either way, and all 122 genuine lists are served with nothing held. Round 85: one of 161 more
  lists fetched then (Carlyle's) holds a 25-NSE filed 2019-12-31 and accepted 2020-01-07, and was refused whole; a row
  filed in its accession's year and accepted on a later day (827 of 249,370 rows of all 298 lists, EFFECT and ARS
  among them) is no longer counted, as a shifted row carries its neighbour's own pair of dates.
- *Kraken numbers bounded before CCXT; Treasury bond-market holidays (P1 review round 63).* CCXT expands a precision
  digit by digit while loading markets and raises 10 to a numeric string's exponent while parsing funding, before
  any check of ours: one instrument's precision of 3e9 raised an untyped `MemoryError` after 69 s, and a mark of
  "1e99999999" took 430 s of CPU, blocking every other fetch. The 4 recorded bodies hold integers up to 1.8e12
  (timestamps in ms), precisions from -3 to 4 and numeric strings of at most 17 characters in plain decimal form: a
  body with an integer past 2^53, a precision past 18, or a string of a number's characters with a digit (CCXT
  splits at "e" and reads each part with int(), which takes spaces, underscores and signs) in any other form or with more than 40 digits on a
  side of its point is malformed before CCXT parses it (a typed `ProviderDown`, in 0.3 s). Round 64 found round 63's
  pattern for the plain form passed exponents written with leading zeros, underscores or a space (14 to 71 s of
  CPU) and a precision written with underscores (MemoryError after 103 s); the form is now judged on every string
  that could be read as a number. Treasury publishes no curve on
  Columbus Day or Veterans Day, when the exchanges open (the recorded 2026 file has no 10/12 row): a curve made up
  for 10/12 was served fresh and cleared the gap warning; rows on those days are now held as exchange-holiday rows
  are, and the gap check no longer expects them.
- *Zero EPS without its own share count; partly zeroed filings; repeated Treasury columns (P1 review round 65).*
  The newest filing's EPS set to 0 together with its weighted share counts (also 0, or removed) was served at 10 of
  10 filers (AAPL's diluted EPS as 0 for 8.98), as the zero check read only the filing's own count. With no positive
  count for the period, the count is now the largest weighted share count of the latest earlier filing that reports
  one, else the filing's cover-page shares: on those counts no genuine zero EPS of 123 filers (419) beside $1M or
  more of income reaches $0.10 a share (the largest $0.092 and $0.097, TSLA's first quarter of 2013). A newest
  filing with 40% or 45% of its current column set to 0 was served with most of the zeros (74 of AAPL's 82): the
  zeroed-filing bound is now 0.35, against a genuine largest of 0.289 on 6,379 filings (11q). A Treasury file whose
  7 Yr column is headed "5 Yr" served the 7Y yields as the 5Y (5.02 for 4.94) and no 7Y, as csv.DictReader keeps
  the last of two columns of one name: a column named twice in any file now fails `csv_header` (no genuine file
  repeats a name).
- *Treasury headers by name; zero EPS in any unit; Kraken open interest's far band (P1 review round 66).* A header
  padded with a space ("5 Yr ") passed the required-column check, which strips names, and was read raw: the tenor
  was missing on every day with no warning. Rows are now read by the stripped names; a name no Treasury file
  carries, or tenor columns out of maturity order, fails `csv_header` (round 66: "5 Yr" as "5 Year" with "7 Yr" as
  "5 Yr" served the 7Y as the 5Y, 5.02 for 4.94). The zero-EPS check read only `USD/shares`, so EPS set to 0 and
  moved to `pure` was served at 42 of 42 filers; it now reads any unit (all 431 genuine zero EPS of 123 filers are in
  `USD/shares`, and none is held in any unit). A Kraken open interest 10^4 beyond its recorded range against 24h
  volume (0.0127 to 2,814.5 on 209 traded perpetuals) is held. A company-facts unit whose rows are an object, not a
  list, is a rejected row, as a units map that is not one already was.
- *A filer's own income statement; its own change in cash; malformed series values (P1 review round 67).* PG tags
  no gross profit, operating expenses or costs and expenses, and BA no non-operating total, so no coded identity
  reached PG's cost of goods sold or operating income, nor BA's operating income: x10, x100, /10 and sign-reversed
  were served (PG's cost of goods sold 116.78B for 11.678B, not even flagged), though revenue - cost of goods sold -
  SG&A gives PG's operating income and operating income + other non-operating income - interest and debt expense
  gives BA's pre-tax income. Each filer's operating sum (revenue - the operating lines) and pre-tax sum (operating
  income + the non-operating lines, interest expense under any of its names) are now learned over its last 12
  10-Qs and 10-Ks, one cell per period: the set of lines that closes the most periods within 0.5%, when it closes
  0.8 or more of 4 or more, joins the statement identities for those filings (`_learned_statements`; PG's own sum
  closes 0.77 of its cells, one fiscal-2024 charge of $1,341M on a line of its own repeating as a comparative, and
  21 of its 25 periods, 0.84). Of 123 filers 87 have an operating sum and 57 a pre-tax sum so learned (income from equity investees is tried as an operating line: SBUX's sum adds it). Of the sums that close 0.8, the one over the most periods is taken, so a seed breaking one filing's cells cannot hand the sum to a base that filing does not report (COST's operating income x10 made `Revenues`, absent from its newest 10-Q, the base). That protects the base only: a seed could still unlearn the sum or change its lines (round 68). A relation broken in a
  clean filing holds nothing: a repair must close it exactly. UNH reports two changes in cash: the one including its
  disposal group's closes its cash-flow statement in 22 of 22 cells of its last 12 filings, the declared first in
  18 of 27, and only that one was read, so operating, investing and financing totals x10 or sign-reversed were
  served. Where a recent filing reports two of a statement term's concepts for one period, the one that closes more
  of the filer's last 12 filings' cells (4 or more) is now read in them (`_preferred_signed`; at the three other
  filers of 123 that report both changes in cash there, the disposal group's closes 0 to 3 of 2 to 15 cells and the
  declared one 10 to 26 of 11 to 27, so theirs is unchanged; judged over the whole history and read in every filing,
  it held 17 genuine facts of F's and ACN's 2014 to 2018 filings). Four genuine UNH cash-flow facts of 2024 and 2025
  that the declared change in cash had held are now served, the baseline's only change. EIA and FRED read a value that is present but no number ("4.5O", "4,1", "-") as
  missing, serving the series a step older with no warning; it is now a rejected row (the recordings carry no
  missing marker but FRED's ".").
- *A week carried forward with a figure moved; a sum learned from the filing it judges (P1 review round 68).* The
  newest COT week copied from the week before with non-reportable long and short and open interest each moved by a
  contract, its printed changes made to agree, was served fresh at 6 of 6 recorded series, and a copy of the week two
  before at the 3 futures-only ones: the copy check compared the week before only, and only for equality. A week
  now is held when 0.75 or more of its figures (open interest and every category's long, short and spreading, 6 or
  more of them) are within 2 contracts or 0.1% of the same figure in any earlier week of the window
  (`check_near_copies`); on the six recorded series of 60 weeks no genuine week has more than 3 of 8 of its figures
  so close to an earlier week's (legacy; 0.375), nor more than 1 of 15 equal to one. A filer's learned sums
  (round 67) were learned from its last 12 filings including the one judged, so a seed in that filing could move
  them: VZ's equity income x10 in its newest 10-Q made a set without that line the best, and the seed was served.
  Each of those filings is now also judged by the sums its 11 others give (`_learned_statements`), which its own
  cells cannot move; the sums of all 12 still apply, as a sum learned without the filing judged drops a line the
  filer began to report in it (KO's other operating costs, held through the sum of all 12). Seeding each line of
  the learned sums in the newest filing of the 45 filers, x10 and sign-reversed, 147 of 160 are held (146 before);
  the 13 served are in D-039.
- *A copy written back over the row it copies (P1 review round 69).* The copy checks held the later row of a copy
  only, on the reading that a copy carries an earlier row forward. An earlier row overwritten with a later row's
  figures is a copy too, and was served while the genuine row was held: the COT week two before the newest given
  the next week's figures was served fresh at 6 of 6 series (WTI's open interest 1,889,422 for 1,878,576), Treasury's
  10/16 given 10/19's curve served its 10Y at 5.15 for 5.09, and AAPL's newest 10-K with its prior-year balance
  column overwritten by the current one held the genuine FY2026 balances and served the copies as FY2025's (assets
  404,548M for 359,241M). A copy cannot tell which of its rows is genuine, so every row of it is now held: the COT
  and bar copies (`check_copied_rows`, `check_near_copies`), Treasury's repeated curves, EIA's repeated weeks, and
  an SEC part held as copied with the comparatives or previous filing's figures it equals. Figures 0 in both weeks no
  longer count toward a COT near copy (a thin market's empty categories). A response then ends at the newest row no
  copy touches, or is refused as stale when that row is too old. On the recorded cassettes nothing more is held (COT
  60 of 60 weeks served at 6 of 6, Treasury 2,814 points, EIA 60 and 60, Kraken 60 bars, SEC 10 held as before), and
  the 45-filer baseline holds no genuine fact. `as_float`, which reads CFTC's and Kraken's numbers, now takes only a
  plain ASCII decimal: "1_000", other scripts' digits and "nan" or "infinity" read as no number.
- *Tax rates judged (P1 review round 80).* The effective tax rate x10 or x100, and the statutory rate x100, were
  served fresh at 10 of 10 filers (AAPL's 0.17 as 17.0): the statutory rate was read only as a multiplier and no
  check read the effective rate. An effective rate 10^0.75 or more off its filing's income tax over pre-tax income
  for the same period and sign is held (RATE_OFF_LOG; 5 of 8,327 genuine pairs of 123 filers lie that far, at 4
  filers, 2 of them a filer's own x100 slips), and so is a statutory rate beyond 1 in magnitude (none of 4,037
  genuine ones is beyond 0.617). Other rate lines in `pure` (reconciliation percents, lease discount rates,
  option-model inputs) stay in the single-line class: genuine facts of most already exceed 1 (a lease discount rate
  reaches 32,000).
- *Documents of any two forms, a ticker rewritten untraded, a mid-year Treasury print (P1 review round 85).* Two
  forms' newest rows exchanging primary documents were served with each other's URLs for 334 form pairs beyond round
  84's 8-K pairs (a Form 4 given a 144's rendering at 99 of 100 lists, a 10-K a comment letter's filename1.htm). On
  283 genuine lists of distinct filers (221,360 rows): each SEC rendering (xslF345, xsl144, xslEFFECT, xslF25,
  xslFormD, xslSCHEDULE_13D, ...) sits only under its own forms since the day it began, and a Form 3/4/5 rendering's
  file names its own form (58,750 of 58,750); 424B, ARS, S-3ASR, pre14a, defa14a and defm14a names sit under their
  forms and filename1.htm under none of the periodic, current, ownership, proxy or registration forms; an inline page
  of a form other than an 8-K is named for its report date or a day within 10 of filing (3,798 of 3,798); and a
  document whose name ends with another listed form's name (d332056d8ka.htm, e24349_ko-8a12b.htm) sits under that
  form or its group. Of 15,162 two-form seeds on 119 lists, 1,546 are served (4,218 before); the rest are stated in
  D-039. A row filed in its accession's year and accepted on a later day no longer refuses the list (Carlyle's
  25-NSE, one of 161 fresh lists). A Kraken ticker reads as untraded only with no trade field and no volume at all
  (PF_RENDERUSD with its last trade removed and vol24h zeroed, its quote volume kept, was served fresh); one rewritten
  whole is stated in D-039. A Treasury 20Y bad print mid-year (4.21 for 4.81 on 03/17) held 03/17 to 03/20 whole, as
  the curve's genuine rise then read as a moved row without the 20Y that told it apart: a lone print the price rule
  holds, whose tenors around it sit on their own yields, is read as the mean of the days beside it when judging
  moved rows, so the print alone is held; the moved-row and any-filler counts are unchanged (20,354 of 21,276;
  630 of 630 one-day runs). The counts of round 84 are corrected (176,157 of 177,351; 2,269 inline pages).
- *Two bad Treasury cells, a half-point print (P1 review round 86).* Two tenors of the newest day keyed in another
  unit (the 2Y and 3Y of 10/20 x2) refused the file as stale, holding 10/15 to 10/19 whole (4 of 13 adjacent pairs
  x2, 4 x0.1, 10 x10); two cells of one day mid-year held up to five genuine days whole (the 7Y and 10Y of 03/31 each
  0.6 high held 03/31 to 04/07, 70 points; 7 of 741 pair seeds, 3 of 532 two-day seeds; one 20Y of 09/25 held 09/22);
  and a one-day print of 0.5 on one tenor was served fresh (the 3Y of 09/21 as 5.32 for 4.82; 136 of 1,372 seeds),
  as the robust z-score of daily changes left about 0.5 to 0.6 unflagged. A run of up to 3 days of a tenor 0.3 or more
  off both the day before and the day after, in one direction, is a bad print: no genuine run of 1 to 3 days of the
  2026 file sits more than 0.09 off both sides (the largest daily move is 0.16). A day carrying any cell the price
  rule holds is judged for moved rows on its own values; every other day against the curve with each such cell read
  as its tenor's yield interpolated between the nearest clean days (the last clean day at the newest end; a tenor's
  oldest day as itself, as a run of 10 days moved beside 01/02/2026 otherwise read as unmoved). Every seed above now
  holds only its own day, the newest day's pairs leave the file served; moved-row counts are unchanged (20,354 of
  21,276; 4,201 of 6,300 ten-day runs) and clean days held beside short moved runs fall (1,009 to 19 for one day).
- *Documents across forms, one bad Treasury print, a traded ticker with no time (P1 review round 84).* An 8-K and a
  Form 4, 13G, S-8, 10-Q, 10-K or DEF 14A exchanging primary documents left one or both served (8-K and Form 4 at
  119 of 119 lists, 13G 110 of 110, S-8 101 of 104, DEF 14A 88 of 116, 10-Q 65 of 121, 10-K 43 of 120). A document
  named for a form family (8-K, 10-Q, 10-K, xslF345, 13G, S-8, filing fees) sits only under its forms; a Form 3/4/5
  filed since July 2003 and a Schedule 13 carry an SEC rendering (any xsl... document until round 85, which binds
  each rendering to its forms); an inline XBRL page sits only on an XBRL
  row and, on a 10-Q or 10-K, is named for its report date, on an S-8 for a day within 3 of filing and on a proxy
  statement within 10 (2,269, 6 and 211 genuine rows, every one); a proxy document named def_14a or proxy2026 is
  read; and the XBRL row a held row's page came from, or whose page is dated on that row's dates, is held with it.
  On the 137 genuine lists none is held; the swaps are now held at 119, 110, 98, 111, 121 and 120 of those lists,
  and the same-form swaps left are stated in D-039. A single Treasury tenor x2 or x0.1 on the newest day refused
  the whole file as stale (6M, 1Y, 2Y, 5Y, 30Y) or held 15 to 43 genuine points: the round-75/76 moved-row checks
  read the days beside it as moved against it. A run now reads as moved only if it does so without its worst cell
  too; each tenor's bad print holds just that point (D-039 restates the moved-row counts). A Kraken ticker that has
  traded (a last price or volume) but carries no lastTime is refused as before round 83, not stamped with the
  response's time; only a contract with no trade is. D-039's accession-shift line is corrected: the shift is
  refused at 121 of 122 lists by the acceptance-year check.
- *A copy inside its period, documents exchanged, a ticker with no trade yet (P1 review round 83).* Round 82's
  short-copy check judged only cells ending on the current end, so a headline cell copied x10 under the first day
  or month of its period was served (AMZN's quarter revenue as 2,019B for July; one-day copies at 10 of 10
  filers). A headline flow or EPS lying inside a longer current cell of its line that has a comparative, with no
  comparative of its own length, is held at twice that cell or more; investing and financing totals are judged only
  ending on the current end, as they change sign within a year. Of 208 genuine such pairs of 123 filers 4 are
  twice the longer (2 filers, older filings). Two filings-list rows each carrying a primary document dated on the
  other's filing or report date, more than 3 days from their own, are held (BA's two newest 8-Ks given each
  other's documents were served with wrong URLs at 136 of 136 lists); of 338 off-date genuine rows of 137 lists no
  two so cross. A Kraken ticker with no lastTime (PF_GBPUSD and PF_CHFUSD, which have not traded) is stamped with
  the response's serverTime instead of being rejected, which refused every ticker asked for with it. The
  cash-flow identity reads CSCO's exchange-rate tag (its operating cash flow x10 was served). D-039 now states that
  a whole Kraken ticker rescaled by a whole number (x2 to x4), like one by a power of ten, stays on its tick grid
  and is served on a single-contract pair; the instrument's contract counts span far more than a factor of 4 in
  notional.
- *A form its own description names, a late acceptance, a short copy, a mark off its book (P1 review round 82).*
  A filing relabelled as another form was served under it whenever its form was not a 10-Q, 10-K, 8-K or proxy
  (814 seeds at 122 lists: BA's 11-K as S-8, Tuya's 20-F as 6-K), as the description was read only on those
  forms. On the 149,478 rows of 122 filers' lists a description naming 11-K, 20-F, 40-F, 6-K, S-8, S-1, S-3,
  S-4, F-1, F-3, F-4, 424B, 13D or 13G, SD, ARS, FWP or POS AM, or a document named for 11-K, 20-F, 6-K, FWP, S-8,
  S-1, S-3, S-4 or 424B, sits only under that form's family (8-K is not read: 425s and DEFA14As name it; F-forms
  are not read in document names, where "f3" names Form 3 renderings): a row whose description or document names
  another form is held (629 of the reviewer's 814 seeds; the rest are exhibits or rows naming no form, D-039), and
  is kept, held, in a forms query for the form it names. A filing accepted more than 7 days after its filing date
  is held unless its form is one the SEC or an exchange files (EFFECT, NO ACT, REGDEX, CERT*, SEC STAFF *, APP *)
  or an ARS: filer-made forms are accepted at most 5 days after filing on the 122 lists (Form 3 5, Form 4 and
  SC 13G 4), SEC forms up to 207. A headline flow, EPS or operating, investing or financing cash flow of a
  filing's current column with no comparative of its length a year earlier that is twice a longer current cell of
  its line with a comparative is held (a x10 copy under 30 days beside the quarter was served at 30 of 31 seeds): 2
  of 21,758 genuine such pairs of 123 filers are, none in a newest filing. A Kraken mark more than x1.1 outside its ticker's
  bid, ask and last trade, with a two-sided book, holds mark, index and funding (PF_RENDERUSD's x1.3 was served,
  as its pair has no other contract and x1.3 is inside the x1.5 mark-to-median allowance): 168 of 205 recorded
  tickers' marks lie inside their book, none more than x1.022 outside.
- *Tax rates judged in magnitude and from both sides (P1 review round 81).* The statutory rate /10 or /100 was
  served at 42 of 42 filers (0.021 for 0.21), as only a rate beyond 1 was held, and the effective rate x(-10) was
  served, as only same-sign pairs were judged. Both rates are now read against their filing's own amounts for the
  period, in magnitude whatever the sign: the effective rate against income tax over pre-tax income (9 of 8,571
  genuine pairs lie 10^0.75 off, at 5 filers), the statutory rate against the tax at the statutory rate over
  pre-tax income (3 of 1,187, at 2 filers). A statutory rate with no such amount is held outside 0.1 to 1 in
  magnitude (5 of 2,850 genuine ones, 0.07 and 0.045 among them). None of these genuine facts is in a newest filing.
  D-039 states the rates no amount anchors.
- *Learned line traits: never negative, only an instant, only a duration (P1 review round 79).* Round 78 named
  11 share lines; the class was open: 93 of 94 footnote lines no genuine filing reports negative were served fresh
  sign-reversed at 9 filers, and a non-headline line x10 given the other period type (a balance a start, a flow none)
  was served at 6 filers for 20 line-filer pairs, as every check pairs a fact with others of its own type and 11l
  judged only headlines. `scripts/learn_sec_line_traits.py` learns from the 123 filers' files the lines reported by
  at least 30 of them in at least 300 10-K and 10-Q facts: 209 never negative, 212 only instants, 202 only durations
  (`rd_data/adapters/sec_line_traits.py`). A negative value of the first, or the other period type of the others, is
  held. Learned on the 45 filers alone (10 filers, 100 facts), the lists hold 234 of 403,463 and 267 of 861,929 of
  the 78 other filers' facts, 18 of the 26,912 facts of their newest filings (the filing each filed last, 10-K and 10-Q forms), at 9 small filers.
- *Cover and footnote share lines sign-reversed (P1 review round 78).* The public float, shares issued and
  authorized, par value, antidilutive securities and preferred share lines sign-reversed in the newest filing were
  served fresh at 8 of 8 filers (AAPL's public float as -3.6 trillion). None of them is negative in the 10-K and
  10-Q facts of 123 filers, but 2 of 10,529 shares issued (GAP's own sign error in 2014): they join the never-negative
  lines.
- *Share counts under another unit, and a block moved inside a Treasury row (P1 review round 77).* A share count
  x10 (weighted diluted, basic or cover) copied beside the genuine fact under ``Shares``, ``share`` or ``pure`` was
  served fresh at 4 of 4 filers (COST 4,441,760,000 for 444,176,000): a share count in a unit other than ``shares``
  is now held, as EPS was in round 76 (all 65,560 genuine share-count facts of the 123 files are in ``shares``). A
  block of Treasury tenors moved one cell along inside the row, the tenors after it genuine, was served fresh (the
  2Y as 4.51 for 4.79 on the newest day); no rule measured on the 2026 file tells it from a genuine twist of the
  curve without holding genuine days, so it is a stated limit with those measurements (D-039).
- *Other column spellings, any filler and EPS under another unit (P1 review round 76).* A COT position written under
  the other spelling `FIELDS` accepts (``prod_merc_positions_long_all`` for ``prod_merc_positions_long``) had its
  share, printed-change and crop-year columns looked up from that spelling, found none and was not judged: two
  categories' longs and shorts so exchanged in the newest week were served fresh at 4 of 4 disaggregated and TFF
  cassettes (producer/merchant long 172,680 for 660,971). The companion columns are now found from either spelling
  (`_SPELLINGS`), and a position under two names, or with no share or printed change, is refused; every one of the
  4,080 positions of the recorded rows is spelled the first way, once, with both. A Treasury row moved along with a
  filler neither blank nor repeated (the midpoint of the neighbours, the day before's value, a nudged cell, an
  extrapolated end) was not judged (13 of 14 tenors wrong on the newest day): such a row is now judged against the
  days within three either way (`_moved_any_days`), a day taken as moved when it reads so against more of them than
  it agrees with; of 3,780 days seeded so in runs of one to three (five fillers, one and two cells) all are held, with
  about two clean days beside the run held too. On the 2026 file no genuine day is held, and the blank and repeated-cell
  seeds held rise to 20,628 of 21,276 (D-039). Diluted and basic EPS x10 copied beside the genuine figures under the
  unit ``USD/share`` was served fresh at 5 of 5 filers (COST 56.6 for 5.66): EPS in a unit other than a currency per
  share (``<currency>/shares``) or ``pure`` is now held (241 and 20 of the 123 genuine files' EPS units; none other).
- *Rows moved alike, a move of two cells and crop-year cells left out (P1 review round 75).* Two or three newest
  Treasury days moved alike vouched for each other: blank-shifted at the 4M, 10/20/2026 served 9 of 13 tenors wrong,
  fresh (the 2Y as 4.51 for 4.79), as the blank rule read the other seeded day as a tenor stopping and the shift rule
  compared each day only with the one beside it; a move of two cells was not judged at all (11 of 14 wrong). The two
  rules are now one (`_moved_days`): a row with a filler (a blank or a cell repeated where the move starts, or at its
  filled end) and a run of one or two cells moved is judged against every day within five either way; a blank is
  judged by the days within five on each side; and a day beside a held one with the same filler is held too, so a
  run of days moved alike is held from a clean day at either end. On the 2026 file 0 of 201 genuine days are held
  and 20,387 of 21,276 seeded days (runs of 1 to 40 days) are; every reviewer seed of rounds 73 to 75 but the
  whole-file move serves none of its day's tenors (D-039). The COT crop-year check skipped a position whose crop-year
  cells were missing, so the round-73 swap with them removed or nulled was served fresh at 4 of 4 legacy and
  disaggregated cassettes (noncommercial long 365,799 for 224,804): each report type's crop-year columns are now
  listed (`CROP_YEARS`, the legacy noncommercial spreading ``noncomm_postions_spread_all`` over
  ``noncomm_positions_spread`` and ``_1`` included, which was not read), and a cell left out or empty disagrees;
  all 3,120 pairs of the recorded rows add up.
- *Irregular crop-year names and a row moved along without a blank (P1 review round 74).* The crop-year check read
  only ``<x>_all`` against ``<x>_old`` plus ``<x>_other``, but the disaggregated report names producer/merchant,
  other reportable, managed-money spreading and total reportable short positions without ``_all``, with crop years
  ``_1`` and ``_2``: a coherent long/short swap rewriting only the regular names' crop years was served fresh at both
  disaggregated cassettes (producer/merchant long 307,828 for 660,971). Those names are read too: 2,880 of 2,880
  position pairs and 240 of 240 open interests of the recorded rows add up, and the swap is held, stale. A Treasury
  row moved along by a repeated cell (or its first tenor dropped and the last repeated) has no blank, and the newest
  day served 13 of 14 tenors wrong, fresh (the 20Y as 5.12 for 5.47): a day whose run of 3 or more tenors to the
  row's end, starting at a repeated cell (or ending at one), sits on the neighbouring tenors' yields of the day
  before or after at least twice as closely as on its own, and at least 0.03 off its own, is held with the gapped
  rows. On the 201 genuine days of 2026 none is flagged (the nearest comes to a factor 1.03); of 1,206 seeded
  one-day shifts 1,204 are caught. It judged a day only against the days beside it, which could be moved alike
  (round 75). The oldest day with a blank tenor is now judged by the day after it,
  as the newest is by the day before: it was never judged, and its row moved along served 11 of 12 tenors wrong.
- *A column relabelled, a charge quarter, a row moved along and a unit changed (P1 review round 73).* Every USD
  fact of a newest 10-Q's current column relabelled EUR, its comparatives left in USD, was served fresh (MSFT
  revenue 92,279M EUR) and the genuine USD comparatives held: the column's most common unit was taken as the
  filing's currency. A filing names its currency only when its comparatives' most common currency is the current
  column's; else the company's currency judges it and every current-column fact in the relabelled unit is held (of
  6,534 filings of 123 filers none has a current column in another currency than most of its comparatives; AMZN's
  newest 10-Q so relabelled: 226 euro facts served before, 261 of 261 held after, stale). An EPS in a currency per
  share other than the filing's is held. JNJ's Q3 2026 EPS x10 was served (0.90 for 0.09) and its genuine 210M
  income held: a charge quarter far below its history looked like the slipped figure. A quarter's income that its
  filing's year to date less the earlier filing's shorter period adds up to, within rounding (at most 1M), is
  confirmed, and so is an income of the same filing, period and value (AT&T's diluted income to common); the
  seeded EPS is now held at JNJ and AT&T, beside the genuine share counts of that quarter (safe side), and the 45-
  and 78-filer baselines are unchanged. A Treasury row a field long or short anywhere in the file is now rejected
  (the response refused), not only the last; a row with a blank tenor that the days on both sides carry, or on the
  newest day one the day before carries, is held with a warning, as its cells may have moved along (22 of 22 days
  of the reviewer's shifted rows served wrong before, all held after; the 201 genuine rows of 2026 carry 0 blanks).
  An EIA row whose unit is not its series' own (MBBL, BCF), or whose series description names another, is rejected.
  A legacy or disaggregated COT week whose all-years figures are not its old plus other crop years is held (on the
  regularly named columns only, until round 74); a financial futures report has no crop years, which stays a limit
  (D-039).
- *A filing left with its cover page, and a filing of one line (P1 review round 72).* A newest 10-Q or 10-K whose
  us-gaap facts were removed, given another form or moved to another taxonomy, its cover (dei) facts kept, left the
  older figures served fresh with no note at 28 of 40 filers: the cover facts kept the filing's date as the latest
  filed, so the filing was never taken as a newer one left out. An original 10-Q or 10-K filed after the figures
  shown with none of its figures served (its cover alone, or the few facts left misdated, as GAP's two srt facts
  were) now supersedes them: stale a week after it, with a note. Of 6,480 original 10-Qs and 10-Ks of 123 filers' company
  facts, 2 carry no figure and neither is its filer's newest; the 45-filer baseline and the 78 others are unchanged.
  With the newest filing's us-gaap facts removed, 41 of 45 filers are now stale a week after it (13 of 45 were
  before); the other 4 carry no cover fact in that filing, which then leaves no trace (D-039).
  DIS's net income relabelled EUR across its history was served in its 10-K/A 0001744489-24-000064, whose only
  currency facts are three net income cells, so EUR became that filing's currency: a filing names its own currency
  only with three or more currency lines (`REPORTING_COLUMN_LINES`; of the 45 filers' filings only that one has
  fewer), else the company's currency judges it, and all 121 relabelled cells are held.
- *A form's markers and a contract sent twice (P1 review round 71).* The filings list required items on an 8-K but
  took any form outside the periodic family as given, so an XBRL 8-K relabelled S-8, DEF 14A or SCHEDULE 13G/A, its
  items kept, was served under that form at 121 of 121 lists (Boeing's 8-K of items 2.02 and 9.01 as an S-8, gone
  from an 8-K monitor), and a DEF 14A relabelled S-8 at 26 of 103. On 149,478 genuine rows item codes appear on 8-K
  (12,862, every one), 8-K/A (308), ABS-15G (4) and 8-K12B (3) only; a document named for a proxy statement on 789
  rows, all DEF 14A, DEFA14A or DEFR14A; a description naming "14A" or "PROXY STATEMENT" on 2,889, all of the 14A
  family. Rows breaking these are held: 121 of 121 and 103 of 103 lists now, the 122 genuine lists still served with
  none held. Kraken: a contract's ticker listed twice had CCXT keep one copy, so a second copy's figures were served
  (open interest x1.5, the mark 2% up), and a candle time sent twice with a doctored copy first served the doctored
  close with a warning only. No recorded response repeats a contract (229 tickers) or a candle time (60), so a
  contract sent twice has every figure held and a candle time with differing copies refuses the response (an exact
  copy is still reported and served). A ticker body reporting "result": "error" is an outage; a ticker missing one
  of its five figures is reported as `incomplete_tickers`; a candle volume is read as a plain decimal.
- *A comparative column carrying another period's figures (P1 review round 70).* The copy checks judged a filing's
  current column only, so its comparatives could carry any other period's figures: the newest 10-K's year-back and
  two-years-back annual flow columns exchanged were served at 43 of 43 filers (AAPL's FY2025 revenue 391,035M for
  416,161M, net income 93,736M for 112,010M), as were the two-years-back column given the current year's figures
  and the year-back column given the two-years-back's; a 10-Q's year-end balances given the last 10-Q's, or the
  year-end before, at 5 of 5 (MSFT's receivables 60,041M for 80,876M), and a 10-Q's prior-year quarter given the last
  10-Q's at 3 of 3. Columns are now compared by kind (balances, or flows of one length) as `_period_copies`: two
  columns of one filing with half or more of 10 or more shared currency lines equal have every equal cell held;
  a comparative column with half or more of its lines equal to what earlier filings (filed before its day) gave for
  one other period, and more of them than equal what they gave for its own, is held whole. Against earlier filings
  figures match within 0.2%, as a filer can round afresh (LLY's FY2025 10-K gives its comparatives to the million,
  646M where the 10-K before gave 645.6M). On the 45 filers it holds nothing in any filing (genuine 10-Ks repeat at
  most 0.144 of their lines between two columns, as the round-70 review measured). On the 78 others it holds 220 facts at 5 filers, each a column the
  filer dated as another period: Trio-Tech's newest 10-Q tags its June 2026 year-end balances as 2025-12-31 (assets
  60,687,000 where its previous 10-Q gave 45,729,000), the only newest-filing case (59 facts), and older filings of 4
  filers print one quarter's flows under two quarter ends. FRED, EIA, Twelve Data and Kraken candles now read numbers
  through `provider_number`, the plain-decimal rule of round 69.
- *Duplicates and bounds (P1 review round 31).* One filing reports a fact once: a second value for the same
  concept, unit, period and filing is refused whatever its `frame` (the check had keyed on the frame, so a copy
  without one served both values; there is no duplicate of any kind in 1.31 million facts of 45 filers). Positive
  operating income above the same period's largest revenue line (never above 66% of it on 7,093 filing periods)
  holds the side that also breaks by 10^0.5 from the prior-year figure its filing prints, both when neither or both
  do (round 31: PG's quarterly operating income ×10, $59.37B against $23.28B of revenue, was served). Revenue ×10
  alone is not caught: neither its prior-year comparative (TSLA's 2013 revenue grew 10^1.27) nor its ratio to cost
  of revenue (tagging changes move CAT's and T's by 10^0.98 and 10^-1.9) gives a safe bound.
- *Cover shares (P1 review round 30).* A filing's cover-page shares outstanding (all classes) and its latest weighted
  average shares sitting 10^(1±0.5) or 10^(2±0.5) apart (never on 2,673 filings of 45 filers; the genuine gaps are
  powers of 1000 or under 10^0.5) mean one of them was keyed a decimal off: the side that also breaks from the same
  figure in the filing before is held, and both when neither or both do (round 30: the cover share count ×10 was
  served at 28 of 28 out-of-sample filers).
- *Outside the calibration set.* The rules were calibrated on the 15 filers above; on 30 others (round 29 reviewer's
  set, 839,278 facts, data to 2026-11-24) clean data has 1,174 facts held (0.14%, twice the calibration rate), 10 of
  them in a newest filing (MCD share counts filed in millions; JNJ and PEP antidilutive share counts). PG's newest
  10-Q serves a single revenue, cost or operating-income line ×10 (5 of 5 seeds; SBUX's and DIS's annual revenue
  ×10 likewise, round 30), and in 2019 snapshots a flow column
  with every sign reversed is served at 5 of 45 filers (DIS, KO, PFE, VZ, GE): those single-line and sign rules do
  not yet carry over to every filer (round 29, open).

Fetching and checking each filing's calculation linkbase is the complete fix. It is recorded for the phase that puts
fundamentals into reports (STATUS). (P1 review rounds 6–12.)

### D-037 · 2026-12-29 · JSON on the standard library; four orjson advisories accepted for ccxt only
**Decision.** Our code parses and writes JSON with `rd_core.jsonio`, on the standard library, not orjson. The
dependency audit ignores PYSEC-2026-4403, -4404, -4405 and -4406, listed in the Makefile's `AUDIT_ACCEPTED`.
**Reason.** These four advisories against orjson 3.13.0 were published after the last green audit. Two are
memory-safety bugs in decoding and in the compact encoder; one is hash-collision key confusion in decoding. Every
adapter decodes untrusted provider payloads. 3.13.0 is the newest release and the advisories say the bugs are
unfixed upstream, so no upgrade clears them. `rd_core.jsonio` keeps the behaviour the code relied on: strict UTF-8,
`NaN` and `Infinity` refused when decoding, compact output, ISO datetimes, and non-finite floats written as null.
Round 33 found two gaps against orjson, now closed: a lone UTF-16 surrogate escape is refused (the record could
not be written back out as UTF-8), and nesting too deep for the interpreter raises a decode error, not a
`RecursionError` that escaped the adapters' malformed-response handling and the circuit breaker.
orjson stays installed only because ccxt requires it on CPython, and ccxt uses it to parse Kraken's responses
internally. That remaining exposure is what the four ignores accept. **Review.** Re-check by 2027-01-31. Drop each ID
from `AUDIT_ACCEPTED` as soon as a fixed orjson release exists, and move ccxt to it.

### D-038 · 2026-12-29 · P1 exit criterion 2 is judged against a fixed seed catalogue
**Decision (the project owner's, 2026-12-29).** "QA checks catch seeded bad data" is met when all three hold:
1. Every seed under **Caught** in `docs/qa/SEED_CATALOGUE.md` is held or refused, as its named test asserts, and that
   test passes in CI. `test_seed_catalogue.py` keeps the catalogue and the suite in step.
2. Clean data stays clean. The recorded cassettes replay with every response served. On the SEC clean baseline (the
   45 calibration and out-of-sample filers, `docs/qa/sec_clean_baseline.json`; 43 are served at the baseline clock,
   as XOM's and C's newest filings are too old to serve), no genuine fact of a newest filing is newly held, and every
   response keeps its freshness.
3. Every class under **Stated limits** is documented in DECISIONS (D-039 lists them all) with why no safe check
   exists: the measurement on genuine data where one was made, or the reason the source carries no anchor for it.

A reviewer verifies these three and may hunt for new seeds. A new finding outside both parts of the catalogue is a
major. It is either fixed and catalogued under Caught, or, when a measurement on genuine data shows no safe check
exists, recorded under Stated limits with that measurement; the next review then verifies the entry. Crashes,
untyped errors and regressions are always majors and are fixed.
**Reason.** Review rounds 1–34 all returned ONE MORE PASS. Every round fixed what it found, but each fresh reviewer
seeded a new class, mostly single SEC lines in no relation to check them against. The complete check for those (each
filing's calculation linkbase, D-036) belongs to a later phase. An open-ended adversarial search cannot converge, so
the owner fixed the criterion to the catalogue of everything found so far, plus a rule for what any new finding needs.

### D-039 · 2026-12-29 · P1 stated limits: what QA does not catch, and why
**Decision.** These seed classes are known and not caught by P1's QA. Each is listed under Stated limits in
`docs/qa/SEED_CATALOGUE.md` (D-038). Measurements are on the recorded cassettes unless named otherwise; the SEC ones
are on 45 filers' company facts to 2026-12-29.

*SEC EDGAR.*
- A single line slipped by a power of ten with no relation and no stable ratio to anchor it, in one filing or
  across its whole history (11u anchors cash and revenue; a history slipped whole moves every comparison of the
  line with itself, so other lines' whole histories are caught only through their relations). Covers dividends per
  share (a special dividend is 10× the regular one; times weighted basic shares it meets total dividends within
  10^0.5 on 8,049 of 8,218 genuine triples at 70 filers, but 169 lie further off, among them 10^1.5, 10^2.3 and
  10^3, so a x10 check on the relation holds genuine facts, round 78), income tax and equity where no identity of their filing ties
  them (genuine swings and buybacks reach 10× on both counts: 82 and 4 genuine facts within 10^0.3; BA and MCD 2016;
  operating cash flow is tied by the change in cash and held where a change in cash the filer reports closes its
  statement: of two reported, the one its own history closes is read, round 67), cash-flow lines in no relation whose own history
  swings by a decimal (debt issued and repaid, short-term borrowings: held only beside their statement's held total
  when within 10^0.25 of its step, round 36), and capex where the
  genuine ratio rises fast (ORCL moved 10^0.6 in a year). Continuing-operations EPS has a relation (times its
  weighted shares it gives continuing-operations income: 5,433 of 5,934 genuine triples at 43 filers within
  10^0.05), but not one a ×10 check can use: 10 genuine triples sit at 10^0.9 and 10^1.4 and 8 at 10^-0.9 and
  10^-1.2, and 182 at 10^-3 or 10^-6 (shares in thousands or units), so its x10 is served (round 77: WMT's 20.9 for
  2.09). D-036 rule 11a holds 12 lines this way. Inventory or
  long-term debt is also served where the filer's genuine ratio moved 10^0.4 (AAPL inventory) or the filing tags no
  total liabilities (AMZN). The balance sheet's shares outstanding ×10 alone is served (round 48: AAPL 145.3B for
  14.5B): it lies within 10^0.25 of the cover count on 3,497 of 3,560 genuine filings, but 19 filings at 14 filers
  (AAPL, C and ORCL among them) are 10^0.75 or more off, so the cover count does not anchor it. A part keyed x10 that
  stays under its total, or under twice a total of liabilities or costs, is not bounded by it (D-036 6b; round 55).
  The class is wider than these lines: of the round-55 seed script's x10 seeds on the current cells of 19 lines at 12
  filers, comparatives kept, 92 of 166 were served on round 55's code and 81 are on the 1.01 part bound, on 13 lines
  (served/seeded: receivables 1/11, accrued liabilities 6/6, accumulated depreciation 3/5, depreciation and
  amortization 7/8, employee liabilities 7/7, goodwill 4/10, intangibles 5/6, current liabilities 2/12, lease
  right-of-use assets 10/10, other noncurrent assets 11/12 and liabilities 11/11, PP&E 2/7, retained earnings 2/12,
  share-based compensation 10/11; current assets, cost of revenue, gross profit and operating income all held at
  those 12 filers; round 67 found cost of goods sold and operating income served at PG and BA, whose statements
  close only through sums no coded identity names, and those sums are now learned from the filer's own filings,
  D-036 round 67). The comparative the filing prints does not
  anchor such a line: on 25,274 genuine current-against-year-earlier pairs of those 14 lines at 123 filers, 371 move
  10^0.75 or more (share-based compensation 127 of 5,386, goodwill 36 of 1,647, retained earnings 40 of 1,858), so a
  bound tight enough to catch x10 holds genuine figures. Current assets x10 landing between 1 and 2 times total
  assets (CVX, AT&T, ORCL and CIK 1744489) is held by the part bound since round 55.
- Non-decimal factors on some lines (×2, ×1.25, assets ×1.5 against liabilities and equity) are flagged by the
  identity checks where they break one, not held: genuine restatements and acquisitions move lines by such factors.
  A whole original filing keyed so breaks no identity and is held by 11q only when its comparatives disagree with
  the company's earlier figures, a whole amendment by 11s when its figures disagree with the original's; with only
  a current column keyed so, it is served (no comparative disagrees). Two lines of one filing exchanging values
  (revenue and cost of goods, current assets and liabilities, investing and financing cash flows) are the same
  class: where the swap breaks an identity it breaks it by no power of ten, which the checks flag but cannot pin on
  either line, as genuine filings also leave relations broken as tagged (MMM's cash-flow statement, AMZN's rate
  reconciliation); a swap inside one sum (R&D and SG&A) breaks nothing.
- A copy or carry-forward too small to tell from genuine repeats: fewer than 10 lines of a part, or under half of
  them equal to their comparative (60% to the previous filing's figures, 50% for a quarter's flows against the last
  10-Q, QUARTER_CARRIED_SHARE). Genuine parts repeat up to 0.25 of their
  lines against the comparative and 0.413 against the previous filing (D-036 11c); MSFT's newest 10-Q carries 2
  quarter lines its 10-K also reports, so 2 carried lines are served. A comparative column is judged the same way
  (round 70): under 10 currency lines, or under half of them equal to another column of its filing or to what
  earlier filings gave for another period, it is served; genuine 10-Ks of 45 filers repeat at most 0.144 of their
  lines between two columns.
- A filing date moved earlier but still 7 days or more after its period end, or later but within the filing window
  (200 days for a 10-Q, 150 for a 10-K; genuine lags reach 133 and 66 days), and a filing's dates moved back a
  month, which leaves a quarter about 60 days after the filing before it (held under 60, D-036 11g) and amounts to
  the same lag. The filings index
  carries the true date and is not yet cross-checked against company facts.
- A fast grower's newest balance sheet ÷10 over consecutive filings (NVDA: its genuine history sits 10^0.7 below);
  income statements with every sign reversed (a genuine loss reverses a whole statement: C and BRK 2009; held through
  negative revenue only at filers that report a revenue line, which C does not); historical
  as-of statements the relations cannot reach (GE's first-quarter 2017 income statement, TSLA's 2015 cash flows); and
  lines outside any relation (minority-interest and loan-loss lines, and non-operating lines at a filer that learns
  no pre-tax sum; where one is learned, the limits below). D-036 limits.
- Cover share counts at a filer whose genuine counts already sit 10^6 off (MCD tags its shares in millions).
- A share line other than the six counted share counts (shares authorized, the incremental shares of share-based
  pay) relabelled to `pure`, or copied there x10 (round 78: AAPL's authorized shares served as 504 billion `pure`):
  18 genuine facts with "Shares" in their names are filed in `pure` (share-based-pay terms and prices, and one count
  of shares issued in an acquisition), so the unit
  alone does not mark a slip on those lines. The six counted share counts are held in any unit but ``shares``
  (round 77: all 64,478 of their 10-K and 10-Q facts of 123 filers are in ``shares``).
- A non-headline line given the other period type where it is not learned as only one (round 79): a line fewer
  than 30 of the 123 filers report in 300 facts, or one genuinely reported both ways (73 of the 487 lines that reach
  that bar; 34 of them carry the other type in only 1 or 2 facts), is judged only against facts of the type it was given.
- A tax rate no filed amount anchors, and other rate lines in `pure` (rounds 80 and 81). An effective rate whose
  filing tags no income tax or no pre-tax income for its period (671 of 9,242 genuine effective rates of 123
  filers, at 37 filers; ORCL 147, MCD 108) has nothing to be read against, and no bare bound is safe on it: 236 of
  9,588 genuine effective rates exceed 1 in magnitude. A statutory rate with no tax-at-the-statutory-rate amount is
  held only outside 0.1 to 1. Reconciliation percents, lease discount rates and option-model inputs keyed a power of
  ten off are served: no relation ties them, and genuine facts of most already exceed 1 (a lease discount rate
  reaches 32,000). A tax rate only sign-reversed falls in the sign limit above (genuine negative statutory rates at
  2 filers, effective rates at many), and a rate under another unit (13 genuine statutory facts in `Rate`) in the
  odd-unit class.
- A filings list's acceptance time moved within the two-day window or given a false offset (round 78: an AAPL
  10-Q's accepted 14 hours off): a time inside the genuine window contradicts no other field of the row. A filing of
  another form accepted up to 7 days after its filing date, or an SEC-issued form or ARS accepted later (round 82):
  genuine filer-made forms run up to 5 days, and SEC forms up to 207 (EFFECT 8, NO ACT 112, CERTNAS 207), ARS 43.
- A filing relabelled as another form whose primary document is an exhibit or names no form, with a description
  naming none either (EX-FILING FEES, ex107, forms-1a.htm), or relabelled within its family (424B2 as FWP, S-1 as
  S-1/A), round 82: 185 of 814 seeds at 122 lists; nothing else in the row names the form.
- A filer's own income-statement sum that closes under 0.8 of its last 12 filings' periods, or a line of its sum
  renamed in the newest filing (interest expense under any of its names excepted): no sum is learned for it, or none
  applies to that filing, and its operating lines are anchored only by the coded identities, their own history and
  the operating-income bound (round 67: 36 of 123 filers learn no operating sum, 66 no pre-tax sum; DIS, whose operating income is its segments' total, is one: its sign reversed is served).
- A learned sum that closes 0.8 of its periods only with the judged filing's own (round 68): F's pre-tax sum, its
  interest line renamed in its 2026 10-K, closes 12 of 15 periods with its newest 10-Q and 8 of 11 without it, so a
  seed there unlearns it, and F's interest expense x10 and its non-operating and equity income sign-reversed in that
  10-Q are served. The 0.8 has no margin; a lower share would learn sums a genuine filer's charges break.
- A line moved within a learned sum's tolerance, or a sum that closes the judged period only loosely (round 68).
  Seeding each line of the learned sums in the newest filing of the 45 filers, x10 and sign-reversed, 13 of 160 are
  served: small lines whose move stays under 1% of the relation (MSFT's non-operating income x10 and reversed, KO's
  other operating costs reversed, VZ's equity income reversed, ADBE's non-operating income reversed), PG's other
  non-operating and interest income (its newest 10-Q reports no other line of its pre-tax sum, so the sum does not
  apply), F's two above, and WMT's non-operating income x10 (flagged a scale outlier) and reversed: WMT's newest
  quarter closes its pre-tax sum within 0.48%, inside the 0.5% a sum is learned at, and a repair by a power of ten
  or a sign must close a relation exactly, as a looser repair holds genuine facts. Of the 246 newest-filing periods
  of 123 filers the learned sums apply to, 228 close within 0.05%, 13 within 0.5% only (9 filers, WMT and BA among
  them) and 5 not at all.
- The cover page's public float (`dei:EntityPublicFloat`) x10 (round 68: served at 6 of 6 filers, AAPL's $36.47T):
  it is in no relation, and of 1,463 steps between consecutive genuine 10-K and 10-K/A floats of 113 filers (the
  first float of each filing, in filing order, over the 123 fetched files) 29 already move by a factor of 10 or more
  (CIK 93389 by 10^6.1 and back; CIK 1921865's amendments from $119.2M to $10.20, then $96M, 10^7.1); counting 10-Ks
  alone, 27 of 1,398 steps of 112 filers do, at most 10^6.1. A step rule holds genuine floats.
- A zero EPS whose filing's net income and income to common for the period are also removed, or set to 0 (rounds 65
  and 66; the zeroed income lines are themselves held): no income
  remains to judge it by, and the filing's other income lines are no anchor, as genuine zero EPS of 123 filers sit
  beside profit including noncontrolling interests of $0.30 a share, pre-tax income of $0.56 and comprehensive
  income of $2.66 (8 of 419 genuine zero EPS have no net income or income to common beside them at all).
- A filing with under 0.35 of its current column (50 or more currency facts) set to 0 (round 65): genuine filings
  reach 0.289 (a blank-check company's 83 facts), so a bound nearer would hold genuine filings; zeros on lines in no
  relation are served (zeros on headline and NEVER_ZERO lines are held one by one).
- Net income and its EPS slipped a decimal together at a filer whose filing tags no identity closing on net income
  (round 61: COST's newest 10-Q tags no pre-tax income line under its standard name; net income and both EPS x10
  served, 1 of 43 filers, the other 42 hold it): EPS x shares still matches net income, and nothing else anchors
  it. Net income over its filing's operating income is unbounded in genuine data (53x at T in Q4 2017, 18x at INTC
  in 2023: 94 instances of 3x or more at 20 of 123 filers), and net income a decimal above both its own comparative
  and its history with operating income flat occurs in 6 of 3,636 genuine filings (gains, tax benefits).
- One line's sign reversed in the newest filing where no identity of the filing ties it and the line is not
  learned as never negative (round 79: a line is, when at least 30 of the 123 filers report it in at least 300 10-K
  and 10-Q facts and none is negative; 209 lines, sec_line_traits), so a line fewer filers report, or one genuinely
  negative somewhere: diluted and basic EPS, treasury stock (held or bought), income taxes paid and buyback payments.
  Learned on the 45 filers alone, the never-negative and period-type lines hold 18 of the 26,912 facts of the 78
  other filers' newest filings (at 9 small filers, 3 of them already held), the price of a list learned from
  genuine data rather than from the filing's own calculations. Each of the four named is genuinely negative at some filers
  (EPS of a loss: 681 of 11,686 diluted EPS facts; GE books treasury stock and its purchases negative, 10 of 3,298
  and 52 of 1,995; tax refunds, 109 of 2,796 net taxes paid; 14 of 5,759 buybacks), so no sign rule is safe, and one
  period reported with opposite signs by two filings is genuine too (EPS 11 of 4,440 periods; treasury stock 6 of
  472 and 20 of 719; net taxes paid 9 of 1,098; buybacks 5 of 2,251: GE's 2014 change of convention flips every
  comparative, exactly like the seed). An EPS sign check against net income would hold 28 of 3,600 genuine filings
  (preferred dividends and minority interest turn the sign). The same holds for a flip of a line in a table that
  does not close as tagged, or that moves a closing identity by less than its 1% tolerance: `Revenues` (asset
  managers report it negative), cost of revenue with no gross-profit line, MMM's cash flows, bank and GOOGL equity
  components, BRK's minority interest (0.6% of equity), small OCI, AOCI and NCI lines, current-tax parts, SG&A parts
  and foreign-exchange effects on cash (STATUS, rounds 15–25). The calculation linkbase is the complete fix.
- A company's very first filing mis-scaled whole (no earlier filing to compare with, and the size bounds are set by
  its own assets), and a whole history rescaled together with its per-share figures by a factor that leaves total
  assets under 50 trillion dollars and revenue under 10 trillion (11q): AAPL's, KO's and MSFT's ×10, and any
  company's ÷10 or ÷1000, keep EPS, shares and net income consistent, and nothing in the source states a size
  (JPM's ×10 crosses the assets bound);
- A filing spliced from another registrant, or the company's own filing of two or more years earlier re-dated under
  the newest accession, with fewer than 50 comparatives keyed exactly as an earlier filing reported them, or with
  fewer than 0.9 of them disagreeing: 11q's bound sits above GE's genuine 0.71 after a spin-off. Round 48 found
  this at large, mature filers, not only young ones: a filing of 3 or 4 years earlier re-dated served at VZ (0.89
  disagreeing), T (0.894), GAP (0.84), COST (32 comparatives) and KO, whose 52/53-week calendar moves re-dated
  comparatives a few days off the exact keys (1 compared); stable lines agree within the 1% or million-dollar
  tolerance. A year-earlier filing is held by 11p's year-back share;
- The cover page's share count alone at 0 (genuine at 86 of 5,909 cover counts, 11i);
- A split keyed into the current column and the filing's comparatives together (a genuine split's form; the
  split-ratio tag is reported by few filers), and one under 10^0.75 (×5 or less) in the current column alone (11r);
  and a ticker map of 8,000 to 10,442 rows served as complete (the recorded map has 10,443; under 8,000 is refused as
  cut off, and the map carries no count of its own).
- A footnote flow relabelled to another period (a lease cost, a goodwill movement, other comprehensive income): 63
  genuine footnote concept-filings already pair no comparative of their length (D-036 11h judges headline flows
  only). Headline lines relabelled to another length, dated a few days off or moved onto an earlier period are held
  where the filing keeps a trace of the move (D-036 11h, 11k, 11m, 11o); a headline cell moved onto a period the
  filing itself reports duplicates its own comparative there and is refused. 11h holds a relabelled cell only when
  its new length has no comparative and a length with comparatives lacks its current figure: a quarter's cell
  replaced by the year-to-date figure, with the genuine quarter and year-to-date cells removed, leaves neither and
  is the non-decimal slip above (round 44: AMZN's operating cash flow, warned as an outlier at 3.2x its
  comparative).
- A headline cell copied beside the genuine one under another length (rounds 82 and 83). The check judges a
  revenue, cost, profit, net income or EPS cell, or a cash-flow total, lying inside a longer current cell of its line
  that has a comparative of its own, where the inner cell has no comparative of its length a year earlier: it is held
  at twice that longer cell or more. Served beside the genuine cell: a copy under a longer period (a quarter's figure
  x10 as the year); one under twice the longer cell (a x1.5 copy); a copy of a non-headline line (pre-tax income,
  income tax, a segment); a copy whose length the filing also reports a year earlier; an investing or financing
  total copied under a period that does not end on the current end (those change sign within a year: NVDA's
  financing cash flow of its first half of 2016 is twice its year's); and a copy beside a longer cell with no
  comparative. Of 208 genuine inner-beside-longer pairs of 123 filers, 4 are twice the longer (2 filers, older
  filings), so the bound cannot be tighter.
- A filing dated forward with a transition report (10-KT or 10-QT) filed between it and the last 10-K: a change of
  fiscal year genuinely leaves the old year end behind (D-036 11p).
- Columns exchanged for a few lines only (fewer than 10 of a kind, or under three-quarters of them): one line's current
  and comparative exchanged is a line slipped within its bounds (D-036 11p measures a current and a comparative
  column exchanged whole; comparative columns exchanged with each other are judged by what earlier filings gave for
  each period, D-036 round 70, and with under 10 lines of a kind, or under half of them, are served). A filing moved
  forward more than 450 days past the previous 10-K's year end is not judged by the year-end touch of 11p (a move of
  about a year, which touches a year end again, is judged by the year-back share of 11p); for a newest filing,
  whose lag is kept, the filing date then lies after retrieval, and facts filed more than 8 days after today are
  left out (point_in_time) without superseding the figures before them, which keep their own freshness (round 60:
  COST's newest 10-Q dated 2027-01-20 left the 10-K served fresh; a filing dated ahead is not yet a filing); one re-dated up to 8 days ahead is admitted, as an evening acceptance is, and dates the
  response today (round 53: AAPL's newest filing re-dated to the clock plus 8 days was served fresh). The company
  facts carry no acceptance time to tell the two apart; the filings list does, and holds a row accepted after
  retrieval. A filing re-dated with fewer than 20 current cells that have a year-earlier value, or with its
  values also changed so that under half equal last year's, is not judged.
- A current headline cell moved, as filed or slipped by less than 2x, onto an earlier period that the filing's other
  lines report (round 42: a quarter's figures served as the quarter before's): genuine restated cells of lines
  missing from their current column differ from the earlier filing by up to 1.69x (HAS's revenue, NKE's operating
  cash flow 1.16x), and a quarter's figures usually differ from the quarter before's by less. The line's current
  cell is missing from the response, which shows the column without it.
- A comparative cell (not the current period) of a line that is no money headline, relabelled alone into another
  currency: 28 genuine concept-filing pairs carry a period only in another currency beside reporting-currency
  periods (debt face amounts, 3M's asbestos liability), so for such lines only a current-period cell with no
  reporting-currency figure for its period is judged (D-036 11d); a money headline in another unit is held at any
  period, beside its reporting-currency figure or not, long-term debt beside its total excepted (round 56). A comparative is a prior period's figure as this
  filing restates it; the prior filing's own figure is served beside it.
- Foreign issuers' 20-F and 40-F filings (IFRS or US-GAAP) are not served (D-040): their facts are left out and a
  filer with nothing else is refused as not found, naming the forms. Their concepts, annual cadence and filing
  windows have not been calibrated.
- A line moved out of its filing, mis-keyed, into an amendment filed on a later day: it escapes its original's
  relations, and genuine amendments restate and add lines (11 of the 12 accessions with under 30 facts in 45 filers
  are amendments). A mis-keyed copy in an amendment beside the original's own figure is held when slipped by a
  power of ten (round 39: AAPL's revenue x10 in a 10-K/A 30 days after the 10-K) or when the amendment is 0.6 or
  more of 50 or more dollar facts off the original (11s); an amendment with fewer such facts, or keyed off by a
  non-decimal factor on fewer than 0.6 of them, is served. A held amendment can leave a response staler than the
  original alone (round 49: an all-zero 10-K/A at AAPL), as its filing still dates the company's reports.
- A copy of a stale filer's last 10-Q filed under a new accession within the filing window (round 49: XOM's first
  quarter copied and filed 190 days after its period end served fresh): the copy is a genuine-looking original,
  and 7 of 6,478 genuine originals share a form and period with another. The class of a filing date moved later
  within the window.
- A footnote line relabelled into a nonsense unit (a 70-character string, 'shares/USD') is served under that unit;
  11t judges the headline lines; basic and diluted EPS (round 76) and the six counted share counts (round 77) in
  any unit but their own are held, other share lines only as below.
  Compact ISO dates (20261019) are read as the same date.
- The ticker map's CIK for a ticker mistyped to a CIK no other row carries, or two rows exchanging CIKs: the map has
  no anchor inside it (a CIK under two registrant names is left out, D-033). The facts fetch checks the CIK it was
  asked for, not the ticker's name; checking the facts' entity name against the map's title belongs to the resolver
  that turns tickers into CIKs (P2).
- A line keyed a power of ten across its whole history can refuse the company (round 53: AAPL's revenue x10 in every
  filing is refused with "every record was quarantined" rather than served without revenue): the history-wide checks
  of D-036 11u hold the line, and with it every figure whose relation it breaks. A refusal is the safe side; it
  over-holds a company's genuine figures until the line is corrected at the source.
- Sibling tags a power of ten apart by chance (D-036 11z): a line reported under two tags of one family whose
  figures for the same period differ by 10, 100 or 1000 within 12% without being a slip is held; measured twice in
  the 122 genuine filers (AT&T's 2012 Cash of 482M beside cash and equivalents of 4,868M; XCF's 2025 cost of goods of
  2.74M beside cost of revenue of 24.59M). A slip off a power of ten's bounds, or a seed whose sibling figures were
  all moved with it, is judged by the other checks only.
- A lone figure under a tag the filer never used before (D-036 11z) is judged against the line's latest earlier
  period of the same length and sign, at most 400 days back: one that grew or fell more than 3.16 times in a year is
  held (SHF's 2024 equity with minority interest, 2.5M under a tag used once), one moved less is served, and one
  with no such earlier period (a first filing, a line first reported, a line whose sign changed: BA's operating cash
  flow x10 under the continuing-operations tag, after -266M a year before, is served) is not judged. Comparing
  across a change of sign held Petco's genuine 2025 pre-tax income of 15M after a loss of 109M, so it is not done.
  Long-term debt tags are not judged as siblings at all. A newest filing's line keyed x10 under its own tag, with
  its comparatives removed so that no other figure reports its period, is left to the other checks: of the round-54
  seed script's 160 such seeds at 43 filers they hold 151 and serve 9 (PG, SBUX, COST and DIS revenue, PG's 232.8B
  for a 23.3B quarter, as before round 54; UNH, HAS, AT&T, CSCO and MMM operating cash flow; CSCO's is held since
  round 83, the cash-flow identity reading its exchange-rate tag, so 8 are served). Judging such lone figures against their
  history fires on 107 genuine facts at 17 of 122 filers (round 54).
- Labels served as reported: a fact's fiscal year and fiscal period, and its XBRL frame (the calendar period EDGAR
  assigns), are labels, not checked against its dates (KO's newest filing relabelled fiscal 2016 is served with its
  true dates, which point-in-time use keys on; round 53: AAPL's fiscal 2025 revenue carrying the frame CY2026 is
  served; genuine frames are loose, 27,742 of 543,521 inconsistent with their dates by a simple rule). Amendments are not bounded by the filing window (genuine 10-Q/A and 10-K/A lags reach 131 and 121 days, on 22
  amendments), and since round 36 an amendment's figures never make a response newer; a held amendment's current
  column, like any held column, still marks the figures before it as superseded (stale a week later).
- The filings list carries no freshness: it is an index of what was filed, and the facts it points to carry their
  own freshness; a list missing its newest months is not labelled stale.
- A filings-list row rewritten whole as another filing (form, report date, primary-document description and items
  together, with dates that fit the new form), and rows removed: the list carries no count or checksum, and a
  consistent row is a filing as far as the list can tell. The documents it links to name the true form. An
  accession's first ten digits are whoever submitted the filing: a filing agent's CIK on 24,289 of 29,011 genuine
  rows, the filer's own on 4,722, so a row whose prefix is replaced by another well-formed CIK is served (round 55).
- An amendment described with no marker: since round 57 the description is read only on 10-Qs and 10-Ks, and only
  where it names another periodic form, an 8-K, "/A" on an original, or an amendment's bare original ("10-K",
  "FORM 10-Q"); a 10-Q or 10-K relabelled as its amendment with a description naming no form ("QUARTERLY REPORT",
  or none: 244 genuine 10-Qs and 10-Ks carry none, 261 with their amendments) is served as one, as is any other form relabelled as its own
  amendment or original (the D-039 line on round 57's amendment markers).
- The complete fix, each filing's calculation linkbase checked against its parent sums, belongs to the phase that
  puts fundamentals into reports.

*CFTC Commitments of Traders.*
- Every week, or the newest week alone, swapped coherently (long and short exchanged in every category with their
  shares, and printed changes recomputed or removed: round 61 served it fresh at 6 of 6 cassettes),
  a week scaled coherently by a factor the open-interest bounds accept (×1.15, ×2: flagged as a large move), or
  positions and open interest scaled together across the whole window: every in-source relation (shares of open
  interest, printed changes, open-interest moves) still holds, so the source carries no anchor. That is so in a
  financial futures (TFF) report, which has no crop-year columns, and in a legacy or disaggregated report only when
  the old and other crop years are rewritten to match: they restate every position (2,880 of 2,880 position pairs and
  240 of 240 open interests of the 360 recorded rows add up exactly, the disaggregated report's positions named
  without ``_all``, whose crop years are ``_1`` and ``_2``, included), and a week rewritten in its all-years columns
  alone is held since round 73, or in the disaggregated report's irregularly named columns since round 74, or under
  the other spellings `FIELDS` accepts since round 76 (the round-61 swap at 4 of the 6 cassettes; the 2 TFF cassettes
  still serve it). The same holds for two categories exchanged coherently (round 57: managed money and other
  reportables exchanged in every column of all 60 weeks of the crude cassette were served, 172,680 long for 171,973;
  round 76: in the newest week alone, printed changes recomputed and crop years exchanged too, served at 6 of 6
  cassettes, legacy noncommercial long 1,421,756 for 224,804), a column mapping slip with no relation in the source
  to break. With the printed changes left as they were, the newest week so exchanged is held (`printed_changes`); no
  check bounds a category's week-on-week move, as only open-interest moves are bounded.
- A combined report relabelled futures only with every row's id rewritten to the futures-only kind too (round 62):
  the id is then exactly what a futures-only row's would be, and the positions and open interest carry no mark of
  the options they include.
- A row with no `id` has no id to check its report date by (a dataset without `change_in_*` columns is refused
  since round 76: every recorded position prints its change); a date moved together with its id is a coherent rewrite (above).
- A market's name changed coherently on every row with its code, commodity code and commodity name kept. Rows of
  another commodity are rejected (a market code begins with its commodity code on every recorded row), and several
  names for one code are reported; a name alone is the label the source gives a code, with nothing to check it by.
- A COT week carried forward from an earlier week with over a quarter of its figures moved by more than 2 contracts
  and 0.1% (round 68): genuine weeks repeat up to 3 of 8 of an earlier week's figures that closely (legacy), so a
  tighter share or a wider tolerance would hold genuine weeks. That share is measured on 60 weeks of the six recorded
  series (three large markets); over the 156 weeks asked for by default, or in a thin market, a genuine week nearer
  an earlier one would be held with it (held, never served; round 69).

- Filers outside the 45 calibrated: the checks are calibrated on 45 large 10-K and 10-Q filers (D-036). On 78
  others fetched on 2026-12-29 (40 reporting zero tax-benefit tables, 38 drawn at random; round 43), none raises an
  untyped error (two divisions by zero, at 10 of them, are fixed and an arithmetic error in the checks is now a typed
  refusal); 63 are served fresh, the rest refused as stale (filers that stopped filing) or foreign (D-040), and 21
  have genuine facts of their newest filing held (248 at 21 since round 70, where Trio-Tech's newest 10-Q dates its
  year-end balances 2025-12-31, 59 facts; 189 at 20 since round 67, 193 at 21 before; Z Squared 76, Zura
  Bio 53, STRATEGY 16, its operating income among them), and 294 share and per-share facts of older filings at 8 of them are held by 11r (19 filings
  whose share counts moved 10^0.75 or more against their own comparatives). Held facts are withheld, never served
  wrong; calibrating small filers belongs with the universe the resolver serves (P2).
- One line keyed by a power of ten across its whole history where 11u has no anchor: revenue at a filer whose
  median turnover is under about 1 and whose income statement tags no operating income or does not close as
  tagged (6 to 8 of 43 served filers by which revenue tags are scaled; with every tag GE, BRK, LLY, PFE, CVX, MRK,
  GM and DIS), cash at a filer reporting it with restricted cash on fewer than 4
  dates (3 of 43). Revenue against its own costs gives no bound: of 123 genuine filers the largest cost line's
  median ratio to revenue runs from 0.07 to above 1, and turnover medians from 0.04 to 3.8, so a decade's move
  of a whole history lands inside the genuine range of both.
- Total assets and liabilities and equity keyed by a power of ten together across their whole history at a filer
  whose balance-sheet lines (from the lists tried, 11w) close neither total as filed and that tags no total
  liabilities: served in the newest filing at 4 of 43 (WMT, NKE, T, DIS; at most 0.11 of their dates close as filed),
  held at the other 39. The lines a filer tags vary beyond the lists, and widening the search raises the chance of
  a rescaled set closing by coincidence, which the 0.28 genuine maximum leaves little room for.
- The filings list's accession column shifted a row: refused at 121 of 122 lists (round 84 measured), as rows
  then name a neighbour's accession of another year than their acceptance ("16 filing(s) accepted in another year"
  at AAPL); served at the one list whose filings all fall in one year (a new filer's), and so inside any one year,
  as 176,157 of the 177,351 rows of the 137 genuine lists that have a row after them carry its accession year and no
  other column carries the accession. The company facts carry each filing's own accession and are not
  cross-checked against the list (D-039's filing-date line). (The "28,006 of 28,010" stated before round 84 could
  not be reproduced.)
- Filings-list rows exchanging documents the rows do not bind (round 84). Two 8-Ks exchanging documents are held
  at 60 of 69 lists where both documents are dated more than 3 days from their own rows, at 1 of 7 where they are
  dated within days, and at none of 33 where one is named without a date (d167159d8k.htm, tm2627668d1_8k.htm): a
  one-sided rule (a page dated on another row's date, far from its own) would hold 151 genuine rows, and 40 genuine
  8-Ks reuse an older page name (MSTR's mstr-20250331.htm on 8 weekly 8-Ks). An 8-K's document copied from another
  8-K is served at 109 of 109 lists, two 8-Ks exchanging accession numbers at 119 of 122 (as the accession column
  within one year, above), and two 10-Qs exchanging documents that are not inline pages at 5 of 122
  (bsin20260930_10q.htm; 19 of 568 such genuine 10-Qs are not named for their report date). Across forms an 8-K
  exchanging documents with a Form 4, a Schedule 13G, a 10-Q or a 10-K is held at every list (119, 110, 121, 120);
  with an S-8 at 98 of 104 (the 6 served carry S-8 documents named for neither form, a2022aspirationalincentive.htm,
  acs808052016.htm, or dated pages the rules do not bind, evbn-20190520xs8.htm), and with a DEF 14A at 111 of 116
  (5 served, COST's two rows filed a day apart among them). Round 85 seeded the newest rows of every two forms of 5
  (8-K, 10-Q, 10-K, 4, DEF 14A) against 70 others on the 119 lists under 2,000 rows: 1,546 of 15,162 seeds are
  served (4,218 on round 84's code), at 152 of 325 pairs. 434 of 758 are within one family, whose documents the
  rules do not tell apart: a Form 4 and a 3, 5 or 4/A (the rendering's file named edgardoc.xml or primary_doc.xml,
  no form), an 8-K and its 8-K/A, a DEF 14A and a DEFA14A or PRE 14A. 1,112 of 14,404 are across families, where a
  document is named for no form (cala2.htm, tv0454-boeingcothe.htm, BAPRA110124.pdf), for a form too short to read
  safely (d23314dars.pdf, a202512dec31formsd.htm: 2- and 3-letter names occur inside genuine names of every form),
  for a 13G only inside a word (cal13gdec23.txt, SEC13G_Filing.htm), or an inline page dated on the other row's
  report date (an SD's cal-20260520xsd.htm under a DEF 14A whose meeting is that day); and a 424B3 with an 8-K's
  document (26 of 57), as genuine 424B3s carry one. Over every pair of the 25 commonest forms (23,243 seeds), 3,663 are served
  (9,567 on round 84's code), most among forms that carry no figures and documents named for no form: a comment
  letter and an upload (filename1.htm, filename1.pdf), an annual report's PDF, a 13G and its amendment.
- Filings-list calibration beyond the 137 lists (round 85): on 161 more genuine lists fetched then, of filers of
  every kind, 253 genuine rows at 45 lists are held (157 of them 6-Ks, whose report dates at foreign filers fall
  outside the bounds measured on the 137; 17 Form 3s, 9 S-8 POS, 7 10-Qs, 6 8-Ks, 6 Form 4s). They are held, not
  served wrong, and the rest of each list is served; none of the 45 baseline filers is among them. The bounds stay
  as measured on the calibration lists until a wider calibration set is fixed (P2).
- The filings list's date columns shifted a row within one accession year (round 62): a list whose filings all fall
  in one year (1 of 122 genuine lists, a new filer's 35 filings) or a shift of rows inside one year shows nothing,
  as every other date relation (order, acceptance before filing, report before filing) moves with the rows.
- A newest 10-Q or 10-K removed whole from company facts (round 72): BRK, META, F and NKE report no cover fact in
  their newest 10-Q, so with its us-gaap facts gone nothing in the response shows the filing existed, and the older
  figures are fresh until their usual cadence runs out (stale 10 to 23 days after the missing filing's date, at 4 of
  45 filers). Company facts alone cannot tell a missing filing from one not yet made; a filing with any fact left is
  caught.
- A filings-list report date moved within its form's genuine range (round 57): an 8-K's event moved back up to 450
  days (genuine 8-Ks report up to 371 days back; the reviewer's 8-K moved back 60 or 365 days is served on 120 of
  121 lists), a Form 4's by any amount (genuine lags reach 6,210 days), a proxy statement's meeting moved up to 120
  days ahead, or a form with no bound (D-036 round 57) moved back; a 10-Q's or 10-K's moved between the periods of
  the filings around it (the newest 10-K moved back 120 days is served on 6 of 120 lists; the whole report-date
  column shifted one row is served at 26 of 122 lists, round 71, each moved date in filing order and in range; the
  two newest 10-Qs exchanging report dates at 23 of 122, round 72: a document named for its ticker and report date
  is checked, 1,967 of 1,967 genuine, but looser date-bearing names disagree with 25 of 766 genuine report dates,
  mmm-20200428x10q.htm for a quarter ending 2020-03-31). Report dates are as
  loose as the genuine ones they are measured against; the filings list's dates are an index, and the figures
  served come from company facts, whose period dates are judged there.
- An 8-K relabelled as another form that lists items, 8-K12B or ABS-15G (round 71): the 7 such genuine rows of 122
  filers' lists carry items, XBRL and documents named for an 8-K as 8-Ks do, so nothing in the row tells them apart.
  Items under any other form, and a proxy statement's description or a document named for one (def14a, def_14a,
  proxy2026: 921 genuine rows, all of the 14A family, the last two read since round 84) under a form outside the 14A
  family or a 6-K (a foreign issuer's circular, CAE's cae_proxy-2018.htm), are held since round 71 (D-036); since
  round 85 names such as pre14a, defa14a and defm14a are read by the document-family rule, each under its own
  proxy forms. A proxy document named otherwise (INTC's and CRDF's before round 84 were
  served under an 8-K) is read only as the dates of its inline page.
- An XBRL filing that is no 10-Q or 10-K relabelled as its own amendment or original (round 54: AAPL's 8-K as an
  8-K/A, an 8-K/A as an 8-K), a filing relabelled with its core type rewritten to match, and a 10-Q relabelled 10-K
  (or back) whose description names no form: genuine rows of 122 filers break every marker rule on those forms (46
  8-K/As described "8-K", an 8-K described "8-K/A ITEM 5.02", 4/As described "FORM 4", "/A" inside
  "MERGER/ACQUISITION"), and 244 genuine 10-Qs and 10-Ks (261 with their amendments) carry no description, so on a
  10-Q or 10-K the description is read only where it names another form or "/A" (D-036 round 57), and on other forms
  only for the names of round 82 (none of them an amendment's). Since round 59 a row without XBRL
  carries its form in its core type (a Form 4 relabelled 4/A keeps "4"), and is held; an XBRL filing's core type is
  "XBRL" and says nothing of its form.
- A 10-Q relabelled 10-QT, or a 10-K relabelled 10-KT, with its dates and description kept (round 59: served at 121
  of 121 lists): a transition report carries XBRL as a 10-Q does and reports on a period as one does, and its
  description may name its base form; 3 genuine transition reports of 122 filers give nothing to tell the two apart
  by. A relabelled 10-QT or 10-KT is bound as a periodic report (its report date moved back three years is held).
- A filings list with no 10-Q or 10-K on its recent page (a foreign filer's 6-Ks and 20-Fs: Tuya, 1 of 122) with its
  document column shifted: no other form's document carries a rule its own row can be checked by (8-K documents
  dated otherwise than their event, 42 of 4,111 ticker-dated genuine ones), so the shift is served (round 58).
- Net income's sign flipped in the newest filing where the filer tags no income-to-common line: the EPS check
  skips a period whose EPS and income disagree in sign, as 64 of 20,944 genuine periods do (mostly with preferred
  dividends), so COST's newest quarter was served at -2,514M beside EPS +5.66 (round 51; the flip is caught at 40
  of 41 filers).
- A newest 10-K at a genuine change of fiscal year is held as off its year end (11v) until a later 10-K ends on
  the new year end; 3 of 1,445 genuine 10-Ks end so, none of them a newest filing.
- A whole company's currency relabelled consistently (every USD unit, per-share and cover-page units included, as
  EUR): served under the new currency (each company is judged in its most common currency, 11y, so the relabel
  changes nothing the checks see). The file carries no other anchor for its currency, and genuine 10-K and
  10-Q filers report wholly in another one: Imperial Oil (fetched 2026-12-30) reports 15,540 facts in CAD, its EPS
  in CAD per share and its cover-page public float in CAD, and is served fresh, so a filer outside USD cannot be
  held. The currency is served as each fact's unit; which currency a company should report in belongs with the
  resolver's company record (P2).
- Bounds stated as amounts (a headline over 10 or 50 trillion, the 10 million of assets below which they say
  little of a line's size, MIN_ASSETS_FOR_BOUND; the 1 million of EXACT_DECIMAL_MIN) are read in the company's reporting currency; they were measured on USD filers and
  the two CAD filers (Imperial Oil, Enbridge), whose currency is near the dollar. A 10-K filer reporting in a
  currency of much smaller unit (yen, won) is not in the measured files and may meet them sooner; foreign issuers
  file 20-F and 40-F, not served (D-040).

*Treasury yield curve.*
- A whole file keyed in another unit (÷10, ×2): no anchor in the file, and the host could not be reached to fetch the
  previous year or calibrate further. The bills ×10 at low rates sit inside the 1.0-point band.
- Tenor values or headers swapped between tenors whose yields lie close together: of the 2,613 adjacent tenor pairs on
  the 201 recorded days, 18.1% are within 0.01 of each other and 27.6% within 0.02, and some are equal. Headers are
  judged by name (rounds 65 and 66): a name repeated, a name no Treasury file carries, or tenor columns out of the
  files' maturity order (two headers exchanged) is refused, and padding around a name is read through. What remains
  is a column's values moved under a neighbour's name with no header left wrong (the neighbour's own column removed
  with its values, every name known and in order): the 7Y's values as the 5Y, a close tenor, as above; the removed
  tenor is missing on every day, as a tenor not yet published is in an older year's file. One tenor frozen for days, or a copy with one
  tenor nudged: a genuine quiet day (2026-02-03) moved only two tenors, by 0.01.
- A whole-curve shift under 1.5 points held over several days is flagged as a large move, not held (the largest
  recorded daily move of any tenor is 0.16 point, but policy moves of 0.5 happen in a day). So is one tenor shifted
  by under 1.5 points from some day on (round 47: the 10Y +1.2 on the newest 3 days, served 6.32 for 5.12, flagged
  as a large move; +0.3 is not flagged): its spread to the others moves by the shift, within the `curve_twist`
  bound. A run of up to 3 days of one tenor 0.3 or more off both the day before and the day after, in one
  direction, is held as a bad print (round 86; before it, a 0.5 print mid-year was served at 136 of 1,372 seeds;
  round 87: the offset is compared in hundredths, as 4.58 - 4.28 is 0.2999... in floating point and a print exactly
  0.30 off both sides was served, the 5Y of 07/16 as 4.58 for 4.28);
  a shift from some day on to the file's end has no day after it, so it stays the large-move flag above. A print
  under 0.3, or one lasting more than 3 days, is served unless the z-score of daily changes flags it (genuine
  runs of 1 to 3 days sit at most 0.09 off both sides on the 2026 file, the one year measured).
- Two tenors exchanged, or the curve mirrored, from some day on where the spread they make moves by 1.5 points or
  less (two tenors under 0.75 point apart; round 46: 2Y and 30Y at 0.63 apart). A larger spread move holds every
  day from the twist on (`curve_twist`, round 46; the largest recorded one-day spread move is 0.22 point, 4M
  against 30Y), the same bound as one tenor's move. Exchanged over the whole window, the file has no day before the
  exchange to judge by, and the recorded curve never inverts 2Y against 30Y on which a shape rule could rest.
- The newest days relabelled a business day or more later (round 42: a stale curve served fresh): every day keeps
  its own curve, so nothing in the file contradicts the dates; a day relabelled into the future, or before 15:30 New
  York time on its day, is refused, and the business day left empty is reported by the calendar-gap warning. A
  missing day is not refused alone, as Treasury skips holidays and unscheduled closures.
- A row moved along where nothing around it is clean, or where the move is too short to judge (rounds 74 and 75):
  every row of the file moved alike has no clean day to judge by (the 2Y onward one cell along: 7 tenors wrong a
  day, served fresh), and the check needs a run of at least 3 moved tenors (2 after a blank), at least twice as close
  to their neighbours' yields on a day within five as to their own and 0.03 off their own, so one tenor given its
  neighbour's value (a cell repeated at the 30Y) is the close-tenor case above. A run of days longer than five moved
  alike one or two cells, where the run's own ends judge poorly: of 21,276 seeded days on the 201 days of 2026 (blank
  and repeated fillers), 922 are served, every one one or two blanks at the 20Y in runs of 10 or 40 days (219 one
  blank, 703 two; like a tenor starting or stopping, with only the 30Y moved after them). A row moved with any other
  filler (round 76) is judged against the days within three: of 3,780 and 6,300 days seeded in runs of 6 and 10
  days moved alike (five fillers, one and two cells), 601 and 2,099 are served, as the run's days agree with each
  other; runs of one day are all held, of runs of two and three days 59 of 3,150 are served (one cell moved, from
  the 7Y on), and about two clean days beside a moved run are held with it (about five beside a run of 6 or 10).
  Since round 84 a run reads as moved only if it does so with and without its cell farthest off its own tenor, as
  a moved row moves every cell: one bad print on the newest day (the 2Y x2) made the days beside it read as moved
  against it, so they were held whole and the file refused as stale; 648 and 1,643 were the served counts before it.
  Round 84 stated that of 798 single-cell seeds none then marked a day moved; round 85 found a 20Y print 0.6 low on
  03/17 held 03/17 to 03/20 whole, the curve's genuine rise by about one tenor's gap reading as a move without the
  20Y. Round 85 read a lone print the price rule holds as the mean of the days beside it when judging moved rows;
  its claim that each of 1,764 single-cell seeds then held only its own point held on that every-10th-day sample
  alone (round 86: the 20Y of 09/25 0.6 high held 09/22; two cells of one day, or one tenor on two days, held up to
  five genuine days whole; two tenors of the newest day x2, x0.1 or x10 refused the file). Since round 86 a day
  carrying a cell the price rule holds (a bad print, an unconfirmed or shifted move, or a run of up to 3 days 0.3
  off both sides) is judged for moved rows on its own values, and every other day against the curve with each such
  cell read as its tenor's yield interpolated between the nearest clean days (the last clean day, at the newest
  end; a tenor's oldest day keeps its own value). Of the 1,764 single-cell seeds 1,762 hold only their own point
  and 2 (the 20Y of 03/17 and 03/31, 0.6 low) their own day whole, no other day: the print's own day is judged on
  its own values, where the curve's genuine rise reads as a move. Every seed of round 86's sweeps holds only its own day: 247 x3
  two-cell seeds, 266 x2 two-day seeds, 1,372 one-day prints of 0.5, and the newest day's 13 adjacent and 11
  three-apart pairs at x2, x0.1 and x10 (served as of the day before, or of that day where the rest of its curve
  is). The moved-row and any-filler counts above are unchanged, and the clean days held beside a run of 1, 2 or 3
  days moved with any filler fall from 1,009, 1,103 and 1,347 to 19, 21 and 58. The bounds were
  measured on that one year alone (the host cannot be reached for others): no genuine day is held, and the nearest
  a genuine run comes to the factor of 2 is 1.03.
- A block of tenors inside the row moved one cell along, the tenors after it genuine (round 77: 1Y to 5Y on the
  newest day, the 2Y served as 4.51 for 4.79; every 10th day of 2026 served with 2 to 5 tenors wrong). Only a move
  that runs to the row's end is judged, as a block inside it is not told apart from a genuine twist of the curve,
  measured on the 2026 file: judged by the same ratio, 91 of 201 genuine days are held (53 of them as the newest
  day); with the block also three times as far off its own yields as the rest of the row, 15 (7 as the newest day),
  catching 475 of 672 seeded days; the same block moved against a day on each side holds none but catches 338 of
  924 and never the newest day. The gaps between tenors change less: no genuine day's gap moves over 0.09 against
  the nearest of the three days before, and 1,442 of 2,772 seeded rows break two gaps by more than any genuine day
  does; but a bound in yield points from one year of calm data is not one for years it cannot be measured on.

*Any weekly or daily series.*
- A whole stale series re-stamped forward, every date moved by the same days and every value kept (round 47: Kraken
  bars moved 1 to 20 days, EIA 14 and 21, FRED and Twelve Data 7 to 21, Treasury a business day or more): a series'
  payload is its only clock, so a uniform shift leaves no date contradicting another and no value contradicting a
  date, and freshness reads the shifted dates. A date past the adapter clock is refused, and a shift that leaves a
  gap is reported by the gap checks. The fix is a second clock: the Kraken bars' newest close against the
  tickers' last trade, or a series' second source (P3, with the spot feeds and `check_reconciliation`).
- A single missing period inside a window (one week of ten) is reported as a warning, not refused: sources skip a
  week for holidays and revisions, and the gap is shown. Gaps block once more than one period and more than
  MAX_GAP_FRACTION of the expected periods are missing; a hole at the start of a window asked from a date is refused.

*Kraken Futures.*
- Open interest scale slips within 10^4 of its genuine range: open interest to 24h contract volume runs from 0.0127
  to 2,814.5 across the 209 recorded perpetuals that traded (to quote volume, from 5e-6 to 3.6e7), so a slip within
  that band has no anchor; beyond about 10^4 of either end it is held (round 66: 1e15 contracts and 1e-300 were
  served; the floor is 1.3e-6, the 0.0127 rounded to 0.013 before the 10^4, so it holds a shade more).
  An open interest of 0 is genuine (8 recorded tickers).
- Funding scaled with its relative figure, or 24h volume scaled with its quote volume: the two figures that would
  disagree move together.
- The newest close slipped alone within the spike bounds (no later candle breaks the open = previous close chain),
  whole-window scale slips, and shifts under ×2.5.
- Two to four consecutive closes frozen at the previous close with the opens chained and ranges widened (round 62):
  a run of 5 or more is held or refused, and the one recorded series (60 daily candles, none repeating its previous
  close) is too little to calibrate a shorter bound on.
- Volume slips (×50 on the newest bars, every volume ×1000), zero volumes and flat candles: the one recorded series
  (60 daily PF_XBTUSD candles) ranges from 0.27 to 2.8 times its median volume with no zero or flat candle, too
  little to calibrate a bound on.
- A mark within 3% of its index, or an index within 0.3% of its pair's other contracts: every recorded perpetual's
  mark is within 1.0% of its index (a fast market's premium is wider), and the indexes of one pair within 0.03%.
- A mark and index moved together up to x1.1 off the ticker's bid, ask and last trade, or any amount when the book is
  one-sided, on a pair with no other contract (round 82): recorded marks sit up to x1.022 outside a two-sided book,
  and PF_GBPUSD's genuine book spans 1.32 to 1.99 with no last trade; up to x1.5 off the pair's median quotes a
  ticker with no two-sided book is served. Open interest and 24-hour volume moved with them are served (round 82).
- A traded ticker rewritten as one with no trade yet (round 85): its last price, time and size, vwap, 24h open, high
  and low removed and both 24h volumes 0. It is stamped with the response's time and served fresh, as round 83
  stamps the 10 recorded contracts with no trade, which look the same; its mark, index, book and funding are the
  response's own. Any trade field or volume left in is refused (typed).
- Funding and relative funding both sign-reversed, and an open interest of 0: consistent with each other and with
  the rest of the ticker. (A price of 0 is not: a mark, index, bid, ask or last trade at or below zero holds the
  whole ticker, round 46; none of the 229 recorded tickers has one.)
- A ticker whose `symbol` and `pair` are both another contract's on the same pair (PF_XBTUSD's figures under
  PI_XBTUSD's name): the pair's indexes agree, and nothing in a ticker names its contract type's figures.
- A whole ticker rescaled by a power of ten, or by any whole number (every price, the absolute funding and the
  quote volume together), on a pair with no other contract (202 of the 207 recorded PF_ perpetuals; round 44:
  PF_RENDERUSD and PF_JTOUSD x10; round 83: x2, x3 and x4 served at 179 of 179 such pairs). Its figures stay
  consistent with each other; a whole-number multiple keeps the tick-quoted prices on the instrument's tick grid
  (x1.5, x0.1 and x0.5 on most pairs leave them off it and are held); mark and index are computed, off the grid on
  198 and 155 of 211; and nothing else in the ticker or the instrument list carries a price level (tick size,
  contract size, margins and position limits). The contract counts the instrument gives come closest: the notional
  of its impact-mid size (impactMidSize x mark) spans 10^2.69 to 10^4.14 dollars across the 207 perpetuals, and of
  its position limit 10^4.70 to 10^8.00, each far wider than a factor of 4, so neither tells x2 to x4 from a genuine
  price (round 83). Where the pair has other contracts their index holds it (D-033). A second price
  source is the complete fix (P3, with the spot feeds).

*EIA, FRED and Twelve Data* (contract-tested on schema-derived, synthetic cassettes only until keys exist, STATUS H8).
- Window-wide unit slips with no anchor (FRED, Twelve Data) and multi-week moderate slips (EIA ×1.1 over four weeks,
  Twelve Data's newest five bars ×1.2): flagged as large moves where they exceed the bounds; no genuine data to
  calibrate tighter bounds on.
- FRED daily values frozen for days: a policy rate genuinely stays flat for weeks. Monthly FRED slips are flagged
  as large moves but served.
- Twelve Data unadjusted splits only warn while no corporate-actions source is wired.
- FRED licence detection reads the word "copyright" (any case) in a series' notes, as FRED's API has no licence field;
  a restricted series whose notes omit it is tagged public.

*Across sources.*
- Cross-source reconciliation (`check_reconciliation`) is not wired: no series has a second source configured.
- The licence gate is enforced at the adapter tag and the gate functions; no renderer calls it until P6.
**Reason.** D-038 judges criterion 2 against the catalogue; this entry is where each stated limit is recorded with its
evidence.

### D-040 · 2026-12-29 · SEC fundamentals: 10-K and 10-Q filers only in P1
**Decision.** The company-facts adapter serves facts of 10-K, 10-Q, 10-K/A and 10-Q/A filings in the us-gaap, dei,
srt and invest taxonomies (every 10-K and 10-Q fact of 45 filers, 1.31 million). Facts of 20-F and 40-F filings and of
any other taxonomy (ifrs-full among them) are left out; a filer with only foreign-issuer filings is refused as not
found with the forms named.
**Reason.** Review round 39: every SEC check keys on US-GAAP concept names and the filing window bounds only 10-Q and
10-K. SAP's, Philips', Barrick's and RBC's revenue x10 and flipped profit were served, and a domestic 10-Q relabelled
20-F and re-dated was served fresh. The QA (D-036) was calibrated on 10-K and 10-Q filers only.
**Consequence.** Foreign private issuers (TSM, SAP, Toyota, Shell and others) have no fundamentals until a later phase
maps IFRS concepts to the checks, measures their annual cadence and sets a 20-F/40-F filing window.
