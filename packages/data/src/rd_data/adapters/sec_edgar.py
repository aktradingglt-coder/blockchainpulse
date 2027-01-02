"""SEC EDGAR: filings (submissions API), XBRL company facts and the ticker→CIK map (PROMPT §5.2).

Fair access: the SEC caps clients at 10 requests/second and requires a User-Agent naming the company and a contact
email (env ``SEC_EDGAR_USER_AGENT``). We stay at 8 r/s shared across workers. Fundamentals are point-in-time: each
fact carries its ``filed`` date and is usable only from then on (never by period end alone).
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Any, ClassVar

from rd_core import jsonio
from rd_core.clock import ensure_utc
from rd_data.adapters.base import (
    BaseAdapter,
    DataRequest,
    FreshnessSpec,
    ParseResult,
    RawPayload,
    RequestKind,
    require_param,
)
from rd_data.adapters.sec_scale import current_columns, scale_errors
from rd_data.errors import DataQualityError, InvalidArgs, NotFound, ProviderDown
from rd_data.licence import public_domain
from rd_data.quality import (
    CheckResult,
    DataQualityReport,
    check_duplicates,
    check_provider_order,
    with_schema_rejections,
)
from rd_data.resilience import RateLimit
from rd_data.schemas import AssetClass, DataType, Filing, FundamentalFact, Instrument

_CIK = re.compile(r"^\d{1,10}$")
_UA = re.compile(r"^\S.{2,}\s\S+@\S+\.\S+$")
#: Forms whose facts are served as point-in-time fundamentals. Foreign issuers' annual 20-F and 40-F filings are
#: not (round 39: their IFRS facts escaped every check keyed to US-GAAP names, and no filing window bounds them); the
#: QA is calibrated on 10-K and 10-Q filers (D-036), and foreign issuers wait for their own calibration (D-040).
FUNDAMENTAL_FORMS = frozenset({"10-K", "10-Q", "10-K/A", "10-Q/A"})
#: No genuine fact's period starts or ends before this (the earliest of 2.53 million facts of 123 filers is a
#: 1900-01-01 placeholder in ORCL's 2010 10-Q/A): an earlier date is a malformed row, set aside (round 46: a start of
#: 0001-01-01 overflowed the checks' date arithmetic and refused every fact of the company).
EARLIEST_PERIOD = date(1900, 1, 1)
#: Transition reports, filed when a company changes its fiscal year; not served, but they date the change (D-036 11p).
TRANSITION_FORMS = frozenset({"10-KT", "10-QT"})
#: A transition report's dollar facts against the median of the company's 10-Qs and 10-Ks, below which it is no
#: report of the company's (_transition_days).
TRANSITION_SHARE = 0.2
#: Foreign issuers' periodic forms, named in the refusal when a filer has only these.
FOREIGN_FORMS = frozenset({"20-F", "40-F", "20-F/A", "40-F/A", "6-K"})
#: Taxonomies served: the 10-K and 10-Q facts of 45 filers use only these (1.31 million facts); an IFRS or other
#: taxonomy's concepts have none of the checks.
SERVED_TAXONOMIES = frozenset({"us-gaap", "dei", "srt", "invest"})


def cik10(value: str | int) -> str:
    text = str(value).strip()
    if not _CIK.match(text):
        raise InvalidArgs(f"sec: invalid CIK {value!r}", provider="sec_edgar")
    return text.zfill(10)


def _dating(shown: set[str], records: list[FundamentalFact]) -> set[str]:
    """The filings that date a response. An amendment restates a period already reported and does not make the filer
    current (round 36: a stale filer's last 10-Q relabelled 10-Q/A and re-dated was served fresh), so only original
    filings count, unless amendments are all that is shown."""
    amended = {f.accession for f in records if f.form.endswith("/A")}
    return shown - amended or shown


class SecEdgarAdapter(BaseAdapter):
    name: ClassVar[str] = "sec_edgar"
    asset_classes = frozenset({AssetClass.EQUITY})
    licence = public_domain("Source: U.S. Securities and Exchange Commission (EDGAR)")
    rate_limit = RateLimit(per_second=8)
    allowed_hosts = frozenset({"data.sec.gov", "www.sec.gov"})
    supported = frozenset({RequestKind.FILINGS, RequestKind.COMPANY_FACTS, RequestKind.INSTRUMENTS})
    cache_ttl_s: ClassVar[Mapping[RequestKind, int]] = {
        RequestKind.FILINGS: 15 * 60,
        RequestKind.COMPANY_FACTS: 6 * 3600,
        RequestKind.INSTRUMENTS: 24 * 3600,
    }
    params_allowed: ClassVar[Mapping[RequestKind, frozenset[str]]] = {
        RequestKind.FILINGS: frozenset({"cik", "forms"}),
        RequestKind.COMPANY_FACTS: frozenset({"cik", "concepts"}),
        RequestKind.INSTRUMENTS: frozenset(),
    }
    credential_setting = "sec_edgar_user_agent"

    def user_agent(self) -> str:
        ua = self.ctx.settings.sec_edgar_user_agent
        return ua or ""

    def _validate(self, request: DataRequest) -> None:
        ua = self.ctx.settings.sec_edgar_user_agent
        if not ua or not _UA.match(ua):
            raise ProviderDown(
                "sec: SEC_EDGAR_USER_AGENT must be set to 'Company Name contact@domain' (SEC fair access policy)",
                provider=self.name,
            )
        if request.kind in (RequestKind.FILINGS, RequestKind.COMPANY_FACTS):
            cik = require_param(request, "cik", self.name)
            if isinstance(cik, (bool, float)):
                raise InvalidArgs("sec: cik must be a string or integer", provider=self.name)
            cik10(cik)

    async def _download(self, request: DataRequest) -> RawPayload:
        if request.kind is RequestKind.INSTRUMENTS:
            result = await self.http.get("https://www.sec.gov/files/company_tickers.json")
        elif request.kind is RequestKind.FILINGS:
            result = await self.http.get(
                f"https://data.sec.gov/submissions/CIK{cik10(str(request.params['cik']))}.json"
            )
        else:
            result = await self.http.get(
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10(str(request.params['cik']))}.json"
            )
        return RawPayload.from_results([result], self.ctx.clock.now())

    def _parse(self, request: DataRequest, raw: RawPayload) -> ParseResult:
        data = jsonio.loads(raw.bodies[0])
        shape = {RequestKind.FILINGS: "filings", RequestKind.COMPANY_FACTS: "facts"}.get(request.kind)
        malformed = shape is not None and (shape not in data or "cik" not in data) if isinstance(data, dict) else True
        if not malformed and shape == "facts" and not isinstance(data["facts"], dict):
            malformed = True  # company facts are keyed by taxonomy (round 40: "facts": [] was read as no facts)
        if malformed:
            # Not an EDGAR payload of the requested kind (e.g. {} or another document): an outage, never "not found"
            raise ProviderDown(
                f"sec: malformed response (expected an EDGAR {shape or 'ticker'} payload)", provider=self.name
            )
        if request.kind is RequestKind.INSTRUMENTS:
            return self._parse_tickers(data)
        if request.kind is RequestKind.FILINGS:
            return self._parse_filings(request, data)
        return self._parse_facts(request, data)

    # ------------------------------------------------------------------------------------------ tickers

    def _parse_tickers(self, data: Mapping[str, Any]) -> ParseResult:
        if not data:
            # The SEC map lists every registrant (over 10,000); an empty one is a broken response, never cached.
            raise ProviderDown("sec: empty ticker map", provider=self.name)
        records: list[Instrument] = []
        rejected = 0
        for row in data.values():
            instrument = _instrument(row)
            if instrument is None:
                rejected += 1
            else:
                records.append(instrument)
        if not records:
            raise ProviderDown(f"sec: ticker map with no usable rows ({rejected} malformed)", provider=self.name)
        if rejected > len(records) * TICKER_REJECT_SHARE:
            quality = with_schema_rejections(DataQualityReport("sec:company_tickers", (), (), len(records)), rejected)
            return ParseResult(tuple(records), quality, None, None)  # blocked by the schema check
        if len(records) < MIN_TICKER_ROWS:
            # A cut-off download: serving (and caching) it would make most companies "not found" for a day.
            raise ProviderDown(f"sec: ticker map truncated ({len(records)} rows)", provider=self.name)
        # A ticker listed for two registrants would resolve to whichever row came first; neither is served.
        ciks: dict[str, set[str | None]] = {}
        for r in records:
            ciks.setdefault(r.symbol, set()).add(r.provider_symbol)
        ambiguous = sorted(t for t, c in ciks.items() if len(c) > 1)
        shared = _ciks_named_twice(records)
        misnamed = sorted({r.symbol for r in records if r.provider_symbol in shared})
        seen: set[str] = set()
        unique = []
        for r in records:
            if r.symbol not in seen and r.symbol not in ambiguous and r.provider_symbol not in shared:
                seen.add(r.symbol)
                unique.append(r)
        checks = _map_warnings(rejected, ambiguous, misnamed)
        return ParseResult(
            tuple(unique), DataQualityReport("sec:company_tickers", tuple(checks), (), len(unique)), None, None
        )

    # ------------------------------------------------------------------------------------------ filings

    def _subject_check(self, request: DataRequest, data: Mapping[str, Any]) -> CheckResult:
        """The response is about the company we asked for (EDGAR keys files by CIK; a mismatch is a wrong body)."""
        asked = cik10(str(request.params["cik"]))
        got = data.get("cik")
        try:
            ok = got is not None and cik10(str(got)) == asked  # EDGAR always names the company; absent = wrong body
        except InvalidArgs:
            ok = False
        return CheckResult(
            "subject_matches_request",
            passed=ok,
            blocking=True,
            detail="ok" if ok else f"response is for CIK {got}, request was CIK {asked}",
        )

    def _parse_filings(self, request: DataRequest, data: Mapping[str, Any]) -> ParseResult:
        subject = self._subject_check(request, data)
        cik = cik10(str(request.params["cik"]))
        today = self.ctx.clock.now().date()
        latest_allowed = today + ACCEPTANCE_BEFORE_FILING  # an evening acceptance is dated the next business day
        company = str(data.get("name", ""))
        recent = data.get("filings", {}).get("recent", {})
        forms = request.params.get("forms")
        wanted = {f.strip().upper() for f in str(forms).split(",")} if forms else None
        n = len(recent.get("accessionNumber", []))
        records: list[Filing] = []
        raw_dates: list[date] = []
        rejected = 0
        held: set[int] = set()
        named: dict[int, set[str]] = {}  # the forms each row's description or document names
        tagged: set[int] = set()  # rows flagged XBRL
        for i in range(n):
            filed = _date_or_none(recent.get("filingDate", []), i)
            if filed is None or filed > latest_allowed:
                rejected += 1  # missing, unparseable or future-dated filing date
                continue
            raw_dates.append(filed)
            try:
                form, accession, primary = (
                    _text(recent["form"][i]),
                    _accession(recent["accessionNumber"][i]),
                    _document(_text(recent["primaryDocument"][i], empty=True)) or None,
                )
                accepted_raw = str(recent.get("acceptanceDateTime", [""] * n)[i] or "")
                report_raw = str(recent.get("reportDate", [""] * n)[i] or "")
                accepted = _parse_accepted(accepted_raw)
                report = date.fromisoformat(report_raw) if report_raw else None
                description = str(recent.get("primaryDocDescription", [""] * n)[i] or "")
                items = str(recent.get("items", [""] * n)[i] or "")
                core = str(recent.get("core_type", [""] * n)[i] or "")
                xbrl = recent.get("isXBRL", [0] * n)[i] in (1, True, "1")
                if not (
                    form == form.strip().upper()  # every one of 149,478 genuine forms (round 58: "10-q" passed)
                    and form.isascii()
                    and _filing_dates_agree(form, filed, accepted, report, today + timedelta(days=1))
                    and _form_agrees(
                        form, report, description, items, document=primary or "", core=core, xbrl=xbrl, filed=filed
                    )
                ):
                    held.add(len(records))  # dates or a form no filing of that row can carry: held, the rest served
                named[len(records)] = _named_forms(description, primary or "")
                if xbrl:
                    tagged.add(len(records))
                records.append(
                    Filing(
                        cik=cik,
                        company=company,
                        form=form,
                        filed=filed,
                        accepted_at=accepted,
                        accession=accession,
                        primary_document=primary,
                        report_date=report,
                        url=_filing_url(cik, accession, primary),
                    )
                )
            except (KeyError, IndexError, ValueError):
                rejected += 1
        records, held, named = _in_filing_order(records, held, named, tagged)
        # A periodic report given another filing's document never occurs on 122 genuine lists. One such row is held (its
        # report date moved, or the row relabelled); two or more mean the document column is shifted, which leaves at
        # least 3 misplaced on each of the 121 lists with periodic rows, shifted either way, while the rest of the
        # shifted rows show nothing wrong (half of all 8-Ks' documents are date-named). Judged on the whole list before
        # any forms filter (round 58: forms=8-K served a shifted list).
        # An accession number carries the year EDGAR accepted it in: the acceptance year, in New York, matches it on
        # 149,478 of 149,478 genuine rows of 122 lists (6 accepted after midnight UTC on 1 January, before it in New
        # York). The date columns shifted a row (round 62: each filing given its neighbour's dates on 122 of 122 lists)
        # break it wherever the list crosses a year, at 121 of the 122 lists shifted either way: the whole list's dates
        # are then out of place, and it is refused. A list whose filings all fall in one year shows nothing (D-039). A
        # row accepted after the latest filing date allowed is held for that alone, and not counted here; nor is one
        # filed in its accession's year and accepted on a later day (round 85: Carlyle's 25-NSE filed 2019-12-31 and
        # accepted 2020-01-07 refused its whole genuine list). A shifted row carries its neighbour's own pair of
        # dates, and a filing is accepted on or before the day it is filed, but for such rows.
        misplaced = sum(
            f.form.removesuffix("/A") in _PERIODIC_FORMS
            and not _periodic_document((f.primary_document or "").lower(), f.report_date)
            for f in records
        )
        misdated = sum(
            not _accepted_in_accession_year(f.accession, f.accepted_at, latest_allowed)
            and not _accepted_late_in_year(f)
            for f in records
        )
        duplicates = check_duplicates([f.accession for f in records])
        if wanted:  # the filter applies after every check, as company facts' concepts filter does
            records, held = _wanted_forms(records, held, named, wanted)
        if not records and not rejected:
            raise NotFound(
                f"sec: no filings for CIK {cik}" + (f" with forms {sorted(wanted)}" if wanted else ""),
                provider=self.name,
            )
        served = [f for k, f in enumerate(records) if k not in held]
        quality = with_schema_rejections(
            DataQualityReport(
                f"sec:filings:{cik}",
                (
                    subject,
                    check_provider_order(raw_dates, descending=True),  # EDGAR lists the newest filing first
                    duplicates,
                    CheckResult(
                        "primary_documents",
                        passed=misplaced < 2,
                        blocking=True,
                        detail=f"{misplaced} 10-Q or 10-K row(s) pointing at another filing's document: the document"
                        " column is out of place"
                        if misplaced >= 2
                        else "ok",
                    ),
                    CheckResult(
                        "acceptance_years",
                        passed=misdated == 0,
                        blocking=True,
                        detail=f"{misdated} filing(s) accepted in another year than their accession number's: the"
                        " date columns are out of place"
                        if misdated
                        else "ok",
                    ),
                    CheckResult(
                        "filing_rows",
                        passed=not held,
                        blocking=False,
                        detail=f"{len(held)} filing(s) whose dates or form their own row does not bear out, held"
                        if held
                        else "ok",
                        indices=tuple(sorted(held)),
                    ),
                ),
                tuple(sorted(held)),
                len(served),
            ),
            rejected,
        )
        as_of = min(served[-1].filed, today) if served else None  # a filing dated ahead was published by today
        return ParseResult(
            tuple(served),
            quality,
            as_of,
            None,
            source_tz="America/New_York",
            quarantined=tuple(records[k] for k in sorted(held)),
        )

    # ------------------------------------------------------------------------------------------ facts

    def _parse_facts(self, request: DataRequest, data: Mapping[str, Any]) -> ParseResult:
        subject = self._subject_check(request, data)
        cik = cik10(str(request.params["cik"]))
        # an evening acceptance is dated the next business day, up to a holiday break ahead
        latest_allowed = (today := self.ctx.clock.now().date()) + ACCEPTANCE_BEFORE_FILING
        concepts_param = request.params.get("concepts")
        wanted = {c.strip() for c in str(concepts_param).split(",")} if concepts_param else None
        records, seen, withheld = _read_facts(data, cik, wanted, latest_allowed)
        rejected, impossible, foreign = seen["rejected"], seen["impossible"], bool(seen["foreign"])
        records, removed = _without_misdated_filings(records)
        impossible += len(removed)
        for f in removed:
            if f.taxonomy == "us-gaap":
                withheld.setdefault(f.accession, []).append((f.filed, f.period_end, f.form, "dates"))
        if not records and not rejected:
            if foreign:
                raise NotFound(
                    f"sec: CIK {cik} files 20-F or 40-F reports, whose facts are not served (D-040)", provider=self.name
                )
            raise NotFound(f"sec: no XBRL facts for CIK {cik}", provider=self.name)
        if wanted and not any(f.concept in wanted for f in records):
            raise NotFound(f"sec: none of the requested concepts for CIK {cik}", provider=self.name)
        records.sort(key=lambda f: (f.filed, f.concept, f.period_end, f.unit, f.accession))
        # one filing reports a fact once: a second value for the same concept, unit, period and filing (whatever its
        # frame or taxonomy) is refused (none in 1.31 million facts of 45 filers, identical or not; no concept, unit,
        # period and filing in two taxonomies in 2.53 million facts of 123 filers: round 43, a copy into srt x1.2 was
        # served beside the us-gaap cell); a copy given the other period type is another period, held by the
        # period-type check (D-036 11l)
        keys = [(f.concept, f.unit, f.period_start, f.period_end, f.accession) for f in records]
        # The checks run on every concept the company reports (total assets, identity parts and relation peers are the
        # evidence); a `concepts` filter only narrows what is returned and reported.
        try:
            held_all, flagged_all = scale_errors(records, transitions=_transition_days(data))
        except (ArithmeticError, ValueError) as exc:
            # a check that cannot judge the facts refuses them, typed, rather than escaping as a raw exception (round
            # 43: two divisions by zero, both fixed, reached callers untyped; round 51: a math domain error is a
            # ValueError, which became an outage and opened the breaker)
            raise DataQualityError(
                f"sec: the quality checks could not judge CIK {cik}'s facts ({type(exc).__name__})", provider=self.name
            ) from exc
        kept = [i for i, f in enumerate(records) if not wanted or f.concept in wanted]
        position = {i: k for k, i in enumerate(kept)}
        held = {position[i] for i in held_all if i in position}
        flagged = {position[i] for i in flagged_all if i in position}
        checks = (
            subject,
            check_duplicates(keys),
            CheckResult(
                "scale_consistency",
                passed=not held,
                blocking=False,
                detail=f"{len(held)} fact(s) with a likely scale or sign error quarantined" if held else "ok",
                indices=tuple(sorted(held)),
            ),
            CheckResult(
                "point_in_time",
                passed=not impossible,
                blocking=False,
                detail=f"{impossible} fact(s) undated, filed in the future or before their period ended, with a"
                " period that starts after it ends, or of a filing whose facts disagree on its filing date or that is"
                " dated on or before its own period end, left out"
                if impossible
                else "ok",
            ),
            CheckResult(
                "scale_outliers",
                passed=not flagged,
                blocking=False,
                detail=f"{len(flagged)} recent fact(s) unusually far from their neighbouring periods or in a relation"
                " their filing breaks although the company's other filings close it, kept for review"
                if flagged
                else "ok",
                indices=tuple(sorted(flagged)),
            ),
        )
        quality = with_schema_rejections(
            DataQualityReport(f"sec:facts:{cik}", checks, tuple(sorted(held)), len(kept)), rejected
        )
        usable = [records[i] for i in kept if i not in held_all]
        # The response is as fresh as the newest filing whose own figures (its current-period column) are shown; a
        # filing whose current column is held only contributes comparatives and does not make old figures current.
        # With a `concepts` filter, only the returned concepts date the response: a concept last reported years ago is
        # as old as its last report, whatever else the company filed since.
        returned = set(kept)
        columns = {
            acc: mine for acc, idx in current_columns(records).items() if (mine := [i for i in idx if i in returned])
        }
        shown = {acc for acc, idx in columns.items() if any(i not in held_all for i in idx)}
        superseded = set(columns) - shown
        filed_on = {f.accession: f.filed for f in records}
        # a filing dated ahead (accepted this evening) is out today
        as_of = (
            min(newest, today)
            if (
                newest := max(
                    (filed_on[a] for a in _dating(shown, records)), default=usable[-1].filed if usable else None
                )
            )
            else None
        )
        notes = ["Point-in-time by filing date: a fact is usable only on or after its 'filed' date."]
        superseded_at = None
        held_later = sorted({filed_on[acc] for acc in superseded if as_of is not None and filed_on[acc] > as_of})
        unread_later, unread_notes = (
            _withheld_newer_filing(withheld, records, latest_allowed) if as_of is not None else ([], [])
        )
        cover_later = _cover_only_later(records, removed, as_of)
        if (later := sorted({*held_later, *unread_later, *cover_later})) and as_of is not None:
            superseded_at = datetime.combine(later[0], datetime.min.time(), tzinfo=UTC)
        notes += unread_notes
        if cover_later and as_of is not None:
            notes.append(
                f"The 10-Q or 10-K of {cover_later[0].isoformat()} carries its cover page but none of its figures; the "
                f"latest figures shown are from the filing of {as_of.isoformat()} and are judged stale a week after it."
            )
        if held_later and as_of is not None:
            notes.append(
                f"The current-period figures of the filing of {held_later[0].isoformat()} are held as likely scale or "
                f"sign errors; the latest figures shown are from the filing of {as_of.isoformat()} and are judged "
                "stale a week after the newer filing arrived."
            )
        return ParseResult(
            tuple(usable),
            quality,
            as_of,
            FreshnessSpec(DataType.FUNDAMENTALS, next_filing_at=superseded_at),
            source_tz="America/New_York",
            quarantined=tuple(records[i] for i in kept if i in held_all),
            notes=tuple(notes),
        )

    @staticmethod
    def recording_plan() -> list[DataRequest]:
        return [
            DataRequest(kind=RequestKind.INSTRUMENTS),
            DataRequest(kind=RequestKind.FILINGS, params={"cik": "320193"}),
            DataRequest(kind=RequestKind.COMPANY_FACTS, params={"cik": "1018724"}),
        ]


#: Share of malformed rows the ticker map tolerates (left out with a warning) before the whole map is refused.
TICKER_REJECT_SHARE = 0.01
#: The SEC map lists every registrant with a ticker (10,443 rows when recorded); under 8,000 means a cut-off download.
MIN_TICKER_ROWS = 8000


def _map_warnings(rejected: int, ambiguous: list[str], misnamed: list[str]) -> list[CheckResult]:
    """Non-blocking warnings for the rows a ticker map leaves out: a few bad rows in a map of 10,000+ registrants are
    left out with a warning, never blocking every lookup."""
    checks: list[CheckResult] = []
    if rejected:
        checks.append(
            CheckResult("schema", passed=False, blocking=False, detail=f"{rejected} malformed row(s) left out")
        )
    if ambiguous:
        detail = f"{len(ambiguous)} ticker(s) on several CIKs left out: {', '.join(ambiguous[:5])}"
        checks.append(CheckResult("unique_ticker", passed=False, blocking=False, detail=detail))
    if misnamed:
        detail = f"{len(misnamed)} ticker(s) on a CIK named for two registrants left out: {', '.join(misnamed[:5])}"
        checks.append(CheckResult("unique_registrant", passed=False, blocking=False, detail=detail))
    return checks


def _ciks_named_twice(records: list[Instrument]) -> set[str | None]:
    """CIKs the map lists under two registrant names: one row points at another registrant (round 38: AAPL's row
    carrying MSFT's CIK resolved Apple to Microsoft's filings). None of the 8,029 recorded CIKs carries two names; the
    rows of such a CIK are not served."""
    titles: dict[str | None, set[str]] = {}
    for r in records:
        titles.setdefault(r.provider_symbol, set()).add(" ".join((r.name or "").casefold().split()))
    return {c for c, names in titles.items() if len(names) > 1}


def _instrument(row: Any) -> Instrument | None:  # noqa: ANN401 - provider rows are untyped
    """One ticker-map row, or None when it is malformed (a missing or empty ticker never becomes "NONE")."""
    try:
        ticker, title = row["ticker"], row["title"]
        if not isinstance(ticker, str) or not ticker.strip() or not isinstance(title, str):
            return None
        return Instrument(
            symbol=ticker.strip().upper(),
            asset_class=AssetClass.EQUITY,
            name=title,
            exchange=None,
            currency="USD",
            provider_symbol=cik10(row["cik_str"]),
        )
    except (KeyError, ValueError, InvalidArgs, TypeError):
        return None


def _text(value: object, *, empty: bool = False) -> str:
    """A filings column's value: a string, non-empty unless ``empty`` (round 47: a null primary document was served as
    a URL ending in "None"). All 28,010 genuine rows of 15 filers carry non-empty strings for the form, accession and
    primary document; EDGAR leaves the primary document empty for filings with none (paper filings), shown unlinked."""
    if not isinstance(value, str) or (not value and not empty):
        raise ValueError("not a filings value")
    return value


def _date_or_none(values: Any, i: int) -> date | None:  # noqa: ANN401 - provider arrays are untyped
    """An ISO date string at ``values[i]``, or None. Every genuine date is a string (28,010 filings rows of 15 filers,
    1.38 million facts): an integer 20261019 is malformed, not a date to coerce (round 47)."""
    try:
        value = values[i]
    except (IndexError, KeyError, TypeError):
        return None
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _fact_value(val: object, concept: str, unit: str) -> float:
    """A company-facts value as a float. true is not 1.0, a fact with no concept or unit names nothing, and an integer
    past a float's range raises OverflowError (round 35): each leaves only that fact out. Values are JSON numbers (all
    1.38 million of 45 filers): a string ("1_000", " 42 ", which float() reads) is malformed too (round 37)."""
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not concept or not unit:
        raise ValueError("not a fact value")
    return float(val)


def _fact_start(fact: Mapping[str, Any]) -> date | None:
    """A fact's period start: None for an instant (no start). A start present but empty or not a string would serve a
    duration as an instant (round 37); every start of the 836,085 in 45 filers' facts is a date."""
    if "start" not in fact:
        return None
    start = fact["start"]
    if not isinstance(start, str) or not start:
        raise ValueError("malformed period start")
    return date.fromisoformat(start)


#: EDGAR's own clock: New York, at standard time around 1 January, when the accession year turns.
_EDGAR_NEW_YEAR_OFFSET = timedelta(hours=5)


def _accepted_late_in_year(f: Filing) -> bool:
    """A filing filed in its accession number's year and accepted on a later day (EDGAR's dates, New York)."""
    if f.accepted_at is None:
        return False
    accepted = (f.accepted_at - _EDGAR_NEW_YEAR_OFFSET).date()
    return f.filed.year % 100 == int(f.accession.split("-")[1]) and accepted > f.filed


def _accepted_in_accession_year(accession: str, accepted: datetime | None, latest: date) -> bool:
    """Whether a filing was accepted, in New York, in the year its accession number names (yy of 0000320193-24-...);
    with no acceptance time, or one after ``latest`` (a future acceptance, held by the row's own date checks), there
    is nothing to check here."""
    if accepted is None or accepted.date() > latest:
        return True
    return (accepted - _EDGAR_NEW_YEAR_OFFSET).year % 100 == int(accession.split("-")[1])


def _parse_accepted(text: str) -> datetime | None:
    if not text:
        return None
    # EDGAR gives e.g. "2024-11-01T06:01:36.000Z"
    return ensure_utc(datetime.fromisoformat(text.replace("Z", "+00:00")))


#: A primary document's name inside its filing's folder: a file, or a rendering's folder and file (xslF345X03/x.xml),
#: as all 29,011 genuine rows of 16 filers name it (round 55: "https://evil.example/x.htm" was served inside the
#: filing's link).
_DOCUMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?")


def _document(value: str) -> str:
    """A primary document name, or "" for none; anything that is no file name in the filing's folder is refused."""
    if value and not _DOCUMENT.fullmatch(value):
        raise ValueError(f"primary document {value!r} is not a file of the filing")
    return value


def _filing_url(cik: str, accession: str, primary: str | None) -> str:
    folder = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}"
    return f"{folder}/{primary}" if primary else f"{folder}/{accession}-index.htm"


#: A 10-Q or 10-K is filed at least this long after the period end of its current column: the shortest genuine gap on
#: 3,055 filings of 45 filers is 10 days. A filing dated sooner (every fact re-dated two or five days after the quarter
#: end) would date its figures before they could have been published, a look-ahead in point-in-time use.
MIN_FILING_LAG = timedelta(days=7)


#: A us-gaap fact left out, as (filed, period end, form, why): "form" (a form not served) or "dates" (dates that
#: cannot be a filing's).
_Withheld = tuple[date, date, str, str]


def _read_facts(
    data: Mapping[str, Any], cik: str, wanted: set[str] | None, latest_allowed: date
) -> tuple[list[FundamentalFact], Counter[str], dict[str, list[_Withheld]]]:
    """Every company-facts row read: the facts served, a count of the rows that are not (by why), and the us-gaap
    rows left out for their form, or for dates that cannot be a filing's though not dated ahead, by accession."""
    records: list[FundamentalFact] = []
    seen: Counter[str] = Counter()
    withheld: dict[str, list[_Withheld]] = {}
    for taxonomy, concepts in (data.get("facts") or {}).items():
        for concept, body in concepts.items():
            units = body.get("units") if isinstance(body, dict) else None
            if not isinstance(units, dict):
                # every genuine concept carries a units map (28,388 of 45 filers; one is empty): a null or a list
                # dropped META's revenue without a word (round 40), a malformed concept counted like a bad row
                seen["rejected"] += not wanted or concept in wanted
                continue
            for unit, facts in units.items():
                if not isinstance(facts, list):
                    # a unit's rows are a list in every genuine concept: rows written as an object were read as none
                    # and the concept dropped without a word (round 66), unlike a units map that is not one
                    seen["rejected"] += not wanted or concept in wanted
                    continue
                for fact in facts:
                    read = _read_fact(fact, cik, taxonomy, concept, unit, latest_allowed=latest_allowed)
                    if read in ("other", "foreign", "impossible") and taxonomy == "us-gaap":
                        filed, end = _date_or_none([fact.get("filed")], 0), _date_or_none([fact.get("end")], 0)
                        if filed and end and filed <= latest_allowed:
                            why = "dates" if read == "impossible" else "form"
                            withheld.setdefault(str(fact.get("accn")), []).append((filed, end, str(fact["form"]), why))
                    if isinstance(read, FundamentalFact):
                        records.append(read)
                    elif read != "rejected" or not wanted or concept in wanted:
                        # a malformed row outside the requested concepts is not counted against the response
                        seen[read] += 1
    return records, seen, withheld


def _cover_only_later(records: list[FundamentalFact], removed: list[FundamentalFact], as_of: date | None) -> list[date]:
    """Filing dates of original 10-Qs and 10-Ks filed after the figures shown with none of their figures served (their
    cover page alone, or the few facts left misdated): the filing exists and its figures are missing, so it supersedes
    the older ones. Of 6,480 original 10-Qs and 10-Ks of 123 filers' company facts, 2 carry no figure, and neither is
    its filer's newest (round 72: AMZN's, MSFT's and KO's newest 10-Q stripped of its us-gaap facts, its cover facts
    kept, left the older figures served fresh; GAP's kept two srt facts, which then left it out as misdated)."""
    if as_of is None:
        return []
    with_figures = set(current_columns(records))
    candidates = (*records, *removed)
    return sorted(
        {
            f.filed
            for f in candidates
            if f.form in ("10-Q", "10-K") and f.accession not in with_figures and f.filed > as_of
        }
    )


def _withheld_newer_filing(
    withheld: Mapping[str, list[_Withheld]], records: list[FundamentalFact], latest_allowed: date
) -> tuple[list[date], list[str]]:
    """The filing date and a note for the first filing left out (in a form not served, or with dates that cannot be a
    filing's, but not dated ahead) that was filed after every filing served and reports a us-gaap period ending after
    all of theirs: it supersedes the figures served. None of 123 filers' company facts holds one (8-Ks, proxies,
    registrations and 20-Fs with us-gaap facts report earlier periods or were filed earlier); round 59: COST's newest
    10-Q relabelled "10Q" or "8-K" was dropped, and the older figures served fresh; round 60: the same when one of
    its facts was dated a day later, which leaves the whole filing out as misdated."""
    ends = [f.period_end for f in records if f.taxonomy == "us-gaap"]
    if not records or not ends:
        return [], []
    last_filed, last_end = max(f.filed for f in records), max(ends)
    found: list[tuple[date, str, str]] = []
    for facts in withheld.values():
        filed = min(f[0] for f in facts)
        why = "dates" if any(f[3] == "dates" for f in facts) else "form"
        if last_filed < filed <= latest_allowed and max(f[1] for f in facts) > last_end:
            found.append((filed, facts[0][2], why))
    if not found:
        return [], []
    filed, form, why = min(found)  # the first such filing supersedes the figures
    left_out = "in a form not served" if why == "form" else "left out for dates that cannot be a filing's"
    return [filed], [
        f"The {form} filing of {filed.isoformat()} reports later us-gaap periods than any filing shown, {left_out}:"
        " the figures shown are judged stale a week after it."
    ]


def _read_fact(
    fact: Mapping[str, Any], cik: str, taxonomy: str, concept: str, unit: str, *, latest_allowed: date
) -> FundamentalFact | str:
    """One company-facts row as a fact, or why it is not one: "rejected" (malformed), "impossible" (not
    point-in-time correct), "foreign" (a 20-F or 40-F filing's) or "other" (a form or taxonomy not served)."""
    form = fact.get("form")
    if not isinstance(form, str) or not form or form != form.strip().upper() or not form.isascii():
        # every genuine fact names its form (1.38 million of 45 filers): a row without one is malformed, not a fact
        # of another form (round 39: a null form was dropped unreported); and names it as EDGAR writes it, upper-case
        # ASCII without outer space, as all 2,622,988 facts of 123 filers do (round 59: COST's newest 10-Q written
        # "10-q" was dropped as another form's, and the older figures served fresh)
        return "rejected"
    if form not in FUNDAMENTAL_FORMS or taxonomy not in SERVED_TAXONOMIES:
        return "foreign" if form in FOREIGN_FORMS else "other"
    filed = _date_or_none([fact.get("filed")], 0)
    end = _date_or_none([fact.get("end")], 0)
    start = _date_or_none([fact.get("start")], 0) if fact.get("start") else None
    if (
        filed is None
        or end is None
        or filed > latest_allowed
        or filed < end
        or (start and start > end)
        or min(start or end, end) < EARLIEST_PERIOD
    ):
        # filed in the future, or before the period it reports ended: not point-in-time correct; or a period that
        # starts after it ends (none in 1.31 million facts of 45 filers). One such fact is set aside (reported)
        # rather than blocking the company's other facts.
        return "impossible"
    try:
        return FundamentalFact(
            cik=cik,
            concept=concept,
            taxonomy=taxonomy,
            unit=unit,
            value=_fact_value(fact["val"], concept, unit),
            period_start=_fact_start(fact),
            period_end=date.fromisoformat(fact["end"]),
            fiscal_year=fact.get("fy"),
            fiscal_period=fact.get("fp"),
            form=form,
            filed=date.fromisoformat(fact["filed"]),
            accession=_accession(fact["accn"]),
            frame=fact.get("frame"),
        )
    except (KeyError, ValueError, TypeError, OverflowError):
        # a malformed row (an integer past a float's range included) only leaves that row out
        return "rejected"


#: An EDGAR accession number: the filer agent's CIK, the year and a sequence, as every one of 2,622,988 genuine facts
#: of 123 filers and 28,010 filings-list rows of 15 carries (round 55: "not-an-accession" was served, and filing URLs
#: built on it).
_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")


def _accession(value: object) -> str:
    """A fact's or filing's accession number, in EDGAR's form on every genuine one (round 39: null and 5 were read as
    the accessions "None" and "5", outside their filing)."""
    if not isinstance(value, str) or not _ACCESSION.fullmatch(value):
        raise ValueError(f"accession {value!r} is not an EDGAR accession number")
    return value


#: Latest filing date a 10-Q or 10-K can carry after its current column's period end. On 3,037 genuine filings of 45
#: filers (to 2026-12-29) the longest gaps are 133 days for a 10-Q (2,293 filings) and 66 for a 10-K (744); the SEC
#: deadlines are 40-45 and 60-90 days, and a late filer's notice extends them by 5 and 15. A later date makes an old
#: filing look current (round 35: a 10-Q of March re-dated to December was served fresh). Amendments, filed years
#: later by design, are not bounded.
MAX_FILING_LAG = {"10-Q": timedelta(days=200), "10-K": timedelta(days=150)}


#: EDGAR dates a filing accepted after 17:30 Eastern on the next business day, so its acceptance falls on the filing
#: date or up to a holiday break before it: of 28,010 genuine rows of 15 filers the earliest is 6 days before (a
#: Citigroup 424B2 accepted 2025-12-23 and dated 2025-12-29, across Christmas and a weekend; round 51 found its whole
#: list refused at 5 days). Later acceptances are genuine for some forms (no-action letters accepted up to 113 days
#: after their date on the recorded list), so only a future one is refused. A filing is therefore dated up to this
#: far after the day it is published: the filings list and company facts admit it, and a response is dated no later
#: than today (round 52: 1,014 of the 28,010 rows were accepted between 21:00 and 24:00 UTC 1 to 6 days before their
#: date, 846 the day before, and a list or company facts fetched in that window was refused whole as dated in the
#: future).
ACCEPTANCE_BEFORE_FILING = timedelta(days=8)
#: Latest acceptance after its filing date for a 10-K, 10-Q or 8-K (amendments included): on the 17,802 genuine rows of
#: 122 filers it is 2 days at most (a TRIO-TECH 10-K accepted at 23:14 Eastern the next day; 7 more the next day, an
#: evening acceptance on the UTC clock); later ones are other forms (no-action letters up to 113 days, notices of
#: effectiveness and a proxy filing 3 days, a Form 3 5 days). Round 55: the newest 10-Q's acceptance moved 3 days
#: after its filing date was served.
ACCEPTANCE_AFTER_FILING = timedelta(days=2)
_LATE_ACCEPTANCE_BOUNDED = frozenset({"10-K", "10-Q", "8-K"})
#: Latest acceptance after its filing date for any other form a filer makes: on the 149,478 rows of 122 filers' lists
#: it is 5 days at most (a Form 3; a Form 4 and SC 13Gs 4 days). Only forms the SEC or an exchange issues, and annual
#: reports to holders, run later: EFFECT (8 days), SEC STAFF LETTER (7), REGDEX (14), ARS (43), NO ACT (112) and
#: CERTNAS (207). Round 82: a DEF 14A, Form 4 or 424B2 accepted 30 or 90 days after its filing date was served.
ACCEPTANCE_AFTER_FILING_OTHER = timedelta(days=7)
#: How far a row's document date may sit from its own filing and report dates before it is read as another row's.
CROSSED_DOCUMENT_DAYS = 3
_LATE_ACCEPTANCE_FREE = frozenset({"EFFECT", "ARS", "NO ACT", "REGDEX"})
_LATE_ACCEPTANCE_FREE_PREFIXES = ("CERT", "SEC ", "APP ")
#: A report date can follow its filing only for a proxy or information statement (its meeting) or a notice of a fund's
#: redemption: of 76,003 genuine rows of 122 filers with a report date, 874 report after their filing date, all DEF
#: 14A, PRE 14A, PREM14A, DEF 14C or N-23C-2, at most 86 days ahead. Every other form reports on or before its filing
#: date (round 57: a 13F-HR's report date moved 120 or 365 days past its filing was served).
REPORT_AFTER_FILING = timedelta(days=120)
_REPORTS_AHEAD = re.compile(r"14[AC]|^N-23C")
#: Longest a 10-Q or 10-K original on the filings list reports after its period: on the 122 lists 544 and 452 days
#: (Lodging Fund REIT III catching up on two years of reports; seven filers file some later than MAX_FILING_LAG, whose
#: lists round 55's bound refused whole). A report date moved back is also caught by _out_of_order_reports.
LIST_MAX_REPORT_LAG = timedelta(days=700)
#: Longest the event, ownership or holdings report of these forms reports after its date: the longest genuine lags on
#: the 122 lists are 371 days (8-K), 505 (8-K/A), 1,469 (Form 3), 2,441 (3/A), 889 (Form 5), 773 (5/A), 195 (11-K),
#: 569 (11-K/A), 55 (13F-HR), 523 (13F-HR/A), 57 (NT 10-Q) and 123 (NT 10-K). Round 57: an 8-K's report date moved
#: back 730 days, a Form 3's ten years, an 11-K's five and a 13F-HR's two were served. A Form 4's genuine lags reach
#: 6,210 days, so it has no bound.
REPORT_LAG_BOUND = {
    form: timedelta(days=days)
    for form, days in {
        "8-K": 450,
        "8-K/A": 600,
        "3": 1800,
        "3/A": 3000,
        "5": 1100,
        "5/A": 1100,
        "11-K": 250,
        "11-K/A": 700,
        "13F-HR": 120,
        "13F-HR/A": 650,
        "NT 10-Q": 120,
        "NT 10-K": 200,
    }.items()
}


#: The periodic reports, judged on their period, description and document (a 10-Q's or 10-K's report date can fall
#: on its filing date on the list: 20 genuine rows of 122 filers do, so no minimum gap is read there).
_PERIODIC_FORMS = ("10-Q", "10-K")
#: The rest of the 10-Q and 10-K family: transition reports, pre-2003 and small-business forms (their report dates
#: are bound as the periodic forms' are: genuine lags reach 435 days, a 10KSB) and late-filing notices. Round 59: on
#: the 122 lists no row outside the family has a description naming a 10-Q or 10-K (0 of 149,478), and a 10-Q
#: relabelled "10Q", "S-8" or "ARS" with its report date moved back three years escaped every periodic check.
_PERIODIC_VARIANTS = frozenset({"10-QT", "10-KT", "10-K405", "10QSB", "10KSB"})
_PERIODIC_FAMILY = frozenset({*_PERIODIC_FORMS, *_PERIODIC_VARIANTS, "NT 10-Q", "NT 10-K"})
#: The filings list's core_type: the form itself, or one of these, or an exhibit's code (an SC 13D/A's EX-7), on all
#: 149,478 rows of 122 filers' lists (round 59: a Form 4 relabelled 4/A keeps its core_type "4").
_CORE_TYPES = ("XBRL", "LETTER", "REDACTED EXHIBIT", "ORDER")
#: Forms that never carry XBRL, with their amendments: none of 60,517 such rows of 122 filers' lists is flagged
#: (annual reports to holders, late-filing notices, pre-2009 periodic forms, ownership reports, Form 144). Round 59:
#: an XBRL 10-Q relabelled "NT 10-Q" or a 10-K relabelled "ARS" kept its flag.
_NEVER_XBRL = frozenset({"ARS", "NT 10-Q", "NT 10-K", "10-K405", "10QSB", "10KSB", "3", "4", "5", "144"})
#: Forms whose rows list current-report item codes ("2.02,9.01"): on 149,478 rows of 122 filers' lists the codes
#: appear on 8-K (12,862, every 8-K), 8-K/A (308), ABS-15G (4) and 8-K12B (3) and nowhere else. Round 71: an XBRL 8-K
#: relabelled "S-8", "DEF 14A" or "SCHEDULE 13G/A" kept its items and was served under that form at 121 of 121 lists.
_ITEM_FORMS = frozenset({"8-K", "8-K/A", "8-K12B", "8-K12G3", "8-K15D5", "ABS-15G", "ABS-15G/A"})
#: A primary document named for a proxy statement (d123456ddef14a.htm, def_14a.htm, proxy2026.htm): 921 rows of the
#: 137 genuine lists, all of them DEF 14A, DEFA14A, DEFR14A or PRE 14A; and a description naming "14A" or "PROXY
#: STATEMENT" is on 2,889 rows of 122 lists, all of a form of the 14A family (round 71: a DEF 14A relabelled S-8 was
#: served at 26 of 103 lists; round 84: names such as def_14a and proxy2026 were not read, 120 genuine rows).
#: The forms a proxy statement's document or description sits under: the 14A family, and a foreign issuer's 6-K
#: furnishing its circular (CAE's cae_proxy-2018.htm, round 85).
_PROXY_HOLDERS = re.compile(r".*14A|6-K")
_PROXY_DOCUMENT = re.compile(r"(?<![0-9])def[ _-]?14a|(?<![a-z])(?:def)?proxy(?:statement)?[-_]?20[0-9]{2}(?![0-9])")
_ITEM_CODE = re.compile(r"(?<![0-9.])[0-9]{1,2}\.[0-9]{2}(?![0-9])")
#: A form named in a row's description ("FORM 11-K", "20-F", "S-8 POS") or primary document (ba11k2025.htm,
#: tuya-20251231x20f.htm) and the forms a row so named is filed under. On the 149,478 rows of 122 filers' lists each
#: name below sits only under its own family (11-K under 11-K, 11-K/A and NT 11-K; a shelf's name also under its
#: prospectus supplements, a 424B's also under an FWP); 8-K (under 425 and DEFA14A), 144 ("PRICING SUPPLEMENT NO. 144")
#: and the F-forms in documents (a Form 3's xslF345X03 rendering) are not read. Round 82: an 11-K relabelled S-8 or a
#: 20-F relabelled 6-K kept its description and was served under the new form.
_NAMED_FORM_FAMILIES = {
    "11K": re.compile(r"(NT )?11-K"),
    "20F": re.compile(r"(NT )?20-F"),
    "40F": re.compile(r"(NT )?40-F"),
    "6K": re.compile(r"6-K"),
    "S8": re.compile(r"S-8"),
    "S1": re.compile(r"S-1|POS AM"),
    "S3ASR": re.compile(r"S-3ASR"),
    "S3": re.compile(r"S-3|424B"),
    "S4": re.compile(r"S-4"),
    "F1": re.compile(r"F-1|POS AM"),
    "F3": re.compile(r"F-3|424B"),
    "F4": re.compile(r"F-4"),
    "424B": re.compile(r"424B|FWP"),
    "13D": re.compile(r".*13[DG]"),
    "13G": re.compile(r".*13[DG]"),
    "SD": re.compile(r"SD"),
    "ARS": re.compile(r"ARS"),
    "FWP": re.compile(r"FWP"),
    "POSAM": re.compile(r"POS AM"),
}
_DESCRIBED_FORM = re.compile(
    r"(?<![A-Z0-9-])(11-?K|20-?F|40-?F|6-?K|S-?8|S-?1|S-?3ASR|S-?3|S-?4|F-?1|F-?3|F-?4|424B[1-8]|13[DG]|SD|ARS|FWP"
    r"|POS ?AM)(?:/A)?(?![A-Z0-9])"
)
_DOCUMENT_FORM = re.compile(
    r"(?<![0-9a-z])(11-?k|20-?f|6-?k|fwp|s-?8|s-?1|s-?3|s-?4)(?![a-z0-9])|(?<![0-9])(424b)[1-8](?![a-z])"
)


#: A primary document named for a current report, a periodic report, an ownership report's rendering or a 13G, and
#: the forms it is filed under. On the 149,478 rows of 137 genuine lists (122 and 15 filers) each sits only under
#: these: "8k" 6,550 rows (8-K, 8-K/A, 425, DEFA14A, SC TO-C, one 424B3), "10q" 1,402 (10-Q, NT 10-Q, 10-Q/A, one
#: 424B3), "10k" 483 (10-K, NT 10-K, 10-KT, ARS, IRANNOTICE), xslF345 renderings 63,656 (Forms 3, 4 and 5) and "13g"
#: 2,821 (13G schedules). Round 84: two rows exchanging documents across forms (an 8-K given a Form 4's
#: xslF345X06/form4.xml and the Form 4 the 8-K's page) were served with each other's URLs at 119 of 119 lists.
#: A primary document named for a form sits under a form of its family. Measured on 283 genuine lists of distinct
#: filers (the 122 calibration filers and 161 more fetched in round 85; 221,360 rows): 8-K names under 8-K, 425,
#: DEFA14A, SC TO-C and a single 424B3; 10-Q names under 10-Q, NT 10-Q, NTN 10Q, SD and a single 424B3; 424B names
#: under 424B forms and 5 FWPs; a comment letter's filename1.htm under correspondence, uploads, orders and drafts,
#: never a periodic, current, ownership, proxy or registration form; proxy names (pre14a, defa14a, defm14a) under
#: their own proxy forms.
#: Rounds 84 and 85: documents exchanged across forms were served with each other's URLs.
_DOCUMENT_FAMILIES = (
    (re.compile(r"(?<![0-9])8-?k(?![a-z0-9])"), re.compile(r"8-K|425|DEFA14A|SC TO-C|424B3")),
    (re.compile(r"(?<![0-9])10-?q(?![a-z0-9])"), re.compile(r"10-?Q|NT 10-Q|NTN 10Q|SD|424B3")),
    (re.compile(r"(?<![0-9])10-?k(?![a-z0-9])"), re.compile(r"10-?K|NT 10-K|NTN 10K|ARS|IRANNOTICE|SD|SP 15D2")),
    (re.compile(r"424b[1-8]"), re.compile(r"424B|FWP")),
    (re.compile(r"(?<![a-z])ars(?![a-z])"), re.compile(r"ARS")),
    (re.compile(r"s-?3asr"), re.compile(r"S-3ASR|POS AM")),
    (re.compile(r"(?<![0-9a-z])(?:sc)?-?13g"), re.compile(r".*13G")),
    (re.compile(r"pre[mr]?14[ac]"), re.compile(r"PRE|DEFR14A")),
    (re.compile(r"defa14a"), re.compile(r"DEFA14A|DEF 14A")),
    (re.compile(r"defm14a"), re.compile(r"DEFM14A")),
    (
        re.compile(r"^filename[0-9]*\."),
        re.compile(r"(?!10-?[QK]|8-K|[345](/A)?$|DEF|PRE|S-|F-|424B|6-K|20-F|40-F|11-K|SC )"),
    ),
    # a registration fee exhibit (86 rows): under registrations, prospectuses, mergers and tender offers
    (re.compile(r"filing[-_ ]?fee"), re.compile(r"424B|S-|F-|POS|PRE|N-|SC 13E|SC TO|DEFM14")),
    # an S-8's own document (forms-8.htm, d118336ds8.htm, body_s-8xstkincentpln2026.htm: 789 rows of the 283 lists,
    # all S-8, S-8 POS or one POS AM; form8_k.htm, form8.htm and ndls-8xk.htm are an 8-K's). Round 84: an S-8's
    # document on an 8-K was served.
    (
        re.compile(
            r"(?<![a-z0-9])forms-?8(?![0-9a-z_-])|(?<=[0-9])ds8\.htm$|s-8(?!-?k|xk|[0-9])|(?<![0-9a-z])s8(?![0-9a-z-])|_1s8\.|sx8x(?!k)"
        ),
        re.compile(r"S-8|POS AM"),
    ),
)
#: The SEC's renderings of XML forms (xslF345X05/form4.xml) and the forms each sits under, on the 283 lists every
#: one of them: 85,000 rows. A rendered form carries its own rendering from the date given (3, 4 and 5 since mid-2003,
#: 78,783 of 78,797 with the rest earlier; 144 since 2023, when it became electronic; the others on every row): a
#: Form 4 given a 144's rendering, or an 8-K's page, was served (round 85).
_RENDERINGS = (
    ("xslf345", re.compile(r"[345](/A)?$"), date(2003, 7, 1)),
    ("xsl144", re.compile(r"144(/A)?$"), date(2023, 1, 1)),
    ("xslschedule_13g_", re.compile(r"SCHEDULE 13G(/A)?$"), date.min),
    ("xslschedule_13d_", re.compile(r"SCHEDULE 13D(/A)?$"), date.min),
    ("xsleffect", re.compile(r"EFFECT$"), date(2014, 1, 1)),
    ("xslform13f_", re.compile(r"13F-(HR|NT)(/A)?$"), date(2014, 1, 1)),
    ("xslformd", re.compile(r"D(/A)?$"), date(2014, 1, 1)),
    ("xslf25", re.compile(r"25-NSE(/A)?$"), date(2014, 1, 1)),
    ("xslformnport-p_", re.compile(r"NPORT-P(/A)?$"), date(2020, 1, 1)),
    ("xsln-px_", re.compile(r"N-PX(/A)?$"), None),  # 57 of 145 rendered
    ("xslformn-cen_", re.compile(r"(NT )?N-CEN(/A)?$"), None),
    ("xsl1-a_", re.compile(r"1-A"), None),
    ("xsl1-k_", re.compile(r"1-K"), None),
    ("xslqualif", re.compile(r"QUALIF$"), None),
    ("xslc_", re.compile(r"C(-[A-Z]+)?(/A)?$"), None),
)
_RENDERING_PREFIX = re.compile(r"(xsl[a-z0-9_-]*?)(?:x[0-9]{2})?/")
#: A Form 3, 4 or 5 rendering's file names its form when it names one (form4.xml, wk-form3_1700000000.xml,
#: tm2632801-3_4seq1.xml): 58,750 of 58,750 such names on the 283 lists. Round 85: a Form 4 and a Form 3 exchanging
#: documents were served.
_OWNERSHIP_FILE = re.compile(r"(?:form|doc|f)[-_]?([345])(?![0-9])|_([345])a?seq[0-9]")
#: An inline XBRL document's name (ba-20261027.htm): 10,142 rows of the 283 lists carry one, all flagged XBRL but 8
#: (three 8-Ks, four proxy statements, a 424B3). Round 84: an 8-K's page given to a Form 4, an S-8 or a 13G/A was
#: served.
_INLINE_XBRL_DOCUMENT = re.compile(r"[a-z]{1,12}-20[0-9]{6}\.htm")
_UNTAGGED_PAGE_FORMS = re.compile(r"8-K|DEF|PRE|424B3")
#: An inline page of any form but an 8-K is named for its report date or a day within this many of its filing: every
#: one of 3,798 such pages on the 283 lists (an 8-K's is not bound: 54 of 6,495 genuine 8-Ks reuse an older page).
PAGE_FILED_DAYS = 10


def _inline_date_agrees(form: str, dated: set[date], report: date | None, filed: date | None) -> bool:
    """An inline XBRL page of a 10-Q or 10-K (or amendment) is named for its report date (3,107 of 3,107 on the 283
    lists), and one of any other form but an 8-K for its report date or a day within `PAGE_FILED_DAYS` of its filing.
    Rounds 84 and 85: an 8-K and a 10-Q, S-8, DEF 14A, PRE 14A, S-3ASR or 424B5 exchanging pages were served."""
    if form.removesuffix("/A") in _PERIODIC_FORMS:
        return report is None or report in dated
    if form.startswith("8-K") or filed is None or (report is not None and report in dated):
        return True
    return any(abs((d - filed).days) <= PAGE_FILED_DAYS for d in dated)


def _page_agrees(form: str, page: str, *, xbrl: bool, report: date | None, filed: date | None) -> bool:
    """An inline page sits on an XBRL row (or an 8-K, proxy or 424B3) and is dated as `_inline_date_agrees` has it."""
    if xbrl or _UNTAGGED_PAGE_FORMS.match(form):
        return _inline_date_agrees(form, _document_dates(page), report, filed)
    return False


def _rendering_agrees(form: str, page: str, filed: date | None) -> bool:
    """An SEC rendering sits under its forms and names its own Form 3, 4 or 5; a rendered form carries its own."""
    prefix = _RENDERING_PREFIX.match(page)
    known = {name: (forms, since) for name, forms, since in _RENDERINGS}
    if prefix and prefix.group(1) in known and not known[prefix.group(1)][0].match(form):
        return False
    if page.startswith("xslf345"):
        named = _OWNERSHIP_FILE.search(page.rsplit("/", 1)[-1])
        if named and (named.group(1) or named.group(2)) != form[0]:
            return False
    own = [name for name, forms, since in _RENDERINGS if forms.match(form) and since is not None]
    due = [name for name, forms, since in _RENDERINGS if forms.match(form) and since and filed and filed >= since]
    if form.startswith("SCHEDULE 13"):
        due = own
    return not due or bool(prefix and prefix.group(1) in due)


def _document_family_agrees(
    form: str, document: str, *, filed: date | None = None, xbrl: bool = True, report: date | None = None
) -> bool:
    """A primary document named for a form (_DOCUMENT_FAMILIES) sits under a form of its family; an inline XBRL page
    fits its row (`_page_agrees`); an SEC rendering fits its form (`_rendering_agrees`)."""
    page = document.lower()
    if not all(family.match(form) for name, family in _DOCUMENT_FAMILIES if name.search(page)):
        return False
    if _INLINE_XBRL_DOCUMENT.fullmatch(page) and not _page_agrees(form, page, xbrl=xbrl, report=report, filed=filed):
        return False
    return _rendering_agrees(form, page, filed)


def _named_forms(description: str, document: str) -> set[str]:
    """The forms a row's description or primary document names, as keys of _NAMED_FORM_FAMILIES."""
    named = {m.replace("-", "").replace(" ", "") for m in _DESCRIBED_FORM.findall(description.upper())}
    named |= {(m[0] or m[1]).replace("-", "").upper() for m in _DOCUMENT_FORM.findall(document.lower())}
    return {"424B" if n.startswith("424B") else n for n in named}


def _wanted_forms(
    records: list[Filing], held: set[int], named: Mapping[int, set[str]], wanted: set[str]
) -> tuple[list[Filing], set[int]]:
    """The rows of a forms filter, and which of them are held. A held row whose description or document names a
    wanted form is kept, held (round 82: BA's 11-K relabelled S-8 left a forms=11-K query empty, its checks passed)."""
    keep = [
        k
        for k, f in enumerate(records)
        if f.form.strip().upper() in wanted
        or (k in held and any(_NAMED_FORM_FAMILIES[n].match(w) for n in named.get(k, ()) for w in wanted))
    ]
    renumber = {k: place for place, k in enumerate(keep)}
    return [records[k] for k in keep], {renumber[k] for k in held if k in renumber}


def _filing_dates_agree(form: str, filed: date, accepted: datetime | None, report: date | None, latest: date) -> bool:
    """A filings-list row's acceptance time and report date can belong to a filing of that date: accepted no earlier
    than a long weekend before it (an SEC order or notice on an application, APP ORDR or APP NTC, is dated when issued,
    months after) and not after the day after retrieval (round 35: an acceptance in 2031), a 10-K, 10-Q or 8-K at most
    ACCEPTANCE_AFTER_FILING after its date (round 55: a 10-Q accepted 3 days later was served) and any other form a
    filer makes at most ACCEPTANCE_AFTER_FILING_OTHER (round 82); a report date on or
    before the filing date (round 36: a 10-Q reporting five months after it was filed was served), save a proxy or
    information statement's or a redemption notice's, up to REPORT_AFTER_FILING after it; an original 10-Q's or
    10-K's at most LIST_MAX_REPORT_LAG before it, and an event, ownership or holdings report's at most its
    REPORT_LAG_BOUND before it (round 57). Of the 149,478 rows of 122 filers' lists, none fails."""
    base = form.removesuffix("/A")
    if accepted is not None and not (
        (filed - ACCEPTANCE_BEFORE_FILING <= accepted.date() or base.startswith("APP "))
        and accepted.date() <= latest
        and (base not in _LATE_ACCEPTANCE_BOUNDED or accepted.date() <= filed + ACCEPTANCE_AFTER_FILING)
        and (
            base in _LATE_ACCEPTANCE_FREE
            or base.startswith(_LATE_ACCEPTANCE_FREE_PREFIXES)
            or accepted.date() <= filed + ACCEPTANCE_AFTER_FILING_OTHER
        )
    ):
        return False  # round 55: a 10-Q accepted 3 days after its filing date; round 82: a DEF 14A 30 days after
    if report is None:
        return True
    if _REPORTS_AHEAD.search(base):
        return report <= filed + REPORT_AFTER_FILING
    periodic = form in _PERIODIC_FORMS or base in _PERIODIC_VARIANTS
    bound = LIST_MAX_REPORT_LAG if periodic else REPORT_LAG_BOUND.get(form)
    return report <= filed and (bound is None or report >= filed - bound)


_DOCUMENT_DATE = re.compile(r"(?<![0-9])(20[0-3][0-9])(0[1-9]|1[0-2])([0-3][0-9])(?![0-9])")


def _document_dates(document: str | None) -> set[date]:
    out: set[date] = set()
    for y, m, d in _DOCUMENT_DATE.findall(document or ""):
        try:
            out.add(date(int(y), int(m), int(d)))
        except ValueError:
            continue
    return out


def _crossed_documents(records: list[Filing]) -> set[int]:
    """Two rows each carrying a primary document dated on the other's filing or report date, more than 3 days from
    its own: their documents exchanged (round 83: BA's two newest 8-Ks given each other's documents, served with
    URLs to paths that do not exist, at 136 of 136 lists). Of the rows of 137 genuine lists, 338 carry a document
    dated more than 3 days from their own dates (a reused template, a cover letter's date) and no two of them so
    cross. Documents named without a date, or rows filed within 3 days of each other, are not told apart (a stated
    limit in D-039, with the same-form swaps of round 84)."""
    off: list[tuple[int, set[date], set[date]]] = []
    for i, f in enumerate(records):
        own = {f.filed} | ({f.report_date} if f.report_date else set())
        dated = _document_dates(f.primary_document)
        if dated and min(abs((d - o).days) for d in dated for o in own) > CROSSED_DOCUMENT_DAYS:
            off.append((i, own, dated))
    return {
        k
        for (i, own_i, dated_i), (j, own_j, dated_j) in itertools.combinations(off, 2)
        if dated_i & own_j and dated_j & own_i
        for k in (i, j)
    }


def _in_filing_order(
    records: list[Filing], held: set[int], named: dict[int, set[str]], tagged: set[int]
) -> tuple[list[Filing], set[int], dict[int, set[str]]]:
    """The rows in filing order, with the rows held and the forms each names renumbered, and the checks that read
    rows against each other applied."""
    order = sorted(range(len(records)), key=lambda k: (records[k].filed, records[k].accession))
    position = {k: place for place, k in enumerate(order)}
    held = {position[k] for k in held}
    named = {position[k]: v for k, v in named.items()}
    tagged = {position[k] for k in tagged}
    records = [records[k] for k in order]
    held |= _out_of_order_reports(records, held) | _crossed_documents(records) | _named_for_other_forms(records)
    held |= _page_partners(records, held, tagged)
    return records, held, named


def _canon(name: str) -> str:
    return re.sub(r"[-/ _.]", "", name.lower())


#: A filing agent's sequence before a document's form name (d332056d, tm2632801-3_, ef20081427_, a2230766z) and a
#: sequence number after it (_sc13da-1): the form name ends what is left.
_AGENT_PREFIX = re.compile(
    r"^(?:d\d+d|tm\d+[-_]?\d*[_-]|ef\d+_|e\d+_|dp\d+_|eh\d+_|a\d+z|ny\d+x\d+_|[a-z]{1,6}\d{6,}[-_x]?)"
)
_SEQUENCE_SUFFIX = re.compile(r"[-_]\d{1,3}$")
#: Form names that end a document name under unrelated forms all the same (15-15D on two genuine 424B2s).
_UNREAD_FORM_NAMES = frozenset({"1515d"})


def _form_name_in(document: str, names: list[str]) -> str | None:
    """The form name (canonical: lower case, no separators) that a document's name ends with, if any."""
    stem = document.lower().rsplit("/", 1)[-1].rsplit(".", 1)[0]
    stem = _canon(_SEQUENCE_SUFFIX.sub("", _AGENT_PREFIX.sub("", stem)))
    for name in names:
        if stem.endswith(name) and (len(stem) == len(name) or not stem[-len(name) - 1].isdigit()):
            return name
    return None


def _form_name_fits(form: str, name: str) -> bool:
    """A form name on a document fits a row's form: the same form or its amendment, a late notice of it (NT), one of
    its group (proxy statements, prospectuses, registrations, schedules), or a form the periodic and current names
    also sit under (_DOCUMENT_FAMILIES)."""
    own = _canon(form).replace("schedule", "sc")
    name = name.replace("schedule", "sc")
    bare = [re.sub(r"^ntn?", "", x) for x in (own, name)]
    if any(a.startswith(b) or b.startswith(a) or a.endswith(b) for a, b in ((own, name), (bare[0], bare[1]))):
        return True
    groups = (r"^(?:def|pre|dfan|prrn)[a-z]?14[ac]$", r"^424b|^fwp$", r"^[sf]\d|^pos|^n\d", r"^sc13")
    if any(re.search(g, own) and re.search(g, name) for g in groups):
        return True
    return any(
        family.match(form)
        for pattern, family in _DOCUMENT_FAMILIES[:3]
        if pattern.search(re.sub(r"a$", "", name).replace("k", "-k").replace("q", "-q"))
    )


def _named_for_other_forms(records: list[Filing]) -> set[int]:
    """Rows whose document's name ends with the name of another form on the list that does not fit theirs
    (`_form_name_fits`). On the 137 calibration lists and 161 more fetched in round 85, every such name sits under
    its own form or one of its group. Round 85: an 8-K/A's, an 8-A12B's, a Schedule 13D/A's or an S-8 POS's document
    given to a DEF 14A, 8-K or 10-Q was served."""
    forms = {_canon(g.form) for g in records} - _UNREAD_FORM_NAMES
    names = sorted((n for n in forms if _readable_form_name(n)), key=len, reverse=True)
    out: set[int] = set()
    for i, g in enumerate(records):
        name = _form_name_in(g.primary_document or "", names)
        if name is not None and not _form_name_fits(g.form, name):
            out.add(i)
    return out


_WORD_FORMS = frozenset({"fwp", "posam", "posasr", "corresp"})


def _readable_form_name(name: str) -> bool:
    """A canonical form name distinctive enough to read off a document's name: letters and digits, or a word form."""
    return (
        len(name) >= 3 and bool(re.search(r"[a-z]", name)) and bool(re.search(r"[0-9]", name))
    ) or name in _WORD_FORMS


def _page_partners(records: list[Filing], held: set[int], tagged: set[int]) -> set[int]:
    """The rows a held row exchanged documents with. An XBRL row's inline XBRL page (ba-20261027.htm) is named for
    one of its own dates unless held: a held row carrying a page of no filing of its own (_inline_date_agrees, or an
    inline page without XBRL) got it from the XBRL row filed or reporting on the page's date whose own document is
    not its own page; and an XBRL row whose page is dated on a held row's dates, not its own, took that row's page
    (round 84: an 8-K and a 10-Q, 10-K or S-8 exchanging documents left the 8-K served with the other's page). It
    starts only from rows already held, so it holds none on the 137 genuine lists."""

    def own(g: Filing) -> set[date]:
        return {g.filed} | ({g.report_date} if g.report_date else set())

    def page(g: Filing) -> set[date]:
        name = (g.primary_document or "").lower()
        return _document_dates(name) if _INLINE_XBRL_DOCUMENT.fullmatch(name) else set()

    if not held:
        return set()
    pages, owns = [page(g) for g in records], [own(g) for g in records]
    free = [j for j in tagged if not pages[j] & owns[j]]  # XBRL rows not carrying a page of their own dates
    out: set[int] = set()
    for i in held:
        f = records[i]
        lost = bool(pages[i]) and not _page_agrees(
            f.form, (f.primary_document or "").lower(), xbrl=i in tagged, report=f.report_date, filed=f.filed
        )
        for j in free:
            if j != i and ((lost and pages[i] & owns[j]) or (pages[j] & owns[i] and not pages[i] & owns[i])):
                out.add(j)
    return out


def _out_of_order_reports(records: list[Filing], held: set[int]) -> set[int]:
    """Original 10-Qs and 10-Ks whose report dates do not follow their filing order: a later-filed one reporting on a
    period no later than an earlier one's, of either form. Both are held. Of the 4,421 original 10-Qs and 10-Ks of 122
    filers' lists (late filers' catch-up filings included), none is out of order. Round 57: the newest 10-Q's report
    date moved back 150 days, or the 10-K's 120, was served on every list it was within the other bounds of."""
    rows = sorted(
        (f.filed, f.accession, f.report_date, i)
        for i, f in enumerate(records)
        if f.form in _PERIODIC_FORMS and f.report_date is not None and i not in held
    )
    out: set[int] = set()
    for k, (_, _, report, i) in enumerate(rows):
        if later := [j for _, _, other, j in rows[k + 1 :] if other <= report]:
            out |= {i, *later}
    return out


def _transition_days(data: Mapping[str, Any]) -> frozenset[date]:
    """The filing days of a company's transition reports (10-KT, 10-QT): it changed its fiscal year then. A transition
    report counts only at the company's own size, TRANSITION_SHARE of the median dollar facts of its 10-Qs and 10-Ks
    or more (round 51: one stray cover fact under form 10-KT switched off the year-end check, D-036 11v; the 3
    genuine transition reports of 123 filers carry 0.76 to 2.5 times their filer's median)."""
    count: Counter[tuple[str, str]] = Counter()  # (accession, unit): facts
    form: dict[str, str] = {}
    days: dict[str, date] = {}
    for concepts in (data.get("facts") or {}).values():
        for body in concepts.values() if isinstance(concepts, dict) else ():
            units = body.get("units") if isinstance(body, dict) else None
            for unit, facts in units.items() if isinstance(units, dict) else ():
                for fact in facts if isinstance(facts, list) else ():
                    if not isinstance(fact, dict) or not isinstance(accession := fact.get("accn"), str):
                        continue
                    kind = str(fact.get("form", "")).removesuffix("/A")
                    form[accession] = kind
                    count[accession, unit] += 1
                    if kind in TRANSITION_FORMS and (day := _date_or_none([fact.get("filed")], 0)):
                        days[accession] = day
    totals: Counter[str] = Counter()
    for (_, unit), n in count.items():
        if len(unit) == 3 and unit.isalpha() and unit.isupper():
            totals[unit] += n
    currency = totals.most_common(1)[0][0] if totals else "USD"  # the reporting currency, as sec_scale judges it
    sizes = sorted(count[a, currency] for a, kind in form.items() if kind in ("10-K", "10-Q"))
    median = sizes[len(sizes) // 2] if sizes else 0
    return frozenset(day for acc, day in days.items() if count[acc, currency] >= TRANSITION_SHARE * median)


#: A primary document named for another form (an 8-K's d65802d8k.htm or AAPL's a8-kq320166252016.htm, a prospectus's
#: form424b2.htm, a merger communication's d865888d425.htm, a late notice's itt_nt-10q1-25.htm): 6,922 of the 13,216
#: 8-K documents of 122 filers' lists are named so and none of their 4,586 10-Q and 10-K documents ("8k" after a
#: digit is a year).
_OTHER_FORM_DOCUMENT = re.compile(
    r"(?<![0-9])(?:8-k|8k(?![a-z])|424b|def ?14a|13[dg](?![a-z])|fwp|11-?k(?![a-z])|20-?f(?![a-z])|40-?f(?![a-z])"
    r"|425(?![0-9])|nt[-_ ]?10)"
)
#: An inline-XBRL document named for its ticker and a date (aapl-20260627.htm): the date is the report date on all
#: 1,967 10-Q and 10-K documents of 122 filers' lists named so (round 58: a shifted column gave SunocoCorp's 10-Q
#: its 8-K's sunc-20261103.htm).
_DATED_DOCUMENT = re.compile(r"^[a-z][a-z0-9]*-((?:19|20)\d{6})\.htm$")


def _form_agrees(
    form: str,
    report: date | None,
    description: str,
    items: str,
    *,
    document: str = "",
    core: str = "",
    xbrl: bool = False,
    filed: date | None = None,
) -> bool:
    """A filings-list row bears out its form. An 8-K (or 8-K/A) lists the items it reports, and no form outside
    _ITEM_FORMS lists any; a document or description naming a proxy
    statement belongs to the 14A family. A 10-Q or 10-K (or its
    amendment) reports on a period; its primary document is a web page or text file (or not named), no xsl rendering
    and not named for another form (_OTHER_FORM_DOCUMENT); its description names neither the other periodic form nor
    an 8-K; an original's description does not name "/A", and an amendment's is not its original's bare name ("10-K",
    "FORM 10-Q"). Rounds 44, 51 and 54: a Form 144 relabelled 10-K, an 8-K relabelled 10-Q, a Form 4 relabelled 8-K, a
    10-Q relabelled 10-K, 10-Qs given Form 4 renderings (xslF345X03/...xml), AAPL's 10-K served as 10-K/A and KO's
    10-Q/A as a second 10-Q. Of the 4,586 10-Q and 10-K rows and 13,216 8-K rows of 122 filers' lists, none fails;
    descriptions are often empty or generic ("QUARTERLY REPORT", a company name) and 8-K/As are often described
    "8-K", so neither is read further (round 57: such rules refused 41 of the 122 lists whole)."""
    base, letters, page = form.removesuffix("/A"), _letters(description), document.lower()
    if (core and core != form and core not in _CORE_TYPES and not core.startswith("EX-")) or (
        xbrl and base in _NEVER_XBRL
    ):
        return False  # the row's core type names another form, or it carries XBRL its form never does (round 59)
    if base not in _PERIODIC_FAMILY and ("10Q" in letters or "10K" in letters):
        return False  # a 10-Q or 10-K relabelled outside its family keeps its description (round 59)
    if (
        (_ITEM_CODE.search(items) and form not in _ITEM_FORMS)
        or (
            not _PROXY_HOLDERS.match(form)
            and (_PROXY_DOCUMENT.search(page) or "14A" in letters or "PROXYSTATEMENT" in letters)
        )
        or any(not _NAMED_FORM_FAMILIES[n].match(form) for n in _named_forms(description, document))
        or not _document_family_agrees(form, document, filed=filed, xbrl=xbrl, report=report)
    ):
        # a current report's items, a proxy statement's document or description, or a description or document naming
        # another form (round 82: an 11-K served as S-8, a 20-F as 6-K), under another form
        return False
    if base == "8-K":
        return bool(items.strip())
    if base not in _PERIODIC_FORMS:
        return True
    named = "/A" in description.upper().replace(" ", "")
    return not (
        report is None
        or (named and form == base)  # an amendment relabelled as its original
        or (form != base and letters in {_letters(base), "FORM" + _letters(base)})  # an original relabelled amendment
        or ("10Q" if base == "10-K" else "10K") in letters
        or "8K" in letters
        or not _periodic_document(page, report)
    )


def _periodic_document(page: str, report: date | None) -> bool:
    """A 10-Q's or 10-K's primary document is a web page or text file (or not named), no xsl rendering, not named
    for another form, and dated for its report date if named for a ticker and a date: all 4,586 of 122 filers' lists
    are (htm 4,529, none 49, txt 8)."""
    dated = _DATED_DOCUMENT.match(page)
    return not (
        page.startswith("xsl")
        or bool(_OTHER_FORM_DOCUMENT.search(page))
        or (bool(page) and not page.endswith((".htm", ".html", ".txt")))
        or (dated is not None and (report is None or dated.group(1) != report.strftime("%Y%m%d")))
    )


def _letters(text: str) -> str:
    """Upper-case letters and digits only: "10-K", "10K" and "Form 10-K" all contain "10K"."""
    return "".join(c for c in text.upper() if c.isalnum())


def _without_misdated_filings(
    records: list[FundamentalFact],
) -> tuple[list[FundamentalFact], list[FundamentalFact]]:
    """The facts left once misdated filings (see _misdated_filings) are taken out, and the facts taken out."""
    undated = _misdated_filings(records)
    return [f for f in records if f.accession not in undated], [f for f in records if f.accession in undated]


def _misdated_filings(records: list[FundamentalFact]) -> set[str]:
    """Filings whose dates cannot be a filing's: facts of one accession that disagree on its filing date (one filing has
    one date; none of 3,066 accessions of 45 filers do), a filing dated less than MIN_FILING_LAG after the period end
    of its own current column (a 10-Q or 10-K is filed at least 10 days after its period closes on 3,055 of them), or
    a 10-Q or 10-K dated more than MAX_FILING_LAG after it. The point-in-time key of every fact of such a filing is in
    doubt, so all of them are left out."""
    dates: dict[str, set[date]] = {}
    for f in records:
        dates.setdefault(f.accession, set()).add(f.filed)
    out = {a for a, d in dates.items() if len(d) > 1}
    for accession, idx in current_columns(records).items():
        if accession in out or not idx:
            continue
        head = records[idx[0]]
        latest = MAX_FILING_LAG.get(head.form)
        too_late = latest is not None and head.filed > head.period_end + latest
        if head.filed < head.period_end + MIN_FILING_LAG or too_late:
            out.add(accession)
    return out
