# STATUS.md

_Last updated: 2027-01-02_

## Current phase

**P0 Foundations — PASSED (review round 4).** **P1 Data layer — review rounds 1–87 returned ONE MORE PASS; major
findings worked through in ledger rows 5–91. Exit criterion 2 is judged against the fixed seed catalogue
`docs/qa/SEED_CATALOGUE.md` (D-038, the owner's decision of 2026-12-29: every catalogued seed caught by its test,
clean data clean, stated limits recorded in D-039); awaiting review round 88 on that basis.** P2 does not start until the P1 reviewer returns PASS.

## Done (P0), with evidence

| Item | Evidence |
| --- | --- |
| Planning docs: ARCHITECTURE, BUILD_PLAN, DECISIONS, CRITIC_LEDGER, STATUS | repo root |
| Vendor notes (what was checked, when, what is unverified) | `docs/vendor-notes/` |
| Single config surface (`config/*.yaml`) validated at start-up | `packages/core/tests/test_config.py` |
| Design tokens, every text pair ≥ 4.5:1 in light and dark | `packages/core/tests/test_design.py` |
| uv workspace, exact pins, one lockfile; pnpm lockfile; images by digest; actions by SHA | `tests/test_repo_hygiene.py` |
| Settings from env, secrets as `SecretStr` | `packages/core/tests/test_settings.py` |
| JSON logging with secret redaction + trace IDs; OTel tracing; optional Sentry with scrubbing | `packages/core/tests/test_redaction.py`, `test_logging_tracing.py` |
| FastAPI `/healthz` `/readyz` `/metrics` `/v1/status` `/v1/meta`, security headers, CORS allow-list | `apps/api/tests/test_app_unit.py`, `tests/integration/test_services.py` |
| Postgres 16 + TimescaleDB, Alembic migration, heartbeats | `tests/integration/test_database.py` |
| Dramatiq worker (retries, dead-letter, async actors) with end-to-end probe | `tests/integration/test_services.py`, `scripts/smoke.sh` |
| Scheduler with Postgres advisory-lock leader election and fail-over | `tests/integration/test_leader_lock.py`, `test_processes.py` |
| Next.js app (TS strict, Tailwind, ESLint), tokens generated from YAML | `apps/web` lint/typecheck/test/build |
| `make dev` boots db, valkey, migrate, api, worker, scheduler, web — all healthy — then smoke | `docs/evidence/p0/make-dev.txt` |
| Secret scanning active (pre-commit + CI full history); planted keys detected | `tests/test_secret_scanning.py`, CI `secrets` job |
| CI: python, web, stack (compose + unit/integration with 80% coverage gate), secrets, audit + licence gate | `.github/workflows/ci.yml` |
| Dependency licence gate (allow-list + reviewed LGPL/data exceptions) | `scripts/check_licences.py`, `tests/test_licence_gate.py` |
| Placeholder decisions incl. proposed prices with comparables | `DECISIONS.md` D-019…D-023, `docs/vendor-notes/pricing-comparables.md` |
| Threat model draft (STRIDE) | `docs/security/threat-model.md` |

## Done (P1), with evidence

| Item | Evidence |
| --- | --- |
| Canonical schemas, typed errors, licence tags per deployment mode | `packages/data/tests/test_schemas_licence.py` |
| Adapter pipeline: flag → validate → cache → fetch → parse → QA → freshness → licence | `rd_data/adapters/base.py`, `test_adapters_unit.py` |
| HTTP: host allow-list (SSRF guard), retries with full jitter + Retry-After, typed errors, redacted URLs | `test_http.py` |
| Shared rate limits (atomic Lua token buckets), circuit breaker, response cache — on real Valkey | `test_resilience.py`, `tests/integration/test_data_redis.py` |
| Freshness per §5.4 with exchange calendars; COT measured from release (D-027); Treasury weekend rows refused and exchange-holiday and bond-market-holiday rows held (D-033, round 63); other sources' rows are not checked against a calendar | `test_freshness.py` |
| QA checks for seeded bad data, judged against the fixed seed catalogue (D-038): every seed class of the catalogue (review rounds 1–87) caught by a named test, or listed in D-039 with its measurement as a stated limit (single SEC lines in no relation, single-line sign flips with no identity, whole-window unit slips with no anchor, coherent COT rewrites (a week swapped, a report kind relabelled with its ids), filings-list dates shifted within one year, filings-list documents exchanged within one form or named for no form, a Kraken ticker rewritten whole as untraded, Treasury tenor swaps, Kraken scale slips, whole series re-stamped forward). This covers the classes found through the latest round once its fixes land; each review round can add one, and a class found outside the catalogue is a major until it is fixed or recorded. Where a P2 minor below is a seed served, its class is in D-039; the rest are warnings, resilience and calibration work | `docs/qa/SEED_CATALOGUE.md`, `test_seed_catalogue.py`, `test_quality.py`, `test_hardening.py` |
| Seeded bad data end to end through the adapters, mostly by corrupting real cassettes (bad prints, impossible values, NaN, wrong subject/series/year, renamed columns, malformed payloads, stale symbols) | `test_hardening.py` |
| Provider circuit state on the status page | `/v1/status` → `providers`, `tests/integration/test_services.py` |
| Adapters: CFTC (6 datasets), SEC EDGAR, US Treasury, EIA, Kraken Futures (CCXT), FRED (flag off), Twelve Data (flag off) | `test_adapters_unit.py`, `test_kraken_unit.py` |
| Contract tests replay **real** responses recorded by CI (CFTC ×6 = every dataset ID, SEC ×3, Treasury, Kraken ×2) | `test_contracts.py`, `cassettes/`, workflow `record-cassettes.yml` |
| Nightly live drift check against providers | `.github/workflows/live-smoke.yml`, `rd_data.recording --check-drift` |
| Per-package coverage gate: rd_data ≥ 90% lines and branches (measured in `CRITIC_LEDGER.md`) | `make coverage`, `scripts/check_coverage.py` |

Schema-derived (synthetic, labelled) cassettes remain for keyed vendors EIA, FRED and Twelve Data until keys exist
(D-011); the P11 release gate fails while any remain. Cassette size: ~12 MB in total, mostly SEC (7.7 MB across three cassettes; company facts 5.6 MB).

## Next

1. Independent P1 review; fix findings until PASS.
2. P2 per BUILD_PLAN.md.

## Blocked on humans

| # | Item | Why | Where it is tracked |
| --- | --- | --- | --- |
| H1 | Product name, legal entity, domain, support email, logo | Working values only (D-001) | config/product.yaml |
| H2 | Legal opinion per sales country; Pakistan SECP Research Analyst Regulations question | Regulatory | docs/legal/ (to be filed) |
| H3 | Legal review of FRED terms (generative-AI clause) | FRED adapter off by default (D-010) | docs/vendor-notes/fred.md |
| H4 | Merchant-of-record confirmation that a Pakistan-incorporated company can onboard and receive payouts (Paddle; Lemon Squeezy fallback) | Not confirmed in official docs | docs/vendor-notes/billing.md |
| H5 | Commercial data contracts (Twelve Data, Databento, others) and each crypto exchange's display terms | Licences | docs/vendor-notes/commercial-data.md, crypto-exchanges.md |
| H6 | Pricing confirmation (proposed: Starter $49, Pro $179, Desk $719 per month; licence $1,999; pending P11 cost-model measurement) | Commercial | config/product.yaml `pricing_status: proposed`, DECISIONS D-023 |
| H7 | Sanctions/jurisdiction list review by counsel | Legal | config/jurisdiction_rules.yaml |

| H8 | `EIA_API_KEY` repository secret so CI can record real EIA cassettes (and Twelve Data / FRED keys once contracted/cleared) | Vendor keys | `.github/workflows/record-cassettes.yml` |

| H9 | Confirm the repository name `blockchainpulse` (in local paths, CI links and recorded cassette sources) is not a third-party trading-signals brand; the product's working name is "Research Desk (working name)" | Brand rule (PROMPT §1) | docs/OWNER_LAUNCH_CHECKLIST.md |

Owner-facing list: `docs/OWNER_LAUNCH_CHECKLIST.md`.

## Forward notes (recorded by reviewers, owned by later phases)

- P7: application connects as a dedicated non-owner, non-superuser role so Postgres RLS applies; nonce-based CSP;
  structured web logs (D-026).
- P10: self-hosted LAN installs with `APP_ENV=production` refuse plain-http CORS origins — decide policy.
- P2/P3 (from P1 review round 4, minor): cross-check Kraken ticker snapshots (mark/index/last, OI, volume) against
  recent bars and history so a coherent ×50 across every field is caught; detect a single Treasury tenor frozen while
  the rest of the curve moves; model EIA monthly/quarterly periods and release calendars before enabling them.
- P8 (from P1 review round 6): event-driven R3/R4 recaps must bypass the response cache (COT 6 h, EIA 1 h TTLs) on
  release days; use a U.S. bond-market (SIFMA) calendar for Treasury freshness so Columbus/Veterans Day curves are not
  labelled stale; make `CircuitBreaker.release_probe` atomic on Valkey (compare-and-delete script).
- Before FRED is enabled (from P1 review round 7, minor): per-series bounds for share-type percent series
  (unemployment, participation: 0–100%) — the global percent range has a −100% floor and no ceiling (D-033).
- Before FRED is enabled (from P1 review round 8, minor): cap the freshness origin (`last_updated`) by the newest
  observation plus its cadence, so an annual series refreshed yesterday but a year old is not labelled fresh.
- P11 (from P1 review round 9, minor): when the exchange itself lacks the 11+ bars of context bad-print QA needs (an
  outage or a newly listed contract), hold the latest bar or mark freshness unverified instead of serving it with a
  warning.
- P2, before fundamentals reach reports (from P1 review round 11; D-036 limit): fetch each filing's XBRL calculation
  linkbase and check every calculation relationship with its declared weights. That covers the scale-error misses the
  company-facts API cannot show: cash-flow detail lines, footnote rollforwards and single-year tables.
- P2 (from P1 review round 9, minor): SEC facts held as likely scale errors must be treated as missing in backtests and
  point-in-time panels (10 of 59 historical AMZN snapshots hold 1–4 genuine facts; D-036).
- P11 (from P1 review round 11, minor): a single malformed Kraken candle blocks the whole fetch (schema check);
  drop and report such rows when they are few, as the SEC ticker map does. Clean SEC responses carry a failing
  non-blocking `scale_outliers` check (genuine one-offs flagged for review); the status page should not count
  non-blocking flags as quality failures.
- Before micro-cap coverage (from P1 review round 11, minor): the total-assets bound is skipped below $10M of assets,
  so x1e6 errors in a micro-cap's newly reported lines are not bounded; a market-value or revenue yardstick would.
- P2 (from P1 review round 12, minor): rate-reconciliation lines in tables that do not close as tagged (AMZN's
  cross-border line among them) are missed both ways; a "no line exceeds the rest of the table" check fails on 30 of
  405 clean tables today, so it needs its own calibration. The poison case (previous 10-Q column ÷1000) still
  withholds some genuine newest facts. SEC parsing took up to 58.5 s of CPU per company in review (HAS, round 34; Citi 7.6 s earlier), synchronously inside the async fetch, and an
  exception inside the scale checks would count as a provider failure; P2 ingestion should run it off the request
  path. A ticker map with over 1% malformed rows fails QA (blocked) rather than counting as an outage.
- P2 (from P1 review round 13, minor): the 1x tax and 3x general size bounds are measured on 15 large filers; for
  loss-makers (gross NOLs, valuation allowances) and companies whose assets jump several-fold in a quarter they could
  withhold genuine data. Rate reconciliations of more than 12 lines (AMZN, JPM) are not sign-learned. The poison case
  (previous 10-Q column /1000) still withholds genuine newest facts; the 5-year neighbour window leaves some newest
  facts without neighbours (no seed regression measured).
- P2 (from P1 review round 14, minor): withholding in historical snapshots (138 of 984 hold 1–10 facts of the then
  newest filing, mostly the filers' own errors); sign checks across filings cover headline totals only; a ticker map
  of 8,000–10,442 rows is served as complete; a company's very first filing mis-scaled whole, or a whole history rescaled with its per-share figures within plausible totals, has no in-source evidence
  beyond the size bounds.
- P2 (from P1 review round 15, minor): taxes-paid sign flips are served where the filing has no line they must add
  up with (cost of goods, S&M and G&A are on the never-negative list since and held); `Revenues` sign flips have no closing relation (left off the
  never-negative list: asset managers can report it negative); MMM's cash-flow statement does not close as tagged, so
  its flips are served; a small OCI flip can sit within the 1% tolerance. Measure cost lines for the never-negative
  list before widening coverage.
- P2 (from P1 review round 16, minor): a `concepts` request for an annual-only line is blocked 120 days after the
  10-K (the same facts are served in an unfiltered response); decide per-concept freshness for annual lines with the
  report layer. EPS sign flips are served (an EPS-vs-net-income sign check would hold genuine data in 28 of 3,600
  clean pairs; use net income to common shareholders). Flips with no exact relation in the response (CostOfRevenue
  without a gross-profit line; GE revenue) remain.
- P2 (from P1 review round 17, minor; EPS x100 and /100 are held since round 24, D-036 rule 6a): EPS = net income /
  diluted shares is only approximate (closes within 2% for non-banks, not for banks). Revenue = contract + other revenue is
  calibrated on one filer (BRK); a relation that does not close is left alone.
- P2 (from P1 review round 18, minor): a sign flip that moves an exact identity by less than the 1% "broken"
  tolerance is served (BRK's minority interest, 0.6% of equity; TSLA's redeemable NCI); measure a per-relation
  tolerance for relations that close exactly on clean data.
- P2 (from P1 review round 19, minor): treasury-stock sign flips are served where the filer's treasury convention is
  ambiguous (GE re-tagged treasury stock negative in 2015, so a flip cannot be told from a re-tag in this source);
  GOOGL's equity does not close (convertible preferred under its own tag), and banks' equity does not fit the
  components identity, so their retained-earnings and capital flips are served; non-revenue income-statement flows
  (e.g. derivative gains) fall under the 3x size tier — a separate flow tier is unmeasured.
- P2 (from P1 review round 20, minor): at a filer whose equity closes only under the negative-treasury convention
  (GE FY2014-Q1 2015), component flips are not repairable (the convention is veto-only); learned relations veto in
  the trailing-period check but not in the joined sign repair (no case found where it matters); the trailing-period
  relation applies only where filers report trailing periods (AMZN in the calibration set).
- P2 (from P1 review round 21, minor): treasury-stock flips at main-convention filers are still served — a per-filer
  check that a filing's columns agree on the treasury sign is a candidate (0 of 594 clean filings mix signs); sub-1%
  flips (FX on cash, small OCI and AOCI lines, NCI lines) and lines with no exact relation in company facts (SG&A parts,
  deferred tax without current tax, taxes paid without a foreign line, OCI components) need the calculation linkbase;
  historical snapshots withhold some genuine then-newest figures (XOM 11 of 68 snapshots, AAPL 3 of 69).
- P2 (from P1 review round 22, minor): a flipped NCI share of OCI is not repaired where the opposite-sign NCI OCI
  convention closes (veto-only, C FY2025 $125M served); WFC equity and most BAC filings do not close the components
  identity; BRK and GE costs-and-expenses, GE revenue and BRK provision have no exact relation; EPS flips cannot be
  made exact (EPS and net income differ in sign in 14 of 3,654 clean pairs); bank historical snapshots withhold some
  genuine then-newest facts (JPM 36 facts on 13 of 69 dates, WFC 28 on 15 of 69), unchanged since round 20.
- P2 (from P1 review round 23, minor): treasury-stock flips are served at main-convention filers (veto-only
  convention); equity lines with no closing relation (BAC and GOOGL retained earnings, BAC/GOOGL capital, BAC AOCI)
  and sub-1% AOCI and NCI flips are served flipped; lines in incomplete or non-closing tables (current tax parts,
  taxes paid without a foreign line, SG&A parts, FX on cash, OCI parts, BRK/GE costs, GE revenue, MMM cash flows,
  XOM interest expense, pre-tax foreign) are served flipped; a held flip withholds some genuine siblings (AAPL gross
  profit, GE, bank rate-reconciliation lines, META Q1 tax, AMZN cells); 21 JPM 2013–21 10-K systems exceed
  `MAX_IDENTITY_TERMS` since the NII identity (historical only); EIA and Twelve Data `{}` bodies do not open the
  breaker; Kraken open interest ×1000 from a single snapshot is served.
- P2 (from P1 review round 24, minor): Kraken open interest from a single snapshot has no evidence to check against;
  Kraken candles out of order are re-sorted without a provider-order warning, and a far-future candle is dropped
  without a warning (the response is still labelled stale correctly); SEC slips in lines no relation closes (GE
  revenue and cash, MMM operating cash flow) are served (D-036 limit).
- P2 (from P1 review round 25, minor): EPS sign flips are served (a plain sign rule would hold GE's genuine
  opposite-sign instances; a level-aware rule is needed); the cash-share and EPS-step ratio bounds of D-036 rule 6a
  were measured on 15 large filers only, so an escrow-heavy filer's genuine cash or a preferred-heavy filer that tags
  no income to common stock could be withheld (fails closed); FRED copyright detection is a substring match that the
  schema-derived cassette's own notes trip (fails closed: `internal_only`); Treasury CSVs with CRLF line ends,
  trailing blank lines or no final newline are served rather than refused as possibly truncated.
- P2 (from P1 review round 26): the Treasury curve-shape bound (1.0 point off the neighbouring tenors, D-033) is
  measured on the recorded 2026 file only, as the Treasury host is not reachable from the build environment; measure
  it on 1990–present before P3 relies on it. The Kraken wick bound (3×) is set from 60 recorded bars. A figure off by
  a factor no rescale or flip explains is flagged for review, not held (D-036 rule 6); cash-flow lines that no
  relation contains are taken with a slipped cash-flow statement by element name.
- Before wider SEC coverage (from P1 review round 12): the size tiers of D-036 were measured on 15 large filers; the
  20× bound on revenue and cost lines is set for low-margin distributors and traders that were not measured.
- Before foreign coverage (from P1 review round 39, D-040): 20-F and 40-F filers are not served; map IFRS concepts
  to the SEC checks, measure their annual cadence (freshness assumes a quarterly next filing) and set a filing window.
- P3 (from P1 review round 8, minor): report `indices` refer to the records QA saw, not to the records returned after
  holds; the ledger must store record identities (concept/period/accession, bar time), not positions.
- P11 (from P1 review round 7, minor): keep status-page quality notes per request subject (one passing fetch of another
  subject clears the provider-level note today) and record failures raised inside `_parse` and after QA too.

## Environment notes for reviewers

- The build sandbox cannot reach most data-vendor hosts; cassettes will be recorded in CI (D-011).
- Docker Hub is rate-limited from the sandbox; images come from `mirror.gcr.io` pinned by digest (D-009).
