"""CFTC Commitments of Traders via the public Socrata API (keyless; PROMPT §5.2).

Report families: legacy, disaggregated and Traders in Financial Futures (TFF), each futures-only or futures-and-
options combined. Dataset IDs live in ``config/providers.yaml``-style constants below and are verified by the
recording workflow (docs/vendor-notes/cftc.md). Positions are as of the report date (a Tuesday); the CFTC
publishes them the following Friday — freshness is judged on the report date.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, ClassVar, Literal, cast

from rd_core import jsonio
from rd_data.adapters.base import (
    EARLY_RELEASE_TOLERANCE,
    BaseAdapter,
    DataRequest,
    FreshnessSpec,
    ParseResult,
    RawPayload,
    RequestKind,
    as_float,
    require_param,
)
from rd_data.errors import DataQualityError, InvalidArgs, NotFound, ProviderDown
from rd_data.licence import public_domain
from rd_data.quality import (
    QA_CONTEXT,
    CheckResult,
    DataQualityReport,
    check_cadence,
    check_copied_rows,
    check_near_copies,
    check_open_interest_moves,
    check_positioning,
    check_provider_order,
    with_schema_rejections,
)
from rd_data.resilience import RateLimit
from rd_data.schemas import AssetClass, DataType, PositionCounts, PositioningReport

ReportType = Literal["legacy", "disaggregated", "tff"]

#: Socrata dataset identifiers: (report type, futures_only) -> dataset id.
DATASETS: Mapping[tuple[ReportType, bool], str] = {
    ("legacy", True): "6dca-aqww",
    ("legacy", False): "jun7-fc8e",
    ("disaggregated", True): "72hh-3qpy",
    ("disaggregated", False): "kh3c-gbw2",
    ("tff", True): "gpe5-46if",
    ("tff", False): "yw9f-hn96",
}

#: category -> (long field, short field, spreading field or None); alternatives cover known CFTC column quirks.
FIELDS: Mapping[ReportType, Mapping[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...] | None]]] = {
    "legacy": {
        "noncommercial": (
            ("noncomm_positions_long_all",),
            ("noncomm_positions_short_all",),
            ("noncomm_postions_spread_all", "noncomm_positions_spread_all"),
        ),
        "commercial": (("comm_positions_long_all",), ("comm_positions_short_all",), None),
        "nonreportable": (("nonrept_positions_long_all",), ("nonrept_positions_short_all",), None),
    },
    "disaggregated": {
        "producer_merchant": (
            ("prod_merc_positions_long", "prod_merc_positions_long_all"),
            ("prod_merc_positions_short", "prod_merc_positions_short_all"),
            None,
        ),
        "swap_dealers": (
            ("swap_positions_long_all",),
            ("swap__positions_short_all", "swap_positions_short_all"),
            ("swap__positions_spread_all", "swap_positions_spread_all"),
        ),
        "managed_money": (
            ("m_money_positions_long_all",),
            ("m_money_positions_short_all",),
            ("m_money_positions_spread", "m_money_positions_spread_all"),
        ),
        "other_reportables": (
            ("other_rept_positions_long", "other_rept_positions_long_all"),
            ("other_rept_positions_short", "other_rept_positions_short_all"),
            ("other_rept_positions_spread", "other_rept_positions_spread_all"),
        ),
        "nonreportable": (("nonrept_positions_long_all",), ("nonrept_positions_short_all",), None),
    },
    "tff": {
        "dealer": (("dealer_positions_long_all",), ("dealer_positions_short_all",), ("dealer_positions_spread_all",)),
        "asset_manager": (
            ("asset_mgr_positions_long", "asset_mgr_positions_long_all"),
            ("asset_mgr_positions_short", "asset_mgr_positions_short_all"),
            ("asset_mgr_positions_spread", "asset_mgr_positions_spread_all"),
        ),
        "leveraged_funds": (
            ("lev_money_positions_long", "lev_money_positions_long_all"),
            ("lev_money_positions_short", "lev_money_positions_short_all"),
            ("lev_money_positions_spread", "lev_money_positions_spread_all"),
        ),
        "other_reportables": (
            ("other_rept_positions_long", "other_rept_positions_long_all"),
            ("other_rept_positions_short", "other_rept_positions_short_all"),
            ("other_rept_positions_spread", "other_rept_positions_spread_all"),
        ),
        "nonreportable": (("nonrept_positions_long_all",), ("nonrept_positions_short_all",), None),
    },
}
_MARKET_CODE_CHARS = frozenset("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ+")


def release_time(as_of: date) -> datetime:
    """Scheduled public release: the Friday after the Tuesday position date, 15:30 ET (20:30 UTC in winter, 19:30
    in summer; we use 20:30 UTC, the later of the two, so data is never judged older than it is). Holiday weeks
    release later, which only delays the stale label — never the reverse (D-027)."""
    return datetime.combine(as_of + timedelta(days=3), time(20, 30, tzinfo=UTC))


def _first(row: Mapping[str, Any], names: tuple[str, ...]) -> float | None:
    for name in names:
        if name in row:
            return as_float(row[name])
    return None


#: The CFTC prints each position's share of open interest to one decimal; measured on the six recorded cassettes
#: (3,840 shares) the share recomputed from the position is never more than 0.05 points away. A wider gap means the
#: row's positions are not the ones its shares were computed from: long and short swapped (every net reversed, which no
#: magnitude check sees), a position keyed in the wrong field or a slipped digit.
SHARE_TOLERANCE = 0.06


def _derived_field(row: Mapping[str, Any], prefix: str, position_field: str) -> str | None:
    """The share (``pct_of_oi_``) or change (``change_in_``) column the row prints for a spreading position. The
    CFTC's spreading names are irregular (``noncomm_postions_spread_all`` -> ``pct_of_oi_noncomm_spread``,
    ``change_in_noncomm_spead_all``), so the spellings seen in the recorded rows are tried in turn."""
    base = position_field.replace("__positions_", "_").replace("_positions_", "_").replace("_postions_", "_")
    stems = [base, base.removesuffix("_all")] if base.endswith("_all") else [base, base + "_all"]
    names = [prefix + st for st in stems]
    return next((n for n in [*names, *(n.replace("spread", "spead") for n in names)] if n in row), None)


def _spread_unshared(row: Mapping[str, Any], names: tuple[str, ...], value: float, oi: float) -> bool:
    """`_unshared` for a spreading position, whose share column is found by `_derived_field` (round 36: a spreading
    position x2 with its share left alone was served; on the recorded rows all 960 spreading shares are within 0.05
    points)."""
    name = next((n for n in names if n in row), None)
    share_field = _derived_field(row, "pct_of_oi_", name) if name else None
    if share_field is None:
        return True  # round 76: every recorded spreading position prints its share
    share = as_float(row.get(share_field))
    return share is not None and oi > 0 and abs(100 * value / oi - share) > SHARE_TOLERANCE


def _unshared(row: Mapping[str, Any], names: tuple[str, ...], value: float, oi: float) -> bool:
    """Whether the row prints no share of open interest for this position, or one the position does not give. The
    share column is found from the spelling the position was read under (round 76: a position written under its other
    spelling found no share column and was served, producer/merchant long 172,680 for 660,971); every one of the 4,080
    positions on the recorded rows has one."""
    name = next((n for n in names if n in row), None)
    share_field = _derived_field(row, "pct_of_oi_", name) if name else None
    if share_field is None:
        return True
    share = as_float(row.get(share_field))
    return share is not None and oi > 0 and abs(100 * value / oi - share) > SHARE_TOLERANCE


#: A position's printed week-on-week change (``change_in_*``) against the difference of the two weeks' positions: on
#: the six recorded cassettes (4,484 changes, report gaps of 6 to 8 days) they agree exactly in the futures-only
#: reports and within 1 contract in the combined ones (rounded option deltas).
CHANGE_TOLERANCE = 1.5
#: Reports this far apart are consecutive (holiday weeks move the report day by a day or two).
CONSECUTIVE_DAYS = 10


def _triples(names: str) -> tuple[tuple[str, str, str], ...]:
    out = []
    for base in names.split():
        if base.endswith("_all"):
            out.append((base, base[:-4] + "_old", base[:-4] + "_other"))
        else:
            out.append((base, base + "_1", base + "_2"))
    return tuple(out)


#: Each report type's all-years columns with their two crop-year columns, as the recorded legacy and disaggregated
#: cassettes name them (the disaggregated report names several without ``_all``, their crop years ``_1`` and ``_2``;
#: the legacy noncommercial spreading is ``noncomm_postions_spread_all`` over ``noncomm_positions_spread`` and
#: ``_1``). Financial futures reports carry no crop years.
CROP_YEARS: dict[str, tuple[tuple[str, str, str], ...]] = {
    "legacy": (
        *_triples(
            "open_interest_all comm_positions_long_all comm_positions_short_all noncomm_positions_long_all "
            "noncomm_positions_short_all nonrept_positions_long_all nonrept_positions_short_all "
            "tot_rept_positions_long_all tot_rept_positions_short"
        ),
        ("noncomm_postions_spread_all", "noncomm_positions_spread", "noncomm_positions_spread_1"),
    ),
    "disaggregated": _triples(
        "open_interest_all m_money_positions_long_all m_money_positions_short_all m_money_positions_spread "
        "nonrept_positions_long_all nonrept_positions_short_all other_rept_positions_long other_rept_positions_short "
        "other_rept_positions_spread prod_merc_positions_long prod_merc_positions_short swap__positions_short_all "
        "swap__positions_spread_all swap_positions_long_all tot_rept_positions_long_all tot_rept_positions_short"
    ),
}


#: Every spelling a position may be read under (`FIELDS`), by each of them.
_SPELLINGS: dict[str, tuple[str, ...]] = {
    name: names
    for categories in FIELDS.values()
    for triple in categories.values()
    for names in triple
    if names
    for name in names
}


def crop_years_agree(row: Mapping[str, Any], report_type: str) -> bool:
    """Every position and the open interest equal their old and other crop years' figures added (legacy and
    disaggregated reports restate each in its crop-year columns, `CROP_YEARS`: 2,880 of 2,880 position pairs and 240
    of 240 open interests on the 360 recorded rows add up exactly; financial futures carry none). A week rewritten in
    its all-years columns alone breaks this (round 73: long and short exchanged, shares and printed changes
    recomputed, were served fresh at 6 of 6 cassettes; round 74: in the disaggregated report's irregularly named
    columns). A crop-year cell left out or empty beside its all-years figure disagrees too (round 75: the swapped
    week's crop-year cells removed or nulled was served fresh at 4 of 4 cassettes); no recorded row lacks one. The
    position is read under whichever spelling the row carries (round 76: the swap written under the other spellings
    skipped this check)."""
    for total, old, other in CROP_YEARS.get(report_type, ()):
        value = next((row[n] for n in _SPELLINGS.get(total, (total,)) if n in row), None)
        if value is None:
            continue  # the position is missing under every spelling: reading the row refuses it
        try:
            if abs(float(value) - float(row[old]) - float(row[other])) > CROP_YEAR_TOLERANCE:
                return False
        except (KeyError, TypeError, ValueError):
            return False
    return True


def check_crop_years(agree: list[bool]) -> CheckResult:
    """The weeks (oldest first) whose positions differ from their crop years' added, held (see crop_years_agree)."""
    apart = tuple(k for k, ok in enumerate(agree) if not ok)
    return CheckResult(
        "crop_years",
        passed=not apart,
        blocking=False,
        detail=f"{len(apart)} week(s) whose positions differ from their crop years' added held" if apart else "ok",
        indices=apart,
    )


#: Contracts are whole numbers: a sum of crop years off by more than this is not rounding.
CROP_YEAR_TOLERANCE = 0.5


def _figures(report: PositioningReport) -> dict[str, float]:
    """A week's open interest and every category's long, short and spreading positions, by name."""
    out = {"open_interest": report.open_interest}
    for name, counts in report.categories.items():
        for side in ("long", "short", "spreading"):
            value = getattr(counts, side)
            if value is not None:
                out[f"{name}.{side}"] = value
    return out


def _changes(row: Mapping[str, Any], report_type: ReportType) -> dict[str, tuple[float, float | None]]:
    """Each long and short position (and open interest) with the week-on-week change the row prints for it."""
    out: dict[str, tuple[float, float | None]] = {}
    oi = as_float(row.get("open_interest_all"))
    if oi is not None:
        out["open_interest_all"] = (oi, as_float(row.get("change_in_open_interest_all")))
    for long_f, short_f, spread_f in FIELDS[report_type].values():
        for names in (long_f, short_f):
            name = next((n for n in names if n in row), None)
            value = as_float(row.get(name)) if name else None
            change_field = _derived_field(row, "change_in_", name) if name else None
            if name and value is not None:
                out[names[0]] = (value, as_float(row.get(change_field)) if change_field else None)
        name = next((n for n in spread_f or () if n in row), None)
        value = as_float(row.get(name)) if name else None
        change_field = _derived_field(row, "change_in_", name) if name else None
        if name and value is not None and change_field:  # spreading changes: all 944 recorded within 1 contract
            out[(spread_f or (name,))[0]] = (value, as_float(row.get(change_field)))
    return out


def check_changes(days: list[date], changes: list[dict[str, tuple[float, float | None]]]) -> CheckResult:
    """Weeks whose positions do not move from the week before by the changes the row itself prints: columns moved,
    swapped or keyed wrong, which the shares of open interest cannot show when they were moved with them (long and
    short swapped with their shares, one category's columns in another's). A wrong week breaks both its own changes
    and the next week's; when the week before and the week after reconcile through both weeks' printed changes only
    that week is held, and otherwise every week from it on (a swap kept in later weeks is consistent with itself)."""

    def breaks(k: int, base: int) -> bool:
        """Whether week k's positions differ from week base's by more than the changes weeks base+1..k print."""
        if (days[k] - days[base]).days > CONSECUTIVE_DAYS * (k - base):
            return False  # a gap in the reports: the printed change is against a week that is not here
        for name, (value, _) in changes[k].items():
            before = changes[base].get(name)
            steps = [changes[j].get(name, (0.0, None))[1] for j in range(base + 1, k + 1)]
            if before is None or any(c is None for c in steps):
                continue
            moved = sum(c for c in steps if c is not None)
            if abs(value - before[0] - moved) > CHANGE_TOLERANCE * len(steps):
                return True
        return False

    held: set[int] = set()
    k = 1
    while k < len(days):
        if not breaks(k, k - 1):
            k += 1
            continue
        if k + 1 < len(days) and breaks(k + 1, k) and not breaks(k + 1, k - 1):
            held.add(k)  # one wrong week: the weeks either side reconcile through it
            k += 2
            continue
        held.update(range(k, len(days)))
        break
    indices = tuple(sorted(held))
    if indices:
        detail = (
            f"{len(indices)} week(s) whose positions do not follow from the week before by their printed changes held"
        )
        return CheckResult("printed_changes", passed=False, blocking=False, detail=detail, indices=indices)
    return CheckResult("printed_changes", passed=True, blocking=False, detail="ok")


#: Positions are taken as of Tuesday, or the Monday when that Tuesday is a federal holiday: of 360 recorded rows, 354
#: are Tuesdays and 6 Monday 2025-11-10 (Veterans Day fell on the Tuesday). A row dated another day is malformed (round
#: 37: the newest week dated a Wednesday or Thursday was served as of that day). Only fixed-date federal holidays can
#: fall on a Tuesday (the others are Mondays or a Thursday), so a Monday stands only before one of these (month, day).
TUESDAY_HOLIDAYS = frozenset({(1, 1), (6, 19), (7, 4), (11, 11), (12, 25)})


def _report_day(text: str) -> date:
    """A COT report date: a Tuesday, or a Monday before a Tuesday federal holiday, written YYYY-MM-DD (an integer
    20261013 was read through the compact ISO form, round 38)."""
    if len(text) != 10 or text[4] != "-" or text[7] != "-":
        raise ValueError(f"report date {text!r} is not YYYY-MM-DD")
    day = date.fromisoformat(text)
    after = day + timedelta(days=1)
    if day.weekday() == 1 or (day.weekday() == 0 and (after.month, after.day) in TUESDAY_HOLIDAYS):
        return day
    raise ValueError(f"report date {text} is not a Tuesday (or the Monday before a Tuesday holiday)")


def _id_matches(row: Mapping[str, Any], report_date: str) -> None:
    """A row's Socrata id is its report date (YYMMDD), market code and report kind, F for futures only and C for
    futures and options combined (261013067651F: 2026-10-13, 067651, futures only), on 360 of 360 recorded rows. A
    report date moved alone (round 38: every week of a 45-week window dated a week early was served fresh, each week
    labelled as the one before) no longer matches it, nor a combined report relabelled futures only (round 62: served
    fresh with 16% to 45% more open interest). A row with no id has nothing to check."""
    rid = row.get("id")
    if rid is None:
        return
    kind = {"FutOnly": "F", "Combined": "C"}.get(str(row.get("futonly_or_combined")), "?")
    code = str(row.get("cftc_contract_market_code"))
    expected = report_date[2:4] + report_date[5:7] + report_date[8:10] + code + kind
    if not isinstance(rid, str) or rid != expected:
        raise ValueError(f"row id {rid!r} does not name report date {report_date}, its market code and report kind")


class CftcAdapter(BaseAdapter):
    name: ClassVar[str] = "cftc"
    asset_classes = frozenset(
        {AssetClass.FX, AssetClass.COMMODITY, AssetClass.FUTURE, AssetClass.RATES, AssetClass.CRYPTO}
    )
    licence = public_domain("Source: U.S. Commodity Futures Trading Commission, Commitments of Traders")
    # Socrata allows unauthenticated use with throttling; stay polite.
    rate_limit = RateLimit(per_second=2, per_minute=60)
    allowed_hosts = frozenset({"publicreporting.cftc.gov"})
    supported = frozenset({RequestKind.COT})
    cache_ttl_s: ClassVar[Mapping[RequestKind, int]] = {RequestKind.COT: 6 * 3600}
    params_allowed: ClassVar[Mapping[RequestKind, frozenset[str]]] = {
        RequestKind.COT: frozenset({"report_type", "market_code", "weeks", "futures_only"})
    }
    base_url: ClassVar[str] = "https://publicreporting.cftc.gov/resource"

    def _validate(self, request: DataRequest) -> None:
        report_type = require_param(request, "report_type", self.name)
        if report_type not in ("legacy", "disaggregated", "tff"):
            raise InvalidArgs(f"cftc: unknown report_type {report_type!r}", provider=self.name)
        code = str(require_param(request, "market_code", self.name))
        if not code or not set(code) <= _MARKET_CODE_CHARS or len(code) > 12:
            raise InvalidArgs(f"cftc: invalid market_code {code!r}", provider=self.name)
        weeks = request.params.get("weeks", 156)
        if not isinstance(weeks, int) or isinstance(weeks, bool) or not 1 <= weeks <= 1000:
            raise InvalidArgs("cftc: weeks must be an integer between 1 and 1000", provider=self.name)
        if not isinstance(request.params.get("futures_only", True), bool):
            raise InvalidArgs("cftc: futures_only must be a boolean", provider=self.name)

    def _dataset(self, request: DataRequest) -> str:
        report_type = cast("ReportType", request.params["report_type"])
        futures_only = bool(request.params.get("futures_only", True))
        return DATASETS[(report_type, futures_only)]

    async def _download(self, request: DataRequest) -> RawPayload:
        code = str(request.params["market_code"])
        params = {
            "$where": f"cftc_contract_market_code='{code}'",
            "$order": "report_date_as_yyyy_mm_dd DESC",
            # never fewer than QA_CONTEXT weeks, so the latest week is checked against its history; trimmed after QA
            "$limit": max(int(request.params.get("weeks", 156)), QA_CONTEXT),
        }
        result = await self.http.get(f"{self.base_url}/{self._dataset(request)}.json", params)
        return RawPayload.from_results([result], self.ctx.clock.now())

    def _parse(self, request: DataRequest, raw: RawPayload) -> ParseResult:
        report_type = cast("ReportType", request.params["report_type"])
        futures_only = bool(request.params.get("futures_only", True))
        rows = jsonio.loads(raw.bodies[0])
        if not isinstance(rows, list):
            raise ProviderDown(
                f"cftc: malformed response (expected a list, got {type(rows).__name__})", provider=self.name
            )
        if not rows:
            raise NotFound(
                f"cftc: no {report_type} rows for market {request.params['market_code']}", provider=self.name
            )
        records: list[PositioningReport] = []
        # per record: field -> (position, printed change), and whether its crop years add up to its all-years figures
        changes: list[tuple[dict[str, tuple[float, float | None]], bool]] = []
        rejected = 0
        asked = str(request.params["market_code"])
        kind = "FutOnly" if futures_only else "Combined"
        for row in rows:
            if str(row.get("cftc_contract_market_code")) != asked or row.get("futonly_or_combined") != kind:
                rejected += 1  # a row for another market or report kind: never relabel it as the one requested
                continue
            commodity = str(row.get("cftc_commodity_code") or "").strip()
            if commodity and commodity != asked[:3]:
                # a market code begins with its commodity code (067651 is crude oil's 067, 13874A stock indices' 138
                # on every recorded row): another market's row re-keyed under the code asked for
                rejected += 1
                continue
            try:
                records.append(self._row(row, report_type, futures_only=futures_only))
                changes.append((_changes(row, report_type), crop_years_agree(row, report_type)))
            except (KeyError, ValueError, TypeError):
                rejected += 1
        # a row released after we retrieved it is mislabelled or fabricated, held copy or not: the response is refused
        unreleased = sorted(
            r.as_of for r in records if release_time(r.as_of) > raw.retrieved_at + EARLY_RELEASE_TOLERANCE
        )
        if unreleased:
            raise DataQualityError(
                f"cftc: row dated {unreleased[-1].isoformat()} is not scheduled for release until "
                f"{release_time(unreleased[-1]).isoformat()}, but was retrieved at {raw.retrieved_at.isoformat()}",
                provider=self.name,
            )
        order = check_provider_order([r.as_of for r in records], descending=True)  # requested newest first
        paired = sorted(zip(records, changes, strict=True), key=lambda rc: rc[0].as_of)
        records = [r for r, _ in paired]
        unexplained = check_changes([r.as_of for r in records], [c for _, (c, _) in paired])
        crop_years = check_crop_years([agree for _, (_, agree) in paired])
        apart = crop_years.indices
        base = check_positioning(records, subject=f"cftc:{report_type}:{request.params['market_code']}")
        # Missing weeks are judged on the weeks asked for, not on the extra QA history behind them.
        cadence = check_cadence(
            [r.as_of for r in records][-int(request.params.get("weeks", 156)) :], period=timedelta(days=7)
        )
        oi_outliers, oi_moves = check_open_interest_moves(records)
        # a week whose every position and open interest repeat the week before is a copy carried forward
        copied = check_copied_rows(
            [
                (r.open_interest, tuple(sorted((k, c.long, c.short, c.spreading) for k, c in r.categories.items())))
                for r in records
            ],
            what="week(s)",
        )
        near = check_near_copies([_figures(r) for r in records], what="week(s)")
        labels = sorted({r.market_name for r in records})
        names = CheckResult(
            "market_names",
            passed=len(labels) <= 1,
            blocking=False,
            detail="ok" if len(labels) <= 1 else f"{len(labels)} names for one market code: {', '.join(labels)}",
        )
        withheld = tuple(sorted({*oi_outliers.indices, *copied.indices, *near.indices, *unexplained.indices, *apart}))
        quality = with_schema_rejections(
            DataQualityReport(
                base.subject,
                (order, *base.checks, cadence, oi_outliers, oi_moves, copied, near, unexplained, crop_years, names),
                withheld,
                len(records),
            ),
            rejected,
        )
        weeks = int(request.params.get("weeks", 156))
        held = [r for i, r in enumerate(records) if i in set(withheld)]
        first = records[-weeks:][0].as_of if records else None  # the weeks asked for, held ones included
        # held weeks leave a hole; the window never reaches further back than the weeks asked for
        records = [r for i, r in enumerate(records) if i not in set(withheld) and (first is None or r.as_of >= first)]
        quarantined = tuple(r for r in held if first is None or r.as_of >= first)
        as_of = records[-1].as_of if records else None
        released = release_time(as_of) if as_of else None
        return ParseResult(
            tuple(records),
            quality,
            as_of,
            FreshnessSpec(DataType.COT),
            source_tz="America/New_York",
            notes=("Positions as of Tuesday; released by the CFTC on the following Friday.",),
            freshness_as_of=released,
            quarantined=quarantined,
        )

    def _row(self, row: Mapping[str, Any], report_type: ReportType, *, futures_only: bool) -> PositioningReport:
        categories: dict[str, PositionCounts] = {}
        oi = as_float(row.get("open_interest_all"))
        if oi is None:
            raise KeyError("open_interest_all")
        for category, (long_f, short_f, spread_f) in FIELDS[report_type].items():
            for names in (long_f, short_f, spread_f or ()):
                if sum(n in row for n in names) > 1:  # round 76: every recorded row spells each position once
                    raise ValueError(f"{category} position written under two names")
                name = next((n for n in names if n in row), None)
                if name and _derived_field(row, "change_in_", name) is None:
                    raise ValueError(f"{category} position with no printed change")  # 4,080 of 4,080 recorded have one
            long_v, short_v = _first(row, long_f), _first(row, short_f)
            if long_v is None or short_v is None:
                raise KeyError(f"missing {category} fields")
            if _unshared(row, long_f, long_v, oi) or _unshared(row, short_f, short_v, oi):
                raise ValueError(f"{category} positions disagree with their printed shares of open interest")
            spread_v = _first(row, spread_f) if spread_f else None
            if spread_f and spread_v is None and next((row[n] for n in spread_f if n in row), None) not in (None, ""):
                raise ValueError(f"{category} spreading is no number")  # round 57: it was served as missing
            if spread_f and spread_v is not None and _spread_unshared(row, spread_f, spread_v, oi):
                raise ValueError(f"{category} spreading disagrees with its printed share of open interest")
            categories[category] = PositionCounts(long=long_v, short=short_v, spreading=spread_v)
        report_date = str(row["report_date_as_yyyy_mm_dd"])[:10]
        _report_day(report_date)
        _id_matches(row, report_date)
        return PositioningReport(
            market_code=str(row["cftc_contract_market_code"]),
            market_name=str(row.get("market_and_exchange_names") or row.get("contract_market_name") or ""),
            report_type=report_type,
            futures_only=futures_only,
            as_of=date.fromisoformat(report_date),
            open_interest=oi,
            categories=categories,
            exchange=str(row["market_and_exchange_names"]).rsplit(" - ", 1)[-1]
            if " - " in str(row.get("market_and_exchange_names", ""))
            else None,
        )

    @staticmethod
    def recording_plan() -> list[DataRequest]:
        """Requests the CI recording workflow captures: every dataset in :data:`DATASETS`, futures-only and
        combined (EUR FX TFF, WTI crude disaggregated, S&P 500 legacy)."""
        markets = {"tff": "099741", "disaggregated": "067651", "legacy": "13874A"}
        plan = []
        for futures_only in (True, False):
            for report_type, code in markets.items():
                params: dict[str, str | int | bool] = {"report_type": report_type, "market_code": code, "weeks": 60}
                if not futures_only:
                    params["futures_only"] = False
                plan.append(DataRequest(kind=RequestKind.COT, params=params))
        return plan
