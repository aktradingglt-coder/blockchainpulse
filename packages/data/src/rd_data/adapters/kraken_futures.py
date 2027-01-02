"""Kraken Futures via CCXT: perpetual OHLCV, funding, open interest, mark/index prices (PROMPT §5.2).

CCXT normalises the exchange's API; we route CCXT's HTTP through :class:`~rd_data.http.HttpFetcher` (by overriding
``fetch``) so the shared rate limiter, circuit breaker, typed errors, redacted logging and cassettes apply exactly as
for every other provider. Exchange terms for commercial display are unverified (docs/vendor-notes/crypto-exchanges.md):
raw values are displayable only in the self-hosted edition until the owner confirms the terms.
"""

from __future__ import annotations

import math
import re
import statistics
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlsplit, urlunsplit

import ccxt.async_support as ccxt_async

from rd_core import jsonio
from rd_core.clock import Clock
from rd_data.adapters.base import (
    AdapterContext,
    BaseAdapter,
    DataRequest,
    FreshnessSpec,
    ParseResult,
    RawPayload,
    RequestKind,
    as_float,
    provider_number,
    require_param,
)
from rd_data.errors import InvalidArgs, NotFound, ProviderDown, RateLimited
from rd_data.freshness import ContinuousCalendar
from rd_data.http import HttpFetcher
from rd_data.licence import byo_key_only
from rd_data.quality import (
    QA_CONTEXT,
    CheckResult,
    DataQualityReport,
    check_bars,
    check_duplicates,
    check_range,
    with_schema_rejections,
)
from rd_data.resilience import RateLimit
from rd_data.schemas import AssetClass, Bar, CryptoDerivativeMetric, DataType

TIMEFRAMES: Mapping[str, tuple[str, timedelta]] = {
    "1h": ("1h", timedelta(hours=1)),
    "4h": ("4h", timedelta(hours=4)),
    "1d": ("1d", timedelta(days=1)),
}
#: Kraken perpetuals fund hourly.
FUNDING_INTERVAL_HOURS = 1.0
#: Physically possible range per derivative metric; values outside are quarantined, not shown.
METRIC_RANGES: Mapping[str, tuple[float | None, float | None]] = {
    # ±1% per hourly interval (≈ ±8,760% a year) is far beyond funding on the majors this adapter serves; a value
    # outside is a bad print or a unit error (D-033), quarantined for review rather than shown.
    "funding_rate": (-0.01, 0.01),
    "mark_price": (0.0, None),
    "index_price": (0.0, None),
    "open_interest": (0.0, None),
    "volume_24h": (0.0, None),
}
#: Largest relative gap between mark and index price accepted; a perpetual's mark tracks its index closely, so a
#: wider gap means one of the two (and the funding derived from the mark) is a bad print (D-033). Every one of the 211
#: recorded perpetuals sits within 1.0% (XBT 0.015%); 3% leaves room for a fast market's premium (round 34: a mark
#: x1.05 was served under the old 10%). A slip of 3% or less is not told from a premium.
MAX_MARK_INDEX_GAP = 0.03
#: Clock skew tolerated before a ticker time counts as being in the future.
FUTURE_SLACK = timedelta(minutes=5)
#: How long the instrument list is reused before it is fetched again.
MARKETS_TTL = timedelta(hours=1)
#: A symbol whose ticker is older than the §5.4 block threshold for funding/OI is quarantined from the response.
SYMBOL_MAX_AGE = timedelta(hours=6)
#: Ticker prices the exchange quotes on its instrument's tick grid. Of the 211 recorded perpetuals, every last trade,
#: bid, ask and 24h high, low and open is a whole number of ticks (mark and index are computed, and are not); a price
#: off the grid was rescaled or keyed (round 44: PF_RENDERUSD's every price x0.1 or x1.5, on a pair with no other
#: contract to compare its index with, was served). A rescale by a power of ten, or by any whole number, keeps tick
#: prices on the grid and is not told apart here (round 83: x2 to x4; D-039).
_TICK_PRICES = ("last", "bid", "ask", "high24h", "low24h", "open24h")
#: Figures that together identify one contract's market: no two recorded tickers with open interest share them.
_IDENTITY_FIGURES = ("markPrice", "indexPrice", "openInterest", "vol24h", "last")


class _RoutedKrakenFutures(ccxt_async.krakenfutures):  # type: ignore[misc]  # ccxt classes are untyped
    """CCXT exchange whose HTTP goes through our fetcher and whose raw bodies are captured for evidence."""

    def __init__(self, fetcher: HttpFetcher, clock: Clock) -> None:
        super().__init__({"enableRateLimit": False})
        self._rd_http = fetcher
        self._rd_clock = clock
        self.rd_bodies: list[bytes] = []
        self.rd_urls: list[str] = []

    def seconds(self) -> int:
        """CCXT builds OHLCV time ranges from "now": use the injected clock, never the wall clock (determinism)."""
        return int(self._rd_clock.now().timestamp())

    def milliseconds(self) -> int:
        return int(self._rd_clock.now().timestamp() * 1000)

    async def fetch(self, url: str, method: str = "GET", headers: Any = None, body: Any = None) -> Any:  # noqa: ANN401, ARG002 - CCXT signature; public endpoints need no headers
        if method.upper() != "GET" or body:
            raise InvalidArgs("kraken_futures: only public GET endpoints are used", provider="kraken_futures")
        parts = urlsplit(url)
        base = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        result = await self._rd_http.get(base, dict(parse_qsl(parts.query)))
        self.rd_bodies.append(result.body)
        self.rd_urls.append(result.url)
        text = result.text
        parsed = self.parse_json(text)
        unbounded = _unbounded_number(parsed) if isinstance(parsed, (dict, list)) else "not JSON"
        if unbounded:
            # e.g. an HTML maintenance page with HTTP 200: an outage, never "symbol not found"; or a number CCXT would
            # spend minutes or gigabytes expanding before any check of ours could see it
            detail = f"kraken_futures: malformed response ({unbounded})"
            await self._rd_http.report_malformed(detail)
            raise ProviderDown(detail, provider="kraken_futures")
        self.handle_errors(result.status, "", url, method, dict(result.headers), text, parsed, {}, None)
        if isinstance(parsed, dict) and "result" in parsed and parsed["result"] != "success":
            # every recorded instruments and tickers body says "success"; CCXT reads a body saying "error" that still
            # lists tickers as a good one (round 71), so it is the exchange's error, an outage
            detail = f"kraken_futures: exchange reported result {str(parsed['result'])[:20]!r}"
            await self._rd_http.report_malformed(detail)
            raise ProviderDown(detail, provider="kraken_futures")
        return parsed


#: A number Kraken can send, as the recorded bodies send them (4 bodies, 229 tickers and 300 numeric strings): an
#: integer up to 1.8e12 (a timestamp in ms), a precision from -3 to 4, a numeric string of at most 17 characters in
#: plain decimal form (digits, at most one point, a leading minus; no exponent). CCXT expands a precision digit by digit
#: and a numeric string's exponent into a power of 10 (round 63: a precision of 3e9 raised MemoryError after 69 s; a
#: mark of "1e99999999" took 430 s of CPU, blocking the event loop), so a body past these bounds, by a wide margin, is
#: malformed before CCXT parses it. Any string Python reads as a number counts, however written (round 64: underscores,
#: an exponent's leading zeros and spaces passed a pattern for the plain form and reached CCXT, which reads them all):
#: it must be in the plain form, within MAX_DIGITS digits on either side of its point.
MAX_INTEGER = 2**53
MAX_PRECISION = 18
MAX_DIGITS = 40
_PLAIN_DECIMAL = re.compile(rf"-?[0-9]{{1,{MAX_DIGITS}}}(?:\.[0-9]{{1,{MAX_DIGITS}}})?", re.ASCII)


#: The characters a number can be written with, in any script's digits: CCXT splits a string at its "e" and reads each
#: part with int(), which takes spaces, underscores and signs (round 64: "1e 10000000" is no float but cost 14.5 s).
#: A string with no digit ("NaN", "Infinity") costs CCXT nothing and is that ticker's rejected row, not an outage.
_NUMBER_CHARACTERS = re.compile(r"[\d\s._+eE-]*\d[\d\s._+eE-]*")


def _unbounded_number(body: object) -> str | None:
    """What in a parsed body is past the bounds a Kraken number keeps, or None. Walked without recursion, so a deeply
    nested body costs no stack."""
    stack: list[tuple[str, object]] = [("", body)]
    while stack:
        key, value = stack.pop()
        if isinstance(value, dict):
            stack.extend((str(k), v) for k, v in value.items())
        elif isinstance(value, list):
            stack.extend((key, v) for v in value)
        elif isinstance(value, bool):
            continue
        elif isinstance(value, int):
            if abs(value) > MAX_INTEGER or ("recision" in key and abs(value) > MAX_PRECISION):
                return f"{key or 'a number'} past its bounds"
        elif isinstance(value, float):
            if "recision" in key and not abs(value) <= MAX_PRECISION:
                return f"{key} past its bounds"
        elif isinstance(value, str) and _NUMBER_CHARACTERS.fullmatch(value):
            if not _PLAIN_DECIMAL.fullmatch(value):
                return f"{key or 'a number'} written past its bounds"
            if "recision" in key and abs(float(value)) > MAX_PRECISION:
                return f"{key} past its bounds"
    return None


def _symbol_matches_pair(info: Mapping[str, Any]) -> bool:
    """A ticker's contract id names its pair: PF_XBTUSD is XBT:USD. CCXT keys a ticker by its `symbol` alone, so two
    tickers with their symbols exchanged served one contract's figures as the other's (round 38: ETH's mark and open
    interest as BTC's); every recorded ticker's symbol, past its prefix, begins with its pair's base and quote (229 of
    229, ignoring case). A ticker with no pair has nothing to check."""
    pair, symbol = info.get("pair"), info.get("symbol")
    if pair is None:
        return True
    if not isinstance(pair, str) or not isinstance(symbol, str):
        return False
    return symbol.upper().split("_", 1)[-1].startswith(pair.replace(":", "").upper())


def _require_known(symbols: list[str], markets: Mapping[str, Any]) -> None:
    unknown = [s for s in symbols if s not in markets]
    if unknown:
        raise NotFound(f"kraken_futures: unknown symbol(s) {unknown}", provider="kraken_futures")


class KrakenFuturesAdapter(BaseAdapter):
    name: ClassVar[str] = "kraken_futures"
    asset_classes = frozenset({AssetClass.CRYPTO})
    licence = byo_key_only("Market data: Kraken Futures (Payward, Inc.)")
    rate_limit = RateLimit(per_second=2, per_minute=60)
    allowed_hosts = frozenset({"futures.kraken.com"})
    supported = frozenset({RequestKind.BARS, RequestKind.CRYPTO_DERIVATIVES})
    # Not cached: CCXT parses responses itself, and funding/OI data is minutes-fresh anyway.
    cache_ttl_s: ClassVar[Mapping[RequestKind, int]] = {}
    params_allowed: ClassVar[Mapping[RequestKind, frozenset[str]]] = {
        RequestKind.BARS: frozenset({"symbol", "timeframe", "since_ms", "limit"}),
        RequestKind.CRYPTO_DERIVATIVES: frozenset({"symbols"}),
    }

    def __init__(self, ctx: AdapterContext) -> None:
        super().__init__(ctx)
        self._markets: tuple[datetime, list[Any]] | None = None

    async def _load_markets(self, exchange: _RoutedKrakenFutures) -> None:
        """Instrument list, fetched at most once per :data:`MARKETS_TTL` per adapter (it is ~0.9 MB)."""
        now = self.ctx.clock.now()
        if self._markets is not None and now - self._markets[0] < MARKETS_TTL:
            exchange.set_markets(self._markets[1])
            return
        await exchange.load_markets()
        if not exchange.markets:
            detail = "kraken_futures: instrument list is empty or malformed"
            await self.http.report_malformed(detail)
            raise ProviderDown(detail, provider=self.name)
        self._markets = (now, list(exchange.markets.values()))

    def _tick_sizes(self) -> dict[str, float]:
        """Each instrument's tick size, by exchange symbol, from the instrument list last loaded."""
        out: dict[str, float] = {}
        for market in self._markets[1] if self._markets else []:
            info = market.get("info") if isinstance(market, Mapping) else None
            if not isinstance(info, Mapping):
                continue
            tick = as_float(info.get("tickSize"))
            if tick is not None and tick > 0 and info.get("symbol"):
                out[str(info["symbol"])] = tick
        return out

    def _validate(self, request: DataRequest) -> None:
        if request.kind is RequestKind.BARS:
            symbol = str(require_param(request, "symbol", self.name))
            if "/" not in symbol or ":" not in symbol:
                raise InvalidArgs(
                    "kraken_futures: symbol must be a unified perpetual symbol like BTC/USD:USD", provider=self.name
                )
            if str(request.params.get("timeframe", "1d")) not in TIMEFRAMES:
                raise InvalidArgs(f"kraken_futures: timeframe must be one of {sorted(TIMEFRAMES)}", provider=self.name)
            since = request.params.get("since_ms")
            if since is not None and (not isinstance(since, int) or since < 0):
                raise InvalidArgs("kraken_futures: since_ms must be epoch milliseconds", provider=self.name)
            limit = request.params.get("limit", 200)
            if not isinstance(limit, int) or not 1 <= limit <= 2000:
                raise InvalidArgs("kraken_futures: limit must be between 1 and 2000", provider=self.name)
        else:
            symbols = str(require_param(request, "symbols", self.name))
            if not all("/" in s and ":" in s for s in symbols.split(",")):
                raise InvalidArgs("kraken_futures: symbols must be comma-separated unified symbols", provider=self.name)

    async def _download(self, request: DataRequest) -> RawPayload:
        exchange = _RoutedKrakenFutures(self.http, self.ctx.clock)
        try:
            await self._load_markets(exchange)
            if request.kind is RequestKind.BARS:
                tf, width = TIMEFRAMES[str(request.params.get("timeframe", "1d"))]
                since = request.params.get("since_ms")
                limit = int(request.params.get("limit", 200))
                # Never fewer than QA_CONTEXT bars, so the latest bar is always checked for bad prints. The extra
                # bars come from before the requested window (trimmed off after QA) and are sized by how many bars
                # the window can actually hold by now: "since the last stored bar" may hold only a handful.
                width_ms = int(width.total_seconds() * 1000)
                now_ms = int(self.ctx.clock.now().timestamp() * 1000)
                in_window = limit if since is None else max(0, min(limit, (now_ms - int(since)) // width_ms))
                extra = max(0, QA_CONTEXT - in_window)
                rows = await exchange.fetch_ohlcv(
                    str(request.params["symbol"]),
                    tf,
                    since=int(since) - extra * width_ms if since is not None else None,
                    limit=min(limit + extra, 2000),
                )
                decoded: dict[str, Any] = {"ohlcv": rows}
            else:
                symbols = str(request.params["symbols"]).split(",")
                _require_known(symbols, exchange.markets)
                tickers = await exchange.fetch_tickers(symbols)
                funding: dict[str, Any] = {}
                unparsed: list[str] = []
                for s, t in tickers.items():
                    # CCXT divides by the mark as a decimal string: a ticker whose mark is "NaN" or "Infinity" raises
                    # there, and is set aside as a rejected row rather than failing every other ticker (round 37)
                    try:
                        funding[s] = exchange.parse_funding_rate(t["info"], exchange.market(s))
                    except (ArithmeticError, TypeError, ValueError):
                        unparsed.append(s)
                decoded = {"funding": funding, "tickers": tickers, "unparsed": unparsed}
        except (NotFound, InvalidArgs, ProviderDown, RateLimited):
            raise
        except ccxt_async.BadSymbol as exc:
            raise NotFound(f"kraken_futures: {exc}", provider=self.name) from exc
        except (ccxt_async.RateLimitExceeded, ccxt_async.DDoSProtection) as exc:
            raise RateLimited(f"kraken_futures: {type(exc).__name__}", provider=self.name) from exc
        except ccxt_async.BadRequest as exc:  # our request was wrong (or names something the exchange no longer has)
            if "notfound" in str(exc).lower().replace(" ", ""):
                raise NotFound(f"kraken_futures: {exc}", provider=self.name) from exc
            raise InvalidArgs(f"kraken_futures: {exc}", provider=self.name) from exc
        except ccxt_async.BaseError as exc:
            # The exchange answered with an error body (maintenance, unavailable, auth): an outage for the breaker.
            detail = f"kraken_futures: exchange error ({type(exc).__name__})"
            await self.http.report_malformed(detail)
            raise ProviderDown(detail, provider=self.name) from exc
        finally:
            await exchange.close()
        return RawPayload(tuple(exchange.rd_bodies), tuple(exchange.rd_urls), self.ctx.clock.now(), decoded)

    def _parse(self, request: DataRequest, raw: RawPayload) -> ParseResult:
        parsed = raw.decoded
        if not isinstance(parsed, dict):
            raise ProviderDown(
                "kraken_futures: no decoded payload (this provider is never served from cache)", provider=self.name
            )
        if request.kind is RequestKind.BARS:
            for url, body in zip(raw.urls, raw.bodies, strict=True):
                if "/charts/" in url and not _is_chart_body(body):
                    # CCXT reads a malformed chart body ({}, null candles) as "no candles": an outage, not "not found"
                    raise ProviderDown("kraken_futures: malformed chart response", provider=self.name)
            return self._parse_bars(request, parsed["ohlcv"], raw)
        return self._parse_derivatives(request, parsed, raw)

    def _parse_bars(self, request: DataRequest, rows: list[list[Any]], raw: RawPayload) -> ParseResult:
        symbol = str(request.params["symbol"])
        tf, width = TIMEFRAMES[str(request.params.get("timeframe", "1d"))]
        now = raw.retrieved_at  # "forming" is judged at fetch time (the payload is never re-parsed later anyway)
        bars: list[Bar] = []
        rejected = 0
        for row in rows:
            try:
                ts = datetime.fromtimestamp(int(row[0]) / 1000, tz=UTC)
                if int(ts.timestamp()) % int(width.total_seconds()):
                    rejected += 1  # candle not aligned to its interval, e.g. a 07:00 "daily" bar
                    continue
                if ts + width > now:
                    continue  # candle still forming: never present an incomplete bar as a close
                bars.append(
                    Bar(
                        symbol=symbol,
                        interval=tf,
                        ts=ts,
                        open=provider_number(row[1]),
                        high=provider_number(row[2]),
                        low=provider_number(row[3]),
                        close=provider_number(row[4]),
                        volume=provider_number(row[5]),
                    )
                )
            except (IndexError, TypeError, ValueError, OverflowError, OSError):  # OSError: out-of-range timestamp
                rejected += 1
        if not bars and not rejected:
            raise NotFound(f"kraken_futures: no closed {tf} candles for {symbol}", provider=self.name)
        since = request.params.get("since_ms")
        limit = int(request.params.get("limit", 200))
        start = datetime.fromtimestamp(int(since) / 1000, tz=UTC) if since is not None else None
        report, usable = check_bars(
            bars,
            subject=f"kraken_futures:{symbol}:{tf}",
            calendar=ContinuousCalendar(),
            rejected_rows=rejected,
            bar_width=width,
            gap_window=limit,
            gap_from=start,
        )
        repeated, conflicting = _repeated_candles(raw)
        if repeated:  # CCXT keeps one candle per time; a time sent twice is reported, not passed over in silence
            report = DataQualityReport(
                report.subject,
                (
                    *report.checks,
                    CheckResult(
                        "repeated_candles",
                        passed=False,
                        # copies that differ contradict each other and CCXT keeps whichever came first (round 71)
                        blocking=bool(conflicting),
                        detail=f"{repeated} candle time(s) sent more than once, {conflicting} with differing figures"
                        if conflicting
                        else f"{repeated} candle time(s) sent more than once; one kept",
                    ),
                ),
                report.quarantined,
                report.record_count,
            )
        breaks = _chain_breaks(usable, width)
        if breaks:
            report = DataQualityReport(
                report.subject,
                (
                    *report.checks,
                    CheckResult(
                        "open_vs_previous_close",
                        passed=False,
                        blocking=False,
                        detail=f"{len(breaks)} bar(s) whose open does not continue the previous close held",
                    ),
                ),
                tuple(sorted({*report.quarantined, *(bars.index(b) for b in breaks)})),
                report.record_count,
            )
            usable = [b for b in usable if b not in breaks]
        requested = [b for b in bars if b.ts >= start][:limit] if start is not None else bars[-limit:]
        asked = {b.ts for b in requested}
        window = [b for b in usable if b.ts in asked]  # held bars leave a hole; the window never shifts
        # Everything held inside the requested window is reported, including bars at its very start.
        first = requested[0].ts if requested else (bars[-1].ts if bars else now)
        quarantined = tuple(b for b in bars if b not in usable and b.ts >= first)
        usable = window
        as_of = usable[-1].ts if usable else None
        notes = [
            "Perpetual trade-price candles; daily bars close at 00:00 UTC.",
            f"Quality checks used {len(bars)} bars of context for {len(usable)} returned.",
        ]
        spec: FreshnessSpec | None = (
            FreshnessSpec(DataType.DAILY_BAR, ContinuousCalendar())
            if tf == "1d"
            else FreshnessSpec(DataType.INTERVAL_BAR, bar_width=width)
        )
        freshness_as_of = as_of + width if as_of is not None and tf != "1d" else None
        if since is not None:
            window_end = datetime.fromtimestamp(int(since) / 1000, tz=UTC) + width * int(
                request.params.get("limit", 200)
            )
            if window_end < now - width:
                # An explicit historical window is not "latest data": freshness does not apply to it.
                spec = None
                notes.append(f"Historical window ending {window_end.date().isoformat()}; freshness not applicable.")
        return ParseResult(
            tuple(usable),
            report,
            as_of,
            spec,
            quarantined=quarantined,
            notes=tuple(notes),
            freshness_as_of=freshness_as_of,
        )

    def _parse_derivatives(self, request: DataRequest, parsed: Mapping[str, Any], raw: RawPayload) -> ParseResult:
        metrics: list[CryptoDerivativeMetric] = []
        rejected = len(parsed.get("unparsed", ()))
        server = _server_time(raw)
        for symbol, fr in parsed["funding"].items():
            info = parsed["tickers"][symbol]["info"]
            if not _symbol_matches_pair(info):
                rejected += 1
                continue
            try:
                # a contract with no trade yet (PF_GBPUSD, PF_CHFUSD) has no lastTime: its mark, index and funding
                # are those of the response, stamped with its serverTime (round 83: such a ticker was rejected, and
                # the rejection refused every other ticker asked for with it). Only such a contract: all 10 recorded
                # tickers without lastTime have no last trade and no 24h volume, and a ticker that has traded keeps
                # its own time (round 84: a week-old ticker with lastTime removed was served fresh)
                stamp = info.get("lastTime") or (server if _untraded(info) else None)
                ts = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
                pairs = [
                    ("funding_rate", fr.get("fundingRate"), "rate per funding interval", FUNDING_INTERVAL_HOURS),
                    ("mark_price", fr.get("markPrice"), "USD", None),
                    ("index_price", fr.get("indexPrice"), "USD", None),
                    ("open_interest", as_float(info.get("openInterest")), "contracts", None),
                    ("volume_24h", as_float(info.get("vol24h")), "contracts", None),
                ]
                for metric, value, unit, interval in pairs:
                    if value is None:
                        continue
                    metrics.append(
                        CryptoDerivativeMetric(
                            exchange=self.name,
                            symbol=symbol,
                            metric=metric,
                            value=float(value),
                            ts=ts,
                            unit=unit,
                            funding_interval_hours=interval,
                        )
                    )
            except (KeyError, TypeError, ValueError):
                rejected += 1
        if not metrics and not rejected:
            raise NotFound("kraken_futures: no derivative metrics returned", provider=self.name)
        metrics.sort(key=lambda m: (m.symbol, m.metric))
        range_checks = [
            check_range([m.value if m.metric == metric else None for m in metrics], lo=lo, hi=hi, what=metric)
            for metric, (lo, hi) in METRIC_RANGES.items()
        ]
        out_of_range = {i for c in range_checks for i in c.indices}
        now = self.ctx.clock.now()
        # Too old to use, or stamped after we fetched it (a clock or data error): either way not shown.
        stale_symbols = sorted(
            {m.symbol for m in metrics if now - m.ts > SYMBOL_MAX_AGE or m.ts > raw.retrieved_at + FUTURE_SLACK}
            # a suspended contract does not trade: its last figures are not a current market
            | {s for s in parsed["funding"] if parsed["tickers"][s]["info"].get("suspended") is True}
        )
        off_quotes = _mark_off_quotes(parsed["tickers"], set(parsed["funding"]), _all_tickers(raw))
        diverged = sorted({*_mark_index_divergence(metrics), *off_quotes})
        index_off = sorted(
            {
                *_index_off_pair(parsed["tickers"], set(parsed["funding"]), _all_tickers(raw)),
                *_off_tick(parsed["tickers"], set(parsed["funding"]), self._tick_sizes()),
                *_copied_tickers(parsed["tickers"], set(parsed["funding"]), _all_tickers(raw)),
                *_sent_twice(parsed["tickers"], set(parsed["funding"]), _all_tickers(raw)),
                *_unpriced(parsed["tickers"], set(parsed["funding"])),
            }
        )
        funding_off = _funding_off(parsed["tickers"], metrics)
        volume_off = _volume_inconsistent(parsed["tickers"], set(parsed["funding"]))
        interest_off = _interest_off_volume(parsed["tickers"], set(parsed["funding"]))
        quarantine_idx = sorted(
            out_of_range
            | {i for i, m in enumerate(metrics) if m.symbol in stale_symbols}
            | {i for i, m in enumerate(metrics) if m.symbol in diverged and m.metric in _MARK_DERIVED}
            | {i for i, m in enumerate(metrics) if m.symbol in index_off}
            | {i for i, m in enumerate(metrics) if m.symbol in volume_off and m.metric == "volume_24h"}
            | {i for i, m in enumerate(metrics) if m.symbol in interest_off and m.metric == "open_interest"}
            | {i for i, m in enumerate(metrics) if m.symbol in funding_off and m.metric == "funding_rate"}
        )
        usable = [m for i, m in enumerate(metrics) if i not in set(quarantine_idx)]
        requested = [x.strip() for x in str(request.params["symbols"]).split(",")]
        missing = [x for x in requested if x not in {m.symbol for m in metrics}]
        extra_checks = (
            _warning(
                stale_symbols, f"older than {SYMBOL_MAX_AGE}, future-dated or suspended, quarantined", "stale_symbols"
            ),
            _warning(
                diverged,
                f"mark and index more than {MAX_MARK_INDEX_GAP:.0%} apart, or mark more than x{MAX_MARK_QUOTE_FACTOR} "
                f"from the ticker's own last trade, bid and ask or x{MAX_MARK_OUTSIDE_BOOK} outside them (or its "
                "index more than 0.3% from the pair's other contracts), quarantined",
                "mark_vs_index",
            ),
            _warning(
                index_off,
                f"index more than {MAX_PAIR_INDEX_FACTOR - 1:.1%} from the pair's other contracts, a quoted price off "
                "the instrument's tick grid or at or below zero, every figure the same as another contract's, or the "
                "contract's ticker sent more than once: every figure of the ticker quarantined",
                "index_vs_pair",
            ),
            _warning(funding_off, "funding rate disagrees with the ticker's relative funding, quarantined", "funding"),
            _warning(volume_off, "24h volume x 24h VWAP differs from the quote volume, quarantined", "volume_vs_quote"),
            _warning(
                interest_off,
                "open interest far outside its range against 24h volume, quarantined",
                "interest_vs_volume",
            ),
            _warning(missing, "requested but not returned by the exchange", "missing_symbols"),
            _warning(
                _incomplete(metrics, set(parsed["funding"]) - set(parsed.get("unparsed", ()))),
                "returned without one of its figures (mark, index, funding rate, open interest, 24h volume)",
                "incomplete_tickers",
            ),
        )
        quality = with_schema_rejections(
            DataQualityReport(
                "kraken_futures:derivatives",
                (
                    check_duplicates([(m.symbol, m.metric) for m in metrics]),
                    *range_checks,
                    *(c for c in extra_checks if c is not None),
                ),
                tuple(quarantine_idx),
                len(metrics),
            ),
            rejected,
        )
        # Freshness follows the *oldest* symbol still in the response, so one stale ticker can never ride on a
        # fresh one; symbols past the block threshold are quarantined above and reported.
        pool = usable or metrics
        as_of = min((m.ts for m in pool), default=None)
        return ParseResult(
            tuple(usable),
            quality,
            as_of,
            FreshnessSpec(DataType.CRYPTO_DERIVATIVES),
            quarantined=tuple(m for i, m in enumerate(metrics) if i in set(quarantine_idx)),
            notes=("Funding rate = Kraken absolute funding / mark price, per hourly interval (CCXT).",),
        )

    @staticmethod
    def recording_plan() -> list[DataRequest]:
        return [
            DataRequest(
                kind=RequestKind.BARS,
                params={"symbol": "BTC/USD:USD", "timeframe": "1d", "since_ms": 1_780_272_000_000, "limit": 60},
            ),
            DataRequest(kind=RequestKind.CRYPTO_DERIVATIVES, params={"symbols": "BTC/USD:USD,ETH/USD:USD"}),
        ]


#: Kraken's candles chain: each opens at the previous candle's close (59 of 59 daily boundaries of the recording,
#: exactly). The rule applies when at least this share of a response's adjacent boundaries chain (a source or symbol
#: whose candles do not chain is not judged by it).
CHAIN_SHARE = 0.9


def _chain_breaks(bars: list[Bar], width: timedelta) -> list[Bar]:
    """Bars a broken chain (an open that does not continue the previous close) puts in doubt, among bars no other
    check held (a held bar leaves a gap, and its boundaries are not judged): the bar before the break, whose close may
    be the slipped figure, and every bar from the break to the next one (a block keyed off) or to the end (a level
    shifted from there on)."""
    adjacent = [k for k in range(1, len(bars)) if bars[k].ts - bars[k - 1].ts == width]
    broken = [k for k in adjacent if bars[k].open != bars[k - 1].close]
    if not broken or len(adjacent) - len(broken) < CHAIN_SHARE * len(adjacent):
        return []
    held: set[int] = set()
    for n, k in enumerate(broken):
        end = broken[n + 1] if n + 1 < len(broken) else len(bars)
        held.update(range(k - 1, end))
    return [bars[k] for k in sorted(held)]


#: Metrics computed from the mark price; quarantined with it when mark and index disagree.
_MARK_DERIVED = frozenset({"mark_price", "index_price", "funding_rate"})
#: A linear perpetual's quote volume is its contract volume x the 24h VWAP; an inverse perpetual's contract is worth one
#: quote unit, so its quote volume is its contract volume (both to float precision on every PF_ and PI_ ticker of the
#: recording). Allowed relative gap before the contract volume is taken to be mis-scaled.
VOLUME_QUOTE_TOLERANCE = 1e-6


#: Open interest over the 24h contract volume of a perpetual that traded: 0.013 to 2,814 across the 205 recorded PF_
#: perpetuals that traded (D-033); a ratio 10^4 beyond either end is no market's (round 66: PF_XBTUSD's open interest
#: of 1e15 contracts, or 1e-300, was served fresh). Within the band a slipped open interest is not told (D-039).
INTEREST_VOLUME_RANGE = (0.013e-4, 2814e4)


def _interest_off_volume(tickers: Mapping[str, Any], symbols: set[str]) -> list[str]:
    """Perpetuals that traded whose open interest sits outside INTEREST_VOLUME_RANGE of their 24h contract volume."""
    low, high = INTEREST_VOLUME_RANGE
    out = []
    for symbol in sorted(symbols):
        info = tickers[symbol]["info"]
        interest, volume = as_float(info.get("openInterest")), as_float(info.get("vol24h"))
        if interest and volume and interest > 0 and volume > 0 and not low <= interest / volume <= high:
            out.append(symbol)
    return out


def _volume_inconsistent(tickers: Mapping[str, Any], symbols: set[str]) -> list[str]:
    """Perpetuals whose 24h contract volume breaks its relation to the 24h quote volume (x VWAP for linear PF_, equal
    for inverse PI_): one of the figures is wrong, and the contract volume, the one served, is not shown on that
    evidence."""
    out = []
    for symbol in sorted(symbols):
        info = tickers[symbol]["info"]
        kind = str(info.get("symbol", ""))[:3]
        volume, quote = as_float(info.get("vol24h")), as_float(info.get("volumeQuote"))
        price = {"PF_": as_float(info.get("vwap24h")), "PI_": 1.0}.get(kind)
        if volume is None or quote is None or price is None:
            continue
        if abs(volume * price - quote) > VOLUME_QUOTE_TOLERANCE * max(abs(quote), 1.0):
            out.append(symbol)
    return out


#: How far the mark price may sit from the median of the same ticker's last trade, bid and ask. Measured on the 211
#: perpetuals of the recorded tickers: at most x1.24 (an illiquid FX perpetual's wide book), under x1.01 for 99% of
#: them. A mark keyed a digit off (with its index, so the mark-index check cannot see it) sits x10 away.
MAX_MARK_QUOTE_FACTOR = 1.5
#: How far outside the range of its own bid, ask and last trade a mark may sit when the ticker quotes both a bid and an
#: ask. On the 211 perpetuals of the recorded tickers 168 of the 205 with every quote sit inside it and none further
#: than x1.022 outside (PF_ZIGUSD); the x1.24 of MAX_MARK_QUOTE_FACTOR is PF_GBPUSD's mark inside its wide book (bid
#: 1.32, ask 1.99, no last trade). Round 82: the mark and index of a pair no other contract trades, moved x1.3 together
#: off genuine quotes, were served. A mark moved less than x1.1, or off a one-sided book, is not told from the book.
MAX_MARK_OUTSIDE_BOOK = 1.1
#: How far a contract's index may sit from the median index of the exchange's other contracts on the same pair: on
#: the recording the 8 XBT:USD contracts' indexes agree within 0.02% and every pair's within 0.03% (SOL:USD). A whole
#: ticker scaled together (mark, index, quotes and funding consistent with each other) shows only here, and so does an
#: index slipped alone (round 35: x1.009 was served under the old 1%); 0.3% is ten times the widest recorded spread.
#: An index slip of 0.3% or less is not told from the spread between contracts.
MAX_PAIR_INDEX_FACTOR = 1.003
#: The funding rate served (CCXT: absolute funding over the mark price) against the ticker's own relativeFundingRate.
#: Measured on the same 211 perpetuals: within 2.6% and never of the other sign (Kraken computes the relative figure
#: at a slightly different price). A slipped absolute figure or a slipped mark price moves it by a factor.
FUNDING_TOLERANCE = 0.05
#: Below this (per hour) a relative funding of zero and a served one are taken to agree.
FUNDING_ZERO = 1e-9


def _repeated_candles(raw: RawPayload) -> tuple[int, int]:
    """How many candle times the raw candles response carries more than once (round 34: a duplicated newest candle was
    dropped by CCXT without a word), and how many of them with copies that differ (round 71: a doctored copy sent
    before the genuine newest candle was the one kept, its close 3% off). No recorded candle time is sent twice."""
    seen: dict[object, object] = {}
    repeated = 0
    conflicting: set[object] = set()
    for body in raw.bodies:
        try:
            data = jsonio.loads(body)
        except jsonio.JSONDecodeError:
            continue
        candles = data.get("candles") if isinstance(data, dict) else None
        for candle in candles if isinstance(candles, list) else ():
            t = candle.get("time") if isinstance(candle, dict) else None
            if t is None or isinstance(t, (dict, list)):
                continue
            if t in seen:
                repeated += 1
                if seen[t] != candle:
                    conflicting.add(t)
            else:
                seen[t] = candle
    return repeated, len(conflicting)


def _sent_twice(tickers: Mapping[str, Any], symbols: set[str], everything: list[Mapping[str, Any]]) -> list[str]:
    """Requested contracts whose ticker the tickers response lists more than once: CCXT keeps one copy, so a second
    copy with other figures was served (round 71: PF_XBTUSD's open interest x1.5, or its mark 2% up). No recorded
    response lists a contract twice (229 tickers)."""
    ids = [str(t.get("symbol", "")).upper() for t in everything]
    return sorted(s for s in symbols if ids.count(str(tickers[s]["info"].get("symbol", "")).upper()) > 1)


#: mark, index, funding rate, open interest and 24h volume
FIGURES_PER_TICKER = 5


def _incomplete(metrics: list[CryptoDerivativeMetric], symbols: set[str]) -> list[str]:
    """Contracts returned with fewer figures than the five a perpetual's ticker carries (every recorded one has all)."""
    have: dict[str, int] = {}
    for m in metrics:
        have[m.symbol] = have.get(m.symbol, 0) + 1
    return sorted(s for s in symbols if have.get(s, 0) < FIGURES_PER_TICKER)


#: A ticker's fields that only a trade sets: all 10 genuine trade-less tickers of the cassette carry none of them (and
#: volumeQuote 0), and every traded one carries them. Round 85: a traded ticker with last and lastTime removed and its
#: vol24h zeroed, keeping its volumeQuote, VWAP and 24h range, was stamped with serverTime and served fresh.
_TRADE_FIELDS = ("last", "lastTime", "lastSize", "vwap24h", "open24h", "high24h", "low24h")


def _untraded(info: Mapping[str, Any]) -> bool:
    """A ticker of a contract that has not traded: no field a trade sets, and no 24h volume in contracts or quote."""
    no_trade = all(info.get(field) is None for field in _TRADE_FIELDS)
    return no_trade and not as_float(info.get("vol24h")) and not as_float(info.get("volumeQuote"))


def _server_time(raw: RawPayload) -> str | None:
    """The tickers response's serverTime, as sent."""
    for url, body in zip(raw.urls, raw.bodies, strict=True):
        if url.rstrip("/").endswith("/tickers"):
            try:
                data = jsonio.loads(body)
            except jsonio.JSONDecodeError:
                return None
            value = data.get("serverTime") if isinstance(data, dict) else None
            return value if isinstance(value, str) else None
    return None


def _all_tickers(raw: RawPayload) -> list[Mapping[str, Any]]:
    """Every contract's ticker in the tickers response (CCXT keeps only the symbols asked for)."""
    for url, body in zip(raw.urls, raw.bodies, strict=True):
        if url.rstrip("/").endswith("/tickers"):
            try:
                data = jsonio.loads(body)
            except jsonio.JSONDecodeError:
                return []
            rows = data.get("tickers") if isinstance(data, dict) else None
            return [t for t in rows if isinstance(t, dict)] if isinstance(rows, list) else []
    return []


def _mark_off_quotes(tickers: Mapping[str, Any], symbols: set[str], everything: list[Mapping[str, Any]]) -> list[str]:
    """Perpetuals whose mark price is more than MAX_MARK_QUOTE_FACTOR from the median of their own last trade, bid and
    ask or more than MAX_MARK_OUTSIDE_BOOK outside their range (with a two-sided book), or whose index is that far from
    the index the exchange's other contracts on the same pair carry (every price of one ticker keyed a digit off
    together): the mark (and what is derived from it) is not shown on that evidence."""
    out = []
    limit = math.log(MAX_MARK_QUOTE_FACTOR)
    for symbol in sorted(symbols):
        info = tickers[symbol]["info"]
        mark = as_float(info.get("markPrice"))
        quotes = [q for q in (as_float(info.get(k)) for k in ("last", "bid", "ask")) if q is not None and q > 0]
        if _off(mark, quotes, limit) or _outside_book(mark, info):
            out.append(symbol)
    return sorted({*out, *_index_off_pair(tickers, symbols, everything)})


def _outside_book(mark: float | None, info: Mapping[str, Any]) -> bool:
    """A mark more than MAX_MARK_OUTSIDE_BOOK outside the range of its ticker's bid, ask and last trade, where the
    ticker quotes both a bid and an ask."""
    bid, ask = as_float(info.get("bid")), as_float(info.get("ask"))
    if mark is None or mark <= 0 or bid is None or ask is None or bid <= 0 or ask <= 0:
        return False
    quotes = [q for q in (bid, ask, as_float(info.get("last"))) if q is not None and q > 0]
    return mark > max(quotes) * MAX_MARK_OUTSIDE_BOOK or mark * MAX_MARK_OUTSIDE_BOOK < min(quotes)


def _index_off_pair(tickers: Mapping[str, Any], symbols: set[str], everything: list[Mapping[str, Any]]) -> list[str]:
    """Perpetuals whose index is more than MAX_PAIR_INDEX_FACTOR from the index the exchange's other contracts on the
    same pair carry. Every figure of such a ticker is in doubt, open interest and volume included: it is another
    contract's ticker under this one's name, or one keyed off together (round 38: ETH's ticker with BTC's symbol and
    pair served ETH's open interest as BTC's). No recorded ticker's index is off its pair's."""
    indexes: dict[str, list[tuple[str, float]]] = {}
    for info in everything:
        index = as_float(info.get("indexPrice"))
        if info.get("pair") and index is not None and index > 0:
            indexes.setdefault(str(info["pair"]), []).append((str(info.get("symbol")), index))
    out = []
    for symbol in sorted(symbols):
        info = tickers[symbol]["info"]
        others = [v for s, v in indexes.get(str(info.get("pair")), []) if s != str(info.get("symbol"))]
        if _off(as_float(info.get("indexPrice")), others, math.log(MAX_PAIR_INDEX_FACTOR)):
            out.append(symbol)
    return out


def _off_tick(tickers: Mapping[str, Any], symbols: set[str], ticks: Mapping[str, float]) -> list[str]:
    """Perpetuals a quoted price of which (_TICK_PRICES) is not a whole number of its instrument's ticks."""
    out = []
    for symbol in sorted(symbols):
        info = tickers[symbol]["info"]
        tick = ticks.get(str(info.get("symbol")))
        if tick is None:
            continue
        for key in _TICK_PRICES:
            price = as_float(info.get(key))
            if price is not None and price > 0:
                steps = price / tick
                if abs(steps - round(steps)) > 1e-6 * max(1.0, steps):
                    out.append(symbol)
                    break
    return out


def _copied_tickers(tickers: Mapping[str, Any], symbols: set[str], everything: list[Mapping[str, Any]]) -> list[str]:
    """Perpetuals with open interest whose identifying figures (_IDENTITY_FIGURES) are another contract's in the same
    response: one contract's ticker copied under another's name (round 44: PF_JTOUSD's figures under PF_RENDERUSD's
    symbol and pair were served). Of the recorded tickers only untraded expiring futures share figures."""
    count: dict[tuple[Any, ...], int] = {}
    for info in everything:
        key = tuple(info.get(k) for k in _IDENTITY_FIGURES)
        count[key] = count.get(key, 0) + 1
    out = []
    for symbol in sorted(symbols):
        info = tickers[symbol]["info"]
        interest = as_float(info.get("openInterest"))
        if interest and count.get(tuple(info.get(k) for k in _IDENTITY_FIGURES), 0) > 1:
            out.append(symbol)
    return out


def _unpriced(tickers: Mapping[str, Any], symbols: set[str]) -> list[str]:
    """Perpetuals with a mark, index, bid, ask or last trade at or below zero. None of the 229 recorded tickers has one
    (two have no last trade, none a zero), and a price is never zero: a zero index beside a live mark was served as a
    price (round 46), so every figure of the ticker is in doubt."""
    out = []
    for symbol in sorted(symbols):
        info = tickers[symbol]["info"]
        prices = [as_float(info.get(k)) for k in ("markPrice", "indexPrice", "bid", "ask", "last")]
        if any(p is not None and p <= 0 for p in prices):
            out.append(symbol)
    return out


def _off(value: float | None, references: list[float], limit: float) -> bool:
    """Whether a positive value sits more than ``limit`` (natural log) from the median of positive references."""
    return (
        value is not None
        and value > 0
        and bool(references)
        and abs(math.log(value / statistics.median(references))) > limit
    )


def _funding_off(tickers: Mapping[str, Any], metrics: list[CryptoDerivativeMetric]) -> list[str]:
    """Perpetuals whose served funding rate disagrees with the ticker's own relativeFundingRate (sign, or more than
    FUNDING_TOLERANCE in ratio)."""
    out = set()
    for m in metrics:
        if m.metric != "funding_rate":
            continue
        rel = as_float(tickers[m.symbol]["info"].get("relativeFundingRate"))
        if rel is None:
            continue
        if abs(rel) < FUNDING_ZERO:
            bad = abs(m.value) > FUNDING_ZERO
        else:
            bad = m.value * rel <= 0 or abs(m.value / rel - 1) > FUNDING_TOLERANCE
        if bad:
            out.add(m.symbol)
    return sorted(out)


def _mark_index_divergence(metrics: list[CryptoDerivativeMetric]) -> list[str]:
    values: dict[str, dict[str, float]] = {}
    for m in metrics:
        values.setdefault(m.symbol, {})[m.metric] = m.value
    out = []
    for symbol, v in values.items():
        mark, index = v.get("mark_price"), v.get("index_price")
        if mark is not None and index is not None and index > 0 and abs(mark / index - 1) > MAX_MARK_INDEX_GAP:
            out.append(symbol)
    return sorted(out)


def _warning(symbols: list[str], what: str, name: str) -> CheckResult | None:
    if not symbols:
        return None
    return CheckResult(
        name, passed=False, blocking=False, detail=f"{len(symbols)} symbol(s) {what}: {', '.join(symbols)}"
    )


def _is_chart_body(body: bytes) -> bool:
    try:
        data = jsonio.loads(body)
    except jsonio.JSONDecodeError:
        return False
    return isinstance(data, dict) and isinstance(data.get("candles"), list)
