"""EIA Open Data API v2: weekly petroleum stocks and natural-gas storage (PROMPT §5.2).

The API key travels as the ``api_key`` *query parameter* (EIA ignores headers); it is redacted from logs, evidence
and cassettes by :mod:`rd_data.http`. Responses cap at 5,000 rows; we request at most that many.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, ClassVar

from rd_core import jsonio
from rd_data.adapters.base import (
    BaseAdapter,
    DataRequest,
    FreshnessSpec,
    ParseResult,
    RawPayload,
    RequestKind,
    as_reported_float,
    require_param,
)
from rd_data.errors import DataQualityError, InvalidArgs, NotFound, ProviderDown, RateLimited
from rd_data.licence import public_domain
from rd_data.quality import (
    QA_CONTEXT,
    CheckResult,
    DataQualityReport,
    check_cadence,
    check_provider_order,
    check_series,
    with_schema_rejections,
)
from rd_data.resilience import RateLimit
from rd_data.schemas import AssetClass, DataType, MacroObservation

_ROUTE = re.compile(r"^[a-z0-9-]+(/[a-z0-9-]+){1,4}$")
_SERIES = re.compile(r"^[A-Z0-9_.]{3,40}$")


@dataclass(frozen=True)
class SeriesInfo:
    route: str
    #: Scheduled release relative to the period date (the week-ending Friday), in UTC. EIA publishes at 10:30
    #: Eastern; 15:30 UTC is the later of the winter/summer offsets, so data is never judged older than it is.
    release_lag: timedelta
    #: Physically possible range in the series' unit; values outside are quarantined.
    lo: float | None = 0.0
    hi: float | None = None
    #: A level of inventory (not a flow): judged on relative changes, extreme latest moves held (D-031).
    stock: bool = True
    #: Largest physically possible change in one week (well above any recorded weekly build or draw, D-033).
    max_step: float | None = None
    #: A count to the unit (thousand barrels) that never repeats exactly from one week to the next: a week equal to
    #: the week before is a copy carried forward by a stalled feed. Natural gas storage is reported in whole Bcf, and
    #: a week with no net change is possible, so it is not checked.
    repeats_impossible: bool = False
    #: The unit code every row of the series carries (round 73: rows relabelled MMBBL or BBL, or with no unit, were
    #: served as "400000.0 MMBBL" beside a description still reading "(Thousand Barrels)").
    unit: str | None = None


_WPSR = timedelta(days=5, hours=15, minutes=30)  # Weekly Petroleum Status Report: the following Wednesday
_WNGSR = timedelta(days=6, hours=15, minutes=30)  # Weekly Natural Gas Storage Report: the following Thursday
#: Well-known weekly series. Stocks cannot be negative, and cannot exceed the storage that exists to hold them: the
#: upper bounds are round figures above total U.S. working storage for each product (D-033), so a value beyond them
#: is a unit or decimal error, not a market event.
SERIES: Mapping[str, SeriesInfo] = {
    # thousand barrels: crude excl. SPR, motor gasoline, distillate; Bcf: Lower-48 working gas
    # The lower bounds are a small fraction of what U.S. storage holds in any week (an operating minimum lies far
    # above them): a value under them is the series keyed in another unit (thousand barrels as million barrels).
    "WCESTUS1": SeriesInfo(
        "petroleum/stoc/wstk", _WPSR, 10_000.0, 800_000.0, max_step=40_000.0, repeats_impossible=True, unit="MBBL"
    ),
    "WGTSTUS1": SeriesInfo(
        "petroleum/stoc/wstk", _WPSR, 10_000.0, 400_000.0, max_step=25_000.0, repeats_impossible=True, unit="MBBL"
    ),
    "WDISTUS1": SeriesInfo(
        "petroleum/stoc/wstk", _WPSR, 10_000.0, 300_000.0, max_step=25_000.0, repeats_impossible=True, unit="MBBL"
    ),
    "NW2_EPG0_SWO_R48_BCF": SeriesInfo("natural-gas/stor/wkly", _WNGSR, 50.0, 6_000.0, max_step=500.0, unit="BCF"),
}
SERIES_ROUTES: Mapping[str, str] = {k: v.route for k, v in SERIES.items()}
#: Release lag assumed for weekly series outside the catalogue: the earliest weekly schedule (Wednesday 15:30 UTC
#: after the week-ending Friday). Assuming the earliest never refuses a genuine release as "not yet published"; a
#: series released on Thursday is at worst labelled stale a day early.
DEFAULT_RELEASE_LAG: Mapping[str, timedelta] = {"weekly": _WPSR}
_PERIODS: Mapping[str, timedelta] = {"weekly": timedelta(days=7)}
#: EIA unit codes and the words a series description ends with for them, "(Thousand Barrels)" for MBBL: a row whose
#: code and description disagree was relabelled.
UNIT_WORDS: Mapping[str, str] = {
    "BBL": "barrels",
    "MBBL": "thousand barrels",
    "MMBBL": "million barrels",
    "MCF": "thousand cubic feet",
    "MMCF": "million cubic feet",
    "BCF": "billion cubic feet",
}
_DESCRIBED_UNIT = re.compile(r"\(([^()]*)\)\s*$")


def unit_agrees(unit: str, description: object, expected: str | None) -> bool:
    """A row's unit code is present, is the catalogued series' own, and agrees with the unit its description names."""
    if not unit or (expected is not None and unit != expected):
        return False
    words = _DESCRIBED_UNIT.search(str(description or ""))
    known = UNIT_WORDS.get(unit)
    return words is None or known is None or words.group(1).strip().lower() == known


class EiaAdapter(BaseAdapter):
    name: ClassVar[str] = "eia"
    asset_classes = frozenset({AssetClass.COMMODITY, AssetClass.MACRO})
    licence = public_domain("Source: U.S. Energy Information Administration")
    rate_limit = RateLimit(per_second=2, per_minute=60)
    allowed_hosts = frozenset({"api.eia.gov"})
    supported = frozenset({RequestKind.MACRO_SERIES})
    cache_ttl_s: ClassVar[Mapping[RequestKind, int]] = {RequestKind.MACRO_SERIES: 3600}
    params_allowed: ClassVar[Mapping[RequestKind, frozenset[str]]] = {
        RequestKind.MACRO_SERIES: frozenset({"series", "route", "length", "frequency"})
    }
    credential_setting = "eia_api_key"

    def _validate(self, request: DataRequest) -> None:
        if self.ctx.settings.eia_api_key is None:
            raise ProviderDown("eia: EIA_API_KEY is not configured", provider=self.name)
        series = str(require_param(request, "series", self.name))
        if not _SERIES.match(series):
            raise InvalidArgs(f"eia: invalid series id {series!r}", provider=self.name)
        route = str(request.params.get("route") or SERIES_ROUTES.get(series, ""))
        if not _ROUTE.match(route):
            raise InvalidArgs(f"eia: unknown route for series {series!r}; pass 'route'", provider=self.name)
        length = request.params.get("length", 260)
        if not isinstance(length, int) or not 1 <= length <= 5000:
            raise InvalidArgs("eia: length must be an integer between 1 and 5000", provider=self.name)
        frequency = str(request.params.get("frequency", "weekly"))
        if frequency not in DEFAULT_RELEASE_LAG:
            # Monthly/quarterly/annual EIA periods (YYYY-MM, YYYY-Qn, YYYY) and release calendars are not modelled
            # yet; refusing is better than mis-dating them.
            raise InvalidArgs("eia: only weekly series are supported", provider=self.name)

    async def _download(self, request: DataRequest) -> RawPayload:
        series = str(request.params["series"])
        route = str(request.params.get("route") or SERIES_ROUTES[series])
        key = self.ctx.settings.eia_api_key
        assert key is not None  # checked in _validate  # noqa: S101
        params: dict[str, Any] = {
            "api_key": key.get_secret_value(),
            "frequency": str(request.params.get("frequency", "weekly")),
            "data[0]": "value",
            "facets[series][]": series,
            "sort[0][column]": "period",
            "sort[0][direction]": "desc",
            "offset": 0,
            # never fewer than QA_CONTEXT weeks, so the latest week is checked against its history; trimmed after QA
            "length": max(int(request.params.get("length", 260)), QA_CONTEXT),
        }
        result = await self.http.get(f"https://api.eia.gov/v2/{route}/data/", params)
        return RawPayload.from_results([result], self.ctx.clock.now())

    def _parse(self, request: DataRequest, raw: RawPayload) -> ParseResult:
        payload = jsonio.loads(raw.bodies[0])
        if "error" in payload:
            raise _error(payload, self.name)
        response = payload.get("response") or {}
        rows = response.get("data") or []
        series = str(request.params["series"])
        if not rows:
            raise NotFound(f"eia: no data for series {series}", provider=self.name)
        frequency = str(request.params.get("frequency", "weekly"))
        info = SERIES.get(series)
        obs, raw_times, rejected = _read_rows(rows, series, info, frequency, raw.retrieved_at)
        obs.sort(key=lambda o: o.ts)
        report, usable = check_series(
            obs,
            subject=f"eia:{series}",
            lo=info.lo if info else None,
            hi=info.hi if info else None,
            # Unlisted weekly series are physical quantities too (stocks, production, flows): a x10 week is never
            # real, so they are held like the catalogue's stocks.
            level_like=info.stock if info else True,
            max_step=info.max_step if info else None,
        )
        units = sorted({o.unit for o in obs})
        extra = [
            check_provider_order(raw_times, descending=True),
            CheckResult(
                "consistent_units",
                passed=len(units) <= 1,
                blocking=True,
                detail=f"one unit ({units[0] if units else 'none'})" if len(units) <= 1 else f"mixed units {units}",
            ),
        ]
        if frequency in _PERIODS:
            # judged on the weeks asked for, not on the extra QA history behind them
            wanted_ts = [o.ts for o in obs][-int(request.params.get("length", 260)) :]
            extra.append(check_cadence(wanted_ts, period=_PERIODS[frequency]))
        quality = with_schema_rejections(
            DataQualityReport(report.subject, (*report.checks, *extra), report.quarantined, report.record_count),
            rejected,
        )
        quality, usable = _hold_copies_and_off_cadence(quality, usable, obs, info)
        step = _latest_step_violation(usable, info.max_step if info else None)
        if step is not None:
            usable = [o for o in usable if o is not step]
            quality = DataQualityReport(
                quality.subject,
                (
                    *quality.checks,
                    CheckResult(
                        "max_weekly_change",
                        passed=False,
                        blocking=False,
                        detail=f"latest week moved more than {info.max_step if info else 0:,.0f} in one week; held",
                    ),
                ),
                tuple(sorted({*quality.quarantined, obs.index(step)})),
                quality.record_count,
            )
        wanted = int(request.params.get("length", 260))
        first = obs[-wanted:][0].ts if obs else raw.retrieved_at  # the weeks asked for, held ones included
        window = [o for o in usable if o.ts >= first]  # held weeks leave a hole; the window never reaches further back
        held = tuple(o for o in obs if o not in usable and o.ts >= first)
        usable = window
        reported = [o for o in usable if o.value is not None]
        if usable and not reported:
            raise DataQualityError(
                f"{self.name}: every observation is reported as missing; nothing to date the series by",
                provider=self.name,
            )
        latest = reported[-1].ts if reported else None  # the newest week with a value, never a missing one
        lag = info.release_lag if info else DEFAULT_RELEASE_LAG[frequency]
        released = datetime.combine(latest.date(), time(0, tzinfo=UTC)) + lag if latest else None
        return ParseResult(
            tuple(usable),
            quality,
            latest,
            FreshnessSpec(DataType.MACRO_RELEASE, release_frequency=frequency),
            source_tz="America/New_York",
            quarantined=held,
            notes=(
                "Weekly values refer to the week ending on the period date; EIA releases them "
                "the following Wednesday (petroleum) or Thursday (natural gas). Freshness is judged from that release.",
            ),
            freshness_as_of=released,
        )

    @staticmethod
    def recording_plan() -> list[DataRequest]:
        return [
            DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "WCESTUS1", "length": 60}),
            DataRequest(kind=RequestKind.MACRO_SERIES, params={"series": "NW2_EPG0_SWO_R48_BCF", "length": 60}),
        ]


def _error(payload: Mapping[str, Any], provider: str) -> Exception:
    """EIA's ``{"error": ..., "code": ...}`` bodies: key and server problems are outages, the rest bad requests."""
    message = str(payload.get("error"))
    try:
        code = int(payload.get("code") or 0)
    except (TypeError, ValueError):
        code = 0
    lowered = message.lower()
    if code == 429 or "rate limit" in lowered:
        return RateLimited(f"eia: {message}", provider=provider)
    if code in (401, 403) or code >= 500 or "api_key" in lowered or "unavailable" in lowered:
        return ProviderDown(f"eia: {message}", provider=provider)
    return InvalidArgs(f"eia: {message}", provider=provider)


def _latest_step_violation(obs: list[MacroObservation], max_step: float | None) -> MacroObservation | None:
    """The newest observation, if it moved further from the week before than physically possible."""
    values = [o for o in obs if o.value is not None]
    if max_step is None or len(values) < 2:
        return None
    last, prev = values[-1], values[-2]
    if last.value is None or prev.value is None:  # pragma: no cover - filtered above; narrows the type
        return None
    return last if abs(last.value - prev.value) > max_step else None


#: datetime.weekday() of Friday: the catalogue's weekly series are for the week ending on a Friday.
FRIDAY = 4


def _hold_copies_and_off_cadence(
    quality: DataQualityReport, usable: list[MacroObservation], obs: list[MacroObservation], info: SeriesInfo | None
) -> tuple[DataQualityReport, list[MacroObservation]]:
    """For catalogue series: hold weeks dated other than the week-ending Friday (not a period EIA reports), and, for
    counts that never repeat exactly, weeks equal to the week before (a copy carried forward) with the week they
    repeat, as neither can be told for the genuine one (round 69)."""
    if info is None:
        return quality, usable
    off = [o for o in obs if o.ts.weekday() != FRIDAY]
    valued = [o for o in obs if o.value is not None and o not in off]
    repeated = [
        o for a, b in itertools.pairwise(valued) if info.repeats_impossible and a.value == b.value for o in (a, b)
    ]
    copies = list({id(o): o for o in repeated}.values())
    if not off and not copies:
        return quality, usable
    checks = [*quality.checks]
    if off:
        checks.append(
            CheckResult(
                "cadence_day", passed=False, blocking=False, detail=f"{len(off)} week(s) not dated a Friday held"
            )
        )
    if copies:
        checks.append(
            CheckResult(
                "copied_rows",
                passed=False,
                blocking=False,
                detail=f"{len(copies)} week(s) equal to the week before or after held",
            )
        )
    held = {id(o) for o in (*off, *copies)}
    indices = {i for i, o in enumerate(obs) if id(o) in held}
    report = DataQualityReport(
        quality.subject, tuple(checks), tuple(sorted({*quality.quarantined, *indices})), quality.record_count
    )
    return report, [o for o in usable if id(o) not in held]


def _read_rows(
    rows: list[Any], series: str, info: SeriesInfo | None, frequency: str, retrieved_at: datetime
) -> tuple[list[MacroObservation], list[datetime], int]:
    """The observations read from the response rows, every period date read, and the count of rows rejected."""
    obs: list[MacroObservation] = []
    raw_times: list[datetime] = []
    rejected = 0
    for row in rows:
        if str(row.get("series")) != series:
            rejected += 1  # a row for a different (or unnamed) series: never relabel another series' data
            continue
        try:
            ts = datetime.strptime(str(row["period"])[:10], "%Y-%m-%d").replace(tzinfo=UTC)
            raw_times.append(ts)
            if ts > retrieved_at:
                rejected += 1  # a period that has not happened yet
                continue
            unit = str(row.get("units") or row.get("value-units") or "")
            if not unit_agrees(unit, row.get("series-description"), info.unit if info else None):
                rejected += 1  # a unit missing, not the series' own, or not the one its description names
                continue
            obs.append(
                MacroObservation(
                    series_id=series,
                    ts=ts,
                    value=as_reported_float(row.get("value")),
                    unit=unit,
                    frequency=frequency,
                    note=row.get("series-description"),
                )
            )
        except (KeyError, TypeError, ValueError):
            rejected += 1
    return obs, raw_times, rejected
