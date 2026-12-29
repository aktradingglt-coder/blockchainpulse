# P1 seed catalogue

This is the fixed catalogue of seeded bad data that P1 exit criterion 2 ("QA checks catch seeded bad data") is judged
against (D-038). It has two parts:

- **Caught**: every seed class found in P1 review rounds 1–34 that the QA now holds or refuses. Each row names the
  test that seeds it through the real adapter path (or the check's own helper) and asserts the outcome. Every test
  listed runs in CI; `packages/data/tests/test_seed_catalogue.py` fails if a listed test is missing or if a test in
  `test_hardening.py` is not listed.
- **Stated limits**: seed classes the QA does not catch, each with why no safe check exists yet and the decision that
  records it. A finding in one of these classes is known, not new.

How a review uses it (D-038): run the suite; reproduce any caught seed through the real fetch path; check that clean
data stays clean (the recorded cassettes, and the SEC clean baseline on the 45 calibration and out-of-sample filers);
check that each stated limit is documented. A new finding outside both parts is a major. It is fixed and added here
under Caught, or, when a measurement shows no safe check exists, added under Stated limits with that measurement.

## Caught

### Generic quality checks (every source)

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Clean series passes. | `test_clean_series_passes` (test_quality.py) |
| Seeded duplicate and out of order block. | `test_seeded_duplicate_and_out_of_order_block` (test_quality.py) |
| Seeded ohlc violation and negative volume block. | `test_seeded_ohlc_violation_and_negative_volume_block` (test_quality.py) |
| Seeded spike is quarantined not deleted. | `test_seeded_spike_is_quarantined_not_deleted` (test_quality.py) |
| Genuine jump is kept and flagged. | `test_genuine_jump_is_kept_and_flagged` (test_quality.py) |
| Seeded stale feed blocks while market open. | `test_seeded_stale_feed_blocks_while_market_open` (test_quality.py) |
| Seeded calendar gaps. | `test_seeded_calendar_gaps` (test_quality.py) |
| Gaps respect holidays and weekday calendar. | `test_gaps_respect_holidays_and_weekday_calendar` (test_quality.py) |
| Cross source reconciliation. | `test_cross_source_reconciliation` (test_quality.py) |
| Seeded unadjusted split blocks unless recorded. | `test_seeded_unadjusted_split_blocks_unless_recorded` (test_quality.py) |
| A genuine -33% day matches the 3:2 ratio; with no corporate-actions feed it is flagged, not blocking. | `test_split_like_jump_only_warns_without_a_corporate_actions_source` (test_quality.py) |
| Schema rejections block. | `test_schema_rejections_block` (test_quality.py) |
| Series checks. | `test_series_checks` (test_quality.py) |
| Crude stocks of 4.2 trillion or -5 thousand barrels never reach a report. | `test_seeded_impossible_inventory_value_is_quarantined` (test_quality.py) |
| Seeded reverting macro outlier is quarantined. | `test_seeded_reverting_macro_outlier_is_quarantined` (test_quality.py) |
| A record jump in an official release (e.g. | `test_extreme_latest_macro_release_is_kept_and_flagged` (test_quality.py) |
| Value range helper. | `test_value_range_helper` (test_quality.py) |
| Provider order and cadence. | `test_provider_order_and_cadence` (test_quality.py) |
| Positioning balance check. | `test_positioning_balance_check` (test_quality.py) |
| Robust z helpers. | `test_robust_z_helpers` (test_quality.py) |
| Seeded bad prints anywhere are quarantined. | `test_seeded_bad_prints_anywhere_are_quarantined` (test_quality.py) |
| An extreme move on the last bars cannot be told from a bad print until more bars confirm it. | `test_latest_level_shift_is_held_until_confirmed` (test_quality.py) |

### SEC EDGAR company facts and filings

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Sec non finite fact blocks and wrong company blocks. | `test_sec_non_finite_fact_blocks_and_wrong_company_blocks` (test_hardening.py) |
| Sec future dated filing is rejected. | `test_sec_future_dated_filing_is_rejected` (test_hardening.py) |
| Fundamental fact schema refuses nan. | `test_fundamental_fact_schema_refuses_nan` (test_hardening.py) |
| Sec fact filed before period end and missing cik. | `test_sec_fact_filed_before_period_end_and_missing_cik` (test_hardening.py) |
| Sec scale error against another filing is quarantined. | `test_sec_scale_error_against_another_filing_is_quarantined` (test_hardening.py) |
| The rules are calibrated on real data: | `test_sec_real_facts_trip_no_scale_quarantine` (test_hardening.py) |
| The newest quarter exists in one filing only: | `test_scale_error_in_the_newest_quarter_is_held` (test_hardening.py) |
| Values rounded to millions (2 != 1 + 2) and reclassified halves do not add up, but no power of 1000 explains them: | `test_rounded_or_restated_sums_are_not_scale_errors` (test_hardening.py) |
| H1 = Q1 + Q2 fails with the newest filing at /1000. | `test_scale_error_found_by_a_sum_is_pinned_on_the_side_far_from_its_neighbours` (test_hardening.py) |
| Every fact of the newest 10-Q x1000: | `test_a_mis_scaled_filing_is_held_whole` (test_hardening.py) |
| Never serve the x1000 copy: | `test_undecidable_scale_disagreement_holds_both_filings` (test_hardening.py) |
| Sec wrong shape is an outage and undated facts are set aside. | `test_sec_wrong_shape_is_an_outage_and_undated_facts_are_set_aside` (test_hardening.py) |
| The full year exists in the 10-K only, and annual neighbours are years apart: | `test_newest_10k_scale_error_is_held_against_the_same_years_nine_months` (test_hardening.py) |
| Only the current-period column of the newest 10-Q is mis-scaled (comparatives intact): | `test_a_mis_scaled_column_is_held_whole` (test_hardening.py) |
| Empty sec ticker map is an outage. | `test_empty_sec_ticker_map_is_an_outage` (test_hardening.py) |
| x1e6 lands at 10^4-10^5 times total assets in the same response: | `test_values_beyond_the_companys_total_assets_are_held` (test_hardening.py) |
| Off balance sheet amounts may exceed total assets. | `test_off_balance_sheet_amounts_may_exceed_total_assets` (test_hardening.py) |
| PP&E moves smoothly (largest clean step 10^0.4); /1000 in the newest 10-K is at least flagged. | `test_a_balance_that_jumps_by_orders_of_magnitude_is_flagged` (test_hardening.py) |
| Sec ticker map with no usable rows is an outage. | `test_sec_ticker_map_with_no_usable_rows_is_an_outage` (test_hardening.py) |
| The previous 10-Q's whole column /1000 is held, and must not shrink the total-assets yardstick: | `test_a_mis_scaled_older_filing_never_withholds_the_newest_figures` (test_hardening.py) |
| total = current + deferred = federal + state + foreign: | `test_tax_lines_that_break_their_identities_are_held` (test_hardening.py) |
| A flagged fact ten times total assets is held. | `test_a_flagged_fact_ten_times_total_assets_is_held` (test_hardening.py) |
| Small filers and cumulative equity are not bounded by assets. | `test_small_filers_and_cumulative_equity_are_not_bounded_by_assets` (test_hardening.py) |
| Ticker rows without a ticker and truncated maps are refused. | `test_ticker_rows_without_a_ticker_and_truncated_maps_are_refused` (test_hardening.py) |
| The research-credit line of the rate reconciliation has no other filing to compare with, but the same 10-K reports 2023 and 2024 beside it (2.196B, 2.644B): | `test_a_newest_10k_line_off_its_own_comparatives_is_held` (test_hardening.py) |
| Sga statutory tax and goodwill change relations find a lone scale error. | `test_sga_statutory_tax_and_goodwill_change_relations_find_a_lone_scale_error` (test_hardening.py) |
| Four mis-scaled debt-table cells in a filing that agrees with its peers on everything else (Tesla's FY2016 10-K): | `test_a_few_disputed_facts_never_hold_a_whole_filing` (test_hardening.py) |
| The newest 10-Q (filed 2026-07-31) is held whole: | `test_figures_superseded_by_a_held_filing_turn_stale_a_week_after_it` (test_hardening.py) |
| total tax = statutory + state + other - credits, closing in 2023 and 2024 of the same 10-K. | `test_a_proven_rate_reconciliation_pins_a_lone_mis_scaled_line` (test_hardening.py) |
| Financing cash flow swings too much for its history to judge, but cash change = operating + investing + financing + FX effect in the same 10-K, and only a rescale of financing closes it. | `test_a_cash_flow_section_total_off_the_change_in_cash_is_held` (test_hardening.py) |
| Unrecognized tax benefits: | `test_a_rollforward_with_filer_specific_signs_is_learned_from_its_other_years` (test_hardening.py) |
| Only the June-quarter column of the newest 10-Q is mis-scaled; its comparatives are fine and may be served, but the latest figures shown are April's, so on 2026-08-09 they are stale. | `test_a_newest_filing_whose_current_column_is_held_does_not_make_old_figures_current` (test_hardening.py) |
| Size bounds are tiered by kind. | `test_size_bounds_are_tiered_by_kind` (test_hardening.py) |
| Off balance and cumulative equity figures are not bounded by assets. | `test_off_balance_and_cumulative_equity_figures_are_not_bounded_by_assets` (test_hardening.py) |
| A filer's figures from decades ago (a hundredth of today's) never make a recent figure look mis-scaled. | `test_neighbouring_periods_are_drawn_from_five_years_around_a_fact` (test_hardening.py) |
| A ticker mapped to two registrants is left out with a warning. | `test_a_ticker_mapped_to_two_registrants_is_left_out_with_a_warning` (test_hardening.py) |
| The June column of the newest 10-Q is mis-scaled. | `test_a_later_dated_footnote_fact_or_a_cover_only_amendment_does_not_hide_a_held_column` (test_hardening.py) |
| The current column is the period a filing reports most. | `test_the_current_column_is_the_period_a_filing_reports_most` (test_hardening.py) |
| Changes oci and cash flow lines have tighter size bounds. | `test_changes_oci_and_cash_flow_lines_have_tighter_size_bounds` (test_hardening.py) |
| Impossible negatives in the newest filing are held. | `test_impossible_negatives_in_the_newest_filing_are_held` (test_hardening.py) |
| Income tax = current + deferred. | `test_a_sign_error_that_breaks_an_identity_is_held_against_its_history` (test_hardening.py) |
| An unrecognized-tax-benefit rollforward whose settlements line is tiny next to the balance in 2023 and 2024 closes those years with either sign; only the true sign leaves no residual. | `test_learned_signs_prefer_the_assignment_that_closes_exactly` (test_hardening.py) |
| Apple's FY2025 UTB rollforward: | `test_a_small_genuine_line_still_pins_a_mis_scaled_cell` (test_hardening.py) |
| FY2025 income-tax expense x1000 ($19T) is held when only that concept is asked for: | `test_a_concepts_filter_does_not_bypass_the_checks` (test_hardening.py) |
| Amazon last tagged SalesRevenueNet in 2018: | `test_a_filtered_request_for_a_concept_no_longer_reported_is_not_fresh` (test_hardening.py) |
| A filer with one earlier filing: | `test_a_young_filers_mis_scaled_current_column_is_held` (test_hardening.py) |
| A flipped net income row breaks the half year sum and is held. | `test_a_flipped_net_income_row_breaks_the_half_year_sum_and_is_held` (test_hardening.py) |
| Amazon's FY2014 10-K reports its 2013-14 quarterly tax expense with the opposite sign to every other filing of the same quarters: | `test_a_filing_that_flips_the_sign_of_reported_periods_is_held` (test_hardening.py) |
| A 10-K has no half-year sum; comprehensive income = net income + OCI (77,670 + 28,264 = 105,934) catches it. | `test_a_flipped_annual_net_income_breaks_comprehensive_income_and_is_held` (test_hardening.py) |
| A flipped headline total that breaks a statement identity is held. | `test_a_flipped_headline_total_that_breaks_a_statement_identity_is_held` (test_hardening.py) |
| XOM: | `test_a_loosely_closing_relation_does_not_veto_an_exact_sign_repair` (test_hardening.py) |
| A banks flipped revenue breaks interest plus noninterest income. | `test_a_banks_flipped_revenue_breaks_interest_plus_noninterest_income` (test_hardening.py) |
| The sign error carried through every column of the 10-K: | `test_a_tax_total_flipped_through_a_whole_10k_is_held` (test_hardening.py) |
| liabilities and equity = liabilities + equity (+ temporary equity, the parent's and the redeemable NCI apart). | `test_a_flipped_total_equity_breaks_liabilities_plus_equity_and_is_held` (test_hardening.py) |
| AMZN tags no total liabilities, but equity = common stock + paid-in capital - treasury stock + AOCI + retained earnings (0.113 + 149.619 - 7.837 + 66.287 + 343.438 = 551.620, $B) catches a flipped tot | `test_a_flipped_equity_breaks_its_components_even_without_total_liabilities` (test_hardening.py) |
| No calibration filer tags AOCI with the opposite sign (that convention closes 1 clean instance of 1,741), so it no longer vetoes the repair: | `test_a_flipped_aoci_breaks_the_equity_components_and_is_held` (test_hardening.py) |
| TTM net income = FY2025 + H1-2026 - H1-2025 (77,670 + 92,902 - 35,291 = 135,281, $M), all in the response. | `test_a_flipped_trailing_twelve_month_cell_is_held` (test_hardening.py) |
| XOM tags no-par common stock including paid-in capital as common stock alone: | `test_equity_components_hold_for_a_filer_without_a_paid_in_capital_line` (test_hardening.py) |
| Cost of revenue and common stock cannot be negative. | `test_cost_of_revenue_and_common_stock_cannot_be_negative` (test_hardening.py) |
| A bank that tags its total as net revenue: | `test_a_flipped_bank_income_statement_line_is_held` (test_hardening.py) |
| Without a ProfitLoss line, comprehensive income including NCI = net income + the NCI's share + the parent's and the NCI's OCI. | `test_comprehensive_income_including_nci_is_checked_from_its_parts` (test_hardening.py) |
| Noninterest expense cannot be negative. | `test_noninterest_expense_cannot_be_negative` (test_hardening.py) |
| Net interest income = interest income - interest expense closes exactly at every bank, so a flipped gross interest line (or the net) is held. | `test_a_banks_flipped_interest_line_breaks_net_interest_income` (test_hardening.py) |
| JPM tags preferred stock including its paid-in capital under its own tag: | `test_equity_components_count_preferred_stock_tagged_with_its_paid_in_capital` (test_hardening.py) |
| A 10-K that flips its whole equity row restates earlier year-ends with the opposite sign to the filings that reported them: | `test_an_equity_balance_reported_with_the_opposite_sign_by_a_later_filing_is_held` (test_hardening.py) |
| A banks interest income cannot be negative. | `test_a_banks_interest_income_cannot_be_negative` (test_hardening.py) |
| Where the filer also tags continuing operations including the NCI (C, GE, MMM), the parent's line is in no pre-tax identity; net income = continuing + discontinued operations and continuing including  | `test_a_flipped_parent_income_from_continuing_operations_is_held` (test_hardening.py) |
| Since CECL, C tags its loans' provision as their credit-loss expense: | `test_a_flipped_net_interest_income_after_a_cecl_era_provision_is_held` (test_hardening.py) |
| A linear perpetual's quote volume is its contract volume x the 24h VWAP, an inverse one's is its contract volume; a contract volume off by any factor breaks that and is quarantined, while the clean ti | `test_a_mis_scaled_24h_volume_breaks_the_quote_volume_and_is_quarantined` (test_hardening.py) |
| Revenue - costs = pre-tax income closes exactly; a revenue typed 10x or 100x off breaks it, no power-of-1000 rescale or sign flip repairs it, and rescaling the one fact by its slip does: | `test_a_slipped_decimal_that_breaks_an_exact_identity_is_held` (test_hardening.py) |
| EPS x weighted shares = net income at the filer's own level (stock splits move EPS and shares together); a product a power of 10 or 100 from that level holds the term that sits that far from its own h | `test_eps_or_shares_a_decimal_off_net_income_is_held` (test_hardening.py) |
| EPS of a few dimes, slipped a decimal to a few cents (or to dollars), is still held: | `test_a_small_eps_a_decimal_off_net_income_is_held` (test_hardening.py) |
| A 10-for-1 split in the newest year: | `test_a_stock_split_moves_eps_and_shares_together_and_holds_nothing` (test_hardening.py) |
| A bank whose preferred dividends take nearly all of a lean year's net income (as at BAC in 2011, $0.01 a share on $1.4bn): | `test_eps_is_weighed_against_income_to_common_stock_where_tagged` (test_hardening.py) |
| Diluted EPS a tenth of its value in a year whose genuine income statement grew 10^0.6 (as AMZN's 2026 income sits 10^0.5-0.7 above its history): | `test_one_eps_slipped_beside_a_fast_growers_genuine_statement_is_held_not_the_statement` (test_hardening.py) |
| Net income and EPS keyed in the same wrong unit beside a genuine income to common stock (GOOGL 2026, a tenth of their value beside $174.7B to common), where the relation passes have already held net i | `test_eps_slipped_with_a_held_net_income_is_weighed_against_it_not_income_to_common` (test_hardening.py) |
| Cash is nearly all of cash including restricted cash (under either total's tag); cash a power of 10 off that share is held, even where restricted cash has grown to a third of the total in the newest p | `test_cash_a_decimal_off_cash_including_restricted_cash_is_held` (test_hardening.py) |
| Assets and liabilities-and-equity a decimal off together still equal each other, but each breaks its own statement identity (current + noncurrent assets; liabilities + equity): | `test_totals_slipped_a_decimal_together_are_held` (test_hardening.py) |
| Net income a decimal off breaks pre-tax income - tax = net income and is held; EPS slipped with it still matches it, and so moved with it: | `test_net_income_and_eps_slipped_together_are_both_held` (test_hardening.py) |
| Every currency fact of the newest column 10x or 100x off its history (the statement keyed in the wrong unit, so its identities still close): | `test_a_column_keyed_a_decimal_off_is_held_whole` (test_hardening.py) |
| With no total liabilities or noncurrent assets tagged (as Amazon), assets and liabilities-and-equity slipped together equal each other and break no identity; but current assets now exceed twice the to | `test_twin_totals_a_decimal_off_their_own_part_are_held` (test_hardening.py) |
| Cost of revenue is a never-negative part of costs and expenses; ten times over it, the cost is held. | `test_a_cost_of_revenue_a_decimal_over_its_total_is_held` (test_hardening.py) |
| Net income and both EPS a decimal off: | `test_net_income_and_both_eps_slipped_together_are_all_held` (test_hardening.py) |
| The newest year's flows 10x off while its balances are genuine: | `test_flows_keyed_a_decimal_off_beside_genuine_balances_are_held` (test_hardening.py) |
| A fast grower's genuine flows already sit 10^0.4 above their neighbours, so a statement keyed 10x off misses the tight column rule; but EPS x shares no longer matches net income (whose identity still  | `test_a_fast_growers_statement_keyed_a_decimal_off_is_held_by_its_eps` (test_hardening.py) |
| The income statement keyed 10x or 100x off while the rest of its flow column (footnotes) is genuine: | `test_an_income_statement_slipped_inside_a_genuine_column_is_held_not_its_eps` (test_hardening.py) |
| The newest cash-flow statement 10x off, or with every sign reversed, while the balance sheet is genuine: | `test_a_cash_flow_statement_slipped_or_flipped_against_genuine_cash_balances_is_held` (test_hardening.py) |
| The same slip where the filer leaves a discontinued-operations flow untagged, so the statement's own identity breaks every year and no statement forms around the change in cash (MMM 2026). | `test_a_cash_flow_statement_whose_own_identity_never_closes_is_held_by_its_cash_balances` (test_hardening.py) |
| The newest income statement keyed with every sign reversed (as seeded on XOM's 2026 first quarter): | `test_an_income_statement_with_every_sign_reversed_is_held_through_its_negative_revenue` (test_hardening.py) |
| The same slip in a filing from before ASU 2016-18, whose change in cash runs between cash and cash equivalents alone (GOOGL's 2019 first quarter, operating cash flow $1.2B against a genuine $12.0B): | `test_a_cash_flow_statement_tagged_before_restricted_cash_joined_it_is_held_by_its_cash_balances` (test_hardening.py) |
| Pre-tax income = operating income + non-operating income closes exactly (MSFT FY2026: | `test_non_operating_income_off_its_pre_tax_relation_is_held` (test_hardening.py) |
| The newest filing's comparative cell for last year 10x or /10 off the figure last year's own filing reported for the same period (AAPL equity at 2025-06-28 served at $658.3B): | `test_a_comparative_amount_exactly_ten_times_its_original_filing_is_held` (test_hardening.py) |
| Cash, assets, liabilities, payables and receivables ÷10 together (GOOGL 2026 seeded so: | `test_a_balance_sheet_slipped_beside_its_genuine_cash_total_is_held_whole` (test_hardening.py) |
| Profit and net income x10 together beside a genuine NCI share of 0.2% (MMM 2026 seeded so): | `test_net_income_and_profit_slipped_beside_a_small_genuine_nci_share_are_held` (test_hardening.py) |
| The newest balance sheet negated: | `test_a_balance_sheet_with_every_sign_reversed_is_held` (test_hardening.py) |
| Net income, other comprehensive income, comprehensive income and EPS negated together: | `test_net_and_comprehensive_income_flipped_beside_a_genuine_pre_tax_income_are_held` (test_hardening.py) |
| Assets x1.5 beside liabilities and equity: | `test_assets_off_liabilities_and_equity_by_any_factor_is_flagged` (test_hardening.py) |
| The newest balance sheet keyed at a tenth, 10x, 100x or with every sign reversed, while the footnotes of its column are genuine (so the column's median does not move) and every balance identity still  | `test_a_face_balance_sheet_slipped_as_a_whole_inside_a_genuine_column_is_held` (test_hardening.py) |
| The balance sheet of the two, three or four newest 10-Qs keyed at a tenth or 10x (the footnotes and the prior-year comparatives genuine): | `test_a_balance_sheet_slipped_in_consecutive_quarters_is_held_in_every_one` (test_hardening.py) |
| A filer that tags only liabilities, equity and their total in its balance-sheet identities (too few facts to judge a face, as HAS) has every currency balance of its three newest 10-Qs keyed at a tenth | `test_a_whole_balance_column_slipped_in_consecutive_quarters_is_held_where_faces_are_too_small` (test_hardening.py) |
| Start and end swapped on every duration fact of the newest filing: | `test_sec_periods_that_start_after_they_end_are_never_served` (test_hardening.py) |
| Every fact of the newest filing dated its own period end, or half of them 45 days later than the rest: | `test_sec_filing_dates_that_cannot_be_a_filings_are_never_served` (test_hardening.py) |
| The newest cover page's shares outstanding x10 or /100 (or the weighted average x10): | `test_cover_shares_a_decimal_off_the_filings_own_average_are_held` (test_hardening.py) |
| The newest revenue fact repeated with a value x1.2 and no frame: | `test_sec_second_value_for_one_fact_is_refused_whatever_its_frame` (test_hardening.py) |
| Operating income x10 in the newest filing sits above its revenue (genuinely at most 66% of it on 7,093 filing periods): | `test_operating_income_above_revenue_holds_the_side_that_slipped` (test_hardening.py) |
| The newest 10-Q's quarter keyed 10x, a tenth or with its sign reversed while its own nine months stay genuine (so rescaling the whole filing cannot repair the sum): | `test_one_quarter_slipped_beside_its_genuine_year_to_date_is_held` (test_hardening.py) |
| A share count cannot be negative (none of 41,000+ facts of 45 filers is): | `test_negative_share_counts_are_held` (test_hardening.py) |
| The newest year's revenue or capex x10 or a tenth on its own: | `test_revenue_or_capex_keyed_off_against_its_assets_ratio_is_held` (test_hardening.py) |
| Inventory, payables or long-term debt x10 or a tenth on its own (a small part of its total, so the part bound cannot see it): | `test_a_balance_line_keyed_off_against_its_total_is_held` (test_hardening.py) |
| Sec requires fair access user agent. | `test_sec_requires_fair_access_user_agent` (test_adapters_unit.py) |
| Sec facts are point in time and validated. | `test_sec_facts_are_point_in_time_and_validated` (test_adapters_unit.py) |
| Sec filings and tickers. | `test_sec_filings_and_tickers` (test_adapters_unit.py) |
| Sec empty filings not found. | `test_sec_empty_filings_not_found` (test_adapters_unit.py) |

### CFTC Commitments of Traders

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Cftc futures only must be boolean and order is checked. | `test_cftc_futures_only_must_be_boolean_and_order_is_checked` (test_hardening.py) |
| Cot short side corruption blocks. | `test_cot_short_side_corruption_blocks` (test_hardening.py) |
| 11-03 has not happened; positions of Tue 10-20 are not published until Fri 10-23. | `test_cot_rows_from_the_future_or_before_release_are_refused` (test_hardening.py) |
| Cot rows for another market are rejected. | `test_cot_rows_for_another_market_are_rejected` (test_hardening.py) |
| Cot empty scaled and wrong kind rows. | `test_cot_empty_scaled_and_wrong_kind_rows` (test_hardening.py) |
| Short cot window is still checked. | `test_short_cot_window_is_still_checked` (test_hardening.py) |
| S&P 500 open interest falls ~23% at the September roll: | `test_expiry_week_open_interest_drops_are_not_withheld` (test_hardening.py) |
| Cot moderate latest moves are flagged and old gaps do not block. | `test_cot_moderate_latest_moves_are_flagged_and_old_gaps_do_not_block` (test_hardening.py) |
| Every position field and open interest of the newest weeks x10, x1000 or /10 (and the newest three of them halved again): | `test_cot_weeks_after_an_implausible_shift_that_stays_are_all_quarantined` (test_hardening.py) |
| Long and short swapped in every category of the newest week (or four): | `test_cot_long_and_short_swapped_are_refused` (test_hardening.py) |
| The recorded rows' positions give the shares of open interest they print (to the CFTC's one decimal). | `test_cot_rows_printing_their_shares_pass_untouched` (test_hardening.py) |
| The newest week (or three) a verbatim copy of the week before, only the date moved on: | `test_cot_weeks_copied_from_the_week_before_are_held` (test_hardening.py) |
| Long and short swapped in every category of the newest week (or three) together with their printed shares of open interest, so the shares still agree: | `test_cot_long_short_swapped_with_their_shares_is_held` (test_hardening.py) |
| A week whose positions were swapped breaks its own printed change and the next week's, but the weeks either side reconcile through both weeks' printed changes: | `test_one_wrong_cot_week_inside_the_window_is_held_alone` (test_hardening.py) |
| Cftc blocking conditions. | `test_cftc_blocking_conditions` (test_adapters_unit.py) |
| Cftc rejects bad params before any request. | `test_cftc_rejects_bad_params_before_any_request` (test_adapters_unit.py) |

### Treasury yield curve

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Impossible treasury yield is quarantined. | `test_impossible_treasury_yield_is_quarantined` (test_hardening.py) |
| Non finite treasury yield blocks. | `test_non_finite_treasury_yield_blocks` (test_hardening.py) |
| Treasury rows from another year are rejected. | `test_treasury_rows_from_another_year_are_rejected` (test_hardening.py) |
| Unconfirmed latest treasury move is quarantined. | `test_unconfirmed_latest_treasury_move_is_quarantined` (test_hardening.py) |
| Treasury gaps warn and a frozen curve blocks. | `test_treasury_gaps_warn_and_a_frozen_curve_blocks` (test_hardening.py) |
| In early January the year's file holds a few days; the previous year's file gives the QA its history. | `test_early_year_treasury_file_gets_last_year_as_context` (test_hardening.py) |
| Impossible latest fred daily yield is held. | `test_impossible_latest_fred_daily_yield_is_held` (test_hardening.py) |
| GE tags treasury stock as a negative amount, so equity = capital + treasury + AOCI + retained earnings closes exactly only under that convention: | `test_a_filer_reporting_treasury_stock_as_a_negative_amount_is_not_held` (test_hardening.py) |
| A body cut off anywhere (between rows, losing the year's oldest days, or inside a row, leaving a short row or a number cut short such as "4." for 4.45) is refused as an outage, never served as a fresh | `test_a_truncated_treasury_file_is_refused_at_every_cut` (test_hardening.py) |
| Every day's 10-year yield divided by 10 (0.4% between a 5% 7-year and a 5.5% 20-year), or the 2-year doubled: | `test_a_tenor_off_the_curve_on_every_day_is_quarantined` (test_hardening.py) |
| Every tenor of the latest days x2 or /10 (and of the newest three of them by a second factor, part of the way back): | `test_the_whole_curve_keyed_in_another_unit_on_the_latest_days_is_quarantined` (test_hardening.py) |
| Adjacent tenors keyed in the wrong unit together on every day (7Y and 10Y doubled, the 20Y and 30Y /10, 2Y-5Y /10): | `test_adjacent_tenors_off_the_curve_together_are_quarantined` (test_hardening.py) |
| A row dated the retrieval day, retrieved before that day's 15:30 New York quotes the curve is read from: | `test_a_treasury_curve_for_a_session_not_yet_quoted_is_refused` (test_hardening.py) |
| The 10-year yield of the newest days x10, x3 or /10: | `test_fred_daily_yields_keyed_in_another_unit_on_the_latest_days_are_held` (test_hardening.py) |
| DGS10's newest observation is a week old while ``last_updated`` says yesterday (a revision, a metadata edit): | `test_a_week_old_fred_daily_yield_is_not_fresh_because_the_series_was_touched` (test_hardening.py) |
| Every tenor from 2Y (or 1Y) out keyed /10 or x2 on every day, the bills genuine, or the bills alone scaled: | `test_a_curve_split_into_two_disagreeing_blocks_is_held_whole` (test_hardening.py) |
| A curve repeated for the next six days inside the year is held on those days; a row dated a Saturday is refused (Treasury never publishes one); a row dated Labor Day is held (the bond market also clos | `test_treasury_copied_curves_weekend_and_holiday_rows` (test_hardening.py) |
| The newest three days repeating the day before (no two genuine consecutive days share more than 12 of 14 tenors), and the newest bars repeating the bar before in open, high, low and volume with the cl | `test_treasury_near_copies_and_kraken_near_copy_bars_are_held` (test_hardening.py) |
| Treasury curve. | `test_treasury_curve` (test_adapters_unit.py) |

### Kraken Futures (bars and derivatives)

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Bad print on latest kraken candle is quarantined. | `test_bad_print_on_latest_kraken_candle_is_quarantined` (test_hardening.py) |
| Negative open interest and mark price are quarantined. | `test_negative_open_interest_and_mark_price_are_quarantined` (test_hardening.py) |
| Stale symbol cannot ride on a fresh one. | `test_stale_symbol_cannot_ride_on_a_fresh_one` (test_hardening.py) |
| Kraken intraday bars are judged from their close. | `test_kraken_intraday_bars_are_judged_from_their_close` (test_hardening.py) |
| Kraken wick volume and three bar bad prints are quarantined. | `test_kraken_wick_volume_and_three_bar_bad_prints_are_quarantined` (test_hardening.py) |
| Kraken mark index gap funding bound and missing symbol. | `test_kraken_mark_index_gap_funding_bound_and_missing_symbol` (test_hardening.py) |
| Kraken recovers with a fresh adapter per fetch. | `test_kraken_recovers_with_a_fresh_adapter_per_fetch` (test_hardening.py) |
| Kraken future ticker gap and misaligned bar. | `test_kraken_future_ticker_gap_and_misaligned_bar` (test_hardening.py) |
| Short kraken windows are still checked for bad prints. | `test_short_kraken_windows_are_still_checked_for_bad_prints` (test_hardening.py) |
| ``since_ms`` = the last stored bar: | `test_incremental_kraken_polls_since_the_last_bar_are_checked` (test_hardening.py) |
| Unlisted eia series hold impossible latest and kraken overflow is typed. | `test_unlisted_eia_series_hold_impossible_latest_and_kraken_overflow_is_typed` (test_hardening.py) |
| Kraken since poll gaps outside the window do not block. | `test_kraken_since_poll_gaps_outside_the_window_do_not_block` (test_hardening.py) |
| Hole at the start of a since window is reported. | `test_hole_at_the_start_of_a_since_window_is_reported` (test_hardening.py) |
| Kraken gaps before since do not block and a bad first bar is reported. | `test_kraken_gaps_before_since_do_not_block_and_a_bad_first_bar_is_reported` (test_hardening.py) |
| The mark price (with its index, or with every price of the ticker) x10 or /10: | `test_kraken_mark_keyed_a_digit_off_is_held_with_what_it_feeds` (test_hardening.py) |
| The absolute funding figure x100, sign-reversed or halved, the relative one genuine: | `test_kraken_absolute_funding_slipped_alone_is_held` (test_hardening.py) |
| Kraken recorded tickers pass the mark and funding checks. | `test_kraken_recorded_tickers_pass_the_mark_and_funding_checks` (test_hardening.py) |
| Candle 20 repeated on the next seven days, or nine closes frozen at one price (the range widened to stay sane) inside the window: | `test_kraken_candles_copied_forward_or_with_frozen_closes_are_held` (test_hardening.py) |
| Every price of PF_XBTUSD and its absolute funding scaled together (consistent with each other): | `test_kraken_ticker_scaled_whole_is_held_against_the_pairs_index` (test_hardening.py) |
| A suspended kraken contract is not shown. | `test_a_suspended_kraken_contract_is_not_shown` (test_hardening.py) |
| An equity's daily bars with an extra bar on a Saturday and on Labor Day (synthetic prices): | `test_twelvedata_bars_on_days_the_market_does_not_trade_are_held` (test_hardening.py) |
| Kraken's candles open at the previous close (59 of 59 recorded): | `test_kraken_candles_that_break_the_open_close_chain_are_held` (test_hardening.py) |
| Every recorded perpetual's mark is within 1% of its index: | `test_a_mark_five_percent_off_its_index_is_held` (test_hardening.py) |

### EIA weekly inventories

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Impossible eia inventory is quarantined. | `test_impossible_eia_inventory_is_quarantined` (test_hardening.py) |
| Eia rows for another series are rejected not relabelled. | `test_eia_rows_for_another_series_are_rejected_not_relabelled` (test_hardening.py) |
| Week ending Fri 10-16 is released Wed 10-21: | `test_eia_weekly_freshness_follows_the_release_calendar` (test_hardening.py) |
| Eia future period and mixed units are refused. | `test_eia_future_period_and_mixed_units_are_refused` (test_hardening.py) |
| Eia latest value beyond storage capacity is quarantined. | `test_eia_latest_value_beyond_storage_capacity_is_quarantined` (test_hardening.py) |
| A stock level cannot halve or grow 50% in a week: | `test_impossible_latest_inventory_change_is_held` (test_hardening.py) |
| Eia nulls unnamed series and error bodies. | `test_eia_nulls_unnamed_series_and_error_bodies` (test_hardening.py) |
| Short twelvedata and eia windows are still checked. | `test_short_twelvedata_and_eia_windows_are_still_checked` (test_hardening.py) |
| Eia only weekly and unlisted series on release day. | `test_eia_only_weekly_and_unlisted_series_on_release_day` (test_hardening.py) |
| Physically impossible weekly storage change is held. | `test_physically_impossible_weekly_storage_change_is_held` (test_hardening.py) |
| Eia weekly change hold is in the report. | `test_eia_weekly_change_hold_is_in_the_report` (test_hardening.py) |
| Crude stocks of several weeks divided by 10 or 100, halved or nearly doubled, either the newest weeks or a block inside the window: | `test_eia_weeks_keyed_in_another_unit_are_held_wherever_they_sit` (test_hardening.py) |
| Crude stocks (thousand barrels, never repeating to the barrel) with the newest week, or three, copied from the week before; the whole series in million barrels under the same unit; the newest week dat | `test_eia_stalled_feed_unit_slip_and_off_cadence_weeks_are_caught` (test_hardening.py) |
| Eia requires key then parses. | `test_eia_requires_key_then_parses` (test_adapters_unit.py) |

### FRED macro series

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| A monthly value dated the 1st is released weeks later; judged from FRED's last update, not its date. | `test_fred_monthly_value_is_fresh_on_release_day` (test_hardening.py) |
| Fred and twelvedata refuse a body for another series. | `test_fred_and_twelvedata_refuse_a_body_for_another_series` (test_hardening.py) |
| Argentina's 2023 inflation (133.5%) is a genuine record release: | `test_fred_record_percent_release_is_shown` (test_hardening.py) |
| Fred held latest makes the response only as fresh as what it shows. | `test_fred_held_latest_makes_the_response_only_as_fresh_as_what_it_shows` (test_hardening.py) |
| Fred projections left out and 400 bodies mapped. | `test_fred_projections_left_out_and_400_bodies_mapped` (test_hardening.py) |
| Fred trailing holiday row and wrong shape. | `test_fred_trailing_holiday_row_and_wrong_shape` (test_hardening.py) |
| Fred is off by default and respects copyright. | `test_fred_is_off_by_default_and_respects_copyright` (test_adapters_unit.py) |

### Twelve Data bars

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Bad print on latest twelvedata bar is quarantined. | `test_bad_print_on_latest_twelvedata_bar_is_quarantined` (test_hardening.py) |
| Twelvedata weekly bars and delay come from terms not the caller. | `test_twelvedata_weekly_bars_and_delay_come_from_terms_not_the_caller` (test_hardening.py) |
| Twelvedata drops forming candle and checks staleness only while open. | `test_twelvedata_drops_forming_candle_and_checks_staleness_only_while_open` (test_hardening.py) |
| Intraday equity bars are not overdue over the weekend. | `test_intraday_equity_bars_are_not_overdue_over_the_weekend` (test_hardening.py) |
| Vendor error codes and calendar from the answer. | `test_vendor_error_codes_and_calendar_from_the_answer` (test_hardening.py) |
| Weekly equity gaps are detected. | `test_weekly_equity_gaps_are_detected` (test_hardening.py) |
| Twelvedata http 403 is a plan limit. | `test_twelvedata_http_403_is_a_plan_limit` (test_hardening.py) |
| Twelvedata bad print at the start of the window is reported. | `test_twelvedata_bad_print_at_the_start_of_the_window_is_reported` (test_hardening.py) |
| Twelvedata flag key and errors. | `test_twelvedata_flag_key_and_errors` (test_adapters_unit.py) |

### Bars (any source)

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Single missing bar warns instead of blocking. | `test_single_missing_bar_warns_instead_of_blocking` (test_hardening.py) |
| A held bar leaves a hole and never shifts the window. | `test_a_held_bar_leaves_a_hole_and_never_shifts_the_window` (test_hardening.py) |
| The newest daily bars (open, high, low and close) multiplied by one factor, and the newest three of them by another (a second slip part of the way back): | `test_bars_keyed_in_another_unit_from_some_day_on_are_quarantined` (test_hardening.py) |
| A block of daily bars inside the window multiplied by one factor, longer than any bad print: | `test_a_block_of_bars_keyed_in_another_unit_inside_the_window_is_quarantined` (test_hardening.py) |
| Every bar's high x10 (or low /10): | `test_every_wick_keyed_in_the_wrong_unit_is_quarantined` (test_hardening.py) |
| Bar parameter validation. | `test_bar_parameter_validation` (test_kraken_unit.py) |
| Forming candle is dropped. | `test_forming_candle_is_dropped` (test_kraken_unit.py) |

### Malformed bodies, transport, freshness, licence and resilience

| Seed (what the test corrupts and what must happen) | Test |
| --- | --- |
| Renamed treasury column is schema drift. | `test_renamed_treasury_column_is_schema_drift` (test_hardening.py) |
| Malformed responses raise provider down and count as failures. | `test_malformed_responses_raise_provider_down_and_count_as_failures` (test_hardening.py) |
| Wrong json types from keyed vendors are typed. | `test_wrong_json_types_from_keyed_vendors_are_typed` (test_hardening.py) |
| Corrupt cache entry is dropped and refetched. | `test_corrupt_cache_entry_is_dropped_and_refetched` (test_hardening.py) |
| Payload failing qa is not cached. | `test_payload_failing_qa_is_not_cached` (test_hardening.py) |
| Open circuit stops remaining retries. | `test_open_circuit_stops_remaining_retries` (test_hardening.py) |
| Fractional rate limit can be acquired. | `test_fractional_rate_limit_can_be_acquired` (test_hardening.py) |
| Credential params are redacted. | `test_credential_params_are_redacted` (test_hardening.py) |
| Ordinary params are not redacted. | `test_ordinary_params_are_not_redacted` (test_hardening.py) |
| Echoed key is scrubbed from recorded body and cache. | `test_echoed_key_is_scrubbed_from_recorded_body_and_cache` (test_hardening.py) |
| Kraken maintenance page is an outage and trips the breaker. | `test_kraken_maintenance_page_is_an_outage_and_trips_the_breaker` (test_hardening.py) |
| Repeated malformed 200s open the circuit. | `test_repeated_malformed_200s_open_the_circuit` (test_hardening.py) |
| Cached payload never turns a forming bar into a close. | `test_cached_payload_never_turns_a_forming_bar_into_a_close` (test_hardening.py) |
| Ports unknown params auth errors and market cache. | `test_ports_unknown_params_auth_errors_and_market_cache` (test_hardening.py) |
| Status shows whether credentials are configured. | `test_status_shows_whether_credentials_are_configured` (test_hardening.py) |
| FRED makes two calls per fetch; the probe must cover both, or the circuit never closes again. | `test_multi_call_providers_recover_after_a_half_open_probe` (test_hardening.py) |
| Treasury maintenance page trips the breaker. | `test_treasury_maintenance_page_trips_the_breaker` (test_hardening.py) |
| Oversized bodies and long retry after are bounded. | `test_oversized_bodies_and_long_retry_after_are_bounded` (test_hardening.py) |
| More credential names are redacted. | `test_more_credential_names_are_redacted` (test_hardening.py) |
| Exchange error bodies and corrupt gzip count on the breaker. | `test_exchange_error_bodies_and_corrupt_gzip_count_on_the_breaker` (test_hardening.py) |
| Round4 credential names are redacted. | `test_round4_credential_names_are_redacted` (test_hardening.py) |
| Rate limited probe is released and auth failures count. | `test_rate_limited_probe_is_released_and_auth_failures_count` (test_hardening.py) |
| Vendor plan limits and exchange bad requests do not trip the breaker. | `test_vendor_plan_limits_and_exchange_bad_requests_do_not_trip_the_breaker` (test_hardening.py) |
| Schema drift shows on the status page without opening the circuit. | `test_schema_drift_shows_on_the_status_page_without_opening_the_circuit` (test_hardening.py) |
| Malformed kraken chart bodies are outages. | `test_malformed_kraken_chart_bodies_are_outages` (test_hardening.py) |
| A few malformed ticker rows are left out with a warning. | `test_a_few_malformed_ticker_rows_are_left_out_with_a_warning` (test_hardening.py) |
| A 200 KB single-line page where the Treasury CSV should be: | `test_a_csv_field_past_the_reader_limit_is_a_typed_outage` (test_hardening.py) |
| Cftc parse cache freshness and licence. | `test_cftc_parse_cache_freshness_and_licence` (test_adapters_unit.py) |
| Health reports flag and circuit. | `test_health_reports_flag_and_circuit` (test_adapters_unit.py) |
| Derivative symbol validation and unknown symbol. | `test_derivative_symbol_validation_and_unknown_symbol` (test_kraken_unit.py) |
| Provider errors are typed. | `test_provider_errors_are_typed` (test_kraken_unit.py) |
| Routed exchange refuses private calls. | `test_routed_exchange_refuses_private_calls` (test_kraken_unit.py) |
| Cached payload without decoded data is refused. | `test_cached_payload_without_decoded_data_is_refused` (test_kraken_unit.py) |
| Adapter contract. | `test_adapter_contract` (test_contracts.py) |
| Schema derived set is exactly the allowed one. | `test_schema_derived_set_is_exactly_the_allowed_one` (test_contracts.py) |
| Cftc real rows. | `test_cftc_real_rows` (test_contracts.py) |
| Sec real filings and facts are point in time. | `test_sec_real_filings_and_facts_are_point_in_time` (test_contracts.py) |
| Treasury real curve. | `test_treasury_real_curve` (test_contracts.py) |
| Kraken real bars and derivatives. | `test_kraken_real_bars_and_derivatives` (test_contracts.py) |
| Schema derived macro series parse. | `test_schema_derived_macro_series_parse` (test_contracts.py) |
| Each Socrata dataset ID in the adapter was answered by the live CFTC API in CI (not taken from memory). | `test_every_cftc_dataset_id_is_verified_by_a_real_recording` (test_contracts.py) |
| Success returns body and redacted url. | `test_success_returns_body_and_redacted_url` (test_http.py) |
| Client errors map to typed errors. | `test_client_errors_map_to_typed_errors` (test_http.py) |
| Retry then success honours retry after. | `test_retry_then_success_honours_retry_after` (test_http.py) |
| Rate limited after retries. | `test_rate_limited_after_retries` (test_http.py) |
| Server errors exhaust and open circuit. | `test_server_errors_exhaust_and_open_circuit` (test_http.py) |
| Transport errors retry then fail. | `test_transport_errors_retry_then_fail` (test_http.py) |
| Ssrf guard refuses non allow listed targets. | `test_ssrf_guard_refuses_non_allow_listed_targets` (test_http.py) |
| Param redaction. | `test_param_redaction` (test_http.py) |
| Invalid json is provider down. | `test_invalid_json_is_provider_down` (test_http.py) |
| Rate limit buckets. | `test_rate_limit_buckets` (test_resilience.py) |
| Local token bucket never exceeds rate. | `test_local_token_bucket_never_exceeds_rate` (test_resilience.py) |
| Local limiter respects tightest bucket and timeout. | `test_local_limiter_respects_tightest_bucket_and_timeout` (test_resilience.py) |
| Circuit breaker lifecycle. | `test_circuit_breaker_lifecycle` (test_resilience.py) |
| Memory store ttl and cache. | `test_memory_store_ttl_and_cache` (test_resilience.py) |
| Fingerprint is order insensitive. | `test_fingerprint_is_order_insensitive` (test_resilience.py) |
| Backoff and retry after. | `test_backoff_and_retry_after` (test_resilience.py) |
| Fixed windows. | `test_fixed_windows` (test_freshness.py) |
| Delayed feed. | `test_delayed_feed` (test_freshness.py) |
| Daily bars count exchange sessions not calendar days. | `test_daily_bars_count_exchange_sessions_not_calendar_days` (test_freshness.py) |
| Daily bars skip exchange holidays. | `test_daily_bars_skip_exchange_holidays` (test_freshness.py) |
| Crypto and fx calendars. | `test_crypto_and_fx_calendars` (test_freshness.py) |
| Macro release windows. | `test_macro_release_windows` (test_freshness.py) |
| Fundamentals windows. | `test_fundamentals_windows` (test_freshness.py) |
| Guards. | `test_guards` (test_freshness.py) |
| Interval bars are judged from their close. | `test_interval_bars_are_judged_from_their_close` (test_freshness.py) |
| Market open state per calendar. | `test_market_open_state_per_calendar` (test_freshness.py) |
| Records are utc and frozen. | `test_records_are_utc_and_frozen` (test_schemas_licence.py) |
| Positioning and record time. | `test_positioning_and_record_time` (test_schemas_licence.py) |
| Licence tags by deployment mode. | `test_licence_tags_by_deployment_mode` (test_schemas_licence.py) |
| Derived only and non commercial. | `test_derived_only_and_non_commercial` (test_schemas_licence.py) |
| PROMPT §5.1 / §17: | `test_licence_gate_blocks_restricted_values` (test_schemas_licence.py) |
| Terms that allow showing raw values but forbid derived data must block analytics (PROMPT §5.1). | `test_display_rights_do_not_imply_derived_rights` (test_schemas_licence.py) |
| Gates follow each right independently. | `test_gates_follow_each_right_independently` (test_schemas_licence.py) |
| Malformed json non finite constants and bad utf8 are refused. | `test_malformed_json_non_finite_constants_and_bad_utf8_are_refused` (test_jsonio.py) |
| A surrogate pair escape decodes. | `test_a_surrogate_pair_escape_decodes` (test_jsonio.py) |
| Bytes and text decode alike. | `test_bytes_and_text_decode_alike` (test_jsonio.py) |
| Dumps is compact utf8 with iso dates and null for non finite. | `test_dumps_is_compact_utf8_with_iso_dates_and_null_for_non_finite` (test_jsonio.py) |
| Dumps uses the callers default and refuses without one. | `test_dumps_uses_the_callers_default_and_refuses_without_one` (test_jsonio.py) |

## Stated limits

Seeds these checks do not catch. Each says why, with the decision that records the measurement.

### SEC EDGAR company facts
- **A single line slipped by a power of ten, with no relation and no stable ratio to anchor it.** Covers dividends
  per share (a special dividend is 10× the regular one), operating cash flow, income tax and equity (a swing or a
  buyback moves them 10× against both history and their comparative: BA and MCD 2016), and long-term debt or
  inventory where the genuine ratio to its total is unstable. It also covers capex where the genuine capex ratio
  rises fast (MSFT, GOOGL, ORCL's 2025–26 AI build-out). D-036 rule 11a and limits.
- **Non-decimal factors** (×2, ×1.25) on a line, a column or a statement: indistinguishable from genuine change.
  D-036 limits.
- **A filing date moved earlier but still 7 days or more after its period end.** The filings index carries the true
  date and is not yet cross-checked against company facts. D-036 dates.
- **A fast grower's newest balance sheet ÷10 over consecutive filings** (NVDA): its genuine history sits 10^0.7 below,
  outside the step window. D-036 rule 12.
- **Income statements with every sign reversed.** A genuine loss reverses a whole income statement (C and BRK 2009).
  D-036 rule 12.
- **Historical as-of statements the relations cannot reach** (GE's first-quarter 2017 income statement, TSLA's 2015
  cash flows) and **single lines outside any relation** (non-operating, minority-interest and loan-loss lines). D-036
  limits.
- **Cover share counts at a filer whose genuine counts already sit 10^6 off** (MCD, shares in millions). D-036 cover
  shares.
- **The complete fix**, each filing's calculation linkbase checked against its parent sums, is recorded for the phase
  that puts fundamentals into reports (D-036, STATUS).

### CFTC Commitments of Traders
- **Every week swapped coherently**: long and short exchanged in every category with their shares and printed changes,
  so no in-source figure disagrees. D-033.
- **A week scaled coherently** (positions, open interest and printed changes recomputed, shares kept) by a factor the
  open-interest bounds accept (×1.15, ×2): flagged as a large move, not held. D-033.
- **A dataset without `change_in_*` columns**: the printed-change check has nothing to compare and passes. D-033.
- **Positions and open interest scaled together across the whole window**: shares and changes stay consistent. D-033.

### Treasury yield curve
- **A whole file keyed in another unit** (÷10, ×2): no anchor in the file, and the host was unreachable for fetching
  the previous year or calibrating further. D-033.
- **Tenor values swapped** (one day or every day) **and header swaps** between tenors whose yields lie close
  together, **one tenor frozen for days**, and **a copy with one tenor nudged**: a genuine quiet day (2026-02-03) moved
  only two tenors by 0.01. D-033.
- **The bills ×10 at low rates**: the 1.0-point band does not see them (synthetic 2021-style file). D-033.
- **A whole-curve shift under 1.5 points held over several days**: flagged as a large move, not held. D-031, D-033.
- **A newest day missing tenors** is labelled stale without a missing-tenor warning. D-033.

### Kraken Futures
- **Open interest scale slips**: no anchor, as open interest to quote volume ranges from 0.01 to 2,840 on the
  recording. D-033.
- **Funding scaled together with its relative figure**, and **24h volume scaled together with its quote volume**: the
  two figures that would disagree move together. D-033.
- **The newest close slipped alone within the spike bounds** (no later candle to break the open = previous close
  chain), **whole-window scale slips**, and **shifts under ×2.5**. D-031, D-033.
- **Volume slips** (×50 on the newest bars), **zero volumes**, **flat candles**, and **a duplicated newest candle**
  dropped without a warning. D-033.
- **A mark slip of 2% or less**: not told from a fast market's premium. D-033.

### EIA, FRED and Twelve Data (tested on schema-derived, synthetic cassettes only)
- **Window-wide unit slips with no anchor** (FRED, Twelve Data), and **multi-week moderate slips** (EIA ×1.1). D-031,
  D-033.
- **FRED daily values frozen for days**: a policy rate genuinely stays flat for weeks. quality.py docstring, D-033.
- **Monthly FRED slips** are flagged as large moves but served. D-031.
- **Twelve Data unadjusted splits** only warn while no corporate-actions source is wired. D-033.
- **FRED copyright detection** matches the word "copyright" only. D-032.

### Across sources
- **Cross-source reconciliation** (`check_reconciliation`) is not wired: no series has a second source in the default
  configuration. quality.py docstring, STATUS.
- **The licence gate** is enforced at the adapter tag and gate functions; no renderer calls it until P6. STATUS.
