# Impulse Pullback Strategy V6

**v6 (S6, owner rules 23 Nov and 2 Dec 2026): M1 is execution only, so the setup and its confirmation are read on M5.** v5 was evaluated on every closed M1 bar, took its context from the first M1 bar after the M5 boundary and confirmed the reaction at the reference with an M1 candle (`ConfirmM1Execution`); the Q0 architecture test carried it as the last named exception. v6 reads no M1 bar:

- **Evaluation:** on every closed M5 bar (`evaluation_timeframe: M5`). The context snapshot is the last closed M5 bar (price, M5 ATR); `context_max_age_seconds` is no longer read.
- **Confirmation:** an M5 candle, the newest `confirmation_lookback_bars` closed M5 bars, that closes in the trade direction and interacted with the reference (`strategyutil.ConfirmReaction`; a bare touch is never published: `candle_confirmation_optional` is never emitted by this strategy). Evidence `m5_bounded_pullback`, `m5_continuation_trigger` (v5: `m1_*`).
- **Scale:** the quantities v5 sized in M1 ATR (reference proximity, the zone-width cap, the entry band around a level) are read in M5 ATR times `reference_atr_scale: 0.4`, the measured median of M1 ATR over the M5 setup ATR on the production XAU bars (a unit conversion, not a fitted threshold). The stop is v4's, unchanged: behind the deeper of the reference and the M5 pullback extreme plus `buffer_m5_atr_multiple` x the M5 ATR, 30-40 pips (SCALP-R40), never compressed.
- **Observed frame:** candidates are observed on M5, so the Algo Bot's scope accepts M5 as well as M1 (`go_opportunity_policy.py`; **deploy the Algo Bot first**, otherwise v6 opportunities are refused `confirmation_timeframe_unreviewed`). M1 stays accepted for the rollback.
- **Rollback:** `evaluation_timeframe: M1` and `version: v5` restore the previous reading (candidate ids carry the code's v6). The M1 reading lives in `execution_rollback.go`, the one file of the package the architecture test lets name `market.M1` (config-gated, off by default); it and the key are to be deleted one release after v6 is live.
- **Counters:** every refusal is on `strategy_refused{strategy="impulse_pullback",reason}`. v6 adds no reason: `no_m1_confirmation` keeps its name for dashboard continuity and now means "no M5 candle confirmed the reference", and `no_m1_or_m5_frames` is counted when the M5 frame is missing.

**Replay** (production bars, XAU, M5 24 Nov - 3 Dec 2026; M1 is only about 33 h in Redis, so v5 can be replayed on 1-3 Dec only): v5 (master) published 1 setup in the window, a bare M1 touch (BUY 2 Dec 17:02 UTC); v6 publishes 5, all confirmed on M5 (bands 14-19 pips, stops 30-39 pips): BUY 26 Nov 16:55, SELL 27 Nov 19:25, SELL 30 Nov 10:15, SELL 30 Nov 19:50, BUY 2 Dec 17:20 (the same pullback as the v5 touch, 18 minutes later). The rollback replays identical to master on all five symbols (the FX symbols have no setup either way). The 3 closed production trades of the window (26 Nov SELL +1.01 R, 30 Nov SELL -1.00 R twice) predate the 33 h of M1 history, so v5 cannot be replayed there and none of the three is published by v6 at the same minute (the 30 Nov 10:34 SELL has a v6 sibling at 10:15); no conclusion about expectancy is possible from 5 setups.

**v5 (SQ-1): the corridor room is measured from the worst planned entry and scored as room.** The corridor is the active M5 range (`active_range_bars`). v4 measured its room from the context snapshot's price (the first M1 close after the M5 boundary), which can sit anywhere in or beside the entry zone, and scored the *selected ladder rung* as room (`quality.Room(rewardPips, stop)`): a 2R rung was "2R of room" whether or not the corridor had it. Now `room = (corridor high - worst entry)` for a BUY (`worst entry - corridor low` for a SELL), in pips, and the `room` dimension is `Ramp(0.9 x room / stop; 1, 3)` (the usable 0.9 of the corridor, the same factor the target check uses). The rung is published as `scalp_reward_risk`, the corridor as `corridor_room_pips` and `corridor_room_r`. Detector, entry, stop, ladder and the 0.9 target fit are unchanged; a setup whose entry is at or beyond the corridor edge, or whose room cannot hold a rung from the entry, is now refused where v4 could pass it on the snapshot price. Quality model v2.


**Contract.** Ported from the Python scalp lane's `discover_impulse_pullback`: 4 ATR displacement with 0.5 body dominance, a corrective pullback (below 0.7 of the impulse body, 25-75% retracement, confirmed extreme), an unmitigated M5 zone or nearby key level whose closed-bar role agrees, location in the dealing range, an M1 confirmation at the reference, the structural stop and the corridor target. XAU only. The real XAU capture contains no Python decision, so parity is proven on seeded synthetic captures only; XAU stays observe-only.

**v4 (5 Nov 2026): the stop sits outside the M5 noise.** v3 measured on real M1 (below): every opportunity filled and was stopped within 3-13 minutes, because the stop was `ref.Level -/+ buffer` with the M1-ATR buffer (`max(1.2 x M1 ATR, 1.5 x maximum spread)`, about 7-15 pips), a few M1 ATR behind the reference and inside the M5 noise (XAU M5 ATR 15-40 pips); when the pullback had already traded beyond the reference it could sit inside the pullback's own wick. v4 follows the rule "structure sets the level, noise sets the buffer; never compress the stop into the noise":

- **Level:** the deeper of the reference and the pullback's own extreme (`min(ref.Level, PullbackExtreme)` for a BUY, `max` for a SELL). The extreme is already confirmed (`pullback_extreme_confirm_bars`), so nothing after the decision bar is read.
- **Buffer:** `max(buffer_m5_atr_multiple x the structure (M5) ATR, buffer_minimum_spread_multiple x maximum_spread_pips x pip)`, with `buffer_m5_atr_multiple: 0.5`. The M1-ATR buffer (`buffer_m1_atr_multiple`) still sizes the entry band around a level reference and no longer sets the stop.
- **Bounds:** `auto_algo.strategies.scalping.stop` is 30 to 40 pips (SCALP-R40; v4 had 30 to 70, v3 12 to 45). A stop wider than 40 from the worst entry is refused, never tightened; a narrower one is widened to 30. See [execution](../execution.md#entry-stop-and-targets).
- **Target and detection unchanged:** the `reward_risk_ladder` rung that clears `minimum_net_target_pips` and fits 0.9 of the corridor room. With wider stops fewer setups fit their room, which is intended: a setup whose room cannot pay 1R on an honest stop is refused. Invalidation label `impulse_reference_lost`, the 4 ATR displacement, the 15-minute expiry, the 80-pip scalp opposite separation and `scalp_outcome` are unchanged.
- **Downstream:** the Algo Bot takes the M1 scalp stop verbatim from the invalidation price (`plan_scalp_invalidation_stop`, no clamp) and the Go stop envelope (kind `stopEnvelopeM1Scalp`) reads the same `scalping.stop` leaves, so 30/70 flows through; the only hard-coded scalp caps were the fallback defaults in `protective_stop.py` (12/45, now 30/70). The cTrader engine has no scalp stop cap.
- **Judging it:** the daily M1 export in [operations](../operations.md#m1-capture-trail) keeps the M1 history Redis drops after about 33 hours.

`impulse_pullback` qualifies a directional M5 impulse, then requires a
correction within configured retracement bounds and a continuation close (an M5 candle in v6, an M1 candle in v5).
Entry is the continuation band, invalidation is behind the pullback extreme and
target is configured R. Identity anchors the M5 impulse. Too-small impulses,
shallow/deep corrections and absent continuation reject. It is enabled in the
live Go opportunity stream; Algo Bot applies execution policy before any
TradePlan is published.

## Status and execution

- **Certification**: parity proven on synthetic M1 captures only ([catalog](README.md#catalog)).
- **Symbols**: XAU.
- **Execution**: live on XAU since the owner rule of 2026-10-14 (no observe-only on any instrument). Before that it was observe-only: net -49 pips over 11 live trades of the earlier simplified thesis.
- **Confluence floor**: not applied. The global `min_confluence` is the zone-reaction rubric (touches, wick rejection, displacement grade, session); this strategy has no zone reaction and always scored 1 star (all 7 opportunities since 28 Oct), so the floor refused every one at admission. It is judged by its own detector, M1 confirmation, location and stop book. A terminal admission refusal now ends as `scalp_outcome ... terminal=admission_rejected:<code>` (it used to be recorded as `waiting_retest_expired` at expiry).
- **Chase budget**: besides 0.30 of the stop and 40 pips, the chase past the band is limited to the headroom under the scalp stop cap (`scalping.stop.maximum_pips` minus the stop from the worst entry), so a quote that ran away waits for the retest and is not refused for an over-cap stop. Room stays the scalp's own corridor target with a 1R minimum (`scalp_room_below_1r`).
- **Arbitration**: opportunities on the same symbol and direction that share a
  thesis group, a structure or an entry corridor compete; the best by execution eligibility, then freshness, then id trades
  (no quality score is part of the order) and the rest are suppressed ([execution](../execution.md#same-thesis-arbitration)).

## Exposure lane

Impulse Pullback Scalp is the only strategy whose catalog profile carries `m1_scalp`, so it is the only one in the
`scalp` exposure lane ([execution](../execution.md#exposure)): on XAU it may open against an opposite group at 80 pips
(`exposure.opposite_position.scalp_minimum_separation_pips`, owner decision 2026-11-03) instead of 150, FX still never
allows an opposite position, and the opposing-structure (zone book) gates are skipped for it. The same-direction rule is unchanged.

## Terminal outcome of every opportunity

Every Go opportunity of the scalp lane ends in exactly one outcome, written once as
`scalp_outcome strategy=… opportunity_id=… terminal=… reason=… elapsed_s=…` and counted at Redis
`scalp:metric:outcome:{strategy}:{terminal}`: `plan_published`, `admission_rejected:<reason_code>`, `waiting_retest_expired`,
`invalidated_before_entry:<reason>`, `activation_rejected:<reason_code>`, `stale_on_arrival:<verdict>`, `adapter_rejected:<reason>`
(`app/autotrade/scalp_outcome.py`). The first outcome wins; the one supersession is `plan_published` followed by an executor
rejection (`activation_rejected`). Before this, ten production opportunities (7 invalidated by `IMPULSE_REFERENCE_LOST`, 3
expired) left no order attempt and no Algo Bot log line.

## Measurement on real M1 (publish counts and simulated outcomes, not P&L)

`analysis-engine/test/ipreplay` replays the real XAU captures that carry M1 bars (`replay-xau-m1-production-capture-20261006`,
`replay-xau-production-capture-20261014`, and the fresh `scalpwindow-xau-20261103`: M1 30 Oct 18:32 to 3 Nov 06:56 UTC, i.e. the
sessions after the 25 Oct London and 1 Nov New York clock changes) and simulates a resting limit at the proximal edge of each entry
band on the following M1 bars: a fill needs the ask to reach the limit (3-pip spread charged), the stop is the invalidation price
(a bid or ask trade-through), the ladder is the adapter's (1R and 2R, or 1R only when the target offers less than 2R), the stop is
taken first when one bar spans it and a target, and a fill is followed for 4 hours. Nothing here is an edge claim.

| Variant | Opportunities | Filled | Stopped | Reached 1R (not 2R) | Reached 2R | Invalidated before a fill | Expired unfilled |
|---|---|---|---|---|---|---|---|
| as configured (expiry 15 min, displacement 4.0 ATR) | 5 | 5 | 5 | 0 | 0 | 0 | 0 |
| expiry 60 min, displacement 4.0 | 5 | 5 | 5 | 0 | 0 | 0 | 0 |
| expiry 120 min, displacement 4.0 | 5 | 5 | 5 | 0 | 0 | 0 | 0 |
| expiry 15 min, displacement 3.0 | 8 | 8 | 7 | 1 | 0 | 0 | 0 |
| expiry 60 min, displacement 3.0 | 8 | 8 | 7 | 1 | 0 | 0 | 0 |
| expiry 120 min, displacement 3.0 | 8 | 8 | 7 | 1 | 0 | 0 | 0 |

Reading it:

- **The replay reproduces production.** The four 2 November opportunities of `scalpwindow-xau-20261103` carry the same ids as the
  production ones (`opp_981c63fb`, `opp_dcb0f136`, `opp_e9584b65`, `opp_8b0d91f4`), and the simulated stop times (07:33, 07:33,
  13:01, 13:01 UTC) are the times production invalidated them with `IMPULSE_REFERENCE_LOST`. Those opportunities were stop-outs, not
  missed trades: the quote was already in the band on the next bar, a resting limit filled at once, and price went through the stop
  within 3 to 13 minutes.
- **The expiry does not matter.** Every fill happens on the first or second bar and every outcome within 13 minutes, so 15, 60 and
  120 minutes produce identical rows.
- **Lowering the displacement to 3 ATR adds three opportunities, not edge.** Of the 8 distinct setups at 3 ATR (the 5 of the configured setting plus 3), 7 are stopped and 1 reaches 1R.
- Small samples (5 to 8 setups over about 90 hours of M1). They say the strategy rarely publishes and that what it publishes
  fails quickly in this window; they cannot say it has no edge. The configuration (`analysis.yml` `impulse_pullback`) is unchanged;
  the owner decides from this table.

## RUN-1 finding: Impulse Pullback now reports why it is silent (19 Nov 2026)

379 setups were published in the first two weeks of October and 6 in November. The strategy had no refusal reporting, so the silence could not be explained. It now counts every refused setup by gate (`strategy_refused{strategy="impulse_pullback", reason}`: `dealing_position_wrong_side`, `no_impulse_pullback`, `impulse_displacement_or_body_weak`, `pullback_not_corrective`, `no_structural_reference`, `reference_zone_too_wide`, `no_m1_confirmation`, `reference_role_mismatch`, `stop_outside_scalp_book`, `invalidation_geometry`, `no_target_room`, `candidate_build_failed`, and the frame/context gates). On 33 hours of XAU M1 bars the dominant refusals were `dealing_position_wrong_side` (1,739 evaluations) and `no_impulse_pullback` (817); loosening the displacement threshold (4.0 -> 3.0 / 2.0) and the position limits (0.5/0.5 -> 0.7/0.3) did not change the count of candidates (0). Nothing is changed in the detection; the counters show where it stops in production.

## RUN-2: Impulse Pullback publishes again (19 Nov 2026)

With the refusal counters above in place, a replay on 33 hours of production XAU M1 bars showed each gate in turn: with the dealing-range side rule alone 1,739 evaluations were refused (`dealing_position_wrong_side`); loosening one gate only moved the refusals to the next (`impulse_displacement_or_body_weak`, then `pullback_not_corrective`, `no_m1_confirmation`, `no_structural_reference`). Four leaves changed, each the next binding gate: `impulse_displacement_atr_multiple` 4.0 -> 3.0, `impulse_body_dominance` 0.5 -> 0.3, `pullback_corrective_ratio` 0.7 -> 0.85, and the dealing-range limits (`auto_algo.strategies.scalping.location.pullback_buy_maximum_position` / `pullback_sell_minimum_position`) 0.60 / 0.40 -> 0.70 / 0.30, which equals the Algo Bot's execution-time `entry_location.trend_pullback` limit (the engine was stricter than the check that follows it). Replay on the five symbols: 0 -> 1 candidate on the 33 hours (6 were published in all of November with the old values); the candidate is schema-valid, adapts in Algo Bot and is allowed by the execution policy with the quote inside its zone (it waits for price to enter the zone, as every zone strategy does). The strategy is a long conjunction of gates on a short window: expect on the order of a candidate a day or two, not a stream. No outcome claim; the OBS1 MFE/MAE columns will show whether these trades are wrong from the start. Rollback: restore the five leaves.
