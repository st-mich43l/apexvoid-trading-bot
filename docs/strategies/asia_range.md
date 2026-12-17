# Asia Range Strategy V3

> **PR-MATH1 (17 Dec 2026, asia_range v4):** every threshold on this page that was a fixed pip number (`*_pips`, `entry_max_width_price`, `typical_spread_pips`) is now `max(<name>_atr x ATR, <name>_spread_multiple x spread)`, the ATR multiple measured on market noise. The keys and values are in [thresholds](../research/math1/thresholds.md), the study in [report](../research/math1/report.md), and what the change did to the candidates in [replay](../research/math1/replay.md). Where a formula below still names a `*_pips` key, read the `*_atr` / `*_spread_multiple` pair that replaced it.


`asia_range` trades **London's move on the finalized Asia range**. It is a Go-native XAU strategy (`symbols: [XAU]`), enabled in the live Go opportunity stream;
Algo Bot applies execution policy before any TradePlan is published. It has no frozen Python predecessor.

## v3: the entry band is the 30-pip minimum entry zone (S5, owner rules 23 Nov and 2 Dec 2026)

**The defect.** The entry band is centred on the level (plus or minus half of `entry_band_pips`), so `entry_band_pips` IS the zone width. It was 20, and every non-scalp XAU entry zone must be at least 30 pips (`stop_envelope.min_entry_zone_width_pips`): the engine refused every setup the strategy could publish (`entry_zone_below_minimum_width`). Production has no Asia Range history (nothing was ever published).

**The rule.** `entry_band_pips: 30`. The loader also fails a configured `entry_band_pips` below the injected instrument minimum (`entry_zone_minimum_width_pips`, `entry_band_minimum_check`, default true), so a future edit cannot silently re-create the refusal. FX has no minimum and no such check. Nothing else changes: the sweep, reclaim, structure shift, acceptance, retest, stop (the stop budget fits it and still refuses a stop beyond the cap), room and edge lock are v2's. The stop is not moved by the wider band: it stays behind the sweep extreme (or the broken edge) with its buffer.

**Rollback.** `entry_band_pips: 20`, `entry_band_minimum_check: false` and `version: v2`. The candidate id carries the code's v3 (a code constant), so the rollback restores the v2 geometry, not the v2 id.

**Evidence.** `internal/strategy/asiarange/s5_config_test.go` (the minimum check, the opt-out, the type error). Replay (production bars, XAU 20 Nov - 2 Dec): 0 setups before and after; the refusal reasons are the same list (`reclaim_lost` 9, `reclaim_window_expired` 5, `break_failed` 4, `mss_quality_insufficient` 2, and one each of `range_too_wide`, `no_retest`, `edge_locked`, `invalid_stop_geometry`, `confluence_below_floor`, `invalidated_after_confirmation`), so the replay window contains no episode the wider band would have published. The change is a precondition fix, not an edge claim.

## Thesis and evidence

Gold consolidates in Asia; London either raids one side of that range and reverses (a stop run on the range edge) or breaks it and is accepted. The same order
clustering as [round_number](round_number.md) (Osler 2003, NY Fed SR 125 and SR 150) puts stop orders just beyond a range edge. The sequence (sweep, reclaim,
structure shift, retest) is the one CRT uses with a session anchor instead of an H1 anchor. These are published hypotheses; nothing here claims the rules earn.

**Not the purged Session Level / Range Edge strategy**. Those opened an opportunity on a level *touch*.
This is a complete thesis with its own structure (the finalized Asia range as of London open, width-qualified), its own manipulation or acceptance test, its own
confirmation and its own stop, the same shape as CRT.

## Anchor

The most recent **finalized** `ASIA_H` / `ASIA_L` pair of the session read, usable from its `AvailableAt` (London open on the session calendar, daylight-saving
correct). The range width in **M15 ATR** as of that instant must lie in `[minimum_range_atr, maximum_range_atr]` (1 to 9), else `range_too_narrow` /
`range_too_wide`. The thesis is live for `active_window_hours` (7) from `AvailableAt`; an episode must **start** inside that window. The window is the structure the
thesis is about, never a clock gate on plans or on any other strategy.

## Setup A: the London raid (`sweep_reclaim`)

CRT's episode machine with the Asia range as anchor (`strategyutil.FindLevelSweeps`): a sweep beyond an edge by at least `max(minimum_sweep_pips x pip,
minimum_sweep_atr x ATR)`; a close back inside by the reclaim buffer within `reclaim_max_bars` (6); an M5 structure shift within `mss_max_bars` (12).

| | |
|---|---|
| Entry band | centred on the reclaimed edge, `entry_band_pips` (30) wide |
| Invalidation | beyond the sweep extreme, by `max(stop_buffer_pips x pip, stop_buffer_atr x ATR)` |
| Target | the range mid if it is at least `minimum_target_r` x risk away, else the opposite edge, else refuse (`no_target_room`) |
| Evidence | `m5_asia_range_sweep`, `m5_asia_range_reclaim`, `m5_asia_range_structure_shift` |
| Reaction pattern | `sweep_reclaim` |
| Measured confluence factors | `WickRejection`, `StructuralAgreement`, `HTFAligned`, and `SessionContext`, true only because the swept edge is a finalized session level, which is exactly that factor's definition |

## Setup B: London acceptance (`break_retest`)

An **M15** close beyond an edge by at least `break_buffer_atr` (0.15) x M15 ATR from a prior close inside the range; `acceptance_closes` (2) M5 closes beyond it; the
first M5 retest of the edge band (`entry_band_pips`, centred) within `retest_max_bars` (24); a rejection close away from the edge (lower wick >= `minimum_wick_ratio`
or a bullish engulfing, in the break direction).

| | |
|---|---|
| Entry band | the retest band, centred on the edge |
| Invalidation | behind the retest candle or the edge, whichever is further, minus the buffer |
| Target | the nearest opposing liquidity at least `minimum_target_r` x risk away, else the measured move `edge +/- measured_move_fraction (0.5) x range width`, else refuse |
| Evidence | `m15_asia_range_break`, `m5_asia_range_acceptance`, `m5_asia_range_retest_rejection` |
| Reaction pattern | `wick_rejection`, or `engulfing` |
| Measured confluence factors | `DisplacementGrade` (the M15 break candle in M15 ATR >= `displacement_grade_atr`), `WickRejection`, `StructuralAgreement` (the break closed through the last M5 swing), `HTFAligned` |

## The lock

**One thesis per edge per trading day.** Episodes are resolved in confirmation-time order; the first *confirmed* episode on an edge (A or B) owns it and the other is
`edge_locked`. A raid of `ASIA_H` does not lock `ASIA_L`. The result is a function of the candles up to the evaluated one only, so replay and bar-by-bar
evaluation agree (both are tested). A thesis the stop budget later refuses is still that edge's thesis for the day.

## Rules shared with Round Number

Stop budget, session momentum evidence, the confluence floor, deterministic identity (`StructuralID = technique:asia_range:<edge>:<AvailableAt>`) and the
quality dimensions (`range_validity`, `force`, `rejection`, `sweep_depth`, `entry_location`, `structure`, `room`) work as described in [round_number](round_number.md).

## Rejection reasons

`range_too_narrow`, `range_too_wide`, `edge_locked`, `reclaim_window_expired`, `reclaim_lost`, `no_structure_reference`, `mss_window_expired`,
`mss_quality_insufficient`, `break_failed`, `no_retest`, `retest_not_rejected`, `stale_retest`, `invalidated_after_confirmation`, `price_through_entry`,
`invalid_stop_geometry`, `no_target_room`, `target_already_reached`, `risk_exceeds_execution_envelope`, `confluence_below_floor`, `insufficient_m5_history`,
`insufficient_m15_history`.

## Why it has published no live opportunity (finding of 3 Nov 2026)

The strategy was deployed on 29 October and no `asia_range` opportunity has been published since. Two suspects were checked on real bars; only one holds.

1. **Daylight saving: not the cause.** Every committed capture predates the London change of 25 October and the New York change of 1 November, so the live period was untested.
   `TestAsiaRangeIsAnchoredAndPublishesOnEachSideOfTheClockChanges` builds a morning on each side of both changes (Fri 23 Oct BST, Mon 26 Oct GMT, Fri 30 Oct, Mon 2 Nov EST) with
   the engine's real session calendar and asserts that `ASIA_H` / `ASIA_L` finalize at **that date's** London open (07:00 UTC before, 08:00 after), that the London levels finalize at that
   date's New York open (13:00 / 14:00 UTC), that the strategy anchors there, and that a London raid inside the window publishes. All four pass with no code change; the
   fresh capture also contains a real post-change publish (Tue 27 Oct, BUY 09:55 UTC).
2. **The market did not offer the setup, by the strategy's own range test.** `TestAsiaRangeDayByDay` replays `scalpwindow-xau-20261103` (every Asia range after 22 Oct) and
   prints each day against the `[1, 6]` M15 ATR window:

| London open | Asia range | in M15 ATR | outcome |
|---|---|---|---|
| Fri 23 Oct | 455 pips | 5.7 | `confluence_below_floor`, `target_already_reached` |
| Mon 26 Oct | 412 pips | 7.0 | `range_too_wide` |
| Tue 27 Oct | 284 pips | 4.5 | **published** BUY 09:55 UTC (and 10 refused episodes) |
| Wed 28 Oct | 428 pips | 9.0 | `range_too_wide` |
| **Thu 29 Oct (deployed)** | 468 pips | 6.7 | `range_too_wide` |
| **Fri 30 Oct** | 612 pips | 7.6 | `range_too_wide` |
| **Mon 2 Nov** | 373 pips | 5.6 | in window; `no_retest`, `reclaim_window_expired` |

Live days since the deploy: two Asia ranges wider than the strategy's maximum (6.7 and 7.6 M15 ATR) and one inside the window with no valid episode; 3 Nov's range finalizes at 08:00 UTC.
Across the seven XAU captures the strategy published 3 setups (2 raids, 1 acceptance), and `range_too_wide` is the commonest day-level refusal in the post-22 October gold regime, where a
$30 to $60 Asian session is not a consolidation. `strategy_refused{strategy="asia_range", reason}` now reports every such refusal live (once per distinct episode; `Evaluate` counts, `Analyze` does not).

**v2 (5 Nov 2026): `maximum_range_atr` 9 (was 6).** The width is measured in M15 ATR at London open, and that ATR is computed over the quiet Asia bars, so it is deflated: the live ranges since 29 Oct were 6.7 and 7.6 of it (5.6 on 2 Nov, without a valid episode) and 6 refused them as `range_too_wide`. Every other rule is unchanged (sweep and reclaim, structure shift, acceptance, retest, stop budget, room, edge lock). Rollback: `maximum_range_atr: 6.0`.

## Release and rollback

New strategy id, so new opportunity ids; no existing id changes. Rollback: `analysis.strategies.asia_range.enabled: false` (the entry must stay) and
`auto_algo.strategies.technique.asia_range.enabled: false`, then restart analysis-engine and algo-bot.

## RUN-1 finding: Asia Range stays empty even when loosened (19 Nov 2026)

On a week of XAU bars the engine counted 9 Asia structures, all refused (`no_retest`, `reclaim_window_expired`, `mss_window_expired`, `range_too_wide`, `confluence_below_floor`). Loosening the reclaim, MSS and retest windows, the range minimum and the confluence floor together still produced 0 candidates (the refusals move to `reclaim_lost`, `edge_locked`, `break_failed`, `invalid_stop_geometry`), so no config change is shipped: the strategy needs a design decision, not a threshold. Its refusals are reported (`strategy_refused{strategy="asia_range"}`).

**RUN-2 follow-up.** A second sweep with the reasons now visible (week of XAU bars, 9 Asia structures): every refusal is a real market outcome, not a threshold (`reclaim_window_expired` 3: the sweep was not reclaimed within 6 bars; `no_retest` 3: a break never retested; `mss_window_expired` 1; `range_too_wide` 1; `confluence_below_floor` 1). Loosening every window, the sweep, reclaim and MSS minimums, the acceptance count, the range limits and the confluence floor together still gave 0 candidates (the refusals become `reclaim_lost`, `edge_locked`, `break_failed`: price did not do what the setup needs). Replacing the stop-cap refusal by the PR-E1 deep-entry fit (the Key Level behaviour) recovered nothing on this week and is not shipped. The strategy is running and refusing for market reasons; it is rare by construction (one London-open window a day, an exact sweep-reclaim or break-retest sequence). No change.
