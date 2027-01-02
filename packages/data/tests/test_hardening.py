"""Seeded bad data, freshness edge cases and malformed payloads pushed end to end through the adapters.

Most cases start from a *real* recorded cassette (``cassettes/``), corrupt one value the way a provider bug would,
and assert that the pipeline quarantines it, blocks it or raises a typed error — never passes it through.
"""

from __future__ import annotations

import contextlib
import csv
import functools
import io
import json
import math
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from rd_core.clock import FixedClock
from rd_core.settings import Settings
from rd_data.adapters import cftc, kraken_futures, sec_edgar, sec_scale, treasury
from rd_data.adapters.base import (
    AdapterContext,
    BaseAdapter,
    DataRequest,
    DataResponse,
    RequestKind,
    as_float,
    provider_number,
)
from rd_data.adapters.cftc import FIELDS, CftcAdapter, check_changes
from rd_data.adapters.eia import EiaAdapter
from rd_data.adapters.fred import FredAdapter
from rd_data.adapters.kraken_futures import KrakenFuturesAdapter
from rd_data.adapters.sec_edgar import SecEdgarAdapter
from rd_data.adapters.treasury import COLUMNS, TreasuryAdapter
from rd_data.adapters.twelvedata import TwelveDataAdapter
from rd_data.cassette import Cassette, RecordingTransport, ReplayTransport
from rd_data.errors import DataQualityError, InvalidArgs, LicenceBlocked, NotFound, ProviderDown, RateLimited, Stale
from rd_data.freshness import ExchangeCalendar, Freshness
from rd_data.http import HttpFetcher, redact_params
from rd_data.quality import QA_CONTEXT, check_cadence, check_interval_gaps, check_near_copies
from rd_data.recording import cassette_name
from rd_data.registry import provider_statuses
from rd_data.resilience import (
    CircuitBreaker,
    CircuitState,
    LocalRateLimiter,
    MemoryStateStore,
    RateLimit,
    ResponseCache,
)
from rd_data.schemas import (
    Bar,
    CryptoDerivativeMetric,
    Filing,
    FundamentalFact,
    Instrument,
    MacroObservation,
    PositioningReport,
    TreasuryYieldPoint,
)

CASSETTES = Path(__file__).parent / "cassettes"
SETTINGS: dict[str, Any] = {
    "sec_edgar_user_agent": "Research Desk test ops@example.com",
    "eia_api_key": "k" * 20,
    "fred_api_key": "k" * 20,
    "twelvedata_api_key": "k" * 20,
}
Mutator = Callable[[str], str]


def _plan(cls: type[BaseAdapter], kind: RequestKind, **match: Any) -> DataRequest:
    plan: list[DataRequest] = cls.recording_plan()  # type: ignore[attr-defined]  # every adapter here defines it
    for request in plan:
        if request.kind is kind and all(request.params.get(k) == v for k, v in match.items()):
            return request
    raise AssertionError(f"no {kind} request in {cls.name}'s recording plan")


async def _replay(
    cls: type[BaseAdapter],
    request: DataRequest,
    mutate: dict[int, Mutator] | None = None,
    *,
    now: datetime | None = None,
    params: dict[str, Any] | None = None,
) -> DataResponse:
    """Replay the adapter's cassette for ``request``, with interaction bodies rewritten by ``mutate``."""
    cassette = Cassette.load(CASSETTES / cls.name / cassette_name(request))
    for i, fn in (mutate or {}).items():
        cassette.interactions[i].body = fn(cassette.interactions[i].body)
    ctx = AdapterContext(
        settings=Settings(**SETTINGS),
        limiter=LocalRateLimiter(),
        breaker=CircuitBreaker(MemoryStateStore()),
        clock=FixedClock(now or cassette.replay_time),
        transport=ReplayTransport([cassette]),
        flags={cls.feature_flag: True} if cls.feature_flag else {},
    )
    adapter = cls(ctx)
    try:
        req = request if params is None else DataRequest(kind=request.kind, params={**request.params, **params})
        return await adapter.fetch(req)
    finally:
        await adapter.aclose()


def _json_edit(edit: Callable[[Any], None]) -> Mutator:
    def apply(body: str) -> str:
        data = json.loads(body)
        edit(data)
        return json.dumps(data)

    return apply


# ------------------------------------------------------------------------------------------- bad prints (major 1)


async def test_bad_print_on_latest_kraken_candle_is_quarantined() -> None:
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    clean = await _replay(KrakenFuturesAdapter, request)
    candles_at = next(
        i
        for i, it in enumerate(Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request)).interactions)
        if '"candles"' in it.body
    )

    def x50(data: dict[str, Any]) -> None:
        last = data["candles"][-1]
        for k in ("open", "high", "low", "close"):
            last[k] = str(float(last[k]) * 50)

    seeded = await _replay(KrakenFuturesAdapter, request, {candles_at: _json_edit(x50)})
    bars = [r for r in seeded.records if isinstance(r, Bar)]
    assert len(seeded.quarantined) == 1
    assert max(b.close for b in bars) < 1_000_000
    assert seeded.as_of == [r for r in clean.records if isinstance(r, Bar)][-2].ts
    assert any("price_spikes" in w for w in seeded.quality.warnings)


async def test_bad_print_on_latest_twelvedata_bar_is_quarantined() -> None:
    request = _plan(TwelveDataAdapter, RequestKind.BARS)

    def x100(data: dict[str, Any]) -> None:
        last = data["values"][-1]
        for k in ("open", "high", "low", "close"):
            last[k] = f"{float(last[k]) * 100:.5f}"

    resp = await _replay(TwelveDataAdapter, request, {0: _json_edit(x100)})
    assert len(resp.quarantined) == 1
    assert all(isinstance(b, Bar) and b.close < 2 for b in resp.records)


@pytest.mark.parametrize("bad", [4.2e12, -5.0])
async def test_impossible_eia_inventory_is_quarantined(bad: float) -> None:
    request = _plan(EiaAdapter, RequestKind.MACRO_SERIES, series="WCESTUS1")

    def seed(data: dict[str, Any]) -> None:
        data["response"]["data"][0]["value"] = bad  # newest row (descending order)

    resp = await _replay(EiaAdapter, request, {0: _json_edit(seed)})
    assert all(isinstance(o, MacroObservation) and o.value != bad for o in resp.records)
    assert len(resp.quarantined) == 1
    assert any("value_range" in w for w in resp.quality.warnings)


async def test_eia_rows_for_another_series_are_rejected_not_relabelled() -> None:
    request = _plan(EiaAdapter, RequestKind.MACRO_SERIES, series="WCESTUS1")

    def other(data: dict[str, Any]) -> None:
        data["response"]["data"][0]["series"] = "WGTSTUS1"

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(EiaAdapter, request, {0: _json_edit(other)})


def _csv_edit(edit: Callable[[list[list[str]]], None]) -> Mutator:
    def apply(body: str) -> str:
        rows = list(csv.reader(io.StringIO(body.lstrip("﻿"))))
        edit(rows)
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows(rows)
        return out.getvalue()

    return apply


def _set_latest(column: str, value: str) -> Mutator:
    def edit(rows: list[list[str]]) -> None:
        rows[1][rows[0].index(column)] = value  # row 1 is the newest day

    return _csv_edit(edit)


async def test_impossible_treasury_yield_is_quarantined() -> None:
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    resp = await _replay(TreasuryAdapter, request, {0: _set_latest("10 Yr", "410")})
    assert all(isinstance(p, TreasuryYieldPoint) and p.yield_pct < 30 for p in resp.records)
    assert [p.yield_pct for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)] == [410.0]


@pytest.mark.parametrize("value", ["NaN", "-inf"])
async def test_non_finite_treasury_yield_blocks(value: str) -> None:
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(TreasuryAdapter, request, {0: _set_latest("10 Yr", value)})


async def test_renamed_treasury_column_is_schema_drift() -> None:
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def rename(rows: list[list[str]]) -> None:
        rows[0][rows[0].index("10 Yr")] = "10 Year"

    with pytest.raises(DataQualityError, match="10 Yr"):
        await _replay(TreasuryAdapter, request, {0: _csv_edit(rename)})


async def test_treasury_rows_from_another_year_are_rejected() -> None:
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def old(rows: list[list[str]]) -> None:
        rows[-1][0] = "12/31/2025"

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(TreasuryAdapter, request, {0: _csv_edit(old)})


async def test_sec_non_finite_fact_blocks_and_wrong_company_blocks() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def nan_fact(data: dict[str, Any]) -> None:
        concept = next(iter(data["facts"]["us-gaap"].values()))
        unit = next(iter(concept["units"].values()))
        fact = next(f for f in unit if f.get("form") in ("10-K", "10-Q"))
        fact["val"] = "NaN"

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(nan_fact)})

    def other_company(data: dict[str, Any]) -> None:
        data["cik"] = 999999

    with pytest.raises(DataQualityError, match="CIK 999999"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(other_company)})


async def test_sec_future_dated_filing_is_rejected() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)

    def future(data: dict[str, Any]) -> None:
        data["filings"]["recent"]["filingDate"][0] = "2030-01-02"

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(future)})


def _ticker_edit(symbol: str, edit: Callable[[dict[str, Any]], None]) -> Mutator:
    def apply(body: str) -> str:
        data = json.loads(body)
        if "tickers" in data:
            for t in data["tickers"]:
                if t.get("symbol") == symbol:
                    edit(t)
        return json.dumps(data)

    return apply


async def _derivatives(
    edit: Callable[[dict[str, Any]], None], symbol: str = "PF_XBTUSD", symbols: str | None = None
) -> DataResponse:
    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    mutate = {i: _ticker_edit(symbol, edit) for i in range(len(cassette.interactions))}
    return await _replay(KrakenFuturesAdapter, request, mutate, params={"symbols": symbols} if symbols else None)


async def test_negative_open_interest_and_mark_price_are_quarantined() -> None:
    def seed(t: dict[str, Any]) -> None:
        t["openInterest"] = -10.0
        t["markPrice"] = -5.0

    resp = await _derivatives(seed)
    shown = [m for m in resp.records if isinstance(m, CryptoDerivativeMetric)]
    assert all(m.value >= 0 for m in shown if m.metric in ("open_interest", "mark_price"))
    bad = {(m.metric, m.value) for m in resp.quarantined if isinstance(m, CryptoDerivativeMetric)}
    assert ("open_interest", -10.0) in bad
    assert ("mark_price", -5.0) in bad


async def test_stale_symbol_cannot_ride_on_a_fresh_one() -> None:
    def old(t: dict[str, Any]) -> None:
        t["lastTime"] = "2026-10-01T00:00:00.000Z"

    resp = await _derivatives(old, symbol="PF_ETHUSD")
    symbols = {m.symbol for m in resp.records if isinstance(m, CryptoDerivativeMetric)}
    assert symbols == {"BTC/USD:USD"}
    assert {m.symbol for m in resp.quarantined if isinstance(m, CryptoDerivativeMetric)} == {"ETH/USD:USD"}
    assert any("stale_symbols" in w for w in resp.quality.warnings)
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH


# -------------------------------------------------------------------------------------------- freshness (major 2)


async def test_eia_weekly_freshness_follows_the_release_calendar() -> None:
    """Week ending Fri 10-16 is released Wed 10-21: fresh until the next release is a day late, blocked a week on."""
    request = _plan(EiaAdapter, RequestKind.MACRO_SERIES, series="WCESTUS1")
    expect = {
        datetime(2026, 10, 24, 12, tzinfo=UTC): Freshness.FRESH,
        datetime(2026, 10, 29, 12, tzinfo=UTC): Freshness.FRESH,
        datetime(2026, 10, 29, 16, tzinfo=UTC): Freshness.STALE,
        datetime(2026, 11, 3, 12, tzinfo=UTC): Freshness.STALE,
    }
    for now, status in expect.items():
        resp = await _replay(EiaAdapter, request, now=now)
        assert resp.freshness is not None
        assert resp.freshness.status is status, now
    with pytest.raises(Stale):
        await _replay(EiaAdapter, request, now=datetime(2026, 11, 4, 16, tzinfo=UTC))


async def test_fred_monthly_value_is_fresh_on_release_day() -> None:
    """A monthly value dated the 1st is released weeks later; judged from FRED's last update, not its date."""

    def monthly(data: dict[str, Any]) -> None:
        data["seriess"][0].update(frequency_short="M", last_updated="2026-09-11 07:46:02-05")

    def months(data: dict[str, Any]) -> None:
        data["observations"] = [
            {"realtime_start": "2026-10-21", "realtime_end": "2026-10-21", "date": f"2025-{m:02d}-01", "value": "3.5"}
            for m in range(1, 13)
        ] + [
            {"realtime_start": "2026-10-21", "realtime_end": "2026-10-21", "date": f"2026-{m:02d}-01", "value": "3.6"}
            for m in range(1, 9)
        ]

    request = _plan(FredAdapter, RequestKind.MACRO_SERIES)
    now = datetime(2026, 9, 11, 14, tzinfo=UTC)
    resp = await _replay(FredAdapter, request, {0: _json_edit(monthly), 1: _json_edit(months)}, now=now)
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH
    assert resp.freshness.stale_after.date().isoformat() == "2026-10-13"  # next release (+31 d) + 1 day


async def test_kraken_intraday_bars_are_judged_from_their_close(ctx_factory: Any) -> None:
    hour = datetime(2026, 10, 21, 10, tzinfo=UTC)
    candles = [
        {"time": int((hour - timedelta(hours=k + 1)).timestamp() * 1000), "open": f"{100 + 0.1 * math.cos(k)}",
         "high": "101", "low": "99", "close": f"{100 + 0.1 * math.sin(k)}", "volume": f"{5 + k % 3}"}
        for k in range(30, -1, -1)
    ]  # fmt: skip
    ctx, _ = ctx_factory(_kraken_handler(candles), now=hour + timedelta(minutes=5), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "BTC/USD:USD", "timeframe": "1h"}))
    await adapter.aclose()
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH  # the 09:00 bar closed at 10:00, five minutes ago
    assert resp.freshness.as_of == hour


def _kraken_handler(candles: list[dict[str, Any]]) -> Callable[[httpx.Request], httpx.Response]:
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    markets = next(
        it.body
        for it in Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request)).interactions
        if "instruments" in it.url
    )

    def handler(req: httpx.Request) -> httpx.Response:
        if "instruments" in req.url.path:
            return httpx.Response(200, text=markets)
        return httpx.Response(200, json={"candles": candles, "more_candles": False})

    return handler


async def test_twelvedata_weekly_bars_and_delay_come_from_terms_not_the_caller(ctx_factory: Any) -> None:
    weeks = [datetime(2026, 10, 12, tzinfo=UTC) - timedelta(weeks=k) for k in range(20, -1, -1)]
    values = [
        {"datetime": w.strftime("%Y-%m-%d"), "open": "1.1", "high": "1.2", "low": "1.0", "close": f"{1.1 + k / 1e4}"}
        for k, w in enumerate(weeks)
    ]
    body = {"meta": {"symbol": "EUR/USD", "interval": "1week"}, "values": values, "status": "ok"}
    now = datetime(2026, 10, 21, 12, tzinfo=UTC)  # the week of 10-12 closed on 10-19; 10-19's is still forming
    ctx, _ = ctx_factory(
        lambda _r: httpx.Response(200, json=body), now=now, flags={"provider_twelvedata": True}, **SETTINGS
    )
    adapter = TwelveDataAdapter(ctx)
    with pytest.raises(InvalidArgs, match="delay_minutes"):  # the caller cannot set the feed's delay
        await adapter.fetch(
            DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "interval": "1w", "delay_minutes": 99999})
        )
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "interval": "1w"}))
    await adapter.aclose()
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH
    assert resp.freshness.as_of == datetime(2026, 10, 19, tzinfo=UTC)  # judged from the close of the 10-12 week
    assert resp.freshness.blocked_after == datetime(2026, 11, 9, 0, 30, tzinfo=UTC)  # delay 0 from the terms


async def test_twelvedata_drops_forming_candle_and_checks_staleness_only_while_open(ctx_factory: Any) -> None:
    days = [datetime(2026, 10, 21, tzinfo=UTC) - timedelta(days=k) for k in range(30, -1, -1)]
    weekdays = [d for d in days if d.weekday() < 5]

    def bar(d: datetime, close: float) -> dict[str, str]:
        return {"datetime": d.strftime("%Y-%m-%d"), "open": f"{close:.4f}", "high": f"{close + 0.01:.4f}",
                "low": f"{close - 0.01:.4f}", "close": f"{close:.4f}"}  # fmt: skip

    moving = [bar(d, 1.1 + 0.002 * math.sin(k)) for k, d in enumerate(weekdays)]  # synthetic
    flat = [bar(d, 1.1) for d in weekdays]  # a feed stuck on one price
    body = {"meta": {"symbol": "EUR/USD", "interval": "1day"}, "values": flat, "status": "ok"}
    weekend = datetime(2026, 10, 18, 12, tzinfo=UTC)
    ctx, _ = ctx_factory(
        lambda _r: httpx.Response(200, json={**body, "values": [v for v in moving if v["datetime"] <= "2026-10-16"]}),
        now=weekend,
        flags={"provider_twelvedata": True},
        **SETTINGS,
    )
    adapter = TwelveDataAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "interval": "1d"}))
    await adapter.aclose()
    assert "stale_quotes" not in " ".join(resp.quality.failures)  # flat closes over a closed weekend are fine
    ctx, _ = ctx_factory(
        lambda _r: httpx.Response(200, json=body),
        now=datetime(2026, 10, 21, 12, tzinfo=UTC),
        flags={"provider_twelvedata": True},
        **SETTINGS,
    )
    adapter = TwelveDataAdapter(ctx)
    with pytest.raises(DataQualityError, match="stale_quotes"):  # flat for days while the market is open
        await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "interval": "1d"}))
    await adapter.aclose()


# -------------------------------------------------------------------------------------- typed errors (major 4)


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>maintenance</html>"),
        httpx.Response(200, json={"unexpected": "object"}),
        httpx.Response(302, headers={"location": "https://elsewhere.example.com"}),
        httpx.Response(204),
    ],
    ids=["html", "wrong-type", "redirect", "no-content"],
)
async def test_malformed_responses_raise_provider_down_and_count_as_failures(
    response: httpx.Response, ctx_factory: Any
) -> None:
    ctx, _ = ctx_factory(lambda _r: response)
    adapter = CftcAdapter(ctx)
    request = DataRequest(kind=RequestKind.COT, params={"report_type": "tff", "market_code": "099741"})
    with pytest.raises(ProviderDown):
        await adapter.fetch(request)
    await adapter.aclose()
    assert (await ctx.breaker.status("cftc")).consecutive_failures == 1


@pytest.mark.parametrize("body", [[], [1, 2], "text"])
async def test_wrong_json_types_from_keyed_vendors_are_typed(body: object, ctx_factory: Any) -> None:
    for cls, params in (
        (EiaAdapter, {"series": "WCESTUS1"}),
        (TwelveDataAdapter, {"symbol": "EUR/USD"}),
    ):
        ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), flags={"provider_twelvedata": True}, **SETTINGS)
        adapter = cls(ctx)
        kind = RequestKind.MACRO_SERIES if cls is EiaAdapter else RequestKind.BARS
        with pytest.raises(ProviderDown, match="malformed"):
            await adapter.fetch(DataRequest(kind=kind, params=params))
        await adapter.aclose()


async def test_corrupt_cache_entry_is_dropped_and_refetched() -> None:
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff")
    cassette = Cassette.load(CASSETTES / "cftc" / cassette_name(request))
    store = MemoryStateStore()
    cache = ResponseCache(store)
    await cache.put(request.fingerprint("cftc"), "{not json", 3600)
    transport = ReplayTransport([cassette])
    ctx = AdapterContext(
        settings=Settings(),
        limiter=LocalRateLimiter(),
        breaker=CircuitBreaker(store),
        cache=cache,
        clock=FixedClock(cassette.replay_time),
        transport=transport,
    )
    adapter = CftcAdapter(ctx)
    resp = await adapter.fetch(request)
    assert not resp.from_cache
    assert len(transport.calls) == 1
    again = await adapter.fetch(request)  # the good payload replaced the corrupt entry
    assert again.from_cache
    await adapter.aclose()


async def test_payload_failing_qa_is_not_cached(ctx_factory: Any) -> None:
    rows = [{"report_date_as_yyyy_mm_dd": "2026-10-13T00:00:00.000"}]  # schema rejection: blocking
    ctx, rec = ctx_factory(lambda _r: httpx.Response(200, json=rows))
    adapter = CftcAdapter(ctx)
    request = DataRequest(kind=RequestKind.COT, params={"report_type": "tff", "market_code": "099741"})
    for _ in range(2):
        with pytest.raises(DataQualityError):
            await adapter.fetch(request)
    await adapter.aclose()
    assert len(rec.requests) == 2


async def test_open_circuit_stops_remaining_retries(ctx_factory: Any) -> None:
    sleeps: list[float] = []
    calls = 0

    def failing(_r: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503)

    store = MemoryStateStore()
    ctx, _ = ctx_factory(failing)
    ctx.breaker = CircuitBreaker(store, failure_threshold=2)
    adapter = CftcAdapter(ctx)
    adapter.http._sleep = _record_sleep(sleeps)  # no real waiting in tests
    request = DataRequest(kind=RequestKind.COT, params={"report_type": "tff", "market_code": "099741"})
    with pytest.raises(ProviderDown, match="circuit open"):
        await adapter.fetch(request)
    await adapter.aclose()
    assert calls == 2  # the third attempt never left once the breaker opened
    assert (await ctx.breaker.status("cftc")).state is CircuitState.OPEN


def _record_sleep(into: list[float]) -> Callable[[float], Any]:
    async def sleep(seconds: float) -> None:
        into.append(seconds)

    return sleep


def test_fractional_rate_limit_can_be_acquired() -> None:
    now = [0.0]
    limiter = LocalRateLimiter(clock=lambda: now[0])
    limit = RateLimit(per_second=0.5)
    assert limiter.try_acquire("p", limit) == 0.0
    wait = limiter.try_acquire("p", limit)
    assert wait == pytest.approx(2.0, abs=0.01)  # one call every two seconds
    now[0] += 2.0
    assert limiter.try_acquire("p", limit) == 0.0


# --------------------------------------------------------------------------------------- secrets (minor 7)


@pytest.mark.parametrize(
    "name",
    [
        "access_token",
        "password",
        "client_secret",
        "api-key",
        "X-Api-Key",
        "signature",
        "accessToken",
        "secretKey",
        "apiToken",
        "sessionToken",
        "api_secret",
        "private_key",
        "license_key",
        "x_auth_token",
    ],
)
def test_credential_params_are_redacted(name: str) -> None:
    assert redact_params({name: "v" * 12, "symbol": "BTC"}) == {name: "REDACTED", "symbol": "BTC"}


@pytest.mark.parametrize("name", ["symbol", "series_id", "interval", "tokens_per_second", "sort_key", "keyword"])
def test_ordinary_params_are_not_redacted(name: str) -> None:
    assert redact_params({name: "x"}) == {name: "x"}


async def test_echoed_key_is_scrubbed_from_recorded_body_and_cache(ctx_factory: Any) -> None:
    key = "eia-" + "s3cr3tvalue" * 2
    echo = {
        "response": {
            "frequency": "weekly",
            "data": [{"period": "2026-10-16", "series": "WCESTUS1", "value": 4e5, "units": "MBBL"}],
        },
        "request": {"params": {"api_key": key}},
    }
    recording = RecordingTransport(httpx.MockTransport(lambda _r: httpx.Response(200, json=echo)))
    async with httpx.AsyncClient(transport=recording) as client:
        await client.get("https://api.eia.gov/v2/x/data/", params={"api_key": key})
    stored = recording.interactions[0]
    assert key not in stored.body
    assert key not in json.dumps(stored.params)

    store = MemoryStateStore()
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=echo), eia_api_key=key)
    ctx.cache = ResponseCache(store)
    adapter = EiaAdapter(ctx)
    await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1", "length": 1}))
    await adapter.aclose()
    assert all(key not in value for value, _ in store._data.values())  # inspecting the cache backend


# -------------------------------------------------------------------------------------- CFTC params (minor 9/10)


async def test_cftc_futures_only_must_be_boolean_and_order_is_checked(ctx_factory: Any) -> None:
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=[]))
    adapter = CftcAdapter(ctx)
    with pytest.raises(InvalidArgs, match="boolean"):
        await adapter.fetch(
            DataRequest(
                kind=RequestKind.COT, params={"report_type": "tff", "market_code": "1", "futures_only": "false"}
            )
        )
    await adapter.aclose()
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff")

    def reverse(body: str) -> str:
        return json.dumps(list(reversed(json.loads(body))))

    with pytest.raises(DataQualityError, match="provider_order"):
        await _replay(CftcAdapter, request, {0: reverse})

    def drop_week(body: str) -> str:
        rows = json.loads(body)
        return json.dumps(rows[:10] + rows[11:])

    resp = await _replay(CftcAdapter, request, {0: drop_week})
    assert any("cadence_gaps" in w for w in resp.quality.warnings)


def test_fundamental_fact_schema_refuses_nan() -> None:
    with pytest.raises(ValueError, match="finite"):
        FundamentalFact.model_validate(
            {
                "cik": "0000320193",
                "concept": "Revenues",
                "taxonomy": "us-gaap",
                "unit": "USD",
                "value": math.nan,
                "period_end": "2026-06-30",
                "form": "10-Q",
                "filed": "2026-08-01",
                "accession": "0000320193-26-000001",
            }
        )


# ------------------------------------------------------------------------------------- review round 2 (P1)


async def test_cot_short_side_corruption_blocks() -> None:
    request = _plan(CftcAdapter, RequestKind.COT, report_type="disaggregated", futures_only=None)

    def short_x10(body: str) -> str:
        rows = json.loads(body)
        rows[0]["m_money_positions_short_all"] = str(float(rows[0]["m_money_positions_short_all"]) * 10)
        return json.dumps(rows)

    # the short no longer gives its printed share of open interest (schema), nor sums to open interest
    with pytest.raises(DataQualityError, match=r"schema|short_side_equals_open_interest"):
        await _replay(CftcAdapter, request, {0: short_x10})


def _prepend_row(edit: Callable[[dict[str, Any]], None]) -> Mutator:
    def apply(body: str) -> str:
        rows = json.loads(body)
        row = dict(rows[0])
        edit(row)
        return json.dumps([row, *rows])

    return apply


def _cot_id(row: dict[str, Any]) -> str:
    """The Socrata id a COT row carries: its report date as YYMMDD, its market code and the id's suffix."""
    d = str(row["report_date_as_yyyy_mm_dd"])
    return d[2:4] + d[5:7] + d[8:10] + str(row["cftc_contract_market_code"]) + str(row.get("id", "F"))[-1]


@pytest.mark.parametrize("day", ["2026-11-03", "2026-10-20"])
async def test_cot_rows_from_the_future_or_before_release_are_refused(day: str) -> None:
    """11-03 has not happened; positions of Tue 10-20 are not published until Fri 10-23."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff", futures_only=None)

    def dated(row: dict[str, Any]) -> None:
        row["report_date_as_yyyy_mm_dd"] = f"{day}T00:00:00.000"
        row["id"] = _cot_id(row)

    with pytest.raises(DataQualityError, match="2026-1"):
        await _replay(CftcAdapter, request, {0: _prepend_row(dated)})


async def test_cot_rows_for_another_market_are_rejected() -> None:
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff", futures_only=None)

    def other_market(body: str) -> str:
        return json.dumps([{**r, "cftc_contract_market_code": "ZZZ999"} for r in json.loads(body)])

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: other_market})


async def test_eia_future_period_and_mixed_units_are_refused() -> None:
    request = _plan(EiaAdapter, RequestKind.MACRO_SERIES, series="WCESTUS1")

    def future(data: dict[str, Any]) -> None:
        data["response"]["data"].insert(0, {**data["response"]["data"][0], "period": "2026-10-30"})

    with pytest.raises(DataQualityError, match="schema"):  # a period after retrieval is never accepted
        await _replay(EiaAdapter, request, {0: _json_edit(future)})

    def other_unit(data: dict[str, Any]) -> None:
        row = data["response"]["data"][0]
        row.update(units="MMBBL", value=row["value"] / 1000)

    with pytest.raises(DataQualityError, match="schema"):  # not the series' own unit: a rejected row
        await _replay(EiaAdapter, request, {0: _json_edit(other_unit)})


async def test_eia_latest_value_beyond_storage_capacity_is_quarantined() -> None:
    request = _plan(EiaAdapter, RequestKind.MACRO_SERIES, series="WCESTUS1")

    def x3(data: dict[str, Any]) -> None:
        data["response"]["data"][0]["value"] *= 3

    resp = await _replay(EiaAdapter, request, {0: _json_edit(x3)})
    assert len(resp.quarantined) == 1
    assert all(isinstance(o, MacroObservation) and (o.value or 0) < 800_000 for o in resp.records)


@pytest.mark.parametrize("factor", [2.0, 0.1])
async def test_unconfirmed_latest_treasury_move_is_quarantined(factor: float) -> None:
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    cassette = Cassette.load(CASSETTES / "us_treasury" / cassette_name(request))
    rows = list(csv.reader(io.StringIO(cassette.interactions[0].body.lstrip("﻿"))))
    latest = float(rows[1][rows[0].index("10 Yr")])
    resp = await _replay(TreasuryAdapter, request, {0: _set_latest("10 Yr", f"{latest * factor:.2f}")})
    held = [p for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)]
    assert [(p.tenor, p.yield_pct) for p in held] == [("10Y", round(latest * factor, 2))]
    assert any("outliers" in w for w in resp.quality.warnings)


async def test_kraken_maintenance_page_is_an_outage_and_trips_the_breaker(ctx_factory: Any) -> None:
    ctx, rec = ctx_factory(lambda _r: httpx.Response(200, text="<html>maintenance</html>"), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    request = DataRequest(kind=RequestKind.CRYPTO_DERIVATIVES, params={"symbols": "BTC/USD:USD"})
    for _ in range(5):  # default failure threshold
        with pytest.raises(ProviderDown, match="malformed"):
            await adapter.fetch(request)
    calls = len(rec.requests)
    with pytest.raises(ProviderDown, match="circuit open"):
        await adapter.fetch(request)
    await adapter.aclose()
    assert len(rec.requests) == calls  # the open circuit stops further calls


async def test_repeated_malformed_200s_open_the_circuit(ctx_factory: Any) -> None:
    ctx, rec = ctx_factory(lambda _r: httpx.Response(200, text="<html>oops</html>"), cache=False)
    adapter = CftcAdapter(ctx)
    request = DataRequest(kind=RequestKind.COT, params={"report_type": "tff", "market_code": "099741"})
    for _ in range(5):
        with pytest.raises(ProviderDown, match="malformed"):
            await adapter.fetch(request)
    assert (await ctx.breaker.status("cftc")).state is CircuitState.OPEN
    with pytest.raises(ProviderDown, match="circuit open"):
        await adapter.fetch(request)
    await adapter.aclose()
    assert len(rec.requests) == 5


async def test_cached_payload_never_turns_a_forming_bar_into_a_close(ctx_factory: Any) -> None:
    hours = [datetime(2026, 10, 21, 10, tzinfo=UTC) - timedelta(hours=k) for k in range(30, -1, -1)]
    values = [
        {"datetime": h.strftime("%Y-%m-%d %H:%M:%S"), "open": "1.1", "high": "1.2", "low": "1.0",
         "close": f"{1.1 + 0.001 * math.sin(k)}"}
        for k, h in enumerate(hours)
    ]  # fmt: skip
    body = {"meta": {"symbol": "EUR/USD", "interval": "1h"}, "values": values, "status": "ok"}
    clock = FixedClock(datetime(2026, 10, 21, 10, 58, tzinfo=UTC))
    ctx, rec = ctx_factory(lambda _r: httpx.Response(200, json=body), flags={"provider_twelvedata": True}, **SETTINGS)
    ctx.clock = clock
    adapter = TwelveDataAdapter(ctx)
    request = DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "interval": "1h"})
    first = await adapter.fetch(request)
    clock.advance(timedelta(minutes=4))  # 11:02: the 10:00 bar has closed, but the cached copy is from 10:58
    second = await adapter.fetch(request)
    await adapter.aclose()
    assert second.from_cache
    assert len(rec.requests) == 1
    assert first.as_of == second.as_of == datetime(2026, 10, 21, 9, tzinfo=UTC)


async def test_kraken_wick_volume_and_three_bar_bad_prints_are_quarantined() -> None:
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    candles_at = next(i for i, it in enumerate(cassette.interactions) if '"candles"' in it.body)

    def seed(data: dict[str, Any]) -> None:
        candles = data["candles"]
        candles[-1]["high"] = str(float(candles[-1]["high"]) * 50)  # wick 50x, close untouched
        candles[30]["volume"] = str(float(candles[30]["volume"]) * 1e6)
        for c in candles[40:43]:  # three bad bars in a row, then back to normal
            for k in ("open", "high", "low", "close"):
                c[k] = str(float(c[k]) * 50)

    resp = await _replay(KrakenFuturesAdapter, request, {candles_at: _json_edit(seed)})
    bars = [b for b in resp.records if isinstance(b, Bar)]
    assert len(resp.quarantined) == 5
    assert max(b.high for b in bars) < 1_000_000
    assert any("field_spikes" in w for w in resp.quality.warnings)


async def test_kraken_mark_index_gap_funding_bound_and_missing_symbol() -> None:
    def seed(t: dict[str, Any]) -> None:
        t["markPrice"] = float(t["markPrice"]) * 50

    resp = await _derivatives(seed)
    held = {(m.symbol, m.metric) for m in resp.quarantined if isinstance(m, CryptoDerivativeMetric)}
    assert {("BTC/USD:USD", "mark_price"), ("BTC/USD:USD", "index_price"), ("BTC/USD:USD", "funding_rate")} <= held
    assert any("mark_vs_index" in w for w in resp.quality.warnings)

    def funding(t: dict[str, Any]) -> None:
        t["fundingRate"] = float(t.get("fundingRate") or 0.0) + float(t["markPrice"]) * 0.02  # 2% per hour

    resp = await _derivatives(funding)
    assert ("BTC/USD:USD", "funding_rate") in {
        (m.symbol, m.metric) for m in resp.quarantined if isinstance(m, CryptoDerivativeMetric)
    }

    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))

    def drop_eth(body: str) -> str:
        data = json.loads(body)
        if "tickers" in data:
            data["tickers"] = [t for t in data["tickers"] if t.get("symbol") != "PF_ETHUSD"]
        return json.dumps(data)

    resp = await _replay(KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), drop_eth))
    assert any("missing_symbols" in w and "ETH/USD:USD" in w for w in resp.quality.warnings)


async def test_intraday_equity_bars_are_not_overdue_over_the_weekend(ctx_factory: Any) -> None:
    friday = datetime(2026, 10, 16, 19, tzinfo=UTC)  # the 15:00-16:00 ET bar, closing at the 16:00 ET close
    hours = [friday - timedelta(hours=k) for k in range(40, -1, -1)]
    values = [
        {"datetime": h.strftime("%Y-%m-%d %H:%M:%S"), "open": "100", "high": "101", "low": "99",
         "close": f"{100 + math.sin(k)}"}
        for k, h in enumerate(hours)
    ]  # fmt: skip
    body = {"meta": {"symbol": "AAPL", "interval": "1h"}, "values": values, "status": "ok"}
    ctx, _ = ctx_factory(
        lambda _r: httpx.Response(200, json=body),
        now=datetime(2026, 10, 19, 12, tzinfo=UTC),  # Monday morning, before the open
        flags={"provider_twelvedata": True},
        cache=False,
        **SETTINGS,
    )
    adapter = TwelveDataAdapter(ctx)
    resp = await adapter.fetch(
        DataRequest(kind=RequestKind.BARS, params={"symbol": "AAPL", "interval": "1h", "asset_class": "equity"})
    )
    await adapter.aclose()
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH


async def test_ports_unknown_params_auth_errors_and_market_cache(ctx_factory: Any) -> None:
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json={}), **SETTINGS)
    adapter = SecEdgarAdapter(ctx)
    with pytest.raises(InvalidArgs, match="non-allow-listed"):
        await adapter.http.get("https://data.sec.gov:22/files/x.json")
    with pytest.raises(InvalidArgs, match="unknown parameter"):
        await adapter.fetch(DataRequest(kind=RequestKind.FILINGS, params={"cik": "320193", "cache_buster": 1}))
    await adapter.aclose()

    body = {"status": "error", "code": 401, "message": "**apikey** parameter is incorrect"}
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), flags={"provider_twelvedata": True}, **SETTINGS)
    vendor = TwelveDataAdapter(ctx)
    with pytest.raises(ProviderDown, match="authorization"):
        await vendor.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD"}))
    await vendor.aclose()

    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    transport = ReplayTransport([cassette])
    ctx = AdapterContext(
        settings=Settings(),
        limiter=LocalRateLimiter(),
        breaker=CircuitBreaker(MemoryStateStore()),
        clock=FixedClock(cassette.replay_time),
        transport=transport,
    )
    kraken = KrakenFuturesAdapter(ctx)
    await kraken.fetch(request)
    await kraken.fetch(request)
    await kraken.aclose()
    assert sum("instruments" in c for c in transport.calls) == 1  # the 0.9 MB list is reused within its TTL


async def test_status_shows_whether_credentials_are_configured() -> None:
    statuses = await provider_statuses({}, CircuitBreaker(MemoryStateStore()), Settings(eia_api_key=None))
    assert statuses["eia"]["configured"] is False
    assert statuses["cftc"]["configured"] is True
    assert statuses["fred"]["enabled"] is False


# ------------------------------------------------------------------------------------- review round 3 (P1)


def _fred_bodies(series: str = "DGS10") -> tuple[str, str]:
    request = _plan(FredAdapter, RequestKind.MACRO_SERIES)
    cassette = Cassette.load(CASSETTES / "fred" / cassette_name(request))
    info = json.loads(cassette.interactions[0].body)
    info["seriess"][0]["id"] = series
    return json.dumps(info), cassette.interactions[1].body


async def test_multi_call_providers_recover_after_a_half_open_probe(ctx_factory: Any) -> None:
    """FRED makes two calls per fetch; the probe must cover both, or the circuit never closes again."""
    info, observations = _fred_bodies()
    healthy = [False]

    def handler(req: httpx.Request) -> httpx.Response:
        if not healthy[0]:
            return httpx.Response(503)
        return httpx.Response(200, text=info if req.url.path.endswith("/series") else observations)

    clock = [1_000.0]
    ctx, _ = ctx_factory(handler, flags={"provider_fred": True}, cache=False, **SETTINGS)
    ctx.clock = FixedClock(datetime(2026, 10, 21, 12, tzinfo=UTC))
    ctx.breaker = CircuitBreaker(MemoryStateStore(clock=lambda: clock[0]), failure_threshold=2, cooldown_s=60)
    adapter = FredAdapter(ctx)
    adapter.http._sleep = _record_sleep([])  # no real waiting
    request = DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"})
    with pytest.raises(ProviderDown):
        await adapter.fetch(request)
    assert (await ctx.breaker.status("fred")).state is CircuitState.OPEN
    healthy[0] = True
    clock[0] += 61  # cool-down over: one probe fetch is admitted
    resp = await adapter.fetch(request)
    await adapter.aclose()
    assert resp.records
    status = await ctx.breaker.status("fred")
    assert status.state is CircuitState.CLOSED
    assert status.last_error is None  # the status page no longer shows the old error


async def test_kraken_recovers_with_a_fresh_adapter_per_fetch() -> None:
    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    clock = [1_000.0]
    breaker = CircuitBreaker(MemoryStateStore(clock=lambda: clock[0]), failure_threshold=1, cooldown_s=60)
    await breaker.record_failure("kraken_futures", "HTTP 503")
    clock[0] += 61

    ctx = AdapterContext(
        settings=Settings(),
        limiter=LocalRateLimiter(),
        breaker=breaker,
        clock=FixedClock(cassette.replay_time),
        transport=ReplayTransport([cassette]),
    )
    adapter = KrakenFuturesAdapter(ctx)  # instruments + tickers: two calls under one probe
    await adapter.fetch(request)
    await adapter.aclose()
    assert (await breaker.status("kraken_futures")).state is CircuitState.CLOSED


def _eia_body(values: Sequence[float | None], series: str = "WCESTUS1", unit: str = "MBBL") -> dict[str, Any]:
    end = datetime(2026, 10, 16, tzinfo=UTC)
    rows = [
        {"period": (end - timedelta(weeks=k)).strftime("%Y-%m-%d"), "series": series, "value": v, "units": unit}
        for k, v in enumerate(reversed(values))
    ]
    return {"response": {"frequency": "weekly", "data": rows}}


def _crude(n: int = 60) -> list[float | None]:
    return [420_000.0 + 6_000 * math.sin(k / 2.3) + 900 * math.cos(k * 1.7) for k in range(n)]


@pytest.mark.parametrize("factor", [0.1, 0.5, 1.5, 1.8])
async def test_impossible_latest_inventory_change_is_held(ctx_factory: Any, factor: float) -> None:
    """A stock level cannot halve or grow 50% in a week: a decimal/unit error, held until confirmed (D-031)."""
    values = _crude()
    values[-1] = (values[-1] or 0.0) * factor
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=_eia_body(values)), **SETTINGS)
    adapter = EiaAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1"}))
    await adapter.aclose()
    assert len(resp.quarantined) == 1
    assert resp.as_of == datetime(2026, 10, 9, tzinfo=UTC)


async def test_eia_nulls_unnamed_series_and_error_bodies(ctx_factory: Any) -> None:
    async def fetch(body: dict[str, Any]) -> DataResponse:
        ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), **SETTINGS)
        adapter = EiaAdapter(ctx)
        try:
            return await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1"}))
        finally:
            await adapter.aclose()

    with pytest.raises(DataQualityError, match="missing"):
        await fetch(_eia_body([None] * 20))
    latest_missing = await fetch(_eia_body([*_crude(30), None]))
    assert latest_missing.as_of == datetime(2026, 10, 9, tzinfo=UTC)  # dated by the newest week with a value
    unnamed = _eia_body(_crude(30))
    del unnamed["response"]["data"][0]["series"]
    with pytest.raises(DataQualityError, match="schema"):
        await fetch(unnamed)
    with pytest.raises(ProviderDown, match="unavailable"):
        await fetch({"error": "Service unavailable", "code": 503})
    with pytest.raises(InvalidArgs):
        await fetch({"error": "invalid facet value", "code": 400})


async def test_treasury_maintenance_page_trips_the_breaker(ctx_factory: Any) -> None:
    ctx, rec = ctx_factory(lambda _r: httpx.Response(200, text="<html>down</html>"), cache=False)
    adapter = TreasuryAdapter(ctx)
    request = DataRequest(kind=RequestKind.TREASURY_CURVE, params={"year": 2026})
    for _ in range(5):
        with pytest.raises(ProviderDown, match="malformed"):
            await adapter.fetch(request)
    with pytest.raises(ProviderDown, match="circuit open"):
        await adapter.fetch(request)
    await adapter.aclose()
    assert len(rec.requests) == 5


async def test_treasury_gaps_warn_and_a_frozen_curve_blocks() -> None:
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def drop_day(rows: list[list[str]]) -> None:
        del rows[5]

    resp = await _replay(TreasuryAdapter, request, {0: _csv_edit(drop_day)})
    assert any("calendar_gaps" in w for w in resp.quality.warnings)

    def freeze(rows: list[list[str]]) -> None:
        for r in rows[2:6]:
            r[1:] = rows[1][1:]  # the four days before the latest repeat its curve exactly

    with pytest.raises(DataQualityError, match="stale_quotes"):
        await _replay(TreasuryAdapter, request, {0: _csv_edit(freeze)})


async def test_cot_empty_scaled_and_wrong_kind_rows() -> None:
    request = _plan(CftcAdapter, RequestKind.COT, report_type="disaggregated", futures_only=None)

    def zero(body: str) -> str:
        rows = json.loads(body)
        rows[0] = {k: ("0" if k.endswith("_all") or "positions" in k else v) for k, v in rows[0].items()}
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="positive_open_interest"):
        await _replay(CftcAdapter, request, {0: zero})

    def scaled(body: str) -> str:
        rows = json.loads(body)
        rows[0] = {
            k: (str(float(v) * 10) if ("positions" in k or k == "open_interest_all") else v) for k, v in rows[0].items()
        }
        return json.dumps(rows)

    resp = await _replay(CftcAdapter, request, {0: scaled})  # still balances, but OI jumped tenfold in a week
    assert len(resp.quarantined) == 1
    assert any("open_interest_outliers" in w for w in resp.quality.warnings)

    def combined(body: str) -> str:
        rows = json.loads(body)
        rows[3]["futonly_or_combined"] = "Combined"
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: combined})


async def test_kraken_future_ticker_gap_and_misaligned_bar(ctx_factory: Any) -> None:
    def future(t: dict[str, Any]) -> None:
        t["lastTime"] = "2031-01-01T00:00:00.000Z"

    resp = await _derivatives(future, symbol="PF_ETHUSD")
    assert {m.symbol for m in resp.records if isinstance(m, CryptoDerivativeMetric)} == {"BTC/USD:USD"}

    def everything_bad(t: dict[str, Any]) -> None:
        t.update(openInterest=-1.0, markPrice=-1.0, indexPrice=-1.0, vol24h=-1.0, fundingRate=-5.0)

    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))

    def all_bad(body: str) -> str:
        data = json.loads(body)
        for t in data.get("tickers", []):
            everything_bad(t)
        return json.dumps(data)

    with pytest.raises(DataQualityError, match="every record was quarantined"):
        await _replay(KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), all_bad))

    hour = datetime(2026, 10, 21, 10, tzinfo=UTC)
    candles = [
        {"time": int((hour - timedelta(hours=k + 1)).timestamp() * 1000), "open": f"{100 + 0.1 * math.cos(k)}",
         "high": "101", "low": "99", "close": f"{100 + 0.1 * math.sin(k)}", "volume": f"{5 + k % 3}"}
        for k in range(40, -1, -1)
        if not 10 <= k < 20  # a ten-hour hole
    ]  # fmt: skip
    ctx, _ = ctx_factory(_kraken_handler(candles), now=hour + timedelta(minutes=5), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    with pytest.raises(DataQualityError, match="calendar_gaps"):
        await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "BTC/USD:USD", "timeframe": "1h"}))
    await adapter.aclose()

    day = datetime(2026, 10, 21, tzinfo=UTC)
    daily = [
        {"time": int((day - timedelta(days=k + 1, hours=-7 if k == 0 else 0)).timestamp() * 1000), "open": "100",
         "high": "101", "low": "99", "close": "100.5", "volume": "5"}
        for k in range(20, -1, -1)
    ]  # fmt: skip
    ctx, _ = ctx_factory(_kraken_handler(daily), now=day + timedelta(hours=12), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    with pytest.raises(DataQualityError, match="schema"):  # the newest "daily" bar starts at 07:00 UTC
        await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "BTC/USD:USD", "timeframe": "1d"}))
    await adapter.aclose()


async def test_sec_fact_filed_before_period_end_and_missing_cik() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def lookahead(data: dict[str, Any]) -> None:
        concept = next(iter(data["facts"]["us-gaap"].values()))
        unit = next(iter(concept["units"].values()))
        fact = next(f for f in unit if f.get("form") in ("10-K", "10-Q"))
        fact["filed"] = "2000-01-01"

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(lookahead)})
    facts = [f for f in resp.records if isinstance(f, FundamentalFact)]
    assert all(f.filed >= f.period_end for f in facts)  # the look-ahead fact is never shown
    assert any("point_in_time" in w for w in resp.quality.warnings)  # and is reported, not silently dropped

    def no_cik(data: dict[str, Any]) -> None:
        del data["cik"]

    with pytest.raises(ProviderDown, match="malformed"):  # EDGAR always names the company: not an EDGAR payload
        await _replay(SecEdgarAdapter, request, {0: _json_edit(no_cik)})


async def test_fred_and_twelvedata_refuse_a_body_for_another_series(ctx_factory: Any) -> None:
    info, observations = _fred_bodies(series="UNRATE")
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=info if r.url.path.endswith("/series") else observations),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    with pytest.raises(DataQualityError, match="UNRATE"):
        await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    await adapter.aclose()

    request = _plan(TwelveDataAdapter, RequestKind.BARS)

    def other_symbol(data: dict[str, Any]) -> None:
        data["meta"]["symbol"] = "GBP/USD"

    with pytest.raises(DataQualityError, match="GBP/USD"):
        await _replay(TwelveDataAdapter, request, {0: _json_edit(other_symbol)})


async def test_oversized_bodies_and_long_retry_after_are_bounded(ctx_factory: Any) -> None:
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, content=b"x" * 2048))
    fetcher = HttpFetcher(
        provider="cftc",
        allowed_hosts=frozenset({"publicreporting.cftc.gov"}),
        limiter=ctx.limiter,
        rate_limit=RateLimit(),
        breaker=ctx.breaker,
        transport=ctx.transport,
        max_body_bytes=1024,
    )
    with pytest.raises(ProviderDown, match="larger than"):
        await fetcher.get("https://publicreporting.cftc.gov/resource/x.json")
    await fetcher.aclose()

    sleeps: list[float] = []
    ctx, rec = ctx_factory(lambda _r: httpx.Response(429, headers={"retry-after": "120"}))
    fetcher = HttpFetcher(
        provider="cftc",
        allowed_hosts=frozenset({"publicreporting.cftc.gov"}),
        limiter=ctx.limiter,
        rate_limit=RateLimit(),
        breaker=ctx.breaker,
        transport=ctx.transport,
        sleep=_record_sleep(sleeps),
        max_total_wait_s=60,
    )
    with pytest.raises(RateLimited) as exc:
        await fetcher.get("https://publicreporting.cftc.gov/resource/x.json")
    await fetcher.aclose()
    assert sleeps == []  # a 120 s hint exceeds the 60 s budget: report the rate limit instead of stalling
    assert exc.value.retry_after_s == 120
    assert len(rec.requests) == 1


@pytest.mark.parametrize("name", ["pwd", "pass", "authorization", "access_key_id", "Authorization"])
def test_more_credential_names_are_redacted(name: str) -> None:
    assert redact_params({name: "v" * 12}) == {name: "REDACTED"}


# ------------------------------------------------------------------------------------- review round 4 (P1)


def _hourly_candles(n: int, end: datetime, *, last_factor: float = 1.0) -> list[dict[str, Any]]:
    out = []
    for k in range(n, 0, -1):
        close = 100 + 0.3 * math.sin(k) + 0.1 * math.cos(3 * k)
        factor = last_factor if k == 1 else 1.0
        out.append(
            {
                "time": int((end - timedelta(hours=k)).timestamp() * 1000),
                "open": str(close * factor),
                "high": str(close * 1.002 * factor),
                "low": str(close * 0.998 * factor),
                "close": str(close * factor),
                "volume": "5",
            }
        )
    return out


@pytest.mark.parametrize("limit", [1, 2, 6, 10])
async def test_short_kraken_windows_are_still_checked_for_bad_prints(ctx_factory: Any, limit: int) -> None:
    hour = datetime(2026, 10, 21, 10, tzinfo=UTC)
    candles = _hourly_candles(40, hour, last_factor=50)
    sent: list[httpx.Request] = []
    handler = _kraken_handler(candles)

    def recording(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return handler(req)

    ctx, _ = ctx_factory(recording, now=hour + timedelta(minutes=5), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    params = {"symbol": "BTC/USD:USD", "timeframe": "1h", "limit": limit}
    if limit == 1:  # the one bar asked for is a bad print: refused, never replaced by an older bar
        with pytest.raises(DataQualityError, match="every record was quarantined"):
            await adapter.fetch(DataRequest(kind=RequestKind.BARS, params=params))
        await adapter.aclose()
        return
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params=params))
    await adapter.aclose()
    bars = [b for b in resp.records if isinstance(b, Bar)]
    assert len(bars) == limit - 1  # the held bar leaves a hole in the window asked for
    assert max(b.close for b in bars) < 200  # the x50 latest bar is held, never shown
    assert len(resp.quarantined) == 1
    charts = next(r for r in sent if "/charts/" in r.url.path)
    span = int(charts.url.params["to"]) - int(charts.url.params["from"])
    assert span >= 30 * 3600 - 1  # at least 30 hourly bars of context were requested, whatever the limit


async def test_short_twelvedata_and_eia_windows_are_still_checked(ctx_factory: Any) -> None:
    days = sorted(
        d for d in (datetime(2026, 10, 20, tzinfo=UTC) - timedelta(days=k) for k in range(60)) if d.weekday() < 5
    )
    values = [
        {
            "datetime": d.strftime("%Y-%m-%d"),
            "open": "1.1",
            "high": "1.2",
            "low": "1.0",
            "close": f"{1.1 + 0.002 * math.sin(i)}",
        }
        for i, d in enumerate(days)
    ]
    for k in ("open", "high", "low", "close"):
        values[-1][k] = f"{float(values[-1][k]) * 100:.4f}"
    body = {"meta": {"symbol": "EUR/USD", "type": "Physical Currency"}, "values": values, "status": "ok"}
    ctx, rec = ctx_factory(lambda _r: httpx.Response(200, json=body), flags={"provider_twelvedata": True}, **SETTINGS)
    adapter = TwelveDataAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "outputsize": 5}))
    await adapter.aclose()
    assert int(rec.requests[0].url.params["outputsize"]) >= 30
    assert len(resp.records) == 4  # 5 asked for, the held latest bar leaves a hole
    assert all(isinstance(b, Bar) and b.close < 2 for b in resp.records)

    crude = _crude()
    crude[-1] = (crude[-1] or 0.0) * 0.5
    ctx, rec = ctx_factory(lambda _r: httpx.Response(200, json=_eia_body(crude)), **SETTINGS)
    eia = EiaAdapter(ctx)
    resp = await eia.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1", "length": 4}))
    await eia.aclose()
    assert int(rec.requests[0].url.params["length"]) >= 30
    assert len(resp.records) == 3  # 4 asked for, the held latest week leaves a hole
    assert len(resp.quarantined) == 1


async def test_short_cot_window_is_still_checked(ctx_factory: Any) -> None:
    request = _plan(CftcAdapter, RequestKind.COT, report_type="disaggregated", futures_only=None)
    rows = json.loads(Cassette.load(CASSETTES / "cftc" / cassette_name(request)).interactions[0].body)
    rows[0] = {
        k: (str(float(v) * 10) if ("positions" in k or k == "open_interest_all") else v) for k, v in rows[0].items()
    }
    ctx, rec = ctx_factory(
        lambda _r: httpx.Response(200, json=rows),
        now=Cassette.load(CASSETTES / "cftc" / cassette_name(request)).replay_time,
    )
    adapter = CftcAdapter(ctx)
    params = {"report_type": "disaggregated", "market_code": "067651", "weeks": 4}
    resp = await adapter.fetch(DataRequest(kind=RequestKind.COT, params=params))
    await adapter.aclose()
    assert int(rec.requests[0].url.params["$limit"]) >= 30
    assert len(resp.records) == 3  # 4 asked for, the held latest week leaves a hole
    assert len(resp.quarantined) == 1


def _treasury_csv(days: list[datetime], tenyr: list[float]) -> str:
    header = "Date," + ",".join(COLUMNS)
    rows = []
    for k, (d, ten) in enumerate(sorted(zip(days, tenyr, strict=True), reverse=True)):  # newest first, like Treasury
        base = 3.7 + 0.02 * math.cos(k)
        curve = [f"{base + 0.05 * i:.2f}" for i in range(len(COLUMNS))]
        # synthetic, but no two days alike in every tenor, as on every recorded pair of days
        day = d.toordinal()  # keyed by date, so two years' files never share a curve either
        curve[0] = f"{base + 0.01 * (day % 13):.2f}"
        curve[1] = f"{base + 0.05 + 0.01 * (day // 13 % 20):.2f}"
        curve[list(COLUMNS).index("10 Yr")] = f"{ten:.2f}"
        rows.append(d.strftime("%m/%d/%Y") + "," + ",".join(curve))
    return "\n".join([header, *rows]) + "\n"


async def test_early_year_treasury_file_gets_last_year_as_context(ctx_factory: Any) -> None:
    """In early January the year's file holds a few days; the previous year's file gives the QA its history."""
    nyse = ExchangeCalendar("XNYS")

    def sessions(start: datetime, end: datetime) -> list[datetime]:
        out, d = [], start.date()
        while d <= end.date():
            out.append(datetime.combine(d, datetime.min.time(), tzinfo=UTC))
            d = nyse.closes_after(d, 1)[0].date()
        return out

    last_year = sessions(datetime(2025, 1, 2, tzinfo=UTC), datetime(2025, 12, 31, tzinfo=UTC))
    this_year = sessions(datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 1, 9, tzinfo=UTC))
    level = [4.2 + 0.03 * math.sin(i) for i in range(len(last_year) + len(this_year))]
    level[-1] *= 2  # the latest 10Y doubled
    files = {
        "2025": _treasury_csv(last_year, level[: len(last_year)]),
        "2026": _treasury_csv(this_year, level[len(last_year) :]),
    }
    ctx, rec = ctx_factory(
        lambda r: httpx.Response(200, text=files[r.url.path.rsplit("/", 2)[-2]]),
        now=datetime(2026, 1, 9, 23, tzinfo=UTC),
    )
    adapter = TreasuryAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.TREASURY_CURVE, params={"year": 2026}))
    await adapter.aclose()
    assert [r.url.path.rsplit("/", 2)[-2] for r in rec.requests] == ["2026", "2025"]
    assert all(isinstance(p, TreasuryYieldPoint) and p.ts.year == 2026 for p in resp.records)  # context not returned
    held = [p for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)]
    assert [(p.tenor, p.ts.date().isoformat()) for p in held] == [("10Y", "2026-01-09")]
    assert resp.as_of == datetime(2026, 1, 8, tzinfo=UTC)  # the newest day with a full, usable curve


async def test_exchange_error_bodies_and_corrupt_gzip_count_on_the_breaker(ctx_factory: Any) -> None:
    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    markets = next(
        it.body
        for it in Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request)).interactions
        if "instruments" in it.url
    )

    def kraken(req: httpx.Request) -> httpx.Response:
        if "instruments" in req.url.path:
            return httpx.Response(200, text=markets)
        return httpx.Response(200, json={"result": "error", "error": "Unavailable"})

    ctx, _ = ctx_factory(kraken, cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    derivatives = DataRequest(kind=RequestKind.CRYPTO_DERIVATIVES, params={"symbols": "BTC/USD:USD"})
    for _ in range(5):
        with pytest.raises(ProviderDown, match="exchange error"):
            await adapter.fetch(derivatives)
    with pytest.raises(ProviderDown, match="circuit open"):
        await adapter.fetch(derivatives)
    await adapter.aclose()

    def garbage(_r: httpx.Request) -> httpx.Response:  # decoded only when read, like a real network response
        return httpx.Response(200, stream=httpx.ByteStream(b"not gzip at all"), headers={"content-encoding": "gzip"})

    ctx, _ = ctx_factory(garbage, cache=False)
    cftc = CftcAdapter(ctx)
    cftc.http._sleep = _record_sleep([])
    cot = DataRequest(kind=RequestKind.COT, params={"report_type": "tff", "market_code": "099741"})
    with pytest.raises(ProviderDown, match="DecodingError"):
        await cftc.fetch(cot)
    await cftc.aclose()
    assert (await ctx.breaker.status("cftc")).consecutive_failures >= 1


async def test_expiry_week_open_interest_drops_are_not_withheld() -> None:
    """S&P 500 open interest falls ~23% at the September roll: a genuine move, shown (flagged), not held."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="legacy", futures_only=None)
    resp = await _replay(CftcAdapter, request)
    assert resp.quarantined == ()
    dates = {r.as_of.isoformat() for r in resp.records if hasattr(r, "as_of")}
    assert {"2026-09-22", "2026-09-29"} <= dates


async def test_eia_only_weekly_and_unlisted_series_on_release_day(ctx_factory: Any) -> None:
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json={}), **SETTINGS)
    adapter = EiaAdapter(ctx)
    with pytest.raises(InvalidArgs, match="weekly"):
        await adapter.fetch(
            DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1", "frequency": "monthly"})
        )
    await adapter.aclose()
    body = _eia_body(_crude(), series="WTTSTUS1")
    wednesday = datetime(2026, 10, 21, 16, tzinfo=UTC)  # released this morning (10:30 ET)
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), now=wednesday, **SETTINGS)
    adapter = EiaAdapter(ctx)
    resp = await adapter.fetch(
        DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WTTSTUS1", "route": "petroleum/stoc/wstk"})
    )
    await adapter.aclose()
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH


async def test_vendor_error_codes_and_calendar_from_the_answer(ctx_factory: Any) -> None:
    async def twelve(body: dict[str, Any], now: datetime | None = None, **params: Any) -> DataResponse:
        ctx, _ = ctx_factory(
            lambda _r: httpx.Response(200, json=body), now=now, flags={"provider_twelvedata": True}, **SETTINGS
        )
        adapter = TwelveDataAdapter(ctx)
        try:
            return await adapter.fetch(DataRequest(kind=RequestKind.BARS, params=params))
        finally:
            await adapter.aclose()

    with pytest.raises(ProviderDown, match="server error 503"):
        await twelve({"status": "error", "code": 503, "message": "maintenance"}, symbol="EUR/USD")

    days = [datetime(2026, 10, 15, tzinfo=UTC) - timedelta(days=k) for k in range(40, -1, -1)]  # crypto: every day
    values = [
        {
            "datetime": d.strftime("%Y-%m-%d"),
            "open": "60000",
            "high": "61000",
            "low": "59000",
            "close": f"{60000 + 50 * math.sin(i)}",
        }
        for i, d in enumerate(days)
    ]
    body = {"meta": {"symbol": "BTC/USD", "type": "Digital Currency"}, "values": values, "status": "ok"}
    # Sunday 10-18: two crypto sessions (16th, 17th) have closed since the 15th. On an FX calendar it would be fresh.
    resp = await twelve(body, now=datetime(2026, 10, 18, 12, tzinfo=UTC), symbol="BTC/USD")
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE

    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json={"error": "too many requests", "code": 429}), **SETTINGS)
    adapter = EiaAdapter(ctx)
    with pytest.raises(RateLimited):
        await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1"}))
    await adapter.aclose()


def test_weekly_equity_gaps_are_detected() -> None:
    mondays = [datetime(2026, 6, 1, tzinfo=UTC) + timedelta(weeks=k) for k in range(20) if k != 7]
    bars = [
        Bar(symbol="AAPL", interval="1w", ts=m, open=100, high=101, low=99, close=100 + 0.1 * i)
        for i, m in enumerate(mondays)
    ]
    res = check_interval_gaps(bars, timedelta(weeks=1), ExchangeCalendar("XNYS"))
    assert not res.passed
    assert "1 of 20" in res.detail


@pytest.mark.parametrize(
    "name",
    ["app_key", "appid", "subscription-key", "Ocp-Apim-Subscription-Key", "X-Amz-Signature", "X-Amz-Credential",
     "AWSAccessKeyId", "privatekey", "hmac"],
)  # fmt: skip
def test_round4_credential_names_are_redacted(name: str) -> None:
    assert redact_params({name: "v" * 12}) == {name: "REDACTED"}


# ------------------------------------------------------------------------------------- review round 5 (P1)


def _kraken_range_server(
    end: datetime, width: timedelta, *, bad_last: bool
) -> Callable[[httpx.Request], httpx.Response]:
    """A charts endpoint that honours from/to like the real API (500 bars of history up to ``end``)."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    markets = next(
        it.body
        for it in Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request)).interactions
        if "instruments" in it.url
    )
    starts = [end - width * k for k in range(500, 0, -1)]

    def candle(i: int, t: datetime) -> dict[str, Any]:
        close = 100 + 0.3 * math.sin(i) + 0.1 * math.cos(3 * i)
        if bad_last and t == starts[-1]:
            close *= 50
        return {"time": int(t.timestamp() * 1000), "open": str(close), "high": str(close * 1.002),
                "low": str(close * 0.998), "close": str(close), "volume": "5"}  # fmt: skip

    def handler(req: httpx.Request) -> httpx.Response:
        if "instruments" in req.url.path:
            return httpx.Response(200, text=markets)
        lo, hi = int(req.url.params["from"]), int(req.url.params["to"])
        rows = [candle(i, t) for i, t in enumerate(starts) if lo <= t.timestamp() <= hi]
        return httpx.Response(200, json={"candles": rows, "more_candles": False})

    return handler


@pytest.mark.parametrize(("timeframe", "width"), [("1d", timedelta(days=1)), ("1h", timedelta(hours=1))])
@pytest.mark.parametrize("limit", [None, 25])
async def test_incremental_kraken_polls_since_the_last_bar_are_checked(
    ctx_factory: Any, timeframe: str, width: timedelta, limit: int | None
) -> None:
    """``since_ms`` = the last stored bar: only a few bars are new, but QA still sees 30 of history."""
    end = datetime(2026, 10, 21, tzinfo=UTC)
    now = end + timedelta(minutes=5)
    sent: list[httpx.Request] = []
    server = _kraken_range_server(end, width, bad_last=True)

    def recording(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return server(req)

    ctx, _ = ctx_factory(recording, now=now, cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    since = int((end - 5 * width).timestamp() * 1000)
    params: dict[str, Any] = {"symbol": "BTC/USD:USD", "timeframe": timeframe, "since_ms": since}
    if limit is not None:
        params["limit"] = limit
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params=params))
    await adapter.aclose()
    bars = [b for b in resp.records if isinstance(b, Bar)]
    assert bars
    assert all(b.ts.timestamp() * 1000 >= since for b in bars)  # context is never returned
    assert max(b.close for b in bars) < 200
    assert len(resp.quarantined) == 1
    charts = next(r for r in sent if "/charts/" in r.url.path)
    assert int(charts.url.params["from"]) <= since // 1000 - 25 * int(width.total_seconds())
    assert int(charts.url.params["to"]) <= int(now.timestamp())  # the injected clock, not the wall clock


def _fred_daily(values: list[float]) -> tuple[str, str]:
    info, _ = _fred_bodies()
    days = [datetime(2026, 10, 20, tzinfo=UTC) - timedelta(days=k) for k in range(len(values) * 2)]
    days = sorted(d for d in days if d.weekday() < 5)[-len(values) :]
    vintage = {"realtime_start": "2026-10-21", "realtime_end": "2026-10-21"}
    obs = {
        "observations": [
            {**vintage, "date": d.strftime("%Y-%m-%d"), "value": f"{v:.2f}"} for d, v in zip(days, values, strict=True)
        ]
    }
    return info, json.dumps(obs)


@pytest.mark.parametrize("factor", [10.0, 0.1, 2.0])
async def test_impossible_latest_fred_daily_yield_is_held(ctx_factory: Any, factor: float) -> None:
    values = [4.08 + 0.03 * math.sin(k) for k in range(60)]
    values[-1] *= factor
    info, obs = _fred_daily(values)
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=info if r.url.path.endswith("/series") else obs),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    await adapter.aclose()
    assert len(resp.quarantined) == 1
    assert all(isinstance(o, MacroObservation) and (o.value or 0) < 5 for o in resp.records)


async def test_rate_limited_probe_is_released_and_auth_failures_count(ctx_factory: Any) -> None:
    clock = [1_000.0]
    calls: list[int] = []
    answers = iter([httpx.Response(429), httpx.Response(200, json=[])])

    def handler(_r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return next(answers)

    ctx, _ = ctx_factory(handler, cache=False)
    ctx.breaker = CircuitBreaker(MemoryStateStore(clock=lambda: clock[0]), failure_threshold=1, cooldown_s=60)
    await ctx.breaker.record_failure("cftc", "HTTP 503")
    clock[0] += 61
    adapter = CftcAdapter(ctx)
    adapter.http._sleep = _record_sleep([])
    adapter.http._max_attempts = 1
    request = DataRequest(kind=RequestKind.COT, params={"report_type": "tff", "market_code": "099741"})
    with pytest.raises(RateLimited):
        await adapter.fetch(request)  # the probe is answered 429: no verdict, probe given back
    with pytest.raises(NotFound):  # one second later the next fetch may probe at once
        await adapter.fetch(request)
    await adapter.aclose()
    assert len(calls) == 2

    ctx, _ = ctx_factory(lambda _r: httpx.Response(403), **SETTINGS)
    eia = EiaAdapter(ctx)
    for _ in range(5):
        with pytest.raises(ProviderDown, match="authorization"):
            await eia.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1"}))
    await eia.aclose()
    assert (await ctx.breaker.status("eia")).state is CircuitState.OPEN  # a revoked key shows as down


async def test_cot_moderate_latest_moves_are_flagged_and_old_gaps_do_not_block(ctx_factory: Any) -> None:
    request = _plan(CftcAdapter, RequestKind.COT, report_type="disaggregated", futures_only=None)
    cassette = Cassette.load(CASSETTES / "cftc" / cassette_name(request))
    rows = json.loads(cassette.interactions[0].body)
    scaled = [dict(r) for r in rows]
    scaled[0] = {
        k: (str(float(v) * 2.5) if ("positions" in k or k == "open_interest_all") else v) for k, v in rows[0].items()
    }
    resp = await _replay(CftcAdapter, request, {0: lambda _b: json.dumps(scaled)})
    assert any("large_moves" in w for w in resp.quality.warnings)  # shown, but flagged for review

    gappy = [r for i, r in enumerate(rows) if i not in (20, 21)]  # two weeks missing ~5 months back
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=gappy), now=cassette.replay_time)
    adapter = CftcAdapter(ctx)
    params = {"report_type": "disaggregated", "market_code": "067651", "weeks": 4}
    resp = await adapter.fetch(DataRequest(kind=RequestKind.COT, params=params))
    await adapter.aclose()
    assert len(resp.records) == 4  # the gap is outside the weeks asked for: no block


async def test_unlisted_eia_series_hold_impossible_latest_and_kraken_overflow_is_typed(ctx_factory: Any) -> None:
    values = _crude()
    values[-1] = (values[-1] or 0.0) * 10
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=_eia_body(values, series="WTTSTUS1")), **SETTINGS)
    adapter = EiaAdapter(ctx)
    resp = await adapter.fetch(
        DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WTTSTUS1", "route": "petroleum/stoc/wstk"})
    )
    await adapter.aclose()
    assert len(resp.quarantined) == 1

    hour = datetime(2026, 10, 21, 10, tzinfo=UTC)
    candles = _hourly_candles(40, hour)
    candles[5]["time"] = 10**20  # beyond any representable date
    ctx, _ = ctx_factory(_kraken_handler(candles), now=hour + timedelta(minutes=5), cache=False)
    kraken = KrakenFuturesAdapter(ctx)
    with pytest.raises(DataQualityError, match="schema"):
        await kraken.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "BTC/USD:USD", "timeframe": "1h"}))
    await kraken.aclose()


# ------------------------------------------------------------------------------------- review round 6 (P1)


def _revenue_fact(data: dict[str, Any]) -> dict[str, Any]:
    facts = data["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]["units"]["USD"]
    period = ("2025-01-01", "2025-06-30")
    same = [f for f in facts if (f.get("start"), f["end"]) == period and f.get("form") in ("10-Q", "10-K")]
    assert len(same) >= 2, "the recorded AMZN facts carry this half-year in two filings"
    return max(same, key=lambda f: f["filed"])


async def test_sec_scale_error_against_another_filing_is_quarantined() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def x1000(data: dict[str, Any]) -> None:
        _revenue_fact(data)["val"] *= 1000

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(x1000)})
    shown = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == "RevenueFromContractWithCustomerExcludingAssessedTax"
        and f.period_end.isoformat() == "2025-06-30"
        and f.period_start is not None
        and f.period_start.isoformat() == "2025-01-01"
    ]
    assert shown
    assert max(f.value for f in shown) < 1e12  # the 323-trillion figure never reaches the user
    # held: the x1000 fact and its sibling in the same table (that filing's Q2-2025 comparative)...
    held = [f for f in resp.quarantined if isinstance(f, FundamentalFact) and f.accession != FY2014_10K]
    assert {(f.accession, f.period_end.isoformat()) for f in held} == {("0001018724-26-000026", "2025-06-30")}
    assert len(held) == 2
    # ...while Q2 2025 is still shown, as reported by the other filings
    assert any(
        f.concept == "RevenueFromContractWithCustomerExcludingAssessedTax" and f.period_end.isoformat() == "2025-06-30"
        and f.period_start is not None and f.period_start.isoformat() == "2025-04-01"
        for f in resp.records if isinstance(f, FundamentalFact)
    )  # fmt: skip
    assert any("scale_consistency" in w for w in resp.quality.warnings)


#: Amazon's FY2014 10-K reports its 2013-14 quarterly (and annual) income-tax expense with the opposite sign to every
#: other filing of the same periods: a real sign error in the recorded data.
FY2014_10K = "0001018724-15-000006"


async def test_sec_real_facts_trip_no_scale_quarantine() -> None:
    """The rules are calibrated on real data: 9,000 multi-filing periods, restatements kept. The only facts held are
    the FY2014 10-K's sign-flipped income-tax expense."""
    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS))
    held = [f for f in resp.quarantined if isinstance(f, FundamentalFact)]
    assert {(f.accession, f.concept) for f in held} == {(FY2014_10K, "IncomeTaxExpenseBenefit")}
    assert len(held) == 10


async def test_fred_record_percent_release_is_shown(ctx_factory: Any) -> None:
    """Argentina's 2023 inflation (133.5%) is a genuine record release: shown with a warning, never dropped."""
    info, _ = _fred_bodies(series="FPCPITOTLZGARG")
    meta = json.loads(info)
    meta["seriess"][0].update(frequency_short="A", units="Percent", units_short="%")
    years = list(range(1994, 2024))
    values = [10.0 + 5 * math.sin(k) for k in range(len(years) - 2)] + [72.4, 133.5]
    obs = {"observations": [{"date": f"{y}-01-01", "value": f"{v:.1f}"} for y, v in zip(years, values, strict=True)]}
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=json.dumps(meta) if r.url.path.endswith("/series") else json.dumps(obs)),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "FPCPITOTLZGARG"}))
    await adapter.aclose()
    assert resp.as_of == datetime(2023, 1, 1, tzinfo=UTC)
    assert resp.quarantined == ()


async def test_fred_held_latest_makes_the_response_only_as_fresh_as_what_it_shows(ctx_factory: Any) -> None:
    values = [4.08 + 0.03 * math.sin(k) for k in range(60)]
    values[-1] *= 10
    info, obs = _fred_daily(values)
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=info if r.url.path.endswith("/series") else obs),
        now=datetime(2026, 10, 23, 12, tzinfo=UTC),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    await adapter.aclose()
    assert resp.freshness is not None
    assert resp.freshness.as_of == resp.as_of  # judged from the newest value shown, not from last_updated


async def test_fred_projections_left_out_and_400_bodies_mapped(ctx_factory: Any) -> None:
    info, obs_text = _fred_bodies()
    obs = json.loads(obs_text)
    obs["observations"].append({"date": "2030-01-01", "value": "4.00"})  # a projection row
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=info if r.url.path.endswith("/series") else json.dumps(obs)),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    await adapter.aclose()
    assert all(isinstance(o, MacroObservation) and o.ts.year < 2030 for o in resp.records)
    assert any("projections" in n for n in resp.notes)

    bad_key = {"error_code": 400, "error_message": "Bad Request.  The value for variable api_key is not registered."}
    ctx, _ = ctx_factory(lambda _r: httpx.Response(400, json=bad_key), flags={"provider_fred": True}, **SETTINGS)
    adapter = FredAdapter(ctx)
    with pytest.raises(ProviderDown, match="authorization"):
        await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    await adapter.aclose()
    assert (await ctx.breaker.status("fred")).consecutive_failures == 1

    missing = {"error_code": 400, "error_message": "Bad Request.  The series does not exist."}
    ctx, _ = ctx_factory(lambda _r: httpx.Response(400, json=missing), flags={"provider_fred": True}, **SETTINGS)
    adapter = FredAdapter(ctx)
    with pytest.raises(NotFound):
        await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "NOSUCH"}))
    await adapter.aclose()


async def test_vendor_plan_limits_and_exchange_bad_requests_do_not_trip_the_breaker(
    ctx_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"status": "error", "code": 403, "message": "This symbol is available starting with the Pro plan"}
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), flags={"provider_twelvedata": True}, **SETTINGS)
    adapter = TwelveDataAdapter(ctx)
    for _ in range(6):
        with pytest.raises(LicenceBlocked):
            await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "XAU/USD"}))
    await adapter.aclose()
    assert (await ctx.breaker.status("twelvedata")).state is CircuitState.CLOSED

    import ccxt.async_support as ccxt_async  # noqa: PLC0415 - only this test needs the CCXT exception types

    from rd_data.adapters import kraken_futures  # noqa: PLC0415

    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    for exc, expected in (
        (ccxt_async.BadRequest("bad"), InvalidArgs),
        (ccxt_async.DDoSProtection("slow"), RateLimited),
    ):

        async def raising(self: Any, *_a: Any, _exc: Exception = exc, **_k: Any) -> Any:
            raise _exc

        monkeypatch.setattr(kraken_futures._RoutedKrakenFutures, "fetch_tickers", raising)
        with pytest.raises(expected):
            await _replay(KrakenFuturesAdapter, request)


async def test_schema_drift_shows_on_the_status_page_without_opening_the_circuit() -> None:
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def rename(rows: list[list[str]]) -> None:
        rows[0][rows[0].index("10 Yr")] = "10 Year"

    cassette = Cassette.load(CASSETTES / "us_treasury" / cassette_name(request))
    cassette.interactions[0].body = _csv_edit(rename)(cassette.interactions[0].body)
    breaker = CircuitBreaker(MemoryStateStore())
    ctx = AdapterContext(
        settings=Settings(),
        limiter=LocalRateLimiter(),
        breaker=breaker,
        clock=FixedClock(cassette.replay_time),
        transport=ReplayTransport([cassette]),
    )
    adapter = TreasuryAdapter(ctx)
    with pytest.raises(DataQualityError):
        await adapter.fetch(request)
    await adapter.aclose()
    statuses = await provider_statuses({}, breaker, Settings())
    assert statuses["us_treasury"]["circuit"] == "closed"
    assert statuses["us_treasury"]["last_quality_error"] == "csv_header"  # check names only: the page is public


async def test_physically_impossible_weekly_storage_change_is_held(ctx_factory: Any) -> None:
    storage = [3_500.0]
    for k in range(59):  # realistic weekly builds and draws of up to ~130 Bcf: the MAD alone would let +700 pass
        storage.append(storage[-1] + 90 * math.sin(k * 1.3) + 40 * math.cos(k * 2.1))
    storage[-1] += 700  # +700 Bcf in one week: beyond any injection the system can make
    body = _eia_body(storage, series="NW2_EPG0_SWO_R48_BCF", unit="BCF")
    ctx, _ = ctx_factory(
        lambda _r: httpx.Response(200, json=body), now=datetime(2026, 10, 23, 12, tzinfo=UTC), **SETTINGS
    )
    adapter = EiaAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "NW2_EPG0_SWO_R48_BCF"}))
    await adapter.aclose()
    assert len(resp.quarantined) == 1
    assert any("max_weekly_change" in w for w in resp.quality.warnings)


async def test_kraken_since_poll_gaps_outside_the_window_do_not_block(ctx_factory: Any) -> None:
    end = datetime(2026, 10, 21, tzinfo=UTC)
    server = _kraken_range_server(end, timedelta(days=1), bad_last=False)

    def gappy(req: httpx.Request) -> httpx.Response:
        resp = server(req)
        if "/charts/" in req.url.path:
            data = json.loads(resp.content)
            data["candles"] = [c for i, c in enumerate(data["candles"]) if i not in (5, 6)]  # ~3 weeks back
            return httpx.Response(200, json=data)
        return resp

    ctx, _ = ctx_factory(gappy, now=end + timedelta(hours=1), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    since = int((end - timedelta(days=3, hours=8)).timestamp() * 1000)
    resp = await adapter.fetch(
        DataRequest(kind=RequestKind.BARS, params={"symbol": "BTC/USD:USD", "timeframe": "1d", "since_ms": since})
    )
    await adapter.aclose()
    assert resp.records


# ------------------------------------------------------------------------------------- review round 7 (P1)

NEWEST_10Q = "0001018724-26-000026"


def _scale_filing(accession: str, factor: float, *, concept: str | None = None, end: str | None = None) -> Mutator:
    def edit(data: dict[str, Any]) -> None:
        for name, body in data["facts"]["us-gaap"].items():
            if concept is not None and name != concept:
                continue
            for facts in body["units"].values():
                for f in facts:
                    if f["accn"] == accession and (end is None or f["end"] == end):
                        f["val"] = f["val"] * factor

    return _json_edit(edit)


@pytest.mark.parametrize("factor", [1000.0, 0.001])
@pytest.mark.parametrize(
    "concept",
    [
        "RevenueFromContractWithCustomerExcludingAssessedTax",  # stable: judged against its neighbouring quarters
        # volatile flows, where /1000 stays within 10^2.5 of the neighbours: caught because H1 != Q1 + Q2
        "IncomeTaxExpenseBenefit",
        "ComprehensiveIncomeNetOfTax",
        "OtherNonoperatingIncomeExpense",
    ],
)
async def test_scale_error_in_the_newest_quarter_is_held(factor: float, concept: str) -> None:
    """The newest quarter exists in one filing only: it is judged against the same concept's neighbouring quarters
    and against the sum it belongs to (the half-year = the earlier filing's first quarter + the newest quarter)."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10Q, factor, concept=concept, end="2026-06-30")}
    )
    newest = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == concept and f.accession == NEWEST_10Q
        and f.period_end.isoformat() == "2026-06-30"
    ]  # fmt: skip
    assert newest == []  # neither the quarter nor the half-year at the wrong scale is shown
    held = [f for f in resp.quarantined if isinstance(f, FundamentalFact) and f.concept == concept]
    assert len(held) >= 2


def _fact(start: str, end: str, value: float, accession: str) -> FundamentalFact:
    return FundamentalFact(
        cik="0000000001", concept="NetIncomeLoss", taxonomy="us-gaap", unit="USD", value=value,
        period_start=date.fromisoformat(start), period_end=date.fromisoformat(end), form="10-Q",
        filed=date.fromisoformat(end) + timedelta(days=30), accession=accession,
    )  # fmt: skip


def test_rounded_or_restated_sums_are_not_scale_errors() -> None:
    """Values rounded to millions (2 != 1 + 2) and reclassified halves do not add up, but no power of 1000 explains
    them: shrinking one term into insignificance is not evidence (both seen in the recorded AMZN facts)."""
    rounded = [
        _fact("2014-01-01", "2014-06-30", 1e6, "a"),
        _fact("2014-07-01", "2014-09-30", 2e6, "b"),
        _fact("2014-01-01", "2014-09-30", 2e6, "b"),
    ]
    restated = [
        _fact("2020-01-01", "2020-03-31", 693e6, "a"),
        _fact("2020-04-01", "2020-06-30", 9_918e6, "b"),
        _fact("2020-01-01", "2020-06-30", 9_994e6, "b"),
    ]
    assert sec_scale.scale_errors(rounded)[0] == set()
    assert sec_scale.scale_errors(restated)[0] == set()


def test_scale_error_found_by_a_sum_is_pinned_on_the_side_far_from_its_neighbours() -> None:
    """H1 = Q1 + Q2 fails with the newest filing at /1000. Scaling that filing up or the earlier one down both repair
    the sum; the neighbouring periods, as reported by neither filing, decide which one is wrong."""
    history = [
        _fact("2024-01-01", "2024-06-30", 60e9, "h1"),
        _fact("2025-01-01", "2025-06-30", 62e9, "h2"),
        *(_fact(f"2025-{m:02d}-01", end, 31e9, "h2") for m, end in ((1, "2025-03-31"), (4, "2025-06-30"))),
        *(_fact(f"2025-{m:02d}-01", end, 30e9, "h3") for m, end in ((7, "2025-09-30"), (10, "2025-12-31"))),
    ]
    q1 = _fact("2026-01-01", "2026-03-31", 30.25e9, "old")
    q2 = _fact("2026-04-01", "2026-06-30", 62.65e6, "new")
    h1 = _fact("2026-01-01", "2026-06-30", 92.9e6, "new")
    records = [*history, q1, q2, h1]
    held, _ = sec_scale.scale_errors(records)
    assert {records[i] for i in held} == {q2, h1}
    # no history to decide by: nothing in the disagreeing sum is served
    assert sec_scale.scale_errors([q1, q2, h1])[0] == {0, 1, 2}
    # one filing alone cannot show its own scale error
    assert sec_scale.scale_errors([q2, h1, _fact("2026-01-01", "2026-03-31", 30.25e6, "new")])[0] == set()


async def test_a_mis_scaled_filing_is_held_whole() -> None:
    """Every fact of the newest 10-Q x1000: the whole filing is withheld, and what is left (the April filing) is more
    than 120 days old, so the response is honestly refused as stale rather than served with the wrong scale."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    with pytest.raises(Stale, match="2026-04-30"):
        await _replay(SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10Q, 1000.0)})


async def test_undecidable_scale_disagreement_holds_both_filings() -> None:
    """Never serve the x1000 copy: when the neighbours cannot decide between two filings, both are held."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    concept = "AmortizationOfAcquiredIntangibleAssets"
    resp = await _replay(SecEdgarAdapter, request, {0: _scale_filing("0001193125-13-028520", 1000.0, concept=concept)})
    shown_2010 = [
        f.value
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == concept and f.period_end.isoformat() == "2010-12-31"
        and f.period_start is not None and (f.period_end - f.period_start).days > 300
    ]  # fmt: skip
    # Two filings, each contradicting the other by x1000, and no third filing to side with either: nothing for this
    # concept is shown from either filing (a guess could pick the wrong scale), and the hold is reported.
    assert shown_2010 == []
    assert all(f.value < 1e9 for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept)
    assert any("scale_consistency" in w for w in resp.quality.warnings)


async def test_hole_at_the_start_of_a_since_window_is_reported(ctx_factory: Any) -> None:
    end = datetime(2026, 10, 21, 0, tzinfo=UTC)
    server = _kraken_range_server(end, timedelta(hours=1), bad_last=False)
    since_dt = end - timedelta(hours=6)

    def holed(req: httpx.Request) -> httpx.Response:
        resp = server(req)
        if "/charts/" not in req.url.path:
            return resp
        data = json.loads(resp.content)
        hole = {int((since_dt + timedelta(hours=h)).timestamp() * 1000) for h in range(3)}  # 18:00-20:00 missing
        data["candles"] = [c for c in data["candles"] if c["time"] not in hole]
        return httpx.Response(200, json=data)

    ctx, _ = ctx_factory(holed, now=end + timedelta(minutes=5), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    params = {"symbol": "BTC/USD:USD", "timeframe": "1h", "since_ms": int(since_dt.timestamp() * 1000)}
    with pytest.raises(DataQualityError, match="calendar_gaps"):
        await adapter.fetch(DataRequest(kind=RequestKind.BARS, params=params))
    await adapter.aclose()


async def test_fred_trailing_holiday_row_and_wrong_shape(ctx_factory: Any) -> None:
    values = [4.08 + 0.03 * math.sin(k) for k in range(60)]
    values[-1] *= 10
    info, obs_text = _fred_daily(values)
    obs = json.loads(obs_text)
    obs["observations"].append({"date": "2026-10-21", "value": "."})  # holiday row after the held value
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=info if r.url.path.endswith("/series") else json.dumps(obs)),
        now=datetime(2026, 10, 23, 12, tzinfo=UTC),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    await adapter.aclose()
    assert resp.freshness is not None
    assert resp.freshness.as_of == resp.as_of

    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json={}), flags={"provider_fred": True}, **SETTINGS)
    adapter = FredAdapter(ctx)
    with pytest.raises(ProviderDown, match="malformed"):
        await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    await adapter.aclose()


async def test_sec_wrong_shape_is_an_outage_and_undated_facts_are_set_aside() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    with pytest.raises(ProviderDown, match="malformed"):
        await _replay(SecEdgarAdapter, request, {0: lambda _b: "{}"})

    def undated(data: dict[str, Any]) -> None:
        _revenue_fact(data)["filed"] = "not-a-date"

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(undated)})
    assert any("point_in_time" in w for w in resp.quality.warnings)  # one bad date never blocks the company


async def test_twelvedata_http_403_is_a_plan_limit(ctx_factory: Any) -> None:
    ctx, _ = ctx_factory(lambda _r: httpx.Response(403, json={}), flags={"provider_twelvedata": True}, **SETTINGS)
    adapter = TwelveDataAdapter(ctx)
    for _ in range(6):
        with pytest.raises(LicenceBlocked):
            await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "XAU/USD"}))
    await adapter.aclose()
    assert (await ctx.breaker.status("twelvedata")).state is CircuitState.CLOSED


def test_single_missing_bar_warns_instead_of_blocking() -> None:
    days = [date(2026, 10, 13) - timedelta(days=7 * i) for i in range(10) if i != 4]
    res = check_cadence(days, period=timedelta(days=7))
    assert not res.passed
    assert not res.blocking  # 1 of 10 weeks: shown with a warning, not refused


async def test_eia_weekly_change_hold_is_in_the_report(ctx_factory: Any) -> None:
    storage = [3_500.0]
    for k in range(59):
        storage.append(storage[-1] + 90 * math.sin(k * 1.3) + 40 * math.cos(k * 2.1))
    storage[-1] += 700
    body = _eia_body(storage, series="NW2_EPG0_SWO_R48_BCF", unit="BCF")
    ctx, _ = ctx_factory(
        lambda _r: httpx.Response(200, json=body), now=datetime(2026, 10, 23, 12, tzinfo=UTC), **SETTINGS
    )
    adapter = EiaAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "NW2_EPG0_SWO_R48_BCF"}))
    await adapter.aclose()
    assert len(resp.quality.quarantined) == len(resp.quarantined) == 1


# ------------------------------------------------------------------------------------- review round 8 (P1)

NEWEST_10K = "0001018724-26-000004"
NEWEST_10Q = "0001018724-26-000026"  # filed 2026-07-31


@pytest.mark.parametrize("factor", [0.001, 1000.0])
@pytest.mark.parametrize(
    "concept", ["IncomeTaxExpenseBenefit", "ComprehensiveIncomeNetOfTax", "NonoperatingIncomeExpense"]
)
async def test_newest_10k_scale_error_is_held_against_the_same_years_nine_months(factor: float, concept: str) -> None:
    """The full year exists in the 10-K only, and annual neighbours are years apart: the year is judged against the
    same year's nine months (an earlier 10-Q), whose ratio to the year is steady across years."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10K, factor, concept=concept, end="2025-12-31")}
    )
    shown = [
        f.value
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == concept and f.accession == NEWEST_10K
        and f.period_end.isoformat() == "2025-12-31"
    ]  # fmt: skip
    assert shown == []
    assert any("scale_consistency" in w for w in resp.quality.warnings)


@pytest.mark.parametrize("factor", [1000.0, 0.001])
async def test_a_mis_scaled_column_is_held_whole(factor: float) -> None:
    """Only the current-period column of the newest 10-Q is mis-scaled (comparatives intact): once most of it is
    held, the rest of it (cash, new concepts) is held too rather than served at the wrong scale. Read just after the
    filing: the April figures, now the latest shown, are blocked 120 days after their own filing date."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter,
        request,
        {0: _scale_filing(NEWEST_10Q, factor, end="2026-06-30")},
        now=datetime(2026, 8, 3, 12, tzinfo=UTC),
    )
    shown = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.accession == NEWEST_10Q and f.period_end.isoformat() == "2026-06-30"
    ]
    assert shown == []
    assert any(f.period_end.isoformat() == "2025-06-30" for f in resp.records if isinstance(f, FundamentalFact))


async def test_empty_sec_ticker_map_is_an_outage() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.INSTRUMENTS)
    with pytest.raises(ProviderDown, match="empty ticker map"):
        await _replay(SecEdgarAdapter, request, {0: lambda _b: "{}"})


async def test_kraken_gaps_before_since_do_not_block_and_a_bad_first_bar_is_reported(ctx_factory: Any) -> None:
    end = datetime(2026, 10, 21, 0, tzinfo=UTC)
    width = timedelta(hours=1)
    since_dt = end - timedelta(hours=6)
    server = _kraken_range_server(end, width, bad_last=False)

    def edited(req: httpx.Request) -> httpx.Response:
        resp = server(req)
        if "/charts/" not in req.url.path:
            return resp
        data = json.loads(resp.content)
        before = {int((since_dt - timedelta(hours=h)).timestamp() * 1000) for h in (1, 2)}  # 16:00-17:00 missing
        data["candles"] = [c for c in data["candles"] if c["time"] not in before]
        for c in data["candles"]:
            if c["time"] == int(since_dt.timestamp() * 1000):  # the first bar asked for: a x50 print
                c.update({k: str(float(c[k]) * 50) for k in ("open", "high", "low", "close")})
        return httpx.Response(200, json=data)

    ctx, _ = ctx_factory(edited, now=end + timedelta(minutes=5), cache=False)
    adapter = KrakenFuturesAdapter(ctx)
    params = {"symbol": "BTC/USD:USD", "timeframe": "1h", "since_ms": int(since_dt.timestamp() * 1000)}
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params=params))
    await adapter.aclose()
    assert [b.ts for b in resp.quarantined if isinstance(b, Bar)] == [since_dt]
    assert all(isinstance(b, Bar) and b.close < 200 for b in resp.records)
    assert not any("calendar_gaps" in w for w in resp.quality.warnings)


async def test_twelvedata_bad_print_at_the_start_of_the_window_is_reported(ctx_factory: Any) -> None:
    days = sorted(
        d for d in (datetime(2026, 10, 20, tzinfo=UTC) - timedelta(days=k) for k in range(60)) if d.weekday() < 5
    )
    values = [
        {"datetime": d.strftime("%Y-%m-%d"), "open": "1.1", "high": "1.2", "low": "1.0",
         "close": f"{1.1 + 0.002 * math.sin(i)}"}
        for i, d in enumerate(days)
    ]  # fmt: skip
    for k in ("open", "high", "low", "close"):
        values[-5][k] = f"{float(values[-5][k]) * 100:.4f}"
    body = {"meta": {"symbol": "EUR/USD", "type": "Physical Currency"}, "values": values, "status": "ok"}
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), flags={"provider_twelvedata": True}, **SETTINGS)
    adapter = TwelveDataAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "outputsize": 5}))
    await adapter.aclose()
    assert [b.ts for b in resp.quarantined if isinstance(b, Bar)] == [days[-5]]


# ------------------------------------------------------------------------------------- review round 9 (P1)


@pytest.mark.parametrize(
    ("accession", "concept", "end"),
    [
        (NEWEST_10K, "FederalIncomeTaxExpenseBenefitContinuingOperations", "2025-12-31"),  # volatile annual-only line
        (NEWEST_10Q, "DerivativeAssets", "2026-06-30"),  # first reported in this filing: no history at all
    ],
)
async def test_values_beyond_the_companys_total_assets_are_held(accession: str, concept: str, end: str) -> None:
    """x1e6 lands at 10^4-10^5 times total assets in the same response: impossible for any line item."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _scale_filing(accession, 1e6, concept=concept, end=end)})
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == concept
        and f.accession == accession
        and f.period_end.isoformat() == end
    ]
    assert any("scale_consistency" in w for w in resp.quality.warnings)


def test_off_balance_sheet_amounts_may_exceed_total_assets() -> None:
    def fact(concept: str, value: float, taxonomy: str = "us-gaap") -> FundamentalFact:
        return FundamentalFact(
            cik="0000000001", concept=concept, taxonomy=taxonomy, unit="USD", value=value,
            period_end=date(2025, 12, 31), form="10-K", filed=date(2026, 2, 1), accession="a",
        )  # fmt: skip

    records = [
        fact("Assets", 1e9),
        fact("DerivativeNotionalAmount", 5e11),  # 500x: a dealer's notional is not on its balance sheet
        fact("EntityPublicFloat", 3e11, taxonomy="dei"),  # a market value, not a line item
        fact("Liabilities", 5e11),  # 500x: impossible
    ]
    logs: list[float | None] = [math.log10(f.value) for f in records]
    assert sec_scale._beyond_assets(records, logs, set()) == {3}


async def test_a_balance_a_thousandth_of_its_own_comparative_is_held() -> None:
    """AMZN's PP&E a thousandth in the newest 10-K ($357.0M for $357.0B), too small for any bound and with one
    comparative: it sits 10^-3 from the prior year-end its filing prints, against total assets too, so it is held (no
    large line of 1.31 million genuine facts of 45 filers moves 10^3 that way)."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    concept = "PropertyPlantAndEquipmentNet"
    seeded = await _replay(
        SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10K, 0.001, concept=concept, end="2025-12-31")}
    )

    def at_end(facts: Sequence[object]) -> list[FundamentalFact]:
        return [
            f for f in facts
            if isinstance(f, FundamentalFact) and f.concept == concept and f.accession == NEWEST_10K
            and f.period_end == date(2025, 12, 31)
        ]  # fmt: skip

    assert not at_end(seeded.records)
    assert at_end(seeded.quarantined)


async def test_sec_ticker_map_with_no_usable_rows_is_an_outage() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.INSTRUMENTS)
    with pytest.raises(ProviderDown, match="no usable rows"):
        await _replay(SecEdgarAdapter, request, {0: lambda _b: json.dumps({"0": {"ticker": "X"}, "1": [1]})})


async def test_a_held_bar_leaves_a_hole_and_never_shifts_the_window(ctx_factory: Any) -> None:
    days = sorted(
        d for d in (datetime(2026, 10, 20, tzinfo=UTC) - timedelta(days=k) for k in range(60)) if d.weekday() < 5
    )
    values = [
        {"datetime": d.strftime("%Y-%m-%d"), "open": "1.1", "high": "1.2", "low": "1.0",
         "close": f"{1.1 + 0.002 * math.sin(i)}"}
        for i, d in enumerate(days)
    ]  # fmt: skip
    for k in ("open", "high", "low", "close"):
        values[-2][k] = f"{float(values[-2][k]) * 100:.4f}"
    body = {"meta": {"symbol": "EUR/USD", "type": "Physical Currency"}, "values": values, "status": "ok"}
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), flags={"provider_twelvedata": True}, **SETTINGS)
    adapter = TwelveDataAdapter(ctx)
    resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "EUR/USD", "outputsize": 3}))
    await adapter.aclose()
    assert [b.ts for b in resp.records if isinstance(b, Bar)] == [days[-3], days[-1]]
    assert [b.ts for b in resp.quarantined if isinstance(b, Bar)] == [days[-2]]


# ------------------------------------------------------------------------------------- review round 10 (P1)

EARLIER_QUARTER = "0001018724-26-000014"


async def test_a_mis_scaled_older_filing_never_withholds_the_newest_figures() -> None:
    """The previous 10-Q's whole column /1000 is held, and must not shrink the total-assets yardstick: the newest
    quarter's genuine revenue, net income and assets are still served (round-10 regression)."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _scale_filing(EARLIER_QUARTER, 0.001, end="2026-03-31")})
    newest = {
        f.concept
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.accession == NEWEST_10Q and f.period_end.isoformat() == "2026-06-30"
    }
    assert {"RevenueFromContractWithCustomerExcludingAssessedTax", "NetIncomeLoss", "Assets"} <= newest
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.accession == EARLIER_QUARTER and f.period_end == date(2026, 3, 31)
    ]


def _scale_concepts(accession: str, factor: float, concepts: set[str]) -> Mutator:
    def edit(data: dict[str, Any]) -> None:
        for concept in concepts:
            for fact in data["facts"]["us-gaap"][concept]["units"]["USD"]:
                if fact["accn"] == accession:
                    fact["val"] *= factor

    return _json_edit(edit)


TAX_COMPONENTS = {
    "CurrentIncomeTaxExpenseBenefit", "DeferredIncomeTaxExpenseBenefit", "CurrentFederalTaxExpenseBenefit",
    "CurrentStateAndLocalTaxExpenseBenefit", "CurrentForeignTaxExpenseBenefit",
    "DeferredFederalIncomeTaxExpenseBenefit", "DeferredStateAndLocalIncomeTaxExpenseBenefit",
    "DeferredForeignIncomeTaxExpenseBenefit",
}  # fmt: skip


@pytest.mark.parametrize(
    ("concepts", "factor"),
    [
        ({"FederalIncomeTaxExpenseBenefitContinuingOperations"}, 1000.0),  # 11x total assets: within the bound
        ({"CurrentFederalTaxExpenseBenefit"}, 0.001),
        (TAX_COMPONENTS, 0.001),  # the whole current/deferred table, every year in the 10-K
        (TAX_COMPONENTS, 1000.0),
    ],
)
async def test_tax_lines_that_break_their_identities_are_held(concepts: set[str], factor: float) -> None:
    """total = current + deferred = federal + state + foreign: a mis-scaled group of lines is found by the identities
    and blamed by its own history; the genuine total is never the one withheld."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _scale_concepts(NEWEST_10K, factor, concepts)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.accession == NEWEST_10K and f.concept in concepts
    ]
    assert served == []
    total = [
        f.value
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == "IncomeTaxExpenseBenefit" and f.accession == NEWEST_10K
        and f.period_end.isoformat() == "2025-12-31"
    ]  # fmt: skip
    assert total == [19_087_000_000.0]


async def test_a_flagged_fact_ten_times_total_assets_is_held() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    concept = "CashAndCashEquivalentsAtCarryingValue"
    resp = await _replay(
        SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10Q, 1000.0, concept=concept, end="2026-06-30")}
    )
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == concept
        and f.accession == NEWEST_10Q
        and f.period_end.isoformat() == "2026-06-30"
    ]


def test_small_filers_and_cumulative_equity_are_not_bounded_by_assets() -> None:
    def fact(concept: str, value: float) -> FundamentalFact:
        return FundamentalFact(
            cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=value,
            period_end=date(2025, 12, 31), form="10-K", filed=date(2026, 2, 1), accession="a",
        )  # fmt: skip

    shell = [fact("Assets", 2e4), fact("AdditionalPaidInCapital", 4e7), fact("Liabilities", 6e6)]
    biotech = [fact("Assets", 2e7), fact("RetainedEarningsAccumulatedDeficit", -2.5e9)]
    for records in (shell, biotech):
        logs: list[float | None] = [math.log10(abs(f.value)) for f in records]
        assert sec_scale._beyond_assets(records, logs, set()) == set()


async def test_malformed_kraken_chart_bodies_are_outages(ctx_factory: Any) -> None:
    end = datetime(2026, 10, 21, tzinfo=UTC)
    server = _kraken_range_server(end, timedelta(hours=1), bad_last=False)
    for body in ({}, {"candles": None}, [1, 2, 3]):

        def broken(req: httpx.Request, body: Any = body) -> httpx.Response:
            return httpx.Response(200, json=body) if "/charts/" in req.url.path else server(req)

        ctx, _ = ctx_factory(broken, now=end + timedelta(minutes=5), cache=False)
        adapter = KrakenFuturesAdapter(ctx)
        with pytest.raises(ProviderDown, match="malformed"):
            await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "BTC/USD:USD", "timeframe": "1h"}))
        await adapter.aclose()


async def test_a_few_malformed_ticker_rows_are_left_out_with_a_warning() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.INSTRUMENTS)

    def one_bad(data: dict[str, Any]) -> None:
        data["broken"] = {"ticker": "X"}

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(one_bad)})
    assert len(resp.records) > 1000
    assert any("malformed row" in w for w in resp.quality.warnings)


# ------------------------------------------------------------------------------------- review round 11 (P1)


async def test_ticker_rows_without_a_ticker_and_truncated_maps_are_refused() -> None:
    request = _plan(SecEdgarAdapter, RequestKind.INSTRUMENTS)

    def null_ticker(data: dict[str, Any]) -> None:
        data["broken"] = {"cik_str": 1018724, "ticker": None, "title": "X"}

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(null_ticker)})
    assert not any(isinstance(i, Instrument) and i.symbol == "NONE" for i in resp.records)

    def truncate(data: dict[str, Any]) -> None:
        for k in list(data)[100:]:
            del data[k]

    with pytest.raises(ProviderDown, match="truncated"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(truncate)})


@pytest.mark.parametrize("factor", [1000.0, 0.001])
async def test_a_newest_10k_line_off_its_own_comparatives_is_held(factor: float) -> None:
    """The research-credit line of the rate reconciliation has no other filing to compare with, but the same 10-K
    reports 2023 and 2024 beside it (2.196B, 2.644B): a 2025 cell a power of 1000 away is held."""
    concept = "IncomeTaxReconciliationTaxCreditsResearch"
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10K, factor, concept=concept, end="2025-12-31")}
    )
    shown = [
        f.period_end.year
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == concept and f.accession == NEWEST_10K
    ]
    assert sorted(shown) == [2023, 2024]  # the comparatives stay; the mis-scaled 2025 cell does not


def _filing(
    facts: list[tuple[str, int, float]],
    *,
    accession: str = "a",
    unit: str = "USD",
    form: str = "10-K",
    filed: date = date(2026, 2, 1),
) -> list[FundamentalFact]:
    """Annual facts of one 10-K: (concept, fiscal year, value); "<concept>@<year>" instants are written as year < 0."""
    out = []
    for concept, year, value in facts:
        instant = year < 0
        y = abs(year)
        out.append(
            FundamentalFact(
                cik="0000000001",
                concept=concept,
                taxonomy="us-gaap",
                unit="pure" if concept.startswith("Effective") else unit,
                value=value,
                period_start=None if instant else date(y, 1, 1),
                period_end=date(y, 12, 31),
                form=form,
                filed=filed,
                accession=accession,
            )
        )
    return out


def test_sga_statutory_tax_and_goodwill_change_relations_find_a_lone_scale_error() -> None:
    years = (2023, 2024, 2025)
    sga = [("SellingAndMarketingExpense", y, v) for y, v in zip(years, (18.26e9, 18.639e9, 19.524e12), strict=True)]
    sga += [("GeneralAndAdministrativeExpense", y, v) for y, v in zip(years, (6.672e9, 7.458e9, 8.077e9), strict=True)]
    sga += [
        ("SellingGeneralAndAdministrativeExpense", y, v)
        for y, v in zip(years, (24.932e9, 26.097e9, 27.601e9), strict=True)
    ]
    records = _filing(sga)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year) for i in held} == {("SellingAndMarketingExpense", 2025)}

    pretax = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    statutory = "IncomeTaxReconciliationIncomeTaxExpenseBenefitAtFederalStatutoryIncomeTaxRate"
    tax = [(pretax, y, v) for y, v in zip(years, (100e9, 120e9, 165.934e9), strict=True)]
    tax += [("EffectiveIncomeTaxRateReconciliationAtFederalStatutoryIncomeTaxRate", y, 0.21) for y in years]
    tax += [(statutory, y, v) for y, v in zip(years, (21e9, 25.2e9, 34.846e12), strict=True)]
    records = _filing(tax)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year) for i in held} == {(statutory, 2025)}

    goodwill = [("Goodwill", -y, v) for y, v in ((2023, 4.0e9), (2024, 4.4e9), (2025, 5.0e9))]
    goodwill += [("GoodwillPeriodIncreaseDecrease", y, v) for y, v in ((2024, 0.4e9), (2025, 0.6e12))]
    # last year's 10-K, as any filer has: the balances and changes before 2025, on scale
    earlier = [("Goodwill", -y, v) for y, v in ((2022, 3.7e9), (2023, 4.0e9), (2024, 4.4e9))]
    earlier += [("GoodwillPeriodIncreaseDecrease", y, v) for y, v in ((2023, 0.3e9), (2024, 0.4e9))]
    records = [*_filing(earlier, accession="earlier"), *_filing(goodwill)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year) for i in held} == {
        ("GoodwillPeriodIncreaseDecrease", 2025)
    }


def test_a_few_disputed_facts_never_hold_a_whole_filing() -> None:
    """Four mis-scaled debt-table cells in a filing that agrees with its peers on everything else (Tesla's FY2016
    10-K): the four are held, the other 40 shared facts are served."""
    concepts = [f"Line{k}" for k in range(11)]

    def grown(
        k: int, y: int
    ) -> float:  # genuine lines move between years (a column equal to its comparatives is a copy)
        return 1e9 * (k + 1) * (1 + 0.04 * (y - 2013))

    older = _filing([(c, y, grown(k, y)) for k, c in enumerate(concepts) for y in (2014, 2015)], accession="old")
    newer = _filing(  # an amendment re-filing the same years (two filings of one day and period are split, round 39)
        [(c, y, grown(k, y)) for k, c in enumerate(concepts) for y in (2014, 2015)],
        accession="new",
        form="10-K/A",
        filed=date(2026, 3, 2),
    )
    for f in newer[:4]:
        object.__setattr__(f, "value", f.value * 1000)
    third = _filing([(c, y, grown(k, y)) for k, c in enumerate(concepts) for y in (2013, 2016)], accession="third")
    records = [*older, *newer, *third]
    held, _ = sec_scale.scale_errors(records)
    assert {i for i in held if records[i].accession == "new"} == {len(older) + k for k in range(4)}


async def test_figures_superseded_by_a_held_filing_turn_stale_a_week_after_it() -> None:
    """The newest 10-Q (filed 2026-07-31) is held whole: on 2026-08-09 the April figures are not "fresh" just because
    a filing was not yet due; the next filing arrived and could not be used."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10Q, 1000.0)}, now=datetime(2026, 8, 9, 12, tzinfo=UTC)
    )
    assert str(resp.as_of)[:10] == "2026-04-30"
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE
    assert any("filing of 2026-07-31 are held" in n for n in resp.notes)


def test_a_proven_rate_reconciliation_pins_a_lone_mis_scaled_line() -> None:
    """total tax = statutory + state + other - credits, closing in 2023 and 2024 of the same 10-K. The 2025 "other"
    line swings too much between years for its comparatives to judge, but x1000 it breaks the reconciliation, which one
    rescale of that line alone repairs; a 4M line below the 1% tolerance does not veto the repair."""
    statutory = "IncomeTaxReconciliationIncomeTaxExpenseBenefitAtFederalStatutoryIncomeTaxRate"
    rows = {
        "IncomeTaxExpenseBenefit": (7_120e6, 9_265e6, 19_087e6),
        statutory: (7_500e6, 10_000e6, 18_000e6),
        "IncomeTaxReconciliationStateAndLocalIncomeTaxes": (400e6, 500e6, 900e6),
        "IncomeTaxReconciliationOtherAdjustments": (-82e6, 1_165e6, 2_587e6 * 1000),
        "IncomeTaxReconciliationTaxCreditsResearch": (698e6, 2_400e6, 2_404e6),
        "IncomeTaxReconciliationTaxCreditsOther": (0.0, 0.0, 4e6),
    }
    records = _filing([(c, y, v) for c, vs in rows.items() for y, v in zip((2023, 2024, 2025), vs, strict=True)])
    # last year's 10-K, as any filer has: 2022-2024 on scale
    earlier = {
        c: (vs[0] * 0.9, vs[0], vs[1]) for c, vs in rows.items() if c != "IncomeTaxReconciliationOtherAdjustments"
    }
    records = [
        *_filing(
            [(c, y, v) for c, vs in earlier.items() for y, v in zip((2022, 2023, 2024), vs, strict=True)],
            accession="earlier",
        ),
        *records,
    ]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("IncomeTaxReconciliationOtherAdjustments", 2025, "a")
    }


@pytest.mark.parametrize("factor", [1000.0, 0.001])
async def test_a_cash_flow_section_total_off_the_change_in_cash_is_held(factor: float) -> None:
    """Financing cash flow swings too much for its history to judge, but cash change = operating + investing +
    financing + FX effect in the same 10-K, and only a rescale of financing closes it."""
    concept = "NetCashProvidedByUsedInFinancingActivities"
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10K, factor, concept=concept, end="2025-12-31")}
    )
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == concept and f.accession == NEWEST_10K
        and f.period_end.isoformat() == "2025-12-31"
    ]  # fmt: skip
    operating = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == "NetCashProvidedByUsedInOperatingActivities"
        and f.accession == NEWEST_10K and f.period_end.isoformat() == "2025-12-31"
        and f.period_start is not None and f.period_start.isoformat() == "2025-01-01"
    ]  # fmt: skip
    assert operating  # the genuine sections are still shown


def test_a_rollforward_with_filer_specific_signs_is_learned_from_its_other_years() -> None:
    """Unrecognized tax benefits: closing = opening + increases - decreases - settlements - lapses. The signs are
    learned from the 2023 and 2024 rows of the same 10-K (no fixed sign table), and a 2025 settlement line /1000 is
    held, alone."""
    balance = [
        ("UnrecognizedTaxBenefits", -y, v) for y, v in ((2022, 16.8e9), (2023, 19.5e9), (2024, 22.0e9), (2025, 25.1e9))
    ]
    moves = {
        "UnrecognizedTaxBenefitsIncreasesResultingFromCurrentPeriodTaxPositions": (2.5e9, 2.9e9, 3.3e9),
        "UnrecognizedTaxBenefitsIncreasesResultingFromPriorPeriodTaxPositions": (1.2e9, 0.9e9, 1.4e9),
        "UnrecognizedTaxBenefitsDecreasesResultingFromPriorPeriodTaxPositions": (0.6e9, 0.8e9, 0.5e9),
        "UnrecognizedTaxBenefitsDecreasesResultingFromSettlementsWithTaxingAuthorities": (0.3e9, 0.4e9, 0.9e9 / 1000),
        "UnrecognizedTaxBenefitsReductionsResultingFromLapseOfApplicableStatuteOfLimitations": (0.1e9, 0.1e9, 0.2e9),
    }
    flows = [(c, y, v) for c, vs in moves.items() for y, v in zip((2023, 2024, 2025), vs, strict=True)]
    earlier = [
        ("UnrecognizedTaxBenefits", -y, v) for y, v in ((2021, 15.0e9), (2022, 16.8e9), (2023, 19.5e9), (2024, 22.0e9))
    ]
    earlier += [
        (c, y, v)
        for c, vs in moves.items()
        for y, v in zip((2022, 2023, 2024), (vs[0] * 0.9, vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing([*balance, *flows])]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("UnrecognizedTaxBenefitsDecreasesResultingFromSettlementsWithTaxingAuthorities", 2025, "a")
    }


# ------------------------------------------------------------------------------------- review round 12 (P1)


async def test_a_newest_filing_whose_current_column_is_held_does_not_make_old_figures_current() -> None:
    """Only the June-quarter column of the newest 10-Q is mis-scaled; its comparatives are fine and may be served,
    but the latest figures shown are April's, so on 2026-08-09 they are stale."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter,
        request,
        {0: _scale_filing(NEWEST_10Q, 1000.0, end="2026-06-30")},
        now=datetime(2026, 8, 9, 12, tzinfo=UTC),
    )
    assert str(resp.as_of)[:10] == "2026-04-30"
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE
    assert any("filing of 2026-07-31 are held" in n for n in resp.notes)
    shown = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.accession == NEWEST_10Q and f.taxonomy == "us-gaap"
    ]
    assert shown
    assert all(f.period_end < date(2026, 6, 30) for f in shown)


def _sized(
    concept: str, values: tuple[float, ...], *, earlier: tuple[float, ...] | None, instant: bool = False
) -> list[FundamentalFact]:
    """Two 10-Ks of a company with 10B of assets, reporting `concept` for 2023-2025 (and 2022-2024 a year earlier):
    a year's flow, or with `instant` a balance at its end (a negative year is an instant in `_filing`)."""
    sign = -1 if instant else 1
    assets = [("Assets", -y, 10e9) for y in (2022, 2023, 2024, 2025)]
    newest = _filing([*assets[1:], *((concept, sign * y, v) for y, v in zip((2023, 2024, 2025), values, strict=True))])
    rows = [*assets[:3]]
    if earlier is not None:
        rows += [(concept, sign * y, v) for y, v in zip((2022, 2023, 2024), earlier, strict=True)]
    return [*_filing(rows, accession="earlier"), *newest]


def _held_concepts(records: list[FundamentalFact]) -> set[tuple[str, int]]:
    held, _ = sec_scale.scale_errors(records)
    return {(records[i].concept, records[i].period_end.year) for i in held}


def test_size_bounds_are_tiered_by_kind() -> None:
    # revenue runs at a few times assets for a low-margin distributor, year after year: served up to 20x
    assert not _held_concepts(_sized("Revenues", (60e9, 61e9, 62e9), earlier=(59e9, 60e9, 61e9)))
    assert ("Revenues", 2025) in _held_concepts(_sized("Revenues", (60e9, 61e9, 250e9), earlier=(59e9, 60e9, 61e9)))
    # any other line beyond 3x assets is held, history or not (clean data reaches 1.5x)
    assert ("PropertyPlantAndEquipmentGross", 2025) in _held_concepts(
        _sized("PropertyPlantAndEquipmentGross", (35e9, 35e9, 35e9), earlier=(35e9, 35e9, 35e9), instant=True)
    )
    assert not _held_concepts(
        _sized("PropertyPlantAndEquipmentGross", (15e9, 15e9, 15e9), earlier=(15e9, 15e9, 15e9), instant=True)
    )
    # a tax amount beyond 1x assets is held even with matching history; a pre-tax total is not a tax amount
    assert ("IncomeTaxesPaid", 2025) in _held_concepts(
        _sized("IncomeTaxesPaid", (15e9, 15e9, 15e9), earlier=(15e9, 15e9, 15e9))
    )
    pretax = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"
    assert not _held_concepts(_sized(pretax, (15e9, 15e9, 15e9), earlier=(15e9, 15e9, 15e9)))


def test_off_balance_and_cumulative_equity_figures_are_not_bounded_by_assets() -> None:
    assert not _held_concepts(_sized("NotionalAmountOfDerivatives", (80e9, 81e9, 82e9), earlier=(79e9, 80e9, 81e9)))
    deficit = [("Assets", -y, 1e9) for y in (2023, 2024, 2025)]
    deficit += [("RetainedEarningsAccumulatedDeficit", -y, -v) for y, v in ((2023, 8e9), (2024, 8.5e9), (2025, 9e9))]
    older = [("Assets", -y, 1e9) for y in (2022, 2023, 2024)]
    older += [("RetainedEarningsAccumulatedDeficit", -y, -v) for y, v in ((2022, 7.5e9), (2023, 8e9), (2024, 8.5e9))]
    assert not _held_concepts([*_filing(older, accession="earlier"), *_filing(deficit)])


def test_neighbouring_periods_are_drawn_from_five_years_around_a_fact() -> None:
    """A filer's figures from decades ago (a hundredth of today's) never make a recent figure look mis-scaled."""
    old = _filing([("Revenues", y, 1e8) for y in (1995, 1996, 1997)], accession="old")
    for f in old:
        object.__setattr__(f, "filed", date(1998, 2, 1))
    recent = [
        *_filing([("Revenues", y, v) for y, v in ((2022, 9e9), (2023, 10e9), (2024, 11e9))], accession="earlier"),
        *_filing([("Revenues", y, v) for y, v in ((2023, 10e9), (2024, 11e9), (2025, 12e9))]),
    ]
    assert not _held_concepts([*old, *recent])


def test_a_ticker_mapped_to_two_registrants_is_left_out_with_a_warning() -> None:
    adapter = SecEdgarAdapter.__new__(SecEdgarAdapter)
    rows = {str(k): {"cik_str": 1000 + k, "ticker": f"T{k}", "title": f"Co {k}"} for k in range(9000)}
    rows["dup"] = {"cik_str": 99, "ticker": "t1", "title": "Other Co"}
    rows["same"] = {"cik_str": 1002, "ticker": "T2", "title": "Co 2"}
    result = adapter._parse_tickers(rows)
    symbols = [i.symbol for i in result.records if isinstance(i, Instrument)]
    assert "T1" not in symbols
    assert symbols.count("T2") == 1
    assert any("several CIKs" in w for w in result.quality.warnings)
    assert result.quality.passed


# ------------------------------------------------------------------------------------- review round 13 (P1)


def _fact_row(
    accn: str, end: str, val: float, *, filed: str, form: str = "10-Q", start: str | None = None
) -> dict[str, Any]:
    row: dict[str, Any] = {"end": end, "val": val, "accn": accn, "fy": 2026, "fp": "Q2", "form": form, "filed": filed}
    if start is not None:
        row["start"] = start
    return row


async def test_a_later_dated_footnote_fact_or_a_cover_only_amendment_does_not_hide_a_held_column() -> None:
    """The June column of the newest 10-Q is mis-scaled. The same 10-Q also tags one footnote amount dated after the
    quarter, and a cover-only 10-K/A follows a few days later: neither makes the April figures current."""

    def edit(data: dict[str, Any]) -> None:
        for body in data["facts"]["us-gaap"].values():
            for facts in body["units"].values():
                for f in facts:
                    if f["accn"] == NEWEST_10Q and f["end"] == "2026-06-30":
                        f["val"] = f["val"] * 1000
        data["facts"]["us-gaap"]["LossContingencyDamagesAwardedValue"] = {
            "units": {"USD": [_fact_row(NEWEST_10Q, "2026-07-20", 5e8, filed="2026-07-31")]}
        }
        data["facts"]["dei"]["EntityPublicFloat"]["units"]["USD"].append(
            _fact_row("0001018724-26-000030", "2026-06-30", 2.1e12, filed="2026-08-04", form="10-K/A")
        )

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)}, now=datetime(2026, 8, 9, 12, tzinfo=UTC))
    assert str(resp.as_of)[:10] == "2026-04-30"
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE
    assert any("filing of 2026-07-31 are held" in n for n in resp.notes)


def test_the_current_column_is_the_period_a_filing_reports_most() -> None:
    main = [(f"Line{k}", 2025, 1e9 * (k + 1)) for k in range(6)]
    records = [
        *_filing([*main, ("LossContingencyDamagesAwardedValue", 2026, 5e6)]),
        *_filing([("EntityPublicFloat", 2026, 3e9)], accession="cover"),
    ]
    object.__setattr__(records[-1], "taxonomy", "dei")
    columns = sec_scale.current_columns(records)
    assert {records[i].concept for i in columns["a"]} == {c for c, _, _ in main}
    assert "cover" not in columns


def test_changes_oci_and_cash_flow_lines_have_tighter_size_bounds() -> None:
    # clean changes reach 0.34x assets, OCI 0.14x, cash-flow lines 0.96x: a x1000 cell at 1-3x is held
    for concept, values in (
        ("IncreaseDecreaseInAccountsPayable", (1e9, 1.2e9, 15e9)),
        ("OtherComprehensiveIncomeLossNetOfTax", (0.3e9, -0.2e9, 12e9)),
        ("ProceedsFromPaymentsForOtherFinancingActivities", (0.5e9, 0.4e9, 25e9)),
    ):
        earlier = (values[0] * 0.9, values[0], values[1])
        assert (concept, 2025) in _held_concepts(_sized(concept, values, earlier=earlier))
    # a genuine purchase of securities near total assets is served
    purchases = "PaymentsToAcquireAvailableForSaleSecurities"
    assert not _held_concepts(_sized(purchases, (9e9, 9.5e9, 9.6e9), earlier=(8.5e9, 9e9, 9.5e9)))


async def test_impossible_negatives_in_the_newest_filing_are_held() -> None:
    def negate(data: dict[str, Any]) -> None:
        for concept in ("Assets", "CashAndCashEquivalentsAtCarryingValue"):
            for f in data["facts"]["us-gaap"][concept]["units"]["USD"]:
                if f["accn"] == NEWEST_10Q and f["end"] == "2026-06-30":
                    f["val"] = -f["val"]

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(negate)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept in ("Assets", "CashAndCashEquivalentsAtCarryingValue")
    ]
    assert served
    assert all(f.value > 0 for f in served)


def test_a_sign_error_that_breaks_an_identity_is_held_against_its_history() -> None:
    """Income tax = current + deferred. The 2025 deferred line is entered with the wrong sign; it has been an expense
    in every earlier year, and flipping it alone closes the identity."""
    rows = {
        "IncomeTaxExpenseBenefit": (9e9, 10e9, 12e9),
        "CurrentIncomeTaxExpenseBenefit": (7e9, 8e9, 9e9),
        "DeferredIncomeTaxExpenseBenefit": (2e9, 2e9, -3e9),
    }
    newest = _filing([(c, y, v) for c, vs in rows.items() for y, v in zip((2023, 2024, 2025), vs, strict=True)])
    earlier = _filing(
        [(c, y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)],
        accession="earlier",
    )
    records = [*earlier, *newest]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("DeferredIncomeTaxExpenseBenefit", 2025, "a")
    }


def test_learned_signs_prefer_the_assignment_that_closes_exactly() -> None:
    """An unrecognized-tax-benefit rollforward whose settlements line is tiny next to the balance in 2023 and 2024
    closes those years with either sign; only the true sign leaves no residual. Its 2025 cell /1000 is then held."""
    balance = "UnrecognizedTaxBenefits"
    lines = {
        "UnrecognizedTaxBenefitsIncreasesResultingFromCurrentPeriodTaxPositions": (2.0e9, 2.5e9, 3.0e9),
        "UnrecognizedTaxBenefitsIncreasesResultingFromPriorPeriodTaxPositions": (1.0e9, 0.8e9, 1.2e9),
        "UnrecognizedTaxBenefitsDecreasesResultingFromPriorPeriodTaxPositions": (0.5e9, 0.6e9, 0.4e9),
        "UnrecognizedTaxBenefitsDecreasesResultingFromSettlementsWithTaxingAuthorities": (0.05e9, 0.08e9, 2.939e9),
        "UnrecognizedTaxBenefitsReductionsResultingFromLapseOfApplicableStatuteOfLimitations": (0.1e9, 0.12e9, 0.15e9),
    }
    sign = {c: (1.0 if "Increases" in c else -1.0) for c in lines}
    closing = {2022: 16.0e9}
    for k, y in enumerate((2023, 2024, 2025)):
        closing[y] = closing[y - 1] + sum(sign[c] * vs[k] for c, vs in lines.items())
    settle = "UnrecognizedTaxBenefitsDecreasesResultingFromSettlementsWithTaxingAuthorities"

    def filing(years: tuple[int, ...], accession: str, seed: float = 1.0) -> list[FundamentalFact]:
        rows = [(balance, -y, closing[y]) for y in (years[0] - 1, *years)]
        for c, vs in lines.items():
            for y in years:
                v = vs[y - 2023] if y >= 2023 else vs[0] * 0.9
                rows.append((c, y, v * (seed if (c == settle and y == 2025) else 1.0)))
        return _filing(rows, accession=accession)

    closing[2021] = closing[2022] - sum(sign[c] * vs[0] * 0.9 for c, vs in lines.items())
    records = [*filing((2022, 2023, 2024), "earlier"), *filing((2023, 2024, 2025), "a", seed=0.001)]
    held, _ = sec_scale.scale_errors(records)
    assert (settle, 2025, "a") in {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held}


def test_a_small_genuine_line_still_pins_a_mis_scaled_cell() -> None:
    """Apple's FY2025 UTB rollforward: the prior-period decreases line (71M) is 0.3% of the 23.2B balance, so the
    relation closes within the 1% tolerance without it; x1000 it breaks the rollforward, and only rescaling it
    closes it exactly."""
    balance = "UnrecognizedTaxBenefits"
    rows = {
        "UnrecognizedTaxBenefitsIncreasesResultingFromCurrentPeriodTaxPositions": (2628e6, 2542e6, 3795e6),
        "UnrecognizedTaxBenefitsIncreasesResultingFromPriorPeriodTaxPositions": (2044e6, 1727e6, 1971e6),
        "UnrecognizedTaxBenefitsDecreasesResultingFromPriorPeriodTaxPositions": (1463e6, 386e6, 71e6 * 1000),
        "UnrecognizedTaxBenefitsDecreasesResultingFromSettlementsWithTaxingAuthorities": (19e6, 1070e6, 2939e6),
        "UnrecognizedTaxBenefitsReductionsResultingFromLapseOfApplicableStatuteOfLimitations": (494e6, 229e6, 1552e6),
    }
    years = (2023, 2024, 2025)
    balances = {2022: 16758e6, 2023: 19454e6, 2024: 22038e6, 2025: 23242e6}
    facts = [(balance, -y, v) for y, v in balances.items()]
    facts += [(c, y, v) for c, vs in rows.items() for y, v in zip(years, vs, strict=True)]
    earlier = [(balance, -y, v) for y, v in balances.items() if y < 2025] + [(balance, -2021, 15e9)]
    earlier += [(c, y, v) for c, vs in rows.items() for y, v in zip((2023, 2024), vs[:2], strict=True)]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("UnrecognizedTaxBenefitsDecreasesResultingFromPriorPeriodTaxPositions", 2025, "a")
    }


# ------------------------------------------------------------------------------------- review round 14 (P1)


async def test_a_concepts_filter_does_not_bypass_the_checks() -> None:
    """FY2025 income-tax expense x1000 ($19T) is held when only that concept is asked for: the checks need total assets
    and the tax table, which the filter would otherwise remove. The filtered response is then dated by the concept's
    own newest shown column (the Q3-2025 10-Q), not by unrelated concepts of later filings, so it is stale once the
    10-K holding the cell has been out a week."""
    concept = "IncomeTaxExpenseBenefit"
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(
        SecEdgarAdapter,
        request,
        {0: _scale_filing(NEWEST_10K, 1000.0, concept=concept, end="2025-12-31")},
        params={"concepts": concept},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    served = [f for f in resp.records if isinstance(f, FundamentalFact)]
    assert served
    assert {f.concept for f in served} == {concept}
    assert all(abs(f.value) < 1e11 for f in served)
    assert str(resp.as_of)[:10] == "2025-10-31"
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE
    assert any("filing of 2026-02-06 are held" in n for n in resp.notes)
    with pytest.raises(NotFound):
        await _replay(SecEdgarAdapter, request, params={"concepts": "NoSuch"})


async def test_a_filtered_request_for_a_concept_no_longer_reported_is_not_fresh() -> None:
    """Amazon last tagged SalesRevenueNet in 2018: asked for alone, it is as old as that, whatever else was filed."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    with pytest.raises(Stale):
        await _replay(SecEdgarAdapter, request, params={"concepts": "SalesRevenueNet"})


def test_a_young_filers_mis_scaled_current_column_is_held() -> None:
    """A filer with one earlier filing: the newest 10-K's 2025 column is /1000 while its 2024 comparatives are right.
    No neighbouring periods vouch for either filing, but the whole column sits 1000x below the year before."""
    concepts = [f"Line{k}" for k in range(12)]

    def grown(
        k: int, y: int
    ) -> float:  # genuine lines move between years (a column equal to its comparatives is a copy)
        return 1e9 * (k + 1) * (1 + 0.1 * (y - 2023))

    earlier = _filing([(c, y, grown(k, y)) for k, c in enumerate(concepts) for y in (2023, 2024)], accession="old")
    newest = _filing([(c, y, grown(k, y)) for k, c in enumerate(concepts) for y in (2024, 2025)])
    for f in newest:
        if f.period_end.year == 2025:
            object.__setattr__(f, "value", f.value / 1000)
    records = [*earlier, *newest]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].accession, records[i].period_end.year) for i in held} == {("a", 2025)}
    # the same filer on scale: nothing held
    for f in newest:
        if f.period_end.year == 2025:
            object.__setattr__(f, "value", f.value * 1000)
    assert sec_scale.scale_errors(records)[0] == set()


async def test_a_flipped_net_income_row_breaks_the_half_year_sum_and_is_held() -> None:
    def flip(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]:
            if f["accn"] == NEWEST_10Q and f["end"] == "2026-06-30":
                f["val"] = -f["val"]

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(flip)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == "NetIncomeLoss" and f.period_end == date(2026, 6, 30)
    ]
    assert all(f.value > 0 for f in served)


def test_a_filing_that_flips_the_sign_of_reported_periods_is_held() -> None:
    """Amazon's FY2014 10-K reports its 2013-14 quarterly tax expense with the opposite sign to every other filing of
    the same quarters: that filing's values are held; the others stand."""

    def quarters(accession: str, sign: float) -> list[FundamentalFact]:
        out = []
        for q, v in enumerate((18e6, -13e6, 12e6)):
            f = _filing([("IncomeTaxExpenseBenefit", 2013, sign * v)], accession=accession)[0]
            object.__setattr__(f, "period_start", date(2013, 1 + 3 * q, 1))
            object.__setattr__(f, "period_end", date(2013, 3 + 3 * q, 28))
            out.append(f)
        return out

    records = [*quarters("q1", 1.0), *quarters("q2", 1.0), *quarters("k", -1.0)]
    held, _ = sec_scale.scale_errors(records)
    assert {records[i].accession for i in held} == {"k"}


# ------------------------------------------------------------------------------------- review round 15 (P1)


async def test_a_flipped_annual_net_income_breaks_comprehensive_income_and_is_held() -> None:
    """A 10-K has no half-year sum; comprehensive income = net income + OCI (77,670 + 28,264 = 105,934) catches it."""

    def flip(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]:
            if f["accn"] == NEWEST_10K and f["end"] == "2025-12-31" and f.get("start") == "2025-01-01":
                f["val"] = -f["val"]

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(flip)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == "NetIncomeLoss"
        and f.period_end == date(2025, 12, 31)
        and f.period_start == date(2025, 1, 1)
    ]
    assert all(f.value > 0 for f in served)


@pytest.mark.parametrize(
    ("rows", "flipped"),
    [
        (  # change in cash = operating + investing + financing, for a filer with no exchange-rate line
            {
                "CashAndCashEquivalentsPeriodIncreaseDecrease": (2e9, -1e9, 3.61e9),
                "NetCashProvidedByUsedInOperatingActivities": (100e9, 110e9, 117e9),
                "NetCashProvidedByUsedInInvestingActivities": (-20e9, -15e9, -18.81e9),
                "NetCashProvidedByUsedInFinancingActivities": (-78e9, -96e9, -94.58e9),
            },
            "NetCashProvidedByUsedInOperatingActivities",
        ),
        (  # operating income = gross profit - operating expenses
            {
                "GrossProfit": (150e9, 170e9, 225.465e9),
                "OperatingExpenses": (55e9, 60e9, 70.228e9),
                "OperatingIncomeLoss": (95e9, 110e9, 155.237e9),
            },
            "OperatingIncomeLoss",
        ),
    ],
)
def test_a_flipped_headline_total_that_breaks_a_statement_identity_is_held(
    rows: dict[str, tuple[float, float, float]], flipped: str
) -> None:
    years = (2023, 2024, 2025)
    facts = [
        (c, y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (flipped, 2025, "a")
    }


# ------------------------------------------------------------------------------------- review round 16 (P1)


def _three_years(rows: dict[str, tuple[float, float, float]], flipped: str) -> list[FundamentalFact]:
    """A 10-K reporting 2023-2025 (with ``flipped``'s 2025 cell sign-flipped) and last year's 10-K, on scale."""
    years = (2023, 2024, 2025)
    facts = [
        (c, y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    return [*_filing(earlier, accession="earlier"), *_filing(facts)]


def test_a_loosely_closing_relation_does_not_veto_an_exact_sign_repair() -> None:
    """XOM: profit = net income + NCI closes exactly; comprehensive income = net income + total OCI (which includes the
    NCI's share) only within 0.95%. A flipped net income closes the first exactly and is held; the loose relation
    does not save it."""
    rows = {
        "ProfitLoss": (37e9, 34e9, 29.764e9),
        "NetIncomeLoss": (36e9, 33e9, 28.844e9),
        "NetIncomeLossAttributableToNoncontrollingInterest": (1e9, 1e9, 0.92e9),
        "OtherComprehensiveIncomeLossNetOfTax": (-1e9, 2e9, 3.4e9),
        "ComprehensiveIncomeNetOfTax": (35e9, 35e9, 31.938e9),  # 28.844 + 3.4 = 32.244: 0.95% off
    }
    records = _three_years(rows, "NetIncomeLoss")
    held, _ = sec_scale.scale_errors(records)
    assert ("NetIncomeLoss", 2025, "a") in {
        (records[i].concept, records[i].period_end.year, records[i].accession) for i in held
    }


def test_a_banks_flipped_revenue_breaks_interest_plus_noninterest_income() -> None:
    rows = {
        "Revenues": (78e9, 81e9, 85.225e9),
        "InterestIncomeExpenseNet": (48e9, 54e9, 58e9),
        "NoninterestIncome": (30e9, 27e9, 27.225e9),
    }
    records = _three_years(rows, "Revenues")
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("Revenues", 2025, "a")
    }


async def test_a_tax_total_flipped_through_a_whole_10k_is_held() -> None:
    """The sign error carried through every column of the 10-K: the rate reconciliation, whose signs are learned from
    the filing, adapts to it, but total = current + deferred breaks exactly in every year."""
    concept = "IncomeTaxExpenseBenefit"
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _scale_filing(NEWEST_10K, -1.0, concept=concept)})
    served = [
        f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept and f.accession == NEWEST_10K
    ]
    assert all(f.value > 0 for f in served)


# ------------------------------------------------------------------------------------- review round 17 (P1)


@pytest.mark.parametrize("with_temporary_equity", [False, True])
def test_a_flipped_total_equity_breaks_liabilities_plus_equity_and_is_held(with_temporary_equity: bool) -> None:
    """liabilities and equity = liabilities + equity (+ temporary equity, the parent's and the redeemable NCI apart)."""
    rows = {
        "LiabilitiesAndStockholdersEquity": (352e9, 364e9, 359.24e9),
        "Liabilities": (290e9, 308e9, 251.72e9),
        "StockholdersEquity": (62e9, 56e9, 107.52e9),
    }
    if with_temporary_equity:
        rows["Liabilities"] = (288e9, 306e9, 249.72e9)
        rows["TemporaryEquityCarryingAmountAttributableToParent"] = (1.5e9, 1.5e9, 1.5e9)
        rows["RedeemableNoncontrollingInterestEquityCarryingAmount"] = (0.5e9, 0.5e9, 0.5e9)
    years = (2023, 2024, 2025)
    facts = [
        (c, -y, v * (-1 if (c == "StockholdersEquity" and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, -y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("StockholdersEquity", 2025, "a")
    }


# ------------------------------------------------------------------------------------- review round 18 (P1)


async def test_a_flipped_equity_breaks_its_components_even_without_total_liabilities() -> None:
    """AMZN tags no total liabilities, but equity = common stock + paid-in capital - treasury stock + AOCI + retained
    earnings (0.113 + 149.619 - 7.837 + 66.287 + 343.438 = 551.620, $B) catches a flipped total."""

    def flip(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"]["StockholdersEquity"]["units"]["USD"]:
            if f["accn"] == NEWEST_10Q and f["end"] == "2026-06-30":
                f["val"] = -f["val"]

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(flip)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == "StockholdersEquity" and f.period_end == date(2026, 6, 30)
    ]
    assert all(f.value > 0 for f in served)


def test_a_filer_reporting_treasury_stock_as_a_negative_amount_is_not_held() -> None:
    """GE tags treasury stock as a negative amount, so equity = capital + treasury + AOCI + retained earnings closes
    exactly only under that convention: it vetoes flipping the treasury line, and nothing is held."""
    rows = {
        "StockholdersEquity": (34e9, 35e9, 35.161e9),
        "CommonStockValue": (0.702e9, 0.702e9, 0.702e9),
        "AdditionalPaidInCapital": (34.1e9, 34.2e9, 34.345e9),
        "TreasuryStockValue": (-83.4e9, -83.3e9, -83.328e9),
        "AccumulatedOtherComprehensiveIncomeLossNetOfTax": (-13.7e9, -13.6e9, -13.485e9),
        "RetainedEarningsAccumulatedDeficit": (96.298e9, 96.998e9, 96.927e9),
    }
    years = (2023, 2024, 2025)
    facts = [(c, -y, v) for c, vs in rows.items() for y, v in zip(years, vs, strict=True)]
    earlier = [
        (c, -y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    assert sec_scale.scale_errors(records)[0] == set()


# ------------------------------------------------------------------------------------- review round 19 (P1)


async def test_a_flipped_aoci_breaks_the_equity_components_and_is_held() -> None:
    """No calibration filer tags AOCI with the opposite sign (that convention closes 1 clean instance of 1,741), so it
    no longer vetoes the repair: AMZN's June AOCI (+66.29B) entered as -66.29B breaks equity = capital + AOCI + ..."""

    def flip(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"]["AccumulatedOtherComprehensiveIncomeLossNetOfTax"]["units"]["USD"]:
            if f["accn"] == NEWEST_10Q and f["end"] == "2026-06-30":
                f["val"] = -f["val"]

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(flip)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == "AccumulatedOtherComprehensiveIncomeLossNetOfTax"
        and f.period_end == date(2026, 6, 30)
    ]
    assert all(f.value > 0 for f in served)


async def test_a_flipped_trailing_twelve_month_cell_is_held() -> None:
    """TTM net income = FY2025 + H1-2026 - H1-2025 (77,670 + 92,902 - 35,291 = 135,281, $M), all in the response."""

    def flip(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]:
            if f["accn"] == NEWEST_10Q and f.get("start") == "2025-07-01" and f["end"] == "2026-06-30":
                f["val"] = -f["val"]

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(flip)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == "NetIncomeLoss"
        and f.period_start == date(2025, 7, 1)
        and f.period_end == date(2026, 6, 30)
    ]
    assert all(f.value > 0 for f in served)


# ------------------------------------------------------------------------------------- review round 20 (P1)


@pytest.mark.parametrize(
    "flipped", ["RetainedEarningsAccumulatedDeficit", "AccumulatedOtherComprehensiveIncomeLossNetOfTax"]
)
def test_equity_components_hold_for_a_filer_without_a_paid_in_capital_line(flipped: str) -> None:
    """XOM tags no-par common stock including paid-in capital as common stock alone: equity = common stock + retained
    earnings + AOCI - treasury stock still closes exactly, and catches a flipped component."""
    rows = {
        "StockholdersEquity": (204e9, 260e9, 255.746e9),
        "CommonStockValue": (17e9, 46e9, 46.426e9),
        "RetainedEarningsAccumulatedDeficit": (432e9, 470e9, 482.344e9),
        "AccumulatedOtherComprehensiveIncomeLossNetOfTax": (-14e9, -12e9, -11.098e9),
        "TreasuryStockValue": (231e9, 244e9, 261.926e9),
    }
    years = (2023, 2024, 2025)
    facts = [
        (c, -y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, -y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (flipped, 2025, "a")
    }


def test_cost_of_revenue_and_common_stock_cannot_be_negative() -> None:
    for concept in ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CommonStockValue"):
        records = _filing([(concept, 2025, -5e9)])
        held, _ = sec_scale.scale_errors(records)
        assert held == {0}


# ------------------------------------------------------------------------------------- review round 21 (P1)

_BANK_PRETAX = "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest"


@pytest.mark.parametrize(
    "flipped",
    [
        "RevenuesNetOfInterestExpense",
        "InterestIncomeExpenseNet",
        "NoninterestIncome",
        "ProvisionForLoanLeaseAndOtherLosses",
        "InterestIncomeExpenseAfterProvisionForLoanLoss",
        _BANK_PRETAX,
    ],
)
def test_a_flipped_bank_income_statement_line_is_held(flipped: str) -> None:
    """A bank that tags its total as net revenue: net revenue = net interest income + noninterest income, pre-tax =
    net revenue - provision - noninterest expense and net interest income after the provision all close exactly, so
    a line entered with the wrong sign is held."""
    rows = {  # synthetic round figures, not any bank's
        "InterestIncomeExpenseNet": (46e9, 48e9, 50e9),
        "NoninterestIncome": (50e9, 53e9, 56e9),
        "RevenuesNetOfInterestExpense": (96e9, 101e9, 106e9),
        "ProvisionForLoanLeaseAndOtherLosses": (4e9, 6e9, 5e9),
        "InterestIncomeExpenseAfterProvisionForLoanLoss": (42e9, 42e9, 45e9),
        "NoninterestExpense": (50e9, 52e9, 54e9),
        _BANK_PRETAX: (42e9, 43e9, 47e9),
    }
    years = (2023, 2024, 2025)
    facts = [
        (c, y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (flipped, 2025, "a")
    }


@pytest.mark.parametrize("convention", [False, True])
def test_comprehensive_income_including_nci_is_checked_from_its_parts(convention: bool) -> None:
    """Without a ProfitLoss line, comprehensive income including NCI = net income + the NCI's share + the parent's and
    the NCI's OCI. A flipped total is held; a filing that tags the NCI's OCI with the opposite sign (C, 2011-14) is a
    convention, not an error, and nothing is held."""
    nci_oci = (-0.5e9, 0.4e9, 0.6e9)
    rows = {
        "NetIncomeLoss": (14e9, 15e9, 17e9),
        "NetIncomeLossAttributableToNoncontrollingInterest": (0.1e9, 0.2e9, 0.15e9),
        "OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToParent": (1.2e9, -2.4e9, 1.6e9),
        "OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToNoncontrollingInterest": tuple(
            -v if convention else v for v in nci_oci
        ),
        "ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest": tuple(
            a + b + c + d
            for a, b, c, d in zip(
                (14e9, 15e9, 17e9), (0.1e9, 0.2e9, 0.15e9), (1.2e9, -2.4e9, 1.6e9), nci_oci, strict=True
            )
        ),
    }
    total = "ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest"
    years = (2023, 2024, 2025)
    facts = [
        (c, y, v * (-1 if (c == total and y == 2025 and not convention) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    records = _filing(facts)
    held, _ = sec_scale.scale_errors(records)
    expected = set() if convention else {(total, 2025)}
    assert {(records[i].concept, records[i].period_end.year) for i in held} == expected


def test_noninterest_expense_cannot_be_negative() -> None:
    records = _filing([("NoninterestExpense", 2025, -54e9)])
    held, _ = sec_scale.scale_errors(records)
    assert held == {0}


# ------------------------------------------------------------------------------------- review round 22 (P1)


@pytest.mark.parametrize(
    "flipped", ["InterestAndDividendIncomeOperating", "InterestExpense", "InterestIncomeExpenseNet"]
)
def test_a_banks_flipped_interest_line_breaks_net_interest_income(flipped: str) -> None:
    """Net interest income = interest income - interest expense closes exactly at every bank, so a flipped gross
    interest line (or the net) is held."""
    rows = {  # synthetic round figures, not any bank's
        "InterestAndDividendIncomeOperating": (90e9, 95e9, 100e9),
        "InterestExpense": (44e9, 47e9, 50e9),
        "InterestIncomeExpenseNet": (46e9, 48e9, 50e9),
    }
    years = (2023, 2024, 2025)
    facts = [
        (c, y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (flipped, 2025, "a")
    }


@pytest.mark.parametrize(
    "flipped", ["RetainedEarningsAccumulatedDeficit", "AccumulatedOtherComprehensiveIncomeLossNetOfTax"]
)
def test_equity_components_count_preferred_stock_tagged_with_its_paid_in_capital(flipped: str) -> None:
    """JPM tags preferred stock including its paid-in capital under its own tag: equity = preferred + common +
    paid-in capital + retained earnings + AOCI - treasury closes with it, and catches a flipped component."""
    rows = {  # synthetic round figures, not any bank's
        "StockholdersEquity": (330e9, 350e9, 373e9),
        "PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount": (27e9, 20e9, 20e9),
        "CommonStockValue": (4e9, 4e9, 4e9),
        "AdditionalPaidInCapital": (90e9, 90e9, 90e9),
        "RetainedEarningsAccumulatedDeficit": (380e9, 410e9, 445e9),
        "AccumulatedOtherComprehensiveIncomeLossNetOfTax": (-11e9, -10e9, -8e9),
        "TreasuryStockValue": (160e9, 164e9, 178e9),
    }
    years = (2023, 2024, 2025)
    facts = [
        (c, -y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, -y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (flipped, 2025, "a")
    }


@pytest.mark.parametrize(
    "concept",
    [
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "RetainedEarningsAccumulatedDeficit",
        "AccumulatedOtherComprehensiveIncomeLossNetOfTax",
    ],
)
def test_an_equity_balance_reported_with_the_opposite_sign_by_a_later_filing_is_held(concept: str) -> None:
    """A 10-K that flips its whole equity row restates earlier year-ends with the opposite sign to the filings that
    reported them: those cells are held, the earlier filings stand."""
    values = {2021: 60e9, 2022: 50e9, 2023: 62e9, 2024: 57e9}
    e1 = _filing([(concept, -y, values[y]) for y in (2021, 2022)], accession="e1")
    e2 = _filing([(concept, -y, values[y]) for y in (2021, 2022, 2023)], accession="e2")
    e3 = _filing([(concept, -y, values[y]) for y in (2022, 2023)], accession="e3")
    newest = _filing([(concept, -y, -values[y]) for y in (2022, 2023, 2024)], accession="a")
    records = [*e1, *e2, *e3, *newest]
    held, _ = sec_scale.scale_errors(records)
    held_cells = {(records[i].period_end.year, records[i].accession) for i in held}
    assert {(2022, "a"), (2023, "a")} <= held_cells
    assert all(acc == "a" for _, acc in held_cells)


def test_a_banks_interest_income_cannot_be_negative() -> None:
    for concept in ("InterestAndDividendIncomeOperating", "InterestIncomeOperating"):
        records = _filing([(concept, 2025, -50e9)])
        held, _ = sec_scale.scale_errors(records)
        assert held == {0}


# ------------------------------------------------------------------------------------- review round 23 (P1)


@pytest.mark.parametrize("discontinued", [True, False])
def test_a_flipped_parent_income_from_continuing_operations_is_held(discontinued: bool) -> None:
    """Where the filer also tags continuing operations including the NCI (C, GE, MMM), the parent's line is in no
    pre-tax identity; net income = continuing + discontinued operations and continuing including the NCI = the parent's
    share + the NCI's share close exactly, so a flipped parent line is held."""
    rows = {  # synthetic round figures, not any filer's
        "IncomeLossFromContinuingOperations": (14e9, 15e9, 16e9),
        "NetIncomeLossAttributableToNoncontrollingInterest": (1e8, 2e8, 3e8),
        "IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest": (
            14.1e9,
            15.2e9,
            16.3e9,
        ),
        "NetIncomeLoss": (13.9e9, 14.8e9, 15.7e9) if discontinued else (14e9, 15e9, 16e9),
    }
    if discontinued:
        rows["IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity"] = (-1e8, -2e8, -3e8)
    flipped = "IncomeLossFromContinuingOperations"
    years = (2023, 2024, 2025)
    facts = [
        (c, y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (flipped, 2025, "a")
    }


def test_a_flipped_net_interest_income_after_a_cecl_era_provision_is_held() -> None:
    """Since CECL, C tags its loans' provision as their credit-loss expense: net interest income after the provision =
    net interest income - that expense closes exactly, so a flipped after-provision line is held."""
    rows = {  # synthetic round figures, not any bank's
        "InterestIncomeExpenseNet": (54e9, 55e9, 56e9),
        "FinancingReceivableExcludingAccruedInterestCreditLossExpenseReversal": (6e9, 7e9, 8e9),
        "InterestIncomeExpenseAfterProvisionForLoanLoss": (48e9, 48e9, 48e9),
    }
    flipped = "InterestIncomeExpenseAfterProvisionForLoanLoss"
    years = (2023, 2024, 2025)
    facts = [
        (c, y, v * (-1 if (c == flipped and y == 2025) else 1))
        for c, vs in rows.items()
        for y, v in zip(years, vs, strict=True)
    ]
    earlier = [
        (c, y, v) for c, vs in rows.items() for y, v in zip((2022, 2023, 2024), (vs[0], vs[0], vs[1]), strict=True)
    ]
    records = [*_filing(earlier, accession="earlier"), *_filing(facts)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (flipped, 2025, "a")
    }


# ------------------------------------------------------------------------------------- review round 24 (P1)


def _cut_at(cut: int) -> Mutator:
    def apply(body: str) -> str:
        return body[:cut]

    return apply


async def test_a_truncated_treasury_file_is_refused_at_every_cut() -> None:
    """A body cut off anywhere (between rows, losing the year's oldest days, or inside a row, leaving a short row or a
    number cut short such as "4." for 4.45) is refused as an outage, never served as a fresh but partial or wrong
    curve."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    body = Cassette.load(CASSETTES / TreasuryAdapter.name / cassette_name(request)).interactions[0].body
    lines = body.split("\n")
    start = len("\n".join(lines[: QA_CONTEXT + 2]))  # enough rows that no previous-year context file is fetched
    cuts = [*range(start, len(body) - 1, 11), len(body) - 1, len(body) - 3]
    for cut in cuts:
        with pytest.raises(ProviderDown, match="truncated"):
            await _replay(TreasuryAdapter, request, {0: _cut_at(cut)})
    resp = await _replay(TreasuryAdapter, request)  # the whole body is served
    assert resp.records


@pytest.mark.parametrize("factor", [1000.0, 0.001, 3.0, 1 / 3])
@pytest.mark.parametrize(("ticker", "symbols"), [("PF_XBTUSD", None), ("PI_XBTUSD", "BTC/USD:BTC,ETH/USD:ETH")])
async def test_a_mis_scaled_24h_volume_breaks_the_quote_volume_and_is_quarantined(
    factor: float, ticker: str, symbols: str | None
) -> None:
    """A linear perpetual's quote volume is its contract volume x the 24h VWAP, an inverse one's is its contract volume;
    a contract volume off by any factor breaks that and is quarantined, while the clean ticker's volume is served."""

    def seed(t: dict[str, Any]) -> None:
        t["vol24h"] *= factor

    clean = await _derivatives(lambda _t: None, ticker, symbols)
    assert any(
        isinstance(m, CryptoDerivativeMetric) and m.symbol.startswith("BTC") and m.metric == "volume_24h"
        for m in clean.records
    )
    resp = await _derivatives(seed, ticker, symbols)
    volumes = [m for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.metric == "volume_24h"]
    held = [m for m in resp.quarantined if isinstance(m, CryptoDerivativeMetric) and m.metric == "volume_24h"]
    assert len(held) == 1
    assert held[0].symbol.startswith("BTC")
    assert not any(m.symbol == held[0].symbol for m in volumes)
    assert (
        len(volumes)
        == sum(1 for m in clean.records if isinstance(m, CryptoDerivativeMetric) and m.metric == "volume_24h") - 1
    )


def _with_units(records: list[FundamentalFact]) -> list[FundamentalFact]:
    units = {"EarningsPerShare": "USD/shares", "WeightedAverageNumberOf": "shares"}
    return [
        r.model_copy(update={"unit": next((u for p, u in units.items() if r.concept.startswith(p)), r.unit)})
        for r in records
    ]


def _seeded(
    rows: Mapping[str, Sequence[float]],
    seeded: str | set[str],
    factor: float,
    years: tuple[int, ...],
    *,
    instants: bool | None = None,
) -> list[FundamentalFact]:
    """Filing "a" reports the last three years (the newest, for the seeded concepts, times factor); filing "earlier"
    the years before; instants (cash, unless ``instants`` says) are given as negative years, as _filing reads them."""
    newest = years[-1]
    picked = {seeded} if isinstance(seeded, str) else seeded
    sign = -1 if (instants if instants is not None else any(c.startswith("Cash") for c in rows)) else 1
    facts = [
        (c, sign * y, v * (factor if (c in picked and y == newest) else 1))
        for c, vs in rows.items()
        for y, v in zip(years[-3:], vs[-3:], strict=True)
    ]
    earlier = [(c, sign * y, v) for c, vs in rows.items() for y, v in zip(years[:-1], vs[:-1], strict=True)]
    return _with_units([*_filing(earlier, accession="earlier"), *_filing(facts)])


@pytest.mark.parametrize("factor", [10.0, 0.1, 100.0, 0.01])
def test_a_slipped_decimal_that_breaks_an_exact_identity_is_held(factor: float) -> None:
    """Revenue - costs = pre-tax income closes exactly; a revenue typed 10x or 100x off breaks it, no power-of-1000
    rescale or sign flip repairs it, and rescaling the one fact by its slip does: that fact is held, and nothing
    else."""
    rows = {  # synthetic round figures, not any filer's
        "Revenues": (80e9, 84e9, 88e9, 90e9, 85e9),
        "CostsAndExpenses": (72e9, 75e9, 79e9, 82e9, 78e9),
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": (
            8e9,
            9e9,
            9e9,
            8e9,
            7e9,
        ),
    }
    records = _seeded(rows, "Revenues", factor, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("Revenues", 2025, "a")
    }


@pytest.mark.parametrize(
    ("seeded", "factor"),
    [
        ("EarningsPerShareDiluted", 10.0),
        ("EarningsPerShareDiluted", 0.1),
        ("EarningsPerShareDiluted", 100.0),
        ("WeightedAverageNumberOfDilutedSharesOutstanding", 10.0),
        ("WeightedAverageNumberOfDilutedSharesOutstanding", 0.1),
    ],
)
def test_eps_or_shares_a_decimal_off_net_income_is_held(seeded: str, factor: float) -> None:
    """EPS x weighted shares = net income at the filer's own level (stock splits move EPS and shares together); a
    product a power of 10 or 100 from that level holds the term that sits that far from its own history."""
    shares = (1.00e9, 0.99e9, 0.98e9, 0.97e9, 0.96e9)
    income = (10e9, 11e9, 12e9, 13e9, 14e9)
    rows = {
        "NetIncomeLoss": income,
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
    }
    records = _seeded(rows, seeded, factor, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (seeded, 2025, "a")
    }
    clean, _ = sec_scale.scale_errors(_seeded(rows, seeded, 1.0, (2021, 2022, 2023, 2024, 2025)))
    assert not clean


@pytest.mark.parametrize("factor", [10.0, 0.1])
def test_a_small_eps_a_decimal_off_net_income_is_held(factor: float) -> None:
    """EPS of a few dimes, slipped a decimal to a few cents (or to dollars), is still held: cents rounding moves the
    level by far less than a power of 10."""
    shares = (3.20e9, 3.21e9, 3.22e9, 3.23e9, 3.24e9)
    income = (0.9e9, 1.1e9, 1.0e9, 1.2e9, 1.0e9)
    rows = {
        "NetIncomeLoss": income,
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
    }
    records = _seeded(rows, "EarningsPerShareDiluted", factor, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("EarningsPerShareDiluted", 2025, "a")
    }


def test_a_stock_split_moves_eps_and_shares_together_and_holds_nothing() -> None:
    """A 10-for-1 split in the newest year, the newest filing restating its comparatives with it as genuine filings
    do: EPS and shares both move a power of 10 from the earlier filing's, but their product still matches net income
    and the filing's own columns agree, so nothing is held. (A split keyed into the current column alone is held:
    test_a_split_keyed_into_the_current_column_alone_is_held.)"""
    years = (2021, 2022, 2023, 2024, 2025)
    income = (10e9, 11e9, 12e9, 13e9, 14e9)
    before = (1.00e9, 0.99e9, 0.98e9, 0.97e9)
    after = (9.8e9, 9.7e9, 9.6e9)

    def rows(shares: Sequence[float], picked: Sequence[int]) -> list[tuple[str, int, float]]:
        out = []
        for y, n, s in zip(picked, (income[years.index(y)] for y in picked), shares, strict=True):
            out += [
                ("NetIncomeLoss", y, n),
                ("WeightedAverageNumberOfDilutedSharesOutstanding", y, s),
                ("EarningsPerShareDiluted", y, round(n / s, 2)),
            ]
        return out

    records = _with_units([*_filing(rows(before, years[:4]), accession="earlier"), *_filing(rows(after, years[2:]))])
    held, _ = sec_scale.scale_errors(records)
    assert not held


@pytest.mark.parametrize(("newest", "factor"), [(1.0e9, 1.0), (15e9, 10.0), (15e9, 0.1)])
def test_eps_is_weighed_against_income_to_common_stock_where_tagged(newest: float, factor: float) -> None:
    """A bank whose preferred dividends take nearly all of a lean year's net income (as at BAC in 2011, $0.01 a share
    on $1.4bn): EPS x shares sits a power of 10 under net income but matches income available to common stock, so
    nothing is held; in an ordinary year, EPS a decimal off that income still is."""
    shares = (10e9, 10e9, 10e9, 10e9, 10e9)
    income = (14e9, 15e9, 16e9, 15e9, newest)  # synthetic round figures, not any filer's
    to_common = tuple(n - 0.9e9 for n in income)
    rows = {
        "NetIncomeLoss": income,
        "NetIncomeLossAvailableToCommonStockholdersBasic": to_common,
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(to_common, shares, strict=True)),
    }
    records = _seeded(rows, "EarningsPerShareDiluted", factor, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    want = set() if factor == 1.0 else {("EarningsPerShareDiluted", 2025, "a")}
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == want


def test_one_eps_slipped_beside_a_fast_growers_genuine_statement_is_held_not_the_statement() -> None:
    """Diluted EPS a tenth of its value in a year whose genuine income statement grew 10^0.6 (as AMZN's 2026 income
    sits 10^0.5-0.7 above its history): the diluted ratio slips by 10 and the statement sits within 10^0.5 of a step
    above its history, as a statement keyed 10x off would, but basic EPS and shares agree with the same income, so the
    income did not move: diluted EPS is held and the statement served."""
    income = (10e9, 11e9, 12e9, 13e9, 13e9 * 10**0.6)  # synthetic round figures, not any filer's
    shares = (1.0e9, 1.0e9, 1.0e9, 1.0e9, 1.0e9)
    rows = {
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            n * 1.25 for n in income
        ),
        "IncomeTaxExpenseBenefit": tuple(n * 0.25 for n in income),
        "NetIncomeLoss": income,
        "WeightedAverageNumberOfSharesOutstandingBasic": shares,
        "WeightedAverageNumberOfDilutedSharesOutstanding": tuple(s * 1.01 for s in shares),
        "EarningsPerShareBasic": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
        "EarningsPerShareDiluted": tuple(round(n / s / 1.01, 2) for n, s in zip(income, shares, strict=True)),
    }
    records = _seeded({**rows, **_genuine_lines()}, "EarningsPerShareDiluted", 0.1, _YEARS)
    held, _ = sec_scale.scale_errors(records)
    got = {(records[i].concept, records[i].period_end.year) for i in held}
    assert ("EarningsPerShareDiluted", 2025) in got
    assert not got & {(c, 2025) for c in ("NetIncomeLoss", "IncomeTaxExpenseBenefit", "EarningsPerShareBasic")}


@pytest.mark.parametrize("factor", [10.0, 0.1])
def test_eps_slipped_with_a_held_net_income_is_weighed_against_it_not_income_to_common(factor: float) -> None:
    """Net income and EPS keyed in the same wrong unit beside a genuine income to common stock (GOOGL 2026, a tenth of
    their value beside $174.7B to common), where the relation passes have already held net income and income to common
    (a relation the two share breaks). EPS x shares matches the held net income, not income to common, so the ratio
    pass weighs EPS against the held net income and holds it with it."""
    shares = (10e9, 10e9, 10e9, 10e9, 10e9)
    income = (14e9, 15e9, 16e9, 15e9, 17e9)  # synthetic round figures, not any filer's
    to_common = tuple(n - 0.1e9 for n in income)
    rows = {
        "NetIncomeLoss": income,
        "NetIncomeLossAvailableToCommonStockholdersBasic": to_common,
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(to_common, shares, strict=True)),
    }
    records = _seeded(rows, {"NetIncomeLoss", "EarningsPerShareDiluted"}, factor, (2021, 2022, 2023, 2024, 2025))
    logs = [math.log10(abs(f.value)) if f.value else None for f in records]
    by_period: dict[tuple[str, str, int | None, date], list[int]] = {}
    for i, f in enumerate(records):
        by_period.setdefault((f.concept, f.unit, sec_scale._duration(f), f.period_end), []).append(i)
    neighbours = sec_scale._Neighbours(records, logs, by_period)

    def newest(concept: str) -> int:
        return next(i for i, f in enumerate(records) if f.concept == concept and f.period_end.year == 2025)

    held = {newest("NetIncomeLoss"), newest("NetIncomeLossAvailableToCommonStockholdersBasic")}
    out = sec_scale._ratio_errors(records, held, neighbours)
    assert {(records[i].concept, records[i].period_end.year) for i in out} == {("EarningsPerShareDiluted", 2025)}


@pytest.mark.parametrize("factor", [10.0, 0.1])
@pytest.mark.parametrize(
    "total",
    [
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
    ],
)
@pytest.mark.parametrize("restricted_newest", [1e9, 31e9])
def test_cash_a_decimal_off_cash_including_restricted_cash_is_held(
    factor: float, total: str, restricted_newest: float
) -> None:
    """Cash is nearly all of cash including restricted cash (under either total's tag); cash a power of 10 off that
    share is held, even where restricted cash has grown to a third of the total in the newest period (as Meta's did)."""
    rows = {
        "CashAndCashEquivalentsAtCarryingValue": (70e9, 78e9, 86e9, 73e9, 66e9),
        total: (71e9, 79e9, 87e9, 74e9, 66e9 + restricted_newest),
    }
    records = _seeded(rows, "CashAndCashEquivalentsAtCarryingValue", factor, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("CashAndCashEquivalentsAtCarryingValue", 2025, "a")
    }


# ------------------------------------------------------------------------------------- review round 25 (P1)


@pytest.mark.parametrize("factor", [10.0, 0.1, 100.0, 0.01])
def test_totals_slipped_a_decimal_together_are_held(factor: float) -> None:
    """Assets and liabilities-and-equity a decimal off together still equal each other, but each breaks its own
    statement identity (current + noncurrent assets; liabilities + equity): the pair is held, and nothing else."""
    rows = {  # synthetic round figures, not any filer's
        "AssetsCurrent": (130e9, 140e9, 145e9, 150e9, 152e9),
        "AssetsNoncurrent": (220e9, 225e9, 228e9, 230e9, 231e9),
        "Assets": (350e9, 365e9, 373e9, 380e9, 383e9),
        "Liabilities": (260e9, 270e9, 272e9, 276e9, 276e9),
        "StockholdersEquity": (90e9, 95e9, 101e9, 104e9, 107e9),
        "LiabilitiesAndStockholdersEquity": (350e9, 365e9, 373e9, 380e9, 383e9),
    }
    seeded = {"Assets", "LiabilitiesAndStockholdersEquity"}
    records = _seeded(rows, seeded, factor, (2021, 2022, 2023, 2024, 2025), instants=True)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in seeded
    }
    clean, _ = sec_scale.scale_errors(_seeded(rows, seeded, 1.0, (2021, 2022, 2023, 2024, 2025), instants=True))
    assert not clean


@pytest.mark.parametrize("factor", [10.0, 0.1])
def test_net_income_and_eps_slipped_together_are_both_held(factor: float) -> None:
    """Net income a decimal off breaks pre-tax income - tax = net income and is held; EPS slipped with it still matches
    it, and so moved with it: EPS, far from its own history, is held too, while the share count is not."""
    shares = (1.00e9, 0.99e9, 0.98e9, 0.97e9, 0.96e9)
    income = (10e9, 11e9, 12e9, 13e9, 14e9)
    rows = {
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            n + t for n, t in zip(income, (2e9, 2e9, 3e9, 3e9, 3e9), strict=True)
        ),
        "IncomeTaxExpenseBenefit": (2e9, 2e9, 3e9, 3e9, 3e9),
        "NetIncomeLoss": income,
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
    }
    seeded = {"NetIncomeLoss", "EarningsPerShareDiluted"}
    records = _seeded(rows, seeded, factor, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in seeded
    }


@pytest.mark.parametrize("factor", [10.0, 0.1, 100.0, 0.01])
def test_a_column_keyed_a_decimal_off_is_held_whole(factor: float) -> None:
    """Every currency fact of the newest column 10x or 100x off its history (the statement keyed in the wrong unit,
    so its identities still close): the column is held whole, and nothing of the earlier columns."""
    base = {  # synthetic figures, not any filer's: a dozen unrelated lines, so no identity sees the slip
        f"Line{k:02d}": tuple((1 + 0.1 * k) * 1e9 * (1.03**y) for y in range(5)) for k in range(12)
    }
    records = _seeded(base, set(base), factor, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in base
    }
    clean, _ = sec_scale.scale_errors(_seeded(base, set(base), 1.0, (2021, 2022, 2023, 2024, 2025)))
    assert not clean


@pytest.mark.parametrize("factor", [0.1, 0.01])
def test_twin_totals_a_decimal_off_their_own_part_are_held(factor: float) -> None:
    """With no total liabilities or noncurrent assets tagged (as Amazon), assets and liabilities-and-equity slipped
    together equal each other and break no identity; but current assets now exceed twice the total: both are held."""
    rows = {  # synthetic round figures, not any filer's
        "AssetsCurrent": (130e9, 140e9, 145e9, 150e9, 152e9),
        "Assets": (350e9, 365e9, 373e9, 380e9, 383e9),
        "LiabilitiesAndStockholdersEquity": (350e9, 365e9, 373e9, 380e9, 383e9),
    }
    seeded = {"Assets", "LiabilitiesAndStockholdersEquity"}
    records = _seeded(rows, seeded, factor, (2021, 2022, 2023, 2024, 2025), instants=True)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in seeded
    }


def test_a_cost_of_revenue_a_decimal_over_its_total_is_held() -> None:
    """Cost of revenue is a never-negative part of costs and expenses; ten times over it, the cost is held."""
    rows = {
        "CostsAndExpenses": (72e9, 75e9, 79e9, 82e9, 78e9),
        "CostOfRevenue": (40e9, 42e9, 44e9, 45e9, 43e9),
    }
    records = _seeded(rows, "CostOfRevenue", 10.0, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        ("CostOfRevenue", 2025, "a")
    }


def test_net_income_and_both_eps_slipped_together_are_all_held() -> None:
    """Net income and both EPS a decimal off: net income breaks its identity, diluted EPS moved with it, and basic
    EPS sits with diluted EPS (within 10^0.3 of it in clean data), so all three are held; shares are not."""
    shares = (1.00e9, 0.99e9, 0.98e9, 0.97e9, 0.96e9)
    income = (10e9, 11e9, 12e9, 13e9, 14e9)
    eps = tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True))
    rows = {
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            n + 3e9 for n in income
        ),
        "IncomeTaxExpenseBenefit": (3e9, 3e9, 3e9, 3e9, 3e9),
        "NetIncomeLoss": income,
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": eps,
        "EarningsPerShareBasic": tuple(e + 0.01 for e in eps),
        # the rest of the statement, so three held facts are not most of the column
        **{f"Line{k:02d}": tuple((1 + 0.1 * k) * 1e9 * (1.03**y) for y in range(5)) for k in range(6)},
    }
    seeded = {"NetIncomeLoss", "EarningsPerShareDiluted", "EarningsPerShareBasic"}
    records = _seeded(rows, seeded, 0.1, (2021, 2022, 2023, 2024, 2025))
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in seeded
    }


def test_flows_keyed_a_decimal_off_beside_genuine_balances_are_held() -> None:
    """The newest year's flows 10x off while its balances are genuine: flows and balances are separate columns (the
    statements are keyed apart), so the flow column is held whole and the balances are served."""
    flows = {f"Flow{k:02d}": tuple((1 + 0.1 * k) * 1e9 * (1.03**y) for y in range(5)) for k in range(12)}
    balances = {f"Balance{k:02d}": tuple((2 + 0.1 * k) * 1e9 * (1.02**y) for y in range(5)) for k in range(12)}
    years = (2021, 2022, 2023, 2024, 2025)
    records = [*_seeded(flows, set(flows), 10.0, years), *_seeded(balances, set(), 1.0, years, instants=True)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in flows
    }


@pytest.mark.parametrize("factor", [10.0, 0.1])
def test_a_fast_growers_statement_keyed_a_decimal_off_is_held_by_its_eps(factor: float) -> None:
    """A fast grower's genuine flows already sit 10^0.4 above their neighbours, so a statement keyed 10x off misses the
    tight column rule; but EPS x shares no longer matches net income (whose identity still closes, as every line moved
    together), and the flow column sits about that step off: the column is held (its EPS and shares with it, as a
    mostly held column is held whole)."""
    years = (2021, 2022, 2023, 2024, 2025)
    grow = [10 ** (0.15 * y) for y in range(5)]
    income = tuple(10e9 * g for g in grow)
    shares = (1.0e9,) * 5
    flows = {
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            n * 1.25 for n in income
        ),
        "IncomeTaxExpenseBenefit": tuple(n * 0.25 for n in income),
        "NetIncomeLoss": income,
        **{f"Flow{k:02d}": tuple((1 + 0.1 * k) * 1e9 * g for g in grow) for k in range(12)},
    }
    per_share = {
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
    }
    records = [*_seeded(flows, set(flows), factor, years), *_seeded(per_share, set(), 1.0, years)]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in (*flows, *per_share)
    }


# --- P1 review round 26: statements inside a genuine column, breaks by any factor, curve shape, wicks ---------------


_YEARS = (2021, 2022, 2023, 2024, 2025)


def _genuine_lines(count: int = 12) -> dict[str, tuple[float, ...]]:
    """Footnote lines in no relation, steady across the years: the rest of the newest filing's flow column."""
    return {f"Note{k:02d}": tuple((1 + 0.1 * k) * 1e9 * 1.03**y for y in range(5)) for k in range(count)}


@pytest.mark.parametrize("factor", [10.0, 0.1, 100.0])
def test_an_income_statement_slipped_inside_a_genuine_column_is_held_not_its_eps(factor: float) -> None:
    """The income statement keyed 10x or 100x off while the rest of its flow column (footnotes) is genuine: the column's
    median does not move, net income's identity closes (every line moved together), and EPS x shares no longer matches
    net income. The statement is held, not the genuine EPS and share count the ratio would otherwise blame."""
    income = (10e9, 11e9, 12e9, 13e9, 14e9)  # synthetic round figures, not any filer's
    statement = {
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            n * 1.25 for n in income
        ),
        "IncomeTaxExpenseBenefit": tuple(n * 0.25 for n in income),
        "NetIncomeLoss": income,
    }
    shares = (1.0e9,) * 5
    per_share = {
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
    }
    records = [
        *_seeded(statement, set(statement), factor, _YEARS),
        *_seeded({**per_share, **_genuine_lines()}, set(), 1.0, _YEARS),
    ]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in statement
    }


def _cash_flow_records(
    factor: float,
    untagged: float = 0.0,
    *,
    change_tag: str = sec_scale._CASH_CHANGE[0],
    cash_tag: str = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
) -> tuple[list[FundamentalFact], set[str]]:
    """A cash-flow statement whose newest year is multiplied by factor, beside genuine cash balances (closing minus
    opening cash = the change in cash) and a genuine income statement; buybacks jumped 10x in the newest year for real,
    so the slipped figure sits on their history. ``untagged`` is a flow every year that the filer reports in no tag
    (a discontinued-operations line), so the statement's own identity does not close as reported. Returns the records
    and the seeded concepts."""
    change = (2e9, -1e9, 3e9, 1e9, 2e9)  # synthetic round figures, not any filer's
    operating = (30e9, 32e9, 35e9, 36e9, 38e9)
    investing = (-15e9, -18e9, -17e9, -20e9, -21e9)
    buybacks = (1e9, 1e9, 1e9, 1e9, 1e9 / factor if factor > 0 else 1e9)
    cash_flows = {
        change_tag: change,  # the change in cash (including restricted cash, unless tagged before ASU 2016-18)
        "NetCashProvidedByUsedInOperatingActivities": operating,
        "NetCashProvidedByUsedInInvestingActivities": investing,
        "NetCashProvidedByUsedInFinancingActivities": tuple(
            c - o - i - untagged for c, o, i in zip(change, operating, investing, strict=True)
        ),
        "PaymentsForRepurchaseOfCommonStock": buybacks,
    }
    closing = [20e9]
    for c in change:
        closing.append(closing[-1] + c)
    cash = {cash_tag: tuple(closing)}
    income = (10e9, 11e9, 12e9, 13e9, 14e9)
    statement = {
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            n * 1.25 for n in income
        ),
        "IncomeTaxExpenseBenefit": tuple(n * 0.25 for n in income),
        "NetIncomeLoss": income,
    }
    records = [
        *_seeded(cash_flows, set(cash_flows), factor, _YEARS, instants=False),
        *_seeded(cash, set(), 1.0, (2020, *_YEARS), instants=True),
        *_seeded({**statement, **_genuine_lines()}, set(), 1.0, _YEARS, instants=False),
    ]
    return records, set(cash_flows)


@pytest.mark.parametrize("factor", [10.0, 0.1, -1.0])
def test_a_cash_flow_statement_slipped_or_flipped_against_genuine_cash_balances_is_held(factor: float) -> None:
    """The newest cash-flow statement 10x off, or with every sign reversed, while the balance sheet is genuine: its own
    identity closes, but the change in cash no longer equals closing minus opening cash, and rescaling (or flipping)
    the statement together closes it exactly. The statement is held, with the period's cash-flow lines that sit on
    their history at their slipped value (buybacks), and the genuine balances and income statement are served."""
    records, seeded = _cash_flow_records(factor)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in seeded
    }
    clean, _ = sec_scale.scale_errors(_cash_flow_records(1.0)[0])
    assert not clean


@pytest.mark.parametrize("factor", [10.0, 0.1, 100.0, -1.0])
def test_a_cash_flow_statement_whose_own_identity_never_closes_is_held_by_its_cash_balances(factor: float) -> None:
    """The same slip where the filer leaves a discontinued-operations flow untagged, so the statement's own identity
    breaks every year and no statement forms around the change in cash (MMM 2026). The change in cash still breaks
    closing minus opening cash, and rescaling (or flipping) it with the period's facts that moved with it closes it
    exactly: those are held. Buybacks, which sit on their history at the slipped value, are not taken by name, but
    join the rest of the period's cash-flow statement once most of it is held."""
    records, seeded = _cash_flow_records(factor, untagged=0.5e9)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in seeded
    }
    clean, _ = sec_scale.scale_errors(_cash_flow_records(1.0, untagged=0.5e9)[0])
    assert not clean


def _income_statement(costs: Sequence[float]) -> dict[str, tuple[float, ...]]:
    """Revenue, costs, pre-tax income, tax, net income, shares and EPS that add up (synthetic, not any filer's)."""
    revenue = (80e9, 84e9, 86e9, 88e9, 85e9)
    pretax = tuple(r - c for r, c in zip(revenue, costs, strict=True))
    tax = tuple(p * 0.2 for p in pretax)
    income = tuple(p - t for p, t in zip(pretax, tax, strict=True))
    shares = (4.2e9, 4.2e9, 4.2e9, 4.2e9, 4.2e9)
    return {
        "Revenues": revenue,
        "CostsAndExpenses": tuple(costs),
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": pretax,
        "IncomeTaxExpenseBenefit": tax,
        "NetIncomeLoss": income,
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
    }


def test_an_income_statement_with_every_sign_reversed_is_held_through_its_negative_revenue() -> None:
    """The newest income statement keyed with every sign reversed (as seeded on XOM's 2026 first quarter): its
    identities still close, but revenue cannot be negative; the statement that closes around it opposes its history
    in sign, so it is held with it, and EPS, whose product with shares has the held net income's sign, follows it.
    A genuine loss year (costs above revenue: pre-tax income, tax, net income and EPS negative) holds nothing."""
    rows = _income_statement((70e9, 73e9, 75e9, 77e9, 78e9))
    seeded = set(rows) - {"WeightedAverageNumberOfDilutedSharesOutstanding"}
    records = _seeded({**rows, **_genuine_lines()}, seeded, -1.0, _YEARS)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year) for i in held} == {(c, 2025) for c in seeded}
    loss = _income_statement((70e9, 73e9, 75e9, 77e9, 95e9))
    assert loss["NetIncomeLoss"][-1] < 0
    clean, _ = sec_scale.scale_errors(_seeded({**loss, **_genuine_lines()}, seeded, 1.0, _YEARS))
    assert not clean


@pytest.mark.parametrize(
    "cash_tag",
    ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations"],
)
@pytest.mark.parametrize("untagged", [0.0, 0.5e9])
@pytest.mark.parametrize("factor", [10.0, 0.1, 100.0])
def test_a_cash_flow_statement_tagged_before_restricted_cash_joined_it_is_held_by_its_cash_balances(
    factor: float, untagged: float, cash_tag: str
) -> None:
    """The same slip in a filing from before ASU 2016-18, whose change in cash runs between cash and cash equivalents
    alone (GOOGL's 2019 first quarter, operating cash flow $1.2B against a genuine $12.0B): that change is tied to the
    balances it runs between too (GE's 2015 balances including discontinued operations' cash among them), so the
    statement is held, also where its own identity never closes (TSLA 2015). Buybacks, which sit on their history at
    the slipped value, are taken by name only with a statement that closes."""
    records, seeded = _cash_flow_records(
        factor, untagged, change_tag="CashAndCashEquivalentsPeriodIncreaseDecrease", cash_tag=cash_tag
    )
    held, _ = sec_scale.scale_errors(records)
    want = seeded - ({"PaymentsForRepurchaseOfCommonStock"} if untagged else set())
    assert {(c, 2025, "a") for c in want} <= {
        (records[i].concept, records[i].period_end.year, records[i].accession) for i in held
    }


def _operating_rows() -> dict[str, tuple[float, ...]]:
    """Operating income, non-operating income and the pre-tax income they add up to (synthetic, not any filer's)."""
    operating = (60e9, 66e9, 70e9, 75e9, 80e9)
    nonoperating = (2.1e9, 1.7e9, 2.6e9, 3.1e9, 2.4e9)
    return {
        "OperatingIncomeLoss": operating,
        "NonoperatingIncomeExpense": nonoperating,
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            o + n for o, n in zip(operating, nonoperating, strict=True)
        ),
    }


@pytest.mark.parametrize("factor", [10.0, 0.1, -1.0])
def test_non_operating_income_off_its_pre_tax_relation_is_held(factor: float) -> None:
    """Pre-tax income = operating income + non-operating income closes exactly (MSFT FY2026: $155.237B + $10.697B =
    $165.934B); non-operating income x10, /10 or flipped breaks it, and rescaling or flipping it alone closes it."""
    records = _seeded({**_operating_rows(), **_genuine_lines()}, "NonoperatingIncomeExpense", factor, _YEARS)
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year) for i in held} == {("NonoperatingIncomeExpense", 2025)}
    clean, _ = sec_scale.scale_errors(_seeded({**_operating_rows(), **_genuine_lines()}, set(), 1.0, _YEARS))
    assert not clean


@pytest.mark.parametrize("factor", [10.0, 0.1])
def test_a_comparative_amount_exactly_ten_times_its_original_filing_is_held(factor: float) -> None:
    """The newest filing's comparative cell for last year 10x or /10 off the figure last year's own filing reported
    for the same period (AAPL equity at 2025-06-28 served at $658.3B): two filings exactly 10 apart are a slipped
    decimal, not a restatement, and the one off the neighbouring periods is held."""
    figures = (70_412e6, 74_937e6, 80_118e6, 84_309e6, 88_746e6, 90_215e6, 87_523e6, 85_631e6)  # synthetic
    revenue = dict(zip(range(2018, 2026), figures, strict=True))
    records: list[FundamentalFact] = []
    for year in range(2019, 2026):  # each year's 10-K reports its year and the one before (synthetic figures)
        cells = [("Revenues", y, revenue[y] * (factor if (year, y) == (2025, 2024) else 1.0)) for y in (year - 1, year)]
        records += _filing(cells, accession=f"k{year}")
    held, _ = sec_scale.scale_errors(_with_units(records))
    assert {(records[i].period_end.year, records[i].accession) for i in held} == {(2024, "k2025")}


def test_a_balance_sheet_slipped_beside_its_genuine_cash_total_is_held_whole() -> None:
    """Cash, assets, liabilities, payables and receivables ÷10 together (GOOGL 2026 seeded so: assets $92.2B against a
    genuine $922.0B), the restricted-cash total and the rest of the balance sheet genuine, and no exact relation
    between them that the filer tags in full: cash's share of its total slips by 10, and the balances that sit the same
    step off their history are held with cash, not cash alone."""
    years = (2020, *_YEARS)
    grow = tuple(1.06**k for k in range(6))
    rows = {
        "CashAndCashEquivalentsAtCarryingValue": tuple(23.1e9 * g for g in grow),  # synthetic, not any filer's
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents": tuple(23.6e9 * g for g in grow),
        "Assets": tuple(402.3e9 * g for g in grow),
        "Liabilities": tuple(118.7e9 * g for g in grow),
        "AccountsPayableCurrent": tuple(7.4e9 * g for g in grow),
        "AccountsReceivableNetCurrent": tuple(41.2e9 * g for g in grow),
        **{f"Note{k:02d}": tuple((1 + 0.1 * k) * 1e9 * g for g in grow) for k in range(12)},
    }
    seeded = {
        "CashAndCashEquivalentsAtCarryingValue",
        "Assets",
        "Liabilities",
        "AccountsPayableCurrent",
        "AccountsReceivableNetCurrent",
    }
    records = _seeded(rows, seeded, 0.1, years, instants=True)
    held, _ = sec_scale.scale_errors(records)
    assert {(c, 2025) for c in seeded} <= {(records[i].concept, records[i].period_end.year) for i in held}
    clean, _ = sec_scale.scale_errors(_seeded(rows, set(), 1.0, years, instants=True))
    assert not clean


def test_net_income_and_profit_slipped_beside_a_small_genuine_nci_share_are_held() -> None:
    """Profit and net income x10 together beside a genuine NCI share of 0.2% (MMM 2026 seeded so): profit = net income
    + NCI share still balances within 1%, but not exactly, and rescaling the two closes it exactly: both are held."""
    income = (9.1e9, 9.6e9, 10.2e9, 10.9e9, 11.3e9)  # synthetic, not any filer's
    nci = tuple(n * 0.002 for n in income)
    rows = {
        "NetIncomeLoss": income,
        "NetIncomeLossAttributableToNoncontrollingInterest": nci,
        "ProfitLoss": tuple(n + m for n, m in zip(income, nci, strict=True)),
    }
    records = _seeded({**rows, **_genuine_lines()}, {"NetIncomeLoss", "ProfitLoss"}, 10.0, _YEARS)
    held, _ = sec_scale.scale_errors(records)
    assert {("NetIncomeLoss", 2025), ("ProfitLoss", 2025)} <= {
        (records[i].concept, records[i].period_end.year) for i in held
    }


def test_a_balance_sheet_with_every_sign_reversed_is_held() -> None:
    """The newest balance sheet negated: assets, liabilities, debt and equity still add up, but assets and debt
    cannot be negative; the balances that close with them oppose their history in sign, so equity is held with
    them."""
    liabilities = (195e9, 200e9, 210e9, 220e9, 230e9, 240e9)  # synthetic, not any filer's
    equity = (98e9, 100e9, 104e9, 108e9, 112e9, 116e9)
    total = tuple(a + b for a, b in zip(liabilities, equity, strict=True))
    rows = {
        "Assets": total,
        "Liabilities": liabilities,
        "StockholdersEquity": equity,
        "LiabilitiesAndStockholdersEquity": total,
        "LongTermDebtNoncurrent": (88e9, 90e9, 92e9, 95e9, 97e9, 99e9),
    }
    years = (2020, *_YEARS)
    records = _seeded(rows, set(rows), -1.0, years, instants=True)
    held, _ = sec_scale.scale_errors(records)
    assert {(c, 2025) for c in rows} <= {(records[i].concept, records[i].period_end.year) for i in held}


def test_net_and_comprehensive_income_flipped_beside_a_genuine_pre_tax_income_are_held() -> None:
    """Net income, other comprehensive income, comprehensive income and EPS negated together: comprehensive income =
    net income + OCI still closes, but net income = pre-tax income - tax no longer does, and flipping the bottom of
    the statement closes it: it is held with EPS (MSFT FY2026 seeded so served diluted EPS -17.95)."""
    income = (10e9, 11e9, 12e9, 13e9, 14e9)  # synthetic, not any filer's
    oci = (0.4e9, -0.3e9, 0.5e9, 0.2e9, 0.6e9)
    shares = (1e9, 1e9, 1e9, 1e9, 1e9)
    rows = {
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest": tuple(
            n * 1.25 for n in income
        ),
        "IncomeTaxExpenseBenefit": tuple(n * 0.25 for n in income),
        "NetIncomeLoss": income,
        "OtherComprehensiveIncomeLossNetOfTax": oci,
        "ComprehensiveIncomeNetOfTax": tuple(n + o for n, o in zip(income, oci, strict=True)),
        "WeightedAverageNumberOfDilutedSharesOutstanding": shares,
        "EarningsPerShareDiluted": tuple(round(n / s, 2) for n, s in zip(income, shares, strict=True)),
    }
    bottom = {"NetIncomeLoss", "OtherComprehensiveIncomeLossNetOfTax", "ComprehensiveIncomeNetOfTax"}
    records = _seeded({**rows, **_genuine_lines()}, bottom | {"EarningsPerShareDiluted"}, -1.0, _YEARS)
    held, _ = sec_scale.scale_errors(records)
    got = {(records[i].concept, records[i].period_end.year) for i in held}
    assert {("NetIncomeLoss", 2025), ("ComprehensiveIncomeNetOfTax", 2025), ("EarningsPerShareDiluted", 2025)} <= got


@pytest.mark.parametrize("factor", [1.5, 0.7])
def test_assets_off_liabilities_and_equity_by_any_factor_is_flagged(factor: float) -> None:
    """Assets x1.5 beside liabilities and equity: no rescale or flip explains the break, and a filer's own tagging
    breaks relations in clean filings too, so the pair is flagged for review (named in the quality report), not held;
    the filer's other filings close the relation every year."""
    totals = tuple(100e9 * 1.04**y for y in range(6))
    rows = {"Assets": totals, "LiabilitiesAndStockholdersEquity": totals}
    records = _seeded(rows, "Assets", factor, (2020, *_YEARS), instants=True)
    held, flagged = sec_scale.scale_errors(records)
    assert not held
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in flagged} == {
        ("Assets", 2025, "a"),
        ("LiabilitiesAndStockholdersEquity", 2025, "a"),
    }
    _, clean = sec_scale.scale_errors(_seeded(rows, "Assets", 1.0, (2020, *_YEARS), instants=True))
    assert not clean


def _tenor_edit(column: str, factor: float) -> Mutator:
    def apply(body: str) -> str:
        rows = list(csv.DictReader(io.StringIO(body)))
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        for row in rows:
            if row.get(column):
                row[column] = f"{float(row[column]) * factor:.2f}"
            writer.writerow(row)
        return out.getvalue()

    return apply


@pytest.mark.parametrize(("column", "tenor", "factor"), [("10 Yr", "10Y", 0.1), ("2 Yr", "2Y", 2.0)])
async def test_a_tenor_off_the_curve_on_every_day_is_quarantined(column: str, tenor: str, factor: float) -> None:
    """Every day's 10-year yield divided by 10 (0.4% between a 5% 7-year and a 5.5% 20-year), or the 2-year doubled:
    each day's own curve contradicts it although the tenor's own series is smooth, so the tenor is quarantined on
    every day and the rest of the curve is served."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    clean = await _replay(TreasuryAdapter, request)
    assert not any("curve_shape" in w for w in clean.quality.warnings)
    resp = await _replay(TreasuryAdapter, request, {0: _tenor_edit(column, factor)})
    served = [p for p in resp.records if isinstance(p, TreasuryYieldPoint)]
    assert not any(p.tenor == tenor for p in served)
    assert len(served) == sum(1 for p in clean.records if isinstance(p, TreasuryYieldPoint) and p.tenor != tenor)
    assert any("curve_shape" in w for w in resp.quality.warnings)


def _position_field(key: str) -> bool:
    """A COT row's contract counts (position fields, some spelt "postion" by the source, and open interest)."""
    return "position" in key or "postion" in key or key.startswith("open_interest")


@pytest.mark.parametrize(
    ("report_type", "rows", "factor", "second"),
    [
        ("disaggregated", 2, 10.0, 1.0),
        ("disaggregated", 3, 1000.0, 1.0),
        ("disaggregated", 3, 0.1, 1.0),
        ("disaggregated", 6, 1000.0, 1.0),
        ("legacy", 6, 10.0, 1.0),  # the shift spans the genuine September expiry roll
        ("legacy", 12, 0.1, 1.0),
        ("legacy", 30, 1000.0, 1.0),
        ("disaggregated", 8, 10.0, 0.5),  # and a second slip on the newest weeks
    ],
)
async def test_cot_weeks_after_an_implausible_shift_that_stays_are_all_quarantined(
    report_type: str, rows: int, factor: float, second: float
) -> None:
    """Every position field and open interest of the newest weeks x10, x1000 or /10 (and the newest three of them
    halved again): each row still balances, and the weeks after the first sit at the new level, so only the shift
    itself shows it; every week of the shift is held, however many weeks share it and whatever genuine extreme move
    (the E-mini S&P quarterly roll) or second slip falls inside it, and with the newest weeks held the response is too
    old to serve."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)

    def shifted(body: str) -> str:
        data = json.loads(body)
        for k in range(rows):
            f = factor * (second if k < 3 else 1.0)
            data[k] = {key: (str(float(v) * f) if _position_field(key) else v) for key, v in data[k].items()}
        return json.dumps(data)

    with pytest.raises(Stale):
        await _replay(CftcAdapter, request, {0: shifted})


@pytest.mark.parametrize(
    ("factor", "rows", "second"),
    [(1000.0, 6, 1.0), (100.0, 6, 1.0), (10.0, 6, 1.0), (3.0, 6, 1.0), (0.001, 6, 1.0), (10.0, 8, 0.7), (0.1, 20, 1.6)],
)
async def test_bars_keyed_in_another_unit_from_some_day_on_are_quarantined(
    factor: float, rows: int, second: float
) -> None:
    """The newest daily bars (open, high, low and close) multiplied by one factor, and the newest three of them by
    another (a second slip part of the way back): the move into them is beyond any single-bar move and the series
    never comes back to where it was, so the bars after it are held however many there are and whatever moves follow,
    rather than taken as a confirmed level shift."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    candles_at = next(i for i, it in enumerate(cassette.interactions) if '"candles"' in it.body)

    def seed(data: dict[str, Any]) -> None:
        for k, c in enumerate(reversed(data["candles"][-rows:])):
            for name in ("open", "high", "low", "close"):
                c[name] = str(float(c[name]) * factor * (second if k < 3 else 1.0))

    resp = await _replay(KrakenFuturesAdapter, request, {candles_at: _json_edit(seed)})
    assert len(resp.quarantined) == rows
    assert any("price_spikes" in w for w in resp.quality.warnings)


@pytest.mark.parametrize(("start", "length", "factor"), [(20, 4, 10.0), (30, 8, 0.1), (12, 7, 1000.0)])
async def test_a_block_of_bars_keyed_in_another_unit_inside_the_window_is_quarantined(
    start: int, length: int, factor: float
) -> None:
    """A block of daily bars inside the window multiplied by one factor, longer than any bad print: the series comes
    back to its level after it, so exactly the block is held and the bars either side are served."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    candles_at = next(i for i, it in enumerate(cassette.interactions) if '"candles"' in it.body)

    def seed(data: dict[str, Any]) -> None:
        for c in data["candles"][start : start + length]:
            for name in ("open", "high", "low", "close"):
                c[name] = str(float(c[name]) * factor)

    clean = await _replay(KrakenFuturesAdapter, request)
    resp = await _replay(KrakenFuturesAdapter, request, {candles_at: _json_edit(seed)})
    assert len(resp.quarantined) == length
    assert len(resp.records) == len(clean.records) - length
    assert resp.as_of == clean.as_of


@pytest.mark.parametrize(("factor", "days", "second"), [(2.0, 3, 1.0), (0.1, 3, 1.0), (2.0, 8, 0.7), (0.1, 10, 1.5)])
async def test_the_whole_curve_keyed_in_another_unit_on_the_latest_days_is_quarantined(
    factor: float, days: int, second: float
) -> None:
    """Every tenor of the latest days x2 or /10 (and of the newest three of them by a second factor, part of the way
    back): each day's curve keeps its shape, and the move into those days (several points) is far beyond any daily
    move, so all of them are held rather than taken as a new level, and the response is refused as too old rather
    than served fresh."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    clean = await _replay(TreasuryAdapter, request)

    def latest(body: str) -> str:
        rows = list(csv.DictReader(io.StringIO(body)))
        newest = sorted(rows, key=lambda r: datetime.strptime(r["Date"], "%m/%d/%Y").replace(tzinfo=UTC))[-days:]
        for n, row in enumerate(reversed(newest)):
            f = factor * (second if n < 3 else 1.0)
            for k in row:
                if k != "Date" and row[k]:
                    row[k] = f"{float(row[k]) * f:.2f}"
        out = io.StringIO()
        writer = csv.DictWriter(out, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return out.getvalue()

    assert clean.records
    with pytest.raises(Stale):  # the latest three days held: the newest curve left is too old to serve
        await _replay(TreasuryAdapter, request, {0: latest})


@pytest.mark.parametrize(
    ("columns", "factor"),
    [
        (("7 Yr", "10 Yr"), 2.0),
        (("20 Yr", "30 Yr"), 0.1),
        (("2 Yr", "3 Yr", "5 Yr"), 0.1),
    ],
)
async def test_adjacent_tenors_off_the_curve_together_are_quarantined(columns: tuple[str, ...], factor: float) -> None:
    """Adjacent tenors keyed in the wrong unit together on every day (7Y and 10Y doubled, the 20Y and 30Y /10, 2Y-5Y
    /10): each sits beside a tenor that shares its error, but the run sits off the band of the tenors around it, so
    the run is quarantined on every day and the rest of the curve served. (Three or more end tenors, the bills
    doubled, split the curve into blocks the file cannot arbitrate: see the split-curve test.)"""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    clean = await _replay(TreasuryAdapter, request)
    edits = [_tenor_edit(c, factor) for c in columns]

    def apply(body: str) -> str:
        for edit in edits:
            body = edit(body)
        return body

    resp = await _replay(TreasuryAdapter, request, {0: apply})
    tenors = {COLUMNS[c] for c in columns}
    served = [p for p in resp.records if isinstance(p, TreasuryYieldPoint)]
    assert not any(p.tenor in tenors for p in served)
    assert len(served) == sum(1 for p in clean.records if isinstance(p, TreasuryYieldPoint) and p.tenor not in tenors)


@pytest.mark.parametrize(("field", "factor"), [("high", 10.0), ("low", 0.1)])
async def test_every_wick_keyed_in_the_wrong_unit_is_quarantined(field: str, factor: float) -> None:
    """Every bar's high x10 (or low /10): the field's own series is smooth, but each bar's high sits 10x above its own
    open and close, beyond the widest genuine wick (WICK_BOUND), so every bar is quarantined and, with nothing usable
    left, the response is refused rather than served."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    candles_at = next(i for i, it in enumerate(cassette.interactions) if '"candles"' in it.body)

    def seed(data: dict[str, Any]) -> None:
        for c in data["candles"]:
            c[field] = str(float(c[field]) * factor)

    clean = await _replay(KrakenFuturesAdapter, request)
    assert not clean.quarantined
    with pytest.raises(DataQualityError, match="every record was quarantined"):
        await _replay(KrakenFuturesAdapter, request, {candles_at: _json_edit(seed)})

    def one_bar(data: dict[str, Any]) -> None:
        data["candles"][-5][field] = str(float(data["candles"][-5][field]) * factor)

    resp = await _replay(KrakenFuturesAdapter, request, {candles_at: _json_edit(one_bar)})
    assert len(resp.quarantined) == 1
    assert any("wick" in w for w in resp.quality.warnings)


async def test_a_treasury_curve_for_a_session_not_yet_quoted_is_refused() -> None:
    """A row dated the retrieval day, retrieved before that day's 15:30 New York quotes the curve is read from: the
    session has not happened yet, so the row is refused like the other sources' future rows, not served fresh."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    clean = await _replay(TreasuryAdapter, request)
    assert isinstance(clean.as_of, datetime)
    nyse = ExchangeCalendar("XNYS")
    next_day = nyse.closes_after(clean.as_of.date(), 1)[0].date()

    def add_row(body: str) -> str:
        lines = body.split("\n")
        newest = lines[1].split(",")
        moved = [f"{float(v) + 0.01:.2f}" if v else v for v in newest[1:]]  # synthetic: a new day's curve, not a copy
        lines.insert(1, ",".join([next_day.strftime("%m/%d/%Y"), *moved]))
        return "\n".join(lines)

    morning = datetime.combine(next_day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=13)  # 09:00 New York
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(TreasuryAdapter, request, {0: add_row}, now=morning)
    evening = datetime.combine(next_day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=22)
    served = await _replay(TreasuryAdapter, request, {0: add_row}, now=evening)
    assert isinstance(served.as_of, datetime)
    assert served.as_of.date() == next_day


@pytest.mark.parametrize(
    ("weeks", "factor", "at_end"), [(3, 0.1, True), (12, 0.01, True), (5, 0.5, True), (4, 0.1, False), (6, 1.8, False)]
)
async def test_eia_weeks_keyed_in_another_unit_are_held_wherever_they_sit(
    ctx_factory: Any, weeks: int, factor: float, at_end: bool
) -> None:
    """Crude stocks of several weeks divided by 10 or 100, halved or nearly doubled, either the newest weeks or a block
    inside the window: the move into them is beyond the series' largest possible weekly change, so every week of the
    block is held, not only the newest: held newest weeks leave the response too old to serve, and a held block inside
    the window leaves the newest weeks served."""
    values = _crude()
    lo = len(values) - weeks if at_end else 30
    for k in range(lo, lo + weeks):
        values[k] = (values[k] or 0.0) * factor
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=_eia_body(values)), **SETTINGS)
    adapter = EiaAdapter(ctx)
    request = DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1"})
    try:
        if at_end:
            with pytest.raises(Stale):
                await adapter.fetch(request)
            return
        resp = await adapter.fetch(request)
    finally:
        await adapter.aclose()
    assert len(resp.quarantined) == weeks
    assert resp.as_of == datetime(2026, 10, 16, tzinfo=UTC)


@pytest.mark.parametrize(("days", "factor"), [(3, 10.0), (8, 10.0), (4, 3.0), (5, 0.1)])
async def test_fred_daily_yields_keyed_in_another_unit_on_the_latest_days_are_held(
    ctx_factory: Any, days: int, factor: float
) -> None:
    """The 10-year yield of the newest days x10, x3 or /10: a move of several points in a day never happens, so every
    one of those days is held rather than taken as a new level after the first few."""
    values = [4.08 + 0.03 * math.sin(k) for k in range(60)]
    for k in range(60 - days, 60):
        values[k] *= factor
    info, obs = _fred_daily(values)
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=info if r.url.path.endswith("/series") else obs),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    try:
        resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    except Stale:
        return  # the newest days held: what is left is too old to serve
    finally:
        await adapter.aclose()
    assert len(resp.quarantined) == days
    assert all(isinstance(o, MacroObservation) and 3 < (o.value or 0) < 5 for o in resp.records)


def _balance_sheet() -> dict[str, tuple[float, ...]]:
    """A balance sheet that adds up every year, growing 3% a year (synthetic round figures, not any filer's)."""
    grow = tuple(1.03**y for y in range(6))
    current, noncurrent, owed_now, owed_later = 40e9, 160e9, 30e9, 90e9
    return {
        "Assets": tuple((current + noncurrent) * g for g in grow),
        "AssetsCurrent": tuple(current * g for g in grow),
        "AssetsNoncurrent": tuple(noncurrent * g for g in grow),
        "Liabilities": tuple((owed_now + owed_later) * g for g in grow),
        "LiabilitiesCurrent": tuple(owed_now * g for g in grow),
        "LiabilitiesNoncurrent": tuple(owed_later * g for g in grow),
        "StockholdersEquity": tuple((current + noncurrent - owed_now - owed_later) * g for g in grow),
        "LiabilitiesAndStockholdersEquity": tuple((current + noncurrent) * g for g in grow),
    }


@pytest.mark.parametrize("factor", [0.1, 10.0, 100.0, -1.0])
def test_a_face_balance_sheet_slipped_as_a_whole_inside_a_genuine_column_is_held(factor: float) -> None:
    """The newest balance sheet keyed at a tenth, 10x, 100x or with every sign reversed, while the footnotes of its
    column are genuine (so the column's median does not move) and every balance identity still closes: only the
    statement's own history and the comparative printed beside it show the slip. The statement is held, the
    footnotes and the comparative are served, and the same records unslipped hold nothing."""
    statement = _balance_sheet()
    notes = {f"Note{k:02d}": tuple((1 + 0.1 * k) * 1e9 * 1.03**y for y in range(6)) for k in range(12)}
    years = (2020, *_YEARS)
    records = [
        *_seeded(statement, set(statement), factor, years, instants=True),
        *_seeded(notes, set(), 1.0, years, instants=True),
    ]
    held, _ = sec_scale.scale_errors(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (c, 2025, "a") for c in statement
    }
    clean, _ = sec_scale.scale_errors(
        [*_seeded(statement, set(), 1.0, years, instants=True), *_seeded(notes, set(), 1.0, years, instants=True)]
    )
    assert not clean


def _quarterly_balance_sheets(
    factor: float, slipped: int, *, statement: Mapping[str, tuple[float, ...]] | None = None, whole_column: bool = False
) -> tuple[list[FundamentalFact], set[tuple[str, date, str]]]:
    """Quarterly balance sheets 2022-2026 (synthetic round figures growing 0.75% a quarter, not any filer's): each
    10-Q prints its quarter end and, beside it, the prior year end; each 10-K its year end and the one before. The
    statement of the ``slipped`` newest 10-Qs is keyed ``factor`` off at its own quarter end (its comparative and the
    footnotes genuine, or with ``whole_column`` slipped too). Returns the records and the (concept, period end,
    accession) of every seeded fact."""
    base = dict(statement) if statement is not None else _balance_sheet()
    lines = {c: v[0] for c, v in base.items()}
    lines |= {f"Note{k:02d}": (1 + 0.1 * k) * 1e9 for k in range(12)}
    ends = [date(y, m, d) for y in range(2022, 2027) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))]
    ends = [e for e in ends if e <= date(2026, 9, 30)]

    def level(concept: str, end: date) -> float:
        return lines[concept] * 1.0075 ** ends.index(end)

    filings: list[tuple[str, date, date | None, bool]] = []
    for end in ends:
        prior = date(end.year - 1, 12, 31)
        filings.append((f"q{end.isoformat()}", end, prior if prior in ends else None, end.month != 12))
    quarters = [a for a, _, _, is_q in filings if is_q]
    hit = set(quarters[-slipped:]) if slipped else set()
    records: list[FundamentalFact] = []
    seeded: set[tuple[str, date, str]] = set()
    for accession, closing, comparative, is_q in filings:
        for concept in lines:
            for when in (closing, comparative):
                if when is None:
                    continue
                value = level(concept, when)
                if accession in hit and when == closing and (whole_column or concept in base):
                    value *= factor
                    seeded.add((concept, closing, accession))
                fact = FundamentalFact(
                    cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=value,
                    period_start=None, period_end=when, form="10-Q" if is_q else "10-K",
                    filed=closing + timedelta(days=40), accession=accession,
                )  # fmt: skip
                records.append(fact)
    return records, seeded


@pytest.mark.parametrize("factor", [0.1, 10.0])
@pytest.mark.parametrize("slipped", [2, 3, 4])
def test_a_balance_sheet_slipped_in_consecutive_quarters_is_held_in_every_one(factor: float, slipped: int) -> None:
    """The balance sheet of the two, three or four newest 10-Qs keyed at a tenth or 10x (the footnotes and the
    prior-year comparatives genuine): the later slipped quarters sit in each one's history on both sides, so only the
    filing order shows it. Every slipped statement is held, the newest too; beyond them only the genuine year end the
    slipped quarters surround (most of its neighbours slipped) may be held with them, never a footnote; unslipped,
    nothing."""
    records, seeded = _quarterly_balance_sheets(factor, slipped)
    held, _ = sec_scale.scale_errors(records)
    got = {(records[i].concept, records[i].period_end, records[i].accession) for i in held}
    assert seeded <= got
    assert {(c, end) for c, end, _ in got - seeded} <= {(c, date(2025, 12, 31)) for c in _balance_sheet()}
    clean, _ = sec_scale.scale_errors(_quarterly_balance_sheets(1.0, 0)[0])
    assert not clean


# ------------------------------------------------------------------------------------- review round 29 (P1)


@pytest.mark.parametrize("weeks", [1, 4])
@pytest.mark.parametrize("report_type", ["legacy", "disaggregated", "tff"])
async def test_cot_long_and_short_swapped_are_refused(report_type: str, weeks: int) -> None:
    """Long and short swapped in every category of the newest week (or four): every net position reversed, every
    magnitude plausible. The row still prints each position's share of open interest, which the swapped positions no
    longer give, so the rows fail validation and the response is refused."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)

    def swap(body: str) -> str:
        rows = json.loads(body)  # newest first
        for row in rows[:weeks]:
            for long_f, short_f, _ in FIELDS[report_type].values():  # type: ignore[index]  # report_type is a ReportType literal
                lf = next(n for n in long_f if n in row)
                sf = next(n for n in short_f if n in row)
                row[lf], row[sf] = row[sf], row[lf]
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: swap})


async def test_cot_rows_printing_their_shares_pass_untouched() -> None:
    """The recorded rows' positions give the shares of open interest they print (to the CFTC's one decimal)."""
    for report_type in ("legacy", "disaggregated", "tff"):
        resp = await _replay(CftcAdapter, _plan(CftcAdapter, RequestKind.COT, report_type=report_type))
        assert resp.records
        assert not any("schema" in w for w in resp.quality.warnings)


def _scale(t: dict[str, Any], factor: float, *fields: str) -> None:
    for name in fields:
        t[name] = t[name] * factor


@pytest.mark.parametrize(
    "fields",
    [
        ("markPrice", "indexPrice"),
        ("markPrice",),
        ("markPrice", "indexPrice", "last", "bid", "ask", "high24h", "low24h", "open24h", "vwap24h"),
    ],
)
@pytest.mark.parametrize("factor", [10.0, 0.1])
async def test_kraken_mark_keyed_a_digit_off_is_held_with_what_it_feeds(fields: tuple[str, ...], factor: float) -> None:
    """The mark price (with its index, or with every price of the ticker) x10 or /10: the mark-index gap cannot see a
    pair moved together, but the ticker's own last trade, bid and ask, the index on the pair's other contracts and the
    ticker's relative funding can. Mark, index and funding are held; open interest is still shown when only the mark
    moved, and held with the rest once the index is off the pair's other contracts (the ticker's identity is then in
    doubt, round 38)."""
    resp = await _derivatives(lambda t: _scale(t, factor, *fields))
    shown = {m.metric for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.symbol == "BTC/USD:USD"}
    assert not shown & {"mark_price", "index_price", "funding_rate"}
    assert ("open_interest" in shown) == ("indexPrice" not in fields)


@pytest.mark.parametrize("factor", [100.0, -1.0, 0.5])
async def test_kraken_absolute_funding_slipped_alone_is_held(factor: float) -> None:
    """The absolute funding figure x100, sign-reversed or halved, the relative one genuine: the served rate (absolute
    over mark) disagrees with the ticker's own relative funding, so the funding rate is held and the rest shown."""
    resp = await _derivatives(lambda t: _scale(t, factor, "fundingRate"))
    shown = {m.metric for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.symbol == "BTC/USD:USD"}
    assert "funding_rate" not in shown
    assert {"mark_price", "index_price"} <= shown
    assert any(w.startswith("funding") for w in resp.quality.warnings)


async def test_kraken_recorded_tickers_pass_the_mark_and_funding_checks() -> None:
    resp = await _derivatives(lambda _t: None)
    assert not resp.quarantined
    assert len(resp.records) == 10


async def test_a_week_old_fred_daily_yield_is_not_fresh_because_the_series_was_touched(ctx_factory: Any) -> None:
    """DGS10's newest observation is a week old while ``last_updated`` says yesterday (a revision, a metadata edit):
    freshness runs from the observation plus the publication lag, so the yield is not labelled fresh."""
    values = [4.08 + 0.03 * math.sin(k) for k in range(60)]
    info, obs = _fred_daily(values)
    body = json.loads(obs)
    body["observations"] = [o for o in body["observations"] if o["date"] <= "2026-10-13"]
    meta = json.loads(info)
    meta["seriess"][0]["last_updated"] = "2026-10-21 15:18:02-05"
    ctx, _ = ctx_factory(
        lambda r: httpx.Response(200, text=json.dumps(meta) if r.url.path.endswith("/series") else json.dumps(body)),
        now=datetime(2026, 10, 21, 22, tzinfo=UTC),
        flags={"provider_fred": True},
        **SETTINGS,
    )
    adapter = FredAdapter(ctx)
    try:
        resp = await adapter.fetch(DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "DGS10"}))
    except Stale:
        return
    finally:
        await adapter.aclose()
    assert resp.freshness is not None
    assert resp.freshness.status is not Freshness.FRESH


@pytest.mark.parametrize(("first", "factor"), [("2 Yr", 0.1), ("1 Yr", 2.0), ("1 Mo", 10.0 / 3), ("1 Mo", 2.0)])
async def test_a_curve_split_into_two_disagreeing_blocks_is_held_whole(first: str, factor: float) -> None:
    """Every tenor from 2Y (or 1Y) out keyed /10 or x2 on every day, the bills genuine, or the bills alone scaled: the
    day's curve breaks into two blocks of several tenors and the file cannot say which was keyed wrong, so no day is
    served (the smaller block is not the wrong one when the slip covers most tenors)."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    names = list(COLUMNS)
    picked = set(names[names.index(first) :]) if first != "1 Mo" else set(names[: names.index("1 Yr")])

    def edit(rows: list[list[str]]) -> None:
        header = rows[0]
        for row in rows[1:]:
            for k, name in enumerate(header):
                if name in picked and row[k]:
                    row[k] = f"{float(row[k]) * factor:.2f}"

    with pytest.raises(DataQualityError, match="every record was quarantined"):
        await _replay(TreasuryAdapter, request, {0: _csv_edit(edit)})


@pytest.mark.parametrize("factor", [0.1, 10.0])
def test_a_whole_balance_column_slipped_in_consecutive_quarters_is_held_where_faces_are_too_small(
    factor: float,
) -> None:
    """A filer that tags only liabilities, equity and their total in its balance-sheet identities (too few facts to
    judge a face, as HAS) has every currency balance of its three newest 10-Qs keyed at a tenth or 10x: each filing's
    balance column, taken in filing order against its earlier history, is held, the newest too."""
    full = _balance_sheet()
    small = {c: full[c] for c in ("Liabilities", "StockholdersEquity", "LiabilitiesAndStockholdersEquity")}
    records, seeded = _quarterly_balance_sheets(factor, 3, statement=small, whole_column=True)
    held, _ = sec_scale.scale_errors(records)
    got = {(records[i].concept, records[i].period_end, records[i].accession) for i in held}
    assert seeded <= got
    assert all(end in {date(2025, 12, 31), *(e for _, e, _ in seeded)} for _, end, _ in got)
    clean, _ = sec_scale.scale_errors(_quarterly_balance_sheets(1.0, 0, statement=small)[0])
    assert not clean


# ------------------------------------------------------------------------------------- review round 30 (P1)


def _sec_newest(data: dict[str, Any]) -> str:
    """The accession of the newest 10-K/10-Q in a company-facts body."""
    return str(
        max(
            (f["filed"], f["accn"])
            for c in data["facts"]["us-gaap"].values()
            for u in c["units"].values()
            for f in u
            if f.get("form") in ("10-K", "10-Q")
        )[1]
    )


def _sec_edit_newest(edit: Callable[[dict[str, Any], str], None]) -> Mutator:
    def apply(data: dict[str, Any]) -> None:
        edit(data, _sec_newest(data))

    return _json_edit(apply)


async def test_sec_periods_that_start_after_they_end_are_never_served() -> None:
    """Start and end swapped on every duration fact of the newest filing: no such period exists (none in 1.31 million
    facts of 45 filers), so those facts are left out and reported, never served."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def swap(data: dict[str, Any], newest: str) -> None:
        for c in data["facts"]["us-gaap"].values():
            for u in c["units"].values():
                for f in u:
                    if f["accn"] == newest and f.get("start") and f["start"] < f["end"]:
                        f["start"], f["end"] = f["end"], f["start"]

    resp = await _replay(SecEdgarAdapter, request, {0: _sec_edit_newest(swap)})
    facts = [f for f in resp.records if isinstance(f, FundamentalFact)]
    assert all(f.period_start is None or f.period_start <= f.period_end for f in facts)
    assert any("point_in_time" in w for w in resp.quality.warnings)
    with pytest.raises(ValueError, match="period_start after period_end"):
        _fact("2026-06-30", "2026-03-31", 1.0, "a")


@pytest.mark.parametrize("seed", ["own_end", "split", "lag2", "lag5"])
async def test_sec_filing_dates_that_cannot_be_a_filings_are_never_served(seed: str) -> None:
    """Every fact of the newest filing dated its own period end, or half of them 45 days later than the rest: one filing
    has one date, after its period closes (at least 10 days after on 3,055 filings of 45 filers), so no fact of that
    filing is served and the point-in-time check reports them."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def misdate(data: dict[str, Any], newest: str) -> None:
        main = max(
            f["end"]
            for c in data["facts"]["us-gaap"].values()
            for u in c["units"].values()
            for f in u
            if f["accn"] == newest
        )
        k = 0
        for c in data["facts"]["us-gaap"].values():
            for u in c["units"].values():
                for f in u:
                    if f["accn"] == newest:
                        if seed == "own_end":
                            f["filed"] = f["end"]
                        elif seed.startswith("lag"):  # every fact dated days after the quarter end: a look-ahead
                            f["filed"] = (date.fromisoformat(main) + timedelta(days=int(seed[3:]))).isoformat()
                        elif k % 2:
                            f["filed"] = (date.fromisoformat(f["filed"]) + timedelta(days=45)).isoformat()
                        k += 1

    clean = await _replay(SecEdgarAdapter, request)
    newest = max((f for f in clean.records if isinstance(f, FundamentalFact)), key=lambda f: f.filed).accession
    try:
        resp = await _replay(SecEdgarAdapter, request, {0: _sec_edit_newest(misdate)})
    except Stale:
        return  # the filing left out, what remains is too old to serve
    assert not any(isinstance(f, FundamentalFact) and f.accession == newest for f in resp.records)
    assert any("point_in_time" in w for w in resp.quality.warnings)
    # what remains is older figures, superseded by the filing left out (round 60)
    assert resp.freshness is not None
    assert resp.freshness.status is not Freshness.FRESH


def _share_facts(cover: Sequence[float], average: Sequence[float]) -> list[FundamentalFact]:
    """Quarterly filings, each with its cover shares outstanding and its weighted average diluted shares (synthetic)."""
    out: list[FundamentalFact] = []
    for k, (c, a) in enumerate(zip(cover, average, strict=True)):
        end = date(2024, 3, 31) + timedelta(days=91 * k)
        filed, accession = end + timedelta(days=35), f"s{k}"
        on_cover = FundamentalFact(
            cik="0000000001", concept="EntityCommonStockSharesOutstanding", taxonomy="dei", unit="shares", value=c,
            period_end=end + timedelta(days=30), form="10-Q", filed=filed, accession=accession,
        )  # fmt: skip
        mean = FundamentalFact(
            cik="0000000001", concept="WeightedAverageNumberOfDilutedSharesOutstanding", taxonomy="us-gaap",
            unit="shares", value=a, period_start=end - timedelta(days=90), period_end=end, form="10-Q", filed=filed,
            accession=accession,
        )  # fmt: skip
        out.extend((on_cover, mean))
    return out


@pytest.mark.parametrize(("side", "factor"), [("cover", 10.0), ("cover", 0.01), ("average", 10.0)])
def test_cover_shares_a_decimal_off_the_filings_own_average_are_held(side: str, factor: float) -> None:
    """The newest cover page's shares outstanding x10 or /100 (or the weighted average x10): the two sit a power of 10
    apart in one filing, and only the slipped side also breaks from the filing before, so it alone is held."""
    cover = [4.30e9, 4.31e9, 4.29e9, 4.30e9, 4.28e9]
    average = [4.32e9, 4.31e9, 4.31e9, 4.30e9, 4.29e9]
    (cover if side == "cover" else average)[-1] *= factor
    records = _share_facts(cover, average)
    held, _ = sec_scale.scale_errors(records)
    concept = (
        "EntityCommonStockSharesOutstanding" if side == "cover" else "WeightedAverageNumberOfDilutedSharesOutstanding"
    )
    assert {(records[i].concept, records[i].accession) for i in held} == {(concept, "s4")}
    clean, _ = sec_scale.scale_errors(_share_facts([*cover[:-1], 4.28e9], [*average[:-1], 4.29e9]))
    assert not clean


@pytest.mark.parametrize("weeks", [1, 3])
async def test_cot_weeks_copied_from_the_week_before_are_held(weeks: int) -> None:
    """The newest week (or three) a verbatim copy of the week before, only the date moved on: a stalled feed, not a
    report. The copies are held, so the response is as old as the last genuine week."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff", futures_only=None)
    clean = await _replay(CftcAdapter, request)

    def copy(body: str) -> str:
        rows = json.loads(body)  # newest first
        for k in range(weeks - 1, -1, -1):
            rows[k] = {**rows[k + 1], "report_date_as_yyyy_mm_dd": rows[k]["report_date_as_yyyy_mm_dd"]}
            rows[k]["id"] = _cot_id(rows[k])
        return json.dumps(rows)

    try:
        resp = await _replay(CftcAdapter, request, {0: copy})
    except Stale:
        return
    assert len(resp.quarantined) == weeks
    assert resp.as_of is not None
    assert clean.as_of is not None
    assert resp.as_of < clean.as_of
    assert any("copied_rows" in w for w in resp.quality.warnings)


async def test_treasury_copied_curves_weekend_and_holiday_rows() -> None:
    """A curve repeated for the next six days inside the year is held on those days and the day copied (neither can be
    told for the genuine one); a row dated a Saturday is
    refused (Treasury never publishes one); a row dated Labor Day is held (the bond market also closes)."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def repeat(rows: list[list[str]]) -> None:
        source = next(k for k, r in enumerate(rows) if r and r[0] == "10/01/2026")
        for k in range(source - 6, source):
            rows[k] = [rows[k][0], *rows[source][1:]]

    resp = await _replay(TreasuryAdapter, request, {0: _csv_edit(repeat)})
    assert len(resp.quarantined) == 7 * len(COLUMNS)
    assert any("copied_rows" in w for w in resp.quality.warnings)

    def dated(day: str) -> Mutator:
        def edit(rows: list[list[str]]) -> None:
            k = next(i for i, r in enumerate(rows) if r and r[0] == "10/16/2026")
            rows.insert(k, [day, *rows[k][1:]])  # rows run newest first

        return _csv_edit(edit)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(TreasuryAdapter, request, {0: dated("10/17/2026")})

    def labor_day(rows: list[list[str]]) -> None:
        k = next(i for i, r in enumerate(rows) if r and r[0] == "09/08/2026")
        shifted = [f"{float(v) + 0.01:.2f}" if v else v for v in rows[k][1:]]  # synthetic, not a copy of 09/08
        rows.insert(k + 1, ["09/07/2026", *shifted])  # older than 09/08: after it (newest first)

    resp = await _replay(TreasuryAdapter, request, {0: _csv_edit(labor_day)})
    assert {p.ts.date() for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)} == {date(2026, 9, 7)}


@pytest.mark.parametrize("seed", ["copies", "frozen_closes"])
async def test_kraken_candles_copied_forward_or_with_frozen_closes_are_held(seed: str) -> None:
    """Candle 20 repeated on the next seven days, or nine closes frozen at one price (the range widened to stay sane)
    inside the window: no market prints the same candle, or the same daily close nine days running."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)

    def edit(data: dict[str, Any]) -> None:
        candles = data.get("candles")
        if not isinstance(candles, list):
            return
        if seed == "copies":
            for k in range(21, 28):
                candles[k] = {**candles[20], "time": candles[k]["time"]}
        else:
            price = float(candles[20]["close"])
            for k in range(20, 29):
                c = candles[k]
                c["close"] = str(price)
                c["high"] = str(max(float(c["high"]), price))
                c["low"] = str(min(float(c["low"]), price))

    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    mutate = {i: _json_edit(edit) for i in range(len(cassette.interactions))}
    resp = await _replay(KrakenFuturesAdapter, request, mutate)
    assert len(resp.quarantined) in (7, 8)
    assert any(w.startswith(("copied_rows", "frozen_closes")) for w in resp.quality.warnings)


@pytest.mark.parametrize("factor", [1.3, 0.7, 1.05])
async def test_kraken_ticker_scaled_whole_is_held_against_the_pairs_index(factor: float) -> None:
    """Every price of PF_XBTUSD and its absolute funding scaled together (consistent with each other): only the index
    the pair's other contracts carry (within 0.03% of each other on the recording) shows it, so mark, index and
    funding are held."""
    fields = ("markPrice", "indexPrice", "last", "bid", "ask", "high24h", "low24h", "open24h", "vwap24h", "fundingRate")
    resp = await _derivatives(lambda t: _scale(t, factor, *fields))
    shown = {m.metric for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.symbol == "BTC/USD:USD"}
    assert not shown & {"mark_price", "index_price", "funding_rate"}


# ------------------------------------------------------------------------------------- review round 31 (P1)


def _swap_fields(row: dict[str, Any], a: str, b: str) -> None:
    if a in row and b in row:
        row[a], row[b] = row[b], row[a]


@pytest.mark.parametrize("weeks", [1, 3])
@pytest.mark.parametrize("report_type", ["legacy", "disaggregated", "tff"])
async def test_cot_long_short_swapped_with_their_shares_is_held(report_type: str, weeks: int) -> None:
    """Long and short swapped in every category of the newest week (or three) together with their printed shares of
    open interest, so the shares still agree: the positions no longer move from the week before by the changes the
    row prints, so the swapped weeks are held and no reversed net is served."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)
    clean = await _replay(CftcAdapter, request)

    def swap(body: str) -> str:
        rows = json.loads(body)  # newest first
        for row in rows[:weeks]:
            for long_f, short_f, _ in FIELDS[report_type].values():  # type: ignore[index]  # a ReportType literal
                lf = next(n for n in long_f if n in row)
                sf = next(n for n in short_f if n in row)
                _swap_fields(row, lf, sf)
                _swap_fields(row, "pct_of_oi_" + lf.replace("__positions_", "_").replace("_positions_", "_"),
                             "pct_of_oi_" + sf.replace("__positions_", "_").replace("_positions_", "_"))  # fmt: skip
        return json.dumps(rows)

    try:
        resp = await _replay(CftcAdapter, request, {0: swap})
    except Stale:
        return
    newest = sorted(r.as_of for r in clean.records if isinstance(r, PositioningReport))[-weeks:]
    assert not any(isinstance(r, PositioningReport) and r.as_of in newest for r in resp.records)
    assert any(w.startswith("printed_changes") for w in resp.quality.warnings)


def test_one_wrong_cot_week_inside_the_window_is_held_alone() -> None:
    """A week whose positions were swapped breaks its own printed change and the next week's, but the weeks either
    side reconcile through both weeks' printed changes: only that week is held."""
    days = [date(2026, 9, 1) + timedelta(days=7 * k) for k in range(6)]
    longs = [100.0, 110.0, 95.0, 120.0, 118.0, 130.0]
    rows = [{"long": (v, None if k == 0 else v - longs[k - 1])} for k, v in enumerate(longs)]
    rows[2] = {"long": (400.0, rows[2]["long"][1])}  # week 2 keyed wrong, its printed change genuine
    result = check_changes(days, rows)
    assert result.indices == (2,)
    assert check_changes(
        days, [{"long": (v, None if k == 0 else v - longs[k - 1])} for k, v in enumerate(longs)]
    ).passed


async def test_sec_second_value_for_one_fact_is_refused_whatever_its_frame() -> None:
    """The newest revenue fact repeated with a value x1.2 and no frame: one filing reports a fact once (no duplicate
    of any kind in 1.31 million facts of 45 filers), so the response is refused rather than serving both values."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def duplicate(data: dict[str, Any], newest: str) -> None:
        for c in data["facts"]["us-gaap"].values():
            for u in c["units"].values():
                fact = next((f for f in u if f["accn"] == newest and f.get("start")), None)
                if fact is not None:
                    copy = {k: v for k, v in fact.items() if k != "frame"}
                    u.append({**copy, "val": fact["val"] * 1.2})
                    return

    with pytest.raises(DataQualityError, match="duplicate"):
        await _replay(SecEdgarAdapter, request, {0: _sec_edit_newest(duplicate)})


def test_operating_income_above_revenue_holds_the_side_that_slipped() -> None:
    """Operating income x10 in the newest filing sits above its revenue (genuinely at most 66% of it on 7,093 filing
    periods): it also breaks from the prior-year figure its filing prints, revenue does not, so it alone is held."""

    def flow(concept: str, start: str, end: str, value: float, accession: str) -> FundamentalFact:
        return FundamentalFact(
            cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=value,
            period_start=date.fromisoformat(start), period_end=date.fromisoformat(end), form="10-Q",
            filed=date.fromisoformat(end) + timedelta(days=30), accession=accession,
        )  # fmt: skip

    records = [
        flow("Revenues", "2025-07-01", "2025-09-30", 22e9, "new"),
        flow("Revenues", "2026-07-01", "2026-09-30", 23e9, "new"),
        flow("OperatingIncomeLoss", "2025-07-01", "2025-09-30", 5.5e9, "new"),
        flow("OperatingIncomeLoss", "2026-07-01", "2026-09-30", 59e9, "new"),  # x10
    ]
    held = sec_scale._operating_above_revenue(records)
    assert {(records[i].concept, records[i].period_end.year) for i in held} == {("OperatingIncomeLoss", 2026)}


async def test_treasury_near_copies_and_kraken_near_copy_bars_are_held() -> None:
    """The newest three days repeating the day before (no two genuine consecutive days share more than 12 of 14
    tenors), and the newest bars repeating the bar before in open, high, low and volume with the close nudged: copies,
    held with the row they repeat, so the responses are only as fresh as the rows no copy touches."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def nudge(rows: list[list[str]]) -> None:
        for k in (3, 2, 1):  # newest first: row 1 is the newest day; an exact copy (a nudged one is a quiet day)
            rows[k] = [rows[k][0], *rows[k + 1][1:]]

    with pytest.raises(Stale):
        await _replay(TreasuryAdapter, request, {0: _csv_edit(nudge)})

    bars = _plan(KrakenFuturesAdapter, RequestKind.BARS)

    def edit(data: dict[str, Any]) -> None:
        candles = data.get("candles")
        if isinstance(candles, list):
            for k in range(len(candles) - 4, len(candles)):
                prior = candles[k - 1]
                candles[k] = {**prior, "time": candles[k]["time"], "close": str(float(prior["close"]) + 0.5)}

    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(bars))
    resp = await _replay(KrakenFuturesAdapter, bars, {i: _json_edit(edit) for i in range(len(cassette.interactions))})
    assert len(resp.quarantined) == 5  # the four copies and the bar they repeat
    assert any(w.startswith("copied_rows") for w in resp.quality.warnings)


async def test_a_suspended_kraken_contract_is_not_shown() -> None:
    def suspend(t: dict[str, Any]) -> None:
        t["suspended"] = True

    resp = await _derivatives(suspend)
    assert {m.symbol for m in resp.records if isinstance(m, CryptoDerivativeMetric)} == {"ETH/USD:USD"}
    assert any(w.startswith("stale_symbols") for w in resp.quality.warnings)


# ------------------------------------------------------------------------------------- review round 32 (P1)


def _quarterly_flows(concept: str, quarters: dict[tuple[int, int], float]) -> list[FundamentalFact]:
    """Each quarter's 10-Q reports its quarter and its year to date (synthetic figures in $M, not any filer's)."""
    ends = {1: "03-31", 2: "06-30", 3: "09-30"}
    starts = {1: "01-01", 2: "04-01", 3: "07-01"}
    out = []
    for (year, q), value in sorted(quarters.items()):
        accession = f"{year}q{q}"
        filed = date.fromisoformat(f"{year}-{ends[q]}") + timedelta(days=35)
        ytd = sum(v for (y, k), v in quarters.items() if y == year and k <= q)
        for start, amount in ((f"{year}-{starts[q]}", value), (f"{year}-01-01", ytd)):
            if q == 1 and start != f"{year}-{starts[q]}":
                continue
            fact = FundamentalFact(
                cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=amount * 1e6,
                period_start=date.fromisoformat(start), period_end=date.fromisoformat(f"{year}-{ends[q]}"),
                form="10-Q", filed=filed, accession=accession,
            )  # fmt: skip
            out.append(fact)
    return out


@pytest.mark.parametrize(("concept", "factor"), [("Revenues", 10.0), ("Revenues", -1.0), ("CostOfRevenue", 10.0),
                                                 ("OperatingIncomeLoss", -1.0), ("Revenues", 0.1)])  # fmt: skip
def test_one_quarter_slipped_beside_its_genuine_year_to_date_is_held(concept: str, factor: float) -> None:
    """The newest 10-Q's quarter keyed 10x, a tenth or with its sign reversed while its own nine months stay genuine
    (so rescaling the whole filing cannot repair the sum): nine months = the half-year before + the quarter holds
    again when that one fact is rescaled, and it sits that step (or sign) off its history, so it is held (with its
    table sibling, the nine months beside it)."""
    quarters = {(2025, 1): 16_271.0, (2025, 2): 16_743.0, (2025, 3): 17_282.0,
                (2026, 1): 17_105.0, (2026, 2): 17_788.0, (2026, 3): 18_085.0}  # fmt: skip
    records = _quarterly_flows(concept, quarters)
    target = next(
        i for i, f in enumerate(records)
        if f.accession == "2026q3" and f.period_start == date(2026, 7, 1)
    )  # fmt: skip
    slipped = [r.model_copy(update={"value": r.value * factor}) if i == target else r for i, r in enumerate(records)]
    held, _ = sec_scale.scale_errors(slipped)
    assert target in held
    # with it only its table sibling (the same filing's genuine nine months to the same date: a scale is set per table)
    assert all(slipped[i].accession == "2026q3" and slipped[i].period_end == date(2026, 9, 30) for i in held)
    clean, _ = sec_scale.scale_errors(records)
    assert not clean


@pytest.mark.parametrize("seed", ["copy1", "copy3", "milli", "wednesday"])
async def test_eia_stalled_feed_unit_slip_and_off_cadence_weeks_are_caught(ctx_factory: Any, seed: str) -> None:
    """Crude stocks (thousand barrels, never repeating to the barrel) with the newest week, or three, copied from the
    week before; the whole series in million barrels under the same unit; the newest week dated a Wednesday: copies
    (with the week they repeat) and the off-cadence week are held, the unit slip falls under the series' floor and is
    refused."""
    values = _crude()
    if seed.startswith("copy"):
        n = int(seed[-1])
        for k in range(len(values) - n, len(values)):
            values[k] = values[len(values) - n - 1]
    if seed == "milli":
        values = [(v or 0.0) / 1000 for v in values]
    body = _eia_body(values)
    if seed == "wednesday":
        body["response"]["data"][0]["period"] = "2026-10-14"
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, json=body), **SETTINGS)
    adapter = EiaAdapter(ctx)
    request = DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1"})
    try:
        if seed == "milli":
            with pytest.raises(DataQualityError, match="every record was quarantined"):
                await adapter.fetch(request)
            return
        try:
            resp = await adapter.fetch(request)
        except Stale:
            return
    finally:
        await adapter.aclose()
    copied = int(seed[-1]) if seed.startswith("copy") else 0
    assert resp.as_of == datetime(2026, 10, 9, tzinfo=UTC) - timedelta(days=7 * copied)
    assert any(w.startswith(("copied_rows", "cadence_day")) for w in resp.quality.warnings)


async def test_twelvedata_bars_on_days_the_market_does_not_trade_are_held(ctx_factory: Any) -> None:
    """An equity's daily bars with an extra bar on a Saturday and on Labor Day (synthetic prices): neither is a
    session's bar, so both are held and the genuine bars served."""
    sessions = [d for d in (date(2026, 9, 1) + timedelta(days=k) for k in range(50)) if d.weekday() < 5]
    sessions = [d for d in sessions if d != date(2026, 9, 7)]
    days = sorted([*sessions, date(2026, 9, 7), date(2026, 10, 3)])

    def bar(k: int, d: date) -> dict[str, str]:
        o, c = 100 + math.sin(k), 100 + math.cos(k)
        return {"datetime": d.isoformat(), "open": f"{o:.3f}", "high": f"{max(o, c) + 1:.3f}",
                "low": f"{min(o, c) - 1:.3f}", "close": f"{c:.3f}", "volume": str(1000 + k)}  # fmt: skip

    values = [bar(k, d) for k, d in enumerate(days)]
    body = {"meta": {"symbol": "AAPL", "interval": "1day", "type": "Common Stock"}, "values": values, "status": "ok"}
    ctx, _ = ctx_factory(
        lambda _r: httpx.Response(200, json=body),
        now=datetime(2026, 10, 20, 22, tzinfo=UTC),
        flags={"provider_twelvedata": True},
        **SETTINGS,
    )
    adapter = TwelveDataAdapter(ctx)
    try:
        resp = await adapter.fetch(DataRequest(kind=RequestKind.BARS, params={"symbol": "AAPL", "interval": "1d"}))
    finally:
        await adapter.aclose()
    shown = {b.ts.date() for b in resp.records if isinstance(b, Bar)}
    assert date(2026, 10, 3) not in shown
    assert date(2026, 9, 7) not in shown
    assert any(w.startswith("off_session") for w in resp.quality.warnings)


@pytest.mark.parametrize("seed", ["last3", "open", "middle"])
async def test_kraken_candles_that_break_the_open_close_chain_are_held(seed: str) -> None:
    """Kraken's candles open at the previous close (59 of 59 recorded): the newest three keyed x0.9, the newest open
    x1.15, or a middle candle x1.1 all break the chain, so the bars in doubt are held and none of the seeded figures
    served."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)
    clean = await _replay(KrakenFuturesAdapter, request)
    truth = {b.ts: b for b in clean.records if isinstance(b, Bar)}

    def edit(data: dict[str, Any]) -> None:
        candles = data.get("candles")
        if not isinstance(candles, list):
            return
        picks = {"last3": range(len(candles) - 3, len(candles)), "open": [len(candles) - 1], "middle": [40]}[seed]
        for k in picks:
            c = candles[k]
            if seed == "open":
                c["open"] = str(float(c["open"]) * 1.15)
                c["high"] = str(max(float(c["high"]), float(c["open"])))
            else:
                factor = 0.9 if seed == "last3" else 1.1
                for f in ("open", "high", "low", "close"):
                    c[f] = str(float(c[f]) * factor)

    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    try:
        resp = await _replay(
            KrakenFuturesAdapter, request, {i: _json_edit(edit) for i in range(len(cassette.interactions))}
        )
    except Stale:
        return
    served = [b for b in resp.records if isinstance(b, Bar)]
    assert all(b == truth[b.ts] for b in served)


# ------------------------------------------------------------------------------------- review round 33 (P1)


@pytest.mark.parametrize(
    ("concept", "taxonomy"),
    [("WeightedAverageNumberOfDilutedSharesOutstanding", "us-gaap"), ("EntityCommonStockSharesOutstanding", "dei")],
)
def test_negative_share_counts_are_held(concept: str, taxonomy: str) -> None:
    """A share count cannot be negative (none of 41,000+ facts of 45 filers is): a sign-reversed diluted or cover share
    count is held."""
    fact = FundamentalFact(
        cik="0000000001", concept=concept, taxonomy=taxonomy, unit="shares", value=-14.7e9,
        period_start=None if taxonomy == "dei" else date(2025, 9, 28), period_end=date(2026, 9, 26), form="10-K",
        filed=date(2026, 10, 30), accession="a",
    )  # fmt: skip
    held, _ = sec_scale.scale_errors([fact])
    assert held == {0}


_CAPEX = "PaymentsToAcquirePropertyPlantAndEquipment"


@pytest.mark.parametrize(
    ("concept", "factor", "end_month"),
    [("Revenues", 10.0, 12), (_CAPEX, 10.0, 12), ("Revenues", 0.1, 12), (_CAPEX, 10.0, 9)],
)
def test_revenue_or_capex_keyed_off_against_its_assets_ratio_is_held(
    concept: str, factor: float, end_month: int
) -> None:
    """The newest year's revenue or capex x10 or a tenth on its own: its ratio to the filing's total assets sits a
    power of 10 from that ratio in earlier years, and the figure sits that power from the prior year printed beside it
    (genuine growth moves the assets too), whether for a year or for nine months to date (cash-flow lines are reported
    year to date). It is held; unslipped, nothing is."""
    years = range(2020, 2027)

    def facts(slip: float) -> list[FundamentalFact]:
        out = []
        for y in years:
            accession = f"k{y}"
            for year in (y - 1, y):
                if year < 2020:
                    continue
                grow = 1.06 ** (year - 2020)
                value = (40_123e6 if concept == "Revenues" else 3_217e6) * grow
                if y == 2026 and year == 2026:
                    value *= slip
                end = date(year, 12, 31) if end_month == 12 else date(year, 9, 30)
                filed = date(y + 1, 2, 20) if end_month == 12 else date(y, 10, 30)
                form = "10-K" if end_month == 12 else "10-Q"
                out.append(FundamentalFact(
                    cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=value,
                    period_start=date(year, 1, 1), period_end=end, form=form, filed=filed, accession=accession,
                ))  # fmt: skip
                out.append(FundamentalFact(
                    cik="0000000001", concept="Assets", taxonomy="us-gaap", unit="USD", value=90_517e6 * grow,
                    period_end=end, form=form, filed=filed, accession=accession,
                ))  # fmt: skip
        return out

    records = facts(factor)
    held = sec_scale._turnover_slips(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (concept, 2026, "k2026")
    }
    assert not sec_scale._turnover_slips(facts(1.0))


# ------------------------------------------------------------------------------------- review round 34 (P1)


@pytest.mark.parametrize(
    ("line", "total"),
    [("InventoryNet", "AssetsCurrent"), ("AccountsPayableCurrent", "LiabilitiesCurrent"),
     ("LongTermDebtNoncurrent", "Liabilities")],
)  # fmt: skip
@pytest.mark.parametrize("factor", [10.0, 0.1])
def test_a_balance_line_keyed_off_against_its_total_is_held(line: str, total: str, factor: float) -> None:
    """Inventory, payables or long-term debt x10 or a tenth on its own (a small part of its total, so the part bound
    cannot see it): its ratio to the filing's total sits a power of 10 from that ratio in earlier years, and it sits
    that power from the prior year-end printed beside it. It is held; unslipped, nothing is."""

    def facts(slip: float) -> list[FundamentalFact]:
        out = []
        for y in range(2020, 2027):
            for year in (y - 1, y):
                if year < 2020:
                    continue
                grow = 1.05 ** (year - 2020)
                value = 4_127e6 * grow * (slip if (y, year) == (2026, 2026) else 1.0)
                for concept, amount in ((line, value), (total, 52_381e6 * grow)):
                    out.append(FundamentalFact(
                        cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=amount,
                        period_end=date(year, 12, 31), form="10-K", filed=date(y + 1, 2, 20), accession=f"k{y}",
                    ))  # fmt: skip
        return out

    records = facts(factor)
    held = sec_scale._turnover_slips(records)
    assert {(records[i].concept, records[i].period_end.year, records[i].accession) for i in held} == {
        (line, 2026, "k2026")
    }
    assert not sec_scale._turnover_slips(facts(1.0))


async def test_a_csv_field_past_the_reader_limit_is_a_typed_outage(ctx_factory: Any) -> None:
    """A 200 KB single-line page where the Treasury CSV should be: the csv reader's field limit error is mapped to a
    typed ProviderDown (counted on the breaker), not left to escape fetch untyped."""
    ctx, _ = ctx_factory(lambda _r: httpx.Response(200, content=b"<html>" + b"x" * 200_000 + b"</html>"))
    adapter = TreasuryAdapter(ctx)
    try:
        with pytest.raises(ProviderDown, match="malformed"):
            await adapter.fetch(DataRequest(kind=RequestKind.TREASURY_CURVE, params={"year": 2026}))
    finally:
        await adapter.aclose()


async def test_a_mark_five_percent_off_its_index_is_held() -> None:
    """Every recorded perpetual's mark is within 1% of its index: a mark x1.05 (its funding moved with it) is held with
    what is derived from it."""
    resp = await _derivatives(lambda t: _scale(t, 1.05, "markPrice", "fundingRate"))
    shown = {m.metric for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.symbol == "BTC/USD:USD"}
    assert "mark_price" not in shown


# ------------------------------------------------------------------------------------- review round 35 (P1)


def _column(
    values: Sequence[float], prior: Sequence[float], *, filed: date = date(2026, 2, 1)
) -> list[FundamentalFact]:
    """One 10-K's current column and the prior-year comparatives printed beside it (synthetic)."""
    out = []
    for k, (now, before) in enumerate(zip(values, prior, strict=True)):
        for end, value in ((date(2025, 12, 31), now), (date(2024, 12, 31), before)):
            out.append(FundamentalFact(
                cik="0000000001", concept=f"Line{k}", taxonomy="us-gaap", unit="USD", value=value,
                period_end=end, form="10-K", filed=filed, accession="k2025",
            ))  # fmt: skip
    return out


def test_a_current_column_copied_from_its_comparatives_is_held_whole() -> None:
    """Every line of the newest 10-K set to its prior-year figure: most lines equal their comparative (genuine columns
    reach 0.15 at most on 3,058 of them), so the whole current column is held, with the comparatives it repeats; a
    genuine one is not."""
    prior = [1_000e6 + 37e6 * k for k in range(12)]
    copied = _column(prior, prior)
    assert {copied[i].period_end for i in sec_scale._copied_columns(copied)} == {date(2025, 12, 31), date(2024, 12, 31)}
    genuine = _column([v * 1.07 for v in prior], prior)
    assert not sec_scale._copied_columns(genuine)


@pytest.mark.parametrize(("form", "days", "left_out"), [("10-Q", 201, True), ("10-Q", 133, False), ("10-K", 151, True),
                                                       ("10-K", 66, False), ("10-K/A", 400, False)])  # fmt: skip
def test_a_filing_dated_long_after_its_period_is_left_out(form: str, days: int, left_out: bool) -> None:
    """A 10-Q or 10-K dated past its filing window (round 35: a March 10-Q re-dated to December served old figures as
    current); genuine lags reach 133 and 66 days. An amendment is not bounded."""
    facts = [
        FundamentalFact(
            cik="0000000001", concept=f"Line{k}", taxonomy="us-gaap", unit="USD", value=1e9 + k, form=form,
            period_end=date(2026, 3, 31), filed=date(2026, 3, 31) + timedelta(days=days), accession="q",
        )
        for k in range(3)
    ]  # fmt: skip
    assert (sec_edgar._misdated_filings(facts) == {"q"}) is left_out


async def test_treasury_newest_days_replaying_older_curves_are_held() -> None:
    """The newest three days carrying the curves of three or five rows earlier: no two recorded days share every tenor
    (20,100 pairs, at most 12 of 14), so each replayed day is held, not only a copy of the day before, and with the
    newest days held the curve is refused as stale."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    for lag in (3, 5):

        def replay(rows: list[list[str]], lag: int = lag) -> None:
            for k in (1, 2, 3):  # rows[0] is the header; rows run newest first
                rows[k] = [rows[k][0], *rows[k + lag][1:]]

        try:
            resp = await _replay(TreasuryAdapter, request, {0: _csv_edit(replay)})
        except Stale:
            continue  # the replayed days held, what remains is too old to serve: refused
        held_days = {p.ts.date() for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)}
        assert len(held_days) >= 3
        assert any("copied_rows" in w for w in resp.quality.warnings)


async def test_cot_rows_of_another_commodity_under_the_code_asked_are_rejected() -> None:
    """Rows re-keyed under the code asked for but carrying another commodity's code (a market code begins with its
    commodity code on every recorded row) are rejected; several names for one code are reported."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff", futures_only=None)

    def rekeyed(body: str) -> str:
        return json.dumps([{**r, "cftc_commodity_code": "067 "} for r in json.loads(body)])

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: rekeyed})

    def renamed_newest(body: str) -> str:
        rows = json.loads(body)
        rows[0] = {**rows[0], "market_and_exchange_names": "GOLD - COMMODITY EXCHANGE INC."}
        return json.dumps(rows)

    resp = await _replay(CftcAdapter, request, {0: renamed_newest})
    assert any("market_names" in w for w in resp.quality.warnings)


async def test_a_kraken_index_slipped_alone_past_its_pairs_spread_is_held() -> None:
    """PF_XBTUSD's index x1.009 alone: the pair's other contracts carry indexes within 0.03% of each other, so it is
    held with the mark and funding (bound 0.3%)."""
    resp = await _derivatives(lambda t: _scale(t, 1.009, "indexPrice"))
    shown = {m.metric for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.symbol == "BTC/USD:USD"}
    assert "index_price" not in shown


def _filing_key(f: Any) -> tuple[Any, ...]:
    return (f.accession, f.form, f.filed, f.accepted_at, f.report_date, f.primary_document)


async def _assert_filing_row_held(mutate: Mutator, *, at_most: int = 12) -> None:
    """AAPL's recorded filings list with `mutate` applied: the list is served, rows are held (at most `at_most`, the
    seeded row and those it contradicts), and nothing is served that the genuine list does not hold as it is."""
    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)
    clean = {_filing_key(f) for f in (await _replay(SecEdgarAdapter, request)).records}
    resp = await _replay(SecEdgarAdapter, request, {0: mutate})
    assert 0 < len(resp.quarantined) <= at_most
    assert resp.records
    assert {_filing_key(f) for f in resp.records} <= clean
    assert any(c.name == "filing_rows" and not c.passed and not c.blocking for c in resp.quality.checks)


async def test_a_filings_list_row_accepted_in_the_future_is_rejected() -> None:
    """The newest filing's acceptance time moved to 2031, or its report date to 2030: no filing of 2026 carries them
    (none of the 149,478 rows of 122 filers' lists does), so the row is held and the rest of the list served (round
    57: a row failing its checks had refused the list whole, which the checks did to 41 genuine lists of 122)."""
    for field, value in (("acceptanceDateTime", "2031-01-01T12:00:00.000Z"), ("reportDate", "2030-12-31")):

        def edit(data: dict[str, Any], field: str = field, value: str = value) -> None:
            data["filings"]["recent"][field][0] = value

        await _assert_filing_row_held(_json_edit(edit))


@pytest.mark.parametrize("val", [True, 10**400])
async def test_a_company_fact_that_is_no_number_fails_the_schema(val: object) -> None:
    """A fact valued true (served as 1.0 before) or an integer past a float's range (an untyped overflow before): the
    row fails the schema, a typed refusal like any malformed row, never a number served or an outage."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def edit(data: dict[str, Any], newest: str) -> None:
        facts = data["facts"]["us-gaap"]["Assets"]["units"]["USD"]
        target = next(f for f in facts if f["accn"] == newest)
        target["val"] = val

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _sec_edit_newest(edit)})


async def test_a_kraken_candle_sent_twice_is_reported() -> None:
    """The newest candle sent twice: CCXT keeps one, and the response says so rather than passing over it."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)

    def edit(data: dict[str, Any]) -> None:
        candles = data.get("candles")
        if isinstance(candles, list):
            candles.append(dict(candles[-1]))

    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    mutate = {i: _json_edit(edit) for i in range(len(cassette.interactions))}
    resp = await _replay(KrakenFuturesAdapter, request, mutate)
    assert any(w.startswith("repeated_candles") for w in resp.quality.warnings)


def test_a_licence_override_is_never_looser_than_the_adapters() -> None:
    """A response's own terms can only narrow the adapter's: a right is granted where both grant it, and the longer
    delay holds (round 34: base.py took an override as given)."""
    from rd_data.licence import ALL_MODES, NO_MODES, LicenceTerms, stricter  # noqa: PLC0415 - local to this test

    adapter = LicenceTerms(
        display_allowed=NO_MODES, derived_data_allowed=ALL_MODES, redistribution_allowed=False,
        commercial_use_allowed=True, delay_minutes=15, attribution_text="vendor", terms_verified=True,
    )  # fmt: skip
    looser = LicenceTerms(
        display_allowed=ALL_MODES, derived_data_allowed=ALL_MODES, redistribution_allowed=True,
        commercial_use_allowed=True, delay_minutes=0, attribution_text="series", terms_verified=True,
    )  # fmt: skip
    served = stricter(adapter, looser)
    assert served.display_allowed == NO_MODES
    assert not served.redistribution_allowed
    assert served.delay_minutes == 15
    assert stricter(adapter, None) is adapter


# ------------------------------------------------------------------------------------- P1 review round 36


async def test_a_cot_spreading_position_off_its_printed_share_or_change_is_not_served() -> None:
    """The newest week's other-reportables spreading x2: alone it disagrees with its printed share of open interest
    (all 960 recorded spreading shares are within 0.05 points), so the row fails the schema; moved with its share,
    it no longer follows from the week before by its printed change (all 944 recorded within 1 contract), so that
    week is held."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff", futures_only=None)
    field, share = "other_rept_positions_spread", "pct_of_oi_other_rept_spread"

    def doubled(body: str, *, with_share: bool = False) -> str:
        rows = json.loads(body)
        rows[0][field] = str(2 * int(rows[0][field]))
        if with_share:
            rows[0][share] = f"{2 * float(rows[0][share]):.1f}"
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: doubled})
    try:
        resp = await _replay(CftcAdapter, request, {0: functools.partial(doubled, with_share=True)})
    except Stale:
        return  # the newest week held leaves the series stale: refused, as the D-038 catalogue allows
    held = [r for r in resp.quarantined if isinstance(r, PositioningReport)]
    assert held
    newest = max(r.as_of for r in held)
    assert not any(isinstance(r, PositioningReport) and r.as_of == newest for r in resp.records)


@pytest.mark.parametrize("form", ["10-Q", "8-K"])
async def test_a_filings_list_report_date_after_its_filing_is_rejected(form: str) -> None:
    """A 10-Q reporting on a period that ends after it was filed, or an 8-K on an event after it: held. Of 76,003
    genuine rows of 122 filers with a report date, only proxy and information statements and a redemption notice (874
    rows) report after filing."""

    def edit(data: dict[str, Any]) -> None:
        recent = data["filings"]["recent"]
        k = recent["form"].index(form)
        recent["reportDate"][k] = (date.fromisoformat(recent["filingDate"][k]) + timedelta(days=30)).isoformat()

    await _assert_filing_row_held(_json_edit(edit))


def test_an_amendment_does_not_make_old_figures_current() -> None:
    """A stale filer's last 10-Q relabelled 10-Q/A and re-dated: amendments restate periods already reported, so only
    original filings date the response; amendments date it only when nothing else is shown."""
    facts = [
        *_filing([("Revenues", 2025, 10e9)], accession="orig"),
        *_filing([("Revenues", 2024, 9e9)], accession="amend"),
    ]
    for f in facts:
        if f.accession == "amend":
            object.__setattr__(f, "form", "10-K/A")
    assert sec_edgar._dating({"orig", "amend"}, facts) == {"orig"}
    assert sec_edgar._dating({"amend"}, facts) == {"amend"}


@pytest.mark.parametrize(("concept", "unit"), [("NetIncomeLoss", "EUR"), ("Revenues", "shares")])
def test_a_fact_relabelled_out_of_the_reporting_currency_is_held(concept: str, unit: str) -> None:
    """Net income relabelled EUR, or revenue relabelled shares, in every period of the newest filing of a filer that
    reported them in USD in every earlier filing: held. A euro line beside its dollar total in the same filing is left
    to unit_class_slips, which holds a money headline's copy in another unit (round 56). (The current cell relabelled
    alone, its comparatives left in USD, is held by _relabelled_cells.)"""
    years = (2022, 2023, 2024)
    rows = [("Revenues", y, 10e9 + y) for y in years] + [("NetIncomeLoss", y, 1e9 + y) for y in years]
    records = [f for y in years for f in _filing([r for r in rows if r[1] == y], accession=str(y))]
    newest = _filing([("Revenues", 2025, 11e9), ("NetIncomeLoss", 2025, 1.1e9)], accession="new")
    for f in newest:
        if f.concept == concept:
            object.__setattr__(f, "unit", unit)
    records += newest
    held = sec_scale._unit_slips(records)
    assert {(records[i].concept, records[i].accession) for i in held} == {(concept, "new")}
    beside = _filing([(concept, 2025, 0.4e9)], accession="new", unit="EUR")
    restored = [
        *records[: -len(newest)],
        *_filing([("Revenues", 2025, 11e9), ("NetIncomeLoss", 2025, 1.1e9)], accession="new"),
        *beside,
    ]
    assert not sec_scale._unit_slips(restored)


def _quarterly(concept: str, start: date, end: date, value: float, *, form: str = "10-Q") -> FundamentalFact:
    return FundamentalFact(
        cik="0000000001",
        concept=concept,
        taxonomy="us-gaap",
        unit="USD",
        value=value,
        period_start=start,
        period_end=end,
        form=form,
        filed=end + timedelta(days=30),
        accession=f"{form}-{end.isoformat()}",
    )


def test_a_quarter_relabelled_as_six_months_is_held() -> None:
    """Synthetic: a third quarter's revenue re-labelled April to September in its 10-Q. Nine months less the first
    quarter gives the six months; the relabelled figure is a quarter's, so it is held. The genuine six months (that
    difference) and a monthly figure with no parts to check are not."""
    year = _quarterly("Revenues", date(2025, 1, 1), date(2025, 12, 31), 48e9, form="10-K")
    q1 = _quarterly("Revenues", date(2026, 1, 1), date(2026, 3, 31), 12e9)
    nine = _quarterly("Revenues", date(2026, 1, 1), date(2026, 9, 30), 39e9)
    relabelled = _quarterly("Revenues", date(2026, 4, 1), date(2026, 9, 30), 13.4e9)
    records = [year, q1, nine, relabelled]
    assert sec_scale._relabelled_periods(records) == {3}
    object.__setattr__(relabelled, "value", 27e9)
    monthly = _quarterly("Revenues", date(2026, 9, 1), date(2026, 9, 30), 4.5e9)
    assert sec_scale._relabelled_periods([*records, monthly]) == set()


@pytest.mark.parametrize("factor", [10.0, 0.1])
def test_cash_flow_totals_slipped_beside_a_change_in_cash_tagged_before_exchange_rates_are_held(factor: float) -> None:
    """Synthetic: operating, investing and financing cash flows x10 (or a tenth) with the change in cash left
    genuine, in a filer that tags that change only before exchange-rate effects (HD): the totals no longer add up to
    it, and they are the side of the relation that sits a decimal from its history."""
    tag = sec_scale._CASH_CHANGE_BEFORE_FX[0]
    change = (2e9, -1e9, 3e9, 1e9, 2e9)  # synthetic round figures, not any filer's
    operating = (30e9, 32e9, 35e9, 36e9, 38e9)
    investing = (-15e9, -18e9, -17e9, -20e9, -21e9)
    rows = {
        tag: change,
        "NetCashProvidedByUsedInOperatingActivities": operating,
        "NetCashProvidedByUsedInInvestingActivities": investing,
        "NetCashProvidedByUsedInFinancingActivities": tuple(
            c - o - i for c, o, i in zip(change, operating, investing, strict=True)
        ),
    }
    seeded = set(rows) - {tag}
    records = _seeded({**rows, **_genuine_lines()}, seeded, factor, _YEARS, instants=False)
    held, _ = sec_scale.scale_errors(records)
    assert {records[i].concept for i in held if records[i].period_end.year == 2025} >= seeded


def test_the_larger_side_search_stays_bounded_in_a_large_relation_system() -> None:
    """Round 37: the larger-side search walked every subset of a system's terms before skipping all but those whose
    held side has at most MAX_GROUP_IN_LARGE_SYSTEM terms, so one large system of a real filer ran for hours. A
    system with more terms than any such split allows is now left at once; no record or relation is read."""
    held = sec_scale._larger_side(
        [],
        system=[],
        broken=[],
        neighbours=sec_scale._Neighbours([], [], {}),
        terms=list(range(40)),
        factors=sec_scale.DECIMAL_RESCALES,
        explained=set(),
    )
    assert held == set()


# ------------------------------------------------------------------------------------- review round 37 (P1)


def _synthetic_filing(
    accession: str, filed: date, rows: Sequence[tuple[str, date | None, date, float]], *, form: str = "10-Q"
) -> list[FundamentalFact]:
    """One synthetic filing: (concept, start, end, value) rows, instants without a start."""
    return [
        FundamentalFact(
            cik="0000000001",
            concept=concept,
            taxonomy="us-gaap",
            unit="USD",
            value=value,
            period_start=start,
            period_end=end,
            form=form,
            filed=filed,
            accession=accession,
        )
        for concept, start, end, value in rows
    ]


_Q2 = (date(2026, 4, 1), date(2026, 6, 30))
_Q3 = (date(2026, 7, 1), date(2026, 9, 30))
_Q3_PRIOR = (date(2025, 7, 1), date(2025, 9, 30))


def _flows(period: tuple[date, date], base: float, step: float, n: int = 12) -> list[tuple[str, date, date, float]]:
    return [(f"Flow{k}", period[0], period[1], base + step * k) for k in range(n)]


def _balances(end: date, base: float, step: float, n: int = 12) -> list[tuple[str, None, date, float]]:
    return [(f"Balance{k}", None, end, base + step * k) for k in range(n)]


def test_a_balance_sheet_copied_from_its_own_comparative_is_held_while_its_flows_stand() -> None:
    """Synthetic: a 10-Q whose balance sheet is its prior year-end's (every balance line equal to the comparative it
    prints) while its quarter's flows are genuine. The whole column is only half copied, so the column test missed
    it; each part is judged alone (genuine balance parts reach 0.222 at most), and only the balances are held, with
    the comparatives they repeat."""
    year_end = date(2025, 12, 31)
    rows = [
        *_balances(_Q3[1], 500e6, 41e6),
        *_balances(year_end, 500e6, 41e6),
        *_flows(_Q3, 90e6, 7e6, 16),
        *_flows(_Q3_PRIOR, 80e6, 6e6, 16),
    ]  # 12 of 28 lines copied: under half of the whole column
    records = _synthetic_filing("q3", date(2026, 11, 1), rows)
    held = sec_scale._copied_columns(records)
    assert {(records[i].period_start, records[i].period_end) for i in held} == {(None, _Q3[1]), (None, year_end)}
    genuine = _synthetic_filing("q3", date(2026, 11, 1), [*_balances(_Q3[1], 530e6, 43e6), *rows[12:]])
    assert not sec_scale._copied_columns(genuine)


def test_a_quarter_carried_forward_from_the_previous_filing_is_held() -> None:
    """Synthetic: the newest 10-Q's quarter flows equal the previous 10-Q's (the last quarter keyed again) while its
    prior-year comparatives differ. Against the previous filing's current figures genuine quarter parts reach 0.296;
    the carried part is held with the quarter it repeats, a genuine next quarter is not."""
    q2 = _synthetic_filing("q2", date(2026, 8, 1), _flows(_Q2, 90e6, 7e6))
    carried = _synthetic_filing("q3", date(2026, 11, 1), [*_flows(_Q3, 90e6, 7e6), *_flows(_Q3_PRIOR, 70e6, 5e6)])
    records = q2 + carried
    held = sec_scale._copied_columns(records)
    assert {records[i].accession for i in held} == {"q2", "q3"}
    assert all(records[i].period_end == (_Q3[1] if records[i].accession == "q3" else _Q2[1]) for i in held)
    genuine = _synthetic_filing("q3", date(2026, 11, 1), [*_flows(_Q3, 95e6, 8e6), *_flows(_Q3_PRIOR, 70e6, 5e6)])
    assert not sec_scale._copied_columns(q2 + genuine)


def test_a_filing_dated_back_onto_the_previous_filings_period_is_held_unless_it_refiles_it() -> None:
    """Synthetic: the newest 10-Q's dates moved back a quarter, so it reports the previous 10-Q's period with the next
    quarter's figures, or a 53-week year moved back three months to end 6 days after the last quarter (genuine
    consecutive original filings end at least 84 days apart, but for 3 same-day re-filings of the same figures). The
    whole later filing is held; a re-filing of the same figures is not."""
    q2 = _synthetic_filing("q2", date(2026, 8, 1), [*_flows(_Q2, 90e6, 7e6), *_balances(_Q2[1], 500e6, 41e6)])
    shifted = _synthetic_filing("q3", date(2026, 11, 1), [*_flows(_Q2, 97e6, 8e6), *_balances(_Q2[1], 520e6, 44e6)])
    records = q2 + shifted
    assert {records[i].accession for i in sec_scale._copied_columns(records)} == {"q3"}
    assert len(sec_scale._copied_columns(records)) == len(shifted)
    nearly = _synthetic_filing("q3", date(2026, 11, 1), [*_flows((date(2026, 4, 7), date(2026, 7, 6)), 97e6, 8e6)])
    assert {records[i].accession for i in sec_scale._copied_columns(q2 + nearly)} == {"q3"}  # 6 days on (DIS)
    refiled = _synthetic_filing(
        "q2b",
        date(2026, 8, 9),
        [(c, s, e, v) for c, s, e, v in ((f.concept, f.period_start, f.period_end, f.value) for f in q2)],
    )
    assert not sec_scale._copied_columns(q2 + refiled)


@pytest.mark.parametrize("days", [-1, 1, 2])
async def test_a_cot_week_dated_off_its_tuesday_fails_the_schema(days: int) -> None:
    """The newest week dated the Monday before its Tuesday (no holiday), or the Wednesday or Thursday after it: of 360
    recorded rows 354 are Tuesdays and 6 the Monday before Veterans Day, so the row is malformed (it was served as of
    that day). A Monday before a Tuesday federal holiday stands."""
    assert cftc._report_day("2025-11-10") == date(2025, 11, 10)
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        cftc._report_day("20261013")
    with pytest.raises(ValueError, match="not a Tuesday"):
        cftc._report_day("2025-11-17")
    request = _plan(CftcAdapter, RequestKind.COT, report_type="legacy", futures_only=None)

    def moved(body: str) -> str:
        rows = json.loads(body)
        day = date.fromisoformat(rows[0]["report_date_as_yyyy_mm_dd"][:10]) + timedelta(days=days)
        rows[0]["report_date_as_yyyy_mm_dd"] = f"{day.isoformat()}T00:00:00.000"
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: moved})


@pytest.mark.parametrize("val", ["1_000", " 42 "])
async def test_a_company_fact_sent_as_a_string_fails_the_schema(val: str) -> None:
    """Every value of 45 filers' facts is a JSON number: a string, even one float() reads, is a malformed row."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def edit(data: dict[str, Any], newest: str) -> None:
        facts = data["facts"]["us-gaap"]["Assets"]["units"]["USD"]
        next(f for f in facts if f["accn"] == newest)["val"] = val

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _sec_edit_newest(edit)})


async def test_a_duration_fact_with_an_empty_start_fails_the_schema() -> None:
    """A newest-filing revenue whose start is "" was served as an instant: every start of 45 filers' facts is a date,
    so the row is malformed."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def edit(data: dict[str, Any], newest: str) -> None:
        for body in data["facts"]["us-gaap"].values():
            for facts in body["units"].values():
                for f in facts:
                    if f["accn"] == newest and f.get("start"):
                        f["start"] = ""
                        return

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _sec_edit_newest(edit)})


async def test_a_subnormal_company_fact_is_judged_not_an_outage() -> None:
    """A newest-filing fact of 5e-324 against its total underflowed a quotient to 0 and the QA's own math error became
    an outage on the breaker; logs are now taken apart, and the response is judged like any other."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def edit(data: dict[str, Any], newest: str) -> None:
        for body in data["facts"]["us-gaap"].values():
            for facts in body["units"].values():
                for f in facts:
                    if f["accn"] == newest and not f.get("start") and f["val"] > 0:
                        f["val"] = 5e-324

    with contextlib.suppress(DataQualityError, Stale):  # held or refused by QA is fine; an outage is not
        await _replay(SecEdgarAdapter, request, {0: _sec_edit_newest(edit)})
    assert sec_scale._log_ratio(5e-324, 1e12) < -330


@pytest.mark.parametrize("mark", ["NaN", "Infinity"])
async def test_a_ticker_mark_ccxt_cannot_divide_by_is_a_rejected_row_not_an_outage(mark: str) -> None:
    """One ticker's markPrice "NaN" or "Infinity" made CCXT's funding parse raise for every ticker (an outage on the
    breaker); that ticker is now a rejected row, a typed schema refusal like any malformed ticker."""
    with pytest.raises(DataQualityError, match="schema"):
        await _derivatives(lambda t: t.__setitem__("markPrice", mark))


# ------------------------------------------------------------------------------------- review round 38 (P1)

_YTD = (date(2026, 1, 1), date(2026, 9, 30))
_YTD_PRIOR = (date(2025, 1, 1), date(2025, 9, 30))


def _third_quarter(**current: tuple[date, date]) -> list[FundamentalFact]:
    """Synthetic: a third-quarter 10-Q with revenue for the quarter and the nine months, operating cash flow for the
    nine months, each beside its comparative a year earlier; `current` relabels a current figure's period."""
    rows: list[tuple[str, date | None, date, float]] = [
        ("Revenues", *current.get("revenue_quarter", _Q3), 30e9),
        ("Revenues", *_YTD, 88e9),
        ("Revenues", *_Q3_PRIOR, 28e9),
        ("Revenues", *_YTD_PRIOR, 81e9),
        ("NetCashProvidedByUsedInOperatingActivities", *current.get("cash_ytd", _YTD), 21e9),
        ("NetCashProvidedByUsedInOperatingActivities", *_YTD_PRIOR, 19e9),
        *_flows(_Q3, 90e6, 7e6),
        *_flows(_Q3_PRIOR, 80e6, 6e6),
    ]
    return _synthetic_filing("q3", date(2026, 11, 1), rows)


@pytest.mark.parametrize(
    ("relabel", "concept"),
    [
        ({"cash_ytd": _Q3}, "NetCashProvidedByUsedInOperatingActivities"),
        ({"revenue_quarter": (date(2025, 10, 1), date(2026, 9, 30))}, "Revenues"),
    ],
)
def test_a_headline_flow_relabelled_to_a_length_its_comparatives_lack_is_held(
    relabel: dict[str, tuple[date, date]], concept: str
) -> None:
    """Synthetic: a 10-Q's nine-month operating cash flow labelled as the quarter, or its quarter's revenue as the
    trailing year, beside comparatives of the true lengths (both were served fresh). Of 21,417 genuine headline
    concept-filings none has a current length with no comparative of that length while a comparative's length has no
    current figure, so the relabelled figure is held and nothing else."""
    assert not sec_scale._unpaired_lengths(_third_quarter())
    records = _third_quarter(**relabel)
    assert {records[i].concept for i in sec_scale._unpaired_lengths(records)} == {concept}


def test_a_ten_k_year_relabelled_as_its_fourth_quarter_is_held_not_a_quarter_beside_its_year() -> None:
    """Synthetic: a 10-K whose full-year revenue is labelled as the fourth quarter, beside last year's full year, is
    held; a genuine fourth quarter printed beside the current full year (Ford 2011, Hasbro 2013) is not."""
    year, prior = (date(2026, 1, 1), date(2026, 12, 31)), (date(2025, 1, 1), date(2025, 12, 31))
    q4 = (date(2026, 10, 1), date(2026, 12, 31))
    genuine = [("Revenues", *year, 120e9), ("Revenues", *q4, 31e9), ("Revenues", *prior, 110e9)]
    relabelled = [("Revenues", *q4, 120e9), ("Revenues", *prior, 110e9)]
    rest = [*_flows(year, 90e6, 7e6), *_flows(prior, 80e6, 6e6)]
    assert not sec_scale._unpaired_lengths(_synthetic_filing("k", date(2027, 2, 1), [*genuine, *rest], form="10-K"))
    records = _synthetic_filing("k", date(2027, 2, 1), [*relabelled, *rest], form="10-K")
    assert {(records[i].concept, records[i].value) for i in sec_scale._unpaired_lengths(records)} == {
        ("Revenues", 120e9)
    }


async def test_two_kraken_tickers_with_their_symbols_exchanged_are_rejected_rows() -> None:
    """Synthetic: PF_XBTUSD and PF_ETHUSD exchange `symbol` (their pairs left as they were), so CCXT served ETH's mark,
    index and open interest as BTC's, fresh. Every recorded ticker's symbol begins with its pair's base and quote, so
    both are rejected rows and the response is a typed schema refusal."""

    def swap(body: str) -> str:
        data = json.loads(body)
        for t in data.get("tickers", []):
            t["symbol"] = {"PF_XBTUSD": "PF_ETHUSD", "PF_ETHUSD": "PF_XBTUSD"}.get(t.get("symbol"), t.get("symbol"))
        return json.dumps(data)

    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), swap))
    assert kraken_futures._symbol_matches_pair({"symbol": "PF_ANTHROPICXUSD", "pair": "ANTHROPICx:USD"})
    assert not kraken_futures._symbol_matches_pair({"symbol": "PF_ETHUSD", "pair": "XBT:USD"})


async def test_another_contracts_ticker_under_a_perpetuals_symbol_and_pair_is_held_whole() -> None:
    """Synthetic: PF_ETHUSD's ticker sent as PF_XBTUSD with BTC's pair (and BTC's as ETH's). The marks were held by
    the pair-index check but ETH's open interest and volume were served as BTC's; a ticker whose index is off its
    pair's other contracts now has every figure held (no recorded ticker's index is), so the request is refused."""
    names = {"PF_XBTUSD": ("PF_ETHUSD", "ETH:USD"), "PF_ETHUSD": ("PF_XBTUSD", "XBT:USD")}

    def swap(body: str) -> str:
        data = json.loads(body)
        for t in data.get("tickers", []):
            if t.get("symbol") in names:
                t["symbol"], t["pair"] = names[t["symbol"]]
        return json.dumps(data)

    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    with pytest.raises(DataQualityError, match="quarantined"):  # both requested tickers held: nothing to show
        await _replay(KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), swap))
    assert kraken_futures._index_off_pair(
        {"BTC/USD:USD": {"info": {"symbol": "PF_XBTUSD", "pair": "XBT:USD", "indexPrice": 2459.46}}},
        {"BTC/USD:USD"},
        [{"symbol": "PI_XBTUSD", "pair": "XBT:USD", "indexPrice": 83412.27}],
    ) == ["BTC/USD:USD"]


@pytest.mark.parametrize(
    ("concept", "unit"),
    [("EarningsPerShareDiluted", "USD/shares"), ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares")],
)
def test_shares_or_a_per_share_figure_relabelled_as_money_is_held(concept: str, unit: str) -> None:
    """Synthetic: diluted EPS or diluted shares reported per share or in shares for three filings, then in USD (the
    value kept). Only the reporting currency was watched, so it was served; no genuine fact moves shares or a
    per-share figure into a currency, so the USD fact is held, even beside one in the old unit."""

    def fact(acc: str, filed: date, u: str, value: float) -> FundamentalFact:
        return FundamentalFact(
            cik="0000000001", concept=concept, taxonomy="us-gaap", unit=u, value=value,
            period_start=date(filed.year - 1, 1, 1), period_end=date(filed.year - 1, 12, 31),
            form="10-K", filed=filed, accession=acc,
        )  # fmt: skip

    records = [fact(f"k{y}", date(y, 2, 1), unit, 8.9 + y - 2023) for y in (2023, 2024, 2025)]
    relabelled = [*records, fact("k2026", date(2026, 2, 1), "USD", 11.9)]
    beside = [*relabelled, fact("k2026", date(2026, 2, 1), unit, 11.9)]
    assert not sec_scale._unit_slips(records)
    assert {relabelled[i].unit for i in sec_scale._unit_slips(relabelled)} == {"USD"}
    assert {beside[i].unit for i in sec_scale._unit_slips(beside)} == {"USD"}


async def test_a_cot_window_dated_back_a_week_fails_its_row_ids() -> None:
    """Synthetic: every row's report date moved back 7 days (a Tuesday still), the rows' ids left as they were. The
    window was served fresh with each week labelled as the one before; each id names its true report date and market
    code (360 of 360 recorded rows), so the rows are malformed."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="legacy", futures_only=None)

    def back(body: str) -> str:
        rows = json.loads(body)
        for r in rows:
            day = date.fromisoformat(r["report_date_as_yyyy_mm_dd"][:10]) - timedelta(days=7)
            r["report_date_as_yyyy_mm_dd"] = f"{day.isoformat()}T00:00:00.000"
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: back})
    row = {"id": "261013067651F", "cftc_contract_market_code": "067651", "futonly_or_combined": "FutOnly"}
    cftc._id_matches(row, "2026-10-13")
    with pytest.raises(ValueError, match="does not name"):
        cftc._id_matches(row, "2026-10-06")


async def test_a_ticker_map_row_pointing_at_another_registrants_cik_is_left_out() -> None:
    """Synthetic: AAPL's row given MSFT's CIK, its title kept. Apple resolved to Microsoft's filings, which pass the
    facts' subject check. No recorded CIK carries two registrant names, so both tickers on that CIK are left out
    with a warning; the rest of the map is served."""
    request = _plan(SecEdgarAdapter, RequestKind.INSTRUMENTS)

    def point(body: str) -> str:
        data = json.loads(body)
        for row in data.values():
            if row["ticker"] == "AAPL":
                row["cik_str"] = 789019
        return json.dumps(data)

    resp = await _replay(SecEdgarAdapter, request, {0: point})
    shown = {r.symbol for r in resp.records if isinstance(r, Instrument)}
    assert not shown & {"AAPL", "MSFT"}
    assert "GOOGL" in shown
    assert any("unique_registrant" in w for w in resp.quality.warnings)


async def test_a_treasury_newest_day_missing_a_tenor_is_dated_back_with_a_warning() -> None:
    """The newest day's 10-year yield left blank: the response is dated by the day before's full curve (labelled
    stale where that is too old), and a warning now names the missing tenor."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE, year=2026)
    clean = await _replay(TreasuryAdapter, request)
    resp = await _replay(TreasuryAdapter, request, {0: _set_latest("10 Yr", "")})
    assert resp.as_of is not None
    assert clean.as_of is not None
    assert resp.as_of < clean.as_of
    assert any(w.startswith("missing_tenors") and "10Y" in w for w in resp.quality.warnings)


# ------------------------------------------------------------------------------------- review round 39 (P1)


def _newest(data: dict[str, Any], concept: str) -> dict[str, Any]:
    """The recorded AMZN fact of the concept in its newest 10-Q or 10-K's current column."""
    facts = [f for f in data["facts"]["us-gaap"][concept]["units"]["USD"] if f.get("form") in ("10-Q", "10-K")]
    newest = max(f["filed"] for f in facts)
    return max((f for f in facts if f["filed"] == newest), key=lambda f: (f["end"], f.get("start", "")))


@pytest.mark.parametrize("zero", [0, -0.0])
@pytest.mark.parametrize("concept", ["NetIncomeLoss", "Assets"])
async def test_a_headline_line_set_to_zero_is_held(concept: str, zero: float) -> None:
    """The newest filing's net income or total assets set to 0 (or -0.0): a 0 has no logarithm, so every scale and
    relation check skipped it and it was served fresh. Of 184,903 genuine facts of these headline lines one is 0."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    target: dict[str, Any] = {}

    def seed(data: dict[str, Any]) -> None:
        fact = _newest(data, concept)
        target.update(fact)
        fact["val"] = zero

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == concept and f.accession == target["accn"]
        and f.period_end.isoformat() == target["end"]
    ]  # fmt: skip
    assert served == []
    assert any(isinstance(f, FundamentalFact) and f.value == 0 for f in resp.quarantined)


async def test_a_filing_relabelled_as_a_twenty_f_or_ifrs_facts_are_not_served() -> None:
    """Foreign issuers' 20-F and 40-F facts (IFRS concepts, no filing window) had none of the checks: revenue x10
    and flipped profits were served at SAP, Philips, Barrick and RBC, and a 10-Q relabelled 20-F and re-dated was
    served fresh. Their facts are left out, IFRS facts with them, and a filer with nothing else is named as such."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    clean = await _replay(SecEdgarAdapter, request)
    newest = max(f.accession for f in clean.records if isinstance(f, FundamentalFact) and f.filed == clean.as_of)

    def ifrs(data: dict[str, Any]) -> None:
        fact = {**_newest(data, "RevenueFromContractWithCustomerExcludingAssessedTax"), "val": 1e15}
        data["facts"]["ifrs-full"] = {"Revenue": {"units": {"USD": [fact]}}}

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(ifrs)})
    assert not any(isinstance(f, FundamentalFact) and f.taxonomy == "ifrs-full" for f in resp.records)

    def relabel_newest(data: dict[str, Any]) -> None:
        for body in data["facts"]["us-gaap"].values():
            for facts in body["units"].values():
                for f in facts:
                    if f.get("accn") == newest:
                        f["form"] = "20-F"

    with pytest.raises(Stale):  # the newest 10-Q's figures are not served as a current 20-F's
        await _replay(SecEdgarAdapter, request, {0: _json_edit(relabel_newest)})

    def all_foreign(data: dict[str, Any]) -> None:
        for taxonomy in data["facts"].values():
            for body in taxonomy.values():
                for facts in body["units"].values():
                    for f in facts:
                        f["form"] = "20-F"

    with pytest.raises(NotFound, match="20-F or 40-F"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(all_foreign)})


def test_lines_moved_to_an_accession_of_their_own_hold_both_parts() -> None:
    """Synthetic: one line of a filing moved, x10, to an accession of its own with the filing's date and form. It sat
    outside its filing's relations and was served; both parts are now held whole. A same-day amendment that re-files
    every line (CVX's 10-Q/A of 2022-05-04, the one genuine pair) holds nothing."""
    lines = [(f"Line{k}", 2025, 1e9 * (k + 1)) for k in range(12)]
    main = _filing(lines[1:], accession="main")
    moved = _filing([(lines[0][0], 2025, lines[0][2] * 10)], accession="moved")
    assert {f.accession for i, f in enumerate([*main, *moved]) if i in sec_scale._split_filings([*main, *moved])} == {
        "main",
        "moved",
    }
    refiled = _filing(lines, accession="amended", form="10-K/A")
    assert not sec_scale._split_filings([*_filing(lines, accession="original"), *refiled])


@pytest.mark.parametrize("field", ["accn", "form"])
@pytest.mark.parametrize("value", [None, 5])
async def test_a_fact_without_a_string_accession_or_form_is_malformed(field: str, value: object) -> None:
    """An accession of null or 5 was read as "None" or "5", a filing of its own; a null form was dropped without a
    word. Every genuine fact carries both as strings (1.38 million facts of 45 filers): such a row is malformed."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def seed(data: dict[str, Any]) -> None:
        _newest(data, "RevenueFromContractWithCustomerExcludingAssessedTax")[field] = value

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})


# ------------------------------------------------------------------------------------- review round 40 (P1)


def _quarter_fact(concept: str, value: float, end: date, accession: str, form: str = "10-Q") -> FundamentalFact:
    filed = end + timedelta(days=35)
    return FundamentalFact(
        cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=value,
        period_start=end - timedelta(days=90), period_end=end, form=form, filed=filed, accession=accession,
    )  # fmt: skip


def test_a_headline_cell_dated_a_day_off_its_column_is_held() -> None:
    """Synthetic: the newest 10-K's revenue x10 with its period end moved a day earlier. It no longer paired with its
    column, so the checks that would hold it skipped it (AAPL, MSFT served fresh); no genuine headline fact of an
    original filing ends 1 to 14 days off its column (109,868 of 45 filers)."""
    rows = [(f"Line{k}", 2025, 1e9 * (k + 1)) for k in range(6)] + [("Revenues", 2025, 4.8e12)]
    records = _filing(rows, accession="new")
    assert not sec_scale._shifted_ends(records)
    rev = next(f for f in records if f.concept == "Revenues")
    object.__setattr__(rev, "period_end", date(2025, 12, 30))
    assert {records[i].concept for i in sec_scale._shifted_ends(records)} == {"Revenues"}


@pytest.mark.parametrize("unit", ["EUR", "JPY", "shares"])
def test_the_current_cell_alone_relabelled_out_of_the_reporting_currency_is_held(unit: str) -> None:
    """Synthetic: the newest 10-K's revenue relabelled EUR, JPY or shares, its comparative left in USD. The unit check
    judged the concept across filings, and the filing still reported it in USD, so it was served; of 552,004 genuine
    concept-filing pairs none carries a current-period cell only in another currency. A euro debt face amount at a
    comparative date and an award term in years ('pure') are served."""
    rows = [(f"Line{k}", y, 1e9 * (k + 1) + y) for k in range(4) for y in (2024, 2025)]
    rows += [("Revenues", 2024, 9e9), ("Revenues", 2025, 10e9), ("DebtInstrumentFaceAmount", -2024, 5e8)]
    records = _filing(rows)
    for f in records:
        if f.concept == "DebtInstrumentFaceAmount":
            object.__setattr__(f, "unit", "EUR")
    term = _filing([("AwardTerm", 2025, 3.0), ("AwardTerm", 2024, 3e6)])
    object.__setattr__(term[0], "unit", "pure")
    assert not sec_scale._relabelled_cells([*records, *term])
    current = next(f for f in records if f.concept == "Revenues" and f.period_end.year == 2025)
    object.__setattr__(current, "unit", unit)
    assert [records[i] for i in sec_scale._relabelled_cells(records)] == [current]


def test_a_first_quarter_carried_from_the_last_ten_q_is_held() -> None:
    """Synthetic: a first-quarter 10-Q whose quarter flows equal the last 10-Q's (MSFT's April quarter re-served as
    September's, 71 of 74 lines; NKE and CSCO in part). Its previous original filing is the 10-K, with no quarter
    flows, so nothing compared them; against the last 10-Q the largest genuine share is 0.333 (2,174 10-Qs). Both
    quarters are held."""
    q3 = [_quarter_fact(f"Line{k}", 1e9 * (k + 1), date(2025, 9, 30), "q3") for k in range(12)]
    annual = _filing([(f"Line{k}", 2025, 4e9 * (k + 1)) for k in range(12)], accession="k", filed=date(2026, 2, 1))
    copied = [_quarter_fact(f"Line{k}", 1e9 * (k + 1), date(2026, 3, 31), "q1") for k in range(12)]
    genuine = [_quarter_fact(f"Line{k}", 1.1e9 * (k + 1), date(2026, 3, 31), "q1") for k in range(12)]
    held = sec_scale._copied_columns([*q3, *annual, *copied])
    assert {f.accession for i, f in enumerate([*q3, *annual, *copied]) if i in held} == {"q1", "q3"}
    assert not sec_scale._copied_columns([*q3, *annual, *genuine])


@pytest.mark.parametrize("shape", ["facts list", "units null", "units list"])
async def test_company_facts_of_the_wrong_shape_are_refused(shape: str) -> None:
    """A facts map sent as a list read as "no facts" (not found), and a concept whose units were null or a list was
    dropped without a word (META served without revenue). Every genuine body has a facts map and every concept a
    units map: the first is a malformed payload (an outage), the others malformed rows."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def seed(data: dict[str, Any]) -> None:
        if shape == "facts list":
            data["facts"] = []
        else:
            body = data["facts"]["us-gaap"]["RevenueFromContractWithCustomerExcludingAssessedTax"]
            body["units"] = None if shape == "units null" else []

    error = ProviderDown if shape == "facts list" else DataQualityError
    with pytest.raises(error, match="malformed" if shape == "facts list" else "schema"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})


# ------------------------------------------------------------------------------------- review round 41 (P1)


def _statement(accession: str = "a") -> list[FundamentalFact]:
    """Synthetic: a 10-K of four flows and four balances for 2024 and 2025."""
    rows = [
        (c, y, 1e9 * (k + 1) + y)
        for k, c in enumerate(("Revenues", "NetIncomeLoss", "Line2", "Line3"))
        for y in (2024, 2025)
    ]
    rows += [
        (c, -y, 5e9 * (k + 1) + y)
        for k, c in enumerate(("Assets", "StockholdersEquity", "Line5", "Line6"))
        for y in (2024, 2025)
    ]
    return _filing(rows, accession=accession)  # fmt: skip


@pytest.mark.parametrize("concept", ["Revenues", "StockholdersEquity"])
def test_a_headline_line_given_the_other_period_type_is_held(concept: str) -> None:
    """Synthetic: the newest revenue x10 with its start removed (a flow reported at a date), or equity x10 given a start
    (a balance over a period). Each check pairs a fact with others of its kind, so both were served fresh (AAPL, MSFT,
    AMZN, WMT, KO, JNJ), the revenue beside its genuine cell; no genuine headline fact of 45 filers has the other
    period type."""
    records = _statement()
    assert not sec_scale._wrong_period_kind(records)
    cell = next(f for f in records if f.concept == concept and f.period_end.year == 2025)
    object.__setattr__(cell, "value", cell.value * 10)
    object.__setattr__(cell, "period_start", None if concept == "Revenues" else date(2025, 1, 1))
    assert [records[i] for i in sec_scale._wrong_period_kind(records)] == [cell]


@pytest.mark.parametrize("days", [1, -1, 5])
def test_a_headline_cell_whose_start_moved_a_few_days_is_held(days: int) -> None:
    """Synthetic: the newest net income x10 with its start moved a day or five, a period no other line reports beside
    the filing's own year (MSFT, AMZN, KO quarter net income, diluted EPS, served fresh). A headline period of its own
    a quarter from the filing's periods (ORCL's fourth-quarter revenue in its 10-K) is served."""
    records = _statement()
    fourth = _filing([("Revenues", 2025, 3e8)])
    object.__setattr__(fourth[0], "period_start", date(2025, 10, 1))
    assert not sec_scale._lonely_periods([*records, *fourth])
    cell = next(f for f in records if f.concept == "NetIncomeLoss" and f.period_end.year == 2025)
    object.__setattr__(cell, "value", cell.value * 10)
    object.__setattr__(cell, "period_start", date(2025, 1, 1) + timedelta(days=days))
    assert [records[i] for i in sec_scale._lonely_periods(records)] == [cell]


def test_current_revenue_moved_to_another_revenue_tag_is_held() -> None:
    """Synthetic: the newest 10-K's revenue x10 moved to RevenueFromContractWithCustomerExcludingAssessedTax, its
    comparative left under Revenues (AAPL, MSFT served at ten times). No genuine original filing of 45 filers carries
    a headline flow's current cell alone under one tag and the comparatives under another."""
    records = _statement()
    assert not sec_scale._moved_tags(records)
    cell = next(f for f in records if f.concept == "Revenues" and f.period_end.year == 2025)
    object.__setattr__(cell, "concept", "RevenueFromContractWithCustomerExcludingAssessedTax")
    object.__setattr__(cell, "value", cell.value * 10)
    assert [records[i] for i in sec_scale._moved_tags(records)] == [cell]


# ------------------------------------------------------------------------------------- review round 42 (P1)


@pytest.mark.parametrize(("concept", "factor"), [("NetIncomeLoss", 10.0), ("NetIncomeLoss", 1.0), ("Assets", 10.0)])
def test_a_current_cell_moved_onto_an_earlier_period_is_held(concept: str, factor: float) -> None:
    """Synthetic: the newest 10-K's net income (x10, or as filed) dated three years back, or its assets x10 dated a year
    before the last balance sheet: a period no other line of the filing reports, and the line has no current cell
    while the rest of the column does (GE's, AMZN's, TSLA's, GOOGL's quarter figures dated the quarter before, served
    fresh). The filing's own comparatives are served; of 102,056 genuine headline facts of earlier periods one is held
    (HAS's 2015 third-quarter revenue, dated as its second quarter)."""
    records = _statement()
    assert not sec_scale._moved_back(records)
    cell = next(f for f in records if f.concept == concept and f.period_end.year == 2025)
    object.__setattr__(cell, "value", cell.value * factor)
    object.__setattr__(cell, "period_end", date(2022 if concept == "NetIncomeLoss" else 2023, 12, 31))
    if cell.period_start is not None:
        object.__setattr__(cell, "period_start", date(2022, 1, 1))
    assert [records[i] for i in sec_scale._moved_back(records)] == [cell]


def test_a_balance_moved_onto_the_last_quarter_end_is_held_against_the_earlier_filing() -> None:
    """Synthetic: the newest 10-Q's equity x10 dated at the last quarter end, a date the filing's equity statement
    reports for other lines, so the period is not one of its own (TSLA, GE, PEP, served fresh). The last 10-Q
    reported equity at that date at a tenth of it: held. The same cell moved as filed (a 10% change) is the D-039
    limit and is served."""

    def tenq(acc: str, end: date, filed: date, equity: float) -> list[FundamentalFact]:
        rows = [("StockholdersEquity", equity), ("Assets", 9e10), ("Liabilities", 5e10), ("Line5", 1e9)]
        return [
            FundamentalFact(cik="0000000001", concept=c, taxonomy="us-gaap", unit="USD", value=v, period_start=None,
                            period_end=end, form="10-Q", filed=filed, accession=acc)
            for c, v in rows
        ]  # fmt: skip

    last = tenq("q2", date(2026, 6, 30), date(2026, 8, 1), 3.7e10)
    newest = tenq("q3", date(2026, 9, 30), date(2026, 11, 1), 4.1e10)
    newest += [
        f.model_copy(update={"period_end": date(2026, 6, 30), "value": f.value * 1.01})
        for f in newest
        if f.concept != "StockholdersEquity"
    ]
    equity = next(f for f in newest if f.concept == "StockholdersEquity")
    for factor, held in ((10.0, True), (1.0, False)):
        object.__setattr__(equity, "period_end", date(2026, 6, 30))
        object.__setattr__(equity, "value", 4.1e10 * factor)
        records = [*last, *newest]
        got = [records[i] for i in sec_scale._moved_back(records)]
        assert got == ([equity] if held else [])


# ------------------------------------------------------------------------------------- review round 43 (P1)


def test_a_table_of_zeros_teaches_no_sign_and_does_not_crash() -> None:
    """Synthetic: a learned table (a UTB rollforward: closing = opening + additions - settlements) of three years, one
    of them all zeros. A row of zeros balances under every sign, and the sign learner divided by its largest term, an
    untyped ZeroDivisionError that escaped the fetch (genuine at EIX, RGLD and eight more of 78 filers outside the
    calibration). The zero year now tells no sign apart, and the other two still learn them."""
    facts = []
    for year, (opening, added, settled) in {
        2023: (0.0, 0.0, 0.0),
        2024: (5e8, 2e8, 1e8),
        2025: (6e8, 3e8, 4e8),
    }.items():
        facts += _filing(
            [("Closing", year, opening + added - settled), ("Opening", year, opening), ("Added", year, added),
             ("Settled", year, settled)],
            accession=str(year),
        )  # fmt: skip
    rows = [([(4 * k, -1.0), (4 * k + 1, 1.0)], {"Added": 4 * k + 2, "Settled": 4 * k + 3}) for k in range(3)]
    assert sec_scale._learn_signs(facts, rows, ["Added", "Settled"]) == {"Added": -1.0, "Settled": 1.0}


async def test_a_subnormal_comparative_of_a_moved_line_is_judged_not_a_crash() -> None:
    """The newest filing's current net income removed and its comparative set to 5e-324: the moved-back check divided
    the figures and the quotient underflowed to 0 (an untyped ZeroDivisionError). It compares without dividing, and
    the comparative, 1e-313 times what the earlier filing reported, is held."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    target: dict[str, Any] = {}

    def seed(data: dict[str, Any]) -> None:
        current = _newest(data, "NetIncomeLoss")
        facts = data["facts"]["us-gaap"]["NetIncomeLoss"]["units"]["USD"]
        facts.remove(current)
        length = date.fromisoformat(current["end"]) - date.fromisoformat(current["start"])
        comparative = next(
            f for f in facts
            if f["accn"] == current["accn"] and "start" in f
            and abs((date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])) - length).days <= 10
        )  # fmt: skip
        comparative["val"] = 5e-324
        target.update(comparative)

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})
    assert not [f for f in resp.records if isinstance(f, FundamentalFact) and f.value == 5e-324]
    assert any(isinstance(f, FundamentalFact) and f.value == 5e-324 for f in resp.quarantined)


async def test_a_fact_copied_into_another_taxonomy_is_refused() -> None:
    """The newest net income copied into the srt taxonomy x1.2: duplicates were keyed on taxonomy, so both values were
    served fresh. No concept, unit, period and filing appears in two taxonomies in 2.53 million facts of 123 filers."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def seed(data: dict[str, Any]) -> None:
        copy = {**_newest(data, "NetIncomeLoss")}
        copy["val"] = copy["val"] * 1.2
        data["facts"].setdefault("srt", {})["NetIncomeLoss"] = {"units": {"USD": [copy]}}

    with pytest.raises(DataQualityError, match="no_duplicates"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})


@pytest.mark.parametrize("error", [ZeroDivisionError("float division by zero"), ValueError("math domain error")])
async def test_an_arithmetic_error_in_the_checks_is_a_typed_refusal(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """A check that cannot judge the facts (a division by zero, an overflow, a math domain error) refuses the response
    as a data-quality error rather than escaping as a raw exception that no caller or breaker expects (round 51: a
    domain error, a ValueError, became an outage)."""

    def broken(records: list[FundamentalFact], **_: Any) -> tuple[set[int], set[int]]:
        raise error

    monkeypatch.setattr(sec_edgar, "scale_errors", broken)
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    with pytest.raises(DataQualityError, match="could not judge"):
        await _replay(SecEdgarAdapter, request)


# ------------------------------------------------------------------------------------- review round 44 (P1)

_RENDER = "BTC/USD:USD,RENDER/USD:USD"


@pytest.mark.parametrize("factor", [0.1, 1.5])
async def test_a_single_contract_pairs_ticker_rescaled_whole_is_held_off_the_tick_grid(factor: float) -> None:
    """Synthetic: every price of PF_RENDERUSD, its absolute funding and its quote volume scaled together. Its pair has
    no other contract whose index could show it (202 of 207 PF_ pairs are so), but the exchange quotes trades, bids,
    asks and 24h prices on the instrument's tick grid (all 211 recorded perpetuals) and the rescaled ones are off it,
    so every figure of the ticker is held. A rescale by a power of ten or a whole number keeps them on it (D-039)."""
    fields = ("markPrice", "indexPrice", "last", "bid", "ask", "high24h", "low24h", "open24h", "vwap24h", "fundingRate")
    resp = await _derivatives(lambda t: _scale(t, factor, *fields, "volumeQuote"), "PF_RENDERUSD", _RENDER)
    shown = {m.symbol for m in resp.records if isinstance(m, CryptoDerivativeMetric)}
    assert shown == {"BTC/USD:USD"}
    assert {m.symbol for m in resp.quarantined if isinstance(m, CryptoDerivativeMetric)} == {"RENDER/USD:USD"}


async def test_another_contracts_ticker_copied_under_a_single_contract_pairs_name_is_held() -> None:
    """Synthetic: PF_JTOUSD's ticker copied under PF_RENDERUSD's symbol and pair (both on 0.0001 ticks): JTO's mark,
    open interest and funding were served as RENDER's. No two recorded tickers with open interest share their figures,
    so every figure of the copy is held."""
    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))

    def copy(data: Any) -> None:
        if isinstance(data, dict) and isinstance(data.get("tickers"), list):
            source = next(t for t in data["tickers"] if t.get("symbol") == "PF_JTOUSD")
            target = next(t for t in data["tickers"] if t.get("symbol") == "PF_RENDERUSD")
            keep = {k: target[k] for k in ("symbol", "pair", "tag")}
            target.clear()
            target.update({**source, **keep})

    mutate = {i: _json_edit(copy) for i in range(len(cassette.interactions))}
    resp = await _replay(KrakenFuturesAdapter, request, mutate, params={"symbols": _RENDER})
    assert {m.symbol for m in resp.records if isinstance(m, CryptoDerivativeMetric)} == {"BTC/USD:USD"}


def _relabel_filing(form: str, to: str, *, drop_report: bool = False) -> Mutator:
    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = next(  # a row the date checks already pass as `to`: a report date at least 7 days before its filing
            k for k, f in enumerate(recent["form"])
            if f == form and (not recent["reportDate"][k] or date.fromisoformat(recent["reportDate"][k])
                              <= date.fromisoformat(recent["filingDate"][k]) - timedelta(days=7))
        )  # fmt: skip
        recent["form"][i] = to
        if drop_report:
            recent["reportDate"][i] = ""

    return _json_edit(edit)


@pytest.mark.parametrize(
    ("form", "to"), [("144", "10-K"), ("424B2", "10-Q"), ("8-K", "10-Q"), ("4", "8-K"), ("10-Q", "10-K")]
)
async def test_a_filings_row_relabelled_another_form_is_refused(form: str, to: str) -> None:
    """Synthetic: one row of AAPL's filings list given another form (a Form 144 as a 10-K, an 8-K as a 10-Q, a Form 4
    as an 8-K, the newest 10-Q as a 10-K): each was served. A 10-Q or 10-K row reports on a period, its document is
    no rendering and not named for another form and its description names neither the other periodic form nor an
    8-K, and an 8-K lists its items, on every one of the 4,586 periodic and 13,216 8-K rows of 122 filers: held. One
    periodic row given another form's document is held; two or more refuse the list, as a shifted column does."""
    await _assert_filing_row_held(_relabel_filing(form, to))


async def test_a_periodic_filing_with_no_report_date_is_refused() -> None:
    """Synthetic: the newest 10-Q's report date removed: a periodic row with no report date passed every date check.
    Held."""
    await _assert_filing_row_held(_relabel_filing("10-Q", "10-Q", drop_report=True))


@pytest.mark.parametrize(
    ("source", "target", "unit"),
    [
        ("EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted", "USD/shares"),
        ("CashAndCashEquivalentsAtCarryingValue", "CashAndDueFromBanks", "USD"),  # AMZN tags Cash already
        ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "USD"),
    ],
)
async def test_a_headline_lines_current_cells_moved_x10_to_another_tag_are_held(
    source: str, target: str, unit: str
) -> None:
    """Synthetic: the newest AMZN filing's current cells of diluted EPS, cash or equity moved x10 to another tag of its
    family, the comparatives left behind (a tag the filer already reports there is refused as a duplicate). The
    moved-tag check took only headline flows on both sides; it now takes balances and any tag sharing the lost
    line's leading word. Genuine filings lose a headline line only beside lines of other families (61 footnote facts
    at 6 of 45 filers), which it leaves served."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    moved: list[float] = []

    def seed(data: dict[str, Any]) -> None:
        facts = data["facts"]["us-gaap"][source]["units"][unit]
        accession = max((f for f in facts if f.get("form") in ("10-Q", "10-K")), key=lambda f: f["filed"])["accn"]
        end = max(f["end"] for f in facts if f["accn"] == accession)
        cells = [f for f in facts if f["accn"] == accession and f["end"] == end]
        for f in cells:
            facts.remove(f)
            f["val"] = f["val"] * 10
            moved.append(f["val"])
        body = data["facts"]["us-gaap"].setdefault(target, {"units": {}})
        body["units"].setdefault(unit, []).extend(cells)

    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})
    served = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == target and f.value in moved]
    assert moved
    assert served == []


# ------------------------------------------------------------------------------------- review round 45 (P1)


def _newest_accession(data: dict[str, Any]) -> str:
    facts = [f for b in data["facts"]["us-gaap"].values() for u in b["units"].values() for f in u]
    return str(max((f for f in facts if f.get("form") in ("10-Q", "10-K")), key=lambda f: f["filed"])["accn"])


def _each_fact(data: dict[str, Any], accession: str) -> list[dict[str, Any]]:
    return [
        f
        for taxonomy in data["facts"].values()
        for body in taxonomy.values()
        for facts in body["units"].values()
        for f in facts
        if f["accn"] == accession
    ]


@pytest.mark.parametrize("days", [31, 61, 80])  # filed no later than the replay day
async def test_a_whole_filing_dated_forward_is_held(days: int) -> None:
    """Synthetic: every start, end and filed date of AMZN's newest 10-Q moved forward 31, 61 or 80 days, its values
    and its filing lag kept: old figures were served fresh under the next period's dates. The filing no longer
    reports a balance on the last 10-K's year end nor a flow from the day after it, which 6,052 of 6,057 genuine
    original filings of 123 filers do (the 5 others follow a transition report, a change of fiscal year), so the
    whole filing is held (and the response, left with figures to March, is refused as stale)."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    target: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        target.append(_newest_accession(data))
        for f in _each_fact(data, target[0]):
            for key in ("start", "end", "filed"):
                if key in f:
                    f[key] = (date.fromisoformat(f[key]) + timedelta(days=days)).isoformat()

    try:
        resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})
    except Stale:
        return  # the filing held, the figures left are too old to serve
    assert not [f for f in resp.records if isinstance(f, FundamentalFact) and f.accession == target[0]]


@pytest.mark.parametrize("kinds", [("flows", "balances"), ("flows",), ("balances",)])
async def test_a_filings_current_and_comparative_columns_exchanged_are_held(kinds: tuple[str, ...]) -> None:
    """Synthetic: AMZN's newest 10-Q with each line's current cell and its comparative (a flow a year earlier, a
    balance on the last year end) exchanged, flows, balances or both: last year's figures were served as current.
    On 6,301 genuine filings of 123 filers at most 0.25 of a filing's flows and 0.53 of its balances equal what was
    first reported for their comparative period; here all do, so the whole filing is held (and the response, left
    with figures to March, is refused as stale)."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    target: list[str] = []

    def swap(data: dict[str, Any]) -> None:
        accession = _newest_accession(data)
        target.append(accession)
        end = max(f["end"] for f in _each_fact(data, accession) if "start" in f)  # the period, not the cover date
        for taxonomy in data["facts"].values():
            for body in taxonomy.values():
                for facts in body["units"].values():
                    mine = [f for f in facts if f["accn"] == accession]
                    for f in [f for f in mine if f["end"] == end]:
                        balance = "start" not in f
                        if ("balances" if balance else "flows") not in kinds:
                            continue
                        if balance:
                            earlier = [g for g in mine if "start" not in g and g["end"] < end]
                            pair = [max(earlier, key=lambda g: g["end"])] if earlier else []
                        else:
                            length = date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])
                            pair = [
                                g for g in mine if "start" in g
                                and abs((date.fromisoformat(end) - date.fromisoformat(g["end"])).days - 365) <= 10
                                and abs((date.fromisoformat(g["end"]) - date.fromisoformat(g["start"]) - length).days)
                                <= 10
                            ]  # fmt: skip
                        if len(pair) == 1:
                            f["val"], pair[0]["val"] = pair[0]["val"], f["val"]

    try:
        resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(swap)})
    except Stale:
        return  # the filing held, the figures left are too old to serve
    assert not [f for f in resp.records if isinstance(f, FundamentalFact) and f.accession == target[-1]]


def test_a_filing_after_a_change_of_fiscal_year_is_not_judged_against_the_old_year_end() -> None:
    """Synthetic: a 10-K for 2024, then a 10-Q whose balances and flows start from a new year end (2025-03-31) after a
    transition report filed on 2025-05-20: genuine at VFC, MG and RGLD, whose 5 such filings touch no old year end.
    Without the transition report the 10-Q is judged against 2024-12-31 and fails; with it, it is not judged."""
    facts = _filing([("Assets", -2024, 9e9), ("Revenues", 2024, 5e9)], accession="k", filed=date(2025, 2, 1))
    quarter = [
        FundamentalFact(
            cik="0000000001", concept="Assets", taxonomy="us-gaap", unit="USD", value=v, period_end=e,
            form="10-Q", filed=date(2025, 8, 5), accession="q",
        )
        for e, v in ((date(2025, 6, 30), 9.5e9), (date(2025, 3, 31), 9.2e9))
    ] + [
        FundamentalFact(
            cik="0000000001", concept="Revenues", taxonomy="us-gaap", unit="USD", value=1.3e9,
            period_start=date(2025, 4, 1), period_end=date(2025, 6, 30), form="10-Q", filed=date(2025, 8, 5),
            accession="q",
        )
    ]  # fmt: skip
    records = facts + quarter
    assert sec_scale.year_end_touch(records)["q"][1] is False
    assert "q" not in sec_scale.year_end_touch(records, frozenset({date(2025, 5, 20)}))


# ------------------------------------------------------------------------------------- review round 46 (P1)


@pytest.mark.parametrize(
    "zeroed", [("indexPrice",), ("markPrice", "indexPrice"), ("markPrice", "indexPrice", "last", "bid", "ask")]
)
async def test_a_kraken_ticker_with_a_zero_price_is_held_whole(zeroed: tuple[str, ...]) -> None:
    """Synthetic: PF_XBTUSD's index, its mark and index, or every price set to 0: a zero index was served beside a
    live mark (the mark-index gap is judged only on a positive index). None of the 229 recorded tickers has a price at
    or below zero, so every figure of the ticker is held."""

    def seed(t: dict[str, Any]) -> None:
        t.update(dict.fromkeys(zeroed, 0.0))

    resp = await _derivatives(seed)
    shown = {m.symbol for m in resp.records if isinstance(m, CryptoDerivativeMetric)}
    assert shown == {"ETH/USD:USD"}
    assert any(c.name == "index_vs_pair" and not c.passed for c in resp.quality.checks)


@pytest.mark.parametrize(("days", "mirror"), [(3, True), (1, True), (3, False), (1, False)])
async def test_a_treasury_curve_twisted_on_its_newest_days_is_held(days: int, mirror: bool) -> None:
    """Synthetic: the newest one or three days' curves mirrored (1M takes 30Y's yield, 30Y 1M's, and so on), or their
    1M and 30Y (1.32 points apart) exchanged. Each tenor moves less than 1.5 points and the mirrored curve is smooth,
    so three such days were served fresh; a spread between two tenors moving more than 1.5 points in a day (at most
    0.22 in the recorded 2026 file) holds those days. No changed yield is served (or the response is refused as
    stale)."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    changed: set[tuple[str, str]] = set()

    def seed(rows: list[list[str]]) -> None:
        header = rows[0]
        tenors = [k for k, name in enumerate(header) if name in COLUMNS and rows[1][k]]
        for row in rows[1 : 1 + days]:
            before = list(row)
            if mirror:
                for a, b in zip(tenors, reversed(tenors), strict=True):
                    row[a] = before[b]
            else:
                one, thirty = header.index("1 Mo"), header.index("30 Yr")
                row[one], row[thirty] = before[thirty], before[one]
            changed.update((row[0], COLUMNS[header[k]]) for k in tenors if row[k] != before[k])

    try:
        resp = await _replay(TreasuryAdapter, request, {0: _csv_edit(seed)})
    except Stale:
        return  # the twisted days held, the curve left is too old to serve
    shown = {(p.ts.strftime("%m/%d/%Y"), p.tenor) for p in resp.records if isinstance(p, TreasuryYieldPoint)}
    assert changed
    assert not shown & changed


async def _served_of(edit: Callable[[dict[str, Any]], None]) -> list[FundamentalFact] | None:
    """The AMZN company facts replayed with an edit: the facts served, or None when the response is refused."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    try:
        resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)})
    except (Stale, DataQualityError):
        return None
    return [f for f in resp.records if isinstance(f, FundamentalFact)]


async def test_a_newest_filing_with_every_value_zero_is_held() -> None:
    """Synthetic: every fact of AMZN's newest 10-Q set to 0: the headline lines were held but its other 200-odd
    facts (EPS, debt, goodwill) were served as zeros. Of 6,379 genuine filings of 123 filers with 50 or more
    current-column facts at most 0.289 of them are 0, so a filing 0.35 zeros or more is held whole."""
    target: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        target.append(_newest_accession(data))
        for f in _each_fact(data, target[0]):
            f["val"] = 0

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.accession == target[0]]


@pytest.mark.parametrize(("factor", "per_share"), [(1000.0, True), (10.0, False), (0.001, False)])
async def test_a_whole_history_rescaled_is_not_served(factor: float, per_share: bool) -> None:
    """Synthetic: every dollar fact of every AMZN filing multiplied by 1000 (per-share figures too), or by 10 or 0.001
    with EPS left: the filer's own assets, against which the size bounds are set, slipped with it. Total assets of
    hundreds of trillions are no company's (ten times JPM's 5.09 trillion is the bound), and EPS x diluted shares sits
    within 10^0.35 of net income at all 117 filers of 123 that report the three; neither history is served."""

    def seed(data: dict[str, Any]) -> None:
        for body in data["facts"]["us-gaap"].values():
            for unit, facts in body["units"].items():
                if unit == "USD" or (per_share and unit == "USD/shares"):
                    for f in facts:
                        f["val"] *= factor

    served = await _served_of(seed)
    assert not served


async def test_a_filing_whose_comparatives_match_none_of_the_companys_figures_is_held() -> None:
    """Synthetic: every dollar fact of AMZN's newest 10-Q multiplied by 0.43, current and comparative alike: another
    registrant's filing under AMZN's accession (META's 10-Q served under GOOGL's), or a whole filing keyed with a
    non-decimal factor, breaks no identity. Its comparatives agree with none of AMZN's earlier figures; of 5,912
    genuine filings of 123 filers with 50 or more comparatives at most 0.71 disagree (GE's 2023 10-K, after a
    spin-off), so a filing with 0.9 or more disagreeing is held whole."""
    target: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        target.append(_newest_accession(data))
        usd = _usd_facts(data)
        for f in _each_fact(data, target[0]):
            if any(f is g for g in usd):
                f["val"] = round(f["val"] * 0.43)

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.accession == target[0]]


def _usd_facts(data: dict[str, Any]) -> list[dict[str, Any]]:
    return [f for t in data["facts"].values() for b in t.values() for f in b["units"].get("USD", [])]


async def test_a_fact_dated_before_1900_is_set_aside_not_the_whole_company() -> None:
    """Synthetic: one AMZN fact's start set to 0001-01-01: the checks' date arithmetic overflowed and every fact of the
    company was refused. The earliest genuine date of 2.53 million facts is 1900-01-01, so the row is set aside."""

    def seed(data: dict[str, Any]) -> None:
        concept = "AdjustmentsNoncashItemsToReconcileNetIncomeLossToCashProvidedByUsedInOperatingActivitiesOther"
        data["facts"]["us-gaap"][concept]["units"]["USD"][0]["start"] = "0001-01-01"

    served = await _served_of(seed)
    assert served


# ------------------------------------------------------------------------------------- review round 47 (P1)


@pytest.mark.parametrize("days", [365, 364, 366])
async def test_last_years_filing_re_dated_a_year_on_is_held(days: int) -> None:
    """Synthetic: AMZN's newest 10-Q replaced by its 10-Q of a year earlier, every start and end moved forward 364 to
    366 days, the newest filing's accession, form and filing date kept: a year-old quarter was served fresh as the
    current one (AAPL's 2025 10-K served 416.2B of revenue for 478.8B). A shift of a year lands on a fiscal year end
    again and keys no comparative exactly, but its current figures are the company's own of a year earlier: of 6,025
    genuine filings of 123 filers with 20 or more current cells that have a year-earlier value at most 0.19 equal it,
    so a filing half or more equal is held whole."""
    target: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        newest = _newest_accession(data)
        target.append(newest)
        current = _each_fact(data, newest)
        form, filed, end = current[0]["form"], current[0]["filed"], max(f["end"] for f in current)
        year_end = (date.fromisoformat(end) - timedelta(days=365)).isoformat()
        earlier = {
            f["accn"]
            for f in (g for t in data["facts"].values() for b in t.values() for u in b["units"].values() for g in u)
            if f.get("form") == form
            and f["fp"] == current[0]["fp"]
            and abs((date.fromisoformat(f["end"]) - date.fromisoformat(year_end)).days) <= 7
        }
        old = sorted(earlier - {newest})[0]
        for taxonomy in data["facts"].values():
            for body in taxonomy.values():
                for unit, facts in body["units"].items():
                    kept = [f for f in facts if f["accn"] != newest]
                    moved = []
                    for f in facts:
                        if f["accn"] != old:
                            continue
                        g = dict(f, accn=newest, filed=filed)
                        for key in ("start", "end"):
                            if key in g:
                                g[key] = (date.fromisoformat(g[key]) + timedelta(days=days)).isoformat()
                        moved.append(g)
                    body["units"][unit] = kept + moved

    served = await _served_of(seed)
    assert target
    assert served is None or not [f for f in served if f.accession == target[0]]


@pytest.mark.parametrize(
    ("field", "value"), [("primaryDocument", None), ("accessionNumber", ""), ("filingDate", 20261019), ("form", 10)]
)
async def test_a_filings_list_row_with_a_value_of_the_wrong_type_is_rejected(field: str, value: object) -> None:
    """The newest row's primary document null (served as a URL ending in "None"), its accession empty, its filing date
    the integer 20261019 (coerced to a date) or its form a number: every one of 28,010 genuine rows of 15 filers
    carries a non-empty string there, so the row fails the schema and the list is refused, as for any row that cannot
    be a filing. (An empty primary document is EDGAR's for a filing with none, and is served unlinked.)"""
    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)

    def edit(data: dict[str, Any]) -> None:
        data["filings"]["recent"][field][0] = value

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)})


# ------------------------------------------------------------------------------------- review round 48 (P1)


@pytest.mark.parametrize(("factor", "every_count"), [(10.0, True), (100.0, True), (0.1, True), (10.0, False)])
async def test_a_split_keyed_into_the_current_column_alone_is_held(factor: float, every_count: bool) -> None:
    """Synthetic: in AMZN's newest 10-Q, the current column's EPS divided and its share counts multiplied by 10, 100 or
    0.1, the filing's comparatives left as reported: EPS, shares and net income stay consistent, and diluted EPS was
    served at a tenth (AAPL 0.898 for 8.98). A genuine split restates the comparatives with it; of 17,249 genuine
    current share cells of 123 filers none of the 45 calibrated lies 10^0.75 from its own comparative (9 small
    filers' 19 filings do), and EPS moved inversely with them against net income, so the filing's current share counts
    and per-share figures are held. With only the weighted-average counts multiplied (cover and outstanding counts as
    filed) it is held the same way."""
    target: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        newest = _newest_accession(data)
        target.append(newest)
        facts = _each_fact(data, newest)
        end = max(f["end"] for f in facts if "start" in f)
        for taxonomy in data["facts"].values():
            for concept, body in taxonomy.items():
                for unit, rows in body["units"].items():
                    for f in rows:
                        if f["accn"] != newest or f["end"] < end:
                            continue
                        if unit == "shares" and (every_count or "WeightedAverage" in concept):
                            f["val"] = round(f["val"] * factor)
                        elif unit.endswith("/shares"):
                            f["val"] = round(f["val"] / factor, 4)

    served = await _served_of(seed)
    assert target
    assert served is not None
    end = max(f.period_end for f in served if f.accession == target[0] and f.unit == "USD")
    split = [f for f in served if f.accession == target[0] and f.period_end >= end and "shares" in f.unit]
    assert not split
    assert [f for f in served if f.accession == target[0] and f.unit == "USD" and f.period_end == end]


# ------------------------------------------------------------------------------------- review round 49 (P1)


@pytest.mark.parametrize("edit", ["x0.43", "x2", "x0.8", "swapped"])
async def test_an_amendment_that_disagrees_with_most_of_the_original_is_held(edit: str) -> None:
    """Synthetic: a 10-Q/A filed five days after AMZN's newest 10-Q, carrying its facts with every dollar figure x0.43,
    x2 or x0.8, or its current and comparative values exchanged: the whole-filing rules judge originals only, and
    the amendment, filed later, was served beside them (assets 534.7B for 1,243.4B). Of 65 genuine amendments of
    123 filers with 50 or more dollar facts an original reported earlier, at most 0.35 disagree with it by more
    than 1% and a million dollars (AAPL's 2010 10-K/A); an amendment 0.6 or more disagreeing is held whole."""
    amended = "0001018724-26-900001"

    def seed(data: dict[str, Any]) -> None:
        newest = _newest_accession(data)
        for taxonomy in data["facts"].values():
            for body in taxonomy.values():
                for unit, rows in body["units"].items():
                    mine = [f for f in rows if f["accn"] == newest]
                    copies = []
                    for f in mine:
                        g = dict(f, accn=amended, form="10-Q/A")
                        g["filed"] = (date.fromisoformat(f["filed"]) + timedelta(days=5)).isoformat()
                        if unit == "USD" and edit.startswith("x"):
                            g["val"] = round(f["val"] * float(edit[1:]))
                        copies.append(g)
                    if unit == "USD" and edit == "swapped":
                        ends = sorted({f["end"] for f in mine})
                        if len(ends) >= 2:
                            flip = dict(zip(ends, reversed(ends), strict=True))
                            by_end = {(f.get("start"), f["end"]): f["val"] for f in mine}
                            for g in copies:
                                lengths = [(s, e) for s, e in by_end if e == flip[g["end"]]]
                                if lengths:
                                    g["val"] = by_end[lengths[0]]
                    rows.extend(copies)

    served = await _served_of(seed)
    assert served is not None
    assert not [f for f in served if f.accession == amended]


@pytest.mark.parametrize(
    ("concept", "old", "new"),
    [
        ("NetIncomeLoss", "USD", "EUR"),
        ("NetIncomeLoss", "USD", "shares"),
        ("Assets", "USD", "shares"),
        ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares", "USD"),
        ("EarningsPerShareDiluted", "USD/shares", "USD"),
    ],
)
async def test_a_line_relabelled_across_its_whole_history_is_held(concept: str, old: str, new: str) -> None:
    """Synthetic: one key of AMZN's company facts changed, so a line's whole history moves to another unit (net income
    as EUR or shares, assets as shares, diluted shares as USD, EPS as USD): no earlier filing keeps the old unit to
    compare with, and 423 net income facts were served as EUR. Of 2.53 million genuine facts of 123 filers none is a
    share count in a currency, EPS in a currency or in shares, or a money headline outside its filing's reporting
    currency (with none beside it), so every relabelled fact is held."""

    def seed(data: dict[str, Any]) -> None:
        units = data["facts"]["us-gaap"][concept]["units"]
        units[new] = units.pop(old)

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.concept == concept and f.unit == new]


# ------------------------------------------------------------------------------------- review round 50 (P1)


@pytest.mark.parametrize(("source", "target"), [("10-Q", "10-K"), ("10-K", "10-Q")])
async def test_a_filing_relabelled_as_the_other_form_is_held(source: str, target: str) -> None:
    """Synthetic: the facts of AMZN's newest 10-Q relabelled 10-K, or of its newest 10-K relabelled 10-Q, values and
    periods kept: served under the wrong form (MSFT's, PG's and AMZN's quarter as an annual report). A 10-K's period
    ends on an anniversary of the previous 10-K's year end and a 10-Q's never does: of 1,445 genuine 10-Ks of 123
    filers 3 end more than 10 days off it and of 4,650 10-Qs 2 end within 10 days of it, all at the 3 filers that
    moved their fiscal year, whose later 10-Ks end off the old year end."""
    target_accession: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        facts = [f for b in data["facts"]["us-gaap"].values() for u in b["units"].values() for f in u]
        accession = max((f for f in facts if f.get("form") == source), key=lambda f: f["filed"])["accn"]
        target_accession.append(str(accession))
        for f in _each_fact(data, str(accession)):
            f["form"] = target

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.accession == target_accession[0]]


async def test_cash_keyed_a_tenth_across_its_whole_history_is_held() -> None:
    """Synthetic: every value of AMZN's cash and cash equivalents divided by 10, in every filing: each check that
    compares the line with its own history moves with it, and 33 of 43 filers served their newest cash at a tenth.
    Cash is most of cash and restricted cash: of 89 genuine filers of 123 reporting both, the lowest median share is
    0.495, so a median below 0.25 holds both lines."""

    def seed(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"]["CashAndCashEquivalentsAtCarryingValue"]["units"]["USD"]:
            f["val"] = f["val"] / 10

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.concept == "CashAndCashEquivalentsAtCarryingValue"]


async def test_revenue_ten_times_across_its_whole_history_is_held_where_assets_anchor_it() -> None:
    """Synthetic: every value of AMZN's revenue line multiplied by 10, in every filing (WMT's nine months served as
    5,545B): no comparison of the line with its own history sees it. Of 116 genuine filers of 123 the highest median
    of annualised revenue over total assets is 3.8, so a median above 10 holds the line; a filer turning its assets
    over less than once a year keeps a history keyed ten times inside the genuine range (D-039)."""
    concept = "RevenueFromContractWithCustomerExcludingAssessedTax"

    def seed(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"][concept]["units"]["USD"]:
            f["val"] = f["val"] * 10

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.concept == concept]


@pytest.mark.parametrize("factor", [10.0, 0.1, 1.0])
def test_revenue_whose_income_statement_closes_only_rescaled_is_held(factor: float) -> None:
    """Synthetic: a low-turnover filer's statement over eight years (revenue, cost of goods, SG&A, operating income,
    assets 4x revenue, as PG's 0.65 turnover), its revenue keyed by ``factor`` in every filing. Turnover stays inside
    the genuine range at x10; the statement does not: operating income = revenue - cost - SG&A closes only with
    revenue divided by 10 (or 0.1). Of 186 genuine revenue lines of 123 filers, none closes more than 0.15 of its
    periods rescaled; as filed (factor 1) nothing is held."""

    def line(concept: str, year: int, value: float, *, balance: bool = False) -> FundamentalFact:
        return FundamentalFact(
            cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=value,
            period_start=None if balance else date(year, 1, 1), period_end=date(year, 12, 31), form="10-K",
            filed=date(year + 1, 2, 15), accession=f"0000000001-{year % 100:02d}-000001",
        )  # fmt: skip

    records: list[FundamentalFact] = []
    for year in range(2015, 2023):
        revenue = 70e9 + 1e9 * (year - 2015)
        cost, sga = 0.5 * revenue, 0.28 * revenue
        records += [
            line("Revenues", year, revenue * factor),
            line("CostOfGoodsAndServicesSold", year, cost),
            line("SellingGeneralAndAdministrativeExpense", year, sga),
            line("OperatingIncomeLoss", year, revenue - cost - sga),
            line("Assets", year, 4 * revenue, balance=True),
        ]
    held = {records[i].concept for i in sec_scale._history_off_anchor(records)}
    assert held == (set() if factor == 1.0 else {"Revenues"})


# --- review round 51 (P1) ---


@pytest.mark.parametrize(
    ("concept", "unit"),
    [("EarningsPerShareDiluted", "USD/shares"), ("WeightedAverageNumberOfDilutedSharesOutstanding", "shares")],
)
async def test_a_subnormal_eps_or_share_count_is_judged_not_an_outage(concept: str, unit: str) -> None:
    """The newest filing's diluted EPS or diluted share count set to 5e-324: the EPS level and share-jump checks took
    the log of a quotient that underflowed to 0, and the domain error (a ValueError) became an outage that opened the
    breaker. The logs are taken apart: the fact is judged, never served, and the response is not an outage."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def seed(data: dict[str, Any]) -> None:
        facts = [f for f in data["facts"]["us-gaap"][concept]["units"][unit] if f.get("form") in ("10-Q", "10-K")]
        newest = max(f["filed"] for f in facts)
        max((f for f in facts if f["filed"] == newest), key=lambda f: (f["end"], f.get("start", "")))["val"] = 5e-324

    try:
        resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)})
    except (DataQualityError, Stale):
        return  # refused by QA is fine; an outage is not
    assert not [f for f in resp.records if isinstance(f, FundamentalFact) and f.value == 5e-324]


async def test_assets_and_its_twin_ten_times_across_their_whole_history_are_held() -> None:
    """Synthetic: every value of AMZN's total assets and total liabilities and equity multiplied by 10, in every
    filing: the two still agree with each other and with their own history, and the identity liabilities and equity =
    liabilities + equity, broken in every filing, read as the filer's convention (43 of 43 filers served assets ten
    times). An identity that closes under half of its periods as filed but in most of them with one material term a
    power of ten off has that term keyed wrong throughout: of 1,467 identity lines of 122 genuine filers none closes
    more than 0.17 of its periods so."""

    def seed(data: dict[str, Any]) -> None:
        for concept in ("Assets", "LiabilitiesAndStockholdersEquity"):
            for f in data["facts"]["us-gaap"][concept]["units"]["USD"]:
                f["val"] = f["val"] * 10

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.concept in ("Assets", "LiabilitiesAndStockholdersEquity")]


@pytest.mark.parametrize(("source", "target"), [("10-Q", "10-K"), ("10-K", "10-Q")])
async def test_a_stray_transition_fact_does_not_excuse_a_relabelled_filing(source: str, target: str) -> None:
    """Synthetic: AMZN's newest 10-Q relabelled 10-K (or its newest 10-K relabelled 10-Q) beside one cover fact under
    a made-up accession with form 10-KT, filed the day before: the transition report switched the year-end check off
    and the relabelled filing was served whole (JPM 789 facts, AAPL 463). A transition report counts only at the
    company's own size: the 3 genuine ones of 123 filers carry 0.76 to 2.5 times their filer's median dollar facts."""
    target_accession: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        facts = [f for b in data["facts"]["us-gaap"].values() for u in b["units"].values() for f in u]
        relabelled = max((f for f in facts if f.get("form") == source), key=lambda f: f["filed"])
        target_accession.append(str(relabelled["accn"]))
        for f in _each_fact(data, str(relabelled["accn"])):
            f["form"] = target
        day = (date.fromisoformat(relabelled["filed"]) - timedelta(days=1)).isoformat()
        cover = data["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"]
        cover.append({**cover[-1], "accn": "0000000000-26-999999", "form": "10-KT", "filed": day, "end": day})

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.accession == target_accession[0]]


def test_only_a_transition_report_of_the_companys_size_counts() -> None:
    """Synthetic: a company's 10-Qs of 100 dollar facts each; a 10-KT of 60 counts as its fiscal-year change, one cover
    fact under form 10-KT does not."""

    def facts(accession: str, form: str, filed: str, n: int, unit: str = "USD") -> list[dict[str, Any]]:
        return [
            {"accn": accession, "form": form, "filed": filed, "end": "2020-12-31", "val": k} for k in range(n)
        ]  # fmt: skip

    usd = [f for k in range(5) for f in facts(f"q{k}", "10-Q", f"202{k}-05-01", 100)]
    real = {"facts": {"us-gaap": {"Line": {"units": {"USD": [*usd, *facts("t", "10-KT", "2025-03-01", 60)]}}}}}
    stray = {
        "facts": {
            "us-gaap": {"Line": {"units": {"USD": usd}}},
            "dei": {"Cover": {"units": {"shares": facts("t", "10-KT", "2025-03-01", 1)}}},
        }
    }
    assert sec_edgar._transition_days(real) == frozenset({date(2025, 3, 1)})
    assert sec_edgar._transition_days(stray) == frozenset()


async def test_a_stub_filing_does_not_make_a_stale_company_fresh() -> None:
    """Synthetic: AMZN replayed in January 2027, when its newest filing (the 10-Q filed 2026-07-31) is stale, beside a
    "10-Q" under a new accession carrying three facts: a cover share count, total assets at the last year end as
    filed and a made-up total assets for 2026-09-30. The stub made the company fresh and served the made-up figure
    (XOM, C). An original filing of under a fifth of the filer's own median size is no filing of the company's: of
    5,738 genuine originals of 119 filers with 3 or more earlier ones of their form, the smallest is 0.41 of it."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    now = datetime(2027, 1, 15, 12, tzinfo=UTC)
    with pytest.raises(Stale):
        await _replay(SecEdgarAdapter, request, now=now)
    stub = "0001018724-26-999999"

    def seed(data: dict[str, Any]) -> None:
        assets = data["facts"]["us-gaap"]["Assets"]["units"]["USD"]
        year_end = next(f for f in assets if f["end"] == "2025-12-31" and f.get("form") == "10-K")
        row = {"accn": stub, "form": "10-Q", "fy": 2026, "fp": "Q3", "filed": "2026-11-01"}
        assets += [{**row, "end": "2025-12-31", "val": year_end["val"]}, {**row, "end": "2026-09-30", "val": 7e11}]
        cover = data["facts"]["dei"]["EntityCommonStockSharesOutstanding"]["units"]["shares"]
        cover.append({**cover[-1], **row, "end": "2026-10-20"})

    try:
        resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(seed)}, now=now)
    except Stale:
        return
    assert not [f for f in resp.records if isinstance(f, FundamentalFact) and f.accession == stub]


async def test_a_filings_list_with_its_documents_shifted_a_row_is_refused() -> None:
    """Synthetic: the recorded filings list's primary-document column moved one row: 10-Qs and 10-Ks pointed at
    other filings' documents (a Form 4 rendering, an 8-K, a prospectus) and were served. A 10-Q's or 10-K's primary
    document is a web page or text file not named for another form: all 4,586 of 122 filers' lists are. Half of all
    8-Ks' documents are date-named as 10-Qs' are, so a 10-Q given one shows nothing wrong in its row (round 57: 40 of
    AAPL's periodic rows were served once a failing row held instead of refusing): two or more periodic rows given
    another form's document, or a ticker-dated document not dated for their report date, refuse the list. Shifted
    either way, whole or filtered to the forms that borrow the documents (round 58: forms=8-K served AAPL's 8-K
    0000320193-26-000024 with a Form 4 rendering)."""
    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)
    for shift in (1, -1):
        for forms in (None, "8-K", "4", "10-Q"):

            def edit(data: dict[str, Any], shift: int = shift) -> None:
                docs = data["filings"]["recent"]["primaryDocument"]
                data["filings"]["recent"]["primaryDocument"] = docs[shift:] + docs[:shift]

            with pytest.raises(DataQualityError, match="primary_documents"):
                await _replay(
                    SecEdgarAdapter, request, {0: _json_edit(edit)}, params={"forms": forms} if forms else None
                )


@pytest.mark.parametrize(("days", "served"), [(6, True), (9, False)])
async def test_a_filing_accepted_across_a_holiday_break_is_served(days: int, served: bool) -> None:
    """The newest filing accepted 6 days before its filing date, as a Citigroup 424B2 genuinely was across Christmas
    2025 (its whole list of 13,975 rows was refused at a 5-day bound): served. 9 days before, as no filing of 149,478
    genuine rows of 122 filers but the SEC's own orders and notices on applications is: held."""

    def edit(data: dict[str, Any]) -> None:
        recent = data["filings"]["recent"]
        accepted = date.fromisoformat(recent["filingDate"][0]) - timedelta(days=days)
        recent["acceptanceDateTime"][0] = f"{accepted.isoformat()}T23:21:00.000Z"

    if served:
        resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.FILINGS), {0: _json_edit(edit)})
        assert resp.records
        assert not resp.quarantined
    else:
        await _assert_filing_row_held(_json_edit(edit))


# --- review round 52 (P1) ---


@pytest.mark.parametrize(("ahead", "served"), [(1, True), (6, True), (9, False)])
async def test_a_filing_accepted_this_evening_and_dated_ahead_is_served(ahead: int, served: bool) -> None:
    """Synthetic: the newest row of the recorded filings list accepted at 22:10 UTC and dated the next business day
    (or 6 days on, across a holiday break), fetched at 22:30 UTC. EDGAR dates an acceptance after 17:30 Eastern on
    the next business day: 1,014 of 28,010 genuine rows of 15 filers were accepted between 21:00 and 24:00 UTC 1 to 6
    days before their date (846 the day before), and the whole list was refused as dated in the future until
    midnight. The response is dated no later than today; a filing dated more than 8 days ahead is still refused."""
    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)
    day = date(2026, 10, 20)

    def edit(data: dict[str, Any]) -> None:
        recent = data["filings"]["recent"]
        recent["acceptanceDateTime"][0] = f"{day.isoformat()}T22:10:00.000Z"
        recent["filingDate"][0] = (day + timedelta(days=ahead)).isoformat()

    now = datetime(2026, 10, 20, 22, 30, tzinfo=UTC)
    if served:
        resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)}, now=now)
        assert resp.as_of == day
        assert any(isinstance(f, Filing) and f.filed == day + timedelta(days=ahead) for f in resp.records)
    else:
        with pytest.raises(DataQualityError, match="schema"):
            await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)}, now=now)


async def test_company_facts_of_a_filing_accepted_this_evening_are_served() -> None:
    """AMZN's company facts fetched at 23:30 UTC on the day before its newest 10-Q's filing date, as if just after
    its evening acceptance (round 52: COST's facts were refused whole until midnight, then served fresh). The facts
    of the filing dated tomorrow are served and the response is dated today."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, now=datetime(2026, 7, 30, 23, 30, tzinfo=UTC))
    assert resp.as_of == date(2026, 7, 30)
    assert any(isinstance(f, FundamentalFact) and f.accession == "0001018724-26-000026" for f in resp.records)


def _in_cad(data: dict[str, Any]) -> None:
    """AMZN's company facts as a filer reporting in CAD (as Imperial Oil and Enbridge do): every dollar unit, per
    share included, named CAD. Synthetic."""
    for concepts in data["facts"].values():
        for body in concepts.values():
            units = body["units"]
            for old, new in (("USD", "CAD"), ("USD/shares", "CAD/shares")):
                if old in units:
                    units[new] = units.pop(old)


@pytest.mark.parametrize(
    ("concept", "factor"),
    [("CashAndCashEquivalentsAtCarryingValue", 0.1), ("Assets", 10.0), ("LiabilitiesAndStockholdersEquity", 10.0)],
)
async def test_a_filer_reporting_in_another_currency_is_judged_in_it(concept: str, factor: float) -> None:
    """Synthetic: AMZN as a CAD filer, served clean, then cash /10 or total assets and total liabilities and equity
    x10 across their whole history. The rules that judge dollar facts skipped a filer reporting in CAD (round 52:
    at Imperial Oil a stub filing, an amendment x0.43, cash /10 and the balance sheet x10 across its history and a
    newest SG&A x10 were all served); the checks now judge each company in its most common currency."""
    clean = await _served_of(_in_cad)
    assert clean
    assert "CAD" in {f.unit for f in clean}
    twins = ("Assets", "LiabilitiesAndStockholdersEquity")

    def seed(data: dict[str, Any]) -> None:
        _in_cad(data)
        for name in twins if concept in twins else (concept,):
            for f in data["facts"]["us-gaap"][name]["units"]["CAD"]:
                f["val"] = f["val"] * factor

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.concept == concept]


# --- review round 53 (P1) ---


@pytest.mark.parametrize(
    ("source", "target", "moved"),
    [
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", True),
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", False),
        ("CostOfGoodsAndServicesSold", "CostOfRevenue", True),
    ],
)
@pytest.mark.parametrize("factor", [1.0, 10.0])
async def test_a_line_keyed_ten_times_under_a_sibling_tag_is_held(
    source: str, target: str, moved: bool, factor: float
) -> None:
    """Synthetic: the newest AMZN filing's revenue (or cost of sales) moved to a tag of the same line the filer never
    used, or reported again under it beside its own tag, times 10; at x1 (a genuine tag switch) it is served. With no
    history of the new tag no check compared it (round 53: AAPL's revenue served as 4,788B for 479B, at 17 of 38
    filers moved and 5 of 14 added beside; AMZN's own relations held it before, and the synthetic case below shows the
    gap). The same period under two tags of one line is the same figure or near
    it: a line of a filing a power of ten off its siblings' figures for most of its periods, agreeing with none, is
    held. On 122 genuine filers it fires on 15 facts at 5, all but two already held (a 2017 long-term debt of
    5,892,016 beside 5,860,049,000); one is an over-hold (a 2012 cash part near a tenth of cash and equivalents)."""

    def seed(data: dict[str, Any]) -> None:
        gaap = data["facts"]["us-gaap"]
        newest = _newest_accession(data)
        body = gaap[source]["units"]["USD"]
        copies = [{**f, "val": f["val"] * factor} for f in body if f["accn"] == newest]
        if moved:
            gaap[source]["units"]["USD"] = [f for f in body if f["accn"] != newest]
        gaap[target] = {"label": target, "description": "", "units": {"USD": copies}}

    served = await _served_of(seed)
    assert served is not None
    under_target = [f for f in served if f.concept == target]
    assert bool(under_target) == (factor == 1.0)


@pytest.mark.parametrize("factor", [1.0, 10.0, 0.1])
@pytest.mark.parametrize("beside", [False, True])
def test_a_newest_revenue_keyed_ten_times_under_a_tag_never_used_is_held(factor: float, beside: bool) -> None:
    """Synthetic: seven 10-Ks report revenue under one tag, each with last year's comparative; the newest reports it
    under a revenue tag never used before (or again beside its own), times 10 or a tenth. With no history of the new
    tag no other check compares it (round 53: served at 17 of 38 filers); its comparative a power of ten off the
    figure the line's own tag reported for that year holds the newest filing's line whole. At x1 it is served."""
    figures = (70_412e6, 74_937e6, 80_118e6, 84_309e6, 88_746e6, 90_215e6, 87_523e6, 85_631e6)  # synthetic
    revenue = dict(zip(range(2018, 2026), figures, strict=True))
    records: list[FundamentalFact] = []
    for year in range(2019, 2026):
        newest = year == 2025
        cells = [("Revenues", y, revenue[y]) for y in (year - 1, year)] if not newest or beside else []
        if newest:
            cells += [("SalesRevenueNet", y, revenue[y] * factor) for y in (2024, 2025)]
        records += _filing(cells, accession=f"k{year}", filed=date(year + 1, 2, 1))
    held, _ = sec_scale.scale_errors(_with_units(records))
    moved = {i for i, r in enumerate(records) if r.concept == "SalesRevenueNet"}
    assert (held >= moved) == (factor != 1.0)
    assert held <= moved


# --- review round 54 (P1) ---


@pytest.mark.parametrize(("form", "to"), [("10-K", "10-K/A"), ("10-Q", "10-Q/A")])
async def test_a_filings_row_relabelled_as_its_own_amendment_or_original_is_refused(form: str, to: str) -> None:
    """Synthetic: AAPL's newest 10-K listed as a 10-K/A, or a 10-Q as a 10-Q/A: each was served, as the form check
    read the form without its "/A" (round 54). No genuine 10-Q/A or 10-K/A of 122 filers is described by its
    original's bare name ("10-K", "FORM 10-Q"): held. An 8-K relabelled 8-K/A, or an 8-K/A described as one relabelled
    8-K, is a stated limit (test_an_amendment_marker_is_read_on_periodic_reports_only)."""
    await _assert_filing_row_held(_relabel_filing(form, to))


@pytest.mark.parametrize(
    ("form", "description", "agrees"),
    [
        ("10-K/A", "10-K", False),  # a 10-K relabelled as its amendment
        ("10-K/A", "", True),  # 10 genuine 10-K/A rows carry no description
        ("10-Q", "10-Q/A", False),  # an amendment relabelled as its original
        ("10-Q", "", True),  # 192 genuine 10-Q rows carry no description
        ("8-K/A", "8-K", True),  # 46 genuine 8-K/A rows are described "8-K" or not marked
        ("8-K", "8-K/A ITEM 5.02", True),  # a genuine 8-K described so
        ("4/A", "FORM 4", True),  # a genuine 4/A described so
        ("PRE 14A", "NOT RELATED TO A MERGER/ACQUISITION", True),  # "/A" inside a genuine description
    ],
)
def test_an_amendment_marker_is_read_on_periodic_reports_only(form: str, description: str, agrees: bool) -> None:
    """Round 54 judged the amendment marker on every form; on 122 filers' lists genuine rows of 8-K, 8-K/A, 4/A, SC
    13G, 425, SD/A, S-4/A, DEFA14C and PRE 14A broke it (round 57), so it is read on 10-Qs and 10-Ks only, where none
    of 4,586 genuine rows does. An 8-K or Form 4 relabelled as its amendment or original is a stated limit (D-039)."""
    report = date(2026, 6, 30) if form.removesuffix("/A") in ("10-K", "10-Q") else None
    items = "5.02" if form.startswith("8-K") else ""
    assert sec_edgar._form_agrees(form, report, description, items, document="doc.htm") is agrees


@pytest.mark.parametrize("factor", [1.0, 10.0, 0.1])
@pytest.mark.parametrize("line", ["revenue", "cash"])
def test_a_lone_current_cell_keyed_ten_times_under_a_tag_never_used_is_held(line: str, factor: float) -> None:
    """Synthetic: seven 10-Ks report revenue (or cash, beside cash with restricted cash) with last year's comparative;
    the newest reports only its current figure, under a tag of the line never used before, times 10 or a tenth
    (round 54: served at 22 of 38 filers for revenue, AAPL 4,788B for 479B, and at 6 of 21 for cash, KO 134.5B for
    13.5B beside a restricted-cash total of 14.1B). No other figure reports its period, so it is weighed against the
    line's latest earlier period of the same length, and held more than 3.16 times apart; cash sits 9.5 times its total,
    within 12% of a power of ten. At x1 it is served."""
    figures = (70_412e6, 74_937e6, 80_118e6, 84_309e6, 88_746e6, 90_215e6, 87_523e6, 85_631e6)  # synthetic
    by_year = dict(zip(range(2018, 2026), figures, strict=True))
    tag, new_tag, sign = (
        ("Revenues", "SalesRevenueNet", 1)
        if line == "revenue"
        else ("CashAndCashEquivalentsAtCarryingValue", "Cash", -1)
    )
    records: list[FundamentalFact] = []
    for year in range(2019, 2026):
        cells = [] if year == 2025 else [(tag, sign * y, by_year[y]) for y in (year - 1, year)]
        if line == "cash":  # the restricted-cash total, 5% above cash, in every filing
            total = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
            cells += [(total, -y, by_year[y] * 1.05) for y in (year - 1, year)]
        if year == 2025:
            cells.append((new_tag, sign * 2025, by_year[2025] * factor))
        records += _filing(cells, accession=f"k{year}", filed=date(year + 1, 2, 1))
    held, _ = sec_scale.scale_errors(_with_units(records))
    moved = {i for i, r in enumerate(records) if r.concept == new_tag}
    assert (held >= moved) == (factor != 1.0)
    assert held <= moved


# --- review round 55 (P1) ---


@pytest.mark.parametrize("factor", [1.0, 10.0])
@pytest.mark.parametrize("part", ["Goodwill", "PropertyPlantAndEquipmentNet"])
def test_an_asset_part_keyed_ten_times_to_above_total_assets_is_held(part: str, factor: float) -> None:
    """Synthetic: seven 10-Ks report total assets and one asset part (15% of them), each with last year's figures;
    the newest keys the part x10, to 1.5 times its total assets (round 55: such a part was served at 25 of 39 filers,
    MSFT's goodwill 1,196B for 120B beside assets of 779B, as only a part over twice its total was held). No asset
    part of 123 genuine filers exceeds total assets. At x1 nothing is held."""
    assets = {y: 100e9 * 1.04 ** (y - 2018) for y in range(2018, 2026)}  # synthetic
    records: list[FundamentalFact] = []
    for year in range(2019, 2026):
        cells = [("Assets", -y, assets[y]) for y in (year - 1, year)]
        cells += [(part, -y, 0.15 * assets[y] * (factor if (year, y) == (2025, 2025) else 1)) for y in (year - 1, year)]
        records += _filing(cells, accession=f"k{year}", filed=date(year + 1, 2, 1))
    held, _ = sec_scale.scale_errors(records)
    seeded = {
        i for i, r in enumerate(records) if r.accession == "k2025" and r.concept == part and r.period_end.year == 2025
    }
    assert (seeded <= held) == (factor != 1.0)
    assert not any(records[i].concept == "Assets" for i in held)
    assert held <= seeded


def _report_moved_back(days: int, form: str) -> Mutator:
    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index(form)
        recent["reportDate"][i] = (date.fromisoformat(recent["reportDate"][i]) - timedelta(days=days)).isoformat()

    return _json_edit(edit)


@pytest.mark.parametrize(("form", "days"), [("10-Q", 730), ("10-K", 366), ("10-Q", 150), ("10-K", 120)])
async def test_a_periodic_filing_reporting_on_a_period_years_before_it_is_refused(form: str, days: int) -> None:
    """Synthetic: AAPL's newest 10-Q given a report date two years (or 150 days) earlier, or its newest 10-K one year
    (or 120 days) earlier: each was served (round 55: on 15 of 15 lists; round 57: 150 and 120 days within every
    bound). Original 10-Qs and 10-Ks report on periods in their filing order: none of 4,421 of 122 filers does
    otherwise. The moved row and the earlier ones it contradicts are held."""
    await _assert_filing_row_held(_report_moved_back(days, form))


def test_a_filing_whose_facts_name_two_forms_is_held_whole() -> None:
    """Synthetic: the newest 10-K's headline lines relabelled 10-Q, the rest left a 10-K's (round 55: AAPL's FY2026
    diluted EPS of 8.98 and 8 other headline facts were served as a 10-Q's; KO's 10-Q half relabelled served 316
    facts as a 10-K's). None of 16,596 genuine accessions of 123 filers carries two forms, and which is true is not
    known, so every fact of the filing is held; a filing of one form is not."""

    def rows(year: int, scale: float) -> list[tuple[str, int, float]]:  # synthetic figures
        return [
            ("Revenues", year, 90e9 * scale),
            ("NetIncomeLoss", year, 20e9 * scale),
            ("Assets", -year, 300e9 * scale),
        ]

    earlier = _filing(rows(2024, 0.9), accession="k2024", filed=date(2025, 2, 1))
    newest = _filing(rows(2025, 1.0), accession="k2025", filed=date(2026, 2, 1))
    assert not sec_scale.scale_errors([*earlier, *newest])[0]
    object.__setattr__(newest[0], "form", "10-Q")
    records = [*earlier, *newest]
    held, _ = sec_scale.scale_errors(records)
    assert held == {i for i, r in enumerate(records) if r.accession == "k2025"}


def _accession_replaced(kind: str, value: str) -> Mutator:
    def edit(data: Any) -> None:
        if kind == "filings":
            data["filings"]["recent"]["accessionNumber"][0] = value
            return
        for concepts in data["facts"].values():
            for body in concepts.values():
                for facts in body["units"].values():
                    for f in facts:
                        if f["accn"] == NEWEST_10Q:
                            f["accn"] = value

    return _json_edit(edit)


@pytest.mark.parametrize("value", ["not-an-accession", "0001018724-26-00002X", "1018724-26-000026"])
@pytest.mark.parametrize("kind", ["facts", "filings"])
async def test_a_malformed_accession_is_refused(kind: str, value: str) -> None:
    """Synthetic: the newest filing's accession number given another shape, in company facts (AMZN's newest 10-Q) or
    the filings list (AAPL's newest row): served, and filing links built on it (round 55: KO served 633 facts under
    "not-an-accession"). Every one of 2,622,988 genuine facts of 123 filers and 28,010 filings-list rows of 15 is
    ten digits, two and six."""
    request = _plan(SecEdgarAdapter, RequestKind.FILINGS if kind == "filings" else RequestKind.COMPANY_FACTS)
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _accession_replaced(kind, value)})


@pytest.mark.parametrize("document", ["https://evil.example/x.htm", "../../other/x.htm", "a b.htm"])
async def test_a_primary_document_that_is_no_file_of_its_filing_is_refused(document: str) -> None:
    """Synthetic: AAPL's newest row's primary document given as another site's address, a path out of its folder, or
    a name with a space: it was placed in the filing's link (round 55, minor). Every genuine primary document of
    29,011 rows names a file, or a rendering's folder and file, in the filing's folder."""

    def edit(data: Any) -> None:
        data["filings"]["recent"]["primaryDocument"][0] = document

    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)})


@pytest.mark.parametrize(("form", "days", "held"), [("10-Q", 3, True), ("8-K", 3, True), ("10-Q", 2, False)])
async def test_a_periodic_or_current_report_accepted_days_after_its_date_is_refused(
    form: str, days: int, held: bool
) -> None:
    """Synthetic: AAPL's newest 10-Q, or 8-K, accepted 3 days after its filing date: served (round 55). A 10-K, 10-Q
    or 8-K is accepted at most 2 days after its filing date on all 17,802 such genuine rows of 122 filers (a
    TRIO-TECH 10-K at 23:14 Eastern the next day); only other forms are accepted later: held. 2 days later is
    served."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index(form)
        recent["acceptanceDateTime"][i] = (
            f"{date.fromisoformat(recent['filingDate'][i]) + timedelta(days=days)}T15:00:00.000Z"
        )

    if held:
        await _assert_filing_row_held(_json_edit(edit))
    else:
        resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.FILINGS), {0: _json_edit(edit)})
        assert not resp.quarantined


# --- review round 56 (P1) ---


@pytest.mark.parametrize(
    ("unit", "factor"), [("EUR", 10.0), ("EUR", 1.0), ("GBP", 1000.0), ("USD/shares", 10.0), ("pure", 1.0)]
)
async def test_a_headline_copied_into_another_unit_beside_its_dollar_figure_is_held(unit: str, factor: float) -> None:
    """Synthetic: AMZN's newest 10-Q revenue and net income current cells copied into another unit, the dollar cells
    left in place: the copies were served fresh beside them (round 56: HD's revenue as EUR 1,330B beside 133B, AAPL's
    net income as GBP 132,175B, KO's revenue as 'USD/shares'). Of 302,749 genuine money-headline cells of 123 filers
    only 5, PEP's current debt in euros and Canadian dollars, carry a second unit. The copies are held, the dollar
    figures served."""
    concepts = ("RevenueFromContractWithCustomerExcludingAssessedTax", "NetIncomeLoss")

    def edit(data: Any) -> None:
        for concept in concepts:
            units = data["facts"]["us-gaap"][concept]["units"]
            copies = [
                dict(f, val=f["val"] * factor)
                for f in units["USD"]
                if f["accn"] == NEWEST_10Q and f["end"] == "2026-06-30"
            ]
            assert copies
            units.setdefault(unit, []).extend(copies)

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)})
    current = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept in concepts
        and f.accession == NEWEST_10Q
        and f.period_end == date(2026, 6, 30)
    ]
    assert current
    assert all(f.unit == "USD" for f in current)


def test_long_term_debt_in_another_currency_beside_its_dollar_total_is_not_held() -> None:
    """PEP reports current debt in euros and Canadian dollars beside its dollar total (the only genuine money-headline
    cells of 123 filers in two units): a detail, not held. The same euro figure with no dollar total beside it is."""
    records = _filing([("LongTermDebtCurrent", -2025, 5e9), ("Assets", -2025, 100e9)], accession="k")  # synthetic
    euro = _filing([("LongTermDebtCurrent", -2025, 1e9)], accession="k", unit="EUR")
    assert not sec_scale.unit_class_slips([*records, *euro])
    alone = [r for r in records if r.concept != "LongTermDebtCurrent"]
    assert sec_scale.unit_class_slips([*alone, *euro]) == {len(alone)}


# --- review round 57 (P1) ---


def _report_at(form: str, shift: int, *, to: str | None = None) -> Mutator:
    """The newest row of `form` on AAPL's recorded list (relabelled `to`) reporting `shift` days from its filing."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index(form)
        if to:  # relabelled whole, core type and a document of no form included, so only the report date is judged
            recent["form"][i] = recent["core_type"][i] = to
            # a Form 3 rendering (xslF345) elsewhere is held since round 84, and a 13F-HR carries its own since round 85
            recent["primaryDocument"][i] = "xslForm13F_X02/primary_doc.xml" if to == "13F-HR" else "primary_doc.xml"
        recent["reportDate"][i] = (date.fromisoformat(recent["filingDate"][i]) + timedelta(days=shift)).isoformat()

    return _json_edit(edit)


@pytest.mark.parametrize(
    ("form", "to", "shift", "held"),
    [
        ("8-K", None, -730, True),
        ("8-K", None, -60, False),  # within the 371 days genuine 8-Ks reach: a stated limit
        ("3", None, -3650, True),
        ("3", None, -400, False),
        ("3", "13F-HR", 120, True),
        ("3", "13F-HR", -730, True),
        ("3", "13F-HR", -40, False),
        ("3", "11-K", -1825, True),
        ("3", "11-K", -180, False),
        ("DEF 14A", None, 365, True),
        ("DEF 14A", None, 60, False),
        ("4", None, 30, True),
    ],
)
async def test_a_report_date_outside_its_forms_genuine_range_is_held(
    form: str, to: str | None, shift: int, held: bool
) -> None:
    """Synthetic (round 57): a 13F-HR reporting 120 days after its filing, an 8-K's event moved back two years, a Form
    3's ten years, an 11-K's five and a 13F-HR's two were served. Of 76,003 genuine rows of 122 filers with a report
    date only proxy and information statements and a redemption notice report after filing (at most 86 days), and the
    longest genuine lags are 371 days for an 8-K, 1,469 for a Form 3, 195 for an 11-K and 55 for a 13F-HR: rows past
    REPORT_AFTER_FILING or their form's REPORT_LAG_BOUND are held, those within their genuine range served."""
    mutate = _report_at(form, shift, to=to)
    if held:
        await _assert_filing_row_held(mutate)
    else:
        resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.FILINGS), {0: mutate})
        assert not resp.quarantined


async def test_genuine_filings_rows_of_small_and_old_filers_are_served() -> None:
    """Rows shaped as genuine rows of the 122 filers' lists that round 57 found refusing their whole lists (41 of 122):
    a 10-Q with no description and a document form10-q.htm (192 such), a 10-Q described "QUARTERLY REPORT", a 10-K
    filed as text (a69915e10-k.txt), an 8-K/A described "8-K" (Ford, Gap, UNH), a 10-Q reporting on its filing date
    (First Northern Community Bancorp) and an SEC order on an application accepted months before its date (Logan
    Ridge's APP ORDR). Every row is served and none is held."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        quarters = [i for i, f in enumerate(recent["form"]) if f == "10-Q"]
        recent["primaryDocDescription"][quarters[0]] = ""
        recent["primaryDocument"][quarters[0]] = "form10-q.htm"
        recent["primaryDocDescription"][quarters[1]] = "QUARTERLY REPORT"
        recent["reportDate"][quarters[-1]] = recent["filingDate"][quarters[-1]]
        annual = recent["form"].index("10-K")
        recent["primaryDocument"][annual] = "a69915e10-k.txt"
        recent["primaryDocDescription"][recent["form"].index("8-K/A")] = "8-K"
        order = recent["form"].index("UPLOAD")
        recent["form"][order] = "APP ORDR"
        accepted = date.fromisoformat(recent["filingDate"][order]) - timedelta(days=197)
        recent["acceptanceDateTime"][order] = f"{accepted.isoformat()}T18:04:00.000Z"
        # its accession names the year it was accepted in, as on every genuine row
        head, _, tail = recent["accessionNumber"][order].split("-")
        recent["accessionNumber"][order] = f"{head}-{accepted.year % 100:02d}-{tail}"

    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)
    clean = await _replay(SecEdgarAdapter, request)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)})
    assert not resp.quarantined
    assert len(resp.records) == len(clean.records)


@pytest.mark.parametrize(("form", "lag", "agrees"), [("10-Q", 544, True), ("10-K", 452, True), ("10-Q", 701, False)])
def test_a_late_filers_catch_up_report_is_served(form: str, lag: int, agrees: bool) -> None:
    """Lodging Fund REIT III filed its 10-Q for September 2022 on 2024-03-27, 544 days later, and its 10-K for 2022
    452 days later (round 55's bound of 200 and 150 days refused its list, and six more, whole). A 10-Q or 10-K
    original reports at most LIST_MAX_REPORT_LAG before its filing."""
    filed = date(2024, 3, 27)
    assert sec_edgar._filing_dates_agree(form, filed, None, filed - timedelta(days=lag), date(2026, 12, 31)) is agrees


async def test_a_cot_spreading_figure_that_is_no_number_refuses_its_row() -> None:
    """Synthetic (round 57): the newest week's managed-money spreading given as text: long and short refuse such a row,
    the spreading figure was served as missing. It fails the schema now."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="disaggregated", futures_only=None)

    def edit(body: str) -> str:
        rows = json.loads(body)
        field = next(f for f in ("m_money_positions_spread", "m_money_positions_spread_all") if f in rows[0])
        rows[0][field] = "n/a"
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: edit})


# --- review round 58 (P1) ---


async def test_a_forms_filter_does_not_bypass_the_filings_checks() -> None:
    """Synthetic (round 58): the newest 10-Q's report date moved between the previous 10-Q's period and the 10-K's,
    asked for with forms=10-Q: the out-of-order check saw only 10-Qs and served it (MSFT's 10-Q of 2026-10-28 served
    reporting 2026-04-30, at 10 of 10 lists). The checks run on the whole list before the filter, as company facts'
    concepts filter does: held, and every served row is a 10-Q."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        rows = sorted(
            (recent["filingDate"][i], recent["accessionNumber"][i], i)
            for i, f in enumerate(recent["form"])
            if f in ("10-Q", "10-K")
        )
        forms = [recent["form"][i] for _, _, i in rows]
        # the newest first-quarter 10-Q, the 10-K before it and the third-quarter 10-Q before that
        k = max(k for k in range(2, len(rows)) if forms[k - 2 : k + 1] == ["10-Q", "10-K", "10-Q"])
        third, annual, first = (rows[k - j][2] for j in (2, 1, 0))
        between = date.fromisoformat(recent["reportDate"][third]) + timedelta(days=30)
        assert between < date.fromisoformat(recent["reportDate"][annual])
        recent["reportDate"][first] = between.isoformat()
        recent["primaryDocument"][first] = "a10-q.htm"  # a document carrying no date

    request, only = _plan(SecEdgarAdapter, RequestKind.FILINGS), {"forms": "10-Q"}
    clean = {_filing_key(f) for f in (await _replay(SecEdgarAdapter, request, params=only)).records}
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)}, params=only)
    assert resp.quarantined
    assert {getattr(f, "form", None) for f in resp.records} == {"10-Q"}
    assert {_filing_key(f) for f in resp.records} <= clean


@pytest.mark.parametrize("label", ["10-q", "10-Q ", " 10-Q", "\uff110-Q"])
async def test_a_form_written_otherwise_than_edgar_writes_it_is_held(label: str) -> None:
    """Synthetic (round 58): the newest 10-Q relabelled "10-q" with its report date moved back three years escaped
    every periodic check, compared exactly, and a forms=10-Q filter served it, compared upper-cased (121 of 121
    lists). All 149,478 genuine forms of 122 filers are upper-case ASCII with no outer space: any other is held."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index("10-Q")
        recent["form"][i] = label
        recent["reportDate"][i] = (date.fromisoformat(recent["reportDate"][i]) - timedelta(days=1095)).isoformat()

    await _assert_filing_row_held(_json_edit(edit))
    request, only = _plan(SecEdgarAdapter, RequestKind.FILINGS), {"forms": "10-Q"}
    clean = {_filing_key(f) for f in (await _replay(SecEdgarAdapter, request, params=only)).records}
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)}, params=only)
    assert resp.records
    assert {_filing_key(f) for f in resp.records} <= clean


@pytest.mark.parametrize(
    ("page", "report", "agrees"),
    [
        ("aapl-20260627.htm", date(2026, 6, 27), True),
        ("sunc-20261103.htm", date(2026, 9, 30), False),  # SunocoCorp's 8-K document on its 10-Q (round 58)
        ("d865888d425.htm", date(2026, 9, 30), False),  # a Form 425 document (TechTarget, round 58)
        ("itt_nt-10q1-25.htm", date(2025, 12, 31), False),  # a late notice's document
        ("fhb-20200508x10q.htm", date(2020, 3, 31), True),  # named for its filing date, not ticker-date alone
        ("cal20190722_10q.htm", date(2019, 8, 3), True),
    ],
)
def test_a_periodic_document_named_for_a_date_carries_its_report_date(page: str, report: date, agrees: bool) -> None:
    """Round 58: a shifted document column served TechTarget's and SunocoCorp's lists, whose 10-Qs borrowed a 425's,
    an NT 10-Q's and a ticker-dated 8-K's documents. A 10-Q or 10-K document named for its ticker and a date carries
    its report date on all 1,967 such of 122 filers (documents dated otherwise, 25 genuine, are not read), and none
    of 4,586 is named for a 425 or an NT 10-Q or 10-K."""
    assert sec_edgar._periodic_document(page, report) is agrees


# --- review round 59 (P1) ---


def _relabel_facts(accession: str, form: str) -> Mutator:
    """Every fact of one filing in AMZN's recorded company facts given another form."""

    def edit(data: dict[str, Any]) -> None:
        for f in _each_fact(data, accession):
            f["form"] = form

    return _json_edit(edit)


@pytest.mark.parametrize("form", ["10Q", "10-KT", "8-K", "20-F", "S-1"])
async def test_a_newest_filing_relabelled_as_a_form_not_served_turns_the_figures_stale(form: str) -> None:
    """Synthetic (round 59): COST's newest 10-Q given the form "10Q", "8-K" or "20-F" was left out as another form's,
    and the older figures were served fresh with no word. No filing of 123 filers' company facts in a form not served
    is filed after every 10-K and 10-Q and reports a later us-gaap period: AMZN's newest 10-K so relabelled leaves its
    figures out, and the response is stale a week after it, with a note naming it."""
    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _relabel_facts(NEWEST_10K, form)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert not [f for f in resp.records if getattr(f, "accession", None) == NEWEST_10K]
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE
    assert any(f"The {form} filing of 2026-02-06 reports later" in n for n in resp.notes)


@pytest.mark.parametrize("form", ["10-k", "10-K ", "\uff110-K"])
async def test_a_fact_form_written_otherwise_than_edgar_writes_it_is_refused(form: str) -> None:
    """Synthetic (round 59): a filing's forms written "10-q" were dropped as another form's. All 2,622,988 facts of
    123 filers name their form as EDGAR writes it, upper-case ASCII without outer space: such a fact fails the
    schema."""
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(
            SecEdgarAdapter,
            _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
            {0: _relabel_facts(NEWEST_10K, form)},
            now=datetime(2026, 2, 20, 12, tzinfo=UTC),
        )


def _relabel_row(form: str, to: str, **columns: Any) -> Mutator:
    """The newest row of `form` on AAPL's recorded filings list given the form `to` and the column values given."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index(form)
        recent["form"][i] = to
        for name, value in columns.items():
            recent[name][i] = value

    return _json_edit(edit)


@pytest.mark.parametrize(
    ("form", "to", "columns"),
    [
        ("10-Q", "10Q", {}),  # its description still names a 10-Q
        ("10-Q", "S-8", {}),
        ("10-Q", "NT 10-Q", {"primaryDocDescription": ""}),  # a notice never carries XBRL
        ("10-K", "ARS", {"primaryDocDescription": ""}),
        ("10-K", "10-K405", {"primaryDocDescription": ""}),
        ("4", "4/A", {}),  # its core type is still "4"
        ("8-K", "8-K/A", {"core_type": "8-K"}),
    ],
)
async def test_a_row_relabelled_outside_its_form_is_held(form: str, to: str, columns: dict[str, Any]) -> None:
    """Synthetic (round 59): a 10-Q relabelled "10Q", "10 -Q", "S-8" or "NT 10-Q", or a 10-K "10-K405" or "ARS",
    with its report date moved back three years, was served at 121 of 121 lists, and a Form 4 relabelled 4/A at 26
    of 26. On 122 filers' lists no row outside the 10-Q and 10-K family has a description naming either (0 of
    149,478), the core type is the form itself or XBRL, LETTER, REDACTED EXHIBIT, ORDER or an exhibit's code on every
    row, and none of 60,517 rows of a form that never carries XBRL (ARS, NT 10-Q or 10-K, 10-K405, 10QSB, 10KSB,
    Forms 3, 4, 5 and 144) is flagged as XBRL: held."""
    await _assert_filing_row_held(_relabel_row(form, to, **columns))


# --- review round 60 (P1) ---


@pytest.mark.parametrize("seed", ["one_fact_a_day_later", "dated_two_days_after_its_period"])
async def test_a_newest_filing_left_out_as_misdated_turns_the_figures_stale(seed: str) -> None:
    """Synthetic (round 60): one fact of COST's newest 10-Q dated a day later than the rest, or the whole 10-Q dated
    two days after its period end, left the filing out as misdated, and the 10-K before it was served fresh. AMZN's
    newest 10-K so misdated is left out, and it supersedes the figures shown: stale a week after it, with a note."""

    def edit(data: dict[str, Any]) -> None:
        facts = _each_fact(data, NEWEST_10K)
        if seed == "one_fact_a_day_later":
            facts[0]["filed"] = "2026-02-07"
        else:
            for f in facts:
                f["filed"] = "2026-01-02"

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert not [f for f in resp.records if getattr(f, "accession", None) == NEWEST_10K]
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE
    assert any("left out for dates that cannot be a filing's" in n for n in resp.notes)


# --- review round 61 (P1) ---


async def test_a_zero_eps_beside_its_filings_income_is_held() -> None:
    """Synthetic (round 61): the newest filing's diluted and basic EPS set to 0 were served at 42 of 42 filers, as a 0
    has no logarithm for the ratio checks. Of 431 genuine zero EPS facts of 123 filers, none sits beside income of $1M
    or more that its weighted shares put at $0.10 or more a share: AMZN's newest 10-K's EPS so zeroed is held."""
    eps = ("EarningsPerShareDiluted", "EarningsPerShareBasic")

    def edit(data: dict[str, Any]) -> None:
        for name in eps:
            for f in data["facts"]["us-gaap"][name]["units"]["USD/shares"]:
                if f["accn"] == NEWEST_10K:
                    f["val"] = 0

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept in eps and f.accession == NEWEST_10K and f.value == 0
    ]


def test_a_zero_eps_is_held_only_beside_material_income_per_share() -> None:
    """Synthetic: a zero EPS beside $5M of income over 1M weighted shares ($5 a share), or $1.2M over 10M ($0.12), is
    held; beside $8,000 of income (a shell's genuine zero, $0.07 a share at most on 123 filers) or with no share count
    in its filing, an earlier filing's or its cover page, it is kept."""

    def filing(income: float, shares: float | None, accession: str) -> list[FundamentalFact]:
        end = date(2025, 9, 30)
        rows = [_quarter_fact("NetIncomeLoss", income, end, accession)]
        if shares is not None:
            rows.append(
                _quarter_fact("WeightedAverageNumberOfDilutedSharesOutstanding", shares, end, accession).model_copy(
                    update={"unit": "shares"}
                )
            )
        rows.append(
            _quarter_fact("EarningsPerShareDiluted", 0.0, end, accession).model_copy(update={"unit": "USD/shares"})
        )
        return rows

    for income, shares, held in (
        (5e6, 1e6, True),
        (8_000, 1e6, False),
        (5e6, None, False),
        (-5e6, 1e6, True),
        (1.2e6, 1e7, True),
    ):
        records = filing(income, shares, "a")
        zero = next(i for i, f in enumerate(records) if f.concept == "EarningsPerShareDiluted")
        assert (zero in sec_scale._zero_eps(records)) is held


def test_a_ratio_is_judged_against_the_filers_recent_level_after_a_unit_change() -> None:
    """Synthetic (round 61): MCD counts its weighted shares in millions in recent filings, 10^6 from the rest of its
    history, so the EPS ratio's whole-history level could not judge them and both EPS x10 were served. An instance
    whose recent instances also sit beyond 10^2.5 from that level is judged against them; one near the whole
    history's level, or with no such recent move, is judged as before."""
    assert sec_scale._against_recent(-5.0, 0.0, -6.0) == 1.0
    assert sec_scale._against_recent(-6.0, 0.0, -6.0) == 0.0
    assert sec_scale._against_recent(1.0, 0.0, -6.0) == 1.0  # near the whole history: as before
    assert sec_scale._against_recent(-5.0, 0.0, None) == -5.0
    # the recent level is taken only where the recent instances agree: across the change itself they do not
    records = [
        _quarter_fact("NetIncomeLoss", 1.0, date(2020, 3, 31) + timedelta(days=91 * k), f"a{k}") for k in range(20)
    ]
    levels = [(0.0 if k < 6 else -6.0, [k]) for k in range(20)]
    recent = sec_scale._recent_levels(records, levels)
    assert recent[19] == -6.0  # its eight nearest earlier instances all at -6
    assert recent[10] is None  # four at 0, four at -6
    assert recent[5] == 0.0


# --- review round 62 (P1) ---


async def test_a_combined_cot_report_relabelled_futures_only_fails_its_row_ids() -> None:
    """Synthetic (round 62): the futures-and-options combined window served for a futures-only request, every row's
    report kind relabelled FutOnly. It was served fresh with 16% to 45% more open interest than the futures-only
    report. Each id ends in its report kind, F or C (360 of 360 recorded rows), so the rows are malformed."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="legacy", futures_only=None)
    dataset = cftc.DATASETS[("legacy", False)]
    recorded = [json.loads(p.read_text()) for p in sorted((CASSETTES / "cftc").glob("*.json"))]
    combined = next(
        i["response"]["body"]
        for c in recorded
        for i in c["interactions"]
        if i["request"]["url"].endswith(f"/{dataset}.json") and "13874A" in i["request"]["params"]["$where"]
    )

    def relabel(_body: str) -> str:
        rows = json.loads(combined)
        for r in rows:
            r["futonly_or_combined"] = "FutOnly"
        return json.dumps(rows)

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(CftcAdapter, request, {0: relabel})
    row = {"id": "261013067651C", "cftc_contract_market_code": "067651", "futonly_or_combined": "FutOnly"}
    with pytest.raises(ValueError, match="report kind"):
        cftc._id_matches(row, "2026-10-13")
    cftc._id_matches({**row, "futonly_or_combined": "Combined"}, "2026-10-13")


async def test_a_filings_list_with_its_dates_shifted_a_row_is_refused() -> None:
    """Synthetic (round 62): the recorded filings list's filing and acceptance dates moved one row together, each
    filing given its neighbour's dates: served on 122 of 122 lists. An accession number names the year EDGAR accepted
    it in (New York time: 149,478 of 149,478 genuine rows), so a list shifted across a year boundary is refused,
    shifted either way or filtered to one form; a list whose filings all fall in one year is a stated limit."""
    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)
    for shift in (1, -1):
        for forms in (None, "10-Q", "8-K"):

            def edit(data: dict[str, Any], shift: int = shift) -> None:
                recent = data["filings"]["recent"]
                for column in ("filingDate", "acceptanceDateTime"):
                    values = recent[column]
                    recent[column] = values[shift:] + values[:shift]

            with pytest.raises(DataQualityError, match="acceptance_years"):
                await _replay(
                    SecEdgarAdapter, request, {0: _json_edit(edit)}, params={"forms": forms} if forms else None
                )


def test_an_acceptance_after_midnight_utc_on_new_years_day_is_in_the_year_before() -> None:
    """Synthetic: a filing accepted at 00:57 UTC on 1 January 2025 was accepted on 31 December 2024 in New York, the
    year its accession number names (MCD's Form 4 0001567619-24-000427, genuinely): it agrees; a year later does not."""
    accepted, latest = datetime(2025, 1, 1, 0, 57, tzinfo=UTC), date(2026, 12, 31)
    assert sec_edgar._accepted_in_accession_year("0001567619-24-000427", accepted, latest)
    assert not sec_edgar._accepted_in_accession_year("0001567619-25-000427", accepted, latest)
    assert not sec_edgar._accepted_in_accession_year("0001567619-24-000427", accepted + timedelta(days=1), latest)
    assert sec_edgar._accepted_in_accession_year("0001567619-24-000427", None, latest)
    # an acceptance in the future is held by the row's own date checks, not counted as a column shift
    assert sec_edgar._accepted_in_accession_year("0001567619-24-000427", datetime(2031, 1, 1, tzinfo=UTC), latest)


# --- review round 63 (P1) ---


@pytest.mark.parametrize("kind", [RequestKind.CRYPTO_DERIVATIVES, RequestKind.BARS])
async def test_a_kraken_precision_past_its_bounds_is_a_typed_outage(kind: RequestKind) -> None:
    """Synthetic (round 63): one instrument nobody asked for given a contractValueTradePrecision of 3e9 (recorded: -3
    to 4). CCXT expands a precision digit by digit while loading markets, before any check of ours: MemoryError after
    69 s escaped fetch untyped. A precision past 18 is malformed before CCXT parses it: a typed outage."""
    request = _plan(KrakenFuturesAdapter, kind)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))

    def edit(body: str) -> str:
        data = json.loads(body)
        if "instruments" in data:
            data["instruments"][-1]["contractValueTradePrecision"] = 3_000_000_000
        return json.dumps(data)

    with pytest.raises(ProviderDown, match="past its bounds"):
        await _replay(KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), edit))

    def written(body: str) -> str:  # round 64: the same precision as a string with underscores, which int() reads
        data = json.loads(body)
        if "instruments" in data:
            data["instruments"][-1]["contractValueTradePrecision"] = "3_000_000_000"
        return json.dumps(data)

    with pytest.raises(ProviderDown, match="past its bounds"):
        await _replay(KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), written))


@pytest.mark.parametrize(
    "value",
    [
        "1e99999999",
        "1e-9999999",
        "9" * 65,
        "1e0000030000000",
        "1e10_000_000",
        "1e 10000000",
        "1E+000099999",
        " 1e99999999",
    ],
)
async def test_a_kraken_number_written_past_its_bounds_is_a_typed_outage(value: str) -> None:
    """Synthetic (rounds 63, 64): PF_XBTUSD's mark given as the string "1e99999999": CCXT raised 10 to its exponent
    while parsing funding, 430 s of CPU that blocked every other fetch on the event loop; written with an exponent's
    leading zeros, underscores or a space it passed a pattern for the plain form (round 64: 14 to 71 s). Recorded
    numeric strings are plain decimals of at most 17 characters: any string that reads as a number in another form,
    or with more than 40 digits on a side of its point, is malformed."""

    def seed(t: dict[str, Any]) -> None:
        t["markPrice"] = value

    with pytest.raises(ProviderDown, match="past its bounds"):
        await _derivatives(seed)


def test_kraken_numbers_within_their_bounds_pass() -> None:
    """The bounds leave every recorded number as it is: a timestamp in ms, a precision of -3, a price as a string."""
    body = {
        "serverTime": 1785369600000,
        "instruments": [{"contractValueTradePrecision": -3}],
        "x": ["64000.5", "-0.0012", "PF_XBTUSD", "2026-10-21T09:37:40.471Z", "perpetual", "-", ""],
    }
    assert kraken_futures._unbounded_number(body) is None
    assert kraken_futures._unbounded_number({"a": [[[2**60]]]}) is not None
    assert kraken_futures._unbounded_number({"tickPrecision": 19.0}) is not None


async def test_a_treasury_curve_on_a_bond_market_holiday_is_held() -> None:
    """Synthetic (round 63): a curve made up for Columbus Day 2026 (each tenor midway between 10/09 and 10/13), when
    the exchanges open but the bond market closes. It was served fresh and cleared the gap warning. Treasury publishes
    no curve on Columbus Day or Veterans Day (the recorded file has no 10/12 row): such a row is held, and the clean
    file no longer reports that day as a gap."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    clean = await _replay(TreasuryAdapter, request)
    assert not any("2026-10-12" in w for w in clean.quality.warnings)

    def columbus(rows: list[list[str]]) -> None:
        after = next(i for i, r in enumerate(rows) if r and r[0] == "10/13/2026")
        before = next(i for i, r in enumerate(rows) if r and r[0] == "10/09/2026")
        mid = [
            f"{(float(a) + float(b)) / 2:.2f}" if a and b else ""
            for a, b in zip(rows[after][1:], rows[before][1:], strict=True)
        ]
        rows.insert(after + 1, ["10/12/2026", *mid])  # rows run newest first

    resp = await _replay(TreasuryAdapter, request, {0: _csv_edit(columbus)})
    assert {p.ts.date() for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)} == {date(2026, 10, 12)}
    assert not [p for p in resp.records if isinstance(p, TreasuryYieldPoint) and p.ts.date() == date(2026, 10, 12)]


def test_bond_market_holidays_are_columbus_and_veterans_day() -> None:
    """Columbus Day is the second Monday of October; Veterans Day is 11 November, observed on the Monday when it falls
    on a Sunday and closing nothing on a Saturday. Good Friday and Labor Day are left to the exchange calendar."""
    assert treasury._bond_market_holiday(date(2026, 10, 12))
    assert not treasury._bond_market_holiday(date(2026, 10, 5))
    assert treasury._bond_market_holiday(date(2026, 11, 11))
    assert treasury._bond_market_holiday(date(2018, 11, 12))  # 11 November 2018 was a Sunday
    assert not treasury._bond_market_holiday(date(2023, 11, 10))  # a Saturday's closes nothing
    assert not treasury._bond_market_holiday(date(2026, 9, 7))


# --- review round 65 (P1) ---


@pytest.mark.parametrize("shares", ["zeroed", "removed"])
async def test_a_zero_eps_beside_zeroed_or_removed_share_counts_is_held(shares: str) -> None:
    """Synthetic (round 65): the newest filing's EPS set to 0 with its weighted share counts also set to 0, or removed,
    was served at 10 of 10 filers (AAPL's diluted EPS as 0 for 8.98): the zero check read only its own filing's count.
    The count is then the latest earlier filing's, else the cover page's: on those, no genuine zero EPS of 123 filers
    beside $1M or more of income reaches $0.10 a share (the largest $0.092 and $0.097). AMZN's newest 10-K so seeded
    is held."""
    eps = ("EarningsPerShareDiluted", "EarningsPerShareBasic")
    counts = ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic")

    def edit(data: dict[str, Any]) -> None:
        for name in eps:
            for f in data["facts"]["us-gaap"][name]["units"]["USD/shares"]:
                if f["accn"] == NEWEST_10K:
                    f["val"] = 0
        for name in counts:
            for unit in data["facts"]["us-gaap"].get(name, {}).get("units", {}).values():
                if shares == "removed":
                    unit[:] = [f for f in unit if f["accn"] != NEWEST_10K]
                else:
                    for f in unit:
                        if f["accn"] == NEWEST_10K:
                            f["val"] = 0

    try:
        resp = await _replay(
            SecEdgarAdapter,
            _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
            {0: _json_edit(edit)},
            now=datetime(2026, 2, 20, 12, tzinfo=UTC),
        )
    except (Stale, DataQualityError):
        return
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept in eps and f.accession == NEWEST_10K and f.value == 0
    ]


def test_a_zero_eps_with_no_share_count_of_its_own_is_judged_on_an_earlier_one() -> None:
    """Synthetic: a zero EPS beside $5M of income with no weighted share count in its filing is judged on the latest
    earlier filing's count (1M: $5 a share, held; 1B: $0.005, kept), else on its own cover page's shares."""

    def shares(value: float, end: date, accession: str, concept: str) -> FundamentalFact:
        return _quarter_fact(concept, value, end, accession).model_copy(update={"unit": "shares"})

    end = date(2025, 9, 30)
    current = [
        _quarter_fact("NetIncomeLoss", 5e6, end, "new"),
        _quarter_fact("EarningsPerShareDiluted", 0.0, end, "new").model_copy(update={"unit": "USD/shares"}),
    ]
    for earlier, held in ((1e6, True), (1e9, False)):
        records = [shares(earlier, date(2025, 6, 30), "old", "WeightedAverageNumberOfDilutedSharesOutstanding")]
        records += current
        assert (len(records) - 1 in sec_scale._zero_eps(records)) is held
    covered = [
        *current,
        shares(2e6, end, "new", "EntityCommonStockSharesOutstanding").model_copy(update={"taxonomy": "dei"}),
    ]
    assert 1 in sec_scale._zero_eps(covered)


async def test_a_newest_filing_two_fifths_zeros_is_held() -> None:
    """Synthetic (round 65): 40% of the current-column facts of the newest filing set to 0 (the first in concept order)
    were served fresh at AAPL, AMZN and MSFT (74 of AAPL's 82 zeros) while the bound was half: of 6,379 genuine filings
    of 123 filers with 50 or more current-column facts the largest share of zeros is 0.289, so the bound is 0.35."""
    target: list[str] = []

    def seed(data: dict[str, Any]) -> None:
        target.append(_newest_accession(data))
        money = [
            f
            for body in data["facts"]["us-gaap"].values()
            for f in body["units"].get("USD", [])
            if f["accn"] == target[0]
        ]
        ends = Counter(f["end"] for f in money)
        main = max(e for e, n in ends.items() if 2 * n >= max(ends.values()))
        column = sorted((f for f in money if f["end"] == main), key=lambda f: (f.get("start") or "", f["val"]))
        for f in column[: (2 * len(column) + 4) // 5]:
            f["val"] = 0

    served = await _served_of(seed)
    assert served is None or not [f for f in served if f.accession == target[0] and f.value == 0]


@pytest.mark.parametrize(("column", "as_"), [("7 Yr", "5 Yr"), ("2 Mo", "1 Mo")])
async def test_a_treasury_column_headed_as_another_is_schema_drift(column: str, as_: str) -> None:
    """Synthetic (round 65): the 7 Yr column headed "5 Yr" served the 7Y yields as the 5Y (5.02 for 4.94 on 2026-10-20)
    and no 7Y at all, with no check failing: csv.DictReader keeps the last of two columns of one name, and only the
    required columns' presence was checked. No genuine file names a column twice."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def rename(rows: list[list[str]]) -> None:
        rows[0][rows[0].index(column)] = as_

    with pytest.raises(DataQualityError, match="repeated"):
        await _replay(TreasuryAdapter, request, {0: _csv_edit(rename)})


# --- review round 66 (P1) ---


@pytest.mark.parametrize("header", ["5 Yr ", " 10 Yr", "1 Mo\t"])
async def test_a_treasury_header_padded_with_space_is_read_by_its_name(header: str) -> None:
    """Synthetic (round 66): the 5 Yr header written "5 Yr " passed the required-column check, which strips names, and
    was then read raw: the 5Y (4.94 on 2026-10-20) was missing on every day with no warning. Rows are now read by the
    names as checked, so the tenor is served whole."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    name = header.strip()

    def pad(rows: list[list[str]]) -> None:
        rows[0][rows[0].index(name)] = header

    clean = await _replay(TreasuryAdapter, request, {})
    padded = await _replay(TreasuryAdapter, request, {0: _csv_edit(pad)})
    tenor = treasury.COLUMNS[name]

    def points(resp: DataResponse) -> list[tuple[datetime, float]]:
        return sorted(
            (p.ts, p.yield_pct) for p in resp.records if isinstance(p, TreasuryYieldPoint) and p.tenor == tenor
        )

    assert points(padded) == points(clean) != []


@pytest.mark.parametrize(
    ("renames", "why"),
    [({"5 Yr": "5 Year", "7 Yr": "5 Yr"}, "unknown"), ({"10 Yr": "20 Yr", "20 Yr": "10 Yr"}, "order")],
)
async def test_a_treasury_column_renamed_or_exchanged_is_schema_drift(renames: dict[str, str], why: str) -> None:
    """Synthetic (round 66): the 5 Yr column headed "5 Year" and the 7 Yr headed "5 Yr" served the 7Y as the 5Y (5.02
    for 4.94) without a repeated name. A header name no Treasury file carries, or tenor columns out of the files'
    maturity order (two headers exchanged), is schema drift."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def rename(rows: list[list[str]]) -> None:
        rows[0] = [renames.get(h, h) for h in rows[0]]

    with pytest.raises(DataQualityError, match=why):
        await _replay(TreasuryAdapter, request, {0: _csv_edit(rename)})


@pytest.mark.parametrize("unit", ["pure", "usd/shares"])
async def test_a_zero_eps_moved_to_another_unit_is_held(unit: str) -> None:
    """Synthetic (round 66): the newest filing's EPS set to 0 and moved to the unit `pure` was served at 42 of 42
    filers (AAPL's diluted EPS as 0 for 8.98): the zero check read only `USD/shares`. All 431 genuine zero EPS of 123
    filers are filed in `USD/shares`, and judged in any unit none is held. AMZN's newest 10-K so seeded is held."""
    eps = ("EarningsPerShareDiluted", "EarningsPerShareBasic")

    def edit(data: dict[str, Any]) -> None:
        for name in eps:
            units = data["facts"]["us-gaap"][name]["units"]
            moved = [dict(f, val=0) for f in units["USD/shares"] if f["accn"] == NEWEST_10K]
            units["USD/shares"] = [f for f in units["USD/shares"] if f["accn"] != NEWEST_10K]
            units[unit] = moved

    try:
        resp = await _replay(
            SecEdgarAdapter,
            _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
            {0: _json_edit(edit)},
            now=datetime(2026, 2, 20, 12, tzinfo=UTC),
        )
    except (Stale, DataQualityError):
        return
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept in eps and f.accession == NEWEST_10K and f.value == 0
    ]


@pytest.mark.parametrize("interest", [1e15, 1e-300])
async def test_a_kraken_open_interest_far_outside_its_volume_is_held(interest: float) -> None:
    """Synthetic (round 66): PF_XBTUSD's open interest of 1e15 contracts, or 1e-300, was served fresh. Across the 209
    recorded perpetuals that traded, open interest runs 0.0127 to 2,814.5 times the 24h contract volume; 10^4 beyond
    either end is held."""

    def seed(t: dict[str, Any]) -> None:
        t["openInterest"] = interest

    resp = await _derivatives(seed)
    shown = [m for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.metric == "open_interest"]
    assert interest not in {m.value for m in shown}
    held = [m for m in resp.quarantined if isinstance(m, CryptoDerivativeMetric) and m.metric == "open_interest"]
    assert interest in {m.value for m in held}


def test_kraken_open_interest_within_its_volume_band_passes() -> None:
    """Synthetic: open interest 2,000 or 0.02 times the 24h volume (inside the recorded 0.0127 to 2,814.5) passes; a
    ticker with no volume, or none open, is not judged."""
    tickers = {
        s: {"info": {"openInterest": oi, "vol24h": vol}}
        for s, oi, vol in (("A", 2e6, 1e3), ("B", 20.0, 1e3), ("C", 1e15, 0.0), ("D", 0.0, 1e3), ("E", 3e8, 1.0))
    }
    assert kraken_futures._interest_off_volume(tickers, set(tickers)) == ["E"]


async def test_sec_unit_rows_written_as_an_object_are_rejected() -> None:
    """Synthetic (round 66): a concept's unit rows written as an object ({}) were read as no rows and the response
    served fresh, while a units map that is not one is refused: every genuine concept's rows are a list."""
    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)

    def edit(data: dict[str, Any]) -> None:
        data["facts"]["us-gaap"]["Revenues" if "Revenues" in data["facts"]["us-gaap"] else "Assets"]["units"][
            "USD"
        ] = {}

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)})


# --- review round 67 (P1) ---

_UNANCHORED = ("CostsAndExpenses", "OperatingExpenses", "GrossProfit", "NonoperatingIncomeExpense")


@pytest.mark.parametrize("factor", [10.0, -1.0])
async def test_operating_income_slipped_where_only_the_filers_own_sum_closes_is_held(factor: float) -> None:
    """Synthetic (round 67): BA tags no costs and expenses, operating expenses or non-operating income total, so no
    coded identity reached its operating income: x10 or sign-reversed in its newest 10-Q was served, though its pre-tax
    income = operating income + other non-operating income - interest and debt expense in 26 of 26 periods. AMZN's
    facts with those totals removed carry the same sum (pre-tax = operating income + interest income - interest
    expense + other non-operating income); its newest 10-K's operating income so seeded is held."""

    def edit(data: dict[str, Any]) -> None:
        gaap = data["facts"]["us-gaap"]
        for name in _UNANCHORED:
            gaap.pop(name, None)
        for f in gaap["OperatingIncomeLoss"]["units"]["USD"]:
            if f["accn"] == NEWEST_10K:
                f["val"] = f["val"] * factor

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.concept == "OperatingIncomeLoss" and f.accession == NEWEST_10K
    ]


async def test_the_filers_own_sum_removed_totals_alone_hold_nothing() -> None:
    """The same AMZN facts with those totals removed, no line seeded: nothing of the newest 10-K's income statement is
    newly held by the learned sums."""

    def edit(data: dict[str, Any]) -> None:
        for name in _UNANCHORED:
            data["facts"]["us-gaap"].pop(name, None)

    request = _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS)
    now = datetime(2026, 2, 20, 12, tzinfo=UTC)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)}, now=now)
    statement = {"OperatingIncomeLoss", "InterestExpense", "InvestmentIncomeInterest", "OtherNonoperatingIncomeExpense"}
    assert not [
        f
        for f in resp.quarantined
        if isinstance(f, FundamentalFact) and f.concept in statement and f.accession == NEWEST_10K
    ]


def test_a_filers_own_operating_sum_is_learned_only_where_it_closes() -> None:
    """Synthetic: operating income = revenue - cost of goods sold - SG&A in every period is learned (PG's statement);
    with a fifth of the periods off by a line not in the set it is learned at 0.8, below that it is not."""
    rows = [
        {"Revenues": 100.0 + k, "CostOfGoodsAndServicesSold": 50.0, "SellingGeneralAndAdministrativeExpense": 20.0}
        for k in range(10)
    ]
    for d in rows:
        d["OperatingIncomeLoss"] = d["Revenues"] - 70.0
    args = ("OperatingIncomeLoss", sec_scale._REVENUE_LINES, sec_scale._OPERATING_LINES, sec_scale._operating_adds)
    assert sec_scale._best_sum(rows, *args) == (
        "Revenues",
        ("CostOfGoodsAndServicesSold", "SellingGeneralAndAdministrativeExpense"),
    )
    for d in rows[:2]:
        d["OperatingIncomeLoss"] -= 13.0  # a charge on a line of its own
    assert sec_scale._best_sum(rows, *args) is not None
    rows[2]["OperatingIncomeLoss"] -= 13.0
    assert sec_scale._best_sum(rows, *args) is None


def test_a_seed_in_one_filing_does_not_move_the_learned_sum_to_a_base_it_lacks() -> None:
    """Synthetic (round 67, COST): revenue from contracts closes operating income in all 12 periods, `Revenues` is
    reported in 9 of them; operating income x10 in the last 2 broke those and the learner took `Revenues`, which the
    seeded filing does not report, so the seed was served. The sum over the most periods that closes 0.8 is taken."""
    contract = "RevenueFromContractWithCustomerExcludingAssessedTax"
    rows = [
        {contract: 100.0 + k, "CostOfGoodsAndServicesSold": 50.0, "SellingGeneralAndAdministrativeExpense": 20.0}
        for k in range(12)
    ]
    for k, d in enumerate(rows):
        d["OperatingIncomeLoss"] = d[contract] - 70.0
        if k < 9:
            d["Revenues"] = d[contract]
    for d in rows[-2:]:
        d["OperatingIncomeLoss"] *= 10.0
    args = ("OperatingIncomeLoss", sec_scale._REVENUE_LINES, sec_scale._OPERATING_LINES, sec_scale._operating_adds)
    assert sec_scale._best_sum(rows, *args) == (
        contract,
        ("CostOfGoodsAndServicesSold", "SellingGeneralAndAdministrativeExpense"),
    )


_CASH_CHANGE = (
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect"
)


@pytest.mark.parametrize("factor", [10.0, -1.0])
async def test_cash_flow_totals_closed_by_the_disposal_groups_cash_change_are_held(factor: float) -> None:
    """Synthetic (round 67): UNH reports two changes in cash; the one including its disposal group's closes its
    cash-flow statement (22 of 22 periods), the other none of its last six, and only the other was read: operating,
    investing and financing totals x10 or sign-reversed were served. AMZN's facts given the same two (its change in
    cash copied as the disposal group's, the original $10B off in its last three filings): the newest 10-K's operating
    cash flow so seeded is held."""
    disposal = _CASH_CHANGE + "DisposalGroupIncludingDiscontinuedOperations"

    def edit(data: dict[str, Any]) -> None:
        gaap = data["facts"]["us-gaap"]
        rows = gaap[_CASH_CHANGE]["units"]["USD"]
        gaap[disposal] = {"units": {"USD": [dict(f) for f in rows]}}
        filed = {f["accn"]: f["filed"] for f in rows if f["filed"] <= "2026-02-06"}  # through the newest 10-K
        recent = sorted(filed, key=filed.__getitem__)[-3:]
        for f in rows:
            if f["accn"] in recent:
                f["val"] = f["val"] + 1e10  # $10B off: beyond the relation's 1% of operating cash flow
        for f in gaap["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"]:
            if f["accn"] == NEWEST_10K:
                f["val"] = f["val"] * factor

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert not [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == "NetCashProvidedByUsedInOperatingActivities"
        and f.accession == NEWEST_10K
    ]


@pytest.mark.parametrize("bad", ["4.5O", "abc", "-", "4,1"])
async def test_a_malformed_eia_or_fred_value_is_a_rejected_row_not_missing(bad: str) -> None:
    """Synthetic (round 67): the newest value written "4.5O", "abc", "-" or "4,1" was read as missing, and the series
    served fresh one step older with no warning, unlike the missing marker (null, FRED's ".") and unlike NaN. A value
    that is present but no number is now a rejected row."""

    def eia(data: dict[str, Any]) -> None:
        data["response"]["data"][0]["value"] = bad

    def fred(data: dict[str, Any]) -> None:
        data["observations"][-1]["value"] = bad

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(EiaAdapter, _plan(EiaAdapter, RequestKind.MACRO_SERIES, series="WCESTUS1"), {0: _json_edit(eia)})
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(FredAdapter, _plan(FredAdapter, RequestKind.MACRO_SERIES), {1: _json_edit(fred)})


# --- review round 68 (P1) ---


@pytest.mark.parametrize("report_type", ["tff", "disaggregated", "legacy"])
async def test_a_cot_week_nearly_copying_the_week_before_is_held(report_type: str) -> None:
    """Synthetic (round 68): the newest week is the week before with non-reportable long and short and open interest
    moved by one contract and its printed changes made to match; it was served fresh (the exact-copy check compares
    the week before only, in every figure). On the recorded series no week has more than 3 of 8 of its figures
    within 2 contracts or 0.1% of any earlier week's."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)
    clean = await _replay(CftcAdapter, request)

    def nudged(body: str) -> str:
        rows = json.loads(body)  # newest first
        new = {**rows[1], "report_date_as_yyyy_mm_dd": rows[0]["report_date_as_yyyy_mm_dd"]}
        new.update({k: "0" for k in new if k.startswith("change_in_")})
        for k in ("open_interest_all", "nonrept_positions_long_all", "nonrept_positions_short_all"):
            new[k] = str(int(float(new[k])) + 1)
        for k in ("change_in_open_interest_all", "change_in_nonrept_long_all", "change_in_nonrept_short_all"):
            if k in new:
                new[k] = "1"
        new["id"] = _cot_id(new)
        rows[0] = new
        return json.dumps(rows)

    try:
        resp = await _replay(CftcAdapter, request, {0: nudged})
    except Stale:
        return
    assert clean.as_of is not None
    assert resp.as_of is not None
    assert resp.as_of < clean.as_of
    assert any("near_copied_rows" in w for w in resp.quality.warnings)


async def test_a_cot_week_replaying_an_older_week_is_held() -> None:
    """Synthetic (round 68): the newest week is the week two before it, its printed changes recomputed against the
    week before; it was served fresh. Any earlier week's figures repeated is held, as Treasury's curves are."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type="tff", futures_only=None)
    clean = await _replay(CftcAdapter, request)

    def older(body: str) -> str:
        rows = json.loads(body)  # newest first
        new = {**rows[2], "report_date_as_yyyy_mm_dd": rows[0]["report_date_as_yyyy_mm_dd"]}
        for k in new:
            if k.startswith("change_in_") and k.removeprefix("change_in_") in new:
                figure = k.removeprefix("change_in_")
                new[k] = str(float(new[figure]) - float(rows[1][figure]))
        new["id"] = _cot_id(new)
        rows[0] = new
        return json.dumps(rows)

    try:
        resp = await _replay(CftcAdapter, request, {0: older})
    except Stale:
        return
    assert clean.as_of is not None
    assert resp.as_of is not None
    assert resp.as_of < clean.as_of
    assert any("near_copied_rows" in w for w in resp.quality.warnings)


def test_cot_weeks_apart_in_most_figures_are_not_near_copies() -> None:
    """Synthetic: two weeks sharing 5 of 8 figures (within 2 contracts or 0.1%) are both kept; 6 of 8 make them copies
    of each other, and both are held."""
    week = {f"f{k}": 1000.0 * (k + 1) for k in range(8)}
    apart = {k: v + (50.0 if n >= 5 else 1.0) for n, (k, v) in enumerate(week.items())}
    assert check_near_copies([week, apart], what="week(s)").passed
    close = {k: v + (50.0 if n >= 6 else 1.0) for n, (k, v) in enumerate(week.items())}
    assert check_near_copies([week, close], what="week(s)").indices == (0, 1)


def test_a_seed_in_the_filing_judged_does_not_unlearn_its_sum() -> None:
    """Synthetic (round 68, F): the pre-tax sum closes 10 of 12 quarters (two charges on a line of their own), equity
    income x10 in the newest 10-Q breaks an eleventh, 9 of 12 is under 0.8, and the sum learned from all 12 filings is
    gone, so the seed was served. The newest filing is also judged by the sum its 11 other filings give (10 of 11)."""
    pretax = sec_scale.PRETAX_TOTALS[1]
    equity = "IncomeLossFromEquityMethodInvestments"
    records: list[FundamentalFact] = []
    index: dict[tuple[str, str, date | None, date], dict[str, int]] = {}
    for k in range(12):
        start, end, accession = (
            date(2024, 1, 1) + timedelta(days=91 * k),
            date(2024, 3, 31) + timedelta(days=91 * k),
            f"a{k:02}",
        )
        figures = {"OperatingIncomeLoss": 1000.0 + k, "OtherNonoperatingIncomeExpense": 50.0, equity: 200.0}
        figures[pretax] = figures["OperatingIncomeLoss"] + 250.0 + (300.0 if k in (2, 5) else 0.0)
        if k == 11:
            figures[equity] *= 10.0
        for concept, value in figures.items():
            index.setdefault((accession, "USD", start, end), {})[concept] = len(records)
            records.append(
                FundamentalFact(
                    cik="0000000001", concept=concept, taxonomy="us-gaap", unit="USD", value=value, period_start=start,
                    period_end=end, form="10-Q", filed=end + timedelta(days=30), accession=accession,
                )
            )  # fmt: skip
    learned, recent = sec_scale._learned_statements(records, index)
    assert recent == {f"a{k:02}" for k in range(12)}

    def lines(accession: str) -> list[set[str]]:
        return [{c for concepts, _, _ in identity for c in concepts} for identity in learned[accession]]

    assert {pretax, "OperatingIncomeLoss", "OtherNonoperatingIncomeExpense", equity} in lines("a11")
    assert lines("a00") == []  # a00 is left out, the seeded a11 kept: 9 of 11 close, under 0.8


# --- review round 69 (P1) ---


@pytest.mark.parametrize("report_type", ["tff", "disaggregated", "legacy"])
async def test_an_earlier_cot_week_overwritten_with_the_next_weeks_figures_is_held_with_it(report_type: str) -> None:
    """Synthetic (round 69): the week two before the newest given the next week's figures under its own date and id,
    printed changes made to agree. The copy check held the later, genuine week and served the copy (WTI 1,889,422 for
    1,878,576 of open interest). Neither week of a copy can be told for the genuine one: both are held."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)

    def back(body: str) -> str:
        rows = json.loads(body)  # newest first
        keep = ("id", "report_date_as_yyyy_mm_dd", "yyyy_report_week_ww")
        fake = {k: rows[2][k] if k in keep else v for k, v in rows[1].items()}
        for k in rows[1]:
            if k.startswith("change_in_"):  # the two weeks' moves now fall in the copy's week
                fake[k] = str(float(rows[1][k] or 0) + float(rows[2].get(k) or 0))
                rows[1][k] = "0"
        rows[2] = fake
        return json.dumps(rows)

    clean = await _replay(CftcAdapter, request)
    resp = await _replay(CftcAdapter, request, {0: back})
    dates = sorted({r.as_of for r in clean.records if isinstance(r, PositioningReport)})
    served = {r.as_of for r in resp.records if isinstance(r, PositioningReport)}
    assert not served & {dates[-2], dates[-3]}
    assert resp.as_of == clean.as_of  # the newest week is untouched and still served


async def test_an_earlier_treasury_day_overwritten_with_a_later_curve_is_held_with_it() -> None:
    """Synthetic (round 69): 10/16's curve overwritten with 10/19's. The copy check held 10/19, the genuine day, and
    served 10/16's 10Y at 5.15 for 5.09; both days are held, and the newest day stays served."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def back(rows: list[list[str]]) -> None:
        source = next(k for k, r in enumerate(rows) if r and r[0] == "10/19/2026")
        target = next(k for k, r in enumerate(rows) if r and r[0] == "10/16/2026")
        rows[target] = [rows[target][0], *rows[source][1:]]

    clean = await _replay(TreasuryAdapter, request)
    resp = await _replay(TreasuryAdapter, request, {0: _csv_edit(back)})
    days = {p.ts.date() for p in resp.records if isinstance(p, TreasuryYieldPoint)}
    assert not days & {date(2026, 10, 16), date(2026, 10, 19)}
    assert resp.as_of == clean.as_of


async def test_a_comparative_column_overwritten_with_the_current_one_is_held_with_it() -> None:
    """Synthetic (round 69): the newest 10-K's prior-year balance column overwritten with its current balances. The
    current column, equal to its comparatives, was held and the copies served as the prior year's (AAPL's FY2025
    assets at 404,548M for 359,241M). The comparatives a copied column repeats are held with it."""
    changed: set[tuple[str, str]] = set()

    def back(data: dict[str, Any]) -> None:
        facts = data["facts"]["us-gaap"]
        for concept, body in facts.items():
            rows = [f for f in body["units"].get("USD", []) if f["accn"] == NEWEST_10K and "start" not in f]
            ends = sorted({f["end"] for f in rows})
            if len(ends) < 2:
                continue
            current = next(f["val"] for f in rows if f["end"] == ends[-1])
            for f in rows:
                if f["end"] == ends[-2] and f["val"] != current:
                    f["val"] = current
                    changed.add((concept, f["end"]))

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(back)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert len(changed) >= 20
    served = {
        (f.concept, f.period_end.isoformat())
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.accession == NEWEST_10K and f.period_start is None
    }
    assert not served & changed


def test_cot_figures_zero_in_both_weeks_do_not_make_a_near_copy() -> None:
    """Synthetic (round 69): a thin market whose categories report no spreading sat 0 against 0 in most figures, so two
    genuine weeks read as copies. Figures 0 in both weeks are left out; with the rest apart, neither week is held."""
    zeros = {f"c{k}.{side}": 0.0 for k in range(6) for side in ("long", "short", "spreading")}  # 18 of 24 figures
    week = {"open_interest": 1_000.0, "a.long": 400.0, "a.short": 300.0, "b.long": 200.0, "b.short": 90.0, **zeros}
    later = {"open_interest": 1_090.0, "a.long": 460.0, "a.short": 280.0, "b.long": 240.0, "b.short": 70.0, **zeros}
    week["a.spreading"], later["a.spreading"] = 50.0, 65.0
    assert check_near_copies([week, later], what="week(s)").passed


@pytest.mark.parametrize("text", ["1_000", "\u0661\u0662", "nan", "NaN", "infinity", "-inf", "1e", "--1", "0x10"])
def test_a_provider_number_must_be_a_plain_decimal(text: str) -> None:
    """Synthetic (round 69): Python's float() reads "1_000", Arabic-Indic digits and "nan" or "infinity"; as_float,
    which reads CFTC's and Kraken's numbers, now takes only a plain ASCII decimal and treats the rest as no number."""
    assert as_float(text) is None
    assert as_float(" 12.50 ") == 12.5
    assert as_float("-3e2") == -300.0


# --- review round 70 (P1) ---


def _annual_columns(data: dict[str, Any], accession: str) -> dict[str, dict[str, dict[str, Any]]]:
    """A filing's year-long USD flows by period end and concept (the raw company-facts rows, to edit in place)."""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for concept, body in data["facts"]["us-gaap"].items():
        for f in body["units"].get("USD", []):
            if f["accn"] == accession and "start" in f:
                days = (date.fromisoformat(f["end"]) - date.fromisoformat(f["start"])).days
                if 350 <= days <= 380:
                    out.setdefault(f["end"], {})[concept] = f
    return out


@pytest.mark.parametrize("seed", ["exchanged", "two_back_from_current", "year_back_from_two_back"])
async def test_a_comparative_flow_column_carrying_another_periods_figures_is_held(seed: str) -> None:
    """Synthetic (round 70): in the newest 10-K the year-back and two-years-back annual flow columns exchanged, the
    two-years-back column given the current year's figures, or the year-back column given the two-years-back's. Each
    was served at 43 of 43 filers (AAPL's FY2025 revenue 391,035M for 416,161M): the copy checks compared the current
    column only. A comparative column mostly equal to another column of the filing, or to what earlier filings gave
    for another period, is held (genuine 10-Ks of 45 filers: at most 0.144 of lines equal between two columns)."""
    changed: set[tuple[str, str]] = set()

    def edit(data: dict[str, Any]) -> None:
        columns = _annual_columns(data, NEWEST_10K)
        current, back, two_back = sorted(columns, reverse=True)[:3]
        source = {"exchanged": two_back, "two_back_from_current": current, "year_back_from_two_back": two_back}[seed]
        target = back if seed != "two_back_from_current" else two_back
        pairs = [(target, source)] + ([(two_back, back)] if seed == "exchanged" else [])
        original = {end: {c: f["val"] for c, f in columns[end].items()} for end in columns}
        for into, of in pairs:
            for concept, f in columns[into].items():
                v = original[of].get(concept)
                if v is not None and v != f["val"]:
                    f["val"] = v
                    changed.add((concept, into))

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert len(changed) >= 20
    served = {
        (f.concept, f.period_end.isoformat())
        for f in resp.records
        if isinstance(f, FundamentalFact) and f.accession == NEWEST_10K and f.period_start is not None
    }
    assert not served & changed


def test_a_year_end_comparative_given_the_last_quarters_balances_is_held() -> None:
    """Synthetic (round 70): a 10-Q whose year-end comparative balances are the previous 10-Q's quarter-end balances
    (served at 5 of 5 filers, MSFT's receivables 60,041M for 80,876M). Against what earlier filings gave, the column
    repeats the last quarter-end and not its own year-end: those cells are held; a genuine comparative is not."""
    year_end, q2_end = date(2025, 12, 31), _Q2[1]
    annual = _synthetic_filing("k", date(2026, 2, 10), _balances(year_end, 500e6, 41e6), form="10-K")
    q2 = _synthetic_filing("q2", date(2026, 8, 1), [*_balances(q2_end, 530e6, 43e6), *_balances(year_end, 500e6, 41e6)])
    carried = _balances(year_end, 530e6, 43e6)  # the year-end column holding the last quarter-end's balances
    q3 = _synthetic_filing("q3", date(2026, 11, 1), [*_balances(_Q3[1], 560e6, 45e6), *carried])
    records = [*annual, *q2, *q3]
    held = sec_scale._period_copies(records)
    assert {(records[i].accession, records[i].period_end) for i in held} == {("q3", year_end)}
    genuine = _synthetic_filing(
        "q3", date(2026, 11, 1), [*_balances(_Q3[1], 560e6, 45e6), *_balances(year_end, 500e6, 41e6)]
    )
    assert not sec_scale._period_copies([*annual, *q2, *genuine])


@pytest.mark.parametrize("text", ["\u0663.71", "3_71", "nan", "Infinity"])
async def test_a_fred_value_in_another_spelling_is_a_rejected_row(text: str) -> None:
    """Synthetic (round 70): FRED's newest value written in Arabic-Indic digits was served, fresh, as 3.71; round 69's
    plain-decimal rule covered CFTC's and Kraken's tickers only. FRED, EIA, Twelve Data and Kraken candles now read
    numbers through `provider_number`, so such a value is a malformed value, as "4.5O" is (round 67)."""

    def fred(data: dict[str, Any]) -> None:
        data["observations"][-1]["value"] = text

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(FredAdapter, _plan(FredAdapter, RequestKind.MACRO_SERIES), {1: _json_edit(fred)})
    assert provider_number(" 3.71 ") == 3.71


# --- review round 71 (P1) ---


@pytest.mark.parametrize(("form", "to"), [("8-K", "S-8"), ("8-K", "SCHEDULE 13G/A"), ("8-K", "DEF 14A")])
async def test_a_current_report_or_proxy_relabelled_another_form_is_held(form: str, to: str) -> None:
    """Synthetic: an 8-K of AAPL's filings list given another form with its items kept, or its proxy statement given
    another form with its description kept: each was served under the new form (an 8-K vanished from an 8-K monitor,
    at 121 of 121 lists). Item codes appear on 8-K, 8-K/A, ABS-15G and 8-K12B rows only, and a description naming a
    proxy statement on 14A forms only, on 149,478 rows of 122 filers' lists: held."""
    await _assert_filing_row_held(_relabel_filing(form, to))


async def test_a_proxy_statement_relabelled_another_form_is_held() -> None:
    """Synthetic: AAPL's newest DEF 14A given the form S-8 (its meeting date, which no S-8 carries, cleared): served as
    an S-8. A description naming a proxy statement is on 14A forms only (2,889 rows of 122 filers' lists): held."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index("DEF 14A")
        recent["form"][i], recent["reportDate"][i] = "S-8", ""

    await _assert_filing_row_held(_json_edit(edit))


def _tickers_edit(edit: Callable[[list[dict[str, Any]]], None]) -> Callable[[str], str]:
    def change(body: str) -> str:
        data = json.loads(body)
        if isinstance(data.get("tickers"), list):
            edit(data["tickers"])
        return json.dumps(data)

    return change


@pytest.mark.parametrize(("field", "factor"), [("openInterest", 1.5), ("markPrice", 1.02), ("vol24h", 2.0)])
async def test_a_kraken_ticker_sent_twice_with_other_figures_is_held(field: str, factor: float) -> None:
    """Synthetic: PF_XBTUSD's ticker sent a second time with one figure changed: CCXT kept the second copy and served
    it (open interest x1.5, the mark 2% up). No recorded response lists a contract twice: every figure of a contract
    sent twice is held."""
    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))

    def twice(tickers: list[dict[str, Any]]) -> None:
        genuine = next(t for t in tickers if t.get("symbol") == "PF_XBTUSD")
        doctored = dict(genuine)
        doctored[field] = float(genuine[field]) * factor
        tickers.append(doctored)

    resp = await _replay(
        KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), _tickers_edit(twice))
    )
    assert not [m for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.symbol == "BTC/USD:USD"]
    assert any(w.startswith("index_vs_pair") and "BTC/USD:USD" in w for w in resp.quality.warnings)


async def test_a_kraken_candle_sent_twice_with_other_figures_is_refused() -> None:
    """Synthetic: a copy of the newest candle with its close 3% up sent before the genuine one: CCXT kept the first, the
    doctored close, with only a warning. No recorded candle time is sent twice: copies that differ refuse the
    response, as every other source refuses a conflicting duplicate."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)

    def edit(data: dict[str, Any]) -> None:
        candles = data.get("candles")
        if isinstance(candles, list):
            doctored = dict(candles[-1])
            doctored["close"] = str(round(float(doctored["close"]) * 1.03, 1))
            candles.insert(len(candles) - 1, doctored)

    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    with pytest.raises(DataQualityError, match="repeated_candles"):
        await _replay(KrakenFuturesAdapter, request, {i: _json_edit(edit) for i in range(len(cassette.interactions))})


@pytest.mark.parametrize("field", ["markPrice", "openInterest", "fundingRate", "indexPrice"])
async def test_a_kraken_ticker_missing_a_figure_is_reported(field: str) -> None:
    """Synthetic: PF_XBTUSD's ticker sent without one of its figures: the figure (and, for the mark, the funding rate
    computed from it) disappeared without a word. Every recorded perpetual ticker carries all five: reported."""
    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))

    def drop(tickers: list[dict[str, Any]]) -> None:
        next(t for t in tickers if t.get("symbol") == "PF_XBTUSD").pop(field)

    resp = await _replay(
        KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), _tickers_edit(drop))
    )
    assert any(w.startswith("incomplete_tickers") and "BTC/USD:USD" in w for w in resp.quality.warnings)


async def test_a_kraken_body_reporting_an_error_is_an_outage() -> None:
    """Synthetic: the tickers body says "result": "error" while still listing tickers: CCXT served them. Every recorded
    body says "success": an outage."""
    request = _plan(KrakenFuturesAdapter, RequestKind.CRYPTO_DERIVATIVES)
    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))

    def error(body: str) -> str:
        data = json.loads(body)
        if "tickers" in data:
            data["result"] = "error"
        return json.dumps(data)

    with pytest.raises(ProviderDown, match="result"):
        await _replay(KrakenFuturesAdapter, request, dict.fromkeys(range(len(cassette.interactions)), error))


async def test_a_kraken_candle_volume_written_nan_is_a_rejected_row() -> None:
    """Synthetic: the newest candle's volume "nan": it was served as no volume, without a word. Candle volumes are read
    as plain decimals, as prices are: a rejected row."""
    request = _plan(KrakenFuturesAdapter, RequestKind.BARS)

    def edit(data: dict[str, Any]) -> None:
        candles = data.get("candles")
        if isinstance(candles, list):
            candles[-1]["volume"] = "nan"

    cassette = Cassette.load(CASSETTES / "kraken_futures" / cassette_name(request))
    with pytest.raises(DataQualityError, match="schema"):
        await _replay(KrakenFuturesAdapter, request, {i: _json_edit(edit) for i in range(len(cassette.interactions))})


# --- review round 72 (P1) ---


@pytest.mark.parametrize("how", ["removed", "8-K", "ifrs-full"])
async def test_a_newest_filing_left_with_its_cover_page_alone_turns_the_figures_stale(how: str) -> None:
    """Synthetic: AMZN's, MSFT's and KO's newest 10-Q with its us-gaap facts removed, given the form 8-K or moved to
    another taxonomy, its cover facts kept: the cover facts kept the filing's date as the latest filed, the older
    figures were served fresh with no note (28 of 40 filers). Of 6,480 original 10-Qs and 10-Ks of 123 filers, 2 carry
    no figure and neither is its filer's newest: AMZN's newest 10-K so stripped supersedes the figures, stale a week
    after it, with a note."""

    def edit(data: dict[str, Any]) -> None:
        moved: dict[str, Any] = {}
        for concept, body in data["facts"]["us-gaap"].items():
            for unit, facts in body["units"].items():
                mine = [f for f in facts if f.get("accn") == NEWEST_10K]
                if how == "8-K":
                    for f in mine:
                        f["form"] = "8-K"
                    continue
                body["units"][unit] = [f for f in facts if f.get("accn") != NEWEST_10K]
                if how == "ifrs-full" and mine:
                    moved.setdefault(concept, {"units": {}})["units"][unit] = mine
        if moved:
            data["facts"]["ifrs-full"] = moved

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    assert not [
        f for f in resp.records if isinstance(f, FundamentalFact) and f.accession == NEWEST_10K and f.taxonomy != "dei"
    ]
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.STALE
    assert any("carries its cover page but none of its figures" in n for n in resp.notes)


def test_a_line_relabelled_across_its_history_is_held_in_a_filing_of_that_line_alone() -> None:
    """Synthetic: DIS's net income relabelled EUR across its whole history: its 10-K/A 0001744489-24-000064 carries
    three net income cells alone, so EUR became that filing's reporting currency and the three were served. A filing
    names its own currency only with three or more currency lines (of the 45 filers' filings only that one has
    fewer): the company's currency judges it, and every relabelled cell is held."""
    from rd_data.adapters.sec_scale import unit_class_slips  # noqa: PLC0415 - local to this test

    year = (date(2025, 1, 1), date(2025, 12, 31))
    k = _synthetic_filing(
        "k", date(2026, 2, 10), [*_flows(year, 100.0, 7.0), ("NetIncomeLoss", *year, 50.0)], form="10-K"
    )
    years = [(date(y, 1, 1), date(y, 12, 31)) for y in (2022, 2023, 2024)]
    amendment = _synthetic_filing(
        "ka", date(2026, 3, 1), [("NetIncomeLoss", a, b, 40.0 + n) for n, (a, b) in enumerate(years)], form="10-K/A"
    )
    records = [f.model_copy(update={"unit": "EUR"}) if f.concept == "NetIncomeLoss" else f for f in [*k, *amendment]]
    held = unit_class_slips(records)
    assert {i for i, f in enumerate(records) if f.concept == "NetIncomeLoss"} <= held
    assert not unit_class_slips([*k, *amendment])


@pytest.mark.parametrize("row", [1, 11])
async def test_a_treasury_row_a_field_long_or_short_anywhere_is_refused(row: int) -> None:
    """Synthetic: an empty cell inserted after the date of the 2026 file's 11th row (16 fields) served its tenors on
    their neighbours (2Y 4.46 for 4.74, 20Y 5.09 for 5.47), fresh with no warning: only the last row was checked for
    its field count. Every one of the file's 201 rows has the header's 15 fields: a row one field long or short
    anywhere is a rejected row, and the response is refused."""

    def longer(rows: list[list[str]]) -> None:
        rows[row].insert(1, "")

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(TreasuryAdapter, _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE), {0: _csv_edit(longer)})

    def shorter(rows: list[list[str]]) -> None:
        del rows[row][5]

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(TreasuryAdapter, _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE), {0: _csv_edit(shorter)})


@pytest.mark.parametrize(
    ("rows", "at", "fill", "cells"),
    [((11,), 1, "blank", 1), ((11,), 9, "blank", 1), ((1,), 1, "blank", 1), ((-1,), 1, "blank", 1)]
    + [((r,), at, "repeat", 1) for r in (1, 50, -1) for at in (1, 7)]
    + [((r,), 0, "left", 1) for r in (1, 50, -1)]
    + [((1, 2), at, fill, 1) for at in (1, 5) for fill in ("blank", "repeat")]
    + [((1, 2), 12, "blank", 1)]  # repeated at the 30Y, one tenor takes its neighbour's value: the close-tenor limit
    + [((1, 2, 3), 1, "repeat", 1), ((-1, -2), 1, "repeat", 1), ((1, 2), 0, "left", 1)]
    + [((1,), at, fill, 2) for at in (1, 7) for fill in ("blank", "repeat")]
    + [(tuple(range(1, 41)), 1, "repeat", 1), (tuple(range(60, 100)), 7, "repeat", 2)]
    + [
        ((r,), at, fill, c)
        for r in (1, 50)
        for at in (1, 7)
        for fill in ("midpoint", "day_before", "nudged")
        for c in (1, 2)
    ]
    + [((1, 2), 1, "midpoint", 1), ((1, 2, 3), 7, "day_before", 1), ((-1,), 1, "nudged", 1)]
    + [((r,), at, "left_extrapolated", 1) for r in (1, 50) for at in (0, 5)],
)
async def test_a_treasury_row_with_its_cells_moved_along_is_held(
    rows: tuple[int, ...], at: int, fill: str, cells: int
) -> None:
    """Synthetic: an empty cell inserted in a row and its last field dropped keeps the field count, and 11 to 13 of
    the day's tenors were served on their neighbours' values, up to 0.39 off, fresh. A tenor starts or stops for good,
    so its blanks run from a file's end: a blank that a day within reach carries on each side (near the file's newest
    or oldest end, on one side) is a cell left out, and the whole day is held. None of the 201 days of the 2026 file
    has a blank tenor. Round 74: with a cell repeated instead of left empty (or the first tenor dropped and the last
    repeated) there is no blank, and the newest day served 13 of 14 tenors wrong (the 20Y as 5.12 for 5.47), fresh;
    the day's yields then sit on their neighbours' of a day around it, and it is held too. Round 75: the two or three
    newest days moved alike vouched for each other (blank at the 4M: 9 of 13 wrong, fresh), and a move of two cells
    was not judged; each day is now judged against the days within five either way, and a day beside a held one with
    the same filler is held too, so a run of 40 days moved alike is held from the clean day at its end. Round 76: with
    any other filler (the midpoint of the neighbours, the day before's value, a nudged cell, an extrapolated end) the
    newest day served 13 of 14 tenors wrong, fresh; such a row is judged against the days within three either way."""
    moved_days: list[datetime] = []

    def moved(table: list[list[str]]) -> None:
        for row in rows:
            cells_ = table[row]
            moved_days.append(datetime.strptime(cells_[0], "%m/%d/%Y").replace(tzinfo=UTC))
            if fill == "left":
                table[row] = [cells_[0], *cells_[1 + cells :], *[cells_[-1]] * cells]
            elif fill == "left_extrapolated":  # moved left from ``at``, the end carried on by the last step
                step = float(cells_[-1]) - float(cells_[-2])
                table[row] = [
                    *cells_[: at + 1],
                    *cells_[at + 1 + cells :],
                    *[f"{float(cells_[-1]) + step:.2f}"] * cells,
                ]
            elif fill in ("midpoint", "day_before", "nudged"):  # round 76: a filler neither blank nor repeated
                if fill == "midpoint":
                    filler = f"{(float(cells_[at]) + float(cells_[at + 1])) / 2:.2f}"
                elif fill == "nudged":
                    filler = f"{float(cells_[at]) + 0.01:.2f}"
                else:
                    older = table[row + 1] if row + 1 < len(table) and row != -1 else table[row - 1]
                    filler = older[at + 1]
                table[row] = [*cells_[: at + 1], *[filler] * cells, *cells_[at + 1 : -cells]]
            elif fill == "blank":
                table[row] = [*cells_[:at], *[""] * cells, *cells_[at:-cells]]
            else:  # the cell before ``at`` repeated
                table[row] = [*cells_[: at + 1], *[cells_[at]] * cells, *cells_[at + 1 : -cells]]

    try:
        resp = await _replay(TreasuryAdapter, _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE), {0: _csv_edit(moved)})
    except Stale:
        assert len(moved_days) > 1  # the newest days held: the curve left is too old to serve at all
        return
    assert len(moved_days) == len(rows)
    assert not [p for p in resp.records if isinstance(p, TreasuryYieldPoint) and p.ts in moved_days]
    assert resp.quality is not None
    assert any(c.name == "gapped_rows" and not c.passed for c in resp.quality.checks)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("units", "MMBBL"),
        ("units", "BBL"),
        ("units", None),
        ("series-description", "U.S. Ending Stocks (Million Barrels)"),
    ],
)
async def test_an_eia_row_in_another_unit_than_its_series_is_rejected(field: str, value: str | None) -> None:
    """Synthetic (schema-derived cassette): every row's unit changed to MMBBL or BBL, or removed, was served fresh as
    "400000.0 MMBBL" or with no unit beside a description still reading "(Thousand Barrels)". A catalogued series
    carries one unit code, and a row's code must be its series' own and name the unit its description ends with: a row
    that does not is rejected, and the response refused."""

    def relabel(data: dict[str, Any]) -> None:
        for row in data["response"]["data"]:
            if value is None:
                row.pop(field, None)
            else:
                row[field] = value

    with pytest.raises(DataQualityError, match="schema"):
        await _replay(
            EiaAdapter, _plan(EiaAdapter, RequestKind.MACRO_SERIES, series="WCESTUS1"), {0: _json_edit(relabel)}
        )


@pytest.mark.parametrize(("report_type", "category"), [("legacy", "noncomm")])
async def test_a_cot_week_swapped_in_its_all_years_columns_alone_is_held(report_type: str, category: str) -> None:
    """Synthetic: the newest week's long and short exchanged with their shares and printed changes (the exchanged week
    still closes every all-years relation) was served fresh at 6 of 6 cassettes. Legacy and disaggregated reports
    restate each position in its old and other crop years (2,880 of 2,880 position pairs on the 360 recorded rows add
    up exactly): a week whose all-years figures no longer equal its crop years' added is held, and the response is
    dated by the week before."""
    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)

    def swapped(body: str) -> str:
        rows = json.loads(body)
        row = rows[0]  # newest first
        assert any(k.startswith(category) for k in row)
        for long in [k for k in row if k.endswith("_long_all")]:
            short = long.replace("_long_all", "_short_all")
            if short in row:  # every category, with its share and printed change: coherent in all-years terms
                row[long], row[short] = row[short], row[long]
        return json.dumps(rows)

    clean = await _replay(CftcAdapter, request)
    resp = await _replay(CftcAdapter, request, {0: swapped})
    assert resp.as_of is not None
    assert clean.as_of is not None
    assert resp.as_of < clean.as_of
    assert resp.quality is not None
    assert any(c.name == "crop_years" and not c.passed for c in resp.quality.checks)


async def test_a_newest_current_column_relabelled_into_another_currency_is_held() -> None:
    """Synthetic: every USD fact of MSFT's newest 10-Q at its current period relabelled EUR, values kept, its
    comparatives left in USD, was served fresh (revenue 92,279M EUR, EPS 4.92 EUR a share) and the 23 USD comparatives
    held: the column's most common unit was taken as the filing's currency. A filing changing its reporting currency
    restates its comparatives in the new one; of 6,534 filings of 123 filers none has a current column in another
    currency than most of its comparatives. AMZN's newest 10-Q so relabelled serves none of its euro facts."""

    def relabel(data: dict[str, Any]) -> None:
        usd = [f for body in data["facts"]["us-gaap"].values() for f in body["units"].get("USD", [])]
        end = max(f["end"] for f in usd if f.get("accn") == NEWEST_10Q)  # its current period end
        count = 0
        for body in data["facts"]["us-gaap"].values():
            units = body["units"]
            for unit in [u for u in units if u in ("USD", "USD/shares")]:
                moved = [f for f in units[unit] if f.get("accn") == NEWEST_10Q and f["end"] == end]
                if moved:
                    count += len(moved)
                    units[unit] = [f for f in units[unit] if f not in moved]
                    units.setdefault(unit.replace("USD", "EUR"), []).extend(moved)
        assert count > 100

    try:
        resp = await _replay(
            SecEdgarAdapter,
            _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
            {0: _json_edit(relabel)},
            now=datetime(2026, 8, 12, 12, tzinfo=UTC),
        )
    except DataQualityError:
        return  # refused outright: nothing served
    assert not [f for f in resp.records if isinstance(f, FundamentalFact) and f.unit.startswith("EUR")]


def test_a_quarters_income_that_its_year_to_date_adds_up_to_is_confirmed() -> None:
    """Synthetic: JNJ's genuine Q3 2026 net income of 210M (a charge quarter, far below its history) was held with its
    statement when both EPS were seeded x10, and the 0.90 EPS served for 0.09. A quarter's income that equals its
    filing's nine months less the earlier half year, within rounding, adds up with two figures reported apart: it is
    not blamed for an EPS ratio off its level. The same quarter keyed a decimal off does not add up."""
    from rd_data.adapters.sec_scale import _period_confirmed  # noqa: PLC0415 - local to this test

    half = _synthetic_filing(
        "q2", date(2026, 7, 25), [("NetIncomeLoss", date(2026, 1, 1), date(2026, 6, 30), 10_769e6)]
    )
    rows = [("NetIncomeLoss", date(2026, 1, 1), date(2026, 9, 30), 10_979e6)]
    genuine = _synthetic_filing("q3", date(2026, 10, 24), [*rows, ("NetIncomeLoss", *_Q3, 210e6)])
    slipped = _synthetic_filing("q3", date(2026, 10, 24), [*rows, ("NetIncomeLoss", *_Q3, 21e6)])
    quarter = len(half) + 1  # the quarter's row, after the nine months
    assert quarter in _period_confirmed([*half, *genuine])
    assert quarter not in _period_confirmed([*half, *slipped])


@pytest.mark.parametrize("futures_only", [None, False])  # the futures-only report, then the combined one
def test_a_disaggregated_position_off_its_numbered_crop_years_disagrees(futures_only: bool | None) -> None:
    """Synthetic (round 74): the disaggregated report names producer/merchant, other reportable, managed-money
    spreading and total reportable short positions without ``_all`` and their crop years ``_1`` and ``_2``; a
    coherent long/short swap of the newest week with only the regular names' crop years rewritten was served fresh
    (producer/merchant long 307,828 for 660,971), as only ``_all`` names were read. Every recorded row agrees, with the
    numbered names read too; a producer/merchant long moved off its crop years does not."""
    from rd_data.adapters.cftc import crop_years_agree  # noqa: PLC0415 - local to this test

    request = _plan(CftcAdapter, RequestKind.COT, report_type="disaggregated", futures_only=futures_only)
    assert request.params.get("futures_only") == futures_only
    rows = json.loads(Cassette.load(CASSETTES / CftcAdapter.name / cassette_name(request)).interactions[0].body)
    assert all(crop_years_agree(row, "disaggregated") for row in rows)
    newest = dict(rows[0])
    assert newest["prod_merc_positions_long"] != newest["prod_merc_positions_short"]
    newest["prod_merc_positions_long"] = newest["prod_merc_positions_short"]
    assert not crop_years_agree(newest, "disaggregated")


@pytest.mark.parametrize("report_type", ["legacy", "disaggregated"])
@pytest.mark.parametrize("how", ["omit", "null"])
def test_a_cot_position_without_its_crop_year_cells_disagrees(report_type: str, how: str) -> None:
    """Synthetic (round 75): the newest week's long and short exchanged coherently with its crop-year cells removed or
    nulled was served fresh at 4 of 4 legacy and disaggregated cassettes (noncommercial long 365,799 for 224,804), as
    a position with no crop-year cells was skipped. Each report type's crop-year columns are listed (`CROP_YEARS`), as
    every recorded row carries them (3,120 of 3,120 pairs add up, the legacy noncommercial spreading named
    ``noncomm_postions_spread_all`` included): one left out or empty disagrees."""
    from rd_data.adapters.cftc import CROP_YEARS, crop_years_agree  # noqa: PLC0415 - local to this test

    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)
    assert "futures_only" not in request.params
    rows = json.loads(Cassette.load(CASSETTES / CftcAdapter.name / cassette_name(request)).interactions[0].body)
    assert all(crop_years_agree(row, report_type) for row in rows)
    for total, old, other in CROP_YEARS[report_type]:
        assert total in rows[0], total
        for cell in (old, other):
            newest = dict(rows[0])
            if how == "omit":
                del newest[cell]
            else:
                newest[cell] = None
            assert not crop_years_agree(newest, report_type), cell


@pytest.mark.parametrize("unit", ["USD/share", "USD/shares_unit", "EPS"])
async def test_eps_copied_under_another_unit_spelling_is_held(unit: str) -> None:
    """Synthetic (round 76): the newest filing's diluted and basic EPS x10 copied beside the genuine figures under the
    unit `USD/share` was served fresh at 5 of 5 filers (COST's 56.6 for 5.66). EPS is filed in a currency per share or
    `pure` (241 and 20 of the 123 genuine files' EPS units): any other unit is held. AMZN's newest 10-K so seeded."""
    eps = ("EarningsPerShareDiluted", "EarningsPerShareBasic")

    def edit(data: dict[str, Any]) -> None:
        for name in eps:
            units = data["facts"]["us-gaap"][name]["units"]
            units[unit] = [dict(f, val=f["val"] * 10) for f in units["USD/shares"] if f["accn"] == NEWEST_10K]

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    facts = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept in eps]
    assert not [f for f in facts if f.unit == unit]
    assert [f for f in facts if f.unit == "USD/shares" and f.accession == NEWEST_10K]  # the genuine figures served


@pytest.mark.parametrize("report_type", ["disaggregated", "tff"])
@pytest.mark.parametrize("how", ["other_spelling", "both_spellings", "no_printed_change"])
async def test_a_cot_position_under_another_spelling_is_judged(report_type: cftc.ReportType, how: str) -> None:
    """Synthetic (round 76): the newest week's longs of two categories exchanged, and their shorts, written under the
    other spelling `FIELDS` accepts (``prod_merc_positions_long_all`` for ``prod_merc_positions_long``) was served at
    4 of 4 disaggregated and TFF cassettes (producer/merchant long 172,680 for 660,971), as the share, printed-change
    and crop-year columns were looked up from the spelling read and none was found. Every one of the 4,080 positions
    of the recorded rows is spelled the first way, once, with its share and its printed change: the companion columns
    are now found from either spelling, a position with no share or printed change is refused, and so is one under
    two names."""
    first, second = (
        ("producer_merchant", "other_reportables")
        if report_type == "disaggregated"
        else (
            "asset_manager",
            "leveraged_funds",
        )
    )
    long_f = FIELDS[report_type][first][0][0]
    request = _plan(CftcAdapter, RequestKind.COT, report_type=report_type, futures_only=None)

    def edit(rows: list[dict[str, Any]]) -> None:
        newest = max(range(len(rows)), key=lambda k: rows[k]["report_date_as_yyyy_mm_dd"])
        row = rows[newest]
        if how == "other_spelling":  # the two categories' longs exchanged, and their shorts, under the other names
            (long_a, short_a, _), (long_b, short_b, _) = FIELDS[report_type][first], FIELDS[report_type][second]
            for names_a, names_b in ((long_a, long_b), (short_a, short_b)):
                value_a, value_b = row.pop(names_a[0]), row.pop(names_b[0])
                row[names_a[-1]], row[names_b[-1]] = value_b, value_a
        elif how == "both_spellings":
            row[long_f + "_all"] = row[long_f]
        else:
            del row["change_in_" + long_f.replace("_positions_", "_")]

    with contextlib.suppress(DataQualityError, Stale):
        resp = await _replay(CftcAdapter, request, {0: _json_edit(edit)})
        raise AssertionError(f"served: {resp.freshness}")


@pytest.mark.parametrize("unit", ["Shares", "share", "pure"])
@pytest.mark.parametrize(
    "concept", ["WeightedAverageNumberOfDilutedSharesOutstanding", "EntityCommonStockSharesOutstanding"]
)
async def test_a_share_count_under_another_unit_is_held(concept: str, unit: str) -> None:
    """Synthetic (round 77): the newest filing's weighted diluted share count or cover count x10 copied beside the
    genuine fact under the unit `Shares`, `share` or `pure` was served fresh at 4 of 4 filers (COST's 4,441,760,000
    for 444,176,000). All 65,560 genuine share-count facts of the 123 files are in `shares`: any other unit is held.
    AMZN's newest 10-K so seeded."""

    def edit(data: dict[str, Any]) -> None:
        for concepts in data["facts"].values():
            if concept in concepts:
                units = concepts[concept]["units"]
                units[unit] = [dict(f, val=f["val"] * 10) for f in units["shares"] if f["accn"] == NEWEST_10K]

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    counts = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept]
    assert not [f for f in counts if f.unit == unit]
    assert [f for f in counts if f.unit == "shares" and f.accession == NEWEST_10K]  # the genuine count served


@pytest.mark.parametrize(
    "concept",
    [
        "EntityPublicFloat",
        "CommonStockSharesIssued",
        "CommonStockSharesAuthorized",
        "CommonStockParOrStatedValuePerShare",
    ],
)
async def test_a_cover_or_footnote_share_line_flipped_negative_is_held(concept: str) -> None:
    """Synthetic (round 78): the public float, shares issued or authorized, or par value sign-reversed in the newest
    filing was served fresh at 8 of 8 filers (AAPL's public float as -3.6 trillion). None of these lines is negative in
    the 10-K and 10-Q facts of 123 filers (public float 1,885; shares authorized 10,500; par value 10,063) but 2 of
    10,529 shares issued, one filer's own sign error; they are never-negative lines now. AMZN's newest 10-K so
    seeded."""

    def negate(data: dict[str, Any]) -> None:
        for concepts in data["facts"].values():
            for unit in concepts.get(concept, {}).get("units", {}).values():
                for f in unit:
                    if f["accn"] == NEWEST_10K and f["val"] > 0:
                        f["val"] = -f["val"]

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS), {0: _json_edit(negate)})
    served = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept]
    assert served  # its earlier filings are served
    assert all(f.value >= 0 for f in served)


@pytest.mark.parametrize(
    "concept", ["EquityMethodInvestments", "DebtInstrumentCarryingAmount", "FinanceLeaseLiability"]
)
async def test_a_footnote_line_never_negative_in_genuine_filings_flipped_is_held(concept: str) -> None:
    """Synthetic (round 79): a footnote line that no genuine filing reports negative, sign-reversed in the newest
    filing, was served fresh for 93 of 94 such lines at 9 filers (AAPL's net finite-lived intangibles as -11.93B).
    Lines reported by at least 30 of 123 filers in 300 10-K and 10-Q facts, none negative, are learned as never
    negative (sec_line_traits: 209 lines); learned on 45 filers alone, they and the period-type lines hold 18 of the
    26,912 facts of the 78 other filers' newest filings. AMZN's newest 10-Q so seeded."""

    def negate(data: dict[str, Any]) -> None:
        for unit in data["facts"]["us-gaap"][concept]["units"].values():
            for f in unit:
                if f["accn"] == NEWEST_10Q and f["val"] > 0:
                    f["val"] = -f["val"]

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS), {0: _json_edit(negate)})
    served = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept]
    assert served  # its earlier filings are served
    assert all(f.value >= 0 for f in served)


@pytest.mark.parametrize(
    ("concept", "instant"),
    [
        ("AccountsPayableCurrent", True),
        ("DebtInstrumentCarryingAmount", True),
        ("Depreciation", False),
        ("IncomeTaxesPaidNet", False),
    ],
)
async def test_a_line_given_the_other_period_type_is_held(concept: str, instant: bool) -> None:
    """Synthetic (round 79): a line other than the headlines keyed x10 in the newest filing and given the other period
    type (a balance a start, a flow none) was served fresh at 6 filers (AAPL's accounts payable 822.5B for 82.25B as
    a quarter's flow, MSFT's R&D 90.5B for 9.05B as an instant): every check pairs a fact with others of its own
    type. Lines only ever instants (212) or only ever durations (202) across 30 or more of 123 filers' 10-K and
    10-Q facts are learned (sec_line_traits), and one given the other type is held. AMZN's newest 10-Q so seeded."""
    seeded: set[float] = set()

    def edit(data: dict[str, Any]) -> None:
        # one cell, the current one (the shortest period at the newest end), so no two cells share a key
        cells = [f for u in data["facts"]["us-gaap"][concept]["units"].values() for f in u if f["accn"] == NEWEST_10Q]
        end = max(f["end"] for f in cells)
        f = max((f for f in cells if f["end"] == end), key=lambda f: f.get("start", f["end"]))
        f["val"] *= 10
        seeded.add(f["val"])
        if instant:
            f["start"] = (date.fromisoformat(f["end"]) - timedelta(days=90)).isoformat()
        else:
            f.pop("start")

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS), {0: _json_edit(edit)})
    served = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept]
    assert seeded
    assert served  # its earlier filings are served
    assert not [f for f in served if f.value in seeded]


@pytest.mark.parametrize(
    ("concept", "factor"),
    [
        ("EffectiveIncomeTaxRateContinuingOperations", 100),
        ("EffectiveIncomeTaxRateContinuingOperations", 10),
        ("EffectiveIncomeTaxRateContinuingOperations", -10),
        ("EffectiveIncomeTaxRateReconciliationAtFederalStatutoryIncomeTaxRate", 100),
        ("EffectiveIncomeTaxRateReconciliationAtFederalStatutoryIncomeTaxRate", 0.1),
        ("EffectiveIncomeTaxRateReconciliationAtFederalStatutoryIncomeTaxRate", 0.01),
    ],
)
async def test_a_tax_rate_keyed_a_power_of_ten_off_is_held(concept: str, factor: float) -> None:
    """Synthetic (rounds 80 and 81): the newest filing's effective tax rate x10, x100 or x(-10), or its statutory rate
    x100, /10 or /100, was served fresh (AAPL's 0.17 as 17.0 or -1.7; the statutory 0.21 as 21.0 or 0.021 at 42 of 42
    filers). A rate 10^0.75 or more off its filing's own amounts for the period, whatever its sign, is held: the
    effective rate against income tax over pre-tax income (9 of 8,571 genuine pairs of 123 filers lie that far, 2 of
    them a filer's own x100 slips), the statutory rate against the tax at that rate over pre-tax income (3 of 1,187).
    AMZN's newest 10-K so seeded (its 2025 rate 0.196, statutory 0.21)."""
    seeded: set[float] = set()

    def edit(data: dict[str, Any]) -> None:
        for f in data["facts"]["us-gaap"][concept]["units"]["pure"]:
            if f["accn"] == NEWEST_10K and f["end"] == "2025-12-31":
                f["val"] = round(f["val"] * factor, 6)
                seeded.add(f["val"])

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS), {0: _json_edit(edit)})
    served = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept]
    assert seeded
    assert served  # the genuine earlier years are served
    assert not [f for f in served if f.value in seeded]


# --- review round 82 (P1) ---


@pytest.mark.parametrize(("form", "to"), [("S-8", "6-K"), ("S-3ASR", "S-8"), ("S-8", "20-F")])
async def test_a_filing_relabelled_against_the_form_its_description_names_is_held(form: str, to: str) -> None:
    """Synthetic (round 82): a filing given another form with its description and document kept was served under the
    new form (BA's 11-K as S-8, Tuya's 20-F as 6-K; every one of 814 such seeds at 122 lists). On the 149,478 rows
    of 122 filers' lists a description or document naming one of these forms sits only under that form's family: an
    AAPL S-8 or S-3ASR so relabelled, its core type "XBRL" as an XBRL filing's is (so the core type names no form),
    is held."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index(form)
        recent["form"][i], recent["core_type"][i] = to, "XBRL"

    await _assert_filing_row_held(_json_edit(edit))


@pytest.mark.parametrize(
    ("form", "days", "held"), [("DEF 14A", 30, True), ("4", 90, True), ("424B2", 30, True), ("4", 4, False)]
)
async def test_another_forms_acceptance_weeks_after_its_date_is_held(form: str, days: int, held: bool) -> None:
    """Synthetic (round 82): a DEF 14A, Form 4 or 424B2 of AAPL's list accepted 30 or 90 days after its filing date
    was served (Form 4 at 109 of 122 lists). A form a filer makes is accepted at most 5 days after its filing date on
    the 149,478 rows of 122 filers' lists (only SEC and exchange forms, and ARS, run later): held past 7 days; a Form
    4 accepted 4 days later, as genuine ones are, is served."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        last = max(date.fromisoformat(d) for d in recent["filingDate"])
        i = next(
            k
            for k, f in enumerate(recent["form"])
            if f == form
            and date.fromisoformat(recent["filingDate"][k]) + timedelta(days=days) < last
            and (date.fromisoformat(recent["filingDate"][k]) + timedelta(days=days)).year
            == date.fromisoformat(recent["filingDate"][k]).year
        )
        recent["acceptanceDateTime"][i] = (
            f"{date.fromisoformat(recent['filingDate'][i]) + timedelta(days=days)}T15:00:00.000Z"
        )

    if held:
        await _assert_filing_row_held(_json_edit(edit))
    else:
        resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.FILINGS), {0: _json_edit(edit)})
        assert not resp.quarantined


@pytest.mark.parametrize(
    ("concept", "unit", "days", "genuine_served"),
    [
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "USD", 30, True),
        ("NetIncomeLoss", "USD", 1, True),
        ("EarningsPerShareDiluted", "USD/shares", 30, True),
        ("NetCashProvidedByUsedInOperatingActivities", "USD", 120, False),
    ],
)
async def test_a_headline_copied_x10_beside_itself_under_a_shorter_period_is_held(
    concept: str, unit: str, days: int, genuine_served: bool
) -> None:
    """Synthetic (round 82): the newest filing's headline cell copied x10 beside the genuine one under a shorter period
    ending on the same day was served fresh (AMZN's quarter revenue as 2,019B for 30 days; 30 of 31 such copies at 8
    filers). A current cell with no comparative of its length that is twice a longer cell of its line (one with a
    comparative) is held: 2 of 21,758 genuine such pairs of 123 filers are, none in a newest filing. AMZN's newest
    10-Q so seeded; the genuine cells are served, save operating cash flow's, which the statement's own checks hold
    with the copy on this filing (as they did before round 82)."""
    seeded: dict[str, float] = {}

    def edit(data: dict[str, Any]) -> None:
        facts = data["facts"]["us-gaap"][concept]["units"][unit]
        cells = [f for f in facts if f["accn"] == NEWEST_10Q and "start" in f]
        end = max(f["end"] for f in cells)
        genuine = max((f for f in cells if f["end"] == end), key=lambda f: f["start"])
        copy = {k: v for k, v in genuine.items() if k != "frame"}
        copy["val"] = genuine["val"] * 10
        copy["start"] = (date.fromisoformat(end) - timedelta(days=days)).isoformat()
        facts.append(copy)
        seeded["copy"], seeded["genuine"] = copy["val"], genuine["val"]

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS), {0: _json_edit(edit)})
    served = [f for f in resp.records if isinstance(f, FundamentalFact) and f.concept == concept]
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH
    assert not [f for f in served if f.value == seeded["copy"]]
    assert bool([f for f in served if f.value == seeded["genuine"] and f.accession == NEWEST_10Q]) is genuine_served


@pytest.mark.parametrize("factor", [1.3, 0.7])
async def test_a_single_contract_pairs_mark_and_index_moved_together_off_its_book_is_held(factor: float) -> None:
    """Synthetic (round 82): PF_RENDERUSD's mark, index and absolute funding moved x1.3 or x0.7 together, its trades
    and book genuine: served (its pair has no other contract, and x1.3 is inside the x1.5 mark-to-median allowance).
    With a two-sided book no recorded mark sits more than x1.022 outside its ticker's bid, ask and last trade: past
    x1.1 the mark, index and funding are held."""
    resp = await _derivatives(
        lambda t: _scale(t, factor, "markPrice", "indexPrice", "fundingRate"), "PF_RENDERUSD", _RENDER
    )
    shown = {m.metric for m in resp.records if isinstance(m, CryptoDerivativeMetric) and m.symbol == "RENDER/USD:USD"}
    assert not shown & {"mark_price", "index_price", "funding_rate"}
    assert any(w.startswith("mark_vs_index") and "RENDER/USD:USD" in w for w in resp.quality.warnings)


async def test_a_filing_relabelled_away_from_a_queried_form_is_reported_held_under_it() -> None:
    """Synthetic (round 82): BA's 11-K relabelled S-8 left a forms=11-K query empty, its checks passed. A held row whose
    description or document names a queried form is kept in that query, held: an AAPL S-8 relabelled 6-K (core type
    "XBRL") is reported held under forms=S-8, and the other S-8s are served."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        i = recent["form"].index("S-8")
        recent["form"][i], recent["core_type"][i] = "6-K", "XBRL"

    request = _plan(SecEdgarAdapter, RequestKind.FILINGS)
    resp = await _replay(SecEdgarAdapter, request, {0: _json_edit(edit)}, params={"forms": "S-8"})
    assert [f.form for f in resp.quarantined if isinstance(f, Filing)] == ["6-K"]
    assert resp.records
    assert {f.form for f in resp.records if isinstance(f, Filing)} == {"S-8"}
    assert any(c.name == "filing_rows" and not c.passed for c in resp.quality.checks)


# --- review round 83 (P1) ---


@pytest.mark.parametrize(
    ("concept", "unit", "days"),
    [
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "USD", 1),
        ("RevenueFromContractWithCustomerExcludingAssessedTax", "USD", 30),
        ("NetIncomeLoss", "USD", 1),
        ("EarningsPerShareDiluted", "USD/shares", 30),
        ("NetCashProvidedByUsedInOperatingActivities", "USD", 45),
    ],
)
async def test_a_headline_copied_x10_under_the_first_days_of_its_period_is_held(
    concept: str, unit: str, days: int
) -> None:
    """Synthetic (round 83): the newest filing's headline cell copied x10 beside the genuine one under the first day or
    month of its period was served fresh at 10 of 10 filers (AMZN's quarter revenue as 2,019B for July), as round 82
    judged only copies ending on the current end. A cell inside a longer current cell of its line (one with a
    comparative), with no comparative of its length and twice that cell or more, is held: 4 of 208 genuine such
    pairs of 123 filers are, at 2 filers, none in a newest filing. AMZN's newest 10-Q so seeded."""
    seeded: dict[str, float] = {}

    def edit(data: dict[str, Any]) -> None:
        facts = data["facts"]["us-gaap"][concept]["units"][unit]
        cells = [f for f in facts if f["accn"] == NEWEST_10Q and "start" in f]
        end = max(f["end"] for f in cells)
        genuine = max((f for f in cells if f["end"] == end), key=lambda f: f["start"])
        copy = {k: v for k, v in genuine.items() if k != "frame"}
        copy["val"] = genuine["val"] * 10
        copy["end"] = (date.fromisoformat(genuine["start"]) + timedelta(days=days)).isoformat()
        facts.append(copy)
        seeded["copy"] = copy["val"]

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS), {0: _json_edit(edit)})
    assert resp.freshness is not None
    assert resp.freshness.status is Freshness.FRESH
    assert not [f for f in resp.records if isinstance(f, FundamentalFact) and f.value == seeded["copy"]]


async def test_two_filings_given_each_others_dated_documents_are_held() -> None:
    """Synthetic (round 83): the two newest 8-Ks exchanging primary documents were served with URLs to documents of
    the other filing at 136 of 136 lists. Two rows each carrying a document dated on the other's filing or report date,
    more than 3 days from its own, are held: of 338 such off-date rows of 137 genuine lists no two so cross. AAPL's
    8-Ks of 2026-07-30 and 2026-04-30 so exchanged."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        docs = recent["primaryDocument"]
        i, j = docs.index("aapl-20260730.htm"), docs.index("aapl-20260430.htm")
        docs[i], docs[j] = docs[j], docs[i]

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.FILINGS), {0: _json_edit(edit)})
    held = {f.primary_document for f in resp.quarantined if isinstance(f, Filing)}
    assert held == {"aapl-20260730.htm", "aapl-20260430.htm"}
    assert resp.records


async def test_a_contract_with_no_trade_yet_is_served_beside_others() -> None:
    """Round 83: PF_GBPUSD and PF_CHFUSD carry no lastTime (no trade yet), and each was rejected as a malformed row,
    which refused every other ticker asked for with it (BTC's figures lost). Their mark, index and funding are those of
    the response and are served, stamped with its serverTime."""
    resp = await _derivatives(lambda t: None, "PF_XBTUSD", "BTC/USD:USD,GBP/USD:USD")
    shown = {(m.symbol, m.metric) for m in resp.records if isinstance(m, CryptoDerivativeMetric)}
    assert {("BTC/USD:USD", "mark_price"), ("GBP/USD:USD", "mark_price"), ("GBP/USD:USD", "index_price")} <= shown


async def test_operating_cash_flow_x10_is_held_where_fx_is_tagged_with_the_disposal_group_in_another_order() -> None:
    """Synthetic (round 83): CSCO tags the effect of exchange rates on cash as
    EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsDisposalGroupIncluding-
    DiscontinuedOperations, which the cash-flow identity did not read: its operating cash flow x10, with its
    comparatives removed, was served though its statement closes with the tag (held since, on CSCO's own facts). The
    identity now reads the tag; AMZN's facts with their exchange-rate effect retagged so still hold the newest 10-K's
    operating cash flow x10 (other checks hold it there too)."""
    csco = (
        "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsDisposalGroupIncluding"
        "DiscontinuedOperations"
    )

    assert any(csco in concepts for concepts, coef, _ in sec_scale.SIGNED_IDENTITIES[0] if coef == -1.0)

    def edit(data: dict[str, Any]) -> None:
        gaap = data["facts"]["us-gaap"]
        gaap[csco] = gaap.pop("EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents")
        for f in gaap["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"]:
            if f["accn"] == NEWEST_10K:
                f["val"] = f["val"] * 10

    resp = await _replay(
        SecEdgarAdapter,
        _plan(SecEdgarAdapter, RequestKind.COMPANY_FACTS),
        {0: _json_edit(edit)},
        now=datetime(2026, 2, 20, 12, tzinfo=UTC),
    )
    served = [
        f
        for f in resp.records
        if isinstance(f, FundamentalFact)
        and f.concept == "NetCashProvidedByUsedInOperatingActivities"
        and f.accession == NEWEST_10K
    ]
    assert not served


# --- review round 84 (P1) ---


async def test_a_traded_tickers_missing_time_is_not_stamped_fresh() -> None:
    """Synthetic (round 84): PF_RENDERUSD's ticker, a week old, with its lastTime removed was stamped with the
    response's serverTime and served fresh (round 83 stamps a contract with no trade yet so). All 10 recorded tickers
    without lastTime have no last trade and no 24h volume; one that has traded keeps its own time, and without one
    its row is rejected, refusing the response (typed), as before round 83."""

    def seed(t: dict[str, Any]) -> None:
        t.pop("lastTime")

    with pytest.raises(DataQualityError):
        await _derivatives(seed, "PF_RENDERUSD", _RENDER)


_TREASURY_COLUMNS = ("1 Mo", "3 Mo", "6 Mo", "1 Yr", "2 Yr", "5 Yr", "7 Yr", "20 Yr", "30 Yr")


@pytest.mark.parametrize("factor", [2.0, 0.1])
@pytest.mark.parametrize("column", _TREASURY_COLUMNS)
async def test_one_bad_print_on_the_newest_treasury_day_holds_only_itself(column: str, factor: float) -> None:
    """Synthetic (round 84): one tenor of the newest day x2 or x0.1 made the days beside it read as moved rows against
    it (their runs sat nearer its tenors' neighbours than its own, that one cell far off): the 6M, 1Y, 2Y, 5Y and 30Y
    refused the file as stale (the 2Y as 9.58 for 4.79), the rest held 15 to 43 genuine points. A run reads as moved
    only if it does so with and without its cell farthest off its own tenor (a moved row moves every cell): on the
    2026 file 798 single-cell seeds now mark no day as moved (4,345 before), and the one point is held alone."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)
    cassette = Cassette.load(CASSETTES / "us_treasury" / cassette_name(request))
    rows = list(csv.reader(io.StringIO(cassette.interactions[0].body.lstrip("\ufeff"))))
    latest = float(rows[1][rows[0].index(column)])
    resp = await _replay(TreasuryAdapter, request, {0: _set_latest(column, f"{latest * factor:.2f}")})
    held = [(p.tenor, p.yield_pct) for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)]
    assert len(held) == 1
    assert held[0][1] == round(latest * factor, 2)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("8-K", "2026-07-30"), ("4", "2026-08-13")),
        (("8-K", "2026-07-30"), ("10-Q", "2026-07-31")),
        (("8-K", "2026-04-20"), ("SCHEDULE 13G", "2026-04-29")),
        (("8-K", "2026-01-29"), ("10-K", "2025-10-31")),
        (("8-K", "2026-01-29"), ("S-8", "2025-09-26")),
        (("8-K", "2026-01-29"), ("DEF 14A", "2026-01-08")),
    ],
)
async def test_an_8k_exchanging_documents_with_another_form_is_held_with_it(
    first: tuple[str, str], second: tuple[str, str]
) -> None:
    """Synthetic (round 84): an 8-K and a Form 4, Schedule 13G, 10-Q, 10-K or S-8 exchanging primary documents left
    one or both served with the other's document (8-K and Form 4 at 119 of 119 lists, 13G 110 of 110, 10-Q 65 of
    121, DEF 14A 88 of 116). A document named for a form family (xslF345, 13G, 8-K, 10-Q, 10-K, S-8, filing fees,
    a proxy statement) sits only under its forms; a Form 3/4/5 since July 2003 and a Schedule 13 carry only their XML
    forms (xsl...); a 10-Q or 10-K's inline XBRL page is named for its report date, an S-8's and a proxy statement's
    for a day near its filing; an inline page sits only on an XBRL row; and the XBRL row a held row's page came from,
    or whose page is dated on that row's dates, is held with it. On the 137 genuine lists none is held. AAPL's 8-Ks
    so exchanged with a Form 4, a 13G, the 10-Q, the 10-K, an S-8 and the DEF 14A."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        rows = list(zip(recent["form"], recent["filingDate"], strict=True))
        i, j = rows.index(first), rows.index(second)
        docs = recent["primaryDocument"]
        docs[i], docs[j] = docs[j], docs[i]

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.FILINGS), {0: _json_edit(edit)})
    held = {(f.form, f.filed.isoformat()) for f in resp.quarantined if isinstance(f, Filing)}
    assert {first, second} <= held
    assert len(held) <= 3
    assert resp.records


# --- review round 85 (P1) ---


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("4", "2026-10-19"), ("144", "2026-10-16")),
        (("4", "2026-10-19"), ("3", "2026-09-01")),
        (("4", "2026-10-19"), ("25-NSE", "2025-11-14")),
        (("10-K", "2025-10-31"), ("CORRESP", "2024-04-29")),
        (("10-K", "2025-10-31"), ("DEFA14A", "2026-01-08")),
        (("10-K", "2025-10-31"), ("S-3ASR", "2024-11-01")),
        (("10-Q", "2026-07-31"), ("424B2", "2025-05-06")),
        (("8-K", "2026-07-30"), ("144", "2026-10-16")),
        (("8-K", "2026-07-30"), ("SD", "2026-05-28")),
        (("DEF 14A", "2026-01-08"), ("8-K/A", "2026-09-01")),
        (("DEF 14A", "2026-01-08"), ("PX14A6G", "2026-01-22")),
        (("8-K", "2026-07-30"), ("8-A12B", "2019-11-15")),
        (("10-Q", "2026-07-31"), ("S-8 POS", "2022-04-29")),
        (("10-K", "2025-10-31"), ("SC 13G/A", "2024-02-14")),
    ],
)
async def test_two_forms_exchanging_documents_are_held(first: tuple[str, str], second: tuple[str, str]) -> None:
    """Synthetic (round 85): the newest rows of two forms exchanging primary documents were served with each other's
    URLs for 334 form pairs beyond round 84's 8-K pairs (a Form 4 given a 144's rendering at 99 of 100 lists, a
    10-K given a comment letter's filename1.htm, a 424B5 given a 10-Q's page). Measured on 283 genuine lists: every
    SEC rendering (xslF345, xsl144, xslEFFECT, xslF25, xslFormD, ...) sits only under its own forms, and a rendered
    form carries its own; a Form 3/4/5 rendering's file names its own form; 424B, ARS, S-3ASR, pre14a, defa14a and
    defm14a names sit under their forms, and filename1.htm under none of the periodic, current, ownership, proxy or
    registration forms; an inline page of any form but an 8-K is named for its report date or a day within 10 of its
    filing; and a document whose name ends with the name of another form on the list (d332056d8ka.htm,
    e24349_ko-8a12b.htm, dp210646_sc13da-1.htm) sits under that form or one of its group. On the 137 calibration
    lists none is held, and on 161 more fetched in round 85 none that was served before. AAPL's rows so exchanged: a
    Form 4 with a 144, a
    Form 3 and a 25-NSE; the 10-K with a comment letter, the DEFA14A, the S-3ASR and a 13G/A; the 10-Q with a 424B2
    and an S-8 POS; an 8-K with a 144, the SD and the 8-A12B; the DEF 14A with an 8-K/A and a PX14A6G."""

    def edit(data: Any) -> None:
        recent = data["filings"]["recent"]
        rows = list(zip(recent["form"], recent["filingDate"], strict=True))
        i, j = rows.index(first), rows.index(second)
        docs = recent["primaryDocument"]
        docs[i], docs[j] = docs[j], docs[i]

    resp = await _replay(SecEdgarAdapter, _plan(SecEdgarAdapter, RequestKind.FILINGS), {0: _json_edit(edit)})
    held = {(f.form, f.filed.isoformat()) for f in resp.quarantined if isinstance(f, Filing)}
    assert {first, second} <= held
    assert len(held) <= 3
    assert resp.records


@pytest.mark.parametrize(
    ("form", "document", "filed"),
    [
        ("6-K", "cae_proxy-2018.htm", "2018-06-29"),  # a foreign issuer's circular, furnished as a 6-K
        ("8-K", "form8.htm", "2013-02-04"),
        ("S-8", "forms-8_ltipxfeb2022.htm", "2022-02-16"),
        ("4", "xslF345X05/form4.xml", "2026-03-16"),
        ("144", "xsl144X01/primary_doc.xml", "2026-10-16"),
        ("144", "form144.htm", "2022-07-27"),  # a 144 on paper's day, before 2023
        ("PRE 14A", "d863396dpre14a.htm", "2020-04-07"),
        ("DEF 14A", "defa14afinal.htm", "2021-02-23"),
        ("UPLOAD", "filename1.pdf", "2024-05-16"),
    ],
)
def test_genuine_document_names_fit_their_forms(form: str, document: str, filed: str) -> None:
    """Supporting (round 85): genuine rows of the 283 lists whose document names the round-85 family rules read, among
    them the two a first draft held on the 161 fresh lists (CAE's 6-K proxy circular, an 8-K named form8.htm)."""
    assert sec_edgar._document_family_agrees(form, document, filed=date.fromisoformat(filed), xbrl=False)


@pytest.mark.parametrize(
    "seed",
    [
        {"lastTime": None, "last": None, "vol24h": 0},
        {"lastTime": None, "last": None, "vol24h": 0, "lastSize": None, "vwap24h": None},
        {
            "lastTime": None,
            "last": None,
            "lastSize": None,
            "vwap24h": None,
            "open24h": None,
            "high24h": None,
            "low24h": None,
            "vol24h": 0,
        },
    ],
)
async def test_a_traded_ticker_rewritten_to_look_untraded_is_not_stamped_fresh(seed: dict[str, Any]) -> None:
    """Synthetic (round 85): PF_RENDERUSD's ticker with its last trade and time removed and its vol24h zeroed, keeping
    its quote volume (372,556), VWAP and 24h range, was stamped with serverTime and served fresh. A contract reads as
    untraded only with no field a trade sets (last, lastTime, lastSize, vwap24h, open24h, high24h, low24h) and no
    volume in contracts or quote, as all 10 recorded trade-less tickers; otherwise its row is rejected (typed)."""

    def edit(t: dict[str, Any]) -> None:
        for key, value in seed.items():
            if value is None:
                t.pop(key, None)
            else:
                t[key] = value

    with pytest.raises(DataQualityError):
        await _derivatives(edit, "PF_RENDERUSD", _RENDER)


@pytest.mark.parametrize(
    ("day", "column", "value"),
    [
        ("03/17/2026", "20 Yr", "4.21"),
        ("03/17/2026", "20 Yr", "4.11"),
        ("03/31/2026", "20 Yr", "4.28"),
        ("05/12/2026", "20 Yr", "4.42"),
        ("03/17/2026", "10 Yr", "3.70"),
    ],
)
async def test_one_bad_print_mid_year_holds_only_itself(day: str, column: str, value: str) -> None:
    """Synthetic (round 85): the 20Y of 03/17 at 4.21 for 4.81 held 03/17 to 03/20 whole (56 points): with the bad
    cell, the curve's genuine rise by about one tenor's gap over those days read as a moved row, the genuine 20Y that
    told it apart gone. A lone print (one tenor off by 0.2 or more against both days beside it, the day's others
    within 0.1; no genuine 2026 cell is off by more than 0.08) is read as the mean of those days when judging moved
    rows; the print is held, and no other day. Since round 86 every day but the print's own is judged against the
    curve with every cell the price rule holds so read; the print's day is judged on its own values, so a moved row
    with one big cell is still held, and a day whose print reads as a move is held whole."""
    request = _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE)

    def edit(body: str) -> str:
        bom = body.startswith("\ufeff")
        rows = list(csv.reader(io.StringIO(body.lstrip("\ufeff"))))
        row = next(r for r in rows if r[0] == day)
        row[rows[0].index(column)] = value
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows(rows)
        return ("\ufeff" if bom else "") + out.getvalue()

    resp = await _replay(TreasuryAdapter, request, {0: edit})
    held = [
        (p.ts.strftime("%m/%d/%Y"), p.tenor, p.yield_pct) for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)
    ]
    assert {d for d, _, _ in held} == {day}
    assert (day, COLUMNS[column], float(value)) in held


# --- review round 86 (P1) ---


def _treasury_cells(edits: Sequence[tuple[str, str, float]], *, scale: bool = False) -> Mutator:
    """The recorded 2026 curve with each (day, column) cell moved by `delta` points (or scaled by it)."""

    def edit(body: str) -> str:
        bom = body.startswith("\ufeff")
        rows = list(csv.reader(io.StringIO(body.lstrip("\ufeff"))))
        for day, column, delta in edits:
            row = next(r for r in rows if r[0] == day)
            k = rows[0].index(column)
            row[k] = f"{float(row[k]) * delta if scale else float(row[k]) + delta:.2f}"
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows(rows)
        return ("\ufeff" if bom else "") + out.getvalue()

    return edit


async def _treasury_held_days(mutate: Mutator) -> tuple[set[str], set[tuple[str, str]], Any]:
    resp = await _replay(TreasuryAdapter, _plan(TreasuryAdapter, RequestKind.TREASURY_CURVE), {0: mutate})
    held: set[tuple[str, str]] = {
        (p.ts.strftime("%m/%d/%Y"), str(p.tenor)) for p in resp.quarantined if isinstance(p, TreasuryYieldPoint)
    }
    return {d for d, _ in held}, held, resp


@pytest.mark.parametrize(
    ("columns", "factor"),
    [
        (("2 Yr", "3 Yr"), 2.0),
        (("1 Yr", "2 Yr"), 2.0),
        (("2 Yr", "3 Yr", "5 Yr"), 2.0),
        (("5 Yr", "7 Yr"), 0.1),
        (("1.5 Month", "2 Mo"), 10.0),
        (("10 Yr", "20 Yr"), 10.0),
    ],
)
async def test_two_tenors_of_the_newest_day_in_another_unit_hold_only_that_day(
    columns: tuple[str, ...], factor: float
) -> None:
    """Synthetic (round 86): the 2Y and 3Y of 10/20 both x2 refused the file as stale (10/15 to 10/19 held whole, 42
    genuine points); of the newest day's 13 adjacent pairs, 4 x2 and 4 x0.1 and 10 x10 refused it. A day carrying a
    cell the price rule holds is judged for moved rows on its own values, and every other day against the curve with
    each such cell read as its tenor's yield interpolated between the nearest clean days: only 10/20 is held, and the
    file is served as of 10/19, as with one such cell (round 84)."""
    days, held, resp = await _treasury_held_days(
        _treasury_cells([("10/20/2026", c, factor) for c in columns], scale=True)
    )
    assert days == {"10/20/2026"}
    assert {(d, t) for d, t in held} >= {("10/20/2026", COLUMNS[c]) for c in columns}
    assert resp.freshness is not None
    # served: as of 10/19 as with one such cell, or 10/20 where the rest of its curve is served
    assert resp.freshness.as_of >= datetime(2026, 10, 19, tzinfo=UTC)


@pytest.mark.parametrize(
    "edits",
    [
        [("03/31/2026", "7 Yr", 0.6), ("03/31/2026", "10 Yr", 0.6)],
        [("03/17/2026", "10 Yr", -0.6), ("03/17/2026", "20 Yr", -0.6)],
        [("09/21/2026", "2 Yr", 1.0), ("09/21/2026", "3 Yr", 1.0)],
        [("09/21/2026", "2 Yr", -1.0), ("09/21/2026", "3 Yr", -1.0)],
        [("09/03/2026", "10 Yr", 0.6), ("09/04/2026", "10 Yr", 0.6)],
        [("09/25/2026", "20 Yr", 0.6)],
    ],
)
async def test_a_print_of_one_or_two_cells_mid_year_holds_no_other_day(edits: list[tuple[str, str, float]]) -> None:
    """Synthetic (round 86): the 7Y and 10Y of 03/31 each 0.6 high held 03/31 to 04/07 whole (70 genuine points); the
    10Y and 20Y of 03/17 0.6 low held 03/18 and 03/19; the 2Y and 3Y of 09/21 1.0 off held 09/23 and 09/24; the 10Y
    0.6 high on 09/03 and 09/04 held 09/01 to 09/03; the 20Y of 09/25 0.6 high held 09/22. Every seeded cell is held
    and no other day is."""
    days, held, _ = await _treasury_held_days(_treasury_cells(edits))
    assert days <= {d for d, _, _ in edits}
    assert held >= {(d, COLUMNS[c]) for d, c, _ in edits}


@pytest.mark.parametrize(
    ("day", "column", "delta"),
    [
        ("09/21/2026", "3 Yr", 0.5),
        ("10/06/2026", "3 Yr", 0.6),
        ("06/10/2026", "5 Yr", -0.5),
        ("04/15/2026", "30 Yr", 0.4),
        ("07/16/2026", "5 Yr", 0.3),
        ("03/03/2026", "30 Yr", -0.3),
        ("02/03/2026", "2 Yr", -0.3),
    ],
)
async def test_a_one_day_print_of_half_a_point_is_held(day: str, column: str, delta: float) -> None:
    """Synthetic (round 86): the 3Y of 09/21 at 5.32 for 4.82 was served fresh with no warning (136 of 1,372 seeds of
    ±0.5 on every 4th day; 5 of 2,780 of +0.6 on every day), as the robust z-score of daily changes left prints of
    about 0.5 to 0.6 unflagged. A run of up to 3 days of a tenor 0.3 or more off both the day before and the day
    after, in one direction, is a bad print: no genuine run of 1 to 3 days of 2026 sits more than 0.09 off both
    sides (the largest daily move is 0.16). Round 87: a print exactly 0.30 off both sides was served where its float
    difference fell just under 0.3 (the 5Y of 07/16 as 4.58 for 4.28, beside 4.26 and 4.28; 12 of 40 sampled)."""
    days, held, _ = await _treasury_held_days(_treasury_cells([(day, column, delta)]))
    assert (day, COLUMNS[column]) in held
    assert days == {day}
