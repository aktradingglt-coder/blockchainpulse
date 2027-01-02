"""Scale-error checks for SEC company facts (D-036).

XBRL facts are entered with a scale (units, thousands, millions); a wrong one makes a value exactly a power of 1000 off.
Nothing in a filing marks such a value as wrong, so it is found from the rest of the same EDGAR response: the same
period in other filings, neighbouring periods, sums across periods, the same year's shorter year-to-date, exact
accounting identities, the company's own size, and the filing's own comparatives.
"""

from __future__ import annotations

import functools
import itertools
import math
import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from datetime import date, timedelta

from rd_data.adapters.sec_line_traits import LEARNED_DURATIONS, LEARNED_INSTANTS, LEARNED_NEVER_NEGATIVE
from rd_data.schemas import FundamentalFact

#: How close (in log10) two filings' values must be to a ratio of 10^3, 10^6, ... to count as a scale error.
SCALE_TOLERANCE = 0.02
#: Two filings' amounts for one period exactly 10 or 100 apart (within 10^this, rounding of reported figures) are a
#: slipped decimal, not a restatement; amounts in currency only (a split restates EPS and share counts exactly).
EXACT_DECIMAL_TOLERANCE = 0.0005
#: ... amounts of at least this much (per-share prices, also in currency, are restated exactly by splits).
EXACT_DECIMAL_MIN = 1e6
#: Filings' figures for one period within 10^this of each other are one group when weighing a power-of-1000 dispute.
GROUP_WIDTH = 1.5
#: Neighbouring periods (same concept, unit and duration) a fact is compared with, within NEIGHBOUR_WINDOW_DAYS: a
#: line last reported a decade ago says nothing about this year's scale.
NEIGHBOURS = 4
NEIGHBOUR_WINDOW_DAYS = 5 * 366
#: Orders of magnitude from the neighbours beyond which a fact is flagged (genuine one-offs reach ~3 on real data).
FLAG_DISTANCE = 2.5
#: Flags (not holds) are raised only on the most recent filings, so years-old one-offs do not clutter every response.
FLAG_FILINGS = 4
#: Orders of magnitude from the neighbours beyond which a fact is held whatever the concept (none on real data).
HOLD_DISTANCE = 3.5
#: A concept whose facts usually sit within 10^0.15 (x1.4) of their neighbours is "stable": there, a fact about a power
#: of 1000 (+/- 10^0.5) from its neighbours is held, not just flagged.
STABLE_SPREAD = 0.15
NEAR_POWER = 0.5
#: How much closer (orders of magnitude) to its neighbours the reference filing must be to decide a disagreement.
DECISIVE_MARGIN = 1.0
#: Share of an accession's comparative facts that must be a power of 1000 from other filings to hold the whole filing.
FILING_SCALE_SHARE = 0.5
#: Relative tolerance for "January-June = January-March + April-June" (each value is rounded where it was reported).
ADDITIVITY_TOLERANCE = 0.01
#: Share of a relation's largest term that leaving one side of a repair out must exceed (beyond twice the repaired
#: residual) for that side to count as needed: rounding to the reported unit stays far below it.
NEEDED_SHARE = 1e-4
_CURRENCY = re.compile(r"^[A-Z]{3}$")
#: Held facts needed (with FILING_SCALE_SHARE of the column) before a filing's whole column for one date is held.
COLUMN_MIN_HELD = 3
#: A filing's column for one date is held whole when at least COLUMN_SHIFT_MIN of its currency facts can be compared
#: with their neighbouring periods (other filings; or the filing's own periods within PREVIOUS_WINDOW_DAYS when other
#: filings report too few) and the column sits a power of 1000 from them: the
#: median step within NEAR_POWER of it, and COLUMN_SHIFT_SHARE of the steps within 10^1. A whole statement never moves
#: that way in clean data; for a young filer it is often the only evidence there is.
COLUMN_SHIFT_MIN = 10
COLUMN_SHIFT_SHARE = 0.6
#: A column a power of 10 or 100 off: its median step within 10^COLUMN_DECIMAL_NEAR of the power, and
#: COLUMN_SHIFT_SHARE of its steps within 10^NEAR_POWER. No clean column of the calibration set comes near (the closest,
#: a 2010 META comparative, has a median step of 10^-0.57 with 52% of its steps within 10^0.5 of 10^-1).
COLUMN_DECIMAL_STEPS = frozenset({1, 2})
COLUMN_DECIMAL_NEAR = 0.3
#: A statement a power of 10 or 100 off is at least two facts (one is _decimal_repair's): see _slipped_statement.
STATEMENT_MIN = 2
#: Income to common stock within 10^this of net income is the same figure (_agrees).
TWIN_POWER = 0.05
#: Decimal additivity needs figures of this many significant digits beyond their rounding unit (_decimal_misscaled_in).
PRECISE_DIGITS = 4
#: A relation closed in at least BREAK_HISTORY of the filer's other instances, and in BREAK_SHARE of them, is its own
#: arithmetic: see _unexplained_breaks.
BREAK_HISTORY = 4
BREAK_SHARE = 0.95
_CASH_FLOW_TOTAL = re.compile(r"^NetCashProvidedByUsedIn|^Cash(And)?CashEquivalents.*PeriodIncreaseDecrease")
_CASH_FLOW_LINE = re.compile(
    r"^(NetCashProvidedByUsedIn|Proceeds|Payments|Repayments|IncreaseDecreaseIn|EffectOfExchangeRate|InterestPaid"
    r"|IncomeTaxesPaid|Cash(And)?CashEquivalents.*PeriodIncreaseDecrease)"
)
#: Cash-flow statement lines beyond _CASH_FLOW_LINE: the non-cash adjustments that reconcile net income to operating
#: cash flow. A slipped cash-flow statement carries them with it (GOOGL's deferred taxes and other non-cash items).
_CASH_FLOW_ADJUSTMENT = re.compile(
    r"^(DeferredIncomeTax(es)?(ExpenseBenefit|AndTaxCredits)|OtherNoncash|ShareBasedCompensation|AllocatedShareBased"
    r"|Depreciation|AmortizationOf|OtherOperatingActivities|IncreaseDecreaseInDeferredIncomeTaxes)"
)
#: Facts a statement identity relates, per filing period, at least this many with history, before a statement can be
#: judged as moved against its history (STATEMENT_SHIFT_SHARE of them by the same decimal step or reversed in sign).
STATEMENT_SHIFT_MIN = 6
STATEMENT_SHIFT_SHARE = 0.6
#: For a decimal step, the statement's median must sit at the step from both its history and its own comparatives
#: (within COLUMN_DECIMAL_NEAR), and this share of its facts within NEAR_POWER of it on both: a bank's cash flows
#: swing so far that only 56% of JPM's 2012 statement x10 sits that close, its medians at 10^0.93 and 10^0.89.
STATEMENT_STEP_SHARE = 0.5
PREVIOUS_WINDOW_DAYS = 400
#: A currency fact larger than this multiple of the company's own total assets is held. Across about 400,000 clean
#: us-gaap facts of 15 large filers, outside revenue and cost lines, the largest ratio is 1.5 (XOM gross PP&E); the only
#: larger ones are option intrinsic values entered at the wrong scale (NVDA FY2012-13, MMM Q1-2022: 4.1x to 14.9x).
MAX_ASSETS_MULTIPLE = 3.0
#: Revenue, cost and purchase lines scale with asset turnover (2.3x at most in the clean data, AMZN 2011 revenue),
#: which is higher for low-margin distributors and traders not among the calibration filers: they are held only from
#: this multiple, still far below where a x1000 error lands.
TURNOVER_ASSETS_MULTIPLE = 20.0
_TURNOVER = re.compile(r"Revenue|CostOf|CostsAndExpenses|OperatingExpenses|Purchases|SalesOf")
#: Amounts that are not the company's own and legitimately exceed its balance sheet (derivative notionals, client
#: assets under management or custody), cumulative equity accounts (a long-loss-making company's accumulated deficit
#: and paid-in capital can dwarf what it has left) and the dei taxonomy (public float is a market value) are exempt.
_NOT_BOUNDED_BY_ASSETS = re.compile(r"Notional|UnderManagement|UnderCustody|Custod|Fiduciary")
#: Cumulative equity balances (instants only: their flows are bounded like any other line).
_CUMULATIVE_EQUITY = re.compile(
    r"PaidInCapital|RetainedEarnings|AccumulatedDeficit|StockholdersEquity|TreasuryStockValue"
)
#: Below this total (in the reporting currency) a company's assets say little about the size of its line items.
MIN_ASSETS_FOR_BOUND = 1e7
#: Tax amounts (expense and its parts, reconciliation lines, taxes paid, deferred-tax and uncertain-tax balances) are
#: held from this multiple of total assets: the largest of about 30,000 clean tax facts in 15 large filers is 0.43x.
TAX_ASSETS_MULTIPLE = 1.0
_TAX_AMOUNT = re.compile(
    r"IncomeTax|TaxExpenseBenefit|TaxReconciliation|IncomeTaxesPaid|TaxPaid|UnrecognizedTaxBenefits|DeferredTax"
    r"|ValuationAllowance|TaxCredit"
)
_NOT_A_TAX_AMOUNT = re.compile(r"BeforeIncomeTax|NetOfTax|AfterTax|BeforeTax|NetOfIncomeTax")
#: Changes in a balance (working-capital changes, period increases) and other comprehensive income are held from this
#: multiple of total assets: clean maxima 0.34x, 0.61x and 0.14x respectively.
CHANGE_ASSETS_MULTIPLE = 1.0
_CHANGE = re.compile(r"^IncreaseDecreaseIn|PeriodIncreaseDecrease|^OtherComprehensiveIncome")
#: Cash-flow lines (gross proceeds, payments and repayments; net cash by activity) are held from this multiple: clean
#: maxima 0.96x (AAPL purchases of securities) and 0.72x.
FLOW_ASSETS_MULTIPLE = 2.0
_FLOW = re.compile(r"^(Proceeds|Payments|Repayments)|^NetCashProvidedByUsedIn")
#: Headline totals whose sign filers do not re-tag between filings: a sign disagreement or a sign-only break of a
#: period sum in these is checked (in other lines, conventions for OCI, hedge and allowance amounts flip often).
SIGN_CHECKED = frozenset(
    {
        "NetIncomeLoss",
        "ProfitLoss",
        "OperatingIncomeLoss",
        "GrossProfit",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        "IncomeTaxExpenseBenefit",
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInInvestingActivities",
        "NetCashProvidedByUsedInFinancingActivities",
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "CostOfRevenue",
        "OperatingExpenses",
        "ComprehensiveIncomeNetOfTax",
        "RevenuesNetOfInterestExpense",
        # equity balances: no period in the 15 filers' clean data is reported with opposite signs by two filings
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "RetainedEarningsAccumulatedDeficit",
        "AccumulatedOtherComprehensiveIncomeLossNetOfTax",
    }
)
#: Headline lines that are never 0: a 0 has no logarithm, so the scale and relation checks skip it (round 39: revenue,
#: net income, assets, cash or equity set to 0 in a newest filing were served fresh). Of 184,903 genuine 10-K and 10-Q
#: facts of these concepts of 45 filers, one is 0 (BAC's 2008 assets, in a 2011 10-K). Lines a filer can genuinely
#: report as 0 (dividends, debt, lease and amortization lines, EPS, income tax) are not listed, nor CostOfRevenue,
#: which ORCL genuinely reports as 0 (CostOfGoodsAndServicesSold is never 0 on them). A zero EPS is judged beside its
#: filing's income and shares instead (_zero_eps).
NEVER_ZERO = frozenset(
    {
        "Assets",
        "AssetsCurrent",
        "Liabilities",
        "LiabilitiesCurrent",
        "LiabilitiesAndStockholdersEquity",
        "StockholdersEquity",
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "CostOfGoodsAndServicesSold",
        "GrossProfit",
        "CostsAndExpenses",
        "OperatingExpenses",
        "OperatingIncomeLoss",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "NetIncomeLoss",
        "ProfitLoss",
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInInvestingActivities",
        "NetCashProvidedByUsedInFinancingActivities",
        "WeightedAverageNumberOfSharesOutstandingBasic",
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "CommonStockSharesOutstanding",
    }
)
#: When the sign history does not single out one side of a sign error, hold every candidate (True) or none (False).
SIGN_UNDECIDED_HOLDS = False
#: Balances, totals, expenses and outflows that cannot be negative: of 66,747 clean 10-K and 10-Q facts of these
#: concepts in 15 large filers, one is (C's Q4-2020 cost of revenue, -46M). A negative one is a sign error and is held.
NEVER_NEGATIVE = frozenset(
    {
        "Assets",
        "AssetsCurrent",
        "AssetsNoncurrent",
        "Liabilities",
        "LiabilitiesCurrent",
        "LiabilitiesAndStockholdersEquity",
        "CashAndCashEquivalentsAtCarryingValue",
        "Cash",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
        "PropertyPlantAndEquipmentNet",
        "PropertyPlantAndEquipmentGross",
        "Goodwill",
        "IntangibleAssetsNetExcludingGoodwill",
        "InventoryNet",
        "AccountsReceivableNetCurrent",
        "AccountsPayableCurrent",
        "LongTermDebt",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "CostOfRevenue",
        "CostOfGoodsAndServicesSold",
        "CommonStockValue",
        "NoninterestExpense",
        "InterestAndDividendIncomeOperating",
        "InterestIncomeOperating",
        "CommonStockSharesOutstanding",
        "WeightedAverageNumberOfSharesOutstandingBasic",
        # round 33: none negative in 41,000+ facts of 45 filers (data to 2026-12-29)
        "WeightedAverageNumberOfDilutedSharesOutstanding",
        "WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
        "EntityCommonStockSharesOutstanding",
        "CommonStockDividendsPerShareDeclared",
        "CommonStockDividendsPerShareCashPaid",
        # round 78: cover and footnote share lines, sign-reversed in the newest filing and served fresh at 8 of 8
        # filers (AAPL's public float as -3.6 trillion); of the 10-K and 10-Q facts of 123 filers none is negative
        # (public float 1,885; shares authorized 10,500; par value 10,063; antidilutive securities 8,265; preferred
        # shares authorized 7,198, issued 5,199, outstanding 4,165; preferred par value 6,038; treasury shares
        # 1,979; the dilutive adjustment 5,090) but 2 of 10,529 shares issued, one filer's own sign error (GAP 2014)
        "EntityPublicFloat",
        "CommonStockSharesIssued",
        "CommonStockSharesAuthorized",
        "CommonStockParOrStatedValuePerShare",
        "AntidilutiveSecuritiesExcludedFromComputationOfEarningsPerShareAmount",
        "PreferredStockSharesAuthorized",
        "PreferredStockSharesIssued",
        "PreferredStockSharesOutstanding",
        "PreferredStockParOrStatedValuePerShare",
        "TreasuryStockCommonShares",
        "WeightedAverageNumberDilutedSharesOutstandingAdjustment",
        # expenses and outflows, none negative in the same filers' clean 10-K and 10-Q facts (round 26); total
        # revenue stays out (asset managers can report it negative), and a statement flipped whole is found through
        # its expenses (_flipped_statements)
        "CostsAndExpenses",
        "OperatingExpenses",
        "ResearchAndDevelopmentExpense",
        "SellingGeneralAndAdministrativeExpense",
        "GeneralAndAdministrativeExpense",
        "SellingAndMarketingExpense",
        "MarketingAndAdvertisingExpense",
        "LaborAndRelatedExpense",
        "InterestExpenseOperating",
        "InterestExpenseDeposits",
        "AllocatedShareBasedCompensationExpense",
        "DepreciationDepletionAndAmortization",
        "AmortizationOfIntangibleAssets",
        "PaymentsToAcquirePropertyPlantAndEquipment",
        "PaymentsOfDividends",
        "PaymentsOfDividendsCommonStock",
        "InterestPaidNet",
        # balance-sheet lines, none negative in the same filers' clean facts (round 27); equity, retained earnings,
        # treasury stock, minority interest and deferred taxes are reported negative by some
        "LongTermDebtNoncurrent",
        "LongTermDebtCurrent",
        "LiabilitiesNoncurrent",
        "OperatingLeaseLiabilityNoncurrent",
        "OperatingLeaseRightOfUseAsset",
        "AccruedLiabilitiesCurrent",
        "OtherLiabilitiesNoncurrent",
        "OtherAssetsNoncurrent",
        "OtherAssetsCurrent",
        "OtherLiabilitiesCurrent",
        "ContractWithCustomerLiabilityCurrent",
        "MarketableSecuritiesCurrent",
        "MarketableSecuritiesNoncurrent",
        "CommercialPaper",
        "Deposits",
        "LoansAndLeasesReceivableNetReportedAmount",
        "AdditionalPaidInCapital",
        "AdditionalPaidInCapitalCommonStock",
        "CommonStocksIncludingAdditionalPaidInCapital",
        "AccountsPayableAndAccruedLiabilitiesCurrent",
        "EmployeeRelatedLiabilitiesCurrent",
        "DeferredRevenueCurrent",
        "DeferredRevenueNoncurrent",
        "FinanceLeaseLiabilityNoncurrent",
        "ShortTermBorrowings",
        "LongTermDebtAndCapitalLeaseObligations",
        "AvailableForSaleSecuritiesDebtSecurities",
        "HeldToMaturitySecurities",
        "TradingSecurities",
        "FederalFundsPurchasedAndSecuritiesSoldUnderAgreementsToRepurchase",
        "OtherLiabilities",
        "OtherAssets",
        "PrepaidExpenseAndOtherAssetsCurrent",
    }
)
#: Largest identity system (terms sharing identities, e.g. the 12-line income-tax table) solved by search.
MAX_IDENTITY_TERMS = 14
#: A group of facts this close to its own history (orders of magnitude) is taken as correctly scaled.
CONSISTENT_DISTANCE = 1.0
#: Exact US-GAAP identities, checked within one filing and period: total = sum of parts. Applied only where every term
#: is reported; on the recorded AMZN facts all 261 instances hold to within 1%.
IDENTITIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("IncomeTaxExpenseBenefit", ("CurrentIncomeTaxExpenseBenefit", "DeferredIncomeTaxExpenseBenefit")),
    (
        "CurrentIncomeTaxExpenseBenefit",
        ("CurrentFederalTaxExpenseBenefit", "CurrentStateAndLocalTaxExpenseBenefit", "CurrentForeignTaxExpenseBenefit"),
    ),
    (
        "DeferredIncomeTaxExpenseBenefit",
        (
            "DeferredFederalIncomeTaxExpenseBenefit",
            "DeferredStateAndLocalIncomeTaxExpenseBenefit",
            "DeferredForeignIncomeTaxExpenseBenefit",
        ),
    ),
    (
        "IncomeTaxExpenseBenefit",
        (
            "FederalIncomeTaxExpenseBenefitContinuingOperations",
            "StateAndLocalIncomeTaxExpenseBenefitContinuingOperations",
            "ForeignIncomeTaxExpenseBenefitContinuingOperations",
        ),
    ),
    (
        "FederalIncomeTaxExpenseBenefitContinuingOperations",
        ("CurrentFederalTaxExpenseBenefit", "DeferredFederalIncomeTaxExpenseBenefit"),
    ),
    (
        "StateAndLocalIncomeTaxExpenseBenefitContinuingOperations",
        ("CurrentStateAndLocalTaxExpenseBenefit", "DeferredStateAndLocalIncomeTaxExpenseBenefit"),
    ),
    (
        "ForeignIncomeTaxExpenseBenefitContinuingOperations",
        ("CurrentForeignTaxExpenseBenefit", "DeferredForeignIncomeTaxExpenseBenefit"),
    ),
    (
        "IncomeTaxesPaidNet",
        (
            "IncomeTaxPaidFederalAfterRefundReceived",
            "IncomeTaxPaidStateAndLocalAfterRefundReceived",
            "IncomeTaxPaidForeignAfterRefundReceived",
        ),
    ),
    (
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign",
        ),
    ),
    (
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        (
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesDomestic",
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesForeign",
        ),
    ),
    ("SellingGeneralAndAdministrativeExpense", ("SellingAndMarketingExpense", "GeneralAndAdministrativeExpense")),
    ("LiabilitiesAndStockholdersEquity", ("Assets",)),
)
#: A filing's comparatives for a line (at least MIN_COMPARATIVES of them, e.g. a 10-K's two prior years) must agree
#: within this many orders of magnitude to vouch for its scale. One comparative (a 10-Q's prior-year quarter) proves
#: nothing about a line that moves a lot.
MIN_COMPARATIVES = 2
COMPARATIVE_SPREAD = 0.5
#: Statement identities with signs: (concept, coefficient) terms summing to zero within one filing and period. Each
#: held on every instance, or all but a handful, of the clean company facts of 15 large filers (D-036).
#: A term of a signed identity: the concepts that may report it (first reported wins), its coefficient, and whether the
#: identity holds without it (an exchange-rate line a filer with no foreign cash does not report).
_Term = tuple[tuple[str, ...], float, bool]


def _log_quotient(top: float, bottom: float) -> float | None:
    """log10 |top / bottom| with the logs taken apart, so a subnormal or huge fact is judged rather than its quotient
    underflowing to 0 (round 51: EPS 5e-324 raised a domain error that became an outage); None for a zero or a
    value that is no number."""
    if not (0 < abs(top) < math.inf and 0 < abs(bottom) < math.inf):
        return None
    return math.log10(abs(top)) - math.log10(abs(bottom))


def _term(*concepts: str, coef: float, optional: bool = False) -> _Term:
    return (concepts, coef, optional)


def _absent(*concepts: str) -> _Term:
    """A condition, not a term: the identity applies only to a filing and period that report none of these."""
    return (concepts, 0.0, True)


_CASH_CHANGE = (
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
    "CashAndCashEquivalentsPeriodIncreaseDecrease",
    # including the disposal group's cash: read where the filer's history closes it (_preferred_signed)
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect"
    "DisposalGroupIncludingDiscontinuedOperations",
)
_CASH_CHANGE_BEFORE_FX = (
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect",
    "CashAndCashEquivalentsPeriodIncreaseDecreaseExcludingExchangeRateEffect",
)
_FX_ON_CASH = (
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAnd"
    "DiscontinuedOperations",
    "EffectOfExchangeRateOnCashAndCashEquivalents",
    # CSCO's tag (round 83: its operating cash flow x10 was served though its statement closes with it)
    "EffectOfExchangeRateOnCashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsDisposalGroupIncluding"
    "DiscontinuedOperations",
)
_REVENUE = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet")
_BANK_PRETAX = (
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
)
#: Lines that swing on their own (non-operating income): one held does not carry the totals of its relations with it,
#: whose own repairs catch it when it slipped (AMZN's genuine 2026 non-operating income, held beside an earlier
#: filing ÷1000, carried its whole genuine half-year statement through pre-tax = operating + non-operating income).
_SWINGING = frozenset({"NonoperatingIncomeExpense", "OtherNonoperatingIncomeExpense"})
#: Net and comprehensive income: flipped together (with OCI and EPS) beside a genuine pre-tax income and tax, they
#: close their own relations and break only net income = pre-tax income - tax (_statement_repair).
_HEADLINE_INCOME = frozenset(
    {"NetIncomeLoss", "ProfitLoss", "ComprehensiveIncomeNetOfTax", "IncomeLossFromContinuingOperations"}
)
_AFTER_TAX = (
    "IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest",
    "IncomeLossFromContinuingOperations",
    "ProfitLoss",
    "NetIncomeLoss",
)
_DISCONTINUED = (
    "IncomeLossFromDiscontinuedOperationsNetOfTaxAttributableToReportingEntity",
    "IncomeLossFromDiscontinuedOperationsNetOfTax",
)
#: A sign-flip repair must close its relations to within this share of the largest term: reported figures are exact up
#: to rounding, and a flip that merely lands inside ADDITIVITY_TOLERANCE is a coincidence, not evidence.
FLIP_TOLERANCE = 0.001
#: Single-fact rescales tried, exactly as sign flips are, on relations no power-of-1000 rescale explains.
DECIMAL_FACTORS = (10.0, 100.0, 0.1, 0.01)
#: Group rescales tried by _repair, each with whether the repaired relations must close exactly (FLIP_TOLERANCE).
POWER_RESCALES: tuple[tuple[float, bool], ...] = tuple((1000.0**k, False) for k in (-2, -1, 1, 2))
DECIMAL_RESCALES: tuple[tuple[float, bool], ...] = tuple((factor, True) for factor in DECIMAL_FACTORS)
_CAPITAL: tuple[tuple[_Term, ...], ...] = (
    (
        _term("CommonStockValue", coef=-1.0, optional=True),
        _term("AdditionalPaidInCapital", "AdditionalPaidInCapitalCommonStock", coef=-1.0),
    ),
    (_term("CommonStocksIncludingAdditionalPaidInCapital", coef=-1.0),),
    # no-par common stock that includes paid-in capital, tagged as common stock alone (XOM)
    (
        _term("CommonStockValue", coef=-1.0),
        _absent(
            "AdditionalPaidInCapital",
            "AdditionalPaidInCapitalCommonStock",
            "CommonStocksIncludingAdditionalPaidInCapital",
        ),
    ),
)


#: Preferred stock, at par or (banks: JPM, BAC) including its paid-in capital.
_PREFERRED = (
    "PreferredStockValue",
    "PreferredStockIncludingAdditionalPaidInCapitalNetOfDiscount",
    "PreferredStockIncludingAdditionalPaidInCapital",
)


def _equity_components(capital: tuple[_Term, ...], *, treasury: float, aoci: float) -> tuple[_Term, ...]:
    return (
        _term("StockholdersEquity", coef=1.0),
        *capital,
        _term(*_PREFERRED, coef=-1.0, optional=True),
        _term("TreasuryStockValue", "TreasuryStockCommonValue", coef=treasury, optional=True),
        _term("AccumulatedOtherComprehensiveIncomeLossNetOfTax", coef=aoci, optional=True),
        _term("RetainedEarningsAccumulatedDeficit", coef=-1.0),
    )


SIGNED_IDENTITIES: tuple[tuple[_Term, ...], ...] = (
    (
        _term(*_CASH_CHANGE, coef=1.0),
        _term("NetCashProvidedByUsedInOperatingActivities", coef=-1.0),
        _term("NetCashProvidedByUsedInInvestingActivities", coef=-1.0),
        _term("NetCashProvidedByUsedInFinancingActivities", coef=-1.0),
        _term(*_FX_ON_CASH, coef=-1.0, optional=True),
    ),
    (  # the change in cash before exchange-rate effects: HD tags only this one (round 36)
        _term(*_CASH_CHANGE_BEFORE_FX, coef=1.0),
        _term("NetCashProvidedByUsedInOperatingActivities", coef=-1.0),
        _term("NetCashProvidedByUsedInInvestingActivities", coef=-1.0),
        _term("NetCashProvidedByUsedInFinancingActivities", coef=-1.0),
    ),
    (
        _term("ComprehensiveIncomeNetOfTax", coef=1.0),
        _term("NetIncomeLoss", coef=-1.0),
        _term(
            "OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToParent",
            "OtherComprehensiveIncomeLossNetOfTax",
            coef=-1.0,
        ),
    ),
    (
        _term("ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest", coef=1.0),
        _term("ProfitLoss", coef=-1.0),
        _term("OtherComprehensiveIncomeLossNetOfTax", coef=-1.0),
    ),
    (
        _term("ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest", coef=1.0),
        _term("ComprehensiveIncomeNetOfTax", coef=-1.0),
        _term("ComprehensiveIncomeNetOfTaxAttributableToNoncontrollingInterest", coef=-1.0),
    ),
    # comprehensive income including NCI = net income + the NCI's share + OCI (in total, or the parent's and the NCI's),
    # for filers that tag no ProfitLoss line (C, WFC)
    *(
        (
            _term("ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest", coef=1.0),
            _term("NetIncomeLoss", coef=-1.0),
            _term("NetIncomeLossAttributableToNoncontrollingInterest", coef=-1.0),
            *oci,
        )
        for oci in (
            (_term("OtherComprehensiveIncomeLossNetOfTax", coef=-1.0),),
            (
                _term("OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToParent", coef=-1.0),
                _term("OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToNoncontrollingInterest", coef=-1.0),
            ),
        )
    ),
    (
        _term("ProfitLoss", coef=1.0),
        _term("NetIncomeLoss", coef=-1.0),
        _term("NetIncomeLossAttributableToNoncontrollingInterest", coef=-1.0),
    ),
    (  # net income = income from continuing operations + discontinued operations (the parent's shares)
        _term("NetIncomeLoss", coef=1.0),
        _term("IncomeLossFromContinuingOperations", coef=-1.0),
        _term(*_DISCONTINUED, coef=-1.0, optional=True),
    ),
    # income from continuing operations including NCI = the parent's share + the NCI's share (of continuing operations,
    # or tagged as the NCI's share of net income)
    *(
        (
            _term("IncomeLossFromContinuingOperationsIncludingPortionAttributableToNoncontrollingInterest", coef=1.0),
            _term("IncomeLossFromContinuingOperations", coef=-1.0),
            _term(nci, coef=-1.0),
        )
        for nci in (
            "IncomeLossFromContinuingOperationsAttributableToNoncontrollingEntity",
            "NetIncomeLossAttributableToNoncontrollingInterest",
        )
    ),
    (  # income from continuing operations (or net income) = pre-tax income (equity-method income included) - tax
        _term(*_AFTER_TAX, coef=1.0),
        _term("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", coef=-1.0),
        _term("IncomeTaxExpenseBenefit", coef=1.0),
    ),
    (  # the same, before equity-method income, which is then added after tax
        _term(*_AFTER_TAX, coef=1.0),
        _term(
            "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
            coef=-1.0,
        ),
        _term("IncomeTaxExpenseBenefit", coef=1.0),
        _term("IncomeLossFromEquityMethodInvestments", coef=-1.0, optional=True),
    ),
    (  # pre-tax income = operating income + non-operating income
        _term(*_BANK_PRETAX, coef=1.0),
        _term("OperatingIncomeLoss", coef=-1.0),
        _term("NonoperatingIncomeExpense", coef=-1.0),
    ),
    (  # pre-tax income = revenue - all costs and expenses (filers whose costs include non-operating items)
        _term("IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest", coef=1.0),
        _term(*_REVENUE, coef=-1.0),
        _term("CostsAndExpenses", coef=1.0),
    ),
    (
        _term("OtherComprehensiveIncomeLossCashFlowHedgeGainLossAfterReclassificationAndTax", coef=1.0),
        _term("OtherComprehensiveIncomeLossCashFlowHedgeGainLossBeforeReclassificationAfterTax", coef=-1.0),
        _term("OtherComprehensiveIncomeLossCashFlowHedgeGainLossReclassificationAfterTax", coef=1.0),
    ),
    (
        _term("OtherComprehensiveIncomeLossAvailableForSaleSecuritiesAdjustmentNetOfTax", coef=1.0),
        _term("OtherComprehensiveIncomeUnrealizedHoldingGainLossOnSecuritiesArisingDuringPeriodNetOfTax", coef=-1.0),
        _term("OtherComprehensiveIncomeLossReclassificationAdjustmentFromAOCIForSaleOfSecuritiesNetOfTax", coef=1.0),
    ),
    (
        _term("GrossProfit", coef=1.0),
        _term("RevenueFromContractWithCustomerExcludingAssessedTax", coef=-1.0),
        _term("CostOfGoodsAndServicesSold", coef=1.0),
    ),
    (_term("GrossProfit", coef=1.0), _term("Revenues", coef=-1.0), _term("CostOfRevenue", coef=1.0)),
    (
        _term("OperatingIncomeLoss", coef=1.0),
        _term("GrossProfit", coef=-1.0),
        _term("OperatingExpenses", coef=1.0),
    ),
    (
        _term("OperatingIncomeLoss", coef=1.0),
        _term(*_REVENUE, coef=-1.0),
        _term("CostsAndExpenses", coef=1.0),
    ),
    (  # a bank's revenue = net interest income + noninterest income
        _term("Revenues", coef=1.0),
        _term("InterestIncomeExpenseNet", coef=-1.0),
        _term("NoninterestIncome", coef=-1.0),
    ),
    (  # the same, where the bank tags its total as net revenue (JPM, WFC)
        _term("RevenuesNetOfInterestExpense", coef=1.0),
        _term("InterestIncomeExpenseNet", coef=-1.0),
        _term("NoninterestIncome", coef=-1.0),
    ),
    (  # a bank's net interest income = interest income - interest expense
        _term("InterestIncomeExpenseNet", coef=1.0),
        _term("InterestAndDividendIncomeOperating", "InterestIncomeOperating", coef=-1.0),
        _term("InterestExpense", "InterestExpenseOperating", coef=1.0),
    ),
    # a bank's pre-tax income = net revenue (as either total, or as its two parts) - provision for credit losses -
    # noninterest expense
    *(
        (
            _term(*_BANK_PRETAX, coef=1.0),
            *revenue,
            _term("ProvisionForLoanLeaseAndOtherLosses", "ProvisionForLoanAndLeaseLosses", coef=1.0),
            _term("NoninterestExpense", coef=1.0),
        )
        for revenue in (
            (_term("RevenuesNetOfInterestExpense", coef=-1.0),),
            (_term("Revenues", coef=-1.0),),
            (_term("InterestIncomeExpenseNet", coef=-1.0), _term("NoninterestIncome", coef=-1.0)),
        )
    ),
    # net interest income after the provision = net interest income - the provision (in total at JPM and WFC, for loan
    # losses alone at C: before CECL as ProvisionForLoanLossesExpensed, since as the loans' credit-loss expense)
    *(
        (
            _term("InterestIncomeExpenseAfterProvisionForLoanLoss", coef=1.0),
            _term("InterestIncomeExpenseNet", coef=-1.0),
            _term(provision, coef=1.0),
        )
        for provision in (
            "ProvisionForLoanLeaseAndOtherLosses",
            "ProvisionForLoanLossesExpensed",
            "FinancingReceivableExcludingAccruedInterestCreditLossExpenseReversal",
        )
    ),
    (
        _term("Revenues", coef=1.0),
        _term("RevenueFromContractWithCustomerExcludingAssessedTax", coef=-1.0),
        _term("RevenueNotFromContractWithCustomer", coef=-1.0),
    ),
    # liabilities and equity = liabilities + equity (including NCI, or the parent's and the NCI apart) + temporary
    # equity where reported (in total, or as the parent's and the redeemable NCI apart)
    *(
        (
            _term("LiabilitiesAndStockholdersEquity", coef=1.0),
            _term("Liabilities", coef=-1.0),
            *equity,
            *temporary,
        )
        for equity in (
            (
                _term(
                    "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
                    "StockholdersEquity",
                    coef=-1.0,
                ),
            ),
            (_term("StockholdersEquity", coef=-1.0), _term("MinorityInterest", coef=-1.0)),
        )
        for temporary in (
            (
                _term(
                    "TemporaryEquityCarryingAmountIncludingPortionAttributableToNoncontrollingInterests",
                    coef=-1.0,
                    optional=True,
                ),
            ),
            (
                _term("TemporaryEquityCarryingAmountAttributableToParent", coef=-1.0, optional=True),
                _term("RedeemableNoncontrollingInterestEquityCarryingAmount", coef=-1.0, optional=True),
            ),
        )
    ),
    (
        _term("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", coef=1.0),
        _term("StockholdersEquity", coef=-1.0),
        _term("MinorityInterest", coef=-1.0),
    ),
    # equity = common stock + paid-in capital (or the two as one line) + preferred - treasury stock + AOCI + retained
    # earnings
    *(_equity_components(capital, treasury=1.0, aoci=-1.0) for capital in _CAPITAL),
    (_term("Assets", coef=1.0), _term("AssetsCurrent", coef=-1.0), _term("AssetsNoncurrent", coef=-1.0)),
    (
        _term("Liabilities", coef=1.0),
        _term("LiabilitiesCurrent", coef=-1.0),
        _term("LiabilitiesNoncurrent", coef=-1.0),
    ),
)
#: The same relation under a sign convention filers do use (treasury stock tagged as a negative amount: GE re-tagged
#: it so in 2015). It is never repaired itself; where it closes exactly as reported it vetoes a false sign repair of
#: the treasury line. AOCI has no such convention in the calibration set (the opposite sign closes 1 clean instance of
#: 1,741, by coincidence), so AOCI flips stay repairable.
CONVENTION_VARIANTS: tuple[tuple[_Term, ...], ...] = (
    *(_equity_components(capital, treasury=-1.0, aoci=-1.0) for capital in _CAPITAL),
    # the NCI's share of OCI tagged with the opposite sign (C, 2011-14 filings), likewise veto-only
    (
        _term("ComprehensiveIncomeNetOfTaxIncludingPortionAttributableToNoncontrollingInterest", coef=1.0),
        _term("NetIncomeLoss", coef=-1.0),
        _term("NetIncomeLossAttributableToNoncontrollingInterest", coef=-1.0),
        _term("OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToParent", coef=-1.0),
        _term("OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToNoncontrollingInterest", coef=1.0),
    ),
)
#: Relations that hold at a level of the filer's own rather than exactly, as (numerator, denominator) products: EPS x
#: weighted shares = net income to common stock, and cash is nearly all of cash including restricted cash (within
#: 10^0.3). Stock splits move EPS and shares together and leave the level alone. A term may name alternatives, the first
#: the filing reports counting: income available to common stock where tagged, else net income, which preferred
#: dividends move a power of 10 from EPS x shares in a lean year (BAC 2011: $1.4bn of net income, $0.01 a share).
#: Cash's share of cash including restricted cash moves at most 10^0.27 from a filer's usual level in clean data (META,
#: 2026); a move this large is a slipped decimal in one of the two.
CASH_SHARE_MOVE = 0.5
EPS_DILUTION_MOVE = 0.5
_TO_COMMON = "NetIncomeLossAvailableToCommonStockholders"
_DILUTED_INCOME = (f"{_TO_COMMON}Diluted", f"{_TO_COMMON}Basic", "NetIncomeLoss")
_BASIC_INCOME = (f"{_TO_COMMON}Basic", "NetIncomeLoss")
RATIOS: tuple[tuple[tuple[str | tuple[str, ...], ...], tuple[str | tuple[str, ...], ...], float | None], ...] = (
    (("EarningsPerShareDiluted", "WeightedAverageNumberOfDilutedSharesOutstanding"), (_DILUTED_INCOME,), None),
    (("EarningsPerShareBasic", "WeightedAverageNumberOfSharesOutstandingBasic"), (_BASIC_INCOME,), None),
    # diluted EPS against basic shares (dilution moves the level by under 10^0.05), for filers that tag no diluted
    # share count (XOM)
    (("EarningsPerShareDiluted", "WeightedAverageNumberOfSharesOutstandingBasic"), (_DILUTED_INCOME,), None),
    # diluted EPS sits within 10^0.3 of basic EPS in clean data (cents rounding of small EPS; dilution itself <10^0.1)
    (("EarningsPerShareDiluted",), ("EarningsPerShareBasic",), EPS_DILUTION_MOVE),
    *(
        (("CashAndCashEquivalentsAtCarryingValue",), (total,), CASH_SHARE_MOVE)
        for total in (
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
            "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
        )
    ),
)
#: An EPS ratio this many powers of 10 from the filer's usual level (within RATIO_TOLERANCE) is a slipped decimal:
#: preferred dividends still move the level of a bank that tags no income to common stock by up to 10^1.5 (C, 2009),
#: but no clean instance of the calibration set sits within the tolerance of either step (BAC 2011, 10^-1.09 against
#: net income in the history its own 10-K had, sits at 10^0.09 against income to common); larger steps are powers of
#: 1000 that the other checks own.
#: EPS of any size counts (cents rounding moves the level by 10^0.3 at most).
RATIO_STEPS = frozenset({1, 2})
RATIO_TOLERANCE = 0.1
#: Never-negative totals and never-negative parts of them. A part over PART_BOUND times its total is a slip; parts of
#: the tight totals are bound closer, at TIGHT_PART_BOUND (below). On the 15 calibration filers no clean part exceeds
#: its total by more than 6% (MMM's Q3-2022 cost of revenue over its costs and expenses; BAC tags one 2008 total of
#: assets as 0).
_ASSET_PARTS = (
    "AssetsCurrent",
    "AssetsNoncurrent",
    "CashAndCashEquivalentsAtCarryingValue",
    "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    "PropertyPlantAndEquipmentNet",
    "Goodwill",
    "IntangibleAssetsNetExcludingGoodwill",
    "InventoryNet",
    "AccountsReceivableNetCurrent",
    "LoansAndLeasesReceivableNetReportedAmount",
    "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss",
    "AvailableForSaleSecuritiesDebtSecurities",
    "HeldToMaturitySecurities",
)
PART_BOUNDS: dict[str, tuple[str, ...]] = {
    "Assets": _ASSET_PARTS,
    "LiabilitiesAndStockholdersEquity": (*_ASSET_PARTS, "Deposits"),
    "Liabilities": ("LiabilitiesCurrent", "AccountsPayableCurrent", "LongTermDebt", "Deposits"),
    "AssetsCurrent": ("CashAndCashEquivalentsAtCarryingValue", "InventoryNet", "AccountsReceivableNetCurrent"),
    "LiabilitiesCurrent": ("AccountsPayableCurrent",),
    "CostsAndExpenses": ("CostOfRevenue", "CostOfGoodsAndServicesSold"),
}
PART_BOUND = 2.0
#: Totals no genuine part ever exceeds: on 123 genuine filers every part of assets, of liabilities and equity, of
#: current assets and of current liabilities is at most 1.000 of its total (a shell whose only asset is cash; PP&E
#: reaches 0.992, AFS securities 0.979, goodwill 0.795), where parts of liabilities reach 467 times it and cost of
#: revenue 1.059 of costs and expenses. A part over TIGHT_PART_BOUND times one of these (1% for rounding) is a slip
#: (round 55: an asset part x10 landing between 1 and 2 times total assets was served at 25 of 39 filers, MSFT's
#: goodwill 1,196B for 120B; at 1.1 BA's goodwill at 1.041 times its assets was still served).
TIGHT_PART_BOUND = 1.01
_TIGHT_TOTALS = frozenset({"Assets", "LiabilitiesAndStockholdersEquity", "AssetsCurrent", "LiabilitiesCurrent"})
#: Totals that equal each other in every balance sheet: a slip in one held by a part bound is the other's too.
_TWIN_TOTALS = ("Assets", "LiabilitiesAndStockholdersEquity")
#: Instances needed to know a filer's usual level.
MIN_RATIO_INSTANCES = 4
#: A filer whose ratio level moved by a unit change (shares counted in millions: MCD's recent filings sit 10^6 from the
#: rest of its history) has two usual levels: an instance more than RATIO_REGIME from the whole history's whose
#: RATIO_RECENT nearest earlier instances sit there too is judged against those (round 61: MCD's diluted and basic EPS
#: x10 sat 10^5 from its history and were served).
RATIO_REGIME = 2.5
RATIO_RECENT = 8
#: The recent instances must agree on their level (within this many powers of 10): across the change itself they
#: straddle both levels, and their median is neither.
RATIO_RECENT_SPREAD = 1.0
#: How close to its usual level an EPS instance must sit for a held term to have carried the others with it.
RATIO_MOVED_TOGETHER = 0.3
#: Statutory tax in the rate reconciliation = statutory rate x pre-tax income (whichever pre-tax total is reported).
STATUTORY_RATE = "EffectiveIncomeTaxRateReconciliationAtFederalStatutoryIncomeTaxRate"
STATUTORY_AMOUNT = "IncomeTaxReconciliationIncomeTaxExpenseBenefitAtFederalStatutoryIncomeTaxRate"
PRETAX_TOTALS = (
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
)
#: Rate-reconciliation lines (currency amounts, the statutory amount included): total tax = their signed sum.
_RECONCILING = ("IncomeTaxReconciliation", "EffectiveIncomeTaxRateReconciliation")
_OCI_TOTALS = (
    "OtherComprehensiveIncomeLossNetOfTax",
    "OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToParent",
)


def _oci_part(concept: str) -> bool:
    """An after-tax OCI component (not a total, not a pre-tax, tax or arising/reclassification sub-line)."""
    inner = concept.replace("AfterReclassification", "")
    return (
        concept.startswith("OtherComprehensiveIncome")
        and concept.endswith(("NetOfTax", "AfterReclassificationAndTax"))
        and concept not in _OCI_TOTALS
        and "Parent" not in concept
        and "Reclassification" not in inner
        and "Arising" not in concept
    )


def _oci_parent_part(concept: str) -> bool:
    return (
        concept.startswith("OtherComprehensiveIncome")
        and concept.endswith(("PortionAttributableToParent", "Parent"))
        and concept not in _OCI_TOTALS
    )


def _utb_movement(concept: str) -> bool:
    return concept.startswith("UnrecognizedTaxBenefits") and any(
        w in concept for w in ("Increase", "Decrease", "Reduction")
    )


#: Relations learned per filing (_learned_relations): (total, is a line, balance for a rollforward or None).
LEARNED: tuple[tuple[str | None, Callable[[str], bool], str | None], ...] = (
    ("IncomeTaxExpenseBenefit", lambda c: c.startswith(_RECONCILING), None),
    ("OtherComprehensiveIncomeLossNetOfTax", _oci_part, None),
    ("OtherComprehensiveIncomeLossNetOfTaxPortionAttributableToParent", _oci_parent_part, None),
    (None, _utb_movement, "UnrecognizedTaxBenefits"),
)
_LEARNED_PREFIXES = (*_RECONCILING, "OtherComprehensiveIncome", "UnrecognizedTaxBenefits")
#: Most lines a learned relation may have (signs are searched exhaustively).
MAX_LEARNED_LINES = 12
#: Largest group of facts tried as the mis-scaled side of a system larger than MAX_IDENTITY_TERMS.
MAX_GROUP_IN_LARGE_SYSTEM = 3
#: (change over a period, balance): the change equals the closing minus the opening balance, from the same filing.
CHANGES: tuple[tuple[str, str], ...] = (
    ("GoodwillPeriodIncreaseDecrease", "Goodwill"),
    (
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ),
    (  # filers with disposal groups state the cash the change runs between including them (GE, TSLA)
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsPeriodIncreaseDecreaseIncludingExchangeRateEffect",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalentsIncludingDisposalGroupAndDiscontinuedOperations",
    ),
    # before restricted cash joined the statement (ASU 2016-18, filings before 2018), the change in cash alone
    ("CashAndCashEquivalentsPeriodIncreaseDecrease", "CashAndCashEquivalentsAtCarryingValue"),
    # ... and including discontinued operations' cash (GE 2015)
    (
        "CashAndCashEquivalentsPeriodIncreaseDecrease",
        "CashAndCashEquivalentsAtCarryingValueIncludingDiscontinuedOperations",
    ),
)
#: A balance (instant fact) in a recent filing that moved more than 10^INSTANT_FLAG_STEP from the previous period end
#: is flagged: balances move smoothly (3 genuine moves that large in 17 years of AMZN balances).
INSTANT_FLAG_STEP = 2.0
#: Year-to-date ratio checks need this many other years, whose ratios sit within 10^PREFIX_SPREAD of their median.
PREFIX_HISTORY = 3
PREFIX_SPREAD = 0.3


def _exact_amounts(records: list[FundamentalFact], idx: Sequence[int]) -> bool:
    """Whether one period's filed figures can show an exact decimal slip: currency amounts of EXACT_DECIMAL_MIN or more
    carrying PRECISE_DIGITS significant digits (WFC's fees rounded to $1M and $10M, and C's per-share exercise prices
    restated for its 2011 reverse split, sit exactly 10 apart in clean data)."""
    values = [records[i].value for i in idx]
    return (
        bool(_CURRENCY.match(records[idx[0]].unit))
        and min(abs(v) for v in values) >= EXACT_DECIMAL_MIN
        and _precise(values)
    )


def _decimal_apart(log_ratio: float) -> bool:
    """A power of 1000 apart, or exactly 10 or 100 apart (EXACT_DECIMAL_TOLERANCE)."""
    k = round(log_ratio)
    return _scale_like(log_ratio) or (abs(k) in COLUMN_DECIMAL_STEPS and abs(log_ratio - k) < EXACT_DECIMAL_TOLERANCE)


def _scale_like(log_ratio: float, tolerance: float = SCALE_TOLERANCE) -> bool:
    k = round(log_ratio / 3)
    return k != 0 and abs(log_ratio - 3 * k) < tolerance


def _log_ratio(a: float, b: float) -> float:
    """log10 |a / b| for nonzero a and b, taken apart: the quotient itself can underflow to 0 or overflow to infinity
    (a subnormal fact against a large one, round 37), which made the QA's own error an outage."""
    return math.log10(abs(a)) - math.log10(abs(b))


#: The effective tax rate line, judged against the filing's own tax over pre-tax income.
EFFECTIVE_RATE = "EffectiveIncomeTaxRateContinuingOperations"
#: Pre-tax income lines the effective rate is read against, in order of preference.
_PRETAX_LINES = (
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
    "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
)
#: How far (log10) a tax rate may lie from its filing's own amounts: the effective rate from income tax over pre-tax
#: income, the statutory rate from the tax at the statutory rate over pre-tax income.
RATE_OFF_LOG = 0.75
#: The tax at the statutory rate, which the statutory rate is read against.
STATUTORY_AMOUNT = "IncomeTaxReconciliationIncomeTaxExpenseBenefitAtFederalStatutoryIncomeTaxRate"
#: The range, in magnitude, of a statutory rate with no amount to read it against (zero is left alone).
STATUTORY_RATE_RANGE = (0.1, 1.0)


def _off_tax_rates(records: list[FundamentalFact], held_so_far: set[int]) -> set[int]:
    """A tax rate a power of ten off its filing's own amounts for the same period, in magnitude whatever its sign:
    the effective rate against income tax over pre-tax income, the statutory rate against the tax at the statutory
    rate over pre-tax income; a statutory rate with no amount beside it outside STATUTORY_RATE_RANGE. Rates keyed
    x10, x100, /10 or x(-10) (rounds 80 and 81: AAPL's effective 0.17 as 17.0 or -1.7, the statutory 0.21 as 21.0
    or 0.021 at 42 of 42 filers) were served fresh. In the 10-K and 10-Q filings of 123 filers, 9 of 8,571 paired
    effective rates and 3 of 1,187 paired statutory rates lie 10^RATE_OFF_LOG off (2 of the first a filer's own x100
    slips, 37 for 0.37), and 5 of 2,850 unpaired statutory rates lie outside the range (0.07, 0.045); none is in a
    newest filing. A rate is read only against amounts no other check holds: an amount held is the slip, not the
    rate."""
    amounts: dict[str, dict[tuple[str, date | None, date], int]] = {}
    for concept in ("IncomeTaxExpenseBenefit", STATUTORY_AMOUNT, *_PRETAX_LINES):
        amounts[concept] = {}
        for i, f in enumerate(records):
            if f.concept == concept and _is_currency(f.unit):
                amounts[concept].setdefault((f.accession, f.period_start, f.period_end), i)
    pretax = {**amounts[_PRETAX_LINES[1]], **amounts[_PRETAX_LINES[0]]}

    def off(rate: float, amount: int | None, base: int | None) -> bool | None:
        if amount is None or base is None or amount in held_so_far or base in held_so_far:
            return None
        a, b = records[amount].value, records[base].value
        if not a or not b:
            return None
        return abs(math.log10(abs(rate * b / a))) >= RATE_OFF_LOG

    held: set[int] = set()
    for i, f in enumerate(records):
        if f.unit != "pure" or not f.value:
            continue
        key = (f.accession, f.period_start, f.period_end)
        if f.concept == EFFECTIVE_RATE:
            wrong = off(f.value, amounts["IncomeTaxExpenseBenefit"].get(key), pretax.get(key))
        elif f.concept == STATUTORY_RATE:
            wrong = off(f.value, amounts[STATUTORY_AMOUNT].get(key), pretax.get(key))
            if wrong is None:
                low, high = STATUTORY_RATE_RANGE
                wrong = not low <= abs(f.value) <= high
        else:
            continue
        if wrong:
            held.add(i)
    return held


def _duration(f: FundamentalFact) -> int | None:
    return None if f.period_start is None else round((f.period_end - f.period_start).days / 91)


def reporting_currency(records: list[FundamentalFact]) -> str:
    """The company's reporting currency: its most common currency unit (USD at a company with none)."""
    counts = Counter(f.unit for f in records if _is_currency(f.unit))
    return counts.most_common(1)[0][0] if counts else "USD"


def in_reporting_currency(records: list[FundamentalFact]) -> list[FundamentalFact]:
    """The records with the company's reporting currency and USD named for each other, per share as well, so the
    checks that judge dollar facts judge a CAD filer's CAD facts (round 52: Imperial Oil and Enbridge report in CAD,
    and a stub filing, an amendment x0.43, cash /10 and assets x10 across their history and a newest SG&A x10 were
    served there). The exchange is one to one, so every other comparison of units is as before; positions are kept."""
    currency = reporting_currency(records)
    if currency == "USD":
        return records
    swap = {currency: "USD", "USD": currency, f"{currency}/shares": "USD/shares", "USD/shares": f"{currency}/shares"}
    return [f.model_copy(update={"unit": swap[f.unit]}) if f.unit in swap else f for f in records]


def scale_errors(
    records: list[FundamentalFact], *, transitions: frozenset[date] = frozenset()
) -> tuple[set[int], set[int]]:
    """XBRL scale errors (quarantine, flag), judged in the company's reporting currency (in_reporting_currency)."""
    return _scale_errors(in_reporting_currency(records), transitions=transitions)


def _scale_errors(
    records: list[FundamentalFact], *, transitions: frozenset[date] = frozenset()
) -> tuple[set[int], set[int]]:
    """XBRL scale errors (thousands entered as units, millions as thousands): (quarantine, flag). See D-036.

    Each fact is compared with the nearest NEIGHBOURS periods of the same concept, unit and duration. Measured on the
    recorded AMZN company facts (28,891 facts, 9,052 periods filed more than once): legitimate restatements reach a
    cross-filing ratio of 41 (a 20:1 split), and genuine one-offs sit up to ~10^3 from their neighbours, so:

    * held — within one period, filings a power of 1000 from the filing closest to the neighbours; a fact ~a power of
      1000 from its neighbours on a stable concept; any fact more than 10^HOLD_DISTANCE from its neighbours; and every
      fact of a filing whose comparatives are mostly a power of 1000 from the other filings (a mis-scaled filing);
    * held — facts that break "a period = its two halves" (e.g. January-June = January-March + April-June) when
      scaling one filing's facts in that sum by a power of 1000 makes it add up;
    * held — a year-to-date fact whose ratio to the same year's shorter year-to-date (from other filings: the year
      against its nine months, nine months against the half) is about a power of 1000 off the ratio other years show;
    * held — a held fact's siblings: the same filing's other facts of that concept and period end (a scale is set per
      table, so e.g. the trailing-twelve-month figure beside a mis-scaled quarter shares its error); and the whole
      column (one filing, one period end) once most of it is held;
    * flagged — any other fact more than 10^FLAG_DISTANCE from its neighbours, and the facts of a recent filing's
      relation that the filer's other filings close but it breaks with no repair explaining it (kept, for review).

    Whenever two filings are weighed against each other, neighbours reported by either of them are left out, so a
    mis-scaled filing never vouches for itself or against the other.
    """
    logs = [math.log10(abs(f.value)) if f.value else None for f in records]
    by_period: dict[_PeriodKey, list[int]] = {}
    for i, f in enumerate(records):
        if logs[i] is not None:
            by_period.setdefault((f.concept, f.unit, _duration(f), f.period_end), []).append(i)
    neighbours = _Neighbours(records, logs, by_period)
    distance = {
        i: d
        for idx in by_period.values()
        for i in idx
        if (d := neighbours.distance(i, frozenset({records[i].accession}))) is not None
    }
    held, flagged = _fact_holds(records, distance)
    held |= {i for i, f in enumerate(records) if f.value < 0 and f.concept in NEVER_NEGATIVE | LEARNED_NEVER_NEGATIVE}
    held |= {i for i, f in enumerate(records) if f.value == 0 and f.concept in NEVER_ZERO} | _zero_eps(records)
    held |= _flipped_statements(records, held, neighbours)
    held |= _filing_disagreements(records, logs, by_period, neighbours)
    held |= _sign_disagreements(records, by_period, neighbours)
    held |= _additivity_errors(records, neighbours)
    held |= _prefix_errors(records, logs, neighbours)
    held |= _comparative_errors(records, logs)
    held |= _column_shifts(records, logs, neighbours)
    held |= _identity_errors(records, held, neighbours)
    held |= _ratio_errors(records, held, neighbours)
    held |= _part_bound_errors(records, held, neighbours)
    held |= _twin_errors(records, held, neighbours)
    recent = _recent_accessions(records)
    for i, f in enumerate(records):
        step = neighbours.previous_step(i) if f.period_start is None and f.accession in recent else None
        if step is not None and step > INSTANT_FLAG_STEP:
            flagged.add(i)
    flagged |= _unexplained_breaks(records, held, recent)
    held |= _beyond_assets(records, logs, held)
    held |= _cover_share_errors(records)
    held |= _operating_above_revenue(records)
    held |= _turnover_slips(records)
    held |= _thousand_slips(records)
    held |= _copied_columns(records) | _period_copies(records)
    held |= _split_filings(records)
    held |= _unit_slips(records) | unit_class_slips(records)
    held |= _disguised_cells(records) | sibling_slips(records)
    held |= _whole_filings(records, transitions) | _mixed_forms(records)
    held |= _relabelled_periods(records)
    held |= _unpaired_lengths(records)
    held |= _statement_shifts(records, neighbours, held)
    held |= _cash_flow_followers(records, held, neighbours)
    tables = {(records[i].concept, records[i].unit, records[i].accession, records[i].period_end) for i in held}
    held |= {i for i, f in enumerate(records) if (f.concept, f.unit, f.accession, f.period_end) in tables} | (
        _off_tax_rates(records, held) | _short_copies(records)
    )
    groups = _column_groups(records)
    for _ in range(3):  # until no column or statement is newly held whole (each pass can only add)
        before = len(held)
        # A filing's column (its facts for one period end), or one statement of one of its periods, that is mostly
        # held is held whole: the scale or sign was set for it, and the facts that slipped through the other checks
        # share it (the cash-flow statement's non-cash adjustments, an income statement's minority-interest line).
        for idx in groups:
            hits = sum(i in held for i in idx)
            if hits >= COLUMN_MIN_HELD and hits / len(idx) >= FILING_SCALE_SHARE:
                held.update(idx)
        held |= _identity_errors(records, held, neighbours)  # tables that add up around a held term share its scale
        if len(held) == before:
            break
    return held, flagged - held


COVER_SHARES = "EntityCommonStockSharesOutstanding"
_AVERAGE_SHARES = ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic")
#: The cover page's shares outstanding (all classes) against the weighted average shares of the same filing's latest
#: period: on 2,673 filings of 45 filers never 10^(1±0.5) or 10^(2±0.5) apart (the genuine gaps are powers of 1000,
#: the scale quirks the other rules handle, or under 10^0.5: issuance and buybacks).
COVER_SHARE_STEPS = (1, 2)
COVER_SHARE_NEAR = 0.5


def _cover_share_errors(records: list[FundamentalFact]) -> set[int]:
    """A filing's cover shares outstanding and its weighted average shares a power of 10 or 100 apart: one of them was
    keyed a decimal off. The side that also breaks from the same figure in the filing before is held; when neither or
    both do, both are."""
    filed_on: dict[str, date] = {}
    cover: dict[str, list[int]] = {}
    average: dict[str, tuple[date, int, int]] = {}  # accession: (period end, preference, fact)
    for i, f in enumerate(records):
        filed_on[f.accession] = f.filed
        if f.unit != "shares" or f.value <= 0:
            continue
        if f.concept == COVER_SHARES:
            cover.setdefault(f.accession, []).append(i)
        elif f.concept in _AVERAGE_SHARES:
            rank = (f.period_end, -_AVERAGE_SHARES.index(f.concept))
            best = average.get(f.accession)
            if best is None or rank > (best[0], best[1]):
                average[f.accession] = (*rank, i)
    order = sorted(filed_on, key=lambda a: (filed_on[a], a))
    cover_total = {a: sum(records[i].value for i in idx) for a, idx in cover.items()}
    out: set[int] = set()
    for k, accession in enumerate(order):
        if accession not in cover_total or accession not in average:
            continue
        mean = records[average[accession][2]].value
        gap = abs(_log_ratio(cover_total[accession], mean))
        if not any(abs(gap - step) <= COVER_SHARE_NEAR for step in COVER_SHARE_STEPS):
            continue
        before = [a for a in order[:k] if a in cover_total and a in average]
        prior = before[-1] if before else None
        cover_broke = (
            prior is not None and abs(_log_ratio(cover_total[accession], cover_total[prior])) > COVER_SHARE_NEAR
        )
        mean_broke = prior is not None and abs(_log_ratio(mean, records[average[prior][2]].value)) > COVER_SHARE_NEAR
        if cover_broke or not mean_broke:
            out.update(cover[accession])
        if mean_broke or not cover_broke:
            out.add(average[accession][2])
    return out


_REVENUE_LINES = (
    "Revenues",
    "RevenueFromContractWithCustomerExcludingAssessedTax",
    "SalesRevenueNet",
    "RevenueFromContractWithCustomerIncludingAssessedTax",
)
#: Positive operating income never reaches revenue: on 7,093 filing periods of 45 filers it is at most 66% of the
#: largest revenue line. Above it, one of the two was keyed off.
OPERATING_SHARE_OF_REVENUE = 1.0
#: How far a line must sit from its own filing's prior-year comparative to be the one that slipped.
OWN_COMPARATIVE_BREAK = 0.5


def _operating_above_revenue(records: list[FundamentalFact]) -> set[int]:
    """A filing period's positive operating income above its revenue: the side that also breaks (by 10^0.5) from the
    prior-year figure its own filing prints beside it is held, and both when neither or both do."""
    revenue: dict[tuple[str, date | None, date], list[int]] = {}
    operating: dict[tuple[str, date | None, date], int] = {}
    lines: dict[_LineKey, list[FundamentalFact]] = {}
    for i, f in enumerate(records):
        if f.period_start is None or f.unit != "USD":
            continue
        key = (f.accession, f.period_start, f.period_end)
        if f.concept in _REVENUE_LINES and f.value > 0:
            revenue.setdefault(key, []).append(i)
            lines.setdefault((f.accession, f.concept, f.unit, _duration(f)), []).append(f)
        elif f.concept == "OperatingIncomeLoss" and f.value > 0:
            operating[key] = i
            lines.setdefault((f.accession, f.concept, f.unit, _duration(f)), []).append(f)

    def breaks(i: int) -> bool:
        own = _own_comparative(records[i], lines)
        return own is not None and abs(math.log10(records[i].value) - own[0]) > OWN_COMPARATIVE_BREAK

    out: set[int] = set()
    for period, op in operating.items():
        tops = revenue.get(period)
        if not tops:
            continue
        top = max(tops, key=lambda i: records[i].value)
        if records[op].value <= OPERATING_SHARE_OF_REVENUE * records[top].value:
            continue
        op_broke, rev_broke = breaks(op), breaks(top)
        if op_broke or not rev_broke:
            out.add(op)
        if rev_broke or not op_broke:
            out.update(i for i in tops if records[i].value == records[top].value)
    return out


#: Lines whose ratio to a total of the same filing is stable for a filer, with that total: revenue, capital
#: expenditure, R&D and SG&A against total assets; inventory against current assets; accounts payable against current
#: liabilities; long-term debt against total liabilities. On 45 filers' clean data (to 2026-12-29: 3,712 revenue, 1,836
#: capex, 2,082 R&D, 3,561 SG&A, 3,971 inventory, 4,336 payables and 3,399 long-term debt facts with history and a
#: comparative) none sits within 10^TURNOVER_NEAR of a power of 10 from both its ratio history and its own comparative
#: (TSLA's 2013 revenue ramp, the nearest, at 10^0.73 and 10^1.18). Left out, as genuine data reaches the window:
#: operating cash flow, income tax and equity (a swing or a buyback moves them 10x on both counts), dividends (a
#: special dividend), and long-term debt against assets (a debt issue grows the liabilities with it, not the assets).
_RATIO_LINES: Mapping[str, str] = {
    **dict.fromkeys(_REVENUE_LINES, "Assets"),
    "PaymentsToAcquirePropertyPlantAndEquipment": "Assets",
    "ResearchAndDevelopmentExpense": "Assets",
    "SellingGeneralAndAdministrativeExpense": "Assets",
    "InventoryNet": "AssetsCurrent",
    "AccountsPayableCurrent": "LiabilitiesCurrent",
    "LongTermDebtNoncurrent": "Liabilities",
    "LongTermDebt": "Liabilities",
}
TURNOVER_NEAR = 0.25
#: Flow periods judged: a quarter, a half-year, nine months or a year (cash-flow lines such as capex are reported year
#: to date), each against earlier periods of the same length. Balances are judged against earlier balances.
_FLOW_DAYS = (80, 380)


def _turnover_slips(records: list[FundamentalFact]) -> set[int]:
    """A line of _RATIO_LINES keyed 10x or a tenth on its own: its ratio to its filing's total for the same date sits a
    power of 10 from that ratio in the filer's earlier periods, and the line sits the same power from the prior-year
    comparative its own filing prints. Growth or an acquisition moves the line and its total together."""
    return _ratio_steps(records, _RATIO_LINES.get, (1, -1))


#: Lines judged for a 1000x slip against total assets: the statements' large, steady lines. Small or swinging lines
#: (securities sold in a quarter, tax settlements, other operating changes) move 10^3 against assets genuinely.
_THOUSAND_LINES = frozenset({
    *_REVENUE_LINES, "AssetsCurrent", "Liabilities", "LiabilitiesCurrent", "StockholdersEquity",
    "PropertyPlantAndEquipmentNet", "PropertyPlantAndEquipmentGross", "Goodwill", "InventoryNet",
    "AccountsReceivableNetCurrent", "AccountsPayableCurrent", "LongTermDebtNoncurrent", "LongTermDebt",
    "CashAndCashEquivalentsAtCarryingValue", "CostOfRevenue", "CostOfGoodsAndServicesSold", "OperatingExpenses",
    "CostsAndExpenses", "RetainedEarningsAccumulatedDeficit", "OperatingLeaseRightOfUseAsset",
})  # fmt: skip


def _thousand_slips(records: list[FundamentalFact]) -> set[int]:
    """A large line keyed 1000x or a thousandth on its own, judged the same way against total assets (round 35:
    AMZN's newest PP&E a thousandth, too small for any bound and with a single comparative, was served). No genuine
    line moves 10^3 against its filer's assets and its own prior-year figure at once."""
    return _ratio_steps(records, lambda c: "Assets" if c in _THOUSAND_LINES else None, (3, -3), alone=True)


def _ratio_steps(
    records: list[FundamentalFact],
    base_of: Callable[[str], str | None],
    steps: tuple[int, ...],
    *,
    alone: bool = False,
) -> set[int]:
    """Facts whose ratio to their filing's total (base_of their concept, for the same date) sits one of steps (powers of
    10, within 10^TURNOVER_NEAR) from that ratio in the filer's earlier periods of the same length, and which sit the
    same step from the comparative their own filing prints. With alone, a fact with fewer than two earlier periods is
    judged on its comparative only."""
    totals: dict[tuple[str, str, date], float] = {}
    for f in records:
        if f.unit == "USD" and f.value > 0 and f.period_start is None:
            totals[(f.concept, f.accession, f.period_end)] = f.value
    lines: dict[_LineKey, list[FundamentalFact]] = {}
    series: dict[tuple[str, int | None], list[tuple[date, str, float]]] = {}
    picked: list[tuple[int, float]] = []
    for i, f in enumerate(records):
        if f.unit != "USD" or f.value <= 0 or f.taxonomy == "dei":
            continue
        base = base_of(f.concept)
        if base is None:
            continue
        if f.period_start is not None and not _FLOW_DAYS[0] <= (f.period_end - f.period_start).days <= _FLOW_DAYS[1]:
            continue
        lines.setdefault((f.accession, f.concept, f.unit, _duration(f)), []).append(f)
        total = totals.get((base, f.accession, f.period_end))
        if total:
            ratio = _log_ratio(f.value, total)
            series.setdefault((f.concept, _duration(f)), []).append((f.period_end, f.accession, ratio))
            picked.append((i, ratio))
    out: set[int] = set()
    for i, ratio in picked:
        f = records[i]
        earlier = sorted(
            (abs((e - f.period_end).days), r)
            for e, acc, r in series.get((f.concept, _duration(f)), [])
            if acc != f.accession and e < f.period_end and (f.period_end - e).days <= NEIGHBOUR_WINDOW_DAYS
        )[:NEIGHBOURS]
        own = _own_comparative(f, lines)
        if own is None or (len(earlier) < 2 and not alone):
            continue
        from_comparative = math.log10(f.value) - own[0]
        from_history = ratio - statistics.median(r for _, r in earlier) if len(earlier) >= 2 else from_comparative
        for step in steps:
            if abs(from_history - step) <= TURNOVER_NEAR and abs(from_comparative - step) <= TURNOVER_NEAR:
                out.add(i)
    return out


#: A filing's current column is a copy of its comparatives when at least this share of its lines that print a
#: comparative equal it exactly, over at least COPIED_MIN_LINES lines. On the 3,058 genuine current columns of 45
#: filers (to 2026-12-29) with that many lines, the largest share is 0.15 (GAP, whose unchanged balances repeat year to
#: year); a column copied from its comparatives scores 1.
COPIED_SHARE = 0.5
COPIED_MIN_LINES = 10
#: The same test for each part of a current column alone (its balances, its quarter's flows, its longer flows), so a
#: statement copied while the rest is genuine is caught (round 37: balance sheets copied from the prior year-end were
#: served at 41 of 43 filers). Largest genuine share by part on the 45 filers: balances 0.222, quarter flows 0.25,
#: longer flows 0.113. Against the previous original filing's current figures (a statement carried forward a quarter,
#: round 37: 37 of 37 filers served), CARRIED_SHARE: largest genuine share balances 0.413 (GAP, whose unchanged
#: balances repeat quarter to quarter), longer flows 0.077; a carried statement scores 1. Quarter flows are compared
#: with the last 10-Q's instead (QUARTER_CARRIED_SHARE).
CARRIED_SHARE = 0.6
#: A filing's quarter flows are carried forward when at least this share of them, over at least COPIED_MIN_LINES,
#: equal the last earlier original 10-Q's quarter flows (round 40: a first-quarter 10-Q, whose previous original is
#: the 10-K with no quarter flows, carried MSFT's April quarter whole, and NKE's and CSCO's in part). Largest genuine
#: share on the 45 filers: 0.333, 0.276 after a 10-K.
QUARTER_CARRIED_SHARE = 0.5
#: Two columns of one kind (balances, or flows of one length) are copies of one another when at least this share of
#: their shared currency lines, over at least COPIED_MIN_LINES, are equal: within a filing (round 70: a 10-K's
#: two-years-back column given the current year's figures, or the year-back one given the two-years-back, served at
#: 43 of 43 filers), or a comparative column against what earlier filings gave for another period, when it agrees
#: less with what they gave for its own (the year-back and two-years-back columns exchanged; a 10-Q's year-end
#: balances given the last 10-Q's). Periods under SAME_PERIOD_DAYS apart are one period.
PERIOD_COPY_SHARE = 0.5
SAME_PERIOD_DAYS = 20
#: Against earlier filings a figure matches within this share: a filer can round afresh (LLY's FY2025 10-K gives its
#: comparatives to the million, 646M where the 10-K before gave 645.6M).
PERIOD_COPY_ROUNDING = 0.002
#: An original 10-Q or 10-K whose current column ends less than MIN_PERIOD_GAP_DAYS after the previous original
#: filing's (or before it) had its periods dated back (round 37: a newest filing's dates moved back a quarter, serving
#: the next quarter's figures as the last one's, at 43 of 43 filers; DIS's 53-week year moved back three months still
#: ended 6 days after its last quarter). Of 2,992 genuine pairs of consecutive original filings of 45 filers, 3 end
#: on the same day, re-filings whose figures all equal it (LLY 2010, T 2014 and 2019), and every other gap is at
#: least 84 days (COST's 12-week quarters). A filing is a re-filing when at least REFILED_SHARE of its current lines
#: equal the previous filing's.
MIN_PERIOD_GAP_DAYS = 60
REFILED_SHARE = 0.9


def _is_currency(unit: str) -> bool:
    return len(unit) == 3 and unit.isalpha() and unit.isupper()


def _unit_slips(records: list[FundamentalFact]) -> set[int]:
    """A fact whose concept the filer reported only in its reporting currency (its most common currency) in at least
    two earlier filings, now in another unit with no fact in that currency beside it in the same filing: the value
    relabelled (round 36: a 10-Q's USD facts relabelled EUR, revenue relabelled shares, were served). Genuine filers
    move a concept to another currency only beside the reporting-currency fact (a euro bond's face value next to its
    dollar total): of 1.31 million facts of 45 filers none is held; 12 concepts gained a second currency, 11 of them
    beside the usual one, and the 12th (GE's damages sought, in euros before) moved into the reporting currency. A
    concept reported in at least two earlier filings in shares (or, for a per-share concept, per share), never in a
    currency, that now carries a currency fact was relabelled too; its currency facts are held even beside the old
    unit (round 38: diluted shares and EPS served as USD). Of 1.31 million genuine facts none is held: of 73 genuine
    unit moves in 552,004 concept-filing pairs, none moves shares or a per-share figure into a currency; PEP's
    acquisition share price (ZAR per share, then ZAR) is not a per-share concept and 3M's businesses acquired (a
    count, then USD) not shares, so both are served. A concept the filing still reports in the reporting currency for
    any period is judged cell by cell by _relabelled_cells."""
    currencies = Counter(f.unit for f in records if _is_currency(f.unit))
    if not currencies:
        return set()
    reporting = currencies.most_common(1)[0][0]
    by_concept: dict[str, dict[str, set[str]]] = {}
    filed: dict[str, date] = {}
    for f in records:
        by_concept.setdefault(f.concept, {}).setdefault(f.accession, set()).add(f.unit)
        filed[f.accession] = min(filed.get(f.accession, f.filed), f.filed)
    slipped: set[tuple[str, str]] = set()
    as_money: set[tuple[str, str]] = set()
    for concept, filings in by_concept.items():
        seen: list[set[str]] = []
        for acc in sorted(filings, key=lambda a: (filed[a], a)):
            units = filings[acc]
            if len(seen) >= 2 and all(u == {reporting} for u in seen) and reporting not in units:
                slipped.add((concept, acc))
            counted = [e for e in seen if e & {"shares"} or ("PerShare" in concept and any("/shares" in u for u in e))]
            if (
                len(counted) >= 2
                and not any(_is_currency(u) for earlier in seen for u in earlier)
                and any(_is_currency(u) for u in units)
            ):
                as_money.add((concept, acc))  # shares or a per-share figure relabelled as money (round 38)
            seen.append(units)
    return {
        i
        for i, f in enumerate(records)
        if (f.concept, f.accession) in slipped or ((f.concept, f.accession) in as_money and _is_currency(f.unit))
    }


def _disguised_cells(records: list[FundamentalFact]) -> set[int]:
    """Headline cells moved out of reach of the checks that pair a fact with its column: relabelled into another unit,
    dated a few days off, given the other period type, a period of their own, another tag or an earlier period
    (D-036 11d, 11k-11o)."""
    return (
        _relabelled_cells(records)
        | _shifted_ends(records)
        | _wrong_period_kind(records)
        | _lonely_periods(records)
        | _moved_tags(records)
        | _moved_back(records)
        | _odd_eps_units(records)
        | _odd_share_units(records)
    )


def _odd_eps_units(records: list[FundamentalFact]) -> set[int]:
    """EPS in a unit other than a currency per share (``USD/shares``) or ``pure``: a figure written under another
    spelling is out of reach of every check that pairs EPS with its unit (round 76: diluted EPS x10 copied beside the
    genuine figure as ``USD/share`` was served fresh at 5 of 5 filers, COST's 56.6 for 5.66). Of the 123 genuine
    files' EPS units, 241 are ``USD/shares`` and 20 ``pure`` (judged by the zero-EPS checks); none is another."""
    return {
        i
        for i, f in enumerate(records)
        if f.concept in {"EarningsPerShareBasic", "EarningsPerShareDiluted"}
        and f.unit != "pure"
        and not (f.unit.endswith("/shares") and _is_currency(f.unit.removesuffix("/shares")))
    }


def _odd_share_units(records: list[FundamentalFact]) -> set[int]:
    """A share count in a unit other than ``shares``: like EPS above, a count written under another spelling is out
    of reach of every check that pairs it with its unit (round 77: the weighted diluted count or the cover count x10
    copied beside the genuine fact as ``Shares``, ``share`` or ``pure`` was served fresh at 4 of 4 filers, COST's
    4,441,760,000 for 444,176,000). Of the 65,560 genuine share-count facts of the 123 files, every one is in
    ``shares``."""
    counts = _SHARE_COUNTS | {"WeightedAverageNumberOfShareOutstandingBasicAndDiluted"}
    return {i for i, f in enumerate(records) if f.concept in counts and f.unit != "shares"}


#: Days after the previous original 10-K's period end within which an original 10-Q or 10-K must still touch that
#: fiscal year end (a balance on it, or a flow starting the day after it); later, a 10-K is missing between them.
YEAR_END_WINDOW_DAYS = 450
#: Days a flow may start off the day after the previous 10-K's period end and still open the new fiscal year.
YEAR_START_TOLERANCE_DAYS = 3


def year_end_touch(
    records: list[FundamentalFact], transitions: frozenset[date] = frozenset(), skip: AbstractSet[str] = frozenset()
) -> dict[str, tuple[int, bool]]:
    """Each original 10-Q or 10-K filed after a 10-K whose period end lies within YEAR_END_WINDOW_DAYS before its own,
    with no transition report filed between them: the gap in days, and whether it reports a balance on that 10-K's
    period end or a flow starting the day after."""
    columns = current_columns(records)
    previous = _previous_originals(records, columns, forms=("10-K",), skip=skip)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items()}
    form = {f.accession: f.form for f in records}
    filed: dict[str, date] = {}
    for f in records:
        filed[f.accession] = max(filed.get(f.accession, f.filed), f.filed)
    touched: dict[str, set[date]] = defaultdict(set)
    starts: dict[str, set[date]] = defaultdict(set)
    for f in records:
        (touched if f.period_start is None else starts)[f.accession].add(
            f.period_end if f.period_start is None else f.period_start
        )
    out: dict[str, tuple[int, bool]] = {}
    for acc, before in previous.items():
        if form.get(acc) not in ("10-Q", "10-K") or before not in end or acc not in end:
            continue
        if any(filed[before] < day <= filed[acc] for day in transitions):
            continue
        year_end = end[before]
        gap = (end[acc] - year_end).days
        if 0 < gap <= YEAR_END_WINDOW_DAYS:
            opens = any(abs((d - year_end).days - 1) <= YEAR_START_TOLERANCE_DAYS for d in starts[acc])
            out[acc] = (gap, year_end in touched[acc] or opens)
    return out


def swapped_share(records: list[FundamentalFact]) -> dict[tuple[str, bool], tuple[int, int]]:
    """Each original 10-Q or 10-K, its flows and its balances apart (keyed by accession and whether balances): of its
    non-zero current cells whose line it also reports for a comparative period (a flow of the same length a year
    earlier, a balance on the latest earlier date), how many equal the value an earlier original filing first
    reported for that comparative period, and how many there are."""
    columns = current_columns(records)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items()}
    first: dict[tuple[str, str, date | None, date], tuple[date, float]] = {}
    for f in records:
        if f.form in ("10-Q", "10-K"):
            key = (f.concept, f.unit, f.period_start, f.period_end)
            if key not in first or f.filed < first[key][0]:
                first[key] = (f.filed, f.value)
    by_filing: dict[str, list[FundamentalFact]] = defaultdict(list)
    for f in records:
        if f.accession in end and f.form in ("10-Q", "10-K"):
            by_filing[f.accession].append(f)
    out: dict[tuple[str, bool], tuple[int, int]] = {}
    for acc, facts in by_filing.items():
        lines: dict[tuple[str, str, int], list[FundamentalFact]] = defaultdict(list)
        for f in facts:
            length = -1 if f.period_start is None else round((f.period_end - f.period_start).days / 91)
            lines[(f.concept, f.unit, length)].append(f)
        counts = {False: [0, 0], True: [0, 0]}
        for (_, _, length), cells in lines.items():
            current = [f for f in cells if f.period_end == end[acc] and f.value != 0]
            comparative = _comparative_cells(cells, end[acc], balance=length == -1)
            if len(current) != 1 or len(comparative) != 1:
                continue
            c, p = current[0], comparative[0]
            reported = first.get((p.concept, p.unit, p.period_start, p.period_end))
            if reported is None or reported[0] >= c.filed:
                continue
            counts[length == -1][1] += 1
            counts[length == -1][0] += c.value == reported[1]
        for balances, (equal, total) in counts.items():
            out[(acc, balances)] = (equal, total)
    return out


def year_back_share(records: list[FundamentalFact]) -> dict[str, tuple[int, int]]:
    """Each original 10-Q or 10-K: (non-zero current cells equal to a value an earlier original filing first
    reported for the same concept and unit a year earlier, such cells with any such earlier value). A year earlier is
    a period ending 358 to 372 days before the cell's, of a length within 7 days of its own (or a balance's date):
    matched by its dates, not by its exact key, so a year-old filing re-dated a day off a year still meets its own
    figures."""
    columns = current_columns(records)
    first: dict[tuple[str, str, date | None, date], tuple[date, float]] = {}
    for f in records:
        if f.form in ("10-Q", "10-K"):
            key = (f.concept, f.unit, f.period_start, f.period_end)
            if key not in first or f.filed < first[key][0]:
                first[key] = (f.filed, f.value)
    earlier: dict[tuple[str, str], list[tuple[date | None, date, date, float]]] = defaultdict(list)
    for (concept, unit, start, end), (filed, value) in first.items():
        earlier[(concept, unit)].append((start, end, filed, value))
    forms = {f.accession: f.form for f in records}
    out: dict[str, tuple[int, int]] = {}
    for acc, idx in columns.items():
        if forms.get(acc) not in ("10-Q", "10-K"):
            continue
        equal = total = 0
        for i in idx:
            c = records[i]
            if c.value == 0:
                continue
            length = None if c.period_start is None else (c.period_end - c.period_start).days
            values = [
                value
                for start, end, filed, value in earlier[(c.concept, c.unit)]
                if filed < c.filed
                and YEAR_BACK_DAYS[0] <= (c.period_end - end).days <= YEAR_BACK_DAYS[1]
                and (start is None) == (length is None)
                and (length is None or start is None or abs((end - start).days - length) <= YEAR_BACK_LENGTH_DAYS)
            ]
            if values:
                total += 1
                equal += c.value in values
        out[acc] = (equal, total)
    return out


#: How far back "a year earlier" ends, and how much a period's length may differ, for year_back_share.
YEAR_BACK_DAYS = (358, 372)
YEAR_BACK_LENGTH_DAYS = 7
#: A filing at least this share of whose current cells (YEAR_BACK_LINES or more with a year-earlier value) equal what
#: was first reported a year earlier is last year's filing re-dated (round 47: AAPL's 2025 10-K dated a year on
#: served 416.2B of revenue for 478.8B; NVDA's, JPM's, HD's 10-Qs): of 6,025 genuine original filings of 123 filers
#: with 20 or more such cells, the largest share is 0.19 (a blank-check company's 26); a re-dated filing's is about 1.
YEAR_BACK_SHARE = 0.5
YEAR_BACK_LINES = 20


#: Share of a filing's current flows (or balances) equal to what was first reported for their comparative period
#: beyond which its columns were exchanged: genuine filings reach 0.25 of flows and 0.53 of balances (a blank-check
#: company's 15 balances) on 6,301 genuine filings of 123 filers; an exchanged column reaches about 1.
SWAPPED_SHARE = 0.75
#: Lines of a kind a filing must report against a comparative for its share to count.
SWAPPED_LINES = 10
#: A filing whose current column (at least ZEROED_LINES currency facts) is this share zeros is zeroed whole, not
#: reported (round 46): of 6,379 genuine original filings of 123 filers with 50 or more current-column facts, the
#: largest share of zeros is 0.289 (a blank-check company's 83; the next 0.275 and 0.269); smaller columns can be
#: mostly zeros (a shell company's 33 of 35), so they are not judged. Round 65: at 0.5, columns 40% and 45% zeroed
#: were served (74 of AAPL's 82 seeded zeros), so the bound sits nearer the genuine largest.
ZEROED_SHARE = 0.35
ZEROED_LINES = 50
#: A filing at least this share of whose comparatives (ALIEN_LINES or more dollar facts for earlier periods that an
#: earlier original filing reported) agree with none of those earlier figures, within 1% or a million dollars, is
#: another registrant's (round 46: META's 10-Q under GOOGL's accession served 9.86B of net income for 26.5B): of
#: 5,912 genuine original filings of 123 filers with 50 or more such comparatives, the largest share is 0.71 (GE's
#: 2023 10-K after the GE HealthCare spin-off); a spliced filing's is 0.95 to 0.99.
ALIEN_SHARE = 0.9
ALIEN_LINES = 50


def _comparative_cells(cells: list[FundamentalFact], end: date, *, balance: bool) -> list[FundamentalFact]:
    """A line's comparative cells in its filing: a balance's latest earlier date, a flow's period a year earlier."""
    if balance:
        earlier = [f for f in cells if f.period_end < end]
        return [max(earlier, key=lambda f: f.period_end)] if earlier else []
    return [f for f in cells if abs((end - f.period_end).days - 365) <= PAIRED_TOLERANCE_DAYS]


#: Headline totals no company reports: ten times the largest total assets (JPM's 5.09 trillion dollars) and fourteen
#: times the largest revenue (AMZN's 717 billion) of 123 filers' 10-K and 10-Q facts (round 46: AAPL's whole history
#: x1000 served 478.8 trillion of revenue fresh; the size bounds are multiples of the filer's own, slipped, assets).
IMPOSSIBLE_HEADLINES: Mapping[str, float] = {
    "Assets": 5e13,
    "LiabilitiesAndStockholdersEquity": 5e13,
    "Revenues": 1e13,
    "RevenueFromContractWithCustomerExcludingAssessedTax": 1e13,
}
#: Largest |median log10(diluted EPS x diluted shares / net income)| over a filer's filings accepted: at 117 filers of
#: 123 that report all three, the largest is 0.35 (income to common against net income at an Up-C structure, taking
#: the nearest of net income, income to common and profit); a whole history's money keyed x10 or more and its EPS left
#: is at 1 or beyond (round 46: KO's history x10, JPM's x0.001 were served fresh).
EPS_LEVEL_BOUND = 0.65
EPS_LEVEL_FILINGS = 4
_EPS_NUMERATORS = (
    "NetIncomeLoss",
    "NetIncomeLossAvailableToCommonStockholdersBasic",
    "NetIncomeLossAvailableToCommonStockholdersDiluted",
    "ProfitLoss",
)


#: A zero EPS is held where its own filing's income for the period over its weighted shares is at least this many
#: dollars a share, on at least ZERO_EPS_INCOME of income: of 431 genuine zero EPS facts of 123 filers (46,041 EPS
#: facts), none is at $0.10 (the largest at $1M or more is under $0.10; $0.07 on $8,000 at a shell), 20 times what
#: rounds to a cent; round 61: the newest filing's EPS set to 0 was served at 42 of 42 filers, as a 0 has no logarithm
#: for the ratio checks (NKE's genuine quarter is $0.48).
ZERO_EPS_PER_SHARE = 0.1
ZERO_EPS_INCOME = 1e6
_ZERO_EPS_TERMS: Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "EarningsPerShareDiluted": (
        _DILUTED_INCOME,
        ("WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"),
    ),
    "EarningsPerShareBasic": (
        _BASIC_INCOME,
        ("WeightedAverageNumberOfSharesOutstandingBasic", "WeightedAverageNumberOfDilutedSharesOutstanding"),
    ),
}


def _zero_eps(records: list[FundamentalFact]) -> set[int]:
    """Zero EPS facts whose filing reports, for the same period, income of ZERO_EPS_INCOME or more that its weighted
    shares put at ZERO_EPS_PER_SHARE or more a share (income to common stock where tagged, else net income). Where the
    filing has no positive weighted share count for the period (round 65: EPS and its share counts zeroed together, or
    the counts removed, served AAPL's diluted EPS as 0 for 8.98), the count is the largest weighted share count of the
    latest earlier filing that reports one, else the filing's cover-page shares outstanding: per those counts, no
    genuine zero EPS of 123 filers on $1M or more of income reaches ZERO_EPS_PER_SHARE (the largest $0.092 and
    $0.097, TSLA's first quarter of 2013)."""
    zeros = [
        i for i, f in enumerate(records) if f.value == 0 and f.concept in _ZERO_EPS_TERMS and f.period_start is not None
    ]
    if not zeros:
        return set()
    cells: dict[tuple[str, str, date | None, date], float] = {}
    filed: dict[str, date] = {}
    largest: dict[str, float] = {}
    cover: dict[str, float] = {}
    for f in records:
        filed[f.accession] = min(filed.get(f.accession, f.filed), f.filed)
        if f.unit == "shares" and f.value > 0 and f.concept in _AVERAGE_SHARES:
            largest[f.accession] = max(largest.get(f.accession, 0.0), f.value)
        elif f.unit == "shares" and f.value > 0 and f.concept == "EntityCommonStockSharesOutstanding":
            cover[f.accession] = cover.get(f.accession, 0.0) + f.value
        if f.period_start is not None and (
            (f.unit == "USD" and f.concept in _DILUTED_INCOME) or (f.unit == "shares" and f.concept in _AVERAGE_SHARES)
        ):
            cells.setdefault((f.concept, f.accession, f.period_start, f.period_end), f.value)
    out = set()
    for i in zeros:
        f = records[i]
        incomes, shares = _ZERO_EPS_TERMS[f.concept]
        key = (f.accession, f.period_start, f.period_end)
        income = next((cells[(c, *key)] for c in incomes if (c, *key) in cells), None)
        count = next((cells[(c, *key)] for c in shares if cells.get((c, *key), 0) > 0), None)
        if not count:
            earlier = [a for a in largest if filed[a] < filed[f.accession]]
            count = largest[max(earlier, key=lambda a: filed[a])] if earlier else cover.get(f.accession)
        if (
            income is not None
            and count
            and abs(income) >= ZERO_EPS_INCOME
            and abs(income) / count >= ZERO_EPS_PER_SHARE
        ):
            out.add(i)
    return out


def eps_levels(records: list[FundamentalFact]) -> list[float]:
    """log10(diluted EPS x weighted diluted shares / net income) of each original 10-Q or 10-K period reporting all
    three with EPS and income of one sign: the nearest to 0 of net income, income to common and profit."""
    by: dict[tuple[str, date, date], dict[str, float]] = defaultdict(dict)
    for f in records:
        if f.form not in ("10-Q", "10-K") or f.period_start is None:
            continue
        key = (f.accession, f.period_start, f.period_end)
        if f.concept == "EarningsPerShareDiluted" and f.unit == "USD/shares":
            by[key]["eps"] = f.value
        elif f.concept == "WeightedAverageNumberOfDilutedSharesOutstanding" and f.unit == "shares":
            by[key]["shares"] = f.value
        elif f.concept in _EPS_NUMERATORS and f.unit == "USD":
            by[key][f.concept] = f.value
    out = []
    for v in by.values():
        eps, shares = v.get("eps"), v.get("shares")
        if not eps or not shares or shares <= 0:
            continue
        found = (_log_quotient(eps * shares, v[c]) for c in _EPS_NUMERATORS if v.get(c) and v[c] * eps > 0)
        logs = [x for x in found if x is not None]
        if logs:
            out.append(min(logs, key=abs))
    return out


#: Orders of magnitude a filing's current weighted-average share count may lie from its own comparative of the same
#: length a year earlier: a genuine split restates the comparative with it, so on 17,249 genuine current cells of 123
#: filers none of the 45 calibrated reaches 10^0.5 unrestated and none of any filer's reaches 10^0.75 but at 9 small
#: filers (19 filings: shells and reverse mergers, up to 10^1.12); a split keyed into the current column alone, EPS
#: divided and shares multiplied by 10, is at 10^1 (round 48: AAPL's diluted EPS 0.898 for 8.98, PG's 0.197 for 1.97).
SPLIT_JUMP = 0.75
_SHARE_UNIT = re.compile(r"(^|/)shares$")


def share_jumps(records: list[FundamentalFact]) -> dict[str, list[tuple[float, float | None]]]:
    """Each original 10-Q or 10-K: for each current weighted-average share count (basic or diluted) with its own
    comparative of the same length (within 10 days) a year earlier, log10 of current over comparative, and how far
    EPS of the same kind moved against net income between the two periods (log10 of the EPS ratio less the net income
    ratio; None where either is missing or zero). A split moves EPS inversely to shares; shares slipped alone leave
    EPS where net income puts it."""
    columns = current_columns(records)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items()}
    by: dict[str, dict[tuple[str, date | None, date], float]] = defaultdict(dict)
    for f in records:
        if f.accession in end and f.form in ("10-Q", "10-K") and f.period_start is not None and f.value != 0:
            if (f.concept in _AVERAGE_SHARES and f.unit == "shares" and f.value > 0) or (
                f.concept in _SPLIT_EPS.values() and f.unit == "USD/shares"
            ):
                by[f.accession][(f.concept, f.period_start, f.period_end)] = f.value
            elif f.concept in _EPS_NUMERATORS and f.unit == "USD":
                by[f.accession].setdefault((f.concept, f.period_start, f.period_end), f.value)
    out: dict[str, list[tuple[float, float | None]]] = {}
    for acc, cells in by.items():
        for (concept, start, stop), value in cells.items():
            if concept not in _AVERAGE_SHARES or stop != end[acc] or start is None:
                continue
            length = (stop - start).days
            for (other, q_start, q_end), earlier in cells.items():
                if (
                    other != concept
                    or q_start is None
                    or abs((stop - q_end).days - 365) > PAIRED_TOLERANCE_DAYS
                    or abs((q_end - q_start).days - length) > PAIRED_TOLERANCE_DAYS
                ):
                    continue
                jump = _log_quotient(value, earlier)
                if jump is None:
                    continue
                out.setdefault(acc, []).append(
                    (jump, _eps_against_income(cells, concept, (start, stop), (q_start, q_end)))
                )
    return out


def _eps_against_income(
    cells: Mapping[tuple[str, date | None, date], float],
    shares: str,
    current: tuple[date, date],
    comparative: tuple[date, date],
) -> float | None:
    eps = _SPLIT_EPS[shares]
    c, p = cells.get((eps, *current)), cells.get((eps, *comparative))
    income = next(
        (
            (cells[(n, *current)], cells[(n, *comparative)])
            for n in _EPS_NUMERATORS
            if (n, *current) in cells and (n, *comparative) in cells
        ),
        None,
    )
    if c is None or p is None or income is None:
        return None
    counted, earned = _log_quotient(c, p), _log_quotient(*income)
    return None if counted is None or earned is None else counted - earned


#: The EPS a split moves with each weighted-average share count.
_SPLIT_EPS: Mapping[str, str] = {
    "WeightedAverageNumberOfDilutedSharesOutstanding": "EarningsPerShareDiluted",
    "WeightedAverageNumberOfSharesOutstandingBasic": "EarningsPerShareBasic",
}
#: How far EPS must move against net income, opposite to the shares, for a share jump to be read as a split: a split
#: keyed x10 moves it by 1; a share count slipped alone (EPS as filed) by about 0, which the EPS identity holds.
SPLIT_EPS_MOVE = 0.5


def _unrestated_splits(records: list[FundamentalFact]) -> set[int]:
    """The share counts and per-share figures of a filing's current column (and its cover counts, dated after it) when
    a weighted-average share count lies SPLIT_JUMP or more from its own comparative and EPS moved inversely with it
    (or cannot be compared): a split the filing does not restate (round 48: EPS divided by 10 and shares multiplied
    by 10 in the newest filing's current column alone were consistent with each other and with net income, and
    served fresh at 42 of 42 filers)."""
    jumped = {
        acc
        for acc, moves in share_jumps(records).items()
        if any(
            abs(jump) >= SPLIT_JUMP and (eps is None or eps * math.copysign(1, jump) <= -SPLIT_EPS_MOVE)
            for jump, eps in moves
        )
    }
    if not jumped:
        return set()
    end = {acc: records[idx[0]].period_end for acc, idx in current_columns(records).items() if acc in jumped}
    return {
        i
        for i, f in enumerate(records)
        if f.accession in end and _SHARE_UNIT.search(f.unit) and f.period_end >= end[f.accession]
    }


def _level_slipped(records: list[FundamentalFact]) -> set[int]:
    """Every fact of a company whose money and per-share figures disagree across its whole history (EPS_LEVEL_BOUND),
    or of which half or more of the filings reporting total assets carry an impossible headline (IMPOSSIBLE_HEADLINES).
    Fewer such filings slipped against the company's others, which the scale checks judge cell by cell."""
    levels = eps_levels(records)
    if len(levels) >= EPS_LEVEL_FILINGS and abs(statistics.median(levels)) > EPS_LEVEL_BOUND:
        return set(range(len(records)))
    impossible = {
        f.accession for f in records if f.unit == "USD" and abs(f.value) > IMPOSSIBLE_HEADLINES.get(f.concept, math.inf)
    }
    if not impossible:
        return set()
    reporting = {f.accession for f in records if f.concept == "Assets" and f.unit == "USD"}
    if 2 * len(impossible & reporting) >= max(len(reporting), 1):
        return set(range(len(records)))
    return set()  # a cell or a filing slipped against the company's others is the scale checks' to hold


def alien_share(records: list[FundamentalFact]) -> dict[str, tuple[int, int]]:
    """Each original 10-Q or 10-K: (comparatives agreeing with no earlier report, comparatives). A comparative is a
    dollar fact for a period ending before the filing's current period end whose concept, unit and period an
    original filing filed earlier reported; it agrees when within 1% or a million dollars (a change of rounding)."""
    columns = current_columns(records)
    filed: dict[str, date] = {}
    facts: dict[str, list[FundamentalFact]] = defaultdict(list)
    for f in records:
        if f.form in ("10-Q", "10-K"):
            filed[f.accession] = max(filed.get(f.accession, f.filed), f.filed)
            facts[f.accession].append(f)
    seen: dict[tuple[str, str, date | None, date], list[float]] = defaultdict(list)
    out: dict[str, tuple[int, int]] = {}
    for acc in sorted(facts, key=lambda a: (filed[a], a)):
        end = records[columns[acc][0]].period_end if columns.get(acc) else None
        alien = total = 0
        for f in facts[acc]:
            key = (f.concept, f.unit, f.period_start, f.period_end)
            if f.unit == "USD" and end is not None and f.period_end < end and key in seen:
                total += 1
                alien += not any(abs(f.value - e) <= max(0.01 * abs(e), 1e6) for e in seen[key])
        out[acc] = (alien, total)
        for f in facts[acc]:
            seen[(f.concept, f.unit, f.period_start, f.period_end)].append(f.value)
    return out


def amendment_disagreement(records: list[FundamentalFact]) -> dict[str, tuple[int, int]]:
    """Each 10-K/A or 10-Q/A: (dollar facts disagreeing with what an original filing filed earlier first reported for
    the same concept, unit and period, by more than 1% and a million dollars; such facts). An amendment restates a
    few lines; one that disagrees with most of the original's figures is not the company's (round 49: an amendment
    filed beside the original, every dollar fact x0.43, x2 or x0.8, its columns exchanged, or last year's figures
    re-dated, was served, as the whole-filing rules judge originals only)."""
    first: dict[tuple[str, str, date | None, date], tuple[date, float]] = {}
    for f in records:
        if f.form in ("10-Q", "10-K"):
            key = (f.concept, f.unit, f.period_start, f.period_end)
            if key not in first or f.filed < first[key][0]:
                first[key] = (f.filed, f.value)
    out: dict[str, tuple[int, int]] = {}
    for f in records:
        if f.form not in ("10-Q/A", "10-K/A") or f.unit != "USD":
            continue
        reported = first.get((f.concept, f.unit, f.period_start, f.period_end))
        if reported is None or reported[0] > f.filed:
            continue
        off, total = out.get(f.accession, (0, 0))
        e = reported[1]
        out[f.accession] = (off + (abs(f.value - e) > max(0.01 * abs(e), 1e6)), total + 1)
    return out


#: Share of an amendment's dollar facts (AMENDED_LINES or more that an earlier original reported) disagreeing with
#: the original beyond which the amendment is held whole: of 65 genuine amendments of 123 filers with 50 or more, the
#: largest share is 0.35 (AAPL's 2010 10-K/A, restating revenue recognition), the next 0.23; a mis-keyed or foreign
#: amendment disagrees at about 1.
AMENDED_SHARE = 0.6
AMENDED_LINES = 50


def _whole_filings(records: list[FundamentalFact], transitions: frozenset[date]) -> set[int]:
    """Filings, histories and current share columns held together (D-036 11p, 11q, 11r, 11s, 11u, 11v)."""
    return (
        _misdated_filings_whole(records, transitions)
        | _level_slipped(records)
        | _unrestated_splits(records)
        | _foreign_amendments(records)
        | _forms_off_year_end(records, transitions)
        | _history_off_anchor(records)
        | _stub_filings(records)
    )


#: An original 10-Q or 10-K whose dollar facts number under FILING_SHARE of the median of the filer's previous
#: FILING_PEERS originals of the same form (at least 3) is no filing of the company's: it is held whole (round 51: a
#: 3-fact "10-Q" under a new accession made a stale company fresh). Of 5,738 genuine originals of 119 filers with 3 or
#: more earlier ones the lowest share is 0.41; a filer that is small throughout (a shell company) is small against
#: itself.
FILING_SHARE = 0.2
FILING_PEERS = 8


def filing_shares(records: list[FundamentalFact]) -> dict[str, float]:
    """Each original 10-Q and 10-K with 3 or more earlier ones of its form: its dollar facts over their median."""
    count: Counter[str] = Counter()
    form: dict[str, str] = {}
    filed: dict[str, date] = {}
    for f in records:
        if f.form in ("10-K", "10-Q"):
            form[f.accession], filed[f.accession] = f.form, f.filed
            count[f.accession] += f.unit == "USD"
    order = sorted(form, key=lambda a: (filed[a], a))
    out: dict[str, float] = {}
    for k, acc in enumerate(order):
        earlier = [count[b] for b in order[:k] if form[b] == form[acc]][-FILING_PEERS:]
        if len(earlier) >= 3 and (median := statistics.median(earlier)) > 0:  # filings of no dollar facts set no size
            out[acc] = count[acc] / median
    return out


def _stub_filings(records: list[FundamentalFact]) -> set[int]:
    """Every fact of an original filing far smaller than the filer's own (FILING_SHARE)."""
    small = {acc for acc, share in filing_shares(records).items() if share < FILING_SHARE}
    return {i for i, f in enumerate(records) if f.accession in small}


#: Days from an anniversary of the previous original 10-K's period end within which a 10-K's own period ends, and
#: beyond which a 10-Q's does: of 1,445 genuine 10-Ks of 123 filers, 3 end more than 10 days off it, and of 4,650
#: 10-Qs, 2 end within 10 days of it, all at the 3 filers that changed their fiscal year.
FORM_YEAR_END_DAYS = 10
_YEAR_DAYS = 365.2425


def _year_end_distance(day: date, year_end: date) -> float:
    rest = (day - year_end).days % _YEAR_DAYS
    return min(rest, _YEAR_DAYS - rest)


def form_year_end(
    records: list[FundamentalFact], transitions: frozenset[date] = frozenset()
) -> dict[str, tuple[str, float, bool]]:
    """Each original 10-Q or 10-K filed after a 10-K, in filing order: its form, the days its period end lies from an
    anniversary of the year end (the latest earlier 10-K that itself ended on it, or the first, or one after a
    transition report), and whether a later original 10-K ends off that anniversary too (the company moved its
    fiscal year end). A 10-K that ends off the year end does not become the reference."""
    columns = current_columns(records)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items()}
    form = {f.accession: f.form for f in records}
    filed: dict[str, date] = {}
    for f in records:
        filed[f.accession] = max(filed.get(f.accession, f.filed), f.filed)
    originals = sorted((a for a in end if form.get(a) in ("10-Q", "10-K")), key=lambda a: (filed[a], end[a], a))
    tens = [a for a in originals if form[a] == "10-K"]
    out: dict[str, tuple[str, float, bool]] = {}
    reference: str | None = None
    for acc in originals:
        if reference is not None and any(filed[reference] < day <= filed[acc] for day in transitions):
            reference = None
        if reference is None or filed[reference] == filed[acc]:
            reference = acc if form[acc] == "10-K" else reference
            continue
        year_end = end[reference]
        distance = _year_end_distance(end[acc], year_end)
        moved = any(filed[k] > filed[acc] and _year_end_distance(end[k], year_end) > FORM_YEAR_END_DAYS for k in tens)
        out[acc] = (form[acc], distance, moved)
        if form[acc] == "10-K" and (distance <= FORM_YEAR_END_DAYS or moved):
            reference = acc
    return out


def _forms_off_year_end(records: list[FundamentalFact], transitions: frozenset[date]) -> set[int]:
    """Every fact of a 10-K whose period ends off its fiscal year end, or of a 10-Q whose period ends on it: the form
    relabelled (round 50: AAPL's newest 10-K served as a 10-Q, MSFT's, PG's and AMZN's newest 10-Q as 10-Ks; a
    quarter's report never covers the year end, and an annual report ends on it). A filing followed by a 10-K off the
    old year end, the company having moved its fiscal year, is not judged."""
    bad = _off_year_end(records, transitions)
    return {i for i, f in enumerate(records) if f.accession in bad}


def _mixed_forms(records: list[FundamentalFact]) -> set[int]:
    """Every fact of a filing whose facts name more than one form: a filing has one form, and none of 16,596 genuine
    accessions of 123 filers carries two (round 55: AAPL's 10-K headline lines relabelled 10-Q were served as a
    10-Q's, and KO's 10-Q half relabelled 10-K served 316 facts as a 10-K's). Which form is true is not known, so the
    whole filing is held."""
    forms: dict[str, set[str]] = defaultdict(set)
    for f in records:
        forms[f.accession].add(f.form)
    mixed = {acc for acc, names in forms.items() if len(names) > 1}
    return {i for i, f in enumerate(records) if f.accession in mixed}


def _off_year_end(records: list[FundamentalFact], transitions: frozenset[date]) -> set[str]:
    """The 10-Ks that end off their fiscal year end and the 10-Qs that end on it (_forms_off_year_end); the 10-Ks are
    no year end for the filings after them (year_end_touch)."""
    return {
        acc
        for acc, (form, distance, moved) in form_year_end(records, transitions).items()
        if not moved and (distance > FORM_YEAR_END_DAYS if form == "10-K" else distance <= FORM_YEAR_END_DAYS)
    }


CASH_LINE = "CashAndCashEquivalentsAtCarryingValue"
CASH_TOTAL = "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"
#: The median share of cash in cash and restricted cash below which both lines are held across the history: of 89
#: genuine filers of 123 with both, the lowest median is 0.495 (single dates reach 0.118); a whole history keyed a
#: tenth puts it near 0.1.
CASH_SHARE_FLOOR = 0.25
#: The median ratio of a revenue line, annualised, to total assets on the same date, above which its whole history is
#: held: of 116 genuine filers of 123 the highest median is 3.8 (a drug distributor; single periods reach 22.7, and
#: fuel distributors run near 9), so 10 is reached only by a history keyed ten times or more.
TURNOVER_MEDIAN_BOUND = 10.0
ANCHOR_CELLS = 4


def history_anchors(records: list[FundamentalFact]) -> dict[str, tuple[float, int]]:
    """Each anchored line's median ratio over the filer's history and the dates it was measured on: cash to cash and
    restricted cash (both on one filing's same date), and each revenue line, annualised, to total assets."""
    balances: dict[tuple[str, date], dict[str, float]] = defaultdict(dict)
    for f in records:
        if f.unit == "USD" and f.period_start is None and f.concept in (CASH_LINE, CASH_TOTAL, "Assets"):
            balances[(f.accession, f.period_end)][f.concept] = f.value
    ratios: dict[str, list[float]] = defaultdict(list)
    for d in balances.values():
        if CASH_LINE in d and d.get(CASH_TOTAL, 0) > 0:
            ratios[CASH_LINE].append(d[CASH_LINE] / d[CASH_TOTAL])
    for f in records:
        if f.unit != "USD" or f.concept not in _REVENUE_LINES or f.period_start is None or f.value <= 0:
            continue
        days = (f.period_end - f.period_start).days + 1
        assets = balances.get((f.accession, f.period_end), {}).get("Assets", 0.0)
        if _FLOW_DAYS[0] <= days <= _FLOW_DAYS[1] and assets > 0:
            ratios[f.concept].append(f.value * 365 / days / assets)
    return {concept: (statistics.median(v), len(v)) for concept, v in ratios.items()}


#: Operating expense lines tried in the income statement's own sum: operating income = revenue - some of them (a line
#: named for income adds).
_OPERATING_LINES = (
    "CostOfRevenue",
    "CostOfGoodsAndServicesSold",
    "CostOfGoodsAndServicesSoldExcludingDepreciationDepletionAndAmortization",
    "SellingGeneralAndAdministrativeExpense",
    "ResearchAndDevelopmentExpense",
    "ResearchAndDevelopmentExpenseExcludingAcquiredInProcessCost",
    "SellingAndMarketingExpense",
    "GeneralAndAdministrativeExpense",
    "DepreciationDepletionAndAmortization",
    "DepreciationAndAmortization",
    "AmortizationOfIntangibleAssets",
    "RestructuringCharges",
    "GoodwillImpairmentLoss",
    "AssetImpairmentCharges",
    "OperatingExpenses",
    "CostsAndExpenses",
    "OtherCostAndExpenseOperating",
    "OtherOperatingIncomeExpenseNet",
    "TechnologyAndDevelopmentExpense",
    "FulfillmentExpense",
    "MarketingExpense",
    "OperatingCostsAndExpenses",
    "BusinessCombinationIntegrationRelatedCosts",
    "RestructuringSettlementAndImpairmentProvisions",
    "OtherOperatingIncome",
    "SellingGeneralAndAdministrativeExpenseExcludingOther",
    "ResearchDevelopmentAndRelatedExpenses",
    "ProvisionForDoubtfulAccounts",
)
#: The income statement's sum: tried over the OPERATING_LINES_TRIED lines most often present (each in half of the
#: periods or more), in sets of up to OPERATING_SET lines; a set closes a period within 0.5% of revenue. Revenue is
#: held across its history when no set closes STATEMENT_AS_FILED of its periods as filed and one closes
#: STATEMENT_RESCALED of them with revenue a power of ten (10, 100) off: of 186 genuine revenue lines of 123 filers,
#: 136 close 0.8 or more as filed and no line closes more than 0.15 with revenue rescaled.
OPERATING_LINES_TRIED = 8
OPERATING_SET = 5
STATEMENT_CLOSE = 0.005
STATEMENT_AS_FILED = 0.5
STATEMENT_RESCALED = 0.8
_RESCALE_POWERS = (1, -1, 2, -2)


def statement_closing(records: list[FundamentalFact]) -> dict[str, dict[int, float]]:
    """Each revenue line with ANCHOR_CELLS or more periods of an original 10-Q or 10-K that also report operating
    income: for each power p (0 as filed, then _RESCALE_POWERS), the largest share of those periods that one set of
    operating lines closes with revenue divided by 10^p."""
    periods: dict[tuple[str, date | None, date], dict[str, float]] = defaultdict(dict)
    wanted = {*_REVENUE_LINES, *_OPERATING_LINES, "OperatingIncomeLoss"}
    for f in records:
        if f.unit == "USD" and f.period_start is not None and f.form in ("10-K", "10-Q") and f.concept in wanted:
            periods[(f.accession, f.period_start, f.period_end)].setdefault(f.concept, f.value)
    out: dict[str, dict[int, float]] = {}
    for revenue in _REVENUE_LINES:
        rows = [d for d in periods.values() if d.get(revenue, 0) > 0 and "OperatingIncomeLoss" in d]
        if len(rows) < ANCHOR_CELLS:
            continue
        present = Counter(line for d in rows for line in _OPERATING_LINES if line in d)
        common = [line for line, n in present.most_common(OPERATING_LINES_TRIED) if 2 * n >= len(rows)]
        sets = [s for size in range(1, OPERATING_SET + 1) for s in itertools.combinations(common, size)]
        shares: dict[int, float] = {}
        for power in (0, *_RESCALE_POWERS):
            best = 0.0
            for lines in sets:
                closed = total = 0
                for d in rows:
                    if all(line in d for line in lines):
                        total += 1
                        top = d[revenue] / 10**power
                        rest = sum(d[line] if "Income" in line else -d[line] for line in lines)
                        closed += abs(top + rest - d["OperatingIncomeLoss"]) <= STATEMENT_CLOSE * top
                if total >= ANCHOR_CELLS:
                    best = max(best, closed / total)
            shares[power] = best
            if power == 0 and best >= STATEMENT_AS_FILED:
                break
        out[revenue] = shares
    return out


#: A signed identity that closes (within IDENTITY_CLOSE of its largest term) under half of a filer's periods as filed
#: but IDENTITY_RESCALED or more with one term a power of ten off, that term still material (a tenth of the largest
#: or more: shrinking a small term into insignificance closes anything), has that term keyed wrong across its whole
#: history: every comparison of the line with itself moved with it (round 51: assets and liabilities-and-equity x10
#: at 43 of 43 filers). Of 1,467 identity lines of 122 genuine filers none closes more than 0.17 rescaled.
IDENTITY_CLOSE = 0.005
IDENTITY_RESCALED = 0.8
IDENTITY_MATERIAL = 0.1
_IDENTITY_POWERS = (1, -1, 2, -2, 3, -3)


def identity_rescaled(records: list[FundamentalFact]) -> set[str]:
    """The concepts whose whole history a power of ten off closes a signed identity that does not close as filed."""
    cells: dict[tuple[str, date | None, date], dict[str, float]] = defaultdict(dict)
    for f in records:
        if f.unit == "USD" and f.form in ("10-K", "10-Q"):
            cells[(f.accession, f.period_start, f.period_end)].setdefault(f.concept, f.value)
    out: set[str] = set()
    for identity in SIGNED_IDENTITIES:
        rows: list[list[tuple[str, float]]] = []
        for d in cells.values():
            terms: list[tuple[str, float]] = []
            for concepts, coef, optional in identity:
                got = next((c for c in concepts if c in d), None)
                if (coef == 0.0 and got is not None) or (coef != 0.0 and got is None and not optional):
                    break
                if coef != 0.0 and got is not None:
                    terms.append((got, coef * d[got]))
            else:
                if len(terms) >= 2:
                    rows.append(terms)
        if len(rows) < ANCHOR_CELLS:
            continue

        def closing(term: str | None, power: int, rows: list[list[tuple[str, float]]] = rows) -> float:
            hit = 0
            for terms in rows:
                values = [v / 10**power if c == term else v for c, v in terms]
                top = max(abs(v) for v in values)
                moved = [v for (c, _), v in zip(terms, values, strict=True) if c == term]
                if term is not None and (not moved or abs(moved[0]) < IDENTITY_MATERIAL * top):
                    continue
                hit += abs(sum(values)) <= IDENTITY_CLOSE * top
            return hit / len(rows)

        if 2 * closing(None, 0) >= 1:
            continue
        present = {c for terms in rows for c, _ in terms}
        out |= {c for c in present if any(closing(c, p) >= IDENTITY_RESCALED for p in _IDENTITY_POWERS)}
    return out


#: Balance-sheet lines a total is tried against, as with the income statement (statement_closing): total assets =
#: some of the asset lines, total liabilities and equity = some of the liabilities and equity lines, within
#: STATEMENT_CLOSE of the total. Tried over the OPERATING_LINES_TRIED + 2 lines most often present (each in half of the
#: periods or more), in sets of up to OPERATING_SET + 1. Both twins are held across their history when neither total
#: closes STATEMENT_AS_FILED of its dates as filed and one closes BALANCE_RESCALED or more a power of ten off (round
#: 51: AMZN reports no total liabilities, so no identity anchors its assets). Of 122 genuine filers, 98 close their
#: liabilities and equity and 30 their assets 0.8 or more as filed (INTC 0.51, MCD 0.79); none closes either more
#: than 0.28 rescaled.
BALANCE_RESCALED = 0.5
_BALANCE_LINES: dict[str, tuple[str, ...]] = {
    "LiabilitiesAndStockholdersEquity": (
        "Liabilities",
        "LiabilitiesCurrent",
        "LiabilitiesNoncurrent",
        "LongTermDebtNoncurrent",
        "OperatingLeaseLiabilityNoncurrent",
        "OtherLiabilitiesNoncurrent",
        "DeferredIncomeTaxLiabilitiesNet",
        "DeferredTaxLiabilitiesNoncurrent",
        "StockholdersEquity",
        "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
        "MinorityInterest",
        "CommitmentsAndContingencies",
        "TemporaryEquityCarryingAmountAttributableToParent",
        "RedeemableNoncontrollingInterestEquityCarryingAmount",
        "LongTermDebtAndCapitalLeaseObligations",
        "FinanceLeaseLiabilityNoncurrent",
        "PensionAndOtherPostretirementDefinedBenefitPlansLiabilitiesNoncurrent",
        "AccruedIncomeTaxesNoncurrent",
        "LiabilityForUncertainTaxPositionsNoncurrent",
        "LongTermDebt",
    ),
    "Assets": (
        "AssetsCurrent",
        "AssetsNoncurrent",
        "PropertyPlantAndEquipmentNet",
        "Goodwill",
        "IntangibleAssetsNetExcludingGoodwill",
        "IntangibleAssetsNetIncludingGoodwill",
        "OperatingLeaseRightOfUseAsset",
        "OtherAssetsNoncurrent",
        "OtherAssets",
        "LongTermInvestments",
        "DeferredIncomeTaxAssetsNet",
        "MarketableSecuritiesNoncurrent",
        "EquityMethodInvestments",
        "FinanceLeaseRightOfUseAsset",
        "PropertyPlantAndEquipmentAndFinanceLeaseRightOfUseAssetAfterAccumulatedDepreciationAndAmortization",
        "RestrictedCashNoncurrent",
        "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent",
        "LongTermInvestmentsAndReceivablesNet",
        "DeferredCostsNoncurrent",
        "PrepaidPensionCosts",
        "AssetsHeldInTrustNoncurrent",
        "NotesAndLoansReceivableNetNoncurrent",
    ),
}


def balance_closing(records: list[FundamentalFact]) -> dict[str, dict[int, float]]:
    """Each balance-sheet total with ANCHOR_CELLS or more dates of an original 10-Q or 10-K: for each power p (0 as
    filed, then _RESCALE_POWERS, tried only while no total closes as filed), the largest share of its dates that one
    set of its lines closes with the total divided by 10^p."""
    cells: dict[tuple[str, date], dict[str, float]] = defaultdict(dict)
    for f in records:
        if f.unit == "USD" and f.period_start is None and f.form in ("10-K", "10-Q"):
            cells[(f.accession, f.period_end)].setdefault(f.concept, f.value)
    out: dict[str, dict[int, float]] = {}
    for total, lines in _BALANCE_LINES.items():
        rows = [d for d in cells.values() if d.get(total, 0) > 0]
        if len(rows) < ANCHOR_CELLS:
            continue
        present = Counter(line for d in rows for line in lines if line in d)
        common = [line for line, n in present.most_common(OPERATING_LINES_TRIED + 2) if 2 * n >= len(rows)]
        sums = []
        for size in range(1, OPERATING_SET + 2):
            for chosen in itertools.combinations(common, size):
                pairs = [(sum(d[line] for line in chosen), d[total]) for d in rows if all(line in d for line in chosen)]
                if len(pairs) >= ANCHOR_CELLS:
                    sums.append(pairs)

        def share(power: int, sums: list[list[tuple[float, float]]] = sums) -> float:
            best = 0.0
            for pairs in sums:
                hit = sum(abs(part - top / 10**power) <= STATEMENT_CLOSE * top / 10**power for part, top in pairs)
                best = max(best, hit / len(pairs))
            return best

        shares = {0: share(0)}
        if shares[0] >= STATEMENT_AS_FILED:
            return {}  # a total that closes as filed vouches for both twins
        shares.update({p: share(p) for p in _RESCALE_POWERS})
        out[total] = shares
    return out


#: Tags filers use for one line (a switch at ASC 606, a continuing-operations tag, equity with or without minority
#: interest). The same period under two of them is the same figure or near it, never a power of ten apart.
SIBLING_TAGS: tuple[tuple[str, ...], ...] = (
    (*_REVENUE_LINES, "RevenuesNetOfInterestExpense"),
    ("CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold"),
    ("NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"),
    ("NetCashProvidedByUsedInInvestingActivities", "NetCashProvidedByUsedInInvestingActivitiesContinuingOperations"),
    ("NetCashProvidedByUsedInFinancingActivities", "NetCashProvidedByUsedInFinancingActivitiesContinuingOperations"),
    ("CashAndCashEquivalentsAtCarryingValue", "Cash", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"),
    ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"),
    ("NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic"),
    (
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest",
        "IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments",
    ),
)  # long-term debt is left out: its tags name a total, its noncurrent part or one issue (PFE's 2020 10-K: 4,000M of
#    one issue beside noncurrent debt of 37,133M)
#: How near two values must be to agree, or to sit a power of ten apart: log10 of 1.05, as a later filing's comparative
#: restates the period (round 53: BAC's 2025 third quarter 28,088M as filed, 29,040M a year later).
SIBLING_CLOSE = 0.0212
#: How near a power of ten a sibling's figure must sit: log10 of 1.12, as a part sits a little below its total (round
#: 54: KO's cash x10, 134,540M, beside cash with restricted cash of 14,131M is 9.52 times it).
SIBLING_POWER_CLOSE = 0.0492
_SIBLING_POWERS = (1, -1, 2, -2, 3, -3)


def sibling_slips(records: list[FundamentalFact]) -> set[int]:
    """A filing's line keyed a power of ten off the same periods reported under the line's sibling tags, with no
    figure of another filing or another tag agreeing with it (round 53: a newest filing's revenue moved to a tag the
    filer never used, or added beside its own tag, times 10, was served at 17 of 38 filers, as no history of the new
    tag existed to compare). A fact is weighed when any other figure of its family reports its period, unit and
    sign (its own tag in another filing included); it is off when it sits a power of ten (within SIBLING_CLOSE) from
    a figure under another tag of the family and agrees with none. A line of a filing is held whole when most of its
    weighed facts are off: a same-tag comparative alone is left to _comparative_errors, and a genuine line whose
    other figures agree with its history outweighs one figure set beside a slip."""
    family = {concept: n for n, tags in enumerate(SIBLING_TAGS) for concept in tags}
    cells: dict[tuple[int, str, date | None, date], list[int]] = defaultdict(list)
    earlier: dict[tuple[int, str, int | None], list[FundamentalFact]] = defaultdict(list)
    for i, f in enumerate(records):
        if f.concept in family and f.value:
            cells[(family[f.concept], f.unit, f.period_start, f.period_end)].append(i)
            earlier[(family[f.concept], f.unit, _months(f))].append(f)
    filings_of: dict[str, set[str]] = defaultdict(set)
    for f in records:
        filings_of[f.concept].add(f.accession)
    weighed: Counter[tuple[str, str, str]] = Counter()
    off: Counter[tuple[str, str, str]] = Counter()
    for idx in cells.values():
        for i in idx:
            f = records[i]
            logs = [
                (records[j].concept != f.concept, x)
                for j in idx
                if (records[j].concept, records[j].accession) != (f.concept, f.accession)
                and f.value * records[j].value > 0  # a slip keeps the sign (Urban One restated a cash flow -0.1x)
                and (x := _log_quotient(f.value, records[j].value)) is not None
            ]
            key = (f.concept, f.unit, f.accession)
            agrees = any(abs(x) <= SIBLING_CLOSE for _, x in logs)
            # a tag no other filing uses, agreeing with no figure of its period, is also judged against its history
            lone = _lone_cell_off(f, earlier) if not agrees and filings_of[f.concept] == {f.accession} else None
            if not logs and lone is None:
                continue
            weighed[key] += 1
            power = any(sibling and abs(x - k) <= SIBLING_POWER_CLOSE for sibling, x in logs for k in _SIBLING_POWERS)
            off[key] += not agrees and (power or bool(lone))
    slipped = {key for key, n in off.items() if 2 * n > weighed[key]}
    return {i for i, f in enumerate(records) if (f.concept, f.unit, f.accession) in slipped}


#: A fact under a tag no other filing uses that agrees with no figure of its period (or that no other figure reports)
#: is off when its line's latest earlier period of the same length and sign, under any tag in another filing at most
#: LONE_REACH days before it, is more than 10**LONE_GAP apart (3.16 times) (round 54: a newest filing's revenue
#: moved alone to an unused tag x10 was served; LLY's operating cash flow /10 sits 4.96 times below a year before).
LONE_GAP = 0.5
LONE_REACH = 400


def _months(f: FundamentalFact) -> int | None:
    """A period's length in whole months, None for a balance (an instant)."""
    return None if f.period_start is None else round((f.period_end - f.period_start).days / 30.44)


def _lone_cell_off(
    f: FundamentalFact,
    earlier: Mapping[tuple[int, str, int | None], list[FundamentalFact]],
) -> bool | None:
    """Whether a lone cell sits more than 10**LONE_GAP from its line's latest earlier period of the same length in
    another filing (None when there is none within LONE_REACH days, or none of its sign)."""
    family = next(n for n, tags in enumerate(SIBLING_TAGS) if f.concept in tags)
    before = [
        g
        for g in earlier.get((family, f.unit, _months(f)), ())
        if g.accession != f.accession and 0 < (f.period_end - g.period_end).days <= LONE_REACH and g.value * f.value > 0
    ]
    if not before:
        return None
    latest = max(g.period_end for g in before)
    logs = [x for g in before if g.period_end == latest and (x := _log_quotient(f.value, g.value)) is not None]
    return bool(logs) and min(abs(x) for x in logs) > LONE_GAP


def _history_off_anchor(records: list[FundamentalFact]) -> set[int]:
    """A line keyed by a power of ten across its whole history moves with every check that compares it with itself
    (round 50: AAPL's, AMZN's and 31 more filers' cash a tenth, WMT's and 14 more filers' revenue ten times, were
    served). Cash whose median share of cash and restricted cash is below CASH_SHARE_FLOOR is held with that total;
    a revenue line whose median turnover of assets is above TURNOVER_MEDIAN_BOUND, or whose income statement closes
    only with it rescaled by a power of ten (statement_closing), is held (D-036 11u)."""
    off: set[str] = set()
    for concept, (median, cells) in history_anchors(records).items():
        if cells < ANCHOR_CELLS:
            continue
        if concept == CASH_LINE and median < CASH_SHARE_FLOOR:
            off |= {CASH_LINE, CASH_TOTAL}
        elif concept != CASH_LINE and median > TURNOVER_MEDIAN_BOUND:
            off.add(concept)
    slipped = identity_rescaled(records)
    for shares in balance_closing(records).values():
        if any(shares.get(p, 0.0) >= BALANCE_RESCALED for p in _RESCALE_POWERS):
            slipped |= set(_TWIN_TOTALS)
    off |= slipped | (set(_TWIN_TOTALS) if slipped & set(_TWIN_TOTALS) else set())
    for revenue, shares in statement_closing(records).items():
        if shares[0] < STATEMENT_AS_FILED and any(shares.get(p, 0.0) >= STATEMENT_RESCALED for p in _RESCALE_POWERS):
            off.add(revenue)
    return {i for i, f in enumerate(records) if f.concept in off and f.unit == "USD"}


def _foreign_amendments(records: list[FundamentalFact]) -> set[int]:
    """Every fact of a 10-K/A or 10-Q/A most of whose dollar figures disagree with the originals' (AMENDED_SHARE)."""
    bad = {
        acc
        for acc, (off, total) in amendment_disagreement(records).items()
        if total >= AMENDED_LINES and off >= AMENDED_SHARE * total
    }
    return {i for i, f in enumerate(records) if f.accession in bad}


def _misdated_filings_whole(records: list[FundamentalFact], transitions: frozenset[date] = frozenset()) -> set[int]:
    """Every fact of an original 10-Q or 10-K dated off its fiscal year: one that no longer touches the previous 10-K's
    year end (round 45: a whole newest filing dated 1 to 6 months forward, values and lag kept, was served fresh
    under the next period's dates; 5 of 6,057 genuine filings of 123 filers miss it, all at a change of fiscal year),
    or whose current and comparative columns were exchanged (round 45: AAPL's 2026 10-K served its 2025 figures as
    current), or whose current column is half zeros or more (round 46: PG's newest 10-Q with every value 0 served 182
    zero facts fresh, EPS, goodwill and debt among them; ZEROED_SHARE), or whose comparatives agree with none of the
    company's earlier figures (another registrant's filing; ALIEN_SHARE), or whose current figures are the company's
    own of a year earlier (round 47: last year's filing re-dated a year on; YEAR_BACK_SHARE). A filing made after a
    transition report (a change of fiscal year) is not judged against the old year end."""
    off = _off_year_end(records, transitions)
    bad = {acc for acc, (_, touched) in year_end_touch(records, transitions, off).items() if not touched}
    bad |= {
        acc
        for acc, (equal, total) in year_back_share(records).items()
        if total >= YEAR_BACK_LINES and equal >= YEAR_BACK_SHARE * total
    }
    bad |= {
        acc
        for acc, (alien, total) in alien_share(records).items()
        if total >= ALIEN_LINES and alien >= (ALIEN_SHARE * total)
    }
    bad |= {
        acc
        for acc, idx in current_columns(records).items()
        if len(idx) >= ZEROED_LINES and sum(records[i].value == 0 for i in idx) >= ZEROED_SHARE * len(idx)
    }
    bad |= {
        acc
        for (acc, _), (equal, total) in swapped_share(records).items()
        if total >= SWAPPED_LINES and equal >= SWAPPED_SHARE * total
    }
    return {i for i, f in enumerate(records) if f.accession in bad}


def _relabelled_cells(records: list[FundamentalFact]) -> set[int]:
    """A fact at its filing's current period end in a unit other than the filing's reporting currency (its current
    column's most common), whose concept the same filing reports in that currency for other periods but not for this
    one: the current cell relabelled alone, its comparatives left in dollars (round 40: AAPL's revenue as EUR x1000,
    NVDA's as JPY x150 and revenue as shares were served; _unit_slips judges a concept's units across filings). Of
    552,004 genuine concept-filing pairs of 45 filers, 28 carry a period only in another currency beside
    reporting-currency periods, all footnote amounts (debt face values, 3M's asbestos liability) and none at the
    current period end. Six genuine facts carry a count or a duration ('item', 'pure') at the current end of a
    concept also tagged in dollars (3M's businesses acquired, NVDA's and WMT's award terms): only a move into another
    currency, into shares or of a headline line is judged."""
    columns = current_columns(records)
    reporting: dict[str, str] = {}
    end: dict[str, date] = {}
    for acc, idx in columns.items():
        reporting[acc] = Counter(records[i].unit for i in idx).most_common(1)[0][0]
        end[acc] = records[idx[0]].period_end
    in_currency: set[tuple[str, str]] = set()
    periods: set[tuple[str, str, date | None, date]] = set()
    for f in records:
        if f.accession in reporting and f.unit == reporting[f.accession]:
            in_currency.add((f.accession, f.concept))
            periods.add((f.accession, f.concept, f.period_start, f.period_end))
    return {
        i
        for i, f in enumerate(records)
        if f.accession in reporting
        and f.period_end == end[f.accession]
        and f.unit != reporting[f.accession]
        and (_is_currency(f.unit) or f.unit == "shares" or _is_headline(f.concept))
        and f.taxonomy != "dei"
        and (f.accession, f.concept) in in_currency
        and (f.accession, f.concept, f.period_start, f.period_end) not in periods
    }


def _is_headline(concept: str) -> bool:
    """A headline line: NEVER_ZERO's totals but the share count (cover-dated: TSLA's 2021 count ends a day before its
    year), the paired flows, EPS and every NetCashProvidedByUsedIn* total."""
    return (
        concept.startswith("NetCashProvidedByUsedIn")
        or concept in _PAIRED_FLOWS
        or concept in {"EarningsPerShareBasic", "EarningsPerShareDiluted"}
        or (concept in NEVER_ZERO and concept != "CommonStockSharesOutstanding")
    )


#: Days off its filing's column end within which a headline fact's end is a date moved, not a period of its own: no
#: genuine headline fact of an original filing of 45 filers ends 1 to 79 days off (PEP's 12-week quarters, 80 to 84).
SHIFTED_END_DAYS = 60


def _shifted_ends(records: list[FundamentalFact]) -> set[int]:
    """A headline fact (_is_headline) of an original 10-Q or 10-K whose period ends 1 to SHIFTED_END_DAYS days off
    the end of its filing's current column: its end date moved a day hid a slipped value from every check that pairs
    it with the column (round 40: AAPL's revenue x10 dated a day early and MSFT's net income x10 were served fresh; a
    moved start is _lonely_periods'). Of 109,868 genuine headline facts of original filings of 45 filers none is
    dated so; a genuine period of its own ends 80 days or more away."""
    columns = current_columns(records)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items() if records[idx[0]].form in ("10-Q", "10-K")}
    return {
        i
        for i, f in enumerate(records)
        if f.accession in end
        and _is_headline(f.concept)
        and 0 < abs((f.period_end - end[f.accession]).days) <= SHIFTED_END_DAYS
    }


#: The headline lines reported at a date: every other headline line is reported over a period.
_HEADLINE_BALANCES = frozenset(
    {
        "Assets",
        "AssetsCurrent",
        "Liabilities",
        "LiabilitiesCurrent",
        "LiabilitiesAndStockholdersEquity",
        "StockholdersEquity",
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    }
)


#: Share counts: never in a currency (no genuine fact of 123 filers is).
_SHARE_COUNTS = frozenset(
    {
        *_AVERAGE_SHARES,
        "CommonStockSharesOutstanding",
        "CommonStockSharesIssued",
        "EntityCommonStockSharesOutstanding",
    }
)
#: Money headlines: always in the filing's reporting currency (every genuine fact of 123 filers is).
_MONEY_HEADLINES = frozenset(
    {
        *_HEADLINE_BALANCES,
        *_HEADLINE_INCOME,
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "CostOfRevenue",
        "GrossProfit",
        "OperatingIncomeLoss",
        "IncomeTaxExpenseBenefit",
        "LongTermDebt",
        "LongTermDebtNoncurrent",
        "LongTermDebtCurrent",
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInInvestingActivities",
        "NetCashProvidedByUsedInFinancingActivities",
    }
)


#: Money headlines a filer also reports in other currencies, beside the reporting-currency total (PEP's current debt).
_DEBT_IN_CURRENCIES = frozenset({"LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtCurrent"})


#: A filing's current column names its reporting currency only with at least this many currency lines; a smaller
#: filing is judged in the company's (round 72: DIS's 10-K/A 0001744489-24-000064 carries three net income cells
#: alone, so its net income relabelled EUR across the whole history made EUR its currency and was served; of the 45
#: filers' filings only that one has fewer than three).
REPORTING_COLUMN_LINES = 3


def unit_class_slips(records: list[FundamentalFact]) -> set[int]:
    """A fact in a unit its concept never carries: a share count in a currency, EPS in a currency or in shares, or a
    money headline or EPS in anything but its filing's reporting currency (its current column's most common unit, when
    the column has REPORTING_COLUMN_LINES currency lines and its filing's comparatives are mostly in the same unit,
    else the company's most common currency). Only long-term debt
    is reported in another currency beside its total, and then
    only with a fact of the reporting currency for the same period (PEP's current debt in euros and Canadian dollars
    is a detail of its dollar total: the only 5 of 302,749 genuine money-headline cells of 123 filers in two units;
    round 56: HD's revenue copied in euros beside its dollar figure, AAPL's net income in pounds, KO's revenue as
    'USD/shares' were served). A line relabelled across its whole history leaves no earlier filing in the old unit
    for _unit_slips to compare with (round 49: AAPL's net income as EUR or as shares, its total assets as shares, its
    weighted shares as USD were served). Of 2.53 million genuine facts of 123 filers none is held: EPS is in a
    currency per share or, at 10 filers' 2009-2010 filings, 'pure'; no share count carries a currency, and every money
    headline is in its filing's reporting currency, long-term debt also beside it."""
    columns = current_columns(records)
    in_column = {i for idx in columns.values() for i in idx}
    comparatives: dict[str, Counter[str]] = {}
    for i, f in enumerate(records):
        if i not in in_column and _is_currency(f.unit):
            comparatives.setdefault(f.accession, Counter())[f.unit] += 1
    reporting: dict[str, str] = {}
    relabelled: set[int] = set()
    for acc, idx in columns.items():
        if len({records[i].concept for i in idx}) < REPORTING_COLUMN_LINES:
            continue
        own = Counter(records[i].unit for i in idx).most_common(1)[0][0]
        beside = comparatives.get(acc)
        # a filing changing its reporting currency restates its comparatives in the new one; a current column alone in
        # another currency was relabelled, and all of it in that currency is held (round 73: MSFT's newest 10-Q's
        # current facts as EUR, its comparatives in USD, served revenue 92,279M EUR and held the 23 USD
        # comparatives). Of 6,534 filings of 123 filers, none has a current column in another currency than most of
        # its comparatives.
        if beside is None or beside.most_common(1)[0][0] == own:
            reporting[acc] = own
        else:
            relabelled |= {i for i in idx if records[i].unit == own}
    currencies = Counter(f.unit for f in records if _is_currency(f.unit))
    usual = currencies.most_common(1)[0][0] if currencies else None
    in_reporting = {
        (f.accession, f.concept, f.period_start, f.period_end)
        for f in records
        if f.concept in _MONEY_HEADLINES and f.unit == reporting.get(f.accession, usual)
    }
    held: set[int] = set(relabelled)
    for i, f in enumerate(records):
        if f.concept in _SHARE_COUNTS:
            wrong = _is_currency(f.unit)
        elif f.concept in ("EarningsPerShareBasic", "EarningsPerShareDiluted"):
            money, _, per = f.unit.partition("/")
            wrong = (
                _is_currency(f.unit)
                or f.unit == "shares"
                or (per == "shares" and _is_currency(money) and money != reporting.get(f.accession, usual))
            )
        elif f.concept in _MONEY_HEADLINES:
            wrong = f.unit != reporting.get(f.accession, usual) and (
                f.concept not in _DEBT_IN_CURRENCIES
                or (f.accession, f.concept, f.period_start, f.period_end) not in in_reporting
            )
        else:
            continue
        if wrong:
            held.add(i)
    return held


def _wrong_period_kind(records: list[FundamentalFact]) -> set[int]:
    """A headline flow reported at a date, or a headline balance over a period: the period type changed hid a slipped
    or flipped value from every check, which pairs a fact with others of its own kind (round 41: AAPL's revenue x10
    with no start, AAPL's equity x10 with one, were served fresh, the revenue beside its genuine duration cell). Of
    the 175,695 genuine headline facts of the 10-K and 10-Q filings of 45 filers, amendments included, none is.
    Round 79: any other line learned to be only an instant or only a duration (sec_line_traits) given the other
    type, as AAPL's accounts payable x10 with a start and MSFT's R&D x10 without one were served fresh. Learned on
    the 45 filers alone, these lines and LEARNED_NEVER_NEGATIVE hold 18 of the 26,912 facts of the 78 other filers'
    newest filings (at 9 small filers, 3 already held); the lists are learned from all 123."""
    return {
        i
        for i, f in enumerate(records)
        if (_is_headline(f.concept) and (f.period_start is None) == (f.concept not in _HEADLINE_BALANCES))
        or (f.period_start is None and f.concept in LEARNED_DURATIONS)
        or (f.period_start is not None and f.concept in LEARNED_INSTANTS)
    }


#: Days (start and end offsets added) within which a headline period of its own lies beside a filing's own period.
LONELY_PERIOD_DAYS = 40
#: Lines that make a period one of the filing's own.
LONELY_PERIOD_LINES = 3


def _lonely_periods(records: list[FundamentalFact]) -> set[int]:
    """A headline flow whose period no other line of its filing reports, within LONELY_PERIOD_DAYS of a period that at
    least LONELY_PERIOD_LINES lines report: its start or end moved a few days, which took a slipped value out of
    every check that pairs it with its period (round 41: MSFT's quarter net income x10 with its start a day late,
    and AMZN's and KO's, diluted EPS x10 at AAPL, MSFT and AMZN, were served fresh). Of the 10-K and 10-Q filings of
    45 filers, amendments included, no genuine headline fact is so; a genuine period of its own (ORCL's fourth
    quarter revenue in its 10-K) lies a quarter or more from the filing's periods."""
    lines: dict[tuple[str, date | None, date], set[str]] = defaultdict(set)
    for f in records:
        lines[(f.accession, f.period_start, f.period_end)].add(f.concept)
    busy: dict[str, list[tuple[date, date]]] = defaultdict(list)
    for (acc, start, end), concepts in lines.items():
        if start is not None and len(concepts) >= LONELY_PERIOD_LINES:
            busy[acc].append((start, end))
    out: set[int] = set()
    for i, f in enumerate(records):
        start = f.period_start
        if start is None or not _is_headline(f.concept) or len(lines[(f.accession, start, f.period_end)]) > 1:
            continue
        if any(
            0 < abs((s - start).days) + abs((e - f.period_end).days) <= LONELY_PERIOD_DAYS for s, e in busy[f.accession]
        ):
            out.add(i)
    return out


def _moved_tags(records: list[FundamentalFact]) -> set[int]:
    """In an original 10-Q or 10-K, the current cells of a headline flow with no comparative a year earlier, while
    another headline flow of the same unit and length has comparatives but no current cell: the current figures
    moved to another tag (round 41: AAPL's and MSFT's revenue x10 moved from the contract-revenue tag to Revenues
    were served, the comparatives left behind). Of 2,795 genuine original filings of 45 filers none is so."""
    columns = current_columns(records)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items() if records[idx[0]].form in ("10-Q", "10-K")}
    seen: dict[tuple[str, str, str, int], list[bool]] = defaultdict(lambda: [False, False])
    cells: dict[tuple[str, str, str, int], list[int]] = defaultdict(list)
    for i, f in enumerate(records):
        if f.accession not in end:
            continue
        gap = (end[f.accession] - f.period_end).days
        if f.period_start is None:  # a balance: its comparative is any earlier date the filing reports it on
            key = (f.accession, f.concept, f.unit, -1)
            comparative = gap > 0
        else:
            key = (f.accession, f.concept, f.unit, round((f.period_end - f.period_start).days / 91))
            comparative = abs(gap - 365) <= PAIRED_TOLERANCE_DAYS
        if gap == 0:
            seen[key][0] = True
            cells[key].append(i)
        elif comparative:
            seen[key][1] = True
    groups: dict[tuple[str, str, int], list[tuple[str, bool, bool]]] = defaultdict(list)
    for (acc, concept, unit, length), (current, comparative) in seen.items():
        groups[(acc, unit, length)].append((concept, current, comparative))
    out: set[int] = set()
    for (acc, unit, length), members in groups.items():
        lost = [c for c, current, comparative in members if comparative and not current and _anchors_move(c)]
        if not lost:
            continue
        families = {_family(c) for c in lost}
        for concept, current, comparative in members:
            if current and not comparative and (_anchors_move(concept) or _family(concept) in families):
                out.update(cells[(acc, concept, unit, length)])
    return out


def _anchors_move(concept: str) -> bool:
    """A line every original filing reports in its current column: one with comparatives and no current cell lost it."""
    return _is_headline(concept) or concept in _HEADLINE_BALANCES


def _family(concept: str) -> str:
    """A concept's leading word, which its alternative standard tags share (EarningsPerShareBasicAndDiluted for
    EarningsPerShareDiluted, Cash for CashAndCashEquivalentsAtCarryingValue, StockholdersEquityIncluding... for
    StockholdersEquity): ``"Earnings"``, ``"Cash"``, ``"Stockholders"``; a plural counts as its singular."""
    word = re.match(r"[A-Z][a-z]*", concept)
    return (word.group(0) if word else concept).removesuffix("s")


#: Lines of a length at the current period end that make a headline line's missing cell of that length a gap.
MOVED_BACK_LINES = 3
#: Factor between a moved cell and what an earlier filing reported for its period beyond which it is not a
#: restatement: genuine restated cells of lines missing from the current column differ by at most 1.69x (HAS).
MOVED_BACK_FACTOR = 2.0


def _moved_back(records: list[FundamentalFact]) -> set[int]:
    """In an original 10-Q or 10-K, a headline fact of an earlier period whose line has no cell of that length (or no
    balance) at the current period end while at least MOVED_BACK_LINES other lines do, and that either fewer than
    MOVED_BACK_LINES lines of the filing report, or differs from what an earlier filing reported for its period by
    MOVED_BACK_FACTOR or in sign: the current cell moved onto an earlier period, out of reach of every check that pairs
    it with its column (round 42: GE's quarter net income x10 dated the quarter before, AMZN's, TSLA's and GOOGL's
    revenue, AAPL's annual revenue three years back, equity x10 at the last quarter end, were served fresh). Of
    102,056 genuine headline facts of earlier periods in original filings of 45 filers one is held: HAS's
    third-quarter 2015 revenue, dated as its second quarter (612.6M; the quarter has no other revenue cell); the 17
    genuine restated cells of lines missing from their current column differ from the earlier filing by at most
    1.69x and never in sign. A current cell moved as filed is left (D-039)."""
    columns = current_columns(records)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items() if records[idx[0]].form in ("10-Q", "10-K")}

    def length(f: FundamentalFact) -> int | None:
        return None if f.period_start is None else round((f.period_end - f.period_start).days / 91)

    lines: dict[tuple[str, date | None, date], set[str]] = defaultdict(set)
    current: set[tuple[str, str, int | None]] = set()
    reported: dict[tuple[str, str, date | None, date], list[FundamentalFact]] = defaultdict(list)
    for f in records:
        lines[(f.accession, f.period_start, f.period_end)].add(f.concept)
        reported[(f.concept, f.unit, f.period_start, f.period_end)].append(f)
        if f.accession in end and f.period_end == end[f.accession]:
            current.add((f.accession, f.concept, length(f)))
    busy = Counter((acc, n) for acc, _, n in current)

    def contradicted(f: FundamentalFact) -> bool:
        earlier = [g for g in reported[(f.concept, f.unit, f.period_start, f.period_end)] if g.filed < f.filed]
        if not earlier or not f.value:
            return False
        before = max(earlier, key=lambda g: g.filed).value
        if not before:
            return False
        # compared without dividing: a subnormal figure's quotient underflows to 0 (round 43)
        big, small = max(abs(f.value), abs(before)), min(abs(f.value), abs(before))
        return (f.value > 0) != (before > 0) or big >= MOVED_BACK_FACTOR * small

    return {
        i
        for i, f in enumerate(records)
        if f.accession in end
        and f.period_end < end[f.accession]
        and _is_headline(f.concept)
        and (f.accession, f.concept, length(f)) not in current
        and busy[(f.accession, length(f))] >= MOVED_BACK_LINES
        and (len(lines[(f.accession, f.period_start, f.period_end)]) < MOVED_BACK_LINES or contradicted(f))
    }


RELABELLED_TOLERANCE = 0.01


def _relabelled_periods(records: list[FundamentalFact]) -> set[int]:
    """A 10-Q flow whose period is neither a quarter, a trailing year nor a year to date (it starts at no fiscal-year
    start of the filer), and which is not what its period gives by subtraction: a longer period of the filer ending on
    the same day, less that period's part before it (round 36: a third quarter's revenue re-labelled April to
    October was served as six months). Of 453,221 genuine 10-Q currency flows of 45 filers, 313 have such a period
    (monthly or since-acquisition figures) and none breaks the subtraction by more than 1%."""
    years = {
        f.period_start
        for f in records
        if f.period_start is not None
        and f.form.startswith("10-K")
        and 350 <= (f.period_end - f.period_start).days <= 380
    }
    starts = {y + timedelta(days=k + d) for y in years for k in (0, 364, 728) for d in range(-7, 8)}
    spans: dict[tuple[str, str, date, date], list[float]] = {}
    for f in records:
        if f.period_start is not None and _is_currency(f.unit):
            spans.setdefault((f.concept, f.unit, f.period_start, f.period_end), []).append(f.value)
    longer: dict[tuple[str, str, date], list[date]] = {}
    for concept, unit, start, end in spans:
        longer.setdefault((concept, unit, end), []).append(start)
    out: set[int] = set()
    for i, f in enumerate(records):
        if f.period_start is None or not f.form.startswith("10-Q") or not _is_currency(f.unit):
            continue
        days = (f.period_end - f.period_start).days
        if 80 <= days <= 100 or 350 <= days <= 380 or f.period_start in starts:
            continue
        for big in longer[(f.concept, f.unit, f.period_end)]:
            before = spans.get((f.concept, f.unit, big, f.period_start - timedelta(days=1)))
            if big >= f.period_start or not before:
                continue
            for whole, part in itertools.product(spans[(f.concept, f.unit, big, f.period_end)], before):
                scale = max(abs(whole), abs(part), abs(f.value), 1.0)
                if abs(whole - part - f.value) > RELABELLED_TOLERANCE * scale:
                    out.add(i)
    return out


#: Headline flows a filing prints beside a comparative of the same length a year earlier.
_PAIRED_FLOWS = frozenset(
    {
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
        "CostOfRevenue",
        "GrossProfit",
        "OperatingIncomeLoss",
        "NetIncomeLoss",
        "ProfitLoss",
    }
)  # and every NetCashProvidedByUsedIn* total (continuing and discontinued operations included)
#: Days within which two periods have the same length, and a comparative ends a year before the current column.
PAIRED_TOLERANCE_DAYS = 10


#: Per-share headline lines judged with the paired flows by _short_copies.
_SHORT_COPY_PER_SHARE = frozenset({"EarningsPerShareBasic", "EarningsPerShareDiluted"})
#: How much larger than a longer cell of its line a shorter one with no comparative may be.
SHORT_COPY_RATIO = 10**0.3


def _short_copies(records: list[FundamentalFact]) -> set[int]:
    """A headline flow or EPS of a filing that lies inside a longer cell of its line ending on the filing's current
    end, has no comparative of its length a year earlier in the filing, and is SHORT_COPY_RATIO or more times that
    longer cell, which has a comparative of its own: a figure copied beside the genuine one under a shorter period, a
    power of ten off (round 82: AMZN's quarter revenue x10 under the last 30 days, MSFT's net income x10 under the last
    day; round 83: the same copies under the first day or month of the period, were served). Of 208 genuine such
    pairs in the 10-K and 10-Q filings of 123 filers, 4 are so, at 2 filers (net income and profit of older filings,
    none in a newest filing); with a comparative of its length, a shorter cell can be far larger (a year's losses
    before a profitable quarter), so those are not judged. Investing and financing cash flows change sign within a
    year and are judged only ending on the current end (NVDA's financing cash flow of its first half of 2016 is twice
    its year's). A longer cell with no comparative is not read: F's 2011 10-K tags its fourth quarter of 2010, 190M,
    as 15 months ending 2011, beside its genuine fourth quarter of 2011."""
    tol = PAIRED_TOLERANCE_DAYS
    end = {acc: records[idx[0]].period_end for acc, idx in current_columns(records).items()}
    lines: dict[tuple[str, str, str], list[int]] = {}
    for i, f in enumerate(records):
        headline = (
            f.concept in _PAIRED_FLOWS
            or f.concept in _SHORT_COPY_PER_SHARE
            or f.concept.startswith("NetCashProvidedByUsedIn")
        )
        if f.period_start is not None and headline and f.accession in end:
            lines.setdefault((f.accession, f.concept, f.unit), []).append(i)
    out: set[int] = set()
    for (acc, concept, _), idx in lines.items():
        spans = [(i, records[i].period_start or records[i].period_end, records[i].period_end) for i in idx]

        def paired(e: date, n: int, spans: list[tuple[int, date, date]] = spans) -> bool:
            return any(abs((e2 - s2).days - n) <= tol and abs((e - e2).days - 365) <= tol for _, s2, e2 in spans)

        longer = [
            (s, (e - s).days, abs(records[i].value))
            for i, s, e in spans
            if e == end[acc] and records[i].value and paired(e, (e - s).days)
        ]
        inner = not concept.startswith("NetCashProvidedByUsedIn") or concept.startswith(
            "NetCashProvidedByUsedInOperatingActivities"
        )
        for i, s, e in spans:
            n, size = (e - s).days, abs(records[i].value)
            if not size or e > end[acc] or (e != end[acc] and not inner) or paired(e, n):
                continue
            if any(m > n + tol and (s - start).days >= -tol and size >= SHORT_COPY_RATIO * v for start, m, v in longer):
                out.add(i)
    return out


def _unpaired_lengths(records: list[FundamentalFact]) -> set[int]:
    """A headline flow of a filing's current column whose length has no comparative of that length a year earlier in
    the same filing, while a comparative's length has no current figure: one period was relabelled as another (round
    38: year-to-date cash flows served as the quarter, a quarter's revenue as the trailing year, a 10-K's year as its
    fourth quarter). Of 21,417 genuine headline concept-filings of 45 filers (5,329 10-K, 16,088 10-Q), none breaks
    the pairing on both sides; 63 footnote lines do (lease costs, goodwill movements, other comprehensive income), so
    only headline flows are judged. A current length without a comparative alone (a new quarter column) is not
    held."""
    tol = PAIRED_TOLERANCE_DAYS
    columns = current_columns(records)
    in_column = {i for idx in columns.values() for i in idx}
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items()}
    current: dict[tuple[str, str, str], list[tuple[int, int]]] = {}
    earlier: dict[tuple[str, str, str], list[int]] = {}
    for i, f in enumerate(records):
        paired = f.concept in _PAIRED_FLOWS or f.concept.startswith("NetCashProvidedByUsedIn")
        if f.period_start is None or not paired or f.accession not in end:
            continue
        key, days = (f.accession, f.concept, f.unit), (f.period_end - f.period_start).days
        if i in in_column:
            current.setdefault(key, []).append((i, days))
        elif abs((end[f.accession] - f.period_end).days - 365) <= tol:
            earlier.setdefault(key, []).append(days)
    out: set[int] = set()
    for key, lens in earlier.items():
        now = current.get(key, [])
        unmatched = [i for i, n in now if not any(abs(n - c) <= tol for c in lens)]
        if unmatched and any(not any(abs(n - c) <= tol for _, n in now) for c in lens):
            out.update(unmatched)
    return out


#: A cash-flow line follows its held statement total when it sits within 10^FOLLOWER_NEAR of the total's own step.
FOLLOWER_NEAR = 0.25


def _cash_flow_followers(records: list[FundamentalFact], held: set[int], neighbours: _Neighbours) -> set[int]:
    """The cash-flow lines of a filing period whose operating, investing or financing total is held as a decimal slip,
    when the line sits the same step from its own history: the statement was keyed in the wrong unit, and its lines
    in no relation slipped with it (round 36: HD's dividends paid and capital expenditure x10 were served beside
    their held totals)."""
    steps: dict[tuple[str, date | None, date], float] = {}
    for i in held:
        f = records[i]
        if f.concept.startswith("NetCashProvidedByUsedIn"):
            d = neighbours.distance(i, frozenset({f.accession}))
            if d is not None and min(abs(d - 1), abs(d - 2)) <= FOLLOWER_NEAR:
                steps[(f.accession, f.period_start, f.period_end)] = round(d)
    out: set[int] = set()
    for i, f in enumerate(records):
        step = steps.get((f.accession, f.period_start, f.period_end))
        if step is None or i in held or not _CASH_FLOW_LINE.match(f.concept) or _CASH_FLOW_TOTAL.match(f.concept):
            continue
        d = neighbours.distance(i, frozenset({f.accession}))
        if d is not None and abs(d - step) <= FOLLOWER_NEAR:
            out.add(i)
    return out


def _copied_columns(records: list[FundamentalFact]) -> set[int]:
    """A filing's current column, or one part of it (its balances, its quarter's flows, its longer flows), when most
    of its lines equal the comparative the filing prints beside them (the prior period keyed into the current one,
    round 35) or the previous original filing's current figures (a statement carried forward, round 37). Genuine
    figures move between periods; few lines repeat exactly. An original filing whose column ends less than
    MIN_PERIOD_GAP_DAYS after the previous one's is held whole unless it re-files the same figures (_dated_back).
    The figures a copied part repeats are held with it, as neither can be told for the genuine one (round 69: AAPL's
    prior-year balance column overwritten with its current one held the genuine FY2026 balances and served the
    copies as FY2025's)."""
    pos = {id(f): i for i, f in enumerate(records)}
    lines: dict[_LineKey, list[FundamentalFact]] = {}
    for f in records:
        lines.setdefault((f.accession, f.concept, f.unit, _duration(f)), []).append(f)
    columns = current_columns(records)
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items()}
    previous = _previous_originals(records, columns)
    last_quarter = _previous_originals(records, columns, forms=("10-Q",))
    out: set[int] = set()

    def carried_fact(i: int, before: str) -> FundamentalFact | None:
        f = records[i]
        found = [g for g in lines.get((before, f.concept, f.unit, _duration(f)), ()) if g.period_end == end[before]]
        return found[0] if found and found[0].value else None

    def carried(i: int, before: str) -> float | None:
        g = carried_fact(i, before)
        return None if g is None else g.value

    for acc, idx in columns.items():
        before = previous.get(acc)
        if before is not None and (end[acc] - end[before]).days < MIN_PERIOD_GAP_DAYS:
            if _dated_back(records, idx, before, carried):
                out |= {i for i, f in enumerate(records) if f.accession == acc}
            continue
        parts: dict[str, list[int]] = {}
        for i in idx:
            d = _duration(records[i])
            parts.setdefault("balance" if d is None else "quarter" if d == 1 else "longer", []).append(i)
        for part in [idx, *parts.values()]:
            judged = same = 0
            for i in part:
                own = _own_comparative(records[i], lines)
                if own is not None:
                    judged += 1
                    same += own[1] == records[i].value
            if judged >= COPIED_MIN_LINES and same >= COPIED_SHARE * judged:
                out |= _with_repeated(records, part, pos, lambda i: _own_comparative_fact(records[i], lines))
                continue
            # quarter flows against the last 10-Q's (a first quarter's previous original is the 10-K), the other
            # parts against the previous original filing's current figures
            quarter = part is parts.get("quarter")
            source = last_quarter.get(acc) if quarter else before
            if source is None or part is idx:
                continue
            prior = [(i, v) for i in part if (v := carried(i, source)) is not None]
            share = QUARTER_CARRIED_SHARE if quarter else CARRIED_SHARE
            if len(prior) >= COPIED_MIN_LINES and sum(records[i].value == v for i, v in prior) >= share * len(prior):
                out |= _with_repeated(records, part, pos, functools.partial(carried_fact, before=source))
    return out


_Column = dict[tuple[str, str], list[int]]


def _period_copies(records: list[FundamentalFact]) -> set[int]:
    """Columns carrying another period's figures (PERIOD_COPY_SHARE): a filing's two columns of one kind mostly
    equal, whose equal cells are all held (either may be the copy), and a comparative column mostly equal to what
    earlier filings gave for another period and less to what they gave for its own, which is held whole. A filing's
    current column is left to _copied_columns."""
    columns: dict[tuple[str, int | None, date], _Column] = {}
    for i, f in enumerate(records):
        column = columns.setdefault((f.accession, _duration(f), f.period_end), {})
        column.setdefault((f.concept, f.unit), []).append(i)
    by_filing: dict[str, list[tuple[int | None, date]]] = defaultdict(list)
    for acc, kind, end in columns:
        by_filing[acc].append((kind, end))
    return _paired_columns(records, columns, by_filing) | _other_periods(records, columns, by_filing)


def _money(records: list[FundamentalFact], column: _Column) -> dict[tuple[str, str], float]:
    """A column's nonzero currency lines (zeros repeat between genuine periods and judge nothing)."""
    return {
        k: records[ix[0]].value
        for k, ix in column.items()
        if _CURRENCY.match(k[1]) and len(ix) == 1 and records[ix[0]].value
    }


def _paired_columns(
    records: list[FundamentalFact],
    columns: dict[tuple[str, int | None, date], _Column],
    by_filing: dict[str, list[tuple[int | None, date]]],
) -> set[int]:
    """Two columns of one filing and kind whose currency lines are mostly equal: every equal cell of both."""
    out: set[int] = set()
    for acc, keys in by_filing.items():
        for (kind, a), (other, b) in itertools.combinations(keys, 2):
            if kind != other or abs((a - b).days) < SAME_PERIOD_DAYS:
                continue
            left, right = columns[(acc, kind, a)], columns[(acc, kind, b)]
            ma, mb = _money(records, left), _money(records, right)
            shared = ma.keys() & mb.keys()
            same = sum(ma[k] == mb[k] for k in shared)
            if len(shared) < COPIED_MIN_LINES or same < PERIOD_COPY_SHARE * len(shared):
                continue
            for k in left.keys() & right.keys():
                if len(left[k]) == len(right[k]) == 1 and records[left[k][0]].value == records[right[k][0]].value:
                    out |= {left[k][0], right[k][0]}
    return out


def _other_periods(
    records: list[FundamentalFact],
    columns: dict[tuple[str, int | None, date], _Column],
    by_filing: dict[str, list[tuple[int | None, date]]],
) -> set[int]:
    """A comparative column whose currency lines mostly equal, within PERIOD_COPY_ROUNDING, what earlier filings
    (filed before its day) gave for one other period, and fewer of them what they gave for its own: the whole
    column."""
    main = {acc: records[idx[0]].period_end for acc, idx in current_columns(records).items()}
    filed = {f.accession: f.filed for f in records}
    seen: defaultdict[tuple[str, str, int | None], list[tuple[float, date]]] = defaultdict(list)
    out: set[int] = set()
    order = sorted(by_filing, key=lambda acc: (filed[acc], acc))
    for _, group in itertools.groupby(order, key=lambda acc: filed[acc]):
        accessions = list(group)
        for acc in accessions:
            for kind, end in by_filing[acc]:
                column = columns[(acc, kind, end)]
                if end != main.get(acc) and _carried_from(records, column, kind, end, seen):
                    out |= {i for ix in column.values() for i in ix}
        for acc in accessions:  # filings of one day are not each other's history
            for kind, end in by_filing[acc]:
                for (concept, unit), ix in columns[(acc, kind, end)].items():
                    seen[(concept, unit, kind)].extend((records[i].value, end) for i in ix if records[i].value)
    return out


def _carried_from(
    records: list[FundamentalFact],
    column: _Column,
    kind: int | None,
    end: date,
    seen: defaultdict[tuple[str, str, int | None], list[tuple[float, date]]],
) -> bool:
    judged = {k: v for k, v in _money(records, column).items() if (k[0], k[1], kind) in seen}
    if len(judged) < COPIED_MIN_LINES:
        return False
    own = 0
    others: Counter[date] = Counter()
    for (concept, unit), v in judged.items():
        ends = {e for w, e in seen[(concept, unit, kind)] if abs(w - v) <= PERIOD_COPY_ROUNDING * max(abs(w), abs(v))}
        own += any(abs((e - end).days) < SAME_PERIOD_DAYS for e in ends)
        others.update({e for e in ends if abs((e - end).days) >= SAME_PERIOD_DAYS})
    if not others:
        return False
    count = others.most_common(1)[0][1]
    return count >= PERIOD_COPY_SHARE * len(judged) and count > own


def _with_repeated(
    records: list[FundamentalFact],
    part: list[int],
    pos: dict[int, int],
    source: Callable[[int], FundamentalFact | None],
) -> set[int]:
    """A copied part's facts and the facts they repeat (``source`` of each, where equal to it)."""
    out = set(part)
    for i in part:
        g = source(i)
        if g is not None and g.value == records[i].value:
            out.add(pos[id(g)])
    return out


def _split_filings(records: list[FundamentalFact]) -> set[int]:
    """Filings of one form (an amendment counts as its form) filed the same day for the same current period, unless
    one re-files the other (at least REFILED_SHARE of its current lines equal the other's). Lines moved to an
    accession of their own escaped their filing's relations (round 39: AAPL's revenue x10, net income flipped and
    assets /10 each served from a one-fact accession); every such filing is held whole. Of 3,059 genuine filings of 45
    filers, one pair shares a day, form and period: CVX's 10-Q and its 10-Q/A of 2022-05-04, equal on all 141 lines."""
    columns = current_columns(records)
    lines: dict[str, dict[tuple[str, str, date | None], float]] = {}
    groups: dict[tuple[str, date, date], list[str]] = {}
    for acc, idx in columns.items():
        head = records[idx[0]]
        lines[acc] = {(records[i].concept, records[i].unit, records[i].period_start): records[i].value for i in idx}
        groups.setdefault((head.form.removesuffix("/A"), head.filed, head.period_end), []).append(acc)

    def refiles(acc: str, other: str) -> bool:
        own, theirs = lines[acc], lines[other]
        return sum(theirs.get(k) == v for k, v in own.items()) >= REFILED_SHARE * len(own)

    split = {
        a for accs in groups.values() if len(accs) > 1 for a in accs if not any(refiles(a, o) for o in accs if o != a)
    }
    return {i for i, f in enumerate(records) if f.accession in split}


def _previous_originals(
    records: list[FundamentalFact],
    columns: dict[str, list[int]],
    forms: tuple[str, ...] = ("10-Q", "10-K"),
    skip: AbstractSet[str] = frozenset(),
) -> dict[str, str]:
    """Each original 10-Q or 10-K filing with a current column: the original of ``forms`` filed on the latest earlier
    day (of several that day, the one whose column ends last). Filings of one day are not ordered against each
    other."""
    filed: dict[str, date] = {}
    form: dict[str, str] = {}
    for f in records:
        filed[f.accession] = max(filed.get(f.accession, f.filed), f.filed)
        form[f.accession] = f.form
    end = {acc: records[idx[0]].period_end for acc, idx in columns.items()}
    by_day: dict[date, list[str]] = {}
    for acc in columns:
        if form[acc] in ("10-Q", "10-K"):
            by_day.setdefault(filed[acc], []).append(acc)
    out: dict[str, str] = {}
    last: str | None = None
    for day in sorted(by_day):
        if last is not None:
            out.update(dict.fromkeys(by_day[day], last))
        if candidates := [a for a in by_day[day] if form[a] in forms and a not in skip]:
            last = max(candidates, key=lambda a: (end[a], a))
    return out


def _dated_back(
    records: list[FundamentalFact], idx: list[int], before: str, carried: Callable[[int, str], float | None]
) -> bool:
    """A column ending too soon after the previous original filing's (or before it) that does not re-file it."""
    prior = [(i, v) for i in idx if (v := carried(i, before)) is not None]
    same = sum(records[i].value == v for i, v in prior)
    return not prior or same < REFILED_SHARE * len(prior)


def _statement_family(f: FundamentalFact) -> str:
    """The statement a flow fact belongs to, by name: the cash-flow statement or the income statement and its notes."""
    if _CASH_FLOW_LINE.match(f.concept) or _CASH_FLOW_ADJUSTMENT.match(f.concept):
        return "cash_flow"
    return "income"


def _column_groups(records: list[FundamentalFact]) -> list[list[int]]:
    """Each filing's columns (one period end; balances and flows apart, as their statements are keyed apart) and,
    within its flows, each period's (start and end) cash-flow and income statements, by name."""
    groups: dict[tuple[object, ...], list[int]] = {}
    for i, f in enumerate(records):
        groups.setdefault((f.accession, f.period_end, f.period_start is None), []).append(i)
        if f.period_start is not None:
            groups.setdefault((f.accession, f.period_start, f.period_end, _statement_family(f)), []).append(i)
    return list(groups.values())


def _statement_shifts(records: list[FundamentalFact], neighbours: _Neighbours, held: set[int]) -> set[int]:
    """A filing's face statement for one period (the facts its statement identities relate: a balance sheet, an
    income statement, a cash-flow statement) keyed a power of 10 or 100 off, or with its signs reversed, as a whole:
    at least STATEMENT_SHIFT_MIN of its facts have history and STATEMENT_SHIFT_SHARE of them sit the same decimal step
    from it (within NEAR_POWER), or, for a balance sheet, oppose it in sign (a genuine loss reverses a whole income
    statement: C and BRK in 2009). The statement still closes every identity and its footnotes keep the column's
    median where it was (WFC's 2017 first-quarter balance sheet at a tenth, JPM's 2012 cash flows x10), so only its
    own history shows it. Each of those facts must also sit the step (or the sign) off the comparative its own filing
    prints beside it: a fast grower's genuine statement can sit a power of 10 above its history (NVDA's 2026 income
    statement) but not above the prior-year column next to it. Its moved siblings in the filing's period join it.

    A slip repeated over consecutive filings (each quarter's statement keyed the same wrong way) puts the later slipped
    periods into each one's history on both sides, so the faces are also taken in filing order against their earlier
    history alone, leaving out the facts already held and the faces this pass holds: the first slipped statement
    stands against genuine history, and each later one against the genuine periods before the run. This pass also
    takes each filing's whole balance-sheet column for a period end, for filers whose faces are too small. A decimal
    step counts only facts that keep their comparative's sign: a genuine collapse into a loss also sits a power of 10
    below a profitable history (see _face_shift)."""
    faces = _statement_faces(records)
    if not faces:
        return set()
    closed = _closed_relations(records)
    flipped = _reversed(neighbours, records)
    lines: dict[_LineKey, list[FundamentalFact]] = {}
    for f in records:
        lines.setdefault((f.accession, f.concept, f.unit, _duration(f)), []).append(f)
    out: set[int] = set()
    for key, face in faces.items():
        moved = _face_shift(records, face, neighbours.level_step, lines, flipped if key[-1] == "balance" else None)
        if moved is not None:
            out |= _with_siblings(records, closed, {k for k in face if moved(k) is not False}, moved, by_name=False)
    filed_on: dict[str, date] = {}
    for f in records:
        filed_on[f.accession] = max(filed_on.get(f.accession, f.filed), f.filed)
    removed = {_removed_key(records[i]) for i in held | out}  # grows in place as faces are held

    def earlier(k: int) -> float | None:
        return _earlier_step(neighbours, k, removed)

    # a filer that tags few identity facts (HAS: liabilities, equity and their total) has faces too small to judge;
    # its balance-sheet column for each period end (every currency balance of the filing there) is judged the same way
    columns: dict[tuple[str, date | None, date, str], set[int]] = {}
    for i, f in enumerate(records):
        if f.period_start is None and _CURRENCY.match(f.unit) and f.taxonomy != "dei":
            columns.setdefault((f.accession, None, f.period_end, "balance column"), set()).add(i)
    later = {**faces, **columns}
    for key in sorted(later, key=lambda k: (filed_on[k[0]], k[0], k[2], k[3])):
        face = later[key]
        if face <= out:
            continue
        moved = _face_shift(records, face, earlier, lines, None)
        if moved is None:
            continue
        hit = _with_siblings(records, closed, {k for k in face if moved(k) is not False}, moved, by_name=False)
        out |= hit
        removed |= {_removed_key(records[i]) for i in hit}
    return out


def _face_shift(
    records: list[FundamentalFact],
    face: set[int],
    step_of: Callable[[int], float | None],
    lines: dict[_LineKey, list[FundamentalFact]],
    flipped: Callable[[int], bool | None] | None,
) -> Callable[[int], bool | None] | None:
    """How a face statement moved as a whole against its history as ``step_of`` measures it (see _statement_shifts):
    the test of which of its facts moved, or None. Sign reversals are weighed only when ``flipped`` is given. A fact
    counts as stepped only if it keeps the sign of its own comparative: a decimal slip never changes a sign, while a
    genuine collapse into a loss sits a power of 10 below a profitable history and its comparative with the opposite
    sign (MRK's nine months to September 2026, PFE's second quarter of 2026)."""
    steps: dict[int, tuple[float, float, float]] = {}  # fact: (step from history, from own comparative, its value)
    for k in face:
        d = step_of(k)
        own = _own_comparative(records[k], lines)
        size = records[k].value
        if d is not None and own is not None and size:
            steps[k] = (d, math.log10(abs(size)) - own[0], own[1])
    if len(steps) < STATEMENT_SHIFT_MIN:
        return None
    centre = statistics.median(d for d, _, _ in steps.values())
    step = round(centre)
    own_centre = statistics.median(o for _, o, _ in steps.values())
    if (
        abs(step) in COLUMN_DECIMAL_STEPS
        and abs(centre - step) <= COLUMN_DECIMAL_NEAR
        and abs(own_centre - step) <= COLUMN_DECIMAL_NEAR
        and sum(
            abs(d - step) <= NEAR_POWER and abs(o - step) <= NEAR_POWER and records[k].value * v > 0
            for k, (d, o, v) in steps.items()
        )
        >= STATEMENT_STEP_SHARE * len(steps)
    ):

        def stepped(i: int) -> bool | None:
            d = step_of(i)
            return None if d is None else abs(d - step) <= NEAR_POWER

        return stepped
    # a genuine loss reverses a whole income statement; a balance sheet never reverses
    if flipped is not None and (
        sum(bool(flipped(k)) and records[k].value * v < 0 for k, (_, _, v) in steps.items())
        >= STATEMENT_SHIFT_SHARE * len(steps)
    ):
        return flipped
    return None


_RemovedKey = tuple[str, str, str, int | None, date]  # accession, concept, unit, duration, period end


def _removed_key(f: FundamentalFact) -> _RemovedKey:
    return (f.accession, f.concept, f.unit, _duration(f), f.period_end)


def _earlier_step(neighbours: _Neighbours, i: int, removed: set[_RemovedKey]) -> float | None:
    """Signed orders of magnitude to a fact from the same period as other filings report it, else from the nearest
    NEIGHBOURS earlier periods of its series in other filings, leaving out the removed facts; None without either."""
    f = neighbours.records[i]
    value = neighbours.logs[i]
    if value is None:
        return None
    dur = _duration(f)
    periods = neighbours.series.get((f.concept, f.unit, dur), {})

    def kept(e: date) -> list[float]:
        return [
            v for acc, v in periods.get(e, []) if acc != f.accession and (acc, f.concept, f.unit, dur, e) not in removed
        ]

    same = kept(f.period_end)
    if same:
        return value - statistics.median(same)
    levels: list[float] = []
    for e in sorted((e for e in periods if e < f.period_end), reverse=True):
        if (f.period_end - e).days > NEIGHBOUR_WINDOW_DAYS:
            break
        if values := kept(e):
            levels.append(statistics.median(values))
        if len(levels) == NEIGHBOURS:
            break
    return value - statistics.median(levels) if levels else None


def _statement_faces(records: list[FundamentalFact]) -> dict[tuple[str, date | None, date, str], set[int]]:
    """Each filing period's face statements: the facts its statement identities relate, by (accession, start, end,
    statement). A cash-flow statement's identity relates only its totals, so its period's cash-flow lines by name
    join its face."""
    _, _, statements, _ = _instances(records)
    faces: dict[tuple[str, date | None, date, str], set[int]] = {}
    for inst in statements:
        for k, _ in inst:
            f = records[k]
            family = "balance" if f.period_start is None else _statement_family(f)
            faces.setdefault((f.accession, f.period_start, f.period_end, family), set()).add(k)
    flows = [
        (i, (f.accession, f.period_start, f.period_end, "cash_flow"))
        for i, f in enumerate(records)
        if f.period_start is not None and _CURRENCY.match(f.unit) and _statement_family(f) == "cash_flow"
    ]
    # a period that reports a cash-flow total has a cash-flow statement even where its identity does not form (WFC
    # tags no change in cash that the identity takes)
    for i, key in flows:
        if _CASH_FLOW_TOTAL.match(records[i].concept):
            faces.setdefault(key, set())
    for i, key in flows:
        if key in faces:
            faces[key].add(i)
    return faces


_LineKey = tuple[str, str, str, int | None]  # accession, concept, unit, duration


def _own_comparative(f: FundamentalFact, lines: dict[_LineKey, list[FundamentalFact]]) -> tuple[float, float] | None:
    """(log size, value) of the comparative f's own filing prints beside it: the same line, unit and duration for the
    nearest other period end within PREVIOUS_WINDOW_DAYS; None when the filing prints none."""
    g = _own_comparative_fact(f, lines)
    return None if g is None else (math.log10(abs(g.value)), g.value)


def _own_comparative_fact(f: FundamentalFact, lines: dict[_LineKey, list[FundamentalFact]]) -> FundamentalFact | None:
    """The comparative fact _own_comparative reads."""
    best: tuple[int, FundamentalFact] | None = None
    for g in lines.get((f.accession, f.concept, f.unit, _duration(f)), ()):
        gap = abs((g.period_end - f.period_end).days)
        if g.period_end != f.period_end and gap <= PREVIOUS_WINDOW_DAYS and g.value and (best is None or gap < best[0]):
            best = (gap, g)
    return None if best is None else best[1]


def current_columns(records: list[FundamentalFact]) -> dict[str, list[int]]:
    """Each filing's current-period column: its currency facts outside the cover page (dei) for its latest period
    end reported with at least half as many facts as its busiest one (a 10-K's prior-year end can carry more facts
    than its current one). A cover-page public float or a single later-dated footnote fact does not move it, and a
    filing with no such facts (a cover-only amendment) has none."""
    ends: dict[str, Counter[date]] = {}
    money = [i for i, f in enumerate(records) if _CURRENCY.match(f.unit) and f.taxonomy != "dei"]
    for i in money:
        ends.setdefault(records[i].accession, Counter())[records[i].period_end] += 1
    main = {acc: max(e for e, n in c.items() if 2 * n >= max(c.values())) for acc, c in ends.items()}
    columns: dict[str, list[int]] = {}
    for i in money:
        if records[i].period_end == main[records[i].accession]:
            columns.setdefault(records[i].accession, []).append(i)
    return columns


_SeriesKey = tuple[str, str, int | None]
_PeriodKey = tuple[str, str, int | None, date]


class _Neighbours:
    """Orders of magnitude between a fact and the nearest NEIGHBOURS periods of its series (same concept, unit and
    duration), leaving out the values reported by the given filings."""

    def __init__(
        self, records: list[FundamentalFact], logs: list[float | None], by_period: dict[_PeriodKey, list[int]]
    ) -> None:
        self.records = records
        self.logs = logs
        self.series: dict[_SeriesKey, dict[date, list[tuple[str, float]]]] = {}
        for (concept, unit, dur, end), idx in by_period.items():
            self.series.setdefault((concept, unit, dur), {})[end] = [
                (records[i].accession, v) for i in idx if (v := logs[i]) is not None
            ]
        self.signed: dict[_SeriesKey, dict[date, dict[str, float]]] = {}
        for (concept, unit, dur, end), idx in by_period.items():
            self.signed.setdefault((concept, unit, dur), {})[end] = {
                records[i].accession: records[i].value for i in idx
            }
        self._nearest: dict[tuple[_SeriesKey, date], list[date]] = {}

    def distance(self, i: int, exclude: frozenset[str]) -> float | None:
        levels = self._levels(i, exclude)
        value = self.logs[i]
        if len(levels) < 2 or value is None:
            return None
        return abs(value - statistics.median(levels))

    def _levels(self, i: int, exclude: frozenset[str]) -> list[float]:
        """The nearest NEIGHBOURS periods' levels (median log value per period), leaving out the given filings."""
        f = self.records[i]
        key = (f.concept, f.unit, _duration(f))
        periods = self.series.get(key, {})
        nearest = self._nearest.get((key, f.period_end))
        if nearest is None:
            window = [e for e in periods if e != f.period_end and abs((e - f.period_end).days) <= NEIGHBOUR_WINDOW_DAYS]
            nearest = sorted(window, key=lambda e: abs((e - f.period_end).days))
            self._nearest[(key, f.period_end)] = nearest
        levels: list[float] = []
        for e in nearest:
            values = [v for acc, v in periods[e] if acc not in exclude]
            if values:
                levels.append(statistics.median(values))
            if len(levels) == NEIGHBOURS:
                break
        return levels

    def sign_against_history(self, i: int, exclude: frozenset[str]) -> bool:
        """Whether a fact's sign is the opposite of most of its (at least two) nearest neighbouring periods, as other
        filings report them."""
        f = self.records[i]
        periods = self.series.get((f.concept, f.unit, _duration(f)), {})
        nearest = self._nearest.get(((f.concept, f.unit, _duration(f)), f.period_end))
        if nearest is None:
            self.distance(i, exclude)
            nearest = self._nearest.get(((f.concept, f.unit, _duration(f)), f.period_end), [])
        signs: list[float] = []
        for e in nearest:
            values = [
                self.signed[(f.concept, f.unit, _duration(f))][e][acc] for acc, _ in periods[e] if acc not in exclude
            ]
            if values:
                signs.append(math.copysign(1.0, statistics.median(values)))
            if len(signs) == NEIGHBOURS:
                break
        opposite = sum(sg != math.copysign(1.0, f.value) for sg in signs)
        return len(signs) >= 2 and 2 * opposite > len(signs)

    def level_step(self, i: int) -> float | None:
        """Signed orders of magnitude to the fact from the same period as other filings report it, else from its
        neighbouring periods in other filings, else (a line no other filing reports) from the other periods its own
        filing reports beside it."""
        f = self.records[i]
        value = self.logs[i]
        if value is None:
            return None
        periods = self.series.get((f.concept, f.unit, _duration(f)), {})
        same = [v for acc, v in periods.get(f.period_end, []) if acc != f.accession]
        if same:
            return value - statistics.median(same)
        levels = self._levels(i, frozenset({f.accession}))
        if levels:
            return value - statistics.median(levels)
        own = [
            statistics.median(values)
            for e, reported in periods.items()
            if e != f.period_end
            and abs((e - f.period_end).days) <= PREVIOUS_WINDOW_DAYS
            and (values := [v for acc, v in reported if acc == f.accession])
        ]
        return value - statistics.median(own) if own else None

    def own_distance(self, i: int) -> float | None:
        """Orders of magnitude between a fact and the other periods its own filing reports for the same line (the
        comparatives beside it): the fallback evidence for a line that no other filing reports."""
        f = self.records[i]
        value = self.logs[i]
        periods = self.series.get((f.concept, f.unit, _duration(f)), {})
        levels = [
            statistics.median(own)
            for e, reported in periods.items()
            if e != f.period_end and (own := [v for acc, v in reported if acc == f.accession])
        ]
        if len(levels) < MIN_COMPARATIVES or max(levels) - min(levels) > COMPARATIVE_SPREAD or value is None:
            return None  # too few, or disagreeing, comparatives say nothing about this cell's scale
        return abs(value - statistics.median(levels))

    def previous_step(self, i: int) -> float | None:
        """Orders of magnitude between a fact and the previous period end of its series, as other filings report it."""
        f = self.records[i]
        value = self.logs[i]
        periods = self.series.get((f.concept, f.unit, _duration(f)), {})
        earlier = sorted((e for e in periods if e < f.period_end), reverse=True)
        for e in earlier:
            values = [v for acc, v in periods[e] if acc != f.accession]
            if values and value is not None:
                return abs(value - statistics.median(values))
        return None

    def mean_distance(self, part: Sequence[int], exclude: frozenset[str]) -> float | None:
        found = [d for i in part if (d := self.distance(i, exclude)) is not None]
        return statistics.mean(found) if len(found) == len(part) else None


def _recent_accessions(records: list[FundamentalFact]) -> set[str]:
    """The FLAG_FILINGS most recently filed accessions: the filings reports actually use."""
    filed_on: dict[str, date] = {}
    for f in records:
        filed_on[f.accession] = max(filed_on.get(f.accession, f.filed), f.filed)
    return set(sorted(filed_on, key=filed_on.__getitem__)[-FLAG_FILINGS:])


def _column_shifts(records: list[FundamentalFact], logs: list[float | None], neighbours: _Neighbours) -> set[int]:
    """A filing's column for one date (its currency facts) that sits a power of 1000 (or, more tightly, of 10 or 100)
    from the neighbouring periods of its series: the scale was set for the whole statement (see COLUMN_SHIFT_MIN).
    Neighbours are medians of several periods, so one mis-scaled earlier column does not make the next, genuine one
    look shifted."""
    columns: dict[tuple[str, date, bool], list[int]] = {}
    for i, f in enumerate(records):
        if logs[i] is not None and _CURRENCY.match(f.unit) and f.taxonomy != "dei":
            # balances and flows apart: the balance sheet and the other statements are keyed separately
            columns.setdefault((f.accession, f.period_end, f.period_start is None), []).append(i)
    out: set[int] = set()
    for idx in columns.values():
        steps = [d for i in idx if (d := neighbours.level_step(i)) is not None]
        if len(steps) < COLUMN_SHIFT_MIN:
            continue
        centre = statistics.median(steps)
        if round(centre / 3) and abs(centre - 3 * round(centre / 3)) <= NEAR_POWER:
            target, within = 3 * round(centre / 3), 1.0
        elif abs(round(centre)) in COLUMN_DECIMAL_STEPS and abs(centre - round(centre)) <= COLUMN_DECIMAL_NEAR:
            target, within = round(centre), NEAR_POWER  # a column keyed a power of 10 or 100 off
        else:
            continue
        if sum(abs(d - target) <= within for d in steps) >= COLUMN_SHIFT_SHARE * len(steps):
            out.update(idx)
    return out


def _comparative_errors(records: list[FundamentalFact], logs: list[float | None]) -> set[int]:
    """A filing's newest period of a concept against the comparatives the same filing reports (the prior years beside
    it in the same table, same unit and duration). When those comparatives agree with each other (within
    10^COMPARATIVE_SPREAD) and the newest cell is about a power of 1000 away from them, the cell is held: the filing
    itself shows the scale it uses for that line. This needs no other filing, so it covers lines first reported in a
    new table, whose history is only their own comparatives."""
    series: dict[tuple[str, str, str, int | None], dict[date, list[float]]] = {}
    members: dict[tuple[str, str, str, int | None, date], list[int]] = {}
    for i, f in enumerate(records):
        if (v := logs[i]) is not None:
            key = (f.accession, f.concept, f.unit, _duration(f))
            series.setdefault(key, {}).setdefault(f.period_end, []).append(v)
            members.setdefault((*key, f.period_end), []).append(i)
    held: set[int] = set()
    for key, periods in series.items():
        if len(periods) < 1 + MIN_COMPARATIVES:
            continue
        newest = max(periods)
        levels = [statistics.median(v) for e, v in periods.items() if e != newest]
        if max(levels) - min(levels) > COMPARATIVE_SPREAD:
            continue  # the line itself swings between years: no scale to read off its comparatives
        reference = statistics.median(levels)
        for i in members[(*key, newest)]:
            off = (logs[i] or 0.0) - reference
            if abs(off) > FLAG_DISTANCE and _scale_like(off, NEAR_POWER):
                held.add(i)
    return held


def _assets_multiple(concept: str) -> float:
    if _TAX_AMOUNT.search(concept) and not _NOT_A_TAX_AMOUNT.search(concept):
        return TAX_ASSETS_MULTIPLE
    if _CHANGE.search(concept):
        return CHANGE_ASSETS_MULTIPLE
    if _FLOW.search(concept):
        return FLOW_ASSETS_MULTIPLE
    if _TURNOVER.search(concept):
        return TURNOVER_ASSETS_MULTIPLE
    return MAX_ASSETS_MULTIPLE


def _beyond_assets(records: list[FundamentalFact], logs: list[float | None], held: set[int]) -> set[int]:
    """Currency facts too large for the company: more than MAX_ASSETS_MULTIPLE times its total assets (same currency),
    TAX_ASSETS_MULTIPLE times for a tax amount, CHANGE_ASSETS_MULTIPLE for changes and OCI, FLOW_ASSETS_MULTIPLE for
    cash-flow lines and TURNOVER_ASSETS_MULTIPLE for revenue and cost lines. Total assets is the median of the
    NEIGHBOURS nearest period ends, each as reported by other filings where there are any, leaving out facts already
    held: one mis-scaled filing cannot shrink the yardstick and hold the newest genuine figures."""
    assets: dict[tuple[str, date], list[tuple[str, float]]] = {}
    for i, f in enumerate(records):
        if f.concept == "Assets" and f.period_start is None and i not in held and (v := logs[i]) is not None:
            assets.setdefault((f.unit, f.period_end), []).append((f.accession, v))
    ends: dict[str, list[date]] = {}
    for unit, end in assets:
        ends.setdefault(unit, []).append(end)
    floor = math.log10(MIN_ASSETS_FOR_BOUND)
    out: set[int] = set()
    for i, f in enumerate(records):
        value = logs[i]
        if value is None or f.unit not in ends or f.taxonomy == "dei" or _NOT_BOUNDED_BY_ASSETS.search(f.concept):
            continue
        if f.period_start is None and _CUMULATIVE_EQUITY.search(f.concept):
            continue
        nearest = sorted(ends[f.unit], key=lambda e: abs((e - f.period_end).days))[:NEIGHBOURS]
        levels = []
        for e in nearest:
            reported = assets[(f.unit, e)]
            others = [v for acc, v in reported if acc != f.accession] or [v for _, v in reported]
            levels.append(statistics.median(others))
        reference = statistics.median(levels)
        if reference < floor:
            continue
        multiple = _assets_multiple(f.concept)
        if value - reference > math.log10(multiple):
            out.add(i)
    return out


_Instance = tuple[tuple[int, float], ...]


def _identity_errors(records: list[FundamentalFact], held: set[int], neighbours: _Neighbours) -> set[int]:
    """Exact relations within one filing (IDENTITIES, statutory tax = rate x pre-tax income, CHANGES), solved together:
    relations that share facts form one system. A broken system is repaired by rescaling a group of its facts by a
    power of 1000 so that every relation holds again (each repaired relation needing every term). Scaling a group up is
    the same as scaling the rest down, so the two sides are weighed against their own earlier periods (_blame); when
    that does not decide, the whole system is held. A relation that holds as reported around a held fact is held with
    it when its other facts are off their own history too (the table was mis-scaled together); when they sit on their
    history, the relation holding is evidence that the held fact is right, not a reason to hold more."""
    tables, learned, statements, conventions = _instances(records)
    footnotes = tables + learned
    instances = footnotes + statements
    broken = [inst for inst in instances if not _balances(_contributions(records, inst))]
    consistent = [inst for inst in instances if inst not in broken]
    out: set[int] = set()
    # Statement identities (SIGNED_IDENTITIES) and footnote tables are solved as separate systems: joined through a
    # shared total (income tax), the tax table would exceed MAX_IDENTITY_TERMS and lose its whole-table repairs.
    explained: set[_Instance] = set()
    # A convention variant that closes exactly as reported shows its facts are consistent: it joins the statement
    # systems as a closed relation, so no rescale of its facts is taken for a repair.
    vetoes = [inst for inst in conventions if _exact(_contributions(records, inst))]
    for system in [*_systems(footnotes), *_systems(statements + vetoes)]:
        if any(inst in broken for inst in system):
            held_here, fixed = _repair(records, system, [inst for inst in system if inst in broken], neighbours)
            out |= held_here
            explained |= fixed
    # A whole statement a power of 10 or 100 off (or flipped) inside a genuine column: a broken relation that one of its
    # terms' statement, rescaled together, closes exactly. Tried before smaller groups, which would split it (a pair of
    # balances can close the cash change of a slipped cash-flow statement across two years).
    # every relation that is not exact (within 0.1%): a small NCI share keeps MMM's profit = net income + NCI share
    # within 1% when net income and profit slipped x10 together, and the repair must close it exactly all the same
    inexact = [i for i in tables + statements if i in broken or not _exact(_contributions(records, i))]
    out |= _statement_errors(records, inexact, explained, neighbours, set(broken))
    # Several facts a power of 10 or 100 off together (a statement partly keyed in the wrong unit): statements and
    # footnote tables joined, as a total another table confirms (assets = liabilities and equity) may have slipped with
    # it; signs learned from the filing are left out. A single slipped fact is _decimal_repair's.
    for system in _systems(tables + statements + vetoes):
        if any(inst in broken and inst not in explained for inst in system):
            held_here, fixed = _repair(
                records,
                system,
                [inst for inst in system if inst in broken],
                neighbours,
                factors=DECIMAL_RESCALES,
                min_size=2,
            )
            out |= held_here
            explained |= fixed
    for system in _systems(instances + conventions):  # conventions only veto: never broken, never repaired
        unexplained = [inst for inst in system if inst in broken and inst not in explained]
        if unexplained:
            system_broken = [inst for inst in system if inst in broken]
            decimal, unexplained = _decimal_repair(
                records, system, system_broken, unexplained, learned=set(learned), neighbours=neighbours
            )
            out |= decimal
        if unexplained:
            out |= _sign_repair(
                records, system, system_broken, unexplained, learned=set(learned), neighbours=neighbours
            )
    out |= _trailing_sign_errors(records, instances + conventions, neighbours)
    known = held | out
    for _ in range(len(IDENTITIES)):  # spread through nested identities (total -> current -> current federal)
        spread: set[int] = set()
        for inst in consistent:
            terms = {k for k, _ in inst}
            rest = terms - known
            if (
                rest
                and terms & known
                and any(records[k].concept not in _SWINGING for k in terms & known)
                and (
                    _off_history(neighbours, records, rest)
                    or (
                        _exact(_contributions(records, inst)) and _moved_alike(records, neighbours, terms & known, rest)
                    )
                )
            ):
                spread |= rest
        if not spread:
            break
        known |= spread
        out |= spread
    return out


def _unexplained_breaks(records: list[FundamentalFact], held: set[int], recent: set[str]) -> set[int]:
    """Facts of recent filings in a relation the filer's other filings close (BREAK_HISTORY instances or more,
    BREAK_SHARE of them within ADDITIVITY_TOLERANCE) that breaks in their filing, with none of its facts held: a figure
    entered wrong by a factor no rescale or flip explains (assets x1.5 beside liabilities and equity) cannot be told
    from the filer's own tagging of that period (it breaks relations in clean filings too), so they are flagged, kept
    for review, rather than held."""
    tables, _, statements, _ = _instances(records)
    instances = tables + statements

    def shape(inst: _Instance) -> tuple[tuple[str, bool], ...]:
        return tuple(sorted((records[k].concept, coef > 0) for k, coef in inst))

    unbalanced = {inst for inst in instances if not _balances(_contributions(records, inst))}
    closes: dict[tuple[tuple[str, bool], ...], list[tuple[str, bool]]] = {}
    for inst in instances:
        closes.setdefault(shape(inst), []).append((records[inst[0][0]].accession, inst not in unbalanced))
    out: set[int] = set()
    for inst in unbalanced:
        terms = {k for k, _ in inst}
        accession = records[inst[0][0]].accession
        if accession not in recent or held & terms:
            continue  # history, or a repair or another check that explained it
        others = [ok for acc, ok in closes[shape(inst)] if acc != accession]
        if len(others) >= BREAK_HISTORY and sum(others) >= BREAK_SHARE * len(others):
            out |= terms
    return out


def _statement_errors(
    records: list[FundamentalFact],
    broken: list[_Instance],
    explained: set[_Instance],
    neighbours: _Neighbours,
    beyond: AbstractSet[_Instance],
) -> set[int]:
    """_statement_repair for each broken relation not yet explained (adding those it explains); flips are tried only
    for relations broken beyond ADDITIVITY_TOLERANCE (``beyond``): a merely inexact one flipped can close by chance
    (GE's genuine 2015 loss, its OCI tagged twice)."""
    out: set[int] = set()
    closed: dict[int, list[_Instance]] | None = None
    for inst in broken:
        if inst not in explained:
            if closed is None:
                closed = _closed_relations(records)
            if found := _statement_repair(records, closed, neighbours, inst, flips=inst in beyond):
                out |= found
                explained.add(inst)
    return out


def _statement_repair(
    records: list[FundamentalFact],
    closed: dict[int, list[_Instance]],
    neighbours: _Neighbours,
    inst: _Instance,
    *,
    flips: bool = True,
) -> set[int]:
    """The statement of one of the broken relation's terms whose rescale by 10, 100, 1/10 or 1/100, or whose sign
    reversal, closes the relation exactly, needing both the statement's terms and the others; empty when none does.
    Where the relation ties a flow statement to balances it does not contain (the change in cash against closing minus
    opening cash), that exact closure is the evidence: a rescaled statement need only sit on the slip's side of its
    history (median), as a fast grower's genuine flows sit far above theirs (NVDA's cash flows 10^-0.2 to 10^-0.6 off
    theirs at a tenth of their value), and a flipped one need not oppose its history at all (financing and exchange
    flows change sign on their own). Elsewhere the statement must have moved as _slipped_statement requires."""
    balances = any(records[k].period_start is None for k, _ in inst)
    for k, _ in inst:
        if balances and records[k].period_start is not None:
            grown = _grown(closed, k)
            by_name = len(grown) >= STATEMENT_MIN
            # a change in cash no statement closes around as reported (MMM's, short of a discontinued-operations line)
            # takes only the period's facts that moved with it, not every cash-flow line by name; a lone term of
            # another rollforward is left alone (filers report the goodwill change under either sign: GE, TSLA)
            if any(records[j].period_start is None for j in grown) or not (
                by_name or _CASH_FLOW_TOTAL.match(records[k].concept)
            ):
                continue
            steps = [d for j in grown if (d := neighbours.level_step(j)) is not None]
            tries: list[tuple[set[int], float]] = []
            for factor in DECIMAL_FACTORS:
                step = -round(math.log10(factor))
                # a lone change in cash swings too far for its history to show the slip's side (TSLA's 2015 change in
                # cash ÷10 still sits 10^0.27 above it): its siblings must have moved by the step instead
                if not by_name or (steps and statistics.median(steps) * step > 0):
                    tries.append(
                        (_with_siblings(records, closed, grown, _stepped(neighbours, step), by_name=by_name), factor)
                    )
            # a flip is shown by the exact closure alone: flows change sign on their own (GOOGL financing, FX)
            if flips:
                tries.append(
                    (_with_siblings(records, closed, grown, _reversed(neighbours, records), by_name=by_name), -1.0)
                )
        else:
            d = neighbours.level_step(k)
            tries = []
            if d is not None and abs(round(d)) in COLUMN_DECIMAL_STEPS:
                tries.append(
                    (_slipped_statement(records, closed, k, _stepped(neighbours, round(d))), 10.0 ** -round(d))
                )
            if flips and records[k].concept in _HEADLINE_INCOME:  # the bottom flipped beside a genuine pre-tax
                tries.append((_slipped_statement(records, closed, k, _reversed(neighbours, records)), -1.0))
        for found, factor in tries:
            after = _contributions(records, inst, found, factor)
            if (
                len(found) >= STATEMENT_MIN
                and _exact(after)
                and _closes_with_both_sides(after, [j in found for j, _ in inst])
            ):
                return found
    return set()


def _moved_alike(
    records: list[FundamentalFact], neighbours: _Neighbours, moved: AbstractSet[int], rest: AbstractSet[int]
) -> bool:
    """Facts that close a relation exactly with held facts, both sitting off the rest of their column on the same side
    (their median steps from history, against the column's median step, by 10^(NEAR_POWER/2) or more): a figure
    slipped by a decimal cannot add up exactly with genuine ones of its size, so they slipped with it, though a fast
    grower's slipped flows sit only 10^0.3-0.5 below their history (GOOGL 2026 pre-tax income and tax beside its net
    income). Measured against the column, a filer's genuine growth (AMZN 2025, every flow 10^0.3-0.5 above its
    history) does not carry a held line into the genuine lines it adds up with."""
    centre = _column_centre(records, neighbours, next(iter(rest)))
    a = [d for i in moved if (d := neighbours.level_step(i)) is not None]
    b = [d for i in rest if (d := neighbours.level_step(i)) is not None]
    if not a or not b or centre is None:
        return False
    x, y = statistics.median(a) - centre, statistics.median(b) - centre
    return x * y > 0 and min(abs(x), abs(y)) >= NEAR_POWER / 2


def _column_centre(records: list[FundamentalFact], neighbours: _Neighbours, i: int) -> float | None:
    """The median step from history of fact i's column (its filing's currency facts for that period end and kind)."""
    f = records[i]
    steps = [
        d
        for j, g in enumerate(records)
        if g.accession == f.accession
        and g.period_end == f.period_end
        and (g.period_start is None) == (f.period_start is None)
        and _CURRENCY.match(g.unit)
        and (d := neighbours.level_step(j)) is not None
    ]
    return statistics.median(steps) if steps else None


def _instances(
    records: list[FundamentalFact],
) -> tuple[list[_Instance], list[_Instance], list[_Instance], list[_Instance]]:
    """Every exact relation the response lets us check, as signed terms that sum to zero: (footnote and tax-table
    identities, relations with signs learned from the filing, statement identities, CONVENTION_VARIANTS)."""
    wanted = {c for total, parts in IDENTITIES for c in (total, *parts)} | {STATUTORY_AMOUNT, *PRETAX_TOTALS}
    wanted |= {c for pair in CHANGES for c in pair}
    wanted |= {c for terms in SIGNED_IDENTITIES for concepts, _, _ in terms for c in concepts}
    wanted |= {c for terms in CONVENTION_VARIANTS for concepts, _, _ in terms for c in concepts}
    wanted |= {
        *_REVENUE_LINES,
        *_LEARNED_OPERATING_LINES,
        *_NONOPERATING_LINES,
        "OperatingIncomeLoss",
    }  # _learned_statements
    index: dict[tuple[str, str, date | None, date], dict[str, int]] = {}
    rates: dict[tuple[str, date | None, date], float] = {}
    for i, f in enumerate(records):
        if (f.concept in wanted or f.concept.startswith(_LEARNED_PREFIXES)) and _CURRENCY.match(f.unit):
            index.setdefault((f.accession, f.unit, f.period_start, f.period_end), {})[f.concept] = i
        elif f.concept == STATUTORY_RATE and f.unit == "pure":
            rates[(f.accession, f.period_start, f.period_end)] = f.value
    out: list[_Instance] = []
    statements: list[_Instance] = []
    conventions: list[_Instance] = []
    learned, recent = _learned_statements(records, index)
    preferred = _preferred_signed(records, index, recent)
    for (accession, unit, start, end), terms in index.items():
        for total, parts in IDENTITIES:
            if total in terms and all(p in terms for p in parts):
                out.append(((terms[total], 1.0), *((terms[p], -1.0) for p in parts)))
        _add_signed(
            terms,
            statements,
            conventions,
            (*preferred, *learned[accession]) if accession in recent else SIGNED_IDENTITIES,
        )
        rate = rates.get((accession, start, end))
        pretax = next((terms[c] for c in PRETAX_TOTALS if c in terms), None)
        if rate and STATUTORY_AMOUNT in terms and pretax is not None:
            out.append(((terms[STATUTORY_AMOUNT], 1.0), (pretax, -rate)))
        if start is None:
            continue
        for change, balance in CHANGES:
            closing = index.get((accession, unit, None, end), {}).get(balance)
            opening = index.get((accession, unit, None, start - timedelta(days=1)), {}).get(balance)
            if change in terms and closing is not None and opening is not None:
                out.append(((terms[change], 1.0), (closing, -1.0), (opening, 1.0)))
    return out, _learned_relations(records, index), statements, conventions


def _trailing_instances(records: list[FundamentalFact]) -> list[_Instance]:
    """Headline totals over a trailing period: whole = A + B - C, where B runs to the whole's end from a later start, A
    ends the day before B starts, and C runs from A's start to the day before the whole starts (the trailing twelve
    months = last fiscal year + this year to date - last year to date). Each part is taken from the whole's own filing
    where it reports it, else from the latest filing that does."""
    spans: dict[tuple[str, str, date, date], list[int]] = {}
    for i, f in enumerate(records):
        if f.concept in SIGN_CHECKED and f.period_start is not None and _CURRENCY.match(f.unit):
            spans.setdefault((f.concept, f.unit, f.period_start, f.period_end), []).append(i)
    starts: dict[tuple[str, str, date], list[date]] = {}
    for concept, unit, start, end in spans:
        starts.setdefault((concept, unit, end), []).append(start)
    day = timedelta(days=1)
    out: list[_Instance] = []
    for (concept, unit, start, end), wholes in spans.items():
        for later in starts[(concept, unit, end)]:
            if later <= start:
                continue
            for first in starts.get((concept, unit, later - day), []):
                part_c = spans.get((concept, unit, first, start - day))
                if first >= start or part_c is None:
                    continue
                part_a, part_b = spans[(concept, unit, first, later - day)], spans[(concept, unit, later, end)]
                for whole in wholes:
                    pick = [
                        _same_filing_or_latest(records, part, records[whole].accession)
                        for part in (part_a, part_b, part_c)
                    ]
                    out.append(((whole, 1.0), (pick[0], -1.0), (pick[1], -1.0), (pick[2], 1.0)))
    return out


def _trailing_sign_errors(
    records: list[FundamentalFact], instances: list[_Instance], neighbours: _Neighbours
) -> set[int]:
    """Sign errors that break a trailing-period relation (_trailing_instances). These relations chain periods together,
    so they are checked one at a time rather than joined into systems: a fact whose flip closes a broken one exactly is
    a candidate unless the flip breaks another relation that closes exactly as reported (statement and footnote
    identities, conventions, other trailing relations); it is held as in _sign_repair."""
    trailing = _trailing_instances(records)
    containing: dict[int, list[_Instance]] = {}
    for inst in [*instances, *trailing]:
        for k, _ in inst:
            containing.setdefault(k, []).append(inst)
    out: set[int] = set()
    for inst in trailing:
        if _balances(_contributions(records, inst)):
            continue
        candidates = []
        for k, _ in inst:
            after = _contributions(records, inst, {k}, -1.0)
            if not (_exact(after) and _closes_with_both_sides(after, [j == k for j, _ in inst])):
                continue
            if any(
                other is not inst
                and _exact(_contributions(records, other))
                and not _balances(_contributions(records, other, {k}, -1.0))
                for other in containing[k]
            ):
                continue
            candidates.append(k)
        own = frozenset({records[inst[0][0]].accession})
        against = {k for k in candidates if neighbours.sign_against_history(k, own)}
        if against:
            out |= against
        elif len(candidates) == 1:
            out.add(candidates[0])
    return out


def _same_filing_or_latest(records: list[FundamentalFact], idx: list[int], accession: str) -> int:
    return next((i for i in idx if records[i].accession == accession), max(idx, key=lambda i: records[i].filed))


def _preferred_signed(
    records: list[FundamentalFact], index: dict[tuple[str, str, date | None, date], dict[str, int]], recent: set[str]
) -> tuple[tuple[_Term, ...], ...]:
    """SIGNED_IDENTITIES with each term's alternative concepts put in the order this filer's history closes them: where
    a filing reports two of a term's concepts for one period, the one that closes the identity in more of the filer's
    periods (ANCHOR_CELLS or more of them) is read, the declared order deciding ties. The alternatives are not the same
    figure everywhere: in UNH's last 12 filings its change in cash including its disposal group's closes its cash-flow
    statement in 22 of 22 cells and the declared one in 18 of 27 (round 67: its operating, investing and financing
    totals x10 or sign-reversed were served, the relation read being broken already); at the three other filers of 123
    that report both there, the disposal group's closes in 0 to 3 of 2 to 15 cells and the declared one in 10 to 26 of
    11 to 27. The order is judged over the filer's last LEARNED_FILINGS filings and read in them only, as the learned
    sums are (judged over the whole history and read everywhere, it held 17 genuine facts of F's and ACN's 2014 to 2018
    filings, whose own order differs), so one seeded filing does not decide it."""
    out: list[tuple[_Term, ...]] = []
    for identity in SIGNED_IDENTITIES:
        terms = list(identity)
        for t, (concepts, coef, optional) in enumerate(identity):
            cells = [d for (accession, *_), d in index.items() if accession in recent]
            if coef == 0.0 or len(concepts) < 2 or not any(sum(c in d for c in concepts) > 1 for d in cells):
                continue
            share: dict[str, float] = {}
            for concept in concepts:
                alone = tuple(((concept,), coef, optional) if j == t else term for j, term in enumerate(identity))
                hit = total = 0
                for d in cells:
                    if concept in d and (inst := _signed_instance(alone, d)) is not None and len(inst) >= 2:
                        total += 1
                        hit += _balances(_contributions(records, inst))
                if total >= ANCHOR_CELLS:
                    share[concept] = hit / total
            # every alternative by its share, the declared order breaking ties; one with too few periods to judge last
            ranked = tuple(sorted(concepts, key=lambda c: -share.get(c, -1.0)))
            if share and ranked != concepts:
                terms[t] = (ranked, coef, optional)
        out.append(tuple(terms))
    return tuple(out)


#: Non-operating lines tried in pre-tax income's own sum: pre-tax income = operating income + some of them (a line named
#: for an expense or a cost subtracts, unless it is named for income or expense). Interest expense is one line under
#: any of its names, read as the first a period reports: AMZN tags it InterestExpense until 2024 and
#: InterestExpenseNonoperating in its newest 10-K.
_INTEREST_EXPENSE = ("InterestExpense", "InterestExpenseNonoperating", "InterestAndDebtExpense", "InterestExpenseDebt")
_NONOPERATING_LINES = (
    "NonoperatingIncomeExpense",
    "OtherNonoperatingIncomeExpense",
    "OtherNonoperatingIncome",
    "OtherNonoperatingExpense",
    *_INTEREST_EXPENSE,
    "InvestmentIncomeInterest",
    "InvestmentIncomeInterestAndDividend",
    "InvestmentIncomeNonoperating",
    "InterestIncomeOther",
    "InterestIncomeExpenseNonoperatingNet",
    "GainLossOnInvestments",
    "IncomeLossFromEquityMethodInvestments",
    "GainsLossesOnExtinguishmentOfDebt",
    "DefinedBenefitPlanNetPeriodicBenefitCostCreditExcludingServiceCost",
)
#: A filer's own income statement as a relation (round 67): operating income = revenue - the operating lines (as
#: statement_closing tries them), and pre-tax income = operating income + the non-operating lines, the set of lines that
#: closes the most of the filer's periods (within STATEMENT_CLOSE, LEARNED_STATEMENT_SHARE or more of BREAK_HISTORY or
#: more periods) is then checked like SIGNED_IDENTITIES. PG tags no gross profit, operating expenses or costs and
#: expenses, so no coded identity reached its cost of goods sold (x10 was served: revenue - cost of goods sold - SG&A
#: closes its operating income), nor BA's operating income (pre-tax = operating income + other non-operating income -
#: interest and debt expense, 26 of 26 periods). On 123 filers the operating sum is learned at 70 or more and the
#: pre-tax sum at 39 or more (at a share of 0.95). A relation broken in a clean filing holds nothing: a repair must
#: close it exactly.
LEARNED_STATEMENT_SHARE = 0.8
LEARNED_FILINGS = 12


def _operating_adds(concept: str) -> bool:
    """An operating line named for income adds to operating income; any other is subtracted."""
    return "Income" in concept


def _nonoperating_adds(concept: str) -> bool:
    """A non-operating line adds to pre-tax income unless it is named for an expense or a cost (and not for income or
    expense)."""
    return "IncomeExpense" in concept or not ("Expense" in concept or "Cost" in concept)


#: The operating lines the learned sum tries: income from equity investees is an operating line at some filers (SBUX:
#: revenue - costs and expenses + it gives operating income), which the revenue check's _OPERATING_LINES leave out.
_LEARNED_OPERATING_LINES = (*_OPERATING_LINES, "IncomeLossFromEquityMethodInvestments")


def _learned_statements(
    records: list[FundamentalFact], index: dict[tuple[str, str, date | None, date], dict[str, int]]
) -> tuple[dict[str, list[tuple[_Term, ...]]], set[str]]:
    """Per filing of the filer's last LEARNED_FILINGS 10-Qs and 10-Ks, its operating-income and pre-tax sums
    (LEARNED_STATEMENT_SHARE) as signed identities: those learned from all of them, and those learned from the other
    filings only, which the filing judged cannot move (round 68: VZ's equity income x10 in its newest 10-Q moved its
    pre-tax sum to a set without that line; learned from the others only, a line the filer began to report in the
    filing judged is not learned, as KO's other operating costs). Also the filings themselves."""
    periods, recent = _recent_periods(records, index)
    sums: tuple[tuple[str, tuple[str, ...], tuple[str, ...], Callable[[str], bool]], ...] = (
        ("OperatingIncomeLoss", _REVENUE_LINES, _LEARNED_OPERATING_LINES, _operating_adds),
        *((pretax, ("OperatingIncomeLoss",), _NONOPERATING_LINES, _nonoperating_adds) for pretax in PRETAX_TOTALS),
    )
    learned: dict[str, list[tuple[_Term, ...]]] = {}
    memo: dict[tuple[tuple[str, str, tuple[str, ...]], ...], list[tuple[_Term, ...]]] = {}

    def found(cells: list[dict[str, float]]) -> list[tuple[str, str, tuple[str, ...]]]:
        return [(t, *f) for t, bases, lines, adds in sums if (f := _best_sum(cells, t, bases, lines, adds))]

    everywhere = found([_cell_without(cell, "") for cell in periods])
    for judged in recent:
        key = tuple(dict.fromkeys([*everywhere, *found([m for cell in periods if (m := _cell_without(cell, judged))])]))
        if key not in memo:
            adds_of = {total: adds for total, _, _, adds in sums}
            memo[key] = [
                (
                    _term(total, coef=1.0),
                    _term(base, coef=-1.0),
                    *(_term(*_line_names(c), coef=-1.0 if adds_of[total](c) else 1.0) for c in chosen),
                )
                for total, base, chosen in key
            ]
        learned[judged] = memo[key]
    return learned, recent


def _cell_without(cell: list[tuple[str, dict[str, float]]], judged: str) -> dict[str, float]:
    """A period's figures as the filings other than ``judged`` report them (the earliest-indexed figure kept)."""
    out: dict[str, float] = {}
    for accession, figures in cell:
        if accession != judged:
            for c, v in figures.items():
                out.setdefault(c, v)
    return out


def _line_names(line: str) -> tuple[str, ...]:
    """A learned line's concepts: interest expense under any of its names (the first a period reports), else itself."""
    return _INTEREST_EXPENSE if line in _INTEREST_EXPENSE else (line,)


def _recent_periods(
    records: list[FundamentalFact], index: dict[tuple[str, str, date | None, date], dict[str, int]]
) -> tuple[list[list[tuple[str, dict[str, float]]]], set[str]]:
    """The filer's last LEARNED_FILINGS 10-Qs and 10-Ks, and their periods' figures, one cell per period, each filing's
    figures for it in index order (a period's comparatives repeat it in later filings)."""
    filed: dict[str, date] = {}
    for terms in index.values():
        for i in terms.values():
            if records[i].form in ("10-K", "10-Q"):
                filed[records[i].accession] = max(filed.get(records[i].accession, records[i].filed), records[i].filed)
    recent = set(sorted(filed, key=filed.__getitem__)[-LEARNED_FILINGS:])
    by_period: dict[tuple[date | None, date], list[tuple[str, dict[str, float]]]] = {}
    for (accession, _, start, end), terms in index.items():
        if start is not None and accession in recent:
            figures = {c: records[i].value for c, i in terms.items()}
            by_period.setdefault((start, end), []).append((accession, figures))
    return list(by_period.values()), recent


def _with_line_names(cell: dict[str, float]) -> dict[str, float]:
    """A period's figures with interest expense under its first name (_line_names), whichever name the period used."""
    name = next((c for c in _INTEREST_EXPENSE if c in cell), None)
    return cell if name is None or name == _INTEREST_EXPENSE[0] else {**cell, _INTEREST_EXPENSE[0]: cell[name]}


def _best_sum(
    cells: list[dict[str, float]],
    total: str,
    bases: tuple[str, ...],
    lines: tuple[str, ...],
    adds: Callable[[str], bool],
) -> tuple[str, tuple[str, ...]] | None:
    """The base and set of lines (OPERATING_SET or fewer of the OPERATING_LINES_TRIED most present) whose signed sum
    gives ``total`` in LEARNED_STATEMENT_SHARE or more of the periods reporting them all, over the most such periods
    (BREAK_HISTORY or more; the larger share breaking ties); None when no set closes that share."""
    best: tuple[tuple[bool, int, float], str, tuple[str, ...]] | None = None
    lines = tuple(dict.fromkeys(_line_names(c)[0] for c in lines))  # one line per group, under its first name
    cells = [_with_line_names(d) for d in cells]
    for base in bases:
        rows = [d for d in cells if d.get(base) and total in d]
        if len(rows) < BREAK_HISTORY:
            continue
        present = Counter(line for d in rows for line in lines if line in d)
        common = [line for line, n in present.most_common(OPERATING_LINES_TRIED) if 2 * n >= len(rows)]
        for chosen in (s for size in range(1, OPERATING_SET + 1) for s in itertools.combinations(common, size)):
            hit = n = 0
            for d in rows:
                if all(line in d for line in chosen):
                    n += 1
                    v = [d[base], -d[total], *(d[c] if adds(c) else -d[c] for c in chosen)]
                    hit += abs(sum(v)) <= STATEMENT_CLOSE * max(abs(x) for x in v)
            # of the sums that close LEARNED_STATEMENT_SHARE, the one over the most periods: a seed breaking one
            # filing's cells must not hand the sum to a base or line that filing does not report (round 67: COST's
            # operating income x10 made `Revenues`, absent from its newest 10-Q, beat the revenue it reports)
            key = (hit >= LEARNED_STATEMENT_SHARE * n, n, hit / n)
            if n >= BREAK_HISTORY and (best is None or key > best[0]):
                best = (key, base, chosen)
    if best is None or not best[0][0]:
        return None
    return best[1], best[2]


def _add_signed(
    terms: dict[str, int],
    statements: list[_Instance],
    conventions: list[_Instance],
    identities: tuple[tuple[_Term, ...], ...] = SIGNED_IDENTITIES,
) -> None:
    """One filing's and period's instances of SIGNED_IDENTITIES (as ordered for the filer) and CONVENTION_VARIANTS,
    without duplicates."""
    for signed in identities:
        if (instance := _signed_instance(signed, terms)) is not None and instance not in statements:
            statements.append(instance)
    for variant in CONVENTION_VARIANTS:
        instance = _signed_instance(variant, terms)
        if instance is not None and instance not in statements and instance not in conventions:
            conventions.append(instance)


def _signed_instance(signed: tuple[_Term, ...], terms: dict[str, int]) -> _Instance | None:
    """One filing's and period's instance of a signed identity: each term reported under the first of its concepts the
    filing uses; None when a required term is not reported at all."""
    instance: list[tuple[int, float]] = []
    for concepts, coef, optional in signed:
        if coef == 0.0:  # _absent: the identity does not apply where any of these is reported
            if any(c in terms for c in concepts):
                return None
            continue
        found = next((terms[c] for c in concepts if c in terms), None)
        if found is not None:
            instance.append((found, coef))
        elif not optional:
            return None
    return tuple(instance)


def _learned_relations(
    records: list[FundamentalFact], index: dict[tuple[str, str, date | None, date], dict[str, int]]
) -> list[_Instance]:
    """Relations whose lines and signs vary by filer (LEARNED: the rate reconciliation, OCI and its parts, the
    unrecognized-tax-benefit rollforward). A filing reports such a table for two or three years; the signs that close it
    in all its years but at most one (and in at least two) are learned from the filing itself, and only then is the
    relation used. A table no sign assignment closes is left alone: its tagging is the filer's own."""
    cells: dict[tuple[str, str], dict[tuple[date | None, date], dict[str, int]]] = {}
    for (accession, unit, start, end), terms in index.items():
        cells.setdefault((accession, unit), {})[(start, end)] = terms
    out: list[_Instance] = []
    for table in cells.values():
        for total, is_line, balance in LEARNED:
            rows: list[tuple[list[tuple[int, float]], dict[str, int]]] = []
            for (start, end), terms in table.items():
                lines = {c: i for c, i in terms.items() if is_line(c)}
                if start is None or not lines:
                    continue
                if balance is None:
                    if total in terms:
                        rows.append(([(terms[total], 1.0)], lines))
                    continue
                closing = table.get((None, end), {}).get(balance)
                opening = table.get((None, start - timedelta(days=1)), {}).get(balance)
                if closing is not None and opening is not None:
                    rows.append(([(closing, 1.0), (opening, -1.0)], lines))
            names = sorted({c for _, lines in rows for c in lines})
            if len(rows) < 2 or len(names) > MAX_LEARNED_LINES:
                continue
            signs = _learn_signs(records, rows, names)
            if signs is not None:
                out += [(*anchor, *((lines[c], -signs[c]) for c in sorted(lines))) for anchor, lines in rows]
    return out


def _learn_signs(
    records: list[FundamentalFact], rows: list[tuple[list[tuple[int, float]], dict[str, int]]], names: list[str]
) -> dict[str, float] | None:
    """The signs that close the most years; among those, the ones that close them most exactly. A line far smaller than
    the table's largest term (an opening balance) closes it either way within the tolerance, but only its true sign
    leaves no residual beyond rounding."""
    best: dict[str, float] | None = None
    best_score = (0, 0.0)
    for combination in itertools.product((1.0, -1.0), repeat=len(names)):
        signs = dict(zip(names, combination, strict=True))
        closed, residual = 0, 0.0
        for anchor, lines in rows:
            terms = [
                *(coef * records[i].value for i, coef in anchor),
                *(-signs[c] * records[i].value for c, i in lines.items()),
            ]
            largest = max(abs(v) for v in terms)
            if largest and _balances(terms):
                # a row of zeros closes under every sign and tells none apart (round 43: an all-zero UTB rollforward
                # or OCI year, genuine at EIX, RGLD and eight more filers, divided by zero)
                closed += 1
                residual += abs(sum(terms)) / largest
        if (closed, -residual) > (best_score[0], -best_score[1]) or best is None:
            best, best_score = signs, (closed, residual)
    if best_score[0] < 2 or best_score[0] < len(rows) - 1:
        return None
    return best


def _contributions(
    records: list[FundamentalFact], inst: _Instance, group: AbstractSet[int] = frozenset(), factor: float = 1.0
) -> list[float]:
    return [coef * records[k].value * (factor if k in group else 1.0) for k, coef in inst]


def _off_history(neighbours: _Neighbours, records: list[FundamentalFact], facts: set[int]) -> bool:
    """Whether these facts sit away from their own history (or have none to sit on)."""
    found = [d for i in facts if (d := neighbours.distance(i, frozenset({records[i].accession}))) is not None]
    return not found or statistics.median(found) > CONSISTENT_DISTANCE


def _systems(instances: list[_Instance]) -> list[list[_Instance]]:
    """Group relations that share facts. Each relation joins every system holding one of its facts: the merged system
    lists it first, then those systems' relations in the order the systems were formed, and goes last; the order is
    the one a scan of every system per relation gives, found through a map from fact to system instead (that scan was
    quadratic: half of a large filer's parse)."""
    systems: dict[int, list[_Instance]] = {}  # by id; ids grow, so id order is formation order
    parent: dict[int, int] = {}
    owner: dict[int, int] = {}  # fact -> a system id it was in (follow parent to the current one)

    def current(sid: int) -> int:
        root = sid
        while parent[root] != root:
            root = parent[root]
        while parent[sid] != root:
            parent[sid], sid = root, parent[sid]
        return root

    for sid, inst in enumerate(instances):
        joined = sorted({current(owner[k]) for k, _ in inst if k in owner})
        systems[sid] = [inst, *(other for j in joined for other in systems.pop(j))]
        parent[sid] = sid
        for j in joined:
            parent[j] = sid
        for k, _ in inst:
            owner[k] = sid
    return list(systems.values())


def _repair(
    records: list[FundamentalFact],
    system: list[_Instance],
    broken: list[_Instance],
    neighbours: _Neighbours,
    *,
    factors: Sequence[tuple[float, bool]] = POWER_RESCALES,
    min_size: int = 1,
) -> tuple[set[int], set[_Instance]]:
    """Find groups of facts whose power-of-1000 rescale makes broken relations close without breaking any that closed;
    blame one side of each (_blame). Relations that no rescale closes (a filer's own tagging) are left alone. When the
    history cannot decide, the facts of the relations that rescale would close are held. Returns the facts held and the
    broken relations some rescale explains. ``factors`` lists each rescale tried and whether it must close its relations
    exactly: a group a power of 10 or 100 off (part of a statement keyed in the wrong unit, DECIMAL_RESCALES) must, as
    a single slipped fact's must (_decimal_repair), and history then blames a side by half the step."""
    terms = sorted({k for inst in system for k, _ in inst})
    largest = len(terms) // 2 if len(terms) <= MAX_IDENTITY_TERMS else MAX_GROUP_IN_LARGE_SYSTEM
    own = frozenset({records[terms[0]].accession})
    held: set[int] = set()
    explained: set[_Instance] = set()
    repairs: list[set[int]] = []
    for size in range(min_size, largest + 1):
        for group in itertools.combinations(terms, size):
            rest = [k for k in terms if k not in group]
            if size * 2 == len(terms) and rest < list(group):
                continue  # an even split is the same pair seen from the other side
            if any(found <= set(group) for found in repairs):
                continue  # only minimal repairs: adding a line too small to matter repairs nothing new
            fixed, used = next(
                (
                    (f, factor)
                    for factor, exact in factors
                    if (not exact or _all_off_by(neighbours, records, group, factor))
                    and (f := _fixed(records, system, broken, set(group), factor, exact=exact))
                ),
                ([], 1000.0),
            )
            if not fixed:
                continue
            repairs.append(set(group))
            explained.update(fixed)
            involved = {k for inst in fixed for k, _ in inst}
            margin = min(DECISIVE_MARGIN, abs(math.log10(used)) / 2)
            blamed = _blame(neighbours, list(group), [k for k in rest if k in involved], own, margin)
            held |= set(blamed) & involved if blamed is not None else involved
    if not repairs and all(exact for _, exact in factors):
        held |= _larger_side(
            records,
            system=system,
            broken=broken,
            neighbours=neighbours,
            terms=terms,
            factors=factors,
            explained=explained,
        )
    return held, explained


def _larger_side(
    records: list[FundamentalFact],
    *,
    system: list[_Instance],
    broken: list[_Instance],
    neighbours: _Neighbours,
    terms: list[int],
    factors: Sequence[tuple[float, bool]],
    explained: set[_Instance],
) -> set[int]:
    """More than half of a relation's terms a power of 10 or 100 off together, its other terms genuine: rescaling the
    genuine side closes the relation exactly too, but that side sits on its own history while every fact of the
    slipped side sits the step from its history (round 36: HD's operating, investing and financing cash flows x10
    with the change in cash genuine were served). The slipped side is held when it is the only such side."""
    found: list[set[int]] = []
    # only sizes whose other side is larger and at most MAX_GROUP_IN_LARGE_SYSTEM: size < n - size <= that bound
    # (enumerating every size and skipping the rest is exponential in a large system's terms)
    n = len(terms)
    for size in range(max(1, n - MAX_GROUP_IN_LARGE_SYSTEM), (n - 1) // 2 + 1):
        for group in itertools.combinations(terms, size):
            rest = [k for k in terms if k not in group]
            for factor, _ in factors:
                if _all_off_by(neighbours, records, group, factor) or not _all_off_by(
                    neighbours, records, rest, factor
                ):
                    continue
                if fixed := _fixed(records, system, broken, set(group), factor, exact=True):
                    found.append(set(rest))
                    explained.update(fixed)
                    break
    return found[0] if len(found) == 1 else set()


def _ratio_errors(records: list[FundamentalFact], held: set[int], neighbours: _Neighbours) -> set[int]:
    """Instances of RATIOS (one filing, one period) whose level sits a power of 10 or 100 from the filer's usual level
    while none of their facts is held already. A term that an exact relation of its own filing confirms is not blamed
    (net income, which identities close around); of the rest, history picks one (_ratio_blame). An instance whose
    level is usual although one of its terms is held moved with that term (net income and EPS slipped together): the
    term among the rest that sits more than 10^NEAR_POWER from its history (half a slipped decimal) is held with it."""
    index: dict[tuple[str, date | None, date], dict[str, int]] = {}
    for i, f in enumerate(records):
        index.setdefault((f.accession, f.period_start, f.period_end), {})[f.concept] = i
    out: set[int] = set()
    confirmed: set[int] | None = None  # found only when a ratio is off: the identities are costly to rebuild
    closed: dict[int, list[_Instance]] | None = None

    def statement(i: int, off: float) -> set[int]:
        """Net income's column, else its statement, when it slipped by the ratio's step (off: the step to it)."""
        nonlocal closed
        if column := _slipped_column(records, neighbours, i, off):
            return set(column)
        if closed is None:
            closed = _closed_relations(records)
        found = _slipped_statement(records, closed, i, _stepped(neighbours, round(off)))
        return found if len(found) >= STATEMENT_MIN else set()

    # an income another EPS of its period agrees with did not move, the EPS that disagrees did: neither blamed nor
    # taken for a slipped statement (AMZN's genuine 2026 income sits 10^0.5-0.7 above its history, as one would)
    vouched = _vouched_incomes(records, index) | _period_confirmed(records)
    for num, den, min_move in RATIOS:
        levels = _ratio_levels(records, index, num, den)
        if len(levels) < MIN_RATIO_INSTANCES:
            continue
        usual = statistics.median(level for level, _ in levels)
        recent = _recent_levels(records, levels)
        for k, instance in enumerate(levels):
            level, idx = _weighed(records, index, held, out, instance)
            level = _against_recent(level, usual, recent[k])
            slipped = _slipped(level - usual, min_move)
            if (held | out) & set(idx):  # this check's own holds count: diluted EPS held carries basic EPS
                if (
                    slipped
                    and min_move is None
                    and idx[-1] not in vouched
                    and (column := statement(idx[-1], -(level - usual)))
                ):
                    out |= column  # a size bound held net income first; its statement slipped with it
                    continue
                rest = [i for i in idx if i not in held | out]
                if _moved_together(records, idx, level - usual, min_move) and rest:
                    if min_move is not None:  # a tight ratio (cash, diluted EPS) pins the rest to the held term
                        out |= _ratio_blame(neighbours, records, rest)
                    else:  # EPS or shares, whichever history clearly blames (shares sit on theirs)
                        out |= _ratio_blame(neighbours, records, rest, margin=NEAR_POWER / 2, undecided=False)
                        out |= _sign_followers(neighbours, records, idx, rest)
            elif slipped:
                if confirmed is None:
                    confirmed = _confirmed(records) | vouched
                column = statement(idx[-1], -(level - usual)) if min_move is None and idx[-1] not in vouched else set()
                # net income's identities close because its whole statement slipped with it: hold the statement
                blamed = column or _ratio_blame(neighbours, records, [i for i in idx if i not in confirmed] or idx)
                out |= blamed
                if min_move is not None and not column:  # cash keyed in the wrong unit with its balance sheet
                    out |= _balance_statement(records, idx, blamed, level - usual, statement)
    return out


def _balance_statement(
    records: list[FundamentalFact],
    idx: list[int],
    blamed: AbstractSet[int],
    off: float,
    statement: Callable[[int, float], set[int]],
) -> set[int]:
    """The balance sheet that slipped with a balance a tight ratio blames by a step of 10 or 100 (cash beside its
    genuine total including restricted cash): the balances of its filing and date that sit the same step off their
    history (GOOGL 2026 assets, liabilities, payables and receivables ÷10 beside a genuine cash total, whose equity
    relation leaves $18B untagged so no exact relation breaks). A lone slipped cash figure has none beside it."""
    out: set[int] = set()
    for b in blamed:
        step = off if b == idx[0] else -off
        if records[b].period_start is None and _CURRENCY.match(records[b].unit) and _slipped(step, None):
            out |= statement(b, step)
    return out


def _sign_followers(
    neighbours: _Neighbours, records: list[FundamentalFact], idx: list[int], rest: list[int]
) -> set[int]:
    """Of an EPS instance that moved with its held income, the terms that flipped with it: when the income is held and
    opposes its history in sign, the EPS that does too (EPS x shares has the held income's sign, so it was reversed
    with it). An income not held (a held share count, NVDA's 2009 counts in thousands, beside a genuine loss) is not
    the evidence."""
    if idx[-1] in rest:
        return set()
    flipped = _reversed(neighbours, records)
    return {j for j in rest if flipped(j)} if flipped(idx[-1]) else set()


def _weighed(
    records: list[FundamentalFact],
    index: dict[tuple[str, date | None, date], dict[str, int]],
    held: set[int],
    out: set[int],
    instance: tuple[float, list[int]],
) -> tuple[float, list[int]]:
    """A ratio instance as it is weighed. Income to common stock beside a held net income of its filing and period is
    held with it when the two are the same figure (_agrees); otherwise the instance is weighed against the held net
    income instead: EPS keyed in the same wrong unit agrees with the held figure, not with genuine income to common
    (GOOGL 2026 net income and both EPS a tenth of their value beside a genuine $174.7B to common)."""
    level, idx = instance
    ni = _held_income(records, index, held | out, idx[-1])
    if ni is None:
        return level, idx
    if _agrees(records[idx[-1]].value, records[ni].value):
        out.add(idx[-1])
        return level, idx
    return level + _log_ratio(records[idx[-1]].value, records[ni].value), [*idx[:-1], ni]  # income: denominator


#: Largest rounding unit a filer's figures are read to when checking a quarter against its year to date.
PERIOD_ROUNDING_MAX = 1e6


def _rounding(value: float) -> float:
    """The largest power of ten up to PERIOD_ROUNDING_MAX that divides the value (1 for a value with decimals)."""
    unit = 1.0
    while unit < PERIOD_ROUNDING_MAX and value and math.isclose(value % (unit * 10), 0.0, abs_tol=1e-6):
        unit *= 10
    return unit


def _period_confirmed(records: list[FundamentalFact]) -> set[int]:
    """Incomes (the EPS ratios' denominators) of a quarter that equal, within rounding, their filing's longer period to
    the same end less an earlier filing's period from the same start to the quarter's eve: the quarter's figure adds up
    with two others reported apart, so a ratio off its level is not blamed on it (round 73: JNJ's genuine Q3 2026 net
    income of 210M, a charge quarter, is its 10,979M for nine months less 10,769M for the half year; with both EPS
    x10, the income's statement was held and the 0.90 EPS served for 0.09)."""
    incomes = {*_DILUTED_INCOME, *_BASIC_INCOME}
    spans: dict[tuple[str, str, date, date], list[tuple[date, float, str]]] = {}
    for f in records:
        if f.concept in incomes and f.period_start is not None:
            spans.setdefault((f.concept, f.unit, f.period_start, f.period_end), []).append(
                (f.filed, f.value, f.accession)
            )
    starts: dict[tuple[str, str, date], list[date]] = {}
    for concept, unit, start, end in spans:
        starts.setdefault((concept, unit, end), []).append(start)
    out: set[int] = set()
    for i, f in enumerate(records):
        if f.concept not in incomes or f.period_start is None:
            continue
        concept, unit = f.concept, f.unit
        for start in starts.get((concept, unit, f.period_end), []):
            if start >= f.period_start:
                continue
            longer = spans[(concept, unit, start, f.period_end)]
            total = next((v for _, v, acc in longer if acc == f.accession), None)
            eve = f.period_start - timedelta(days=1)
            before = [(filed, v) for filed, v, acc in spans.get((concept, unit, start, eve), []) if filed < f.filed]
            if total is None or not before:
                continue
            part = max(before)[1]
            tolerance = 1.5 * min(_rounding(total), _rounding(part), _rounding(f.value))
            if abs(total - part - f.value) <= tolerance and abs(f.value) > tolerance:
                out.add(i)
                break
    # an income of the same filing and period equal to a confirmed one is that figure under another name (AT&T's
    # diluted income to common, 855M, has no half year to subtract from, and equals its confirmed basic one)
    same = {(records[i].accession, records[i].period_start, records[i].period_end, records[i].value) for i in out}
    out |= {
        i
        for i, f in enumerate(records)
        if f.concept in incomes and (f.accession, f.period_start, f.period_end, f.value) in same
    }
    return out


def _vouched_incomes(
    records: list[FundamentalFact], index: dict[tuple[str, date | None, date], dict[str, int]]
) -> set[int]:
    """The incomes of EPS instances at their usual level (within RATIO_MOVED_TOGETHER): an EPS and share count that
    agree with an income vouch for it, so a second EPS of the period that disagrees with it is the one that moved
    (GOOGL's diluted EPS a tenth of its value beside a genuine basic EPS: its income to common is not blamed)."""
    out: set[int] = set()
    for num, den, min_move in RATIOS:
        if min_move is not None:
            continue
        levels = _ratio_levels(records, index, num, den)
        if len(levels) < MIN_RATIO_INSTANCES:
            continue
        usual = statistics.median(level for level, _ in levels)
        out |= {idx[-1] for level, idx in levels if abs(level - usual) <= RATIO_MOVED_TOGETHER}
    return out


def _held_income(
    records: list[FundamentalFact],
    index: dict[tuple[str, date | None, date], dict[str, int]],
    held: set[int],
    i: int,
) -> int | None:
    """The held net income of income-to-common fact i's filing and period, else None (i may be held too: a relation
    the two share breaks when net income slipped, and both can be held for it)."""
    f = records[i]
    if not f.concept.startswith(_TO_COMMON):
        return None
    ni = index.get((f.accession, f.period_start, f.period_end), {}).get("NetIncomeLoss")
    return ni if ni is not None and ni in held and records[ni].value else None


def _agrees(a: float, b: float) -> bool:
    """Whether income to common stock and net income are the same figure (within 10^0.05: no preferred dividends to
    tell them apart)."""
    return abs(_log_ratio(a, b)) < TWIN_POWER


def _slipped_column(records: list[FundamentalFact], neighbours: _Neighbours, i: int, off: float) -> list[int]:
    """The currency facts of fact i's filing, period end and kind (balances or flows), when their median step from
    their history sits within 10^NEAR_POWER of off, the slip a ratio shows: the statement was keyed in the wrong unit
    (its identities close, so they vouch for nothing), and a fast grower's genuine column already sits 10^0.4 above its
    neighbours (NVDA), too far for the column rule (rule 11) alone."""
    f = records[i]
    column = [
        j
        for j, g in enumerate(records)
        if g.accession == f.accession
        and g.period_end == f.period_end
        and (g.period_start is None) == (f.period_start is None)
        and _CURRENCY.match(g.unit)
        and g.taxonomy != "dei"
    ]
    steps = [d for j in column if (d := neighbours.level_step(j)) is not None]
    if len(steps) < COLUMN_SHIFT_MIN or abs(statistics.median(steps) - off) > NEAR_POWER:
        return []
    return column


def _closed_relations(records: list[FundamentalFact]) -> dict[int, list[_Instance]]:
    """Relations of statement identities and footnote tables (signs learned from the filing left out) that close
    exactly as reported, by fact."""
    tables, _, statements, _ = _instances(records)
    by_fact: dict[int, list[_Instance]] = {}
    for inst in tables + statements:
        if _exact(_contributions(records, inst)):
            for k, _ in inst:
                by_fact.setdefault(k, []).append(inst)
    return by_fact


def _slipped_statement(
    records: list[FundamentalFact],
    closed: dict[int, list[_Instance]],
    seed: int,
    moved: Callable[[int], bool | None],
) -> set[int]:
    """The statement that moved with fact seed (an income or cash-flow statement keyed in the wrong unit, or with its
    signs reversed, inside a genuine column whose median does not move): ``moved`` says whether a fact sits the slip
    off its history (None without history). It is grown from the seed along relations that close exactly as reported:
    their terms add up with the seed, so they share its scale and sign. COLUMN_SHIFT_SHARE of the grown facts with
    history must have moved (single flows such as investing swing on their own); then the other facts of its filing's
    periods that moved, and close no relation with a fact left out, join it. Empty when the seed or the grown statement
    has not moved: it reached figures on their history, so it did not move as a whole. A moved cash-flow statement (one
    holding a cash-flow total) also takes its period's cash-flow lines by name: debt issued and repaid, proceeds and
    working-capital changes swing so far on their own that a slipped one sits within its history (XOM debt repayments
    10^1.0 above history at their genuine value)."""
    if not moved(seed):
        return set()
    out = _grown(closed, seed)
    known = [m for i in out if (m := moved(i)) is not None]
    if sum(known) < COLUMN_SHIFT_SHARE * len(known):
        return set()
    return _with_siblings(records, closed, out, moved)


def _flipped_statements(records: list[FundamentalFact], held: set[int], neighbours: _Neighbours) -> set[int]:
    """The statements that flipped with a fact held for being negative where it cannot be (an expense, an outflow, a
    balance): grown from it along the relations that close exactly as reported, as _slipped_statement grows a slipped
    one, when most of them oppose their history in sign too. A statement keyed with every sign reversed still closes
    its identities, so only the line that cannot be negative shows it (XOM's 2026 first quarter with revenue at
    -$85.1B beside costs, pre-tax income, tax and net income all reversed)."""
    seeds = [i for i in held if records[i].value < 0 and records[i].concept in NEVER_NEGATIVE]
    if not seeds:
        return set()
    closed = _closed_relations(records)
    flipped = _reversed(neighbours, records)
    out: set[int] = set()
    for i in seeds:
        # the seed and at least two lines it closes with: C's one genuine negative cost of revenue (Q4 2020) closes
        # with a discontinued-operations line alone
        if i not in out and len(found := _slipped_statement(records, closed, i, flipped)) > STATEMENT_MIN:
            out |= found
    return out


def _grown(closed: dict[int, list[_Instance]], seed: int) -> set[int]:
    """The facts tied to seed by relations that close exactly as reported, directly or through each other."""
    out = {seed}
    frontier = [seed]
    while frontier:
        for inst in closed.get(frontier.pop(), ()):
            new = [k for k, _ in inst if k not in out]
            out.update(new)
            frontier.extend(new)
    return out


def _with_siblings(
    records: list[FundamentalFact],
    closed: dict[int, list[_Instance]],
    out: set[int],
    moved: Callable[[int], bool | None],
    *,
    by_name: bool = True,
) -> set[int]:
    """A moved statement with the other facts of its filing's periods that moved too (and, for a cash-flow statement,
    its period's cash-flow lines by name unless ``by_name`` is off), less those a relation that closes as reported ties
    to a fact left out."""
    periods = {(records[i].accession, records[i].period_start, records[i].period_end) for i in out}
    cash_flows = by_name and any(_CASH_FLOW_TOTAL.match(records[i].concept) for i in out)
    siblings = {
        j
        for j, g in enumerate(records)
        if j not in out
        and (g.accession, g.period_start, g.period_end) in periods
        and _CURRENCY.match(g.unit)
        and g.taxonomy != "dei"
        and (moved(j) or (cash_flows and bool(_CASH_FLOW_LINE.match(g.concept))))
    }
    while True:  # a sibling tied by a relation that closes as reported to a fact left out stays out
        tied = {j for j in siblings for inst in closed.get(j, ()) if any(k not in out | siblings for k, _ in inst)}
        if not tied:
            return out | siblings
        siblings -= tied


def _stepped(neighbours: _Neighbours, step: int) -> Callable[[int], bool | None]:
    """Whether a fact sits ``step`` powers of 10 from its history (within NEAR_POWER); None without history."""

    def moved(i: int) -> bool | None:
        d = neighbours.level_step(i)
        return None if d is None else abs(d - step) <= NEAR_POWER

    return moved


def _reversed(neighbours: _Neighbours, records: list[FundamentalFact]) -> Callable[[int], bool | None]:
    """Whether a fact's sign opposes most of its history; None without history."""

    def moved(i: int) -> bool | None:
        own = frozenset({records[i].accession})
        return None if neighbours.distance(i, own) is None else neighbours.sign_against_history(i, own)

    return moved


def _all_off_by(neighbours: _Neighbours, records: list[FundamentalFact], group: Sequence[int], factor: float) -> bool:
    """Every fact of the group that has history sits about the step from it (within 10^NEAR_POWER), and one has: a
    group of small lines whose rescale happens to land inside the exact tolerance of a large relation is no slip."""
    step = abs(math.log10(factor))
    found = [d for i in group if (d := neighbours.distance(i, frozenset({records[i].accession}))) is not None]
    return bool(found) and all(abs(d - step) <= NEAR_POWER for d in found)


def _part_bound_errors(records: list[FundamentalFact], held: set[int], neighbours: _Neighbours) -> set[int]:
    """A never-negative part more than PART_BOUND (TIGHT_PART_BOUND for _TIGHT_TOTALS) times its never-negative total
    (PART_BOUNDS) in one filing and period: one of the two slipped (a total a decimal off with its twin, assets =
    liabilities and equity, still equal).
    The one history clearly blames is held, else both; a held total takes the twin it equals with it."""
    index: dict[tuple[str, date | None, date], dict[str, int]] = {}
    for i, f in enumerate(records):
        if _CURRENCY.match(f.unit):
            index.setdefault((f.accession, f.period_start, f.period_end), {})[f.concept] = i
    out: set[int] = set()
    for terms in index.values():
        for total, parts in PART_BOUNDS.items():
            t = terms.get(total)
            if t is None or t in held or records[t].value <= 0:
                continue
            bound = TIGHT_PART_BOUND if total in _TIGHT_TOTALS else PART_BOUND
            for part in parts:
                q = terms.get(part)
                if q is None or q in held or records[q].value <= bound * records[t].value:
                    continue
                blamed = _ratio_blame(neighbours, records, [t, q])
                out |= blamed
                if t in blamed:
                    out |= {
                        j
                        for c in _TWIN_TOTALS
                        if (j := terms.get(c)) is not None and records[j].value == records[t].value
                    }
    return out


def _twin_errors(records: list[FundamentalFact], held: set[int], neighbours: _Neighbours) -> set[int]:
    """A held total's twin (assets, liabilities and equity) that equals it in the same filing and date and sits more
    than 10^NEAR_POWER from its own history slipped with it."""
    twins: dict[tuple[str, date], list[int]] = {}
    for i, f in enumerate(records):
        if f.concept in _TWIN_TOTALS and f.period_start is None and _CURRENCY.match(f.unit):
            twins.setdefault((f.accession, f.period_end), []).append(i)
    out: set[int] = set()
    for idx in twins.values():
        if len(idx) == 2 and records[idx[0]].value == records[idx[1]].value and len(held & set(idx)) == 1:
            other = next(i for i in idx if i not in held)
            d = neighbours.distance(other, frozenset({records[other].accession}))
            if d is not None and d > NEAR_POWER:
                out.add(other)
    return out


def _ratio_levels(
    records: list[FundamentalFact],
    index: dict[tuple[str, date | None, date], dict[str, int]],
    num: tuple[str | tuple[str, ...], ...],
    den: tuple[str | tuple[str, ...], ...],
) -> list[tuple[float, list[int]]]:
    """Each filing and period reporting every term (the first alternative it reports, for a term naming several):
    log10 |numerator product / denominator product|, and the terms."""
    levels: list[tuple[float, list[int]]] = []
    for terms in index.values():
        found = (next((terms[c] for c in alts if c in terms), None) for alts in map(_alternatives, (*num, *den)))
        idx = [j for j in found if j is not None]
        if len(idx) < len(num) + len(den) or any(records[i].value == 0 for i in idx):
            continue
        logs = [math.log10(abs(records[i].value)) for i in idx]
        levels.append((sum(logs[: len(num)]) - sum(logs[len(num) :]), idx))
    return levels


def _against_recent(level: float, usual: float, recent: float | None) -> float:
    """An instance's level as judged against the usual one: shifted by the filer's recent move when both it and its
    recent instances sit beyond RATIO_REGIME from the whole history (a unit change), as is otherwise."""
    if recent is not None and abs(level - usual) > RATIO_REGIME and abs(recent - usual) > RATIO_REGIME:
        return level - (recent - usual)
    return level


def _recent_levels(records: list[FundamentalFact], levels: list[tuple[float, list[int]]]) -> list[float | None]:
    """For each instance, the median level of the RATIO_RECENT instances of other filings ending nearest before it,
    where they agree within RATIO_RECENT_SPREAD."""
    dated = sorted((records[idx[0]].period_end, records[idx[0]].accession, level) for level, idx in levels)
    out: list[float | None] = []
    for _, idx in levels:
        end, acc = records[idx[0]].period_end, records[idx[0]].accession
        earlier = [lv for e, a, lv in dated if e < end and a != acc][-RATIO_RECENT:]
        agreed = len(earlier) >= MIN_RATIO_INSTANCES and max(earlier) - min(earlier) <= RATIO_RECENT_SPREAD
        out.append(statistics.median(earlier) if agreed else None)
    return out


def _alternatives(term: str | tuple[str, ...]) -> tuple[str, ...]:
    return (term,) if isinstance(term, str) else term


def _moved_together(records: list[FundamentalFact], idx: list[int], off: float, min_move: float | None) -> bool:
    """An instance whose terms agree with each other, so a held one carried the rest with it: a tight ratio within its
    move, or an EPS instance at its usual level (within RATIO_MOVED_TOGETHER) with EPS x shares of net income's
    sign."""
    if min_move is not None:
        return abs(off) < min_move
    if abs(off) > RATIO_MOVED_TOGETHER:
        return False
    eps, shares, income = (records[i].value for i in idx)
    return (eps * shares > 0) == (income > 0)


def _slipped(off: float, min_move: float | None) -> bool:
    """Whether a ratio's distance from its usual level is a slip: any move of min_move or more, or else a step of 10 or
    100 (RATIO_STEPS, within RATIO_TOLERANCE)."""
    if min_move is not None:
        return abs(off) >= min_move
    return abs(round(off)) in RATIO_STEPS and abs(off - round(off)) <= RATIO_TOLERANCE


def _confirmed(records: list[FundamentalFact]) -> set[int]:
    """Facts of statement identities and footnote tables that close exactly as reported (signs learned from the filing
    left out): a figure its own filing adds up around is not the one a ratio blames."""
    tables, _, statements, _ = _instances(records)
    return {k for inst in tables + statements if _exact(_contributions(records, inst)) for k, _ in inst}


def _ratio_blame(
    neighbours: _Neighbours,
    records: list[FundamentalFact],
    candidates: list[int],
    *,
    margin: float = NEAR_POWER,
    undecided: bool = True,
) -> set[int]:
    """The candidate that sits clearly farthest from its own history (by margin over the next one, every candidate
    having history); else all of them (a figure the filing's own figures contradict is not served), or none when
    ``undecided`` is false."""
    if len(candidates) == 1:
        return set(candidates)
    own = frozenset({records[candidates[0]].accession})
    found = sorted(((d, i) for i in candidates if (d := neighbours.distance(i, own)) is not None), reverse=True)
    if len(found) == len(candidates) and found[0][0] - found[1][0] > margin:
        return {found[0][1]}
    return set(candidates) if undecided else set()


def _decimal_repair(
    records: list[FundamentalFact],
    system: list[_Instance],
    broken: list[_Instance],
    unexplained: list[_Instance],
    *,
    learned: AbstractSet[_Instance],
    neighbours: _Neighbours,
) -> tuple[set[int], list[_Instance]]:
    """Broken relations no power-of-1000 rescale explains may be explained by a single fact typed a power of 10 or 100
    off (a slipped decimal, a column keyed in the wrong unit): rescaling it closes the relation exactly (FLIP_TOLERANCE)
    without breaking any relation of the system that closes exactly as reported. Of the facts whose rescale closes a
    relation, those that sit that far from their own history are held; with no history to decide, every one of them is
    held, as a figure the filing's own statements contradict is not served. Relations whose signs were learned from the
    filing are not repaired this way (a coincidence among their many lines is too likely). Returns the facts held and
    the relations still unexplained."""
    terms = sorted({k for inst in system for k, _ in inst})
    own = frozenset({records[terms[0]].accession})
    fixes = [
        (k, factor, fixed)
        for k in terms
        for factor in DECIMAL_FACTORS
        if (fixed := _rescale_fixes(records, system, broken, learned, k=k, factor=factor))
    ]
    held: set[int] = set()
    rest: list[_Instance] = []
    for inst in unexplained:
        candidates = [(k, factor) for k, factor, fixed in fixes if inst in fixed]
        if not candidates or inst in learned:  # signs learned from the filing adapt to it: no evidence of a slip
            rest.append(inst)
            continue
        off = {
            k
            for k, factor in candidates
            if (d := neighbours.distance(k, own)) is not None and abs(d - abs(math.log10(factor))) <= NEAR_POWER
        }
        held |= off or {k for k, _ in candidates}
    return held, rest


def _sign_repair(
    records: list[FundamentalFact],
    system: list[_Instance],
    broken: list[_Instance],
    unexplained: list[_Instance],
    *,
    learned: AbstractSet[_Instance],
    neighbours: _Neighbours,
) -> set[int]:
    """Broken relations no rescale explains may be explained by a single fact entered with the wrong sign: flipping it
    closes the relation exactly (FLIP_TOLERANCE) without breaking any relation of the system that closes exactly as
    reported (statement identities and footnote tables together, so a total that another identity confirms is never
    the one flipped). A relation that closes only loosely, or whose signs were learned from the filing itself (they
    adapt to a sign error carried through the whole filing), does not veto. The fact is held when its sign opposes
    most of its history, or when it is the only fact whose flip closes that relation; otherwise nothing is held
    (SIGN_UNDECIDED_HOLDS)."""
    terms = sorted({k for inst in system for k, _ in inst})
    own = frozenset({records[terms[0]].accession})
    flips = [(k, fixed) for k in terms if (fixed := _flip_fixes(records, system, broken, learned, k))]
    flipped: set[int] = set()
    for inst in unexplained:  # decided per broken relation: a system can join several periods' statements
        candidates = [k for k, fixed in flips if inst in fixed]
        against = {k for k in candidates if neighbours.sign_against_history(k, own)}
        if against:
            flipped |= against
        elif len(candidates) == 1:
            flipped.add(candidates[0])
        elif candidates and SIGN_UNDECIDED_HOLDS:
            flipped |= {k for k, _ in inst}
    return flipped


def _flip_fixes(
    records: list[FundamentalFact],
    system: list[_Instance],
    broken: list[_Instance],
    learned: AbstractSet[_Instance],
    k: int,
) -> list[_Instance]:
    """The broken relations that flipping fact k closes exactly (each needing both sides), or none if the flip breaks a
    fixed relation that closes exactly as reported."""
    return _rescale_fixes(records, system, broken, learned, k=k, factor=-1.0)


def _rescale_fixes(
    records: list[FundamentalFact],
    system: list[_Instance],
    broken: list[_Instance],
    learned: AbstractSet[_Instance],
    *,
    k: int,
    factor: float,
) -> list[_Instance]:
    """The broken relations that multiplying fact k by factor closes exactly (each needing both sides), or none if it
    breaks a fixed relation that closes exactly as reported (one whose signs were learned from the filing excepted)."""
    closed = []
    for inst in system:
        after = _contributions(records, inst, {k}, factor)
        if inst not in broken:
            vetoes = inst not in learned and _exact(_contributions(records, inst))
            if vetoes and not _balances(after):
                return []
        elif _exact(after) and _closes_with_both_sides(after, [j == k for j, _ in inst]):
            closed.append(inst)
    return closed


def _fixed(
    records: list[FundamentalFact],
    system: list[_Instance],
    broken: list[_Instance],
    group: set[int],
    factor: float,
    *,
    exact: bool = False,
) -> list[_Instance]:
    """The broken relations this rescale closes (each needing every term), or none if it breaks a closed one (a
    relation that closes exactly as reported must stay exact)."""
    closed = []
    for inst in system:
        contributions = _contributions(records, inst, group, factor)
        if inst not in broken:
            exact = _exact(_contributions(records, inst))
            if not (_exact(contributions) if exact else _balances(contributions)):
                return []
        elif _closes_with_both_sides(contributions, [k in group for k, _ in inst]) and (
            not exact or _exact(contributions)
        ):
            closed.append(inst)
    return closed


def _closes_with_both_sides(contributions: Sequence[float], rescaled: Sequence[bool]) -> bool:
    """The relation closes after the rescale, and needs both the rescaled terms and the others to do so: leaving either
    side out must leave a residual well beyond the repaired one (a rescale that only shrinks its terms into
    insignificance, or dwarfs the rest, proves nothing). A genuine line far smaller than the relation's largest term
    still counts when the repaired relation closes much more exactly with it than without it."""
    if not (_balances(contributions) and any(rescaled) and not all(rescaled)):
        return False
    residual = abs(sum(contributions))
    floor = 2 * residual + NEEDED_SHARE * max(abs(v) for v in contributions)
    without_group = abs(sum(0.0 if r else v for v, r in zip(contributions, rescaled, strict=True)))
    without_rest = abs(sum(v if r else 0.0 for v, r in zip(contributions, rescaled, strict=True)))
    return without_group > floor and without_rest > floor


def _blame(
    neighbours: _Neighbours, one: list[int], other: list[int], own: frozenset[str], margin: float = DECISIVE_MARGIN
) -> list[int] | None:
    """Which of two groups is mis-scaled, judged by how far each sits from its own earlier periods (as other filings
    report them; members with no history are left out of the mean). A group with no history at all is blamed when the
    other side sits well within its history (under 10^CONSISTENT_DISTANCE), and cleared when the other side is far."""
    a, b = _known_mean(neighbours, one, own), _known_mean(neighbours, other, own)
    if a is not None and b is not None:
        if abs(a - b) >= margin:
            return one if a > b else other
        return None
    if a is None and b is None:
        return None
    known, unknown, score = (one, other, a) if a is not None else (other, one, b)
    assert score is not None  # noqa: S101 - one side is known here
    if score < CONSISTENT_DISTANCE:
        return unknown
    if score > FLAG_DISTANCE:
        return known
    return None


def _known_mean(neighbours: _Neighbours, group: list[int], own: frozenset[str]) -> float | None:
    """Mean distance of a group from its history: other filings' neighbouring periods where they exist. A line no
    other filing reports falls back on its own filing's comparatives, but only as evidence against it (far from them):
    a row mis-scaled in every year agrees with itself, so agreement there vouches for nothing."""
    found: list[float] = []
    for i in group:
        d = neighbours.distance(i, own)
        if d is None and (d := neighbours.own_distance(i)) is not None and d <= FLAG_DISTANCE:
            d = None
        if d is not None:
            found.append(d)
    return statistics.mean(found) if found else None


def _exact(contributions: Sequence[float]) -> bool:
    """Signed terms that should sum to zero do, within FLIP_TOLERANCE of the largest term."""
    largest = max(abs(v) for v in contributions)
    return largest == 0 or abs(sum(contributions)) <= FLIP_TOLERANCE * largest


def _balances(contributions: Sequence[float]) -> bool:
    """Signed terms that should sum to zero do, within ADDITIVITY_TOLERANCE of the largest term."""
    largest = max(abs(v) for v in contributions)
    return largest == 0 or abs(sum(contributions)) <= ADDITIVITY_TOLERANCE * largest


def _fact_holds(records: list[FundamentalFact], distance: dict[int, float]) -> tuple[set[int], set[int]]:
    """Per fact: held when far beyond what its series ever does, flagged (recent filings only) when unusual."""
    spread: dict[_SeriesKey, list[float]] = {}
    for i, d in distance.items():
        f = records[i]
        spread.setdefault((f.concept, f.unit, _duration(f)), []).append(d)
    typical = {k: statistics.median(v) for k, v in spread.items()}
    recent = _recent_accessions(records)
    held: set[int] = set()
    flagged: set[int] = set()
    for i, d in distance.items():
        f = records[i]
        stable = typical[(f.concept, f.unit, _duration(f))] < STABLE_SPREAD
        if d > HOLD_DISTANCE or (d > FLAG_DISTANCE and stable and _scale_like(d, NEAR_POWER)):
            held.add(i)
        elif d > FLAG_DISTANCE and f.accession in recent:
            flagged.add(i)  # history is not re-flagged on every response: only the filings reports actually use
    return held, flagged


def _clear_pick(
    neighbours: _Neighbours,
    groups: Sequence[Sequence[int]],
    exclude: frozenset[str],
    *,
    nearest: bool,
    margin: float = DECISIVE_MARGIN,
) -> int | None:
    """Index of the group of facts clearly nearest (or furthest from) its neighbouring periods, by DECISIVE_MARGIN,
    judged without the disputing filings' own values; None when the neighbours do not decide."""
    scores = [neighbours.mean_distance(group, exclude) for group in groups]
    known = [d for d in scores if d is not None]
    if len(known) < len(scores):
        return None
    order = sorted(range(len(groups)), key=lambda g: known[g] if nearest else -known[g])
    if len(order) == 1 or abs(known[order[1]] - known[order[0]]) >= margin:
        return order[0]
    return None


def _majority(records: list[FundamentalFact], groups: Sequence[Sequence[int]]) -> int | None:
    """The group reported by two or more filings when every other group comes from a single filing: one filing's
    error, not a restatement that several filings carry."""
    counts = [len({records[i].accession for i in g}) for g in groups]
    best = max(range(len(groups)), key=lambda g: counts[g])
    if counts[best] >= 2 and all(c == 1 for g, c in enumerate(counts) if g != best):
        return best
    return None


def _sign_disagreements(
    records: list[FundamentalFact], by_period: dict[_PeriodKey, list[int]], neighbours: _Neighbours
) -> set[int]:
    """Periods filed more than once where filings report the same amount with opposite signs: the side that a single
    filing reports against two or more, or else the side whose sign is the opposite of the series' neighbouring periods
    (other filings), is held; when neither decides, both are."""
    held: set[int] = set()
    for (concept, *_), idx in by_period.items():
        if concept not in SIGN_CHECKED or len({records[i].accession for i in idx}) < 2:
            continue
        positive = [i for i in idx if records[i].value > 0]
        negative = [i for i in idx if records[i].value < 0]
        if not positive or not negative:
            continue
        a = statistics.median(records[i].value for i in positive)
        b = statistics.median(records[i].value for i in negative)
        if abs(a + b) > ADDITIVITY_TOLERANCE * max(abs(a), abs(b)):
            continue  # a restatement, not the same amount with its sign flipped
        groups = [positive, negative]
        pick = _majority(records, groups)
        if pick is not None:
            held.update(groups[1 - pick])
            continue
        exclude = frozenset(records[i].accession for i in idx)
        against = [all(neighbours.sign_against_history(i, exclude) for i in g) for g in groups]
        if against.count(True) == 1:
            held.update(groups[against.index(True)])
        elif SIGN_UNDECIDED_HOLDS:
            held.update(idx)
    return held


def _filing_disagreements(
    records: list[FundamentalFact],
    logs: list[float | None],
    by_period: dict[_PeriodKey, list[int]],
    neighbours: _Neighbours,
) -> set[int]:
    """Periods filed more than once: filings a power of 1000 from the reference filing (the one closest to its
    independent neighbours), or for amounts exactly 10 or 100 from it, are held. When the neighbours do not clearly
    side with one filing, the disagreeing filings' facts of that concept are all held (a guess could pick the wrong
    scale). A filing is held whole when most of everything it shares with other filings (not only the disputed
    periods) is a power of 1000 off."""
    held: set[int] = set()
    off_by_accession: dict[str, list[bool]] = {}
    ambiguous: set[tuple[str, str, str]] = set()
    for idx in by_period.values():
        accessions = frozenset(records[i].accession for i in idx)
        if len(accessions) < 2:
            continue
        values = [v for i in idx if (v := logs[i]) is not None]
        apart = _decimal_apart if _exact_amounts(records, idx) else _scale_like
        if not any(apart(a - b) for a in values for b in values):
            for i in idx:  # filings agree up to restatements: this period counts for every filing as "on scale"
                off_by_accession.setdefault(records[i].accession, []).append(False)
            continue
        # Group the facts by scale; the group clearly nearest the neighbouring periods is kept. Filings only 10 or 100
        # apart are grouped and told apart by half that step (a power of 1000 by DECISIVE_MARGIN).
        decimal = not any(_scale_like(a - b) for a in values for b in values)
        width = NEAR_POWER if decimal else GROUP_WIDTH
        groups: list[list[int]] = []
        for i in idx:
            log_i = logs[i]
            group = next((g for g in groups if (v := logs[g[0]]) is not None and log_i is not None
                          and abs(log_i - v) < width), None)  # fmt: skip
            if group is None:
                groups.append([i])
            else:
                group.append(i)
        keep = _clear_pick(
            neighbours, groups, accessions, nearest=True, margin=NEAR_POWER if decimal else DECISIVE_MARGIN
        )
        if keep is None:
            keep = _majority(records, groups)
        if keep is None:
            ambiguous.update((records[i].concept, records[i].unit, records[i].accession) for i in idx)
            continue
        keep_log = statistics.median(v for i in groups[keep] if (v := logs[i]) is not None)
        wrong = [i for i in idx if (v := logs[i]) is not None and apart(v - keep_log)]
        held.update(wrong)
        for i in idx:
            off_by_accession.setdefault(records[i].accession, []).append(i in wrong)
    held.update(i for i, f in enumerate(records) if (f.concept, f.unit, f.accession) in ambiguous)
    bad_filings = {
        acc for acc, offs in off_by_accession.items() if sum(offs) >= 3 and sum(offs) / len(offs) >= FILING_SCALE_SHARE
    }
    held.update(i for i, f in enumerate(records) if f.accession in bad_filings)
    return held


def _additivity_errors(records: list[FundamentalFact], neighbours: _Neighbours) -> set[int]:
    """Currency flows add up across periods: a fact for a period equals the facts for its two consecutive parts
    (year-to-date = earlier year-to-date + latest quarter). The parts usually come from different filings, so a
    mis-scaled filing breaks the sum even when the newest values have no other filing to be compared with."""
    spans: dict[tuple[str, str, date, date], list[int]] = {}
    for i, f in enumerate(records):
        if f.period_start is not None and _CURRENCY.match(f.unit):
            spans.setdefault((f.concept, f.unit, f.period_start, f.period_end), []).append(i)
    starts: dict[tuple[str, str, date], list[date]] = {}
    for concept, unit, start, end in spans:
        starts.setdefault((concept, unit, end), []).append(start)
    held: set[int] = set()
    for (concept, unit, start, end), whole in spans.items():
        for split in starts[(concept, unit, end)]:
            first = spans.get((concept, unit, start, split - timedelta(days=1)))
            if split > start and first:
                for combo in itertools.product(whole, first, spans[(concept, unit, split, end)]):
                    held |= _misscaled_in(records, combo, neighbours) or _one_fact_slipped(records, combo, neighbours)
    return held


def _one_fact_slipped(records: list[FundamentalFact], combo: tuple[int, ...], neighbours: _Neighbours) -> set[int]:
    """One fact of a ``whole = first + second`` sum keyed 10x or 100x off (or a tenth, a hundredth) or with its sign
    reversed, on its own: its filing's other term of the sum is genuine, so rescaling the whole filing cannot repair
    it (a third quarter x10 beside its own genuine nine months: 32,893 + 18,085 = 50,978 at MRK). Rescaling (or
    flipping) that one fact makes the sum hold exactly, and it sits that step from its history (or, flipped, opposes
    its history in sign) while no other single fact does: that fact is held."""
    values = [records[i].value for i in combo]
    if _adds_up(values) or not _precise(values):
        return set()
    found: list[int] = []
    for pos, i in enumerate(combo):
        own = frozenset({records[i].accession})
        for factor in (*DECIMAL_FACTORS, -1.0):
            scaled = [v * factor if k == pos else v for k, v in enumerate(values)]
            whole, first, second = scaled
            exact = abs(whole - first - second) <= FLIP_TOLERANCE * min(abs(whole), abs(first), abs(second))
            if not (exact and _adds_up_with_every_term(scaled)):
                continue
            if factor < 0:
                fits = records[i].concept in SIGN_CHECKED and neighbours.sign_against_history(i, own)
            else:
                fits = _toward(neighbours, [i], -math.log10(factor))
            if fits:
                found.append(i)
    return set(found) if len(found) == 1 else set()


def _prefix_errors(records: list[FundamentalFact], logs: list[float | None], neighbours: _Neighbours) -> set[int]:
    """Year-to-date facts against the same year's previous year-to-date (same start, earlier end; the full year
    against its nine months). Their ratio follows the business (a full year is usually about 4/3 of nine months) and
    is checked against the ratio the concept shows in other years, so the newest annual figure is checked against
    numbers from the same year rather than against years-old annual values only."""
    spans: dict[tuple[str, str, date, date], list[int]] = {}
    for i, f in enumerate(records):
        if f.period_start is not None and logs[i] is not None:
            spans.setdefault((f.concept, f.unit, f.period_start, f.period_end), []).append(i)
    ends: dict[tuple[str, str, date], list[date]] = {}
    for concept, unit, start, end in spans:
        ends.setdefault((concept, unit, start), []).append(end)
    chain: list[tuple[tuple[str, str, date, date], tuple[str, str, date, date]]] = []
    history: dict[tuple[str, str, int, int], list[tuple[date, float]]] = {}
    for (concept, unit, start), dates in ends.items():
        dates.sort()
        for shorter, longer in itertools.pairwise(dates):
            whole, part = (concept, unit, start, longer), (concept, unit, start, shorter)
            chain.append((whole, part))
            key = (concept, unit, _quarters(start, longer), _quarters(start, shorter))
            ratio = statistics.median(_known(logs, spans[whole])) - statistics.median(_known(logs, spans[part]))
            history.setdefault(key, []).append((start, ratio))
    held: set[int] = set()
    for whole, part in chain:
        concept, unit, start, longer = whole
        others = [
            r for s, r in history[(concept, unit, _quarters(start, longer), _quarters(start, part[3]))] if s != start
        ]
        if len(others) < PREFIX_HISTORY:
            continue
        expected = statistics.median(others)
        if statistics.median(abs(r - expected) for r in others) > PREFIX_SPREAD:
            continue  # the ratio swings from year to year (e.g. financing flows): no usual ratio to judge by
        for i in spans[whole]:
            prefix = [k for k in spans[part] if records[k].accession != records[i].accession]
            log_i = logs[i]
            if not prefix or log_i is None:
                continue  # one filing alone cannot show its own scale error
            off = log_i - statistics.median(_known(logs, prefix)) - expected
            if abs(off) > FLAG_DISTANCE and _scale_like(off, NEAR_POWER):
                exclude = frozenset({records[i].accession, *(records[k].accession for k in prefix)})
                # the prefix is judged as a "whole" in its own pair; here only this fact can be held, unless the
                # neighbours clearly blame the prefix
                if _clear_pick(neighbours, [[i], prefix], exclude, nearest=False) != 1:
                    held.add(i)
    return held


def _quarters(start: date, end: date) -> int:
    return round((end - start).days / 91)


def _known(logs: list[float | None], idx: Sequence[int]) -> list[float]:
    return [v for i in idx if (v := logs[i]) is not None]


def _adds_up(values: Sequence[float]) -> bool:
    whole, first, second = values
    return abs(whole - first - second) <= ADDITIVITY_TOLERANCE * max(abs(v) for v in values)


def _adds_up_with_every_term(values: Sequence[float]) -> bool:
    """The sum holds and needs all three terms: rescaling one term into insignificance proves nothing."""
    return _adds_up(values) and not any(
        _adds_up([0.0 if j == k else v for j, v in enumerate(values)]) for k in range(3)
    )


def _sign_flipped_in(records: list[FundamentalFact], combo: tuple[int, ...], neighbours: _Neighbours) -> set[int]:
    """The facts of one ``whole = first + second`` sum that one filing's sign error explains: flipping that filing's
    facts makes the sum hold. The filing whose facts oppose the sign of their neighbouring periods (in other filings)
    is held; when that does not decide, every candidate is (nothing else here can tell a restatement of sign)."""
    if records[combo[0]].concept not in SIGN_CHECKED:
        return set()
    values = [records[i].value for i in combo]
    accessions = frozenset(records[i].accession for i in combo)
    fixes: list[list[int]] = []
    for acc in sorted(accessions):
        flipped = [-v if records[i].accession == acc else v for i, v in zip(combo, values, strict=True)]
        whole, first, second = flipped
        if _adds_up_with_every_term(flipped) and _exact([whole, -first, -second]):
            fixes.append([i for i in combo if records[i].accession == acc])
    if not fixes:
        return set()  # neither a scale nor a sign error (e.g. a restatement): left to the other checks
    against = [all(neighbours.sign_against_history(i, accessions) for i in part) for part in fixes]
    if against.count(True) == 1:
        return set(fixes[against.index(True)])
    return {i for part in fixes for i in part} if SIGN_UNDECIDED_HOLDS else set()


def _toward(neighbours: _Neighbours, facts: Sequence[int], step: float) -> bool:
    """The facts' median step from their history lies on the side of ``step`` (all of them having history)."""
    steps = [d for i in facts if (d := neighbours.level_step(i)) is not None]
    return len(steps) == len(facts) and statistics.median(steps) * step > 0


def _precise(values: Sequence[float]) -> bool:
    """Every value carries PRECISE_DIGITS significant digits beyond the unit all of them are rounded to."""
    whole = [round(abs(v)) for v in values]
    if not all(whole):
        return False
    unit = 1
    while all(w % (unit * 10) == 0 for w in whole):
        unit *= 10
    return min(whole) >= unit * int(10 ** (PRECISE_DIGITS - 1))


def _decimal_misscaled_in(records: list[FundamentalFact], combo: tuple[int, ...], neighbours: _Neighbours) -> set[int]:
    """The facts of one ``whole = first + second`` sum that one filing keyed 10x or 100x off (or a tenth or a
    hundredth) explains: rescaling that filing's facts makes the sum hold exactly (within FLIP_TOLERANCE of its smallest
    term: a restated half-year a tenth of which nearly matches two quarters that offset, BRK 2022 OCI, is no slip), they
    sit about that
    step from their history (within 10^NEAR_POWER) and the other filing's facts do not. A second quarter's statement
    keyed in the wrong unit breaks its half-year against the first quarter's genuine filing. Figures of under
    PRECISE_DIGITS significant digits are left out: rounded to the filing's unit, a few millions add up after such a
    rescale by chance (GE's NCI share of OCI, $5M and $10M)."""
    values = [records[i].value for i in combo]
    if not _precise(values):
        return set()
    accessions = sorted({records[i].accession for i in combo})
    found: set[int] = set()
    for acc in accessions:
        part = [i for i in combo if records[i].accession == acc]
        rest = [i for i in combo if records[i].accession != acc]
        for factor in DECIMAL_FACTORS:
            scaled = [v * factor if records[i].accession == acc else v for i, v in zip(combo, values, strict=True)]
            whole, first, second = scaled
            if (
                _adds_up_with_every_term(scaled)
                and abs(whole - first - second) <= FLIP_TOLERANCE * min(abs(whole), abs(first), abs(second))
                and _toward(neighbours, part, -math.log10(factor))
                and not _all_off_by(neighbours, records, rest, factor)
            ):
                found.update(part)
    return found


def _misscaled_in(records: list[FundamentalFact], combo: tuple[int, ...], neighbours: _Neighbours) -> set[int]:
    """The facts of one ``whole = first + second`` sum that a power-of-1000 scale error in one filing explains."""
    values = [records[i].value for i in combo]
    accessions = frozenset(records[i].accession for i in combo)
    if len(accessions) < 2 or _adds_up(values):
        return set()  # one filing alone cannot show its own scale error; a sum that adds up shows none
    fixes: list[list[int]] = []
    for acc in sorted(accessions):
        part = [i for i in combo if records[i].accession == acc]
        for k in (-2, -1, 1, 2):
            scaled = [v * 1000.0**k if records[i].accession == acc else v for i, v in zip(combo, values, strict=True)]
            if _adds_up_with_every_term(scaled):
                fixes.append(part)
    if not fixes:
        return _decimal_misscaled_in(records, combo, neighbours) or _sign_flipped_in(records, combo, neighbours)
    # Scaling one filing up is the same as scaling the other down: the side far from its neighbouring periods is the
    # mis-scaled one. Without a clear answer every candidate is held (a guess could serve the wrong scale).
    wrong = _clear_pick(neighbours, fixes, accessions, nearest=False)
    return set(fixes[wrong]) if wrong is not None else {i for part in fixes for i in part}
