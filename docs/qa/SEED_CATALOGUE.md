# P1 seed catalogue

This is the fixed catalogue of seeded bad data that P1 exit criterion 2 ("QA checks catch seeded bad data") is judged
against (D-038). It has three parts:

- **Caught**: every seed class found in P1 review rounds 1–53 that the QA now holds (quarantines) or refuses (a typed
  error, or a response refused as stale once the seeded rows are held). Each row names the test that seeds it,
  through the real adapter path or the check's own function, and asserts that outcome. Every listed test runs in CI.
- **Stated limits**: seed classes the QA does not catch, or only flags while serving. Each is recorded in D-039 with
  why no safe check exists. A finding in one of these classes is known, not new.
- **Supporting tests**: tests on genuine data (what must not be held) and on plumbing (redaction, rate limits,
  freshness windows, licence tags). They are not seeds; they are listed so every test is accounted for.

`packages/data/tests/test_seed_catalogue.py` fails if a listed test is missing from the file named beside it, if a
test of any file the catalogue names (and of `test_hardening.py`) is not in exactly one part, or if a Stated-limits
heading has no paragraph in D-039.

How a review uses it (D-038): run the suite; reproduce caught seeds through the real fetch path; check that clean data
stays clean (the recorded cassettes, and the SEC clean baseline `docs/qa/sec_clean_baseline.json`); check that each
stated limit is in D-039. A new finding outside the catalogue is a major. It is fixed and added under Caught, or, when
a measurement shows no safe check exists, added under Stated limits with that measurement.

Descriptions are each test's docstring. Rows marked "(no docstring)" give the test's name, which states the seed and
its outcome.

## Caught

### Generic quality checks (every source)

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) seeded duplicate and out of order block. | `test_seeded_duplicate_and_out_of_order_block` (`test_quality.py`) |
| (no docstring) seeded ohlc violation and negative volume block. | `test_seeded_ohlc_violation_and_negative_volume_block` (`test_quality.py`) |
| (no docstring) seeded spike is quarantined not deleted. | `test_seeded_spike_is_quarantined_not_deleted` (`test_quality.py`) |
| (no docstring) seeded stale feed blocks while market open. | `test_seeded_stale_feed_blocks_while_market_open` (`test_quality.py`) |
| (no docstring) seeded calendar gaps. | `test_seeded_calendar_gaps` (`test_quality.py`) |
| (no docstring) seeded unadjusted split blocks unless recorded. | `test_seeded_unadjusted_split_blocks_unless_recorded` (`test_quality.py`) |
| (no docstring) schema rejections block. | `test_schema_rejections_block` (`test_quality.py`) |
| Crude stocks of 4.2 trillion or -5 thousand barrels never reach a report. | `test_seeded_impossible_inventory_value_is_quarantined` (`test_quality.py`) |
| (no docstring) seeded reverting macro outlier is quarantined. | `test_seeded_reverting_macro_outlier_is_quarantined` (`test_quality.py`) |
| (no docstring) positioning balance check. | `test_positioning_balance_check` (`test_quality.py`) |
| (no docstring) seeded bad prints anywhere are quarantined. | `test_seeded_bad_prints_anywhere_are_quarantined` (`test_quality.py`) |
| An extreme move on the last bars cannot be told from a bad print until more bars confirm it. | `test_latest_level_shift_is_held_until_confirmed` (`test_quality.py`) |

### SEC EDGAR company facts and filings

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) sec non finite fact blocks and wrong company blocks. | `test_sec_non_finite_fact_blocks_and_wrong_company_blocks` (`test_hardening.py`) |
| (no docstring) sec future dated filing is rejected. | `test_sec_future_dated_filing_is_rejected` (`test_hardening.py`) |
| (no docstring) fundamental fact schema refuses nan. | `test_fundamental_fact_schema_refuses_nan` (`test_hardening.py`) |
| (no docstring) sec fact filed before period end and missing cik. | `test_sec_fact_filed_before_period_end_and_missing_cik` (`test_hardening.py`) |
| (no docstring) sec scale error against another filing is quarantined. | `test_sec_scale_error_against_another_filing_is_quarantined` (`test_hardening.py`) |
| The rules are calibrated on real data: 9,000 multi-filing periods, restatements kept. The only facts held are the FY2014 10-K's sign-flipped income-tax expense. | `test_sec_real_facts_trip_no_scale_quarantine` (`test_hardening.py`) |
| The newest quarter exists in one filing only: it is judged against the same concept's neighbouring quarters and against the sum it belongs to (the half-year = the earlier filing's first quarter + the newest quarter). | `test_scale_error_in_the_newest_quarter_is_held` (`test_hardening.py`) |
| H1 = Q1 + Q2 fails with the newest filing at /1000. Scaling that filing up or the earlier one down both repair the sum; the neighbouring periods, as reported by neither filing, decide which one is wrong. | `test_scale_error_found_by_a_sum_is_pinned_on_the_side_far_from_its_neighbours` (`test_hardening.py`) |
| Every fact of the newest 10-Q x1000: the whole filing is withheld, and what is left (the April filing) is more than 120 days old, so the response is honestly refused as stale rather than served with the wrong scale. | `test_a_mis_scaled_filing_is_held_whole` (`test_hardening.py`) |
| Never serve the x1000 copy: when the neighbours cannot decide between two filings, both are held. | `test_undecidable_scale_disagreement_holds_both_filings` (`test_hardening.py`) |
| (no docstring) sec wrong shape is an outage and undated facts are set aside. | `test_sec_wrong_shape_is_an_outage_and_undated_facts_are_set_aside` (`test_hardening.py`) |
| The full year exists in the 10-K only, and annual neighbours are years apart: the year is judged against the same year's nine months (an earlier 10-Q), whose ratio to the year is steady across years. | `test_newest_10k_scale_error_is_held_against_the_same_years_nine_months` (`test_hardening.py`) |
| Only the current-period column of the newest 10-Q is mis-scaled (comparatives intact): once most of it is held, the rest of it (cash, new concepts) is held too rather than served at the wrong scale. Read just after the filing: the April figures, now the latest shown, are blocked 120 days after their own filing date. | `test_a_mis_scaled_column_is_held_whole` (`test_hardening.py`) |
| (no docstring) empty sec ticker map is an outage. | `test_empty_sec_ticker_map_is_an_outage` (`test_hardening.py`) |
| x1e6 lands at 10^4-10^5 times total assets in the same response: impossible for any line item. | `test_values_beyond_the_companys_total_assets_are_held` (`test_hardening.py`) |
| (no docstring) off balance sheet amounts may exceed total assets. | `test_off_balance_sheet_amounts_may_exceed_total_assets` (`test_hardening.py`) |
| AMZN's PP&E a thousandth in the newest 10-K ($357.0M for $357.0B), too small for any bound and with one comparative: it sits 10^-3 from the prior year-end its filing prints, against total assets too, so it is held (no large line of 1.31 million genuine facts of 45 filers moves 10^3 that way). | `test_a_balance_a_thousandth_of_its_own_comparative_is_held` (`test_hardening.py`) |
| (no docstring) sec ticker map with no usable rows is an outage. | `test_sec_ticker_map_with_no_usable_rows_is_an_outage` (`test_hardening.py`) |
| The previous 10-Q's whole column /1000 is held, and must not shrink the total-assets yardstick: the newest quarter's genuine revenue, net income and assets are still served (round-10 regression). | `test_a_mis_scaled_older_filing_never_withholds_the_newest_figures` (`test_hardening.py`) |
| total = current + deferred = federal + state + foreign: a mis-scaled group of lines is found by the identities and blamed by its own history; the genuine total is never the one withheld. | `test_tax_lines_that_break_their_identities_are_held` (`test_hardening.py`) |
| (no docstring) a flagged fact ten times total assets is held. | `test_a_flagged_fact_ten_times_total_assets_is_held` (`test_hardening.py`) |
| (no docstring) ticker rows without a ticker and truncated maps are refused. | `test_ticker_rows_without_a_ticker_and_truncated_maps_are_refused` (`test_hardening.py`) |
| The research-credit line of the rate reconciliation has no other filing to compare with, but the same 10-K reports 2023 and 2024 beside it (2.196B, 2.644B): a 2025 cell a power of 1000 away is held. | `test_a_newest_10k_line_off_its_own_comparatives_is_held` (`test_hardening.py`) |
| (no docstring) sga statutory tax and goodwill change relations find a lone scale error. | `test_sga_statutory_tax_and_goodwill_change_relations_find_a_lone_scale_error` (`test_hardening.py`) |
| Four mis-scaled debt-table cells in a filing that agrees with its peers on everything else (Tesla's FY2016 10-K): the four are held, the other 40 shared facts are served. | `test_a_few_disputed_facts_never_hold_a_whole_filing` (`test_hardening.py`) |
| The newest 10-Q (filed 2026-07-31) is held whole: on 2026-08-09 the April figures are not "fresh" just because a filing was not yet due; the next filing arrived and could not be used. | `test_figures_superseded_by_a_held_filing_turn_stale_a_week_after_it` (`test_hardening.py`) |
| total tax = statutory + state + other - credits, closing in 2023 and 2024 of the same 10-K. The 2025 "other" line swings too much between years for its comparatives to judge, but x1000 it breaks the reconciliation, which one rescale of that line alone repairs; a 4M line below the 1% tolerance does not veto the repair. | `test_a_proven_rate_reconciliation_pins_a_lone_mis_scaled_line` (`test_hardening.py`) |
| Financing cash flow swings too much for its history to judge, but cash change = operating + investing + financing + FX effect in the same 10-K, and only a rescale of financing closes it. | `test_a_cash_flow_section_total_off_the_change_in_cash_is_held` (`test_hardening.py`) |
| Only the June-quarter column of the newest 10-Q is mis-scaled; its comparatives are fine and may be served, but the latest figures shown are April's, so on 2026-08-09 they are stale. | `test_a_newest_filing_whose_current_column_is_held_does_not_make_old_figures_current` (`test_hardening.py`) |
| (no docstring) a ticker mapped to two registrants is left out with a warning. | `test_a_ticker_mapped_to_two_registrants_is_left_out_with_a_warning` (`test_hardening.py`) |
| The June column of the newest 10-Q is mis-scaled. The same 10-Q also tags one footnote amount dated after the quarter, and a cover-only 10-K/A follows a few days later: neither makes the April figures current. | `test_a_later_dated_footnote_fact_or_a_cover_only_amendment_does_not_hide_a_held_column` (`test_hardening.py`) |
| (no docstring) changes oci and cash flow lines have tighter size bounds. | `test_changes_oci_and_cash_flow_lines_have_tighter_size_bounds` (`test_hardening.py`) |
| (no docstring) impossible negatives in the newest filing are held. | `test_impossible_negatives_in_the_newest_filing_are_held` (`test_hardening.py`) |
| Income tax = current + deferred. The 2025 deferred line is entered with the wrong sign; it has been an expense in every earlier year, and flipping it alone closes the identity. | `test_a_sign_error_that_breaks_an_identity_is_held_against_its_history` (`test_hardening.py`) |
| Apple's FY2025 UTB rollforward: the prior-period decreases line (71M) is 0.3% of the 23.2B balance, so the relation closes within the 1% tolerance without it; x1000 it breaks the rollforward, and only rescaling it closes it exactly. | `test_a_small_genuine_line_still_pins_a_mis_scaled_cell` (`test_hardening.py`) |
| FY2025 income-tax expense x1000 ($19T) is held when only that concept is asked for: the checks need total assets and the tax table, which the filter would otherwise remove. The filtered response is then dated by the concept's own newest shown column (the Q3-2025 10-Q), not by unrelated concepts of later filings, so it is stale once the 10-K holding the cell has been out a week. | `test_a_concepts_filter_does_not_bypass_the_checks` (`test_hardening.py`) |
| Amazon last tagged SalesRevenueNet in 2018: asked for alone, it is as old as that, whatever else was filed. | `test_a_filtered_request_for_a_concept_no_longer_reported_is_not_fresh` (`test_hardening.py`) |
| A filer with one earlier filing: the newest 10-K's 2025 column is /1000 while its 2024 comparatives are right. No neighbouring periods vouch for either filing, but the whole column sits 1000x below the year before. | `test_a_young_filers_mis_scaled_current_column_is_held` (`test_hardening.py`) |
| (no docstring) a flipped net income row breaks the half year sum and is held. | `test_a_flipped_net_income_row_breaks_the_half_year_sum_and_is_held` (`test_hardening.py`) |
| Amazon's FY2014 10-K reports its 2013-14 quarterly tax expense with the opposite sign to every other filing of the same quarters: that filing's values are held; the others stand. | `test_a_filing_that_flips_the_sign_of_reported_periods_is_held` (`test_hardening.py`) |
| A 10-K has no half-year sum; comprehensive income = net income + OCI (77,670 + 28,264 = 105,934) catches it. | `test_a_flipped_annual_net_income_breaks_comprehensive_income_and_is_held` (`test_hardening.py`) |
| (no docstring) a flipped headline total that breaks a statement identity is held. | `test_a_flipped_headline_total_that_breaks_a_statement_identity_is_held` (`test_hardening.py`) |
| (no docstring) a banks flipped revenue breaks interest plus noninterest income. | `test_a_banks_flipped_revenue_breaks_interest_plus_noninterest_income` (`test_hardening.py`) |
| The sign error carried through every column of the 10-K: the rate reconciliation, whose signs are learned from the filing, adapts to it, but total = current + deferred breaks exactly in every year. | `test_a_tax_total_flipped_through_a_whole_10k_is_held` (`test_hardening.py`) |
| liabilities and equity = liabilities + equity (+ temporary equity, the parent's and the redeemable NCI apart). | `test_a_flipped_total_equity_breaks_liabilities_plus_equity_and_is_held` (`test_hardening.py`) |
| AMZN tags no total liabilities, but equity = common stock + paid-in capital - treasury stock + AOCI + retained earnings (0.113 + 149.619 - 7.837 + 66.287 + 343.438 = 551.620, $B) catches a flipped total. | `test_a_flipped_equity_breaks_its_components_even_without_total_liabilities` (`test_hardening.py`) |
| No calibration filer tags AOCI with the opposite sign (that convention closes 1 clean instance of 1,741), so it no longer vetoes the repair: AMZN's June AOCI (+66.29B) entered as -66.29B breaks equity = capital + AOCI + ... | `test_a_flipped_aoci_breaks_the_equity_components_and_is_held` (`test_hardening.py`) |
| TTM net income = FY2025 + H1-2026 - H1-2025 (77,670 + 92,902 - 35,291 = 135,281, $M), all in the response. | `test_a_flipped_trailing_twelve_month_cell_is_held` (`test_hardening.py`) |
| XOM tags no-par common stock including paid-in capital as common stock alone: equity = common stock + retained earnings + AOCI - treasury stock still closes exactly, and catches a flipped component. | `test_equity_components_hold_for_a_filer_without_a_paid_in_capital_line` (`test_hardening.py`) |
| (no docstring) cost of revenue and common stock cannot be negative. | `test_cost_of_revenue_and_common_stock_cannot_be_negative` (`test_hardening.py`) |
| A bank that tags its total as net revenue: net revenue = net interest income + noninterest income, pre-tax = net revenue - provision - noninterest expense and net interest income after the provision all close exactly, so a line entered with the wrong sign is held. | `test_a_flipped_bank_income_statement_line_is_held` (`test_hardening.py`) |
| Without a ProfitLoss line, comprehensive income including NCI = net income + the NCI's share + the parent's and the NCI's OCI. A flipped total is held; a filing that tags the NCI's OCI with the opposite sign (C, 2011-14) is a convention, not an error, and nothing is held. | `test_comprehensive_income_including_nci_is_checked_from_its_parts` (`test_hardening.py`) |
| (no docstring) noninterest expense cannot be negative. | `test_noninterest_expense_cannot_be_negative` (`test_hardening.py`) |
| Net interest income = interest income - interest expense closes exactly at every bank, so a flipped gross interest line (or the net) is held. | `test_a_banks_flipped_interest_line_breaks_net_interest_income` (`test_hardening.py`) |
| A 10-K that flips its whole equity row restates earlier year-ends with the opposite sign to the filings that reported them: those cells are held, the earlier filings stand. | `test_an_equity_balance_reported_with_the_opposite_sign_by_a_later_filing_is_held` (`test_hardening.py`) |
| (no docstring) a banks interest income cannot be negative. | `test_a_banks_interest_income_cannot_be_negative` (`test_hardening.py`) |
| Where the filer also tags continuing operations including the NCI (C, GE, MMM), the parent's line is in no pre-tax identity; net income = continuing + discontinued operations and continuing including the NCI = the parent's share + the NCI's share close exactly, so a flipped parent line is held. | `test_a_flipped_parent_income_from_continuing_operations_is_held` (`test_hardening.py`) |
| Since CECL, C tags its loans' provision as their credit-loss expense: net interest income after the provision = net interest income - that expense closes exactly, so a flipped after-provision line is held. | `test_a_flipped_net_interest_income_after_a_cecl_era_provision_is_held` (`test_hardening.py`) |
| A linear perpetual's quote volume is its contract volume x the 24h VWAP, an inverse one's is its contract volume; a contract volume off by any factor breaks that and is quarantined, while the clean ticker's volume is served. | `test_a_mis_scaled_24h_volume_breaks_the_quote_volume_and_is_quarantined` (`test_hardening.py`) |
| Revenue - costs = pre-tax income closes exactly; a revenue typed 10x or 100x off breaks it, no power-of-1000 rescale or sign flip repairs it, and rescaling the one fact by its slip does: that fact is held, and nothing else. | `test_a_slipped_decimal_that_breaks_an_exact_identity_is_held` (`test_hardening.py`) |
| EPS x weighted shares = net income at the filer's own level (stock splits move EPS and shares together); a product a power of 10 or 100 from that level holds the term that sits that far from its own history. | `test_eps_or_shares_a_decimal_off_net_income_is_held` (`test_hardening.py`) |
| EPS of a few dimes, slipped a decimal to a few cents (or to dollars), is still held: cents rounding moves the level by far less than a power of 10. | `test_a_small_eps_a_decimal_off_net_income_is_held` (`test_hardening.py`) |
| A 10-for-1 split in the newest year, the newest filing restating its comparatives with it as genuine filings do: EPS and shares both move a power of 10 from the earlier filing's, but their product still matches net income and the filing's own columns agree, so nothing is held. (A split keyed into the current column alone is held: test_a_split_keyed_into_the_current_column_alone_is_held.) | `test_a_stock_split_moves_eps_and_shares_together_and_holds_nothing` (`test_hardening.py`) |
| A bank whose preferred dividends take nearly all of a lean year's net income (as at BAC in 2011, $0.01 a share on $1.4bn): EPS x shares sits a power of 10 under net income but matches income available to common stock, so nothing is held; in an ordinary year, EPS a decimal off that income still is. | `test_eps_is_weighed_against_income_to_common_stock_where_tagged` (`test_hardening.py`) |
| Diluted EPS a tenth of its value in a year whose genuine income statement grew 10^0.6 (as AMZN's 2026 income sits 10^0.5-0.7 above its history): the diluted ratio slips by 10 and the statement sits within 10^0.5 of a step above its history, as a statement keyed 10x off would, but basic EPS and shares agree with the same income, so the income did not move: diluted EPS is held and the statement served. | `test_one_eps_slipped_beside_a_fast_growers_genuine_statement_is_held_not_the_statement` (`test_hardening.py`) |
| Net income and EPS keyed in the same wrong unit beside a genuine income to common stock (GOOGL 2026, a tenth of their value beside $174.7B to common), where the relation passes have already held net income and income to common (a relation the two share breaks). EPS x shares matches the held net income, not income to common, so the ratio pass weighs EPS against the held net income and holds it with it. | `test_eps_slipped_with_a_held_net_income_is_weighed_against_it_not_income_to_common` (`test_hardening.py`) |
| Cash is nearly all of cash including restricted cash (under either total's tag); cash a power of 10 off that share is held, even where restricted cash has grown to a third of the total in the newest period (as Meta's did). | `test_cash_a_decimal_off_cash_including_restricted_cash_is_held` (`test_hardening.py`) |
| Assets and liabilities-and-equity a decimal off together still equal each other, but each breaks its own statement identity (current + noncurrent assets; liabilities + equity): the pair is held, and nothing else. | `test_totals_slipped_a_decimal_together_are_held` (`test_hardening.py`) |
| Net income a decimal off breaks pre-tax income - tax = net income and is held; EPS slipped with it still matches it, and so moved with it: EPS, far from its own history, is held too, while the share count is not. | `test_net_income_and_eps_slipped_together_are_both_held` (`test_hardening.py`) |
| Every currency fact of the newest column 10x or 100x off its history (the statement keyed in the wrong unit, so its identities still close): the column is held whole, and nothing of the earlier columns. | `test_a_column_keyed_a_decimal_off_is_held_whole` (`test_hardening.py`) |
| With no total liabilities or noncurrent assets tagged (as Amazon), assets and liabilities-and-equity slipped together equal each other and break no identity; but current assets now exceed twice the total: both are held. | `test_twin_totals_a_decimal_off_their_own_part_are_held` (`test_hardening.py`) |
| Cost of revenue is a never-negative part of costs and expenses; ten times over it, the cost is held. | `test_a_cost_of_revenue_a_decimal_over_its_total_is_held` (`test_hardening.py`) |
| Net income and both EPS a decimal off: net income breaks its identity, diluted EPS moved with it, and basic EPS sits with diluted EPS (within 10^0.3 of it in clean data), so all three are held; shares are not. | `test_net_income_and_both_eps_slipped_together_are_all_held` (`test_hardening.py`) |
| The newest year's flows 10x off while its balances are genuine: flows and balances are separate columns (the statements are keyed apart), so the flow column is held whole and the balances are served. | `test_flows_keyed_a_decimal_off_beside_genuine_balances_are_held` (`test_hardening.py`) |
| A fast grower's genuine flows already sit 10^0.4 above their neighbours, so a statement keyed 10x off misses the tight column rule; but EPS x shares no longer matches net income (whose identity still closes, as every line moved together), and the flow column sits about that step off: the column is held (its EPS and shares with it, as a mostly held column is held whole). | `test_a_fast_growers_statement_keyed_a_decimal_off_is_held_by_its_eps` (`test_hardening.py`) |
| The income statement keyed 10x or 100x off while the rest of its flow column (footnotes) is genuine: the column's median does not move, net income's identity closes (every line moved together), and EPS x shares no longer matches net income. The statement is held, not the genuine EPS and share count the ratio would otherwise blame. | `test_an_income_statement_slipped_inside_a_genuine_column_is_held_not_its_eps` (`test_hardening.py`) |
| The newest cash-flow statement 10x off, or with every sign reversed, while the balance sheet is genuine: its own identity closes, but the change in cash no longer equals closing minus opening cash, and rescaling (or flipping) the statement together closes it exactly. The statement is held, with the period's cash-flow lines that sit on their history at their slipped value (buybacks), and the genuine balances and income statement are served. | `test_a_cash_flow_statement_slipped_or_flipped_against_genuine_cash_balances_is_held` (`test_hardening.py`) |
| The same slip where the filer leaves a discontinued-operations flow untagged, so the statement's own identity breaks every year and no statement forms around the change in cash (MMM 2026). The change in cash still breaks closing minus opening cash, and rescaling (or flipping) it with the period's facts that moved with it closes it exactly: those are held. Buybacks, which sit on their history at the slipped value, are not taken by name, but join the rest of the period's cash-flow statement once most of it is held. | `test_a_cash_flow_statement_whose_own_identity_never_closes_is_held_by_its_cash_balances` (`test_hardening.py`) |
| The newest income statement keyed with every sign reversed (as seeded on XOM's 2026 first quarter): its identities still close, but revenue cannot be negative; the statement that closes around it opposes its history in sign, so it is held with it, and EPS, whose product with shares has the held net income's sign, follows it. A genuine loss year (costs above revenue: pre-tax income, tax, net income and EPS negative) holds nothing. | `test_an_income_statement_with_every_sign_reversed_is_held_through_its_negative_revenue` (`test_hardening.py`) |
| The same slip in a filing from before ASU 2016-18, whose change in cash runs between cash and cash equivalents alone (GOOGL's 2019 first quarter, operating cash flow $1.2B against a genuine $12.0B): that change is tied to the balances it runs between too (GE's 2015 balances including discontinued operations' cash among them), so the statement is held, also where its own identity never closes (TSLA 2015). Buybacks, which sit on their history at the slipped value, are taken by name only with a statement that closes. | `test_a_cash_flow_statement_tagged_before_restricted_cash_joined_it_is_held_by_its_cash_balances` (`test_hardening.py`) |
| Pre-tax income = operating income + non-operating income closes exactly (MSFT FY2026: $155.237B + $10.697B = $165.934B); non-operating income x10, /10 or flipped breaks it, and rescaling or flipping it alone closes it. | `test_non_operating_income_off_its_pre_tax_relation_is_held` (`test_hardening.py`) |
| The newest filing's comparative cell for last year 10x or /10 off the figure last year's own filing reported for the same period (AAPL equity at 2025-06-28 served at $658.3B): two filings exactly 10 apart are a slipped decimal, not a restatement, and the one off the neighbouring periods is held. | `test_a_comparative_amount_exactly_ten_times_its_original_filing_is_held` (`test_hardening.py`) |
| Cash, assets, liabilities, payables and receivables ÷10 together (GOOGL 2026 seeded so: assets $92.2B against a genuine $922.0B), the restricted-cash total and the rest of the balance sheet genuine, and no exact relation between them that the filer tags in full: cash's share of its total slips by 10, and the balances that sit the same step off their history are held with cash, not cash alone. | `test_a_balance_sheet_slipped_beside_its_genuine_cash_total_is_held_whole` (`test_hardening.py`) |
| Profit and net income x10 together beside a genuine NCI share of 0.2% (MMM 2026 seeded so): profit = net income + NCI share still balances within 1%, but not exactly, and rescaling the two closes it exactly: both are held. | `test_net_income_and_profit_slipped_beside_a_small_genuine_nci_share_are_held` (`test_hardening.py`) |
| The newest balance sheet negated: assets, liabilities, debt and equity still add up, but assets and debt cannot be negative; the balances that close with them oppose their history in sign, so equity is held with them. | `test_a_balance_sheet_with_every_sign_reversed_is_held` (`test_hardening.py`) |
| Net income, other comprehensive income, comprehensive income and EPS negated together: comprehensive income = net income + OCI still closes, but net income = pre-tax income - tax no longer does, and flipping the bottom of the statement closes it: it is held with EPS (MSFT FY2026 seeded so served diluted EPS -17.95). | `test_net_and_comprehensive_income_flipped_beside_a_genuine_pre_tax_income_are_held` (`test_hardening.py`) |
| The newest balance sheet keyed at a tenth, 10x, 100x or with every sign reversed, while the footnotes of its column are genuine (so the column's median does not move) and every balance identity still closes: only the statement's own history and the comparative printed beside it show the slip. The statement is held, the footnotes and the comparative are served, and the same records unslipped hold nothing. | `test_a_face_balance_sheet_slipped_as_a_whole_inside_a_genuine_column_is_held` (`test_hardening.py`) |
| The balance sheet of the two, three or four newest 10-Qs keyed at a tenth or 10x (the footnotes and the prior-year comparatives genuine): the later slipped quarters sit in each one's history on both sides, so only the filing order shows it. Every slipped statement is held, the newest too; beyond them only the genuine year end the slipped quarters surround (most of its neighbours slipped) may be held with them, never a footnote; unslipped, nothing. | `test_a_balance_sheet_slipped_in_consecutive_quarters_is_held_in_every_one` (`test_hardening.py`) |
| A filer that tags only liabilities, equity and their total in its balance-sheet identities (too few facts to judge a face, as HAS) has every currency balance of its three newest 10-Qs keyed at a tenth or 10x: each filing's balance column, taken in filing order against its earlier history, is held, the newest too. | `test_a_whole_balance_column_slipped_in_consecutive_quarters_is_held_where_faces_are_too_small` (`test_hardening.py`) |
| Start and end swapped on every duration fact of the newest filing: no such period exists (none in 1.31 million facts of 45 filers), so those facts are left out and reported, never served. | `test_sec_periods_that_start_after_they_end_are_never_served` (`test_hardening.py`) |
| Every fact of the newest filing dated its own period end, or half of them 45 days later than the rest: one filing has one date, after its period closes (at least 10 days after on 3,055 filings of 45 filers), so no fact of that filing is served and the point-in-time check reports them. | `test_sec_filing_dates_that_cannot_be_a_filings_are_never_served` (`test_hardening.py`) |
| The newest cover page's shares outstanding x10 or /100 (or the weighted average x10): the two sit a power of 10 apart in one filing, and only the slipped side also breaks from the filing before, so it alone is held. | `test_cover_shares_a_decimal_off_the_filings_own_average_are_held` (`test_hardening.py`) |
| The newest revenue fact repeated with a value x1.2 and no frame: one filing reports a fact once (no duplicate of any kind in 1.31 million facts of 45 filers), so the response is refused rather than serving both values. | `test_sec_second_value_for_one_fact_is_refused_whatever_its_frame` (`test_hardening.py`) |
| Operating income x10 in the newest filing sits above its revenue (genuinely at most 66% of it on 7,093 filing periods): it also breaks from the prior-year figure its filing prints, revenue does not, so it alone is held. | `test_operating_income_above_revenue_holds_the_side_that_slipped` (`test_hardening.py`) |
| The newest 10-Q's quarter keyed 10x, a tenth or with its sign reversed while its own nine months stay genuine (so rescaling the whole filing cannot repair the sum): nine months = the half-year before + the quarter holds again when that one fact is rescaled, and it sits that step (or sign) off its history, so it is held (with its table sibling, the nine months beside it). | `test_one_quarter_slipped_beside_its_genuine_year_to_date_is_held` (`test_hardening.py`) |
| A share count cannot be negative (none of 41,000+ facts of 45 filers is): a sign-reversed diluted or cover share count is held. | `test_negative_share_counts_are_held` (`test_hardening.py`) |
| The newest year's revenue or capex x10 or a tenth on its own: its ratio to the filing's total assets sits a power of 10 from that ratio in earlier years, and the figure sits that power from the prior year printed beside it (genuine growth moves the assets too), whether for a year or for nine months to date (cash-flow lines are reported year to date). It is held; unslipped, nothing is. | `test_revenue_or_capex_keyed_off_against_its_assets_ratio_is_held` (`test_hardening.py`) |
| Inventory, payables or long-term debt x10 or a tenth on its own (a small part of its total, so the part bound cannot see it): its ratio to the filing's total sits a power of 10 from that ratio in earlier years, and it sits that power from the prior year-end printed beside it. It is held; unslipped, nothing is. | `test_a_balance_line_keyed_off_against_its_total_is_held` (`test_hardening.py`) |
| Every line of the newest 10-K set to its prior-year figure: most lines equal their comparative (genuine columns reach 0.15 at most on 3,058 of them), so the whole current column is held; a genuine one is not. | `test_a_current_column_copied_from_its_comparatives_is_held_whole` (`test_hardening.py`) |
| A 10-Q or 10-K dated past its filing window (round 35: a March 10-Q re-dated to December served old figures as current); genuine lags reach 133 and 66 days. An amendment is not bounded. | `test_a_filing_dated_long_after_its_period_is_left_out` (`test_hardening.py`) |
| The newest filing's acceptance time moved to 2031, or its report date to 2030: no filing of 2026 carries them (none of the 1,001 recorded rows fails), so the row fails the schema and the list is refused, as for any row that cannot be a filing. | `test_a_filings_list_row_accepted_in_the_future_is_rejected` (`test_hardening.py`) |
| A fact valued true (served as 1.0 before) or an integer past a float's range (an untyped overflow before): the row fails the schema, a typed refusal like any malformed row, never a number served or an outage. | `test_a_company_fact_that_is_no_number_fails_the_schema` (`test_hardening.py`) |
| A 10-Q reporting on a period that ends after it was filed, or an 8-K on an event after it (on the recorded list 10-Q and 10-K periods end 32 to 37 days before filing and no 8-K reports a later date): the row fails the schema. A proxy statement may report a later meeting date and keeps the wide bound. | `test_a_filings_list_report_date_after_its_filing_is_rejected` (`test_hardening.py`) |
| A stale filer's last 10-Q relabelled 10-Q/A and re-dated: amendments restate periods already reported, so only original filings date the response; amendments date it only when nothing else is shown. | `test_an_amendment_does_not_make_old_figures_current` (`test_hardening.py`) |
| Net income relabelled EUR, or revenue relabelled shares, in every period of the newest filing of a filer that reported them in USD in every earlier filing: held. A euro line beside its dollar total in the same filing is not. (The current cell relabelled alone, its comparatives left in USD, is held by _relabelled_cells.) | `test_a_fact_relabelled_out_of_the_reporting_currency_is_held` (`test_hardening.py`) |
| Synthetic: a third quarter's revenue re-labelled April to September in its 10-Q. Nine months less the first quarter gives the six months; the relabelled figure is a quarter's, so it is held. The genuine six months (that difference) and a monthly figure with no parts to check are not. | `test_a_quarter_relabelled_as_six_months_is_held` (`test_hardening.py`) |
| Synthetic: a 10-Q whose balance sheet is its prior year-end's (every balance line equal to the comparative it prints) while its quarter's flows are genuine. The whole column is only half copied, so the column test missed it; each part is judged alone (genuine balance parts reach 0.222 at most), and only the balances are held. | `test_a_balance_sheet_copied_from_its_own_comparative_is_held_while_its_flows_stand` (`test_hardening.py`) |
| Synthetic: the newest 10-Q's quarter flows equal the previous 10-Q's (the last quarter keyed again) while its prior-year comparatives differ. Against the previous filing's current figures genuine quarter parts reach 0.296; the carried part is held, a genuine next quarter is not. | `test_a_quarter_carried_forward_from_the_previous_filing_is_held` (`test_hardening.py`) |
| Synthetic: the newest 10-Q's dates moved back a quarter, so it reports the previous 10-Q's period with the next quarter's figures (no genuine original filing ends before the one filed before it; the 3 that end on the same day re-file the same figures). The whole later filing is held; a re-filing of the same figures is not. | `test_a_filing_dated_back_onto_the_previous_filings_period_is_held_unless_it_refiles_it` (`test_hardening.py`) |
| Every value of 45 filers' facts is a JSON number: a string, even one float() reads, is a malformed row. | `test_a_company_fact_sent_as_a_string_fails_the_schema` (`test_hardening.py`) |
| A newest-filing revenue whose start is "" was served as an instant: every start of 45 filers' facts is a date, so the row is malformed. | `test_a_duration_fact_with_an_empty_start_fails_the_schema` (`test_hardening.py`) |
| A newest-filing fact of 5e-324 against its total underflowed a quotient to 0 and the QA's own math error became an outage on the breaker; logs are now taken apart, and the response is judged like any other (a subnormal comparative of a moved line: below). | `test_a_subnormal_company_fact_is_judged_not_an_outage` (`test_hardening.py`) |
| Synthetic: operating, investing and financing cash flows x10 (or a tenth) with the change in cash left genuine, in a filer that tags that change only before exchange-rate effects (HD): the totals no longer add up to it, and they are the side of the relation that sits a decimal from its history. | `test_cash_flow_totals_slipped_beside_a_change_in_cash_tagged_before_exchange_rates_are_held` (`test_hardening.py`) |
| (no docstring) sec requires fair access user agent. | `test_sec_requires_fair_access_user_agent` (`test_adapters_unit.py`) |
| (no docstring) sec facts are point in time and validated. | `test_sec_facts_are_point_in_time_and_validated` (`test_adapters_unit.py`) |
| (no docstring) sec filings and tickers. | `test_sec_filings_and_tickers` (`test_adapters_unit.py`) |
| (no docstring) sec empty filings not found. | `test_sec_empty_filings_not_found` (`test_adapters_unit.py`) |
| Synthetic: a 10-Q's nine-month operating cash flow labelled as the quarter, or its quarter's revenue as the trailing year, beside comparatives of the true lengths (both were served fresh). Of 21,417 genuine headline concept-filings none has a current length with no comparative of that length while a comparative's length has no current figure, so the relabelled figure is held and nothing else. | `test_a_headline_flow_relabelled_to_a_length_its_comparatives_lack_is_held` (`test_hardening.py`) |
| Synthetic: a 10-K whose full-year revenue is labelled as the fourth quarter, beside last year's full year, is held; a genuine fourth quarter printed beside the current full year (Ford 2011, Hasbro 2013) is not. | `test_a_ten_k_year_relabelled_as_its_fourth_quarter_is_held_not_a_quarter_beside_its_year` (`test_hardening.py`) |
| Synthetic: diluted EPS or diluted shares reported per share or in shares for three filings, then in USD (the value kept). Only the reporting currency was watched, so it was served; no genuine fact moves shares or a per-share figure into a currency, so the USD fact is held, even beside one in the old unit. | `test_shares_or_a_per_share_figure_relabelled_as_money_is_held` (`test_hardening.py`) |
| Synthetic: AAPL's row given MSFT's CIK, its title kept. Apple resolved to Microsoft's filings, which pass the facts' subject check. No recorded CIK carries two registrant names, so both tickers on that CIK are left out with a warning; the rest of the map is served. | `test_a_ticker_map_row_pointing_at_another_registrants_cik_is_left_out` (`test_hardening.py`) |
| The newest filing's net income or total assets set to 0 (or -0.0): a 0 has no logarithm, so every scale and relation check skipped it and it was served fresh. Of 184,903 genuine facts of these headline lines one is 0. | `test_a_headline_line_set_to_zero_is_held` (`test_hardening.py`) |
| Foreign issuers' 20-F and 40-F facts (IFRS concepts, no filing window) had none of the checks: revenue x10 and flipped profits were served at SAP, Philips, Barrick and RBC, and a 10-Q relabelled 20-F and re-dated was served fresh. Their facts are left out, IFRS facts with them, and a filer with nothing else is named as such. | `test_a_filing_relabelled_as_a_twenty_f_or_ifrs_facts_are_not_served` (`test_hardening.py`) |
| Synthetic: one line of a filing moved, x10, to an accession of its own with the filing's date and form. It sat outside its filing's relations and was served; both parts are now held whole. A same-day amendment that re-files every line (CVX's 10-Q/A of 2022-05-04, the one genuine pair) holds nothing. | `test_lines_moved_to_an_accession_of_their_own_hold_both_parts` (`test_hardening.py`) |
| An accession of null or 5 was read as "None" or "5", a filing of its own; a null form was dropped without a word. Every genuine fact carries both as strings (1.38 million facts of 45 filers): such a row is malformed. | `test_a_fact_without_a_string_accession_or_form_is_malformed` (`test_hardening.py`) |
| Synthetic: the newest 10-K's revenue x10 with its period end moved a day earlier. It no longer paired with its column, so the checks that would hold it skipped it (AAPL, MSFT served fresh); no genuine headline fact of an original filing ends 1 to 14 days off its column (109,868 of 45 filers). | `test_a_headline_cell_dated_a_day_off_its_column_is_held` (`test_hardening.py`) |
| Synthetic: the newest 10-K's revenue relabelled EUR, JPY or shares, its comparative left in USD. The unit check judged the concept across filings, and the filing still reported it in USD, so it was served; of 552,004 genuine concept-filing pairs none carries a current-period cell only in another currency. A euro debt face amount at a comparative date and an award term in years ('pure') are served. | `test_the_current_cell_alone_relabelled_out_of_the_reporting_currency_is_held` (`test_hardening.py`) |
| Synthetic: a first-quarter 10-Q whose quarter flows equal the last 10-Q's (MSFT's April quarter re-served as September's, 71 of 74 lines; NKE and CSCO in part). Its previous original filing is the 10-K, with no quarter flows, so nothing compared them; against the last 10-Q the largest genuine share is 0.333 (2,174 10-Qs). | `test_a_first_quarter_carried_from_the_last_ten_q_is_held` (`test_hardening.py`) |
| A facts map sent as a list read as "no facts" (not found), and a concept whose units were null or a list was dropped without a word (META served without revenue). Every genuine body has a facts map and every concept a units map: the first is a malformed payload (an outage), the others malformed rows. | `test_company_facts_of_the_wrong_shape_are_refused` (`test_hardening.py`) |
| Synthetic: the newest revenue x10 with its start removed (a flow reported at a date), or equity x10 given a start (a balance over a period). Each check pairs a fact with others of its kind, so both were served fresh (AAPL, MSFT, AMZN, WMT, KO, JNJ), the revenue beside its genuine cell; no genuine headline fact of 45 filers has the other period type. | `test_a_headline_line_given_the_other_period_type_is_held` (`test_hardening.py`) |
| Synthetic: the newest net income x10 with its start moved a day or five, a period no other line reports beside the filing's own year (MSFT, AMZN, KO quarter net income, diluted EPS, served fresh). A headline period of its own a quarter from the filing's periods (ORCL's fourth-quarter revenue in its 10-K) is served. | `test_a_headline_cell_whose_start_moved_a_few_days_is_held` (`test_hardening.py`) |
| Synthetic: the newest 10-K's revenue x10 moved to RevenueFromContractWithCustomerExcludingAssessedTax, its comparative left under Revenues (AAPL, MSFT served at ten times). No genuine original filing of 45 filers carries a headline flow's current cell alone under one tag and the comparatives under another. | `test_current_revenue_moved_to_another_revenue_tag_is_held` (`test_hardening.py`) |
| Synthetic: the newest 10-K's net income (x10, or as filed) dated three years back, or its assets x10 dated a year before the last balance sheet: a period no other line of the filing reports, and the line has no current cell while the rest of the column does (GE's, AMZN's, TSLA's, GOOGL's quarter figures dated the quarter before, served fresh). The filing's own comparatives are served; of 102,056 genuine headline facts of earlier periods one is held (HAS's 2015 third-quarter revenue, dated as its second quarter). | `test_a_current_cell_moved_onto_an_earlier_period_is_held` (`test_hardening.py`) |
| Synthetic: the newest 10-Q's equity x10 dated at the last quarter end, a date the filing's equity statement reports for other lines, so the period is not one of its own (TSLA, GE, PEP, served fresh). The last 10-Q reported equity at that date at a tenth of it: held. The same cell moved as filed (a 10% change) is the D-039 limit and is served. | `test_a_balance_moved_onto_the_last_quarter_end_is_held_against_the_earlier_filing` (`test_hardening.py`) |
| Synthetic: a learned table (a UTB rollforward: closing = opening + additions - settlements) of three years, one of them all zeros. A row of zeros balances under every sign, and the sign learner divided by its largest term, an untyped ZeroDivisionError that escaped the fetch (genuine at EIX, RGLD and eight more of 78 filers outside the calibration). The zero year now tells no sign apart, and the other two still learn them. | `test_a_table_of_zeros_teaches_no_sign_and_does_not_crash` (`test_hardening.py`) |
| The newest filing's current net income removed and its comparative set to 5e-324: the moved-back check divided the figures and the quotient underflowed to 0 (an untyped ZeroDivisionError). It compares without dividing, and the comparative, 1e-313 times what the earlier filing reported, is held. | `test_a_subnormal_comparative_of_a_moved_line_is_judged_not_a_crash` (`test_hardening.py`) |
| The newest net income copied into the srt taxonomy x1.2: duplicates were keyed on taxonomy, so both values were served fresh. No concept, unit, period and filing appears in two taxonomies in 2.53 million facts of 123 filers. | `test_a_fact_copied_into_another_taxonomy_is_refused` (`test_hardening.py`) |
| A check that cannot judge the facts (a division by zero, an overflow, a math domain error) refuses the response as a data-quality error rather than escaping as a raw exception that no caller or breaker expects (round 51: a domain error, a ValueError, became an outage). | `test_an_arithmetic_error_in_the_checks_is_a_typed_refusal` (`test_hardening.py`) |
| Synthetic: one row of AAPL's filings list given another form (a Form 144 as a 10-K, an 8-K as a 10-Q, a Form 4 as an 8-K, the newest 10-Q as a 10-K): each was served. A 10-Q or 10-K row reports on a period and its document is described as its form, and an 8-K lists its items, on every one of 29,011 genuine rows of 16 filers. | `test_a_filings_row_relabelled_another_form_is_refused` (`test_hardening.py`) |
| Synthetic: the newest 10-Q's report date removed: a periodic row with no report date passed every date check. | `test_a_periodic_filing_with_no_report_date_is_refused` (`test_hardening.py`) |
| Synthetic: the newest AMZN filing's current cells of diluted EPS, cash or equity moved x10 to another tag of its family, the comparatives left behind (a tag the filer already reports there is refused as a duplicate). The moved-tag check took only headline flows on both sides; it now takes balances and any tag sharing the lost line's leading word. Genuine filings lose a headline line only beside lines of other families (61 footnote facts at 6 of 45 filers), which it leaves served. | `test_a_headline_lines_current_cells_moved_x10_to_another_tag_are_held` (`test_hardening.py`) |
| Synthetic: every start, end and filed date of AMZN's newest 10-Q moved forward 31, 61 or 80 days (a move of about a year is the next row's), its values and its filing lag kept: old figures were served fresh under the next period's dates. The filing no longer reports a balance on the last 10-K's year end nor a flow from the day after it, which 6,052 of 6,057 genuine original filings of 123 filers do (the 5 others follow a transition report, a change of fiscal year), so the whole filing is held (and the response, left with figures to March, is refused as stale). | `test_a_whole_filing_dated_forward_is_held` (`test_hardening.py`) |
| Synthetic: AMZN's newest 10-Q with each line's current cell and its comparative (a flow a year earlier, a balance on the last year end) exchanged, flows, balances or both: last year's figures were served as current. On 6,301 genuine filings of 123 filers at most 0.25 of a filing's flows and 0.53 of its balances equal what was first reported for their comparative period; here all do, so the whole filing is held (and the response, left with figures to March, is refused as stale). | `test_a_filings_current_and_comparative_columns_exchanged_are_held` (`test_hardening.py`) |
| Synthetic: a 10-K for 2024, then a 10-Q whose balances and flows start from a new year end (2025-03-31) after a transition report filed on 2025-05-20: genuine at VFC, MG and RGLD, whose 5 such filings touch no old year end. Without the transition report the 10-Q is judged against 2024-12-31 and fails; with it, it is not judged. | `test_a_filing_after_a_change_of_fiscal_year_is_not_judged_against_the_old_year_end` (`test_hardening.py`) |
| Synthetic: every fact of AMZN's newest 10-Q set to 0: the headline lines were held but its other 200-odd facts (EPS, debt, goodwill) were served as zeros. Of 6,361 genuine filings of 123 filers with 50 or more current-column facts at most 0.29 of them are 0, so a filing half zeros or more is held whole. | `test_a_newest_filing_with_every_value_zero_is_held` (`test_hardening.py`) |
| Synthetic: every dollar fact of every AMZN filing multiplied by 1000 (per-share figures too), or by 10 or 0.001 with EPS left: the filer's own assets, against which the size bounds are set, slipped with it. Total assets of hundreds of trillions are no company's (ten times JPM's 5.09 trillion is the bound), and EPS x diluted shares sits within 10^0.35 of net income at all 117 filers of 123 that report the three; neither history is served. | `test_a_whole_history_rescaled_is_not_served` (`test_hardening.py`) |
| Synthetic: every dollar fact of AMZN's newest 10-Q multiplied by 0.43, current and comparative alike: another registrant's filing under AMZN's accession (META's 10-Q served under GOOGL's), or a whole filing keyed with a non-decimal factor, breaks no identity. Its comparatives agree with none of AMZN's earlier figures; of 5,912 genuine filings of 123 filers with 50 or more comparatives at most 0.71 disagree (GE's 2023 10-K, after a spin-off), so a filing with 0.9 or more disagreeing is held whole. | `test_a_filing_whose_comparatives_match_none_of_the_companys_figures_is_held` (`test_hardening.py`) |
| Synthetic: one AMZN fact's start set to 0001-01-01: the checks' date arithmetic overflowed and every fact of the company was refused. The earliest genuine date of 2.53 million facts is 1900-01-01, so the row is set aside. | `test_a_fact_dated_before_1900_is_set_aside_not_the_whole_company` (`test_hardening.py`) |
| Synthetic: AMZN's newest 10-Q replaced by its 10-Q of a year earlier, every start and end moved forward 364 to 366 days, the newest filing's accession, form and filing date kept: a year-old quarter was served fresh as the current one (AAPL's 2025 10-K served 416.2B of revenue for 478.8B). A shift of a year lands on a fiscal year end again and keys no comparative exactly, but its current figures are the company's own of a year earlier: of 6,025 genuine filings of 123 filers with 20 or more current cells that have a year-earlier value at most 0.19 equal it, so a filing half or more equal is held whole. | `test_last_years_filing_re_dated_a_year_on_is_held` (`test_hardening.py`) |
| The newest row's primary document null (served as a URL ending in "None"), its accession empty, its filing date the integer 20261019 (coerced to a date) or its form a number: every one of 28,010 genuine rows of 15 filers carries a non-empty string there, so the row fails the schema and the list is refused, as for any row that cannot be a filing. (An empty primary document is EDGAR's for a filing with none, and is served unlinked.) | `test_a_filings_list_row_with_a_value_of_the_wrong_type_is_rejected` (`test_hardening.py`) |
| Synthetic: in AMZN's newest 10-Q, the current column's EPS divided and its share counts multiplied by 10, 100 or 0.1, the filing's comparatives left as reported: EPS, shares and net income stay consistent, and diluted EPS was served at a tenth (AAPL 0.898 for 8.98). A genuine split restates the comparatives with it; of 17,249 genuine current share cells of 123 filers none of the 45 calibrated lies 10^0.75 from its own comparative (9 small filers' 19 filings do), and EPS moved inversely with them against net income, so the filing's current share counts and per-share figures are held. With only the weighted-average counts multiplied (cover and outstanding counts as filed) it is held the same way. | `test_a_split_keyed_into_the_current_column_alone_is_held` (`test_hardening.py`) |
| Synthetic: a 10-Q/A filed five days after AMZN's newest 10-Q, carrying its facts with every dollar figure x0.43, x2 or x0.8, or its current and comparative values exchanged: the whole-filing rules judge originals only, and the amendment, filed later, was served beside them (assets 534.7B for 1,243.4B). Of 65 genuine amendments of 123 filers with 50 or more dollar facts an original reported earlier, at most 0.35 disagree with it by more than 1% and a million dollars (AAPL's 2010 10-K/A); an amendment 0.6 or more disagreeing is held whole. | `test_an_amendment_that_disagrees_with_most_of_the_original_is_held` (`test_hardening.py`) |
| Synthetic: one key of AMZN's company facts changed, so a line's whole history moves to another unit (net income as EUR or shares, assets as shares, diluted shares as USD, EPS as USD): no earlier filing keeps the old unit to compare with, and 423 net income facts were served as EUR. Of 2.53 million genuine facts of 123 filers none is a share count in a currency, EPS in a currency or in shares, or a money headline outside its filing's reporting currency (with none beside it), so every relabelled fact is held. | `test_a_line_relabelled_across_its_whole_history_is_held` (`test_hardening.py`) |
| Synthetic: the facts of AMZN's newest 10-Q relabelled 10-K, or of its newest 10-K relabelled 10-Q, values and periods kept: served under the wrong form (MSFT's, PG's and AMZN's quarter as an annual report). A 10-K's period ends on an anniversary of the previous 10-K's year end and a 10-Q's never does: of 1,445 genuine 10-Ks of 123 filers 3 end more than 10 days off it and of 4,650 10-Qs 2 end within 10 days of it, all at the 3 filers that moved their fiscal year, whose later 10-Ks end off the old year end. | `test_a_filing_relabelled_as_the_other_form_is_held` (`test_hardening.py`) |
| Synthetic: every value of AMZN's cash and cash equivalents divided by 10, in every filing: each check that compares the line with its own history moves with it, and 33 of 43 filers served their newest cash at a tenth. Cash is most of cash and restricted cash: of 89 genuine filers of 123 reporting both, the lowest median share is 0.495, so a median below 0.25 holds both lines. | `test_cash_keyed_a_tenth_across_its_whole_history_is_held` (`test_hardening.py`) |
| Synthetic: every value of AMZN's revenue line multiplied by 10, in every filing (WMT's nine months served as 5,545B): no comparison of the line with its own history sees it. Of 116 genuine filers of 123 the highest median of annualised revenue over total assets is 3.8, so a median above 10 holds the line; a filer turning its assets over less than once a year keeps a history keyed ten times inside the genuine range (D-039). | `test_revenue_ten_times_across_its_whole_history_is_held_where_assets_anchor_it` (`test_hardening.py`) |
| Synthetic: a low-turnover filer's statement over eight years (revenue, cost of goods, SG&A, operating income, assets 4x revenue, as PG's 0.65 turnover), its revenue keyed by ``factor`` in every filing. Turnover stays inside the genuine range at x10; the statement does not: operating income = revenue - cost - SG&A closes only with revenue divided by 10 (or 0.1). Of 186 genuine revenue lines of 123 filers, none closes more than 0.15 of its periods rescaled; as filed (factor 1) nothing is held. | `test_revenue_whose_income_statement_closes_only_rescaled_is_held` (`test_hardening.py`) |
| The newest filing's diluted EPS or diluted share count set to 5e-324: the EPS level and share-jump checks took the log of a quotient that underflowed to 0, and the domain error (a ValueError) became an outage that opened the breaker. The logs are taken apart: the fact is judged, never served, and the response is not an outage. | `test_a_subnormal_eps_or_share_count_is_judged_not_an_outage` (`test_hardening.py`) |
| Synthetic: every value of AMZN's total assets and total liabilities and equity multiplied by 10, in every filing: the two still agree with each other and with their own history, and the identity liabilities and equity = liabilities + equity, broken in every filing, read as the filer's convention (43 of 43 filers served assets ten times). An identity that closes under half of its periods as filed but in most of them with one material term a power of ten off has that term keyed wrong throughout: of 1,467 identity lines of 122 genuine filers none closes more than 0.17 of its periods so. | `test_assets_and_its_twin_ten_times_across_their_whole_history_are_held` (`test_hardening.py`) |
| Synthetic: AMZN's newest 10-Q relabelled 10-K (or its newest 10-K relabelled 10-Q) beside one cover fact under a made-up accession with form 10-KT, filed the day before: the transition report switched the year-end check off and the relabelled filing was served whole (JPM 789 facts, AAPL 463). A transition report counts only at the company's own size: the 3 genuine ones of 123 filers carry 0.76 to 2.5 times their filer's median dollar facts. | `test_a_stray_transition_fact_does_not_excuse_a_relabelled_filing` (`test_hardening.py`) |
| Synthetic: a company's 10-Qs of 100 dollar facts each; a 10-KT of 60 counts as its fiscal-year change, one cover fact under form 10-KT does not. | `test_only_a_transition_report_of_the_companys_size_counts` (`test_hardening.py`) |
| Synthetic: AMZN replayed in January 2027, when its newest filing (the 10-Q filed 2026-07-31) is stale, beside a "10-Q" under a new accession carrying three facts: a cover share count, total assets at the last year end as filed and a made-up total assets for 2026-09-30. The stub made the company fresh and served the made-up figure (XOM, C). An original filing of under a fifth of the filer's own median size is no filing of the company's: of 5,738 genuine originals of 119 filers with 3 or more earlier ones of their form, the smallest is 0.41 of it. | `test_a_stub_filing_does_not_make_a_stale_company_fresh` (`test_hardening.py`) |
| Synthetic: the recorded filings list's primary-document column moved one row: 10-Qs and 10-Ks pointed at other filings' documents (a Form 4 rendering, an 8-K, a prospectus) and were served. A 10-Q's or 10-K's primary document is an .htm page not named for another form: all 414 of the 15 recorded lists' are, and 14,771 of their other filings' documents are named for their form. | `test_a_filings_list_with_its_documents_shifted_a_row_is_refused` (`test_hardening.py`) |
| The newest filing accepted 6 days before its filing date, as a Citigroup 424B2 genuinely was across Christmas 2025 (its whole list of 13,975 rows was refused at a 5-day bound): served. 9 days before, no filing of 28,010 genuine rows of 15 filers: the row fails the schema and the list is refused. | `test_a_filing_accepted_across_a_holiday_break_is_served` (`test_hardening.py`) |
| Synthetic: the newest row of the recorded filings list accepted at 22:10 UTC and dated the next business day (or 6 days on, across a holiday break), fetched at 22:30 UTC. EDGAR dates an acceptance after 17:30 Eastern on the next business day: 1,014 of 28,010 genuine rows of 15 filers were accepted between 21:00 and 24:00 UTC the day before their date, and the whole list was refused as dated in the future until midnight. The response is dated no later than today; a filing dated more than 8 days ahead is still refused. | `test_a_filing_accepted_this_evening_and_dated_ahead_is_served` (`test_hardening.py`) |
| AMZN's company facts fetched at 23:30 UTC on the day before its newest 10-Q's filing date, as if just after its evening acceptance (round 52: COST's facts were refused whole until midnight, then served fresh). The facts of the filing dated tomorrow are served and the response is dated today. | `test_company_facts_of_a_filing_accepted_this_evening_are_served` (`test_hardening.py`) |
| Synthetic: AMZN as a CAD filer, served clean, then cash /10 or total assets and total liabilities and equity x10 across their whole history. The rules that judge dollar facts skipped a filer reporting in CAD (round 52: at Imperial Oil a stub filing, an amendment x0.43, cash /10 and the balance sheet x10 across its history and a newest SG&A x10 were all served); the checks now judge each company in its most common currency. | `test_a_filer_reporting_in_another_currency_is_judged_in_it` (`test_hardening.py`) |
| Synthetic: the newest AMZN filing's revenue (or cost of sales) moved to a tag of the same line the filer never used, or reported again under it beside its own tag, times 10; at x1 (a genuine tag switch) it is served. With no history of the new tag no check compared it (round 53: AAPL's revenue served as 4,788B for 479B, at 17 of 38 filers moved and 5 of 14 added beside; AMZN's own relations held it before, and the synthetic case below shows the gap). The same period under two tags of one line is the same figure or near it: a line of a filing a power of ten off its siblings' figures for most of its periods, agreeing with none, is held. On 122 genuine filers it fires on 15 facts at 5, all but two already held (a 2017 long-term debt of 5,892,016 beside 5,860,049,000); one is an over-hold (a 2012 cash part near a tenth of cash and equivalents). | `test_a_line_keyed_ten_times_under_a_sibling_tag_is_held` (`test_hardening.py`) |
| Synthetic: seven 10-Ks report revenue under one tag, each with last year's comparative; the newest reports it under a revenue tag never used before (or again beside its own), times 10 or a tenth. With no history of the new tag no other check compares it (round 53: served at 17 of 38 filers); its comparative a power of ten off the figure the line's own tag reported for that year holds the newest filing's line whole. At x1 it is served. | `test_a_newest_revenue_keyed_ten_times_under_a_tag_never_used_is_held` (`test_hardening.py`) |

### CFTC Commitments of Traders

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) negative open interest and mark price are quarantined. | `test_negative_open_interest_and_mark_price_are_quarantined` (`test_hardening.py`) |
| (no docstring) cftc futures only must be boolean and order is checked. | `test_cftc_futures_only_must_be_boolean_and_order_is_checked` (`test_hardening.py`) |
| (no docstring) cot short side corruption blocks. | `test_cot_short_side_corruption_blocks` (`test_hardening.py`) |
| 11-03 has not happened; positions of Tue 10-20 are not published until Fri 10-23. | `test_cot_rows_from_the_future_or_before_release_are_refused` (`test_hardening.py`) |
| (no docstring) cot rows for another market are rejected. | `test_cot_rows_for_another_market_are_rejected` (`test_hardening.py`) |
| (no docstring) cot empty scaled and wrong kind rows. | `test_cot_empty_scaled_and_wrong_kind_rows` (`test_hardening.py`) |
| (no docstring) short cot window is still checked. | `test_short_cot_window_is_still_checked` (`test_hardening.py`) |
| Every position field and open interest of the newest weeks x10, x1000 or /10 (and the newest three of them halved again): each row still balances, and the weeks after the first sit at the new level, so only the shift itself shows it; every week of the shift is held, however many weeks share it and whatever genuine extreme move (the E-mini S&P quarterly roll) or second slip falls inside it, and with the newest weeks held the response is too old to serve. | `test_cot_weeks_after_an_implausible_shift_that_stays_are_all_quarantined` (`test_hardening.py`) |
| Long and short swapped in every category of the newest week (or four): every net position reversed, every magnitude plausible. The row still prints each position's share of open interest, which the swapped positions no longer give, so the rows fail validation and the response is refused. | `test_cot_long_and_short_swapped_are_refused` (`test_hardening.py`) |
| The recorded rows' positions give the shares of open interest they print (to the CFTC's one decimal). | `test_cot_rows_printing_their_shares_pass_untouched` (`test_hardening.py`) |
| The newest week (or three) a verbatim copy of the week before, only the date moved on: a stalled feed, not a report. The copies are held, so the response is as old as the last genuine week. | `test_cot_weeks_copied_from_the_week_before_are_held` (`test_hardening.py`) |
| Long and short swapped in every category of the newest week (or three) together with their printed shares of open interest, so the shares still agree: the positions no longer move from the week before by the changes the row prints, so the swapped weeks are held and no reversed net is served. | `test_cot_long_short_swapped_with_their_shares_is_held` (`test_hardening.py`) |
| A week whose positions were swapped breaks its own printed change and the next week's, but the weeks either side reconcile through both weeks' printed changes: only that week is held. | `test_one_wrong_cot_week_inside_the_window_is_held_alone` (`test_hardening.py`) |
| Rows re-keyed under the code asked for but carrying another commodity's code (a market code begins with its commodity code on every recorded row) are rejected; several names for one code are reported. | `test_cot_rows_of_another_commodity_under_the_code_asked_are_rejected` (`test_hardening.py`) |
| The newest week's other-reportables spreading x2: alone it disagrees with its printed share of open interest (all 960 recorded spreading shares are within 0.05 points), so the row fails the schema; moved with its share, it no longer follows from the week before by its printed change (all 944 recorded within 1 contract), so that week is held. | `test_a_cot_spreading_position_off_its_printed_share_or_change_is_not_served` (`test_hardening.py`) |
| The newest week dated the Monday before its Tuesday (no holiday), or the Wednesday or Thursday after it: of 360 recorded rows 354 are Tuesdays and 6 the Monday before Veterans Day, so the row is malformed (it was served as of that day). A Monday before a Tuesday federal holiday stands. | `test_a_cot_week_dated_off_its_tuesday_fails_the_schema` (`test_hardening.py`) |
| (no docstring) cftc blocking conditions. | `test_cftc_blocking_conditions` (`test_adapters_unit.py`) |
| (no docstring) cftc rejects bad params before any request. | `test_cftc_rejects_bad_params_before_any_request` (`test_adapters_unit.py`) |
| Synthetic: every row's report date moved back 7 days (a Tuesday still), the rows' ids left as they were. The window was served fresh with each week labelled as the one before; each id names its true report date and market code (360 of 360 recorded rows), so the rows are malformed. | `test_a_cot_window_dated_back_a_week_fails_its_row_ids` (`test_hardening.py`) |

### Treasury yield curve

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) impossible treasury yield is quarantined. | `test_impossible_treasury_yield_is_quarantined` (`test_hardening.py`) |
| (no docstring) non finite treasury yield blocks. | `test_non_finite_treasury_yield_blocks` (`test_hardening.py`) |
| (no docstring) treasury rows from another year are rejected. | `test_treasury_rows_from_another_year_are_rejected` (`test_hardening.py`) |
| (no docstring) unconfirmed latest treasury move is quarantined. | `test_unconfirmed_latest_treasury_move_is_quarantined` (`test_hardening.py`) |
| (no docstring) treasury gaps warn and a frozen curve blocks. | `test_treasury_gaps_warn_and_a_frozen_curve_blocks` (`test_hardening.py`) |
| In early January the year's file holds a few days; the previous year's file gives the QA its history. | `test_early_year_treasury_file_gets_last_year_as_context` (`test_hardening.py`) |
| (no docstring) impossible latest fred daily yield is held. | `test_impossible_latest_fred_daily_yield_is_held` (`test_hardening.py`) |
| A body cut off anywhere (between rows, losing the year's oldest days, or inside a row, leaving a short row or a number cut short such as "4." for 4.45) is refused as an outage, never served as a fresh but partial or wrong curve. | `test_a_truncated_treasury_file_is_refused_at_every_cut` (`test_hardening.py`) |
| Every day's 10-year yield divided by 10 (0.4% between a 5% 7-year and a 5.5% 20-year), or the 2-year doubled: each day's own curve contradicts it although the tenor's own series is smooth, so the tenor is quarantined on every day and the rest of the curve is served. | `test_a_tenor_off_the_curve_on_every_day_is_quarantined` (`test_hardening.py`) |
| Every tenor of the latest days x2 or /10 (and of the newest three of them by a second factor, part of the way back): each day's curve keeps its shape, and the move into those days (several points) is far beyond any daily move, so all of them are held rather than taken as a new level, and the response is refused as too old rather than served fresh. | `test_the_whole_curve_keyed_in_another_unit_on_the_latest_days_is_quarantined` (`test_hardening.py`) |
| Adjacent tenors keyed in the wrong unit together on every day (7Y and 10Y doubled, the 20Y and 30Y /10, 2Y-5Y /10): each sits beside a tenor that shares its error, but the run sits off the band of the tenors around it, so the run is quarantined on every day and the rest of the curve served. (Three or more end tenors, the bills doubled, split the curve into blocks the file cannot arbitrate: see the split-curve test.) | `test_adjacent_tenors_off_the_curve_together_are_quarantined` (`test_hardening.py`) |
| A row dated the retrieval day, retrieved before that day's 15:30 New York quotes the curve is read from: the session has not happened yet, so the row is refused like the other sources' future rows, not served fresh. | `test_a_treasury_curve_for_a_session_not_yet_quoted_is_refused` (`test_hardening.py`) |
| The 10-year yield of the newest days x10, x3 or /10: a move of several points in a day never happens, so every one of those days is held rather than taken as a new level after the first few. | `test_fred_daily_yields_keyed_in_another_unit_on_the_latest_days_are_held` (`test_hardening.py`) |
| DGS10's newest observation is a week old while ``last_updated`` says yesterday (a revision, a metadata edit): freshness runs from the observation plus the publication lag, so the yield is not labelled fresh. | `test_a_week_old_fred_daily_yield_is_not_fresh_because_the_series_was_touched` (`test_hardening.py`) |
| Every tenor from 2Y (or 1Y) out keyed /10 or x2 on every day, the bills genuine, or the bills alone scaled: the day's curve breaks into two blocks of several tenors and the file cannot say which was keyed wrong, so no day is served (the smaller block is not the wrong one when the slip covers most tenors). | `test_a_curve_split_into_two_disagreeing_blocks_is_held_whole` (`test_hardening.py`) |
| A curve repeated for the next six days inside the year is held on those days; a row dated a Saturday is refused (Treasury never publishes one); a row dated Labor Day is held (the bond market also closes). | `test_treasury_copied_curves_weekend_and_holiday_rows` (`test_hardening.py`) |
| The newest three days repeating the day before (no two genuine consecutive days share more than 12 of 14 tenors), and the newest bars repeating the bar before in open, high, low and volume with the close nudged: copies, held, so the responses are only as fresh as the genuine rows. | `test_treasury_near_copies_and_kraken_near_copy_bars_are_held` (`test_hardening.py`) |
| The newest three days carrying the curves of three or five rows earlier: no two recorded days share every tenor (20,100 pairs, at most 12 of 14), so each replayed day is held, not only a copy of the day before, and with the newest days held the curve is refused as stale. | `test_treasury_newest_days_replaying_older_curves_are_held` (`test_hardening.py`) |
| (no docstring) treasury curve. | `test_treasury_curve` (`test_adapters_unit.py`) |
| The newest day's 10-year yield left blank: the response is dated by the day before's full curve (labelled stale where that is too old), and a warning now names the missing tenor. | `test_a_treasury_newest_day_missing_a_tenor_is_dated_back_with_a_warning` (`test_hardening.py`) |
| Synthetic: the newest one or three days' curves mirrored (1M takes 30Y's yield, 30Y 1M's, and so on), or their 1M and 30Y (1.32 points apart) exchanged. Each tenor moves less than 1.5 points and the mirrored curve is smooth, so three such days were served fresh; a spread between two tenors moving more than 1.5 points in a day (at most 0.22 in the recorded 2026 file) holds those days. No changed yield is served (or the response is refused as stale). | `test_a_treasury_curve_twisted_on_its_newest_days_is_held` (`test_hardening.py`) |

### Kraken Futures (bars and derivatives)

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) bad print on latest kraken candle is quarantined. | `test_bad_print_on_latest_kraken_candle_is_quarantined` (`test_hardening.py`) |
| (no docstring) stale symbol cannot ride on a fresh one. | `test_stale_symbol_cannot_ride_on_a_fresh_one` (`test_hardening.py`) |
| (no docstring) kraken intraday bars are judged from their close. | `test_kraken_intraday_bars_are_judged_from_their_close` (`test_hardening.py`) |
| (no docstring) kraken wick volume and three bar bad prints are quarantined. | `test_kraken_wick_volume_and_three_bar_bad_prints_are_quarantined` (`test_hardening.py`) |
| (no docstring) kraken mark index gap funding bound and missing symbol. | `test_kraken_mark_index_gap_funding_bound_and_missing_symbol` (`test_hardening.py`) |
| (no docstring) kraken future ticker gap and misaligned bar. | `test_kraken_future_ticker_gap_and_misaligned_bar` (`test_hardening.py`) |
| (no docstring) short kraken windows are still checked for bad prints. | `test_short_kraken_windows_are_still_checked_for_bad_prints` (`test_hardening.py`) |
| ``since_ms`` = the last stored bar: only a few bars are new, but QA still sees 30 of history. | `test_incremental_kraken_polls_since_the_last_bar_are_checked` (`test_hardening.py`) |
| (no docstring) unlisted eia series hold impossible latest and kraken overflow is typed. | `test_unlisted_eia_series_hold_impossible_latest_and_kraken_overflow_is_typed` (`test_hardening.py`) |
| (no docstring) hole at the start of a since window is reported. | `test_hole_at_the_start_of_a_since_window_is_reported` (`test_hardening.py`) |
| (no docstring) kraken gaps before since do not block and a bad first bar is reported. | `test_kraken_gaps_before_since_do_not_block_and_a_bad_first_bar_is_reported` (`test_hardening.py`) |
| The mark price (with its index, or with every price of the ticker) x10 or /10: the mark-index gap cannot see a pair moved together, but the ticker's own last trade, bid and ask, the index on the pair's other contracts and the ticker's relative funding can. Mark, index and funding are held; open interest is still shown when only the mark moved, and held with the rest once the index is off the pair's other contracts (the ticker's identity is then in doubt, round 38). | `test_kraken_mark_keyed_a_digit_off_is_held_with_what_it_feeds` (`test_hardening.py`) |
| The absolute funding figure x100, sign-reversed or halved, the relative one genuine: the served rate (absolute over mark) disagrees with the ticker's own relative funding, so the funding rate is held and the rest shown. | `test_kraken_absolute_funding_slipped_alone_is_held` (`test_hardening.py`) |
| (no docstring) kraken recorded tickers pass the mark and funding checks. | `test_kraken_recorded_tickers_pass_the_mark_and_funding_checks` (`test_hardening.py`) |
| Candle 20 repeated on the next seven days, or nine closes frozen at one price (the range widened to stay sane) inside the window: no market prints the same candle, or the same daily close nine days running. | `test_kraken_candles_copied_forward_or_with_frozen_closes_are_held` (`test_hardening.py`) |
| Every price of PF_XBTUSD and its absolute funding scaled together (consistent with each other): only the index the pair's other contracts carry (within 0.03% of each other on the recording) shows it, so mark, index and funding are held. (Where the pair has other contracts: 5 of 207 PF_ pairs. On a single-contract pair, see round 44 below.) | `test_kraken_ticker_scaled_whole_is_held_against_the_pairs_index` (`test_hardening.py`) |
| (no docstring) a suspended kraken contract is not shown. | `test_a_suspended_kraken_contract_is_not_shown` (`test_hardening.py`) |
| An equity's daily bars with an extra bar on a Saturday and on Labor Day (synthetic prices): neither is a session's bar, so both are held and the genuine bars served. | `test_twelvedata_bars_on_days_the_market_does_not_trade_are_held` (`test_hardening.py`) |
| Kraken's candles open at the previous close (59 of 59 recorded): the newest three keyed x0.9, the newest open x1.15, or a middle candle x1.1 all break the chain, so the bars in doubt are held and none of the seeded figures served. | `test_kraken_candles_that_break_the_open_close_chain_are_held` (`test_hardening.py`) |
| Every recorded perpetual's mark is within 1% of its index: a mark x1.05 (its funding moved with it) is held with what is derived from it. | `test_a_mark_five_percent_off_its_index_is_held` (`test_hardening.py`) |
| PF_XBTUSD's index x1.009 alone: the pair's other contracts carry indexes within 0.03% of each other, so it is held with the mark and funding (bound 0.3%). | `test_a_kraken_index_slipped_alone_past_its_pairs_spread_is_held` (`test_hardening.py`) |
| The newest candle sent twice: CCXT keeps one, and the response says so rather than passing over it. | `test_a_kraken_candle_sent_twice_is_reported` (`test_hardening.py`) |
| One ticker's markPrice "NaN" or "Infinity" made CCXT's funding parse raise for every ticker (an outage on the breaker); that ticker is now a rejected row, a typed schema refusal like any malformed ticker. | `test_a_ticker_mark_ccxt_cannot_divide_by_is_a_rejected_row_not_an_outage` (`test_hardening.py`) |
| Synthetic: PF_XBTUSD and PF_ETHUSD exchange `symbol` (their pairs left as they were), so CCXT served ETH's mark, index and open interest as BTC's, fresh. Every recorded ticker's symbol begins with its pair's base and quote, so both are rejected rows and the response is a typed schema refusal. | `test_two_kraken_tickers_with_their_symbols_exchanged_are_rejected_rows` (`test_hardening.py`) |
| Synthetic: PF_ETHUSD's ticker sent as PF_XBTUSD with BTC's pair (and BTC's as ETH's). The marks were held by the pair-index check but ETH's open interest and volume were served as BTC's; a ticker whose index is off its pair's other contracts now has every figure held (no recorded ticker's index is), so the request is refused. (A copy onto a single-contract pair: see round 44 below.) | `test_another_contracts_ticker_under_a_perpetuals_symbol_and_pair_is_held_whole` (`test_hardening.py`) |
| Synthetic: every price of PF_RENDERUSD, its absolute funding and its quote volume scaled together. Its pair has no other contract whose index could show it (202 of 207 PF_ pairs are so), but the exchange quotes trades, bids, asks and 24h prices on the instrument's tick grid (all 211 recorded perpetuals) and the rescaled ones are off it, so every figure of the ticker is held. | `test_a_single_contract_pairs_ticker_rescaled_whole_is_held_off_the_tick_grid` (`test_hardening.py`) |
| Synthetic: PF_JTOUSD's ticker copied under PF_RENDERUSD's symbol and pair (both on 0.0001 ticks): JTO's mark, open interest and funding were served as RENDER's. No two recorded tickers with open interest share their figures, so every figure of the copy is held. | `test_another_contracts_ticker_copied_under_a_single_contract_pairs_name_is_held` (`test_hardening.py`) |
| Synthetic: PF_XBTUSD's index, its mark and index, or every price set to 0: a zero index was served beside a live mark (the mark-index gap is judged only on a positive index). None of the 229 recorded tickers has a price at or below zero, so every figure of the ticker is held. | `test_a_kraken_ticker_with_a_zero_price_is_held_whole` (`test_hardening.py`) |

### EIA weekly inventories

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) impossible eia inventory is quarantined. | `test_impossible_eia_inventory_is_quarantined` (`test_hardening.py`) |
| (no docstring) eia rows for another series are rejected not relabelled. | `test_eia_rows_for_another_series_are_rejected_not_relabelled` (`test_hardening.py`) |
| Week ending Fri 10-16 is released Wed 10-21: fresh until the next release is a day late, blocked a week on. | `test_eia_weekly_freshness_follows_the_release_calendar` (`test_hardening.py`) |
| (no docstring) eia future period and mixed units are refused. | `test_eia_future_period_and_mixed_units_are_refused` (`test_hardening.py`) |
| (no docstring) eia latest value beyond storage capacity is quarantined. | `test_eia_latest_value_beyond_storage_capacity_is_quarantined` (`test_hardening.py`) |
| A stock level cannot halve or grow 50% in a week: a decimal/unit error, held until confirmed (D-031). | `test_impossible_latest_inventory_change_is_held` (`test_hardening.py`) |
| (no docstring) eia nulls unnamed series and error bodies. | `test_eia_nulls_unnamed_series_and_error_bodies` (`test_hardening.py`) |
| (no docstring) short twelvedata and eia windows are still checked. | `test_short_twelvedata_and_eia_windows_are_still_checked` (`test_hardening.py`) |
| (no docstring) eia only weekly and unlisted series on release day. | `test_eia_only_weekly_and_unlisted_series_on_release_day` (`test_hardening.py`) |
| (no docstring) physically impossible weekly storage change is held. | `test_physically_impossible_weekly_storage_change_is_held` (`test_hardening.py`) |
| (no docstring) eia weekly change hold is in the report. | `test_eia_weekly_change_hold_is_in_the_report` (`test_hardening.py`) |
| Crude stocks of several weeks divided by 10 or 100, halved or nearly doubled, either the newest weeks or a block inside the window: the move into them is beyond the series' largest possible weekly change, so every week of the block is held, not only the newest: held newest weeks leave the response too old to serve, and a held block inside the window leaves the newest weeks served. | `test_eia_weeks_keyed_in_another_unit_are_held_wherever_they_sit` (`test_hardening.py`) |
| Crude stocks (thousand barrels, never repeating to the barrel) with the newest week, or three, copied from the week before; the whole series in million barrels under the same unit; the newest week dated a Wednesday: copies and the off-cadence week are held, the unit slip falls under the series' floor and is refused. | `test_eia_stalled_feed_unit_slip_and_off_cadence_weeks_are_caught` (`test_hardening.py`) |
| (no docstring) eia requires key then parses. | `test_eia_requires_key_then_parses` (`test_adapters_unit.py`) |

### FRED macro series

| Seed and the outcome the test asserts | Test |
| --- | --- |
| A monthly value dated the 1st is released weeks later; judged from FRED's last update, not its date. | `test_fred_monthly_value_is_fresh_on_release_day` (`test_hardening.py`) |
| (no docstring) fred and twelvedata refuse a body for another series. | `test_fred_and_twelvedata_refuse_a_body_for_another_series` (`test_hardening.py`) |
| Argentina's 2023 inflation (133.5%) is a genuine record release: shown with a warning, never dropped. | `test_fred_record_percent_release_is_shown` (`test_hardening.py`) |
| (no docstring) fred held latest makes the response only as fresh as what it shows. | `test_fred_held_latest_makes_the_response_only_as_fresh_as_what_it_shows` (`test_hardening.py`) |
| (no docstring) fred projections left out and 400 bodies mapped. | `test_fred_projections_left_out_and_400_bodies_mapped` (`test_hardening.py`) |
| (no docstring) fred trailing holiday row and wrong shape. | `test_fred_trailing_holiday_row_and_wrong_shape` (`test_hardening.py`) |
| (no docstring) fred is off by default and respects copyright. | `test_fred_is_off_by_default_and_respects_copyright` (`test_adapters_unit.py`) |

### Twelve Data bars

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) bad print on latest twelvedata bar is quarantined. | `test_bad_print_on_latest_twelvedata_bar_is_quarantined` (`test_hardening.py`) |
| (no docstring) twelvedata drops forming candle and checks staleness only while open. | `test_twelvedata_drops_forming_candle_and_checks_staleness_only_while_open` (`test_hardening.py`) |
| (no docstring) vendor error codes and calendar from the answer. | `test_vendor_error_codes_and_calendar_from_the_answer` (`test_hardening.py`) |
| (no docstring) weekly equity gaps are detected. | `test_weekly_equity_gaps_are_detected` (`test_hardening.py`) |
| (no docstring) twelvedata http 403 is a plan limit. | `test_twelvedata_http_403_is_a_plan_limit` (`test_hardening.py`) |
| (no docstring) twelvedata bad print at the start of the window is reported. | `test_twelvedata_bad_print_at_the_start_of_the_window_is_reported` (`test_hardening.py`) |
| (no docstring) twelvedata flag key and errors. | `test_twelvedata_flag_key_and_errors` (`test_adapters_unit.py`) |

### Bars (any source)

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) a held bar leaves a hole and never shifts the window. | `test_a_held_bar_leaves_a_hole_and_never_shifts_the_window` (`test_hardening.py`) |
| The newest daily bars (open, high, low and close) multiplied by one factor, and the newest three of them by another (a second slip part of the way back): the move into them is beyond any single-bar move and the series never comes back to where it was, so the bars after it are held however many there are and whatever moves follow, rather than taken as a confirmed level shift. | `test_bars_keyed_in_another_unit_from_some_day_on_are_quarantined` (`test_hardening.py`) |
| A block of daily bars inside the window multiplied by one factor, longer than any bad print: the series comes back to its level after it, so exactly the block is held and the bars either side are served. | `test_a_block_of_bars_keyed_in_another_unit_inside_the_window_is_quarantined` (`test_hardening.py`) |
| Every bar's high x10 (or low /10): the field's own series is smooth, but each bar's high sits 10x above its own open and close, beyond the widest genuine wick (WICK_BOUND), so every bar is quarantined and, with nothing usable left, the response is refused rather than served. | `test_every_wick_keyed_in_the_wrong_unit_is_quarantined` (`test_hardening.py`) |
| (no docstring) bar parameter validation. | `test_bar_parameter_validation` (`test_kraken_unit.py`) |
| (no docstring) forming candle is dropped. | `test_forming_candle_is_dropped` (`test_kraken_unit.py`) |

### Malformed bodies, transport, licence and resilience

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) renamed treasury column is schema drift. | `test_renamed_treasury_column_is_schema_drift` (`test_hardening.py`) |
| (no docstring) malformed responses raise provider down and count as failures. | `test_malformed_responses_raise_provider_down_and_count_as_failures` (`test_hardening.py`) |
| (no docstring) wrong json types from keyed vendors are typed. | `test_wrong_json_types_from_keyed_vendors_are_typed` (`test_hardening.py`) |
| (no docstring) corrupt cache entry is dropped and refetched. | `test_corrupt_cache_entry_is_dropped_and_refetched` (`test_hardening.py`) |
| (no docstring) payload failing qa is not cached. | `test_payload_failing_qa_is_not_cached` (`test_hardening.py`) |
| (no docstring) open circuit stops remaining retries. | `test_open_circuit_stops_remaining_retries` (`test_hardening.py`) |
| (no docstring) kraken maintenance page is an outage and trips the breaker. | `test_kraken_maintenance_page_is_an_outage_and_trips_the_breaker` (`test_hardening.py`) |
| (no docstring) repeated malformed 200s open the circuit. | `test_repeated_malformed_200s_open_the_circuit` (`test_hardening.py`) |
| (no docstring) cached payload never turns a forming bar into a close. | `test_cached_payload_never_turns_a_forming_bar_into_a_close` (`test_hardening.py`) |
| (no docstring) ports unknown params auth errors and market cache. | `test_ports_unknown_params_auth_errors_and_market_cache` (`test_hardening.py`) |
| (no docstring) treasury maintenance page trips the breaker. | `test_treasury_maintenance_page_trips_the_breaker` (`test_hardening.py`) |
| (no docstring) oversized bodies and long retry after are bounded. | `test_oversized_bodies_and_long_retry_after_are_bounded` (`test_hardening.py`) |
| (no docstring) exchange error bodies and corrupt gzip count on the breaker. | `test_exchange_error_bodies_and_corrupt_gzip_count_on_the_breaker` (`test_hardening.py`) |
| (no docstring) rate limited probe is released and auth failures count. | `test_rate_limited_probe_is_released_and_auth_failures_count` (`test_hardening.py`) |
| (no docstring) malformed kraken chart bodies are outages. | `test_malformed_kraken_chart_bodies_are_outages` (`test_hardening.py`) |
| (no docstring) a few malformed ticker rows are left out with a warning. | `test_a_few_malformed_ticker_rows_are_left_out_with_a_warning` (`test_hardening.py`) |
| A 200 KB single-line page where the Treasury CSV should be: the csv reader's field limit error is mapped to a typed ProviderDown (counted on the breaker), not left to escape fetch untyped. | `test_a_csv_field_past_the_reader_limit_is_a_typed_outage` (`test_hardening.py`) |
| A response's own terms can only narrow the adapter's: a right is granted where both grant it, and the longer delay holds (round 34: base.py took an override as given). | `test_a_licence_override_is_never_looser_than_the_adapters` (`test_hardening.py`) |
| (no docstring) cftc parse cache freshness and licence. | `test_cftc_parse_cache_freshness_and_licence` (`test_adapters_unit.py`) |
| (no docstring) derivative symbol validation and unknown symbol. | `test_derivative_symbol_validation_and_unknown_symbol` (`test_kraken_unit.py`) |
| (no docstring) provider errors are typed. | `test_provider_errors_are_typed` (`test_kraken_unit.py`) |
| (no docstring) routed exchange refuses private calls. | `test_routed_exchange_refuses_private_calls` (`test_kraken_unit.py`) |
| (no docstring) cached payload without decoded data is refused. | `test_cached_payload_without_decoded_data_is_refused` (`test_kraken_unit.py`) |
| (no docstring) cftc real rows. | `test_cftc_real_rows` (`test_contracts.py`) |
| (no docstring) sec real filings and facts are point in time. | `test_sec_real_filings_and_facts_are_point_in_time` (`test_contracts.py`) |
| (no docstring) treasury real curve. | `test_treasury_real_curve` (`test_contracts.py`) |
| (no docstring) kraken real bars and derivatives. | `test_kraken_real_bars_and_derivatives` (`test_contracts.py`) |
| Each Socrata dataset ID in the adapter was answered by the live CFTC API in CI (not taken from memory). | `test_every_cftc_dataset_id_is_verified_by_a_real_recording` (`test_contracts.py`) |
| (no docstring) client errors map to typed errors. | `test_client_errors_map_to_typed_errors` (`test_http.py`) |
| (no docstring) rate limited after retries. | `test_rate_limited_after_retries` (`test_http.py`) |
| (no docstring) server errors exhaust and open circuit. | `test_server_errors_exhaust_and_open_circuit` (`test_http.py`) |
| (no docstring) transport errors retry then fail. | `test_transport_errors_retry_then_fail` (`test_http.py`) |
| (no docstring) ssrf guard refuses non allow listed targets. | `test_ssrf_guard_refuses_non_allow_listed_targets` (`test_http.py`) |
| (no docstring) invalid json is provider down. | `test_invalid_json_is_provider_down` (`test_http.py`) |
| (no docstring) daily bars count exchange sessions not calendar days. | `test_daily_bars_count_exchange_sessions_not_calendar_days` (`test_freshness.py`) |
| (no docstring) daily bars skip exchange holidays. | `test_daily_bars_skip_exchange_holidays` (`test_freshness.py`) |
| (no docstring) interval bars are judged from their close. | `test_interval_bars_are_judged_from_their_close` (`test_freshness.py`) |
| (no docstring) market open state per calendar. | `test_market_open_state_per_calendar` (`test_freshness.py`) |
| (no docstring) malformed json non finite constants and bad utf8 are refused. | `test_malformed_json_non_finite_constants_and_bad_utf8_are_refused` (`test_jsonio.py`) |


## Stated limits

Each class below is recorded in D-039 with its measurement or the reason the source has no anchor for it.

### Seeds that are flagged while served

These tests assert a warning, not a hold.

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) cot moderate latest moves are flagged and old gaps do not block. | `test_cot_moderate_latest_moves_are_flagged_and_old_gaps_do_not_block` (`test_hardening.py`) |
| (no docstring) single missing bar warns instead of blocking. | `test_single_missing_bar_warns_instead_of_blocking` (`test_hardening.py`) |
| Assets x1.5 beside liabilities and equity: no rescale or flip explains the break, and a filer's own tagging breaks relations in clean filings too, so the pair is flagged for review (named in the quality report), not held; the filer's other filings close the relation every year. | `test_assets_off_liabilities_and_equity_by_any_factor_is_flagged` (`test_hardening.py`) |
| (no docstring) cross source reconciliation. | `test_cross_source_reconciliation` (`test_quality.py`) |
| A genuine -33% day matches the 3:2 ratio; with no corporate-actions feed it is flagged, not blocking. | `test_split_like_jump_only_warns_without_a_corporate_actions_source` (`test_quality.py`) |

### SEC EDGAR
- Filers outside the 45 calibrated: genuine facts of a newest filing may be held (193 at 21 of 78 others); older filings' share figures at small filers whose share counts jumped (294 at 8, D-036 11r).
- A single line slipped by a power of ten with no relation and no stable ratio to anchor it: dividends per share,
  income tax, equity, capex where the genuine ratio rises fast, inventory or long-term debt where the filer's
  genuine ratio moved or no total liabilities is tagged, and the balance sheet's shares outstanding. (Operating cash flow is tied by the change in cash and held.)
- Non-decimal factors on some lines or on a current column alone (×2, ×1.25, assets ×1.5 against liabilities and equity), and two lines of one filing
  exchanging values: flagged where an identity breaks, not held; a swap inside one sum breaks nothing.
- A copy or carry-forward of fewer than 10 lines of a part, or of under half of them (60% against the previous
  filing): served (MSFT's 2 carried quarter lines).
- A filing date moved earlier but still 7 days or more after its period end, or later but within the filing window
  (200 days for a 10-Q, 150 for a 10-K), and a filing's dates moved back a month (the same lag; held only where its quarter ends under 60 days after the
  filing before).
- A fast grower's newest balance sheet ÷10 over consecutive filings, income statements with every sign reversed,
  historical as-of statements the relations cannot reach, and lines outside any relation.
- Cover share counts at a filer whose genuine counts already sit 10^6 off (MCD).
- One line's sign reversed with no identity to tie it: EPS, treasury stock, income taxes paid, buyback payments
  (each genuinely negative at some filers, and reported with opposite signs by two genuine filings).
- A sign flip in a table that does not close as tagged, or that moves an identity by less than 1% (`Revenues`, bank
  equity components, small OCI and NCI lines, MMM's cash flows).
- A company's first filing mis-scaled whole; a ticker map of 8,000 to 10,442 rows served as complete.
- A footnote flow (not a headline line) relabelled to another period (headline lines: Caught above).
- A current headline cell moved, as filed or slipped by less than 2x, onto an earlier period the filing's other
  lines report.
- The ticker map's CIK mistyped to an unused CIK, or two rows exchanging CIKs.
- Foreign issuers' 20-F and 40-F filings: not served (D-040), so their seeds have nothing to reach.
- A line moved out of its filing into an amendment filed on a later day.
- A comparative cell (not the current period) relabelled alone into another currency.
- Cash-flow lines in no relation whose own history swings by a decimal (debt issued and repaid), unless they sit at
  their held total's step.
- Fiscal-year, fiscal-period and XBRL frame labels served as reported; amendments not bounded by the filing window (they never
  date a response); the filings list carries no freshness.
- A filings-list row rewritten whole as another filing (form, report date, description and items together), and rows removed.
- A filing's current and comparative columns exchanged for a few lines only (under 10 of a kind, or under three-quarters).
- A filing dated forward with a transition report filed between it and the last 10-K.
- A filing re-dated about a year on with fewer than 20 current cells that have a year-earlier value, or with under half of them equal to last year's.
- A whole history rescaled with its per-share figures, leaving total assets under 50 trillion and revenue under 10 trillion dollars.
- A spliced filing, or the company's own filing of two or more years earlier re-dated (VZ, T, GAP, COST, KO 3 or 4 years), with fewer than 50 exactly keyed comparatives or fewer than 0.9 of them disagreeing.
- A split keyed into the current column and its comparatives together, or one of ×5 or less in the current column alone.
- An amendment with fewer than 50 dollar facts its original reported, or under 0.6 of them off it; a stale filer's last 10-Q copied under a new accession within the window; a footnote line in a nonsense unit.
- The cover share count alone at 0.
- One line keyed by a power of ten across its whole history where 11u has no anchor: revenue at a filer turning over its assets less than about once a year whose income statement tags no operating income or does not close as tagged (×10 or ÷10 served in the newest filing at 6 of 43 filers: GE, LLY, PFE, CVX, MRK, and DIS or SBUX; 8 with every revenue tag scaled, adding BRK and GM), cash at a filer reporting cash and restricted cash together on fewer than 4 dates (INTC, LLY, ORCL), and any other line in no relation.
- Sibling tags of one line a power of ten apart by chance are held (one genuine case in 123 filers, an over-hold).
- A company-facts filing re-dated up to 8 days ahead (an evening acceptance is dated up to a holiday break ahead, and the facts carry no acceptance time): admitted and dated today.
- A whole company's currency relabelled consistently (every unit, per-share and cover page included): genuine filers report wholly in another currency (Imperial Oil in CAD).
- Bounds stated as amounts (headlines over 10 or 50 trillion, the 1 billion assets floor) read in the reporting currency, measured on USD and CAD filers only; a 10-K filer in yen or won is not measured.
- A newest 10-K at a genuine change of fiscal year: held as off its year end until a later 10-K shows the move.
- Total assets and its twin keyed ×10 across their whole history where the tagged balance-sheet lines close neither total and no total liabilities is tagged (WMT, NKE, T, DIS: 4 of 43).
- The filings list's accession column shifted a row: the neighbour's accession carries the same year at 28,006 of 28,010 genuine rows and nothing else in the list anchors it.
- Net income's sign flipped in the newest filing where EPS disagrees in sign and no income-to-common line is tagged (COST; 64 of 20,944 genuine periods disagree).

### CFTC
- Every week swapped coherently, a week scaled coherently by a factor the open-interest bounds accept, or positions
  and open interest scaled together across the whole window.
- A dataset without `change_in_*` columns; a row with no `id` (its date is not checked by one).
- A market's name changed coherently on every row, with its code, commodity code and commodity name kept.

### Treasury
- A whole file keyed in another unit (÷10, ×2), and the bills ×10 at low rates.
- Tenor values or headers swapped between close tenors, one tenor frozen for days, a copy with one tenor nudged.
- Two tenors exchanged, or the curve mirrored, where the spread they make moves 1.5 points or less, or over the whole window.
- A whole-curve shift under 1.5 points held over several days (flagged as a large move).
- The newest days relabelled a business day or more later (the empty day is a calendar-gap warning).
- One tenor shifted under 1.5 points from some day on (flagged as a large move from 0.5).

### Kraken
- Open interest scale slips, and an open interest of 0.
- Funding scaled or sign-reversed with its relative figure; 24h volume scaled with its quote volume.
- The newest close slipped alone within the spike bounds, whole-window scale slips, shifts under ×2.5.
- Volume slips, zero volumes and flat candles.
- A mark slip of 3% or less, or an index slip of 0.3% or less.
- A ticker with both its symbol and pair taken from another contract on the same pair.
- A whole ticker rescaled by a power of ten on a pair with no other contract (202 of 207 PF_ pairs).

### EIA, FRED and Twelve Data (tested on schema-derived, synthetic cassettes only)
- Window-wide unit slips with no anchor, and multi-week moderate slips (EIA ×1.1, Twelve Data's newest bars ×1.2).
- FRED daily values frozen for days; monthly FRED slips (flagged as large moves).
- Twelve Data unadjusted splits (a warning only, no corporate-actions source wired).
- FRED licence detection by the word "copyright" in a series' notes.

### Any weekly or daily series
- A single missing period inside a window is a warning, not a refusal.
- A whole stale series re-stamped forward by the same days, values kept (Kraken bars, EIA, FRED, Twelve Data, Treasury).

### Across sources
- Cross-source reconciliation is not wired (no series has a second source configured).
- The licence gate is not yet called by a renderer (P6).

## Supporting tests

| Seed and the outcome the test asserts | Test |
| --- | --- |
| (no docstring) twelvedata weekly bars and delay come from terms not the caller. | `test_twelvedata_weekly_bars_and_delay_come_from_terms_not_the_caller` (`test_hardening.py`) |
| (no docstring) fractional rate limit can be acquired. | `test_fractional_rate_limit_can_be_acquired` (`test_hardening.py`) |
| (no docstring) credential params are redacted. | `test_credential_params_are_redacted` (`test_hardening.py`) |
| (no docstring) ordinary params are not redacted. | `test_ordinary_params_are_not_redacted` (`test_hardening.py`) |
| (no docstring) echoed key is scrubbed from recorded body and cache. | `test_echoed_key_is_scrubbed_from_recorded_body_and_cache` (`test_hardening.py`) |
| (no docstring) intraday equity bars are not overdue over the weekend. | `test_intraday_equity_bars_are_not_overdue_over_the_weekend` (`test_hardening.py`) |
| (no docstring) status shows whether credentials are configured. | `test_status_shows_whether_credentials_are_configured` (`test_hardening.py`) |
| FRED makes two calls per fetch; the probe must cover both, or the circuit never closes again. | `test_multi_call_providers_recover_after_a_half_open_probe` (`test_hardening.py`) |
| (no docstring) kraken recovers with a fresh adapter per fetch. | `test_kraken_recovers_with_a_fresh_adapter_per_fetch` (`test_hardening.py`) |
| (no docstring) more credential names are redacted. | `test_more_credential_names_are_redacted` (`test_hardening.py`) |
| S&P 500 open interest falls ~23% at the September roll: a genuine move, shown (flagged), not held. | `test_expiry_week_open_interest_drops_are_not_withheld` (`test_hardening.py`) |
| (no docstring) round4 credential names are redacted. | `test_round4_credential_names_are_redacted` (`test_hardening.py`) |
| (no docstring) vendor plan limits and exchange bad requests do not trip the breaker. | `test_vendor_plan_limits_and_exchange_bad_requests_do_not_trip_the_breaker` (`test_hardening.py`) |
| (no docstring) schema drift shows on the status page without opening the circuit. | `test_schema_drift_shows_on_the_status_page_without_opening_the_circuit` (`test_hardening.py`) |
| (no docstring) kraken since poll gaps outside the window do not block. | `test_kraken_since_poll_gaps_outside_the_window_do_not_block` (`test_hardening.py`) |
| Values rounded to millions (2 != 1 + 2) and reclassified halves do not add up, but no power of 1000 explains them: shrinking one term into insignificance is not evidence (both seen in the recorded AMZN facts). | `test_rounded_or_restated_sums_are_not_scale_errors` (`test_hardening.py`) |
| (no docstring) small filers and cumulative equity are not bounded by assets. | `test_small_filers_and_cumulative_equity_are_not_bounded_by_assets` (`test_hardening.py`) |
| Unrecognized tax benefits: closing = opening + increases - decreases - settlements - lapses. The signs are learned from the 2023 and 2024 rows of the same 10-K (no fixed sign table), and a 2025 settlement line /1000 is held, alone. | `test_a_rollforward_with_filer_specific_signs_is_learned_from_its_other_years` (`test_hardening.py`) |
| (no docstring) size bounds are tiered by kind. | `test_size_bounds_are_tiered_by_kind` (`test_hardening.py`) |
| (no docstring) off balance and cumulative equity figures are not bounded by assets. | `test_off_balance_and_cumulative_equity_figures_are_not_bounded_by_assets` (`test_hardening.py`) |
| A filer's figures from decades ago (a hundredth of today's) never make a recent figure look mis-scaled. | `test_neighbouring_periods_are_drawn_from_five_years_around_a_fact` (`test_hardening.py`) |
| (no docstring) the current column is the period a filing reports most. | `test_the_current_column_is_the_period_a_filing_reports_most` (`test_hardening.py`) |
| An unrecognized-tax-benefit rollforward whose settlements line is tiny next to the balance in 2023 and 2024 closes those years with either sign; only the true sign leaves no residual. Its 2025 cell /1000 is then held. | `test_learned_signs_prefer_the_assignment_that_closes_exactly` (`test_hardening.py`) |
| XOM: profit = net income + NCI closes exactly; comprehensive income = net income + total OCI (which includes the NCI's share) only within 0.95%. A flipped net income closes the first exactly and is held; the loose relation does not save it. | `test_a_loosely_closing_relation_does_not_veto_an_exact_sign_repair` (`test_hardening.py`) |
| GE tags treasury stock as a negative amount, so equity = capital + treasury + AOCI + retained earnings closes exactly only under that convention: it vetoes flipping the treasury line, and nothing is held. | `test_a_filer_reporting_treasury_stock_as_a_negative_amount_is_not_held` (`test_hardening.py`) |
| JPM tags preferred stock including its paid-in capital under its own tag: equity = preferred + common + paid-in capital + retained earnings + AOCI - treasury closes with it, and catches a flipped component. | `test_equity_components_count_preferred_stock_tagged_with_its_paid_in_capital` (`test_hardening.py`) |
| (no docstring) clean series passes. | `test_clean_series_passes` (`test_quality.py`) |
| (no docstring) genuine jump is kept and flagged. | `test_genuine_jump_is_kept_and_flagged` (`test_quality.py`) |
| (no docstring) gaps respect holidays and weekday calendar. | `test_gaps_respect_holidays_and_weekday_calendar` (`test_quality.py`) |
| (no docstring) series checks. | `test_series_checks` (`test_quality.py`) |
| A record jump in an official release (e.g. unemployment in April 2020) is shown, with a warning. | `test_extreme_latest_macro_release_is_kept_and_flagged` (`test_quality.py`) |
| (no docstring) value range helper. | `test_value_range_helper` (`test_quality.py`) |
| (no docstring) provider order and cadence. | `test_provider_order_and_cadence` (`test_quality.py`) |
| (no docstring) robust z helpers. | `test_robust_z_helpers` (`test_quality.py`) |
| (no docstring) health reports flag and circuit. | `test_health_reports_flag_and_circuit` (`test_adapters_unit.py`) |
| (no docstring) adapter contract. | `test_adapter_contract` (`test_contracts.py`) |
| (no docstring) schema derived set is exactly the allowed one. | `test_schema_derived_set_is_exactly_the_allowed_one` (`test_contracts.py`) |
| (no docstring) schema derived macro series parse. | `test_schema_derived_macro_series_parse` (`test_contracts.py`) |
| (no docstring) success returns body and redacted url. | `test_success_returns_body_and_redacted_url` (`test_http.py`) |
| (no docstring) retry then success honours retry after. | `test_retry_then_success_honours_retry_after` (`test_http.py`) |
| (no docstring) param redaction. | `test_param_redaction` (`test_http.py`) |
| (no docstring) rate limit buckets. | `test_rate_limit_buckets` (`test_resilience.py`) |
| (no docstring) local token bucket never exceeds rate. | `test_local_token_bucket_never_exceeds_rate` (`test_resilience.py`) |
| (no docstring) local limiter respects tightest bucket and timeout. | `test_local_limiter_respects_tightest_bucket_and_timeout` (`test_resilience.py`) |
| (no docstring) circuit breaker lifecycle. | `test_circuit_breaker_lifecycle` (`test_resilience.py`) |
| (no docstring) memory store ttl and cache. | `test_memory_store_ttl_and_cache` (`test_resilience.py`) |
| (no docstring) fingerprint is order insensitive. | `test_fingerprint_is_order_insensitive` (`test_resilience.py`) |
| (no docstring) backoff and retry after. | `test_backoff_and_retry_after` (`test_resilience.py`) |
| (no docstring) fixed windows. | `test_fixed_windows` (`test_freshness.py`) |
| (no docstring) delayed feed. | `test_delayed_feed` (`test_freshness.py`) |
| (no docstring) crypto and fx calendars. | `test_crypto_and_fx_calendars` (`test_freshness.py`) |
| (no docstring) macro release windows. | `test_macro_release_windows` (`test_freshness.py`) |
| (no docstring) fundamentals windows. | `test_fundamentals_windows` (`test_freshness.py`) |
| (no docstring) guards. | `test_guards` (`test_freshness.py`) |
| (no docstring) records are utc and frozen. | `test_records_are_utc_and_frozen` (`test_schemas_licence.py`) |
| (no docstring) positioning and record time. | `test_positioning_and_record_time` (`test_schemas_licence.py`) |
| (no docstring) licence tags by deployment mode. | `test_licence_tags_by_deployment_mode` (`test_schemas_licence.py`) |
| (no docstring) derived only and non commercial. | `test_derived_only_and_non_commercial` (`test_schemas_licence.py`) |
| PROMPT §5.1 / §17: no restricted provider value can render in the hosted edition. | `test_licence_gate_blocks_restricted_values` (`test_schemas_licence.py`) |
| Terms that allow showing raw values but forbid derived data must block analytics (PROMPT §5.1). | `test_display_rights_do_not_imply_derived_rights` (`test_schemas_licence.py`) |
| (no docstring) gates follow each right independently. | `test_gates_follow_each_right_independently` (`test_schemas_licence.py`) |
| (no docstring) a surrogate pair escape decodes. | `test_a_surrogate_pair_escape_decodes` (`test_jsonio.py`) |
| (no docstring) bytes and text decode alike. | `test_bytes_and_text_decode_alike` (`test_jsonio.py`) |
| (no docstring) dumps is compact utf8 with iso dates and null for non finite. | `test_dumps_is_compact_utf8_with_iso_dates_and_null_for_non_finite` (`test_jsonio.py`) |
| (no docstring) dumps uses the callers default and refuses without one. | `test_dumps_uses_the_callers_default_and_refuses_without_one` (`test_jsonio.py`) |
| Round 37: the larger-side search walked every subset of a system's terms before skipping all but those whose held side has at most MAX_GROUP_IN_LARGE_SYSTEM terms, so one large system of a real filer ran for hours. A system with more terms than any such split allows is now left at once; no record or relation is read. | `test_the_larger_side_search_stays_bounded_in_a_large_relation_system` (`test_hardening.py`) |
