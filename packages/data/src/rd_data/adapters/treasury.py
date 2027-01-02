"""U.S. Treasury daily par yield curve (home.treasury.gov CSV; public domain, keyless).

Primary source for U.S. yields while FRED stays off (D-010). One CSV per calendar year; values are percent.
The Treasury publishes on U.S. government-securities business days; we judge freshness against the NYSE calendar,
which differs on a few bond-market-only holidays (e.g. Columbus Day), where the curve is labelled stale, not blocked.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from typing import ClassVar
from zoneinfo import ZoneInfo

from rd_data.adapters.base import BaseAdapter, DataRequest, FreshnessSpec, ParseResult, RawPayload, RequestKind
from rd_data.errors import InvalidArgs, NotFound, ProviderDown
from rd_data.freshness import ExchangeCalendar
from rd_data.licence import public_domain
from rd_data.quality import (
    MAX_GAP_FRACTION,
    QA_CONTEXT,
    CheckResult,
    DataQualityReport,
    check_duplicates,
    check_provider_order,
    check_range,
    scan_spikes,
    with_schema_rejections,
)
from rd_data.resilience import RateLimit
from rd_data.schemas import AssetClass, DataType, TreasuryYieldPoint

#: CSV column -> canonical tenor.
COLUMNS: Mapping[str, str] = {
    "1 Mo": "1M",
    "1.5 Month": "1.5M",
    "2 Mo": "2M",
    "3 Mo": "3M",
    "4 Mo": "4M",
    "6 Mo": "6M",
    "1 Yr": "1Y",
    "2 Yr": "2Y",
    "3 Yr": "3Y",
    "5 Yr": "5Y",
    "7 Yr": "7Y",
    "10 Yr": "10Y",
    "20 Yr": "20Y",
    "30 Yr": "30Y",
}
#: Tenors the Treasury has published every business day for decades; a header without them means the format changed.
REQUIRED_COLUMNS = ("Date", "1 Mo", "3 Mo", "6 Mo", "1 Yr", "2 Yr", "5 Yr", "10 Yr", "30 Yr")
#: Earliest year the daily par yield curve files exist for.
MIN_YEAR = 1990
#: Possible range for a par yield in percent; anything outside is a bad print (quarantined).
YIELD_RANGE = (-5.0, 30.0)
#: Treasury prints every yield with two decimals; anything else (a number cut short, "4.") is not a published value.
_YIELD_TEXT = re.compile(r"^-?\d+\.\d{2}$")
#: A year's file runs from its first session, which New Year's Day and a weekend delay to the 4th of January at most.
FIRST_SESSION_BY = 7
#: Business-day calendar for gap checks and freshness (bond-market-only holidays show up as small gaps, never blocking).
NYSE = ExchangeCalendar("XNYS")
#: A tenor's yield more than this many percentage points outside the band of its neighbouring tenors that day (beyond
#: the nearer one by more than the two neighbours differ, at either end of the curve) is a bad print, even when every
#: day's value of that tenor shares it: the recorded 2026 curves stay within 0.08 of the band.
KINK_BOUND = 1.0
#: An off-curve run of this many tenors or more at one end of the curve splits the day into two blocks (the bills ÷10,
#: or every tenor from 1Y or 2Y out keyed x2 or ÷10 with the bills genuine), and the day's file cannot say which block
#: was keyed wrong: the smaller one is not the wrong one when the slip covers most tenors. That day's whole curve is
#: held. One or two tenors at an end against a dozen on the curve are still held alone.
AMBIGUOUS_END_RUN = 3
#: A par yield moving more than this many percentage points in one day is a unit or decimal error, not a market move
#: (the largest daily move of any tenor in the recorded 2026 file is 0.16 point); one that stays (the curve keyed x2
#: or ÷10 from some day on) is held however many days share it (D-033).
YIELD_IMPLAUSIBLE_MOVE = 1.5
#: The spread between two tenors moving more than this many points in one day is tenors exchanged or a curve
#: mirrored, not a market move (the largest one-day spread move of any two tenors in the recorded 2026 file is 0.22
#: point, 4M against 30Y on 2026-07-29); every day that stays twisted against the last untwisted day is held (D-033).
SPREAD_IMPLAUSIBLE_MOVE = YIELD_IMPLAUSIBLE_MOVE
#: A twisted day with at most this many yields already held is those tenors keyed wrong, not the curve twisted.
MAX_HELD_TENORS = 2
#: A day sharing at least this many tenors with the day before, all unchanged, repeats it (see _copied_curves). A
#: copy with one tenor nudged is not told from a quiet day: on 2026-02-03 only the 7Y and 10Y moved, by 0.01 each.
COPY_MIN_TENORS = 10
#: datetime.weekday() of Saturday.
SATURDAY = 5
SUNDAY = 6
MONDAY = 0
OCTOBER = 10
#: Consecutive publication days with an identical full curve that mean the source stopped updating.
FROZEN_DAYS = 5
URL = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{year}/all"


class TreasuryAdapter(BaseAdapter):
    name: ClassVar[str] = "us_treasury"
    asset_classes = frozenset({AssetClass.RATES, AssetClass.MACRO})
    licence = public_domain("Source: U.S. Department of the Treasury, Daily Treasury Par Yield Curve Rates")
    rate_limit = RateLimit(per_second=1, per_minute=30)
    allowed_hosts = frozenset({"home.treasury.gov"})
    supported = frozenset({RequestKind.TREASURY_CURVE})
    cache_ttl_s: ClassVar[Mapping[RequestKind, int]] = {RequestKind.TREASURY_CURVE: 3600}
    params_allowed: ClassVar[Mapping[RequestKind, frozenset[str]]] = {RequestKind.TREASURY_CURVE: frozenset({"year"})}

    def _validate(self, request: DataRequest) -> None:
        year = request.params.get("year")
        if not isinstance(year, int) or isinstance(year, bool) or not MIN_YEAR <= year <= 2100:
            raise InvalidArgs("us_treasury: 'year' must be an integer year", provider=self.name)

    async def _download(self, request: DataRequest) -> RawPayload:
        year = int(request.params["year"])
        result = await self.http.get(URL.format(year=year), _params(year))
        results = [result]
        is_csv = result.body.lstrip(b"\xef\xbb\xbf").startswith(b"Date")
        if is_csv and result.body.count(b"\n") - 1 < QA_CONTEXT and year > MIN_YEAR:
            # Early in the year the file has too few days to check the latest one for bad prints: the previous
            # year's file is fetched as context (never returned).
            results.append(await self.http.get(URL.format(year=year - 1), _params(year - 1)))
        return RawPayload.from_results(results, self.ctx.clock.now())

    def _parse(self, request: DataRequest, raw: RawPayload) -> ParseResult:
        year = int(request.params["year"])
        files = [_read_file(body, expected_year=year - k) for k, body in enumerate(raw.bodies)]
        # a column named twice, unknown or out of tenor order in any file (the context year's included) is as wrong as
        # one missing from the year's
        missing_columns = files[0].missing_columns + [c for f in files for c in f.header_problems]
        rejected = sum(f.rejected for f in files)
        all_points = sorted((p for f in files for p in f.points), key=lambda p: (p.ts, p.tenor))
        # A curve is read from quotes at about 15:30 New York time: a row for a session that has not reached that
        # point at retrieval has not happened yet, and is refused like the other sources' future rows.
        future = [p for p in all_points if _quoted_at(p.ts) > raw.retrieved_at]
        if future:
            rejected += len(future)
            all_points = [p for p in all_points if _quoted_at(p.ts) <= raw.retrieved_at]
        # Treasury never quotes a curve on a Saturday or a Sunday: such a row is not a published curve (a weekend row
        # dated after a stalled feed's last day would otherwise make the response look newer than it is). Bond-market
        # holidays differ from exchange holidays (Good Friday), so only weekends are refused.
        weekend = [p for p in all_points if p.ts.weekday() >= SATURDAY]
        if weekend:
            rejected += len(weekend)
            all_points = [p for p in all_points if p.ts.weekday() < SATURDAY]
        if not files[0].points and not rejected and not missing_columns:
            raise NotFound(f"us_treasury: no curve rows for {year}", provider=self.name)
        range_check = check_range([p.yield_pct for p in all_points], lo=YIELD_RANGE[0], hi=YIELD_RANGE[1], what="yield")
        bad_prints, jumps = _bad_prints_by_tenor(all_points, exclude=set(range_check.indices))
        kinks = _kinked_tenors(all_points, exclude=set(range_check.indices))
        copies = _copied_curves(all_points)
        off_session = _off_session_days(all_points)
        held = {*range_check.indices, *bad_prints, *kinks, *copies.indices, *off_session.indices}
        # judged on every finite yield of the day: a mirrored day's far tenors are held as unconfirmed moves, and its
        # middle tenors (which barely move) must not then pass as an untwisted curve
        twisted = _twisted_days(all_points, exclude=set(range_check.indices), held=held)
        held |= set(twisted)
        gapped_days = {d for f in files for d in f.gapped}
        gapped = [i for i, p in enumerate(all_points) if p.ts in gapped_days]
        held |= set(gapped)
        points = [p for p in all_points if p.ts.year == year]  # context from the previous year is never returned
        quarantined = [p for i, p in enumerate(all_points) if i in held and p.ts.year == year]
        usable = [p for i, p in enumerate(all_points) if i not in held and p.ts.year == year]
        days = sorted({p.ts for p in all_points})
        checks: list[CheckResult] = [
            _missing_business_days(sorted({p.ts for p in points})),
            _missing_tenors(points),
            _frozen_curve(all_points, days),
            copies,
            off_session,
            CheckResult(
                "csv_header",
                passed=not missing_columns,
                blocking=True,
                detail=f"missing, repeated, unknown or misordered column(s) {missing_columns}"
                if missing_columns
                else "expected columns present",
            ),
            *(check_provider_order(f.raw_dates, descending=True) for f in files),  # newest day first in each file
            check_duplicates([(p.ts, p.tenor) for p in points]),
            range_check,
            CheckResult(
                "outliers",
                passed=not bad_prints,
                blocking=False,
                detail=f"{len(bad_prints)} bad print(s) or unconfirmed extreme move(s) quarantined"
                if bad_prints
                else "ok",
                indices=tuple(bad_prints),
            ),
            CheckResult(
                "curve_shape",
                passed=not kinks,
                blocking=False,
                detail=f"{len(kinks)} yield(s) off the curve of their neighbouring tenors quarantined"
                if kinks
                else "ok",
                indices=tuple(kinks),
            ),
            CheckResult(
                "curve_twist",
                passed=not twisted,
                blocking=False,
                detail=f"{len(twisted)} yield(s) of days whose spread between two tenors moved more than "
                f"{SPREAD_IMPLAUSIBLE_MOVE} points from the last untwisted day quarantined"
                if twisted
                else "ok",
                indices=tuple(twisted),
            ),
            CheckResult(
                "gapped_rows",
                passed=not gapped,
                blocking=False,
                detail=f"{len(gapped_days)} day(s) with a tenor left blank that the days beside them carry, or read "
                f"one cell along: their columns may have moved, {len(gapped)} yield(s) quarantined"
                if gapped
                else "ok",
                indices=tuple(gapped),
            ),
            CheckResult(
                "large_moves",
                passed=not jumps,
                blocking=False,
                detail=f"{len(jumps)} confirmed extreme move(s) kept for review" if jumps else "ok",
                indices=tuple(jumps),
            ),
        ]
        quality = with_schema_rejections(
            DataQualityReport(f"treasury:{year}", tuple(checks), tuple(sorted(held)), len(all_points)), rejected
        )
        # The newest day with a full core curve; if none is complete, the newest usable day (never "no date").
        as_of = _latest_full_curve(usable) or (usable[-1].ts if usable else None)
        notes = [f"Quality checks used {len(days)} days of context."]
        spec: FreshnessSpec | None = FreshnessSpec(DataType.DAILY_BAR, NYSE)
        if year < raw.retrieved_at.year:
            spec = None  # a past year's file is history, not "latest data": freshness does not apply
            notes.append(f"Historical year {year}; freshness not applicable.")
        return ParseResult(
            tuple(usable),
            quality,
            as_of,
            spec,
            source_tz="America/New_York",
            quarantined=tuple(quarantined),
            notes=tuple(notes),
        )

    @staticmethod
    def recording_plan() -> list[DataRequest]:
        return [DataRequest(kind=RequestKind.TREASURY_CURVE, params={"year": 2026})]


_NEW_YORK = ZoneInfo("America/New_York")
#: New York time of the quotes a day's par-yield curve is read from.
CURVE_QUOTE_TIME = time(15, 30)


def _quoted_at(ts: datetime) -> datetime:
    return datetime.combine(ts.date(), CURVE_QUOTE_TIME, tzinfo=_NEW_YORK)


@dataclass
class _File:
    points: list[TreasuryYieldPoint] = field(default_factory=list)
    raw_dates: list[datetime] = field(default_factory=list)
    missing_columns: list[str] = field(default_factory=list)
    header_problems: list[str] = field(default_factory=list)
    rejected: int = 0
    #: days whose row may have moved along (a blank, or a run sitting on its neighbours' yields): see _moved_days
    gapped: set[datetime] = field(default_factory=set)


REPEATED = "(repeated)"


def _params(year: int) -> dict[str, str | int]:
    return {"type": "daily_treasury_yield_curve", "field_tdr_date_value": year, "page": "", "_format": "csv"}


def _read_file(body: bytes, *, expected_year: int) -> _File:
    reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig")))
    header = [h.strip() for h in reader.fieldnames or []]
    # rows are read by the names as checked (round 66: "5 Yr " passed the check stripped and was then read raw, so the
    # 5Y was missing on every day with no warning)
    reader.fieldnames = header
    if "Date" not in header:
        # Not the yield-curve CSV at all (e.g. an HTML maintenance page with HTTP 200): an outage, which the pipeline
        # counts against the circuit breaker; a required tenor column missing, or any column named twice, unknown or
        # out of tenor order, is schema drift (csv_header check).
        raise ProviderDown("us_treasury: malformed response (no CSV header with a Date column)", provider="us_treasury")
    # csv.DictReader keeps the last of two columns of one name: a tenor's column headed as its neighbour's served the
    # neighbour's yields under the tenor (round 65: 7 Yr headed "5 Yr" served 5.02 as the 5Y for 4.94); no genuine
    # file names a column twice
    repeated = sorted({h for h in header if header.count(h) > 1})
    # a column renamed to a name no Treasury file carries (round 66: "5 Yr" as "5 Year" and "7 Yr" as "5 Yr" served the
    # 7Y as the 5Y without a repeated name), or two exchanged (their order then breaks the files' tenor order)
    unknown = [h for h in header if h and h != "Date" and h not in COLUMNS]
    known = [h for h in header if h in COLUMNS]
    misordered = known != sorted(known, key=list(COLUMNS).index)
    out = _File(
        missing_columns=[c for c in REQUIRED_COLUMNS if c not in header],
        header_problems=[f"{h} {REPEATED}" for h in repeated]
        + [f"{h} (unknown)" for h in unknown]
        + (["tenor columns out of order"] if misordered else []),
    )
    rows = list(reader)
    if rows and not _complete_row(rows[-1]):
        # the body was cut off mid-row: its last fields are missing, or a number stops short ("4." for 4.45); a
        # malformed row elsewhere is a rejected row
        raise ProviderDown("us_treasury: truncated response (incomplete last row)", provider="us_treasury")
    cells: list[tuple[datetime, list[float | None]]] = []  # each day read: its yields in column order, blanks None
    for row in rows:
        if not _complete_row(row):
            # a row one field short or long anywhere in the file shifts its tenors onto their neighbours (round 73:
            # an empty cell after the date served the 2Y as 4.46 for 4.74, the 20Y as 5.09 for 5.47, fresh); every
            # one of the 201 rows of the 2026 file has the header's 15 fields
            out.rejected += 1
            continue
        try:
            ts = datetime.strptime(row["Date"], "%m/%d/%Y").replace(tzinfo=UTC)
        except (KeyError, TypeError, ValueError):
            out.rejected += 1
            continue
        out.raw_dates.append(ts)
        if ts.year != expected_year:
            out.rejected += 1  # a row from another year in this year's file: the response is not what we asked for
            continue
        curve: list[float | None] = []
        for column, tenor in COLUMNS.items():
            if column not in row:
                continue
            value = (row.get(column) or "").strip()
            if not value:
                curve.append(None)  # tenor not published that day (e.g. 4M before 2022)
                continue
            try:
                out.points.append(TreasuryYieldPoint(ts=ts, tenor=tenor, yield_pct=float(value)))
                curve.append(float(value))
            except ValueError:
                out.rejected += 1
                curve.append(None)
        cells.append((ts, curve))
    out.gapped = _moved_days(cells)
    first = min((d for d in out.raw_dates if d.year == expected_year), default=None)
    if first is not None and first > datetime(expected_year, 1, FIRST_SESSION_BY, tzinfo=UTC):
        # newest day first: a body cut off between rows loses the year's oldest days, so it starts after January's
        # first session (the gap check sees only the requested window)
        raise ProviderDown(
            f"us_treasury: truncated response ({expected_year} file starts {first:%m/%d})", provider="us_treasury"
        )
    return out


#: Reach, in days each way, of the days a row is judged against: a run of up to this many days moved alike is judged
#: by the clean day beyond it, and a longer one from its ends inward (see _moved_days).
SHIFT_REACH = 5
#: A row moved along by up to this many cells.
SHIFT_MAX_CELLS = 2
#: A run of tenors to the row's end, each nearer its neighbour's yield on a day around it than its own (after a
#: blank, which no genuine 2026 row carries mid-curve, a run of 2).
SHIFT_MIN_RUN = 3
SHIFT_MIN_RUN_AFTER_BLANK = 2
#: ... by at least this factor on average: on the 201 days of the 2026 file, judged against each of the 5 days either
#: side, no genuine run with a repeated cell at its edge comes near it (the nearest is a factor 1.03 at a day's
#: distance).
SHIFT_RATIO = 2.0
#: ... and off its own tenor by at least this much on average (a flat stretch of curve moved along changes nothing).
SHIFT_FLOOR = 0.03

Seam = tuple[str, int, int]


def _moved_days(days: list[tuple[datetime, list[float | None]]]) -> set[datetime]:
    """Days (newest first) whose row's cells may have moved along, held whole. A row moved along by one or two cells
    keeps its field count with a filler where the move starts (a blank, or a cell repeated) and the last cells
    dropped, or drops cells and fills its end; its later yields then sit on their neighbours' yields of the days
    around it (rounds 73 to 75: up to 13 of 14 tenors served wrong, fresh, on one day or several in a row, the 20Y as
    5.12 for 5.47). A day is held when (a) a run of its tenors from a filler to the row's end (or up to a filled end)
    is at least `SHIFT_RATIO` times nearer its neighbours' yields than its own on a day within `SHIFT_REACH`, or (b)
    it leaves blank a tenor that a day within reach on each side carries (on a day within reach of the file's newest
    or oldest end, one side), as a tenor starts or stops for good; and (c) a day beside a held one with the same
    filler is held too, so a run of days moved alike is held from a clean day at either end; and (d) a row moved with
    any other filler is judged by `_moved_any_days`, against the days within `ANY_FILL_REACH`. Measured on the 2026
    file: 0 of 201 genuine days held; of 21,276 seeded days (right and left, one and two cells, blank and repeated
    fillers, runs of 1 to 40 days) 20,628 held, the rest two blanks at the 20Y in runs of 10 or 40 days, which look
    like a tenor starting or stopping; with any other filler, all of 3,780 in runs of one to three days (D-039).
    Only a run to the row's end is judged: a block of tenors inside the row moved along, the tenors after it genuine,
    is not told apart from a genuine twist of the curve (round 77, a stated limit in D-039)."""
    bad = _bad_print_cells(days)
    raw = _moved_indices(days)
    if not bad:
        return {days[i][0] for i in raw}
    printed = {i for i, _ in bad}
    smoothed = _moved_indices(_without_bad_prints(days, bad))
    return {days[i][0] for i in (raw & printed) | (smoothed - printed)}


def _moved_indices(days: list[tuple[datetime, list[float | None]]]) -> set[int]:
    """The positions of the days `_moved_days` holds, judged on the values given."""
    held: dict[int, set[Seam]] = {}
    moved_any = _moved_any_days([values for _, values in days])
    for i, (_, values) in enumerate(days):
        seams = _seams_against(values, [days[j][1] for j in _around(i, len(days))])
        blanks = _lone_blanks(days, i)
        if i in moved_any:
            seams.add(("any", 0, 0))  # no filler to match a neighbour by
        if seams or blanks:
            held[i] = seams | {("blank", t, 0) for t in blanks}
    grown = True
    while grown:
        grown = False
        for i in list(held):
            for j in (i - 1, i + 1):
                if 0 <= j < len(days):
                    same = (_fillers(days[j][1]) & held[i]) - held.get(j, set())
                    if same:  # also into a day another rule held, so the filler passes on through it
                        held[j] = held.get(j, set()) | same
                        grown = True
    return set(held)


#: A run of up to `PRINT_RUN` days of one tenor this many points off both the day before it and the day after, in one
#: direction, is a bad print: on the 2026 file no genuine run of one to three days sits more than 0.09 off both sides
#: (the largest daily move is 0.16), and round 86 found a 0.5-point one-day print served (the 3Y of 09/21 as 5.32 for
#: 4.82) where the robust z-score of daily changes left about 0.5 to 0.6 unflagged.
PRINT_BOUND = 0.3
PRINT_RUN = 3


def _excursions(levels: list[float]) -> set[int]:
    """Positions of the runs of up to `PRINT_RUN` levels each at least `PRINT_BOUND` off both the level before the run
    and the level after it, all in one direction (consecutive levels are consecutive days)."""
    out: set[int] = set()
    for run in range(1, PRINT_RUN + 1):
        for i in range(1, len(levels) - run):
            before, after, mid = levels[i - 1], levels[i + run], levels[i : i + run]
            up = min(min(m - before, m - after) for m in mid)
            down = min(min(before - m, after - m) for m in mid)
            if round(max(up, down), 6) >= PRINT_BOUND:  # yields are in hundredths: 4.58 - 4.28 is 0.2999...98
                out.update(range(i, i + run))
    return out


def _bad_print_cells(days: list[tuple[datetime, list[float | None]]]) -> set[tuple[int, int]]:
    """(day, tenor) positions of the cells the price rule holds (a bad print, an unconfirmed or a shifted move, or an
    excursion), each tenor scanned in date order."""
    out: set[tuple[int, int]] = set()
    for k in range(max((len(values) for _, values in days), default=0)):
        idx = [i for i in reversed(range(len(days))) if k < len(days[i][1]) and days[i][1][k] is not None]
        series = [v for i in idx if (v := days[i][1][k]) is not None]
        scan = scan_spikes(series, implausible=YIELD_IMPLAUSIBLE_MOVE)
        flagged = {*scan.bad_prints, *scan.unconfirmed, *scan.shifted, *_excursions(series)}
        out.update((idx[j], k) for j in flagged)
    return out


def _without_bad_prints(
    days: list[tuple[datetime, list[float | None]]], bad: set[tuple[int, int]]
) -> list[tuple[datetime, list[float | None]]]:
    """The days with each cell the price rule holds read as its tenor's yield interpolated between the nearest days
    either side whose cell it does not hold (at the newest end, as the last such day before it; on a tenor's oldest
    day as itself). A day carrying such a cell is judged on its own values (`_moved_days`); the days around it are
    judged against it read so. Rounds 84 to 86: one
    or two tenors x2 on the newest day refused the file as stale, and a print of one or two cells mid-year (the 20Y of
    03/17 at 4.21 for 4.81; the 7Y and 10Y of 03/31 each 0.6 high) held up to five genuine days whole, as the curve's
    genuine moves about them read as moved rows against the bad cells."""
    out = [(ts, list(values)) for ts, values in days]
    for i, k in bad:
        older = next((j for j in range(i + 1, len(days)) if _clean(days, bad, j, k)), None)
        newer = next((j for j in range(i - 1, -1, -1) if _clean(days, bad, j, k)), None)
        v0 = days[older][1][k] if older is not None else None
        v1 = days[newer][1][k] if newer is not None else None
        if older is not None and newer is not None and v0 is not None and v1 is not None:
            out[i][1][k] = v0 + (v1 - v0) * (older - i) / (older - newer)
        elif newer is None and v0 is not None:
            out[i][1][k] = v0  # the newest days: unconfirmed, so read as the last clean day before them
        # a tenor's oldest day keeps its own value: flagged only as no older day confirms it, it can be the genuine
        # side of a moved run beside it (a run of 10 days moved next to 01/02/2026 then read as unmoved)
    return out


def _clean(days: list[tuple[datetime, list[float | None]]], bad: set[tuple[int, int]], j: int, k: int) -> bool:
    return k < len(days[j][1]) and days[j][1][k] is not None and (j, k) not in bad


def _around(i: int, count: int, reach: int = SHIFT_REACH) -> list[int]:
    return [j for d in range(1, reach + 1) for j in (i + d, i - d) if 0 <= j < count]


#: A row moved along with any filler where the move starts, or at its end (round 76: the midpoint of the neighbours,
#: the day before's value, a nudged cell or an extrapolated end: 13 of 14 tenors served wrong, fresh) is judged
#: against the days within this many either way ...
ANY_FILL_REACH = 3
#: ... its moved run at least this many times nearer its neighbours' yields than its own. On the 201 days of 2026 the
#: nearest genuine run comes to a factor 1.96 within three days (3.13 within five, on the late-September move, so the
#: reach stays at three).
ANY_FILL_RATIO = 3.0


#: ... and a day agrees with another when no run is even this many times nearer the other's neighbours than its own.
ANY_FILL_AGREE = 2.0


def _moved_any_days(days: list[list[float | None]]) -> set[int]:
    """Days whose row sits on its neighbours' yields of a day within `ANY_FILL_REACH` by `ANY_FILL_RATIO` or more
    (`_along_ratio`). A clean day beside a moved one reads as moved against it too, so a day is taken as moved when it
    reads so against more days around it than it agrees with, and so is a day beside one taken so that agrees with it
    and reads as moved against any day; then any other day reading as moved against a day not taken so is held too (a
    run of days that agrees with the days on one side and not the other cannot be told apart from them). On the 201
    days of 2026 none is held; of 3,780 seeded days in runs of one to three (five fillers, one and two cells) all are,
    with about two clean days beside the run; of runs of 6 and 10 days, 231 of 3,780 and 1,412 of 6,300 are served,
    as the run's days agree with each other (D-039)."""
    count = len(days)
    ratio = {(i, j): _along_ratio(days[i], days[j]) for i in range(count) for j in _around(i, count, ANY_FILL_REACH)}
    moved = {i: {j for j in _around(i, count, ANY_FILL_REACH) if ratio[i, j] >= ANY_FILL_RATIO} for i in range(count)}
    agree = {i: {j for j in _around(i, count, ANY_FILL_REACH) if ratio[i, j] < ANY_FILL_AGREE} for i in range(count)}
    taken = {i for i in range(count) if len(moved[i]) > len(agree[i])}
    grown = True
    while grown:
        grown = False
        for i in list(taken):
            for j in (i - 1, i + 1):
                if 0 <= j < count and j not in taken and moved[j] and i in agree[j] and j in agree[i]:
                    taken.add(j)
                    grown = True
    return taken | {i for i in range(count) if moved[i] - taken}


def _along_ratio(values: list[float | None], ref: list[float | None]) -> float:
    """The most times nearer a run of `values` to the end of the row (right: after any one or two filler cells; left:
    up to any one or two filled at the end) sits to `ref`'s neighbouring yields than to its own, over runs of at least
    `SHIFT_MIN_RUN` tenors at least `SHIFT_FLOOR` off their own."""
    n = len(values)
    if len(ref) != n:
        return 0.0
    best = 0.0
    for s in range(1, SHIFT_MAX_CELLS + 1):
        # right: cells k >= p + s came from k - s; left: cells q <= k < n - s came from k + s. Each run is a suffix
        # of its range, so suffix sums give every start at once.
        for starts, cells, source in (
            (range(1 + s, n - SHIFT_MIN_RUN + 1), range(s, n), -s),
            (range(n - s - SHIFT_MIN_RUN + 1), range(n - s), s),
        ):
            own_sum = along_sum = 0.0
            valid = 0
            worst = (0.0, 0.0)
            suffix: dict[int, tuple[float, float, int, tuple[float, float]]] = {}
            for k in reversed(cells):
                v, r, a = values[k], ref[k], ref[k + source]
                if v is not None and r is not None and a is not None:
                    own_sum += abs(v - r)
                    along_sum += abs(v - a)
                    valid += 1
                    worst = max(worst, (abs(v - r), abs(v - a)))
                suffix[k] = (own_sum, along_sum, valid, worst)
            for start in starts:
                own_total, along_total, count, (worst_own, worst_along) = suffix[start]
                if count < SHIFT_MIN_RUN:
                    continue
                best = max(
                    best,
                    min(
                        _run_ratio(own_total, along_total, count),
                        _run_ratio(own_total - worst_own, along_total - worst_along, count - 1),
                    ),
                )
    return best


def _run_ratio(own_total: float, along_total: float, count: int) -> float:
    """How many times nearer a run sits to its neighbours' yields than its own (0 when it is not off its own). A run
    is read with and without its cell farthest off its own tenor, and must read as moved both ways: one bad print on
    a day made every day beside it read as moved against that day, held whole, and refused the file as stale
    (round 84: the 2Y x2 on the newest day; a moved row moves every cell of its run)."""
    own, along = own_total / count, along_total / count
    if own < SHIFT_FLOOR:
        return 0.0
    return own / along if along > 0 else float("inf")


def _runs(values: list[float | None]) -> list[tuple[Seam, list[tuple[int, int]]]]:
    """Each filler of the row with the run of cells it moved: (cell, the neighbour it came from)."""
    n = len(values)
    out: list[tuple[Seam, list[tuple[int, int]]]] = []
    for s in range(1, SHIFT_MAX_CELLS + 1):
        for p in range(1, n - 2):
            before, fill = values[p - 1], values[p : p + s]
            if before is not None and len(fill) == s and all(c is None or c == before for c in fill):
                out.append((("right", s, p), [(k, k - s) for k in range(p + s - 1, n) if values[k] is not None]))
        end = values[n - s - 1] if n > s else None
        if end is not None and all(c is None or c == end for c in values[n - s :]):
            out += [
                (("left", s, 0), [(k, k + s) for k in range(q, n - s) if values[k] is not None])
                for q in range(n - s - 2)
            ]
    return out


def _fillers(values: list[float | None]) -> set[Seam]:
    return {seam for seam, _ in _runs(values)} | {("blank", t, 0) for t, v in enumerate(values) if v is None}


def _seams_against(values: list[float | None], references: list[list[float | None]]) -> set[Seam]:
    least = SHIFT_MIN_RUN_AFTER_BLANK if None in values else SHIFT_MIN_RUN
    out: set[Seam] = set()
    for seam, run in _runs(values):
        for ref in references:
            if len(ref) != len(values):
                continue
            pairs = [
                (v, r, a)
                for v, r, a in ((values[k], ref[k], ref[m]) for k, m in run)
                if v is not None and r is not None and a is not None
            ]
            if len(pairs) < least:
                continue
            kept = sorted(pairs, key=lambda p: abs(p[0] - p[1]))[:-1]  # read without its worst cell too (_run_ratio)
            if all(_run_ratio(*_run_sums(run_pairs), len(run_pairs)) >= SHIFT_RATIO for run_pairs in (pairs, kept)):
                out.add(seam)
                break
    return out


def _run_sums(pairs: list[tuple[float, float, float]]) -> tuple[float, float]:
    return sum(abs(v - r) for v, r, _ in pairs), sum(abs(v - a) for v, _, a in pairs)


def _lone_blanks(days: list[tuple[datetime, list[float | None]]], i: int) -> set[int]:
    """The tenors day i leaves blank that the days within reach carry on each side (one side near a file's end)."""
    values, n = days[i][1], len(days)
    out: set[int] = set()
    for t, v in enumerate(values):
        if v is not None:
            continue
        older = any(
            t < len(days[j][1]) and days[j][1][t] is not None for j in range(i + 1, min(n, i + 1 + SHIFT_REACH))
        )
        newer = any(t < len(days[j][1]) and days[j][1][t] is not None for j in range(max(0, i - SHIFT_REACH), i))
        if (older and newer) or (older and i < SHIFT_REACH) or (newer and n - 1 - i < SHIFT_REACH):
            out.add(t)
    return out


def _complete_row(row: Mapping[str | None, object]) -> bool:
    """Every column present (no short row, no spill-over) and the last field a whole published value or empty."""
    if None in row or any(v is None for v in row.values()):
        return False
    last = str(list(row.values())[-1]).strip()
    return not last or bool(_YIELD_TEXT.match(last))


def _missing_tenors(points: list[TreasuryYieldPoint]) -> CheckResult:
    """The newest day without a core tenor the day before carried: the response is dated by the newest full curve
    (and so labelled stale), and this says why (round 38: no warning named the missing tenors)."""
    core = {COLUMNS[c] for c in REQUIRED_COLUMNS if c in COLUMNS}
    by_day: dict[datetime, set[str]] = {}
    for p in points:
        by_day.setdefault(p.ts, set()).add(p.tenor)
    days = sorted(by_day)
    gone = sorted((core & by_day[days[-2]]) - by_day[days[-1]]) if len(days) >= 2 else []
    return CheckResult(
        "missing_tenors",
        passed=not gone,
        blocking=False,
        detail=f"newest day {days[-1].date().isoformat()} lacks tenor(s) {', '.join(gone)}" if gone else "ok",
    )


def _latest_full_curve(points: list[TreasuryYieldPoint]) -> datetime | None:
    """Newest day on which every core tenor has a usable value (a day with one tenor held is not a current curve)."""
    core = {COLUMNS[c] for c in REQUIRED_COLUMNS if c in COLUMNS}
    by_day: dict[datetime, set[str]] = {}
    for p in points:
        by_day.setdefault(p.ts, set()).add(p.tenor)
    full = [d for d, tenors in by_day.items() if core <= tenors]
    return max(full) if full else None


def _bad_prints_by_tenor(points: list[TreasuryYieldPoint], *, exclude: set[int]) -> tuple[list[int], list[int]]:
    """Per tenor in date order: (quarantine, confirmed extreme moves).

    Par yields are daily market prices, so the price rule applies (D-031): a jump that comes straight back is a bad
    print, and an extreme move on the latest days is held until later days confirm it. A run of up to three days
    `PRINT_BOUND` off both days around it is a bad print too, however the day-to-day changes are spread (round 86).
    """
    by_tenor: dict[str, list[int]] = {}
    for i, p in enumerate(points):
        if i not in exclude:
            by_tenor.setdefault(p.tenor, []).append(i)
    flagged: list[int] = []
    jumps: list[int] = []
    for idx in by_tenor.values():
        levels = [points[i].yield_pct for i in idx]
        scan = scan_spikes(levels, implausible=YIELD_IMPLAUSIBLE_MOVE)
        flagged.extend(idx[j] for j in {*scan.bad_prints, *scan.unconfirmed, *scan.shifted, *_excursions(levels)})
        jumps.extend(idx[j] for j in scan.jumps)
    return sorted(flagged), sorted(jumps)


def _twisted_days(points: list[TreasuryYieldPoint], *, exclude: set[int], held: set[int]) -> list[int]:
    """Every yield of each day whose spread between some two tenors differs by more than SPREAD_IMPLAUSIBLE_MOVE from
    the same spread on the last day before it that is not twisted: tenors far apart exchanged, or the curve mirrored,
    from that day on (round 46: the newest three days mirrored, 1M 5.42 for 4.10 and 30Y 4.10 for 5.42, were served
    fresh; each tenor's own move stayed under YIELD_IMPLAUSIBLE_MOVE and the mirrored curve is smooth). A day is
    judged on every finite yield; when at most MAX_HELD_TENORS of them are already held (a tenor or two keyed in the
    wrong unit) and the rest are not twisted, only those stay held."""
    by_day: dict[datetime, dict[str, int]] = {}
    for i, p in enumerate(points):
        if i not in exclude:
            by_day.setdefault(p.ts, {})[p.tenor] = i
    out: list[int] = []
    reference: dict[str, float] | None = None
    for day in sorted(by_day):
        curve = {tenor: points[i].yield_pct for tenor, i in by_day[day].items()}
        kept = {tenor: v for tenor, v in curve.items() if by_day[day][tenor] not in held}
        keyed_wrong = len(curve) - len(kept) <= MAX_HELD_TENORS and _twist(kept, reference or kept) <= (
            SPREAD_IMPLAUSIBLE_MOVE
        )
        if reference is not None and _twist(curve, reference) > SPREAD_IMPLAUSIBLE_MOVE and not keyed_wrong:
            out.extend(by_day[day].values())
            continue
        reference = kept
    return sorted(out)


def _twist(curve: Mapping[str, float], reference: Mapping[str, float]) -> float:
    """The largest change, from the reference day, of the spread between two tenors both days quote."""
    moves = [curve[t] - reference[t] for t in set(curve) & set(reference)]
    return max(moves) - min(moves) if moves else 0.0


def _kinked_tenors(points: list[TreasuryYieldPoint], *, exclude: set[int]) -> list[int]:
    """Per day, yields off the curve the tenors around them draw (KINK_BOUND): a run of adjacent tenors (one or more)
    all on one side of the band of the tenors either side of the run, or, at either end, all farther from the nearest
    tenor beyond the run than that one and the next differ by. Adjacent tenors keyed in the wrong unit together
    (7Y and 10Y x2, the bills ÷10) would vouch for each other against their immediate neighbours alone."""
    order = {tenor: k for k, tenor in enumerate(COLUMNS.values())}
    by_day: dict[datetime, list[int]] = {}
    for i, p in enumerate(points):
        if i not in exclude and p.tenor in order:
            by_day.setdefault(p.ts, []).append(i)
    out: set[int] = set()
    for idx in by_day.values():
        curve = sorted(idx, key=lambda i: order[points[i].tenor])
        values = [points[i].yield_pct for i in curve]
        off_curve: set[int] = set()  # positions in this day's curve
        for size in range(1, len(values)):  # the smallest runs first: a run is judged by tenors that are on the curve
            for lo in range(len(values) - size + 1):
                hi = lo + size - 1
                refs = _run_references(len(values), lo, hi)
                if not refs or off_curve & {*range(lo, hi + 1), *refs}:
                    continue
                offs = _run_offsets(values, lo, hi, refs)
                if all(o > KINK_BOUND for o in offs) or all(o < -KINK_BOUND for o in offs):
                    off_curve.update(range(lo, hi + 1))
        if _end_run(off_curve, len(values)) >= AMBIGUOUS_END_RUN:
            off_curve = set(range(len(values)))  # two blocks of the curve disagree: neither vouches for the other
        out.update(curve[k] for k in off_curve)
    return sorted(out)


def _end_run(positions: set[int], count: int) -> int:
    """The longest run of the given curve positions that starts at either end of a curve of ``count`` tenors."""
    head = next((k for k in range(count) if k not in positions), count)
    tail = next((k for k in range(count) if count - 1 - k not in positions), count)
    return max(head, tail)


def _run_references(count: int, lo: int, hi: int) -> tuple[int, int] | None:
    """The tenors a run of positions lo..hi is judged by: the one either side, or at an end the two nearest beyond it
    (None when too few tenors lie outside)."""
    if lo > 0 and hi < count - 1:
        return lo - 1, hi + 1
    if lo == 0 and hi <= count - 3:
        return hi + 1, hi + 2
    if hi == count - 1 and lo >= 2:
        return lo - 1, lo - 2
    return None


def _run_offsets(values: list[float], lo: int, hi: int, refs: tuple[int, int]) -> list[float]:
    """Signed distances of values[lo..hi] from the curve their reference tenors draw: outside the band of the tenors
    either side, or at an end beyond the nearest one by more than the two nearest differ by."""
    run = values[lo : hi + 1]
    a, b = values[refs[0]], values[refs[1]]
    if lo > 0 and hi < len(values) - 1:
        return [v - max(a, b) if v > max(a, b) else v - min(a, b) if v < min(a, b) else 0.0 for v in run]
    spread = abs(a - b)
    return [math.copysign(max(abs(v - a) - spread, 0.0), v - a) for v in run]


def _missing_business_days(days: list[datetime]) -> CheckResult:
    """Business days without a curve between the first and last published day (blocking above 5%)."""
    if len(days) < 2:
        return CheckResult("calendar_gaps", passed=True, blocking=False, detail="fewer than two days")
    have = {d.date() for d in days}
    expected = [days[0].date()]
    while True:
        nxt = NYSE.closes_after(expected[-1], 1)[0].date()
        if nxt > days[-1].date():
            break
        expected.append(nxt)
    expected = [d for d in expected if not _bond_market_holiday(d)]
    missing = [d for d in expected if d not in have]
    fraction = len(missing) / len(expected)
    detail = f"{len(missing)} of {len(expected)} NYSE business days without a curve"
    if missing:
        detail += f" (e.g. {', '.join(d.isoformat() for d in missing[:5])}; bond-market holidays differ from NYSE)"
    return CheckResult("calendar_gaps", passed=not missing, blocking=fraction > MAX_GAP_FRACTION, detail=detail)


def _good_friday(year: int) -> date:
    """Good Friday of a Gregorian year (Easter by the anonymous Gregorian algorithm, less two days)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 19 * l_) // 433
    month = (h + l_ - 7 * m + 90) // 25
    day = (h + l_ - 7 * m + 33 * month + 19) % 32
    return date(year, month, day) - timedelta(days=2)


def _off_session_days(points: list[TreasuryYieldPoint]) -> CheckResult:
    """Weekday rows dated a day the exchanges are closed for a holiday (Labor Day, Thanksgiving), which the bond market
    also observes: not a published curve, so held (not refused: the bond market opens on Good Friday, kept, and on some
    unscheduled exchange closures)."""
    held: list[int] = []
    days: set[date] = set()
    for i, p in enumerate(points):
        day = p.ts.date()
        if (
            day.weekday() < SATURDAY
            and day != _good_friday(day.year)
            and (_bond_market_holiday(day) or not _is_session(day))
        ):
            held.append(i)
            days.add(day)
    if held:
        detail = (
            f"{len(held)} yield(s) dated on an exchange holiday quarantined ({', '.join(sorted(map(str, days))[:5])})"
        )
        return CheckResult("off_session", passed=False, blocking=False, detail=detail, indices=tuple(held))
    return CheckResult("off_session", passed=True, blocking=False, detail="ok")


def _bond_market_holiday(day: date) -> bool:
    """Columbus Day (the second Monday of October) and Veterans Day (11 November, a Sunday's observed on the Monday):
    the bond market and the Federal Reserve close while the exchanges open, and Treasury publishes no curve (the
    recorded 2026 file has no row for 2026-10-12; round 63: a curve made up for it was served fresh and cleared the
    gap warning). Veterans Day on a Saturday closes nothing."""
    if day.month == OCTOBER and day.weekday() == MONDAY and 8 <= day.day <= 14:
        return True
    veterans = date(day.year, 11, 11)
    observed = veterans + timedelta(days=1) if veterans.weekday() == SUNDAY else veterans
    return day == observed and observed.weekday() < SATURDAY


def _is_session(day: date) -> bool:
    return NYSE.closes_after(day - timedelta(days=1), 1)[0].date() == day


def _copied_curves(points: list[TreasuryYieldPoint]) -> CheckResult:
    """Days whose curve repeats an earlier publication day in every tenor (of at least COPY_MIN_TENORS compared): a
    copy carried forward, or an older curve replayed as new, not a day's quotes (of the 20,100 pairs of days in the
    recorded 2026 file, none share more than 12 of their 14 tenors). Every tenor is compared, held ones too: leaving
    held tenors out would make a quiet day whose only movers were held (2026-02-03 moved only the 7Y and 10Y) look like
    a copy. Every point of such a day is held, and of the day it repeats: neither can be told for the genuine one
    (round 69: an earlier day overwritten with a later day's curve was served, the genuine day held)."""
    curves: dict[datetime, dict[str, float]] = {}
    index: dict[datetime, list[int]] = {}
    for i, p in enumerate(points):
        index.setdefault(p.ts, []).append(i)
        curves.setdefault(p.ts, {})[p.tenor] = p.yield_pct
    days = sorted(curves)
    copies: set[datetime] = set()
    for n, day in enumerate(days):
        for before in days[:n]:
            shared = curves[day].keys() & curves[before].keys()
            if len(shared) >= COPY_MIN_TENORS and all(curves[day][t] == curves[before][t] for t in shared):
                copies |= {day, before}
    held = tuple(sorted(i for d in copies for i in index[d]))
    if held:
        detail = f"{len(copies)} day(s) sharing one curve quarantined"
        return CheckResult("copied_rows", passed=False, blocking=False, detail=detail, indices=held)
    return CheckResult("copied_rows", passed=True, blocking=False, detail="ok")


def _frozen_curve(points: list[TreasuryYieldPoint], days: list[datetime]) -> CheckResult:
    """The whole curve unchanged for the last FROZEN_DAYS publication days: the feed stopped updating."""
    curves: dict[datetime, tuple[tuple[str, float], ...]] = {}
    for p in points:
        curves.setdefault(p.ts, ())
        curves[p.ts] = (*curves[p.ts], (p.tenor, p.yield_pct))
    tail = [curves[d] for d in days[-FROZEN_DAYS:]]
    frozen = len(tail) == FROZEN_DAYS and all(c == tail[0] for c in tail)
    return CheckResult(
        "stale_quotes",
        passed=not frozen,
        blocking=True,
        detail=f"identical curve on the last {FROZEN_DAYS} days" if frozen else "ok",
    )
