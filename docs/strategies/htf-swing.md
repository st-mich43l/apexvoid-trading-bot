# HTF Swing (`htf_swing`, v1)

> **PR-MATH1 (17 Dec 2026, htf_swing v2):** every threshold on this page that was a fixed pip number (`*_pips`, `entry_max_width_price`, `typical_spread_pips`) is now `max(<name>_atr x ATR, <name>_spread_multiple x spread)`, the ATR multiple measured on market noise. The keys and values are in [thresholds](../research/math1/thresholds.md), the study in [report](../research/math1/report.md), and what the change did to the candidates in [replay](../research/math1/replay.md). Where a formula below still names a `*_pips` key, read the `*_atr` / `*_spread_multiple` pair that replaced it.


XAU only. D1 bias, H4 point of interest, M30 setup, M5 execution. Traded on its
technical stop and targets. Specified by the owner on 9 Dec 2026 (PR-SW1).
Package: `analysis-engine/internal/strategy/htfswing/`; the Algo Bot lane is
`algo-bot/app/autotrade/swing_*.py`.

Every threshold below is a hypothesis taken from the specification. None has been
tuned or validated, and the history available when it was built produced no
published setup, so nothing is known about its edge (see [Measurement](#measurement)).

## Chain

A BUY is described. A SELL mirrors every rule.

| Step | Rule | Refusal |
|---|---|---|
| D1 bias | The last two D1 swing highs and the last two D1 swing lows both rise, the last D1 break was up, and the last D1 close is above the protected low | `d1_no_bias` |
| H4 point of interest | The demand zone that originated the last H4 break of an intermediate swing high; first touch only; not closed through; within 1.5 D1 ATR | `h4_no_poi`, `h4_poi_invalidated`, `h4_poi_mitigated`, `h4_poi_too_far` |
| Armed | Price within 1.0 H4 ATR of the zone: the plan card is posted, no order | |
| M30 trigger | After the touch, within 48 M30 bars, a close above the last M30 swing high formed before the post-touch low | `poi_failed`, `m30_trigger_window_expired` |
| M30 entry zone | The M30 demand zone of that leg, widened toward the leg's middle to at least 30 pips, never toward the stop | `no_m30_poi`, `m30_zone_below_minimum_width` |
| Stop | Lower of the leg's low and the H4 zone's far edge, minus max(0.5 M30 ATR, 3 x typical spread). No pip cap | `stop_beyond_d1_atr` (more than 1.0 D1 ATR) |
| Targets | Technical levels, see below | `insufficient_room` (last target under 2R), `h4_supply_before_tp1` |
| M5 execution | A touch of the M30 zone, then within 12 M5 bars an M5 change of character, sweep and reclaim, strong reclaim, wick rejection or engulfing | `m5_no_confirmation` (the setup waits for the next touch) |
| Lifetime | The setup lives 12 hours after the M30 trigger | `setup_expired`, `ran_away` (TP1 traded before the zone was touched), `invalidated_after_trigger`, `d1_bias_flipped` |

M5 never moves the zone, the stop or the targets. An M5 zone inside the M30 zone
is published as `refined_entry` for the record only.

## Targets

Candidates above the entry: unswept M30, H4 and D1 swing highs, equal-high pools,
the previous day's and week's high, the near edge of opposing H4 supply zones and
order blocks, and H4/D1 round levels with a reaction. Each target is placed
0.1 M30 ATR short of its level. R is measured from the near edge of the entry
zone, the entry with the largest stop distance, so room is never overstated.

- A candidate under 1R is dropped. Candidates closer than 0.3R are merged into the lower one.
- TP1 is the first survivor. TP2 is the next one on H4 or D1. TP3 is the D1 draw when it lies beyond.
- Three targets close 50/30/20, two close 60/40, one closes all. The stop moves to break-even after TP1.

A supply zone between the entry and TP1 refuses the setup. An order block is a
target, not a hurdle. Fair value gaps are neither.

## Size and entry

- Risk is exactly 2.0% of equity at the stop, measured from the worst entry leg. Lots are floored to 0.01; under 0.01 lot the plan is refused (`volume_below_min`). The XAU equity table is not used. Any other `risk_percent` fails configuration loading.
- Two limit legs, 50/50, at the near edge and the middle of the M30 zone.
- Quote already inside the zone: a market leg, plus the middle limit leg while it still rests. Past the middle: one market order.
- Quote beyond the far edge but short of the stop: the setup waits (`swing_quote_beyond_zone`).
- `entry.max_stop_distance` is the widest declared leg's stop distance plus 10 pips.
- A published plan's entry window ends 60 minutes after its M5 confirmation closed (the F1 rule), or when the setup expires, whichever is first.

## Own lane

- A swing group never blocks an intraday trade, and is left out of the same-direction and opposite-side exposure checks in the Algo Bot and the executor.
- One swing group per symbol. A second is held as `swing_group_active` until the first closes, or TP1 is booked and its stop is at break-even or better.
- The account must be Hedged, so a swing and an intraday position can sit on opposite sides. The executor's `conservative` profile (production) refuses to run on a non-Hedged account.

## Intraday geometry it bypasses

The swing plan does not pass through any of these:

- the 50 to 70 pip stop envelope
- the RC-1 entry refinement and its 50-pip ceiling
- the PR-E1 deep-entry cut
- the fixed-R:R ladder, fixed targeting, structural target room and the room gate
- the XAU 60/20/20 entry ladder and its risk leg
- the scalp ladders
- the M1 in-zone entry path (the swing match leaves the cycle before arbitration and admission)

## Existing strategies

M30, H4 and D1 were not fed to the engine before this strategy. The cross-frame
facts every other opportunity carries (higher-timeframe bias, higher-frame zone
agreement) skip those three frames, so intraday opportunities are identical with
and without them (`internal/replaycapture/swing_identity_test.go`).

## Telegram and records

A plan card when armed, then thread replies for the M30 setup, the execution and
the close, each with a written analysis built from the published fields
(`swing_narrative.py`, no language model). A missing field fails the narrative
instead of being guessed. The close reads `Result: N pips win` or `loss`.

- Counters: `swing:metric:` `armed`, `m30_setup`, `m5_touch`, `m5_confirmed`, `published`, `expired{reason}`, `rejected{reason}`, `refused{reason}`.
- The plan snapshot (`auto_trade_plan_snapshots.admission`) carries `lane: swing`, the D1 bias, the H4 and M30 zones, the confirmation, invalidation, stop pips, targets, risk, lots and the narrative.

## Configuration and rollback

- Detector: `analysis.strategies.htf_swing` in `config/analysis.yml`.
- Lane: `auto_algo.strategies.technique.htf_swing` in `config/auto-algo.yml`.
- Close ratios and break-even: `targeting_by_strategy.htf_swing` in the XAU pack of `config/instruments.yml`.
- Rollback: set `enabled: false` in both `analysis.yml` and `auto-algo.yml`. Intraday plans are unaffected either way.
- Deploy order: config, Analysis Engine, Algo Bot, executor.

## Measurement

Run on 10 Dec 2026 over the local XAU history. M5 covers 6 Nov to 3 Dec with
gaps, M30 from 19 Oct, H1 and the H4/D1 bars built from it from 20 Jul. Longer
cTrader history was not pulled. H4 and D1 were aggregated on UTC boundaries, not
the broker's day roll.

- Full chain over 6 Nov to 3 Dec: no plan armed or published. 39 `d1_no_bias` refusals (counted per side and day) and 1 `h4_poi_too_far`.
- D1 bias and H4 zone alone over July to December: two distinct points of interest came within arming distance (a buy in August, a sell in September).

So there is no stop-distance distribution, no R to target, no simulated result and
no win rate. Expect this strategy to publish rarely. The D1 rule is strict: during
the fall from 4140 to 3430 in November it saw no sell bias for most of the move,
because the 9 Nov bounce high stood above the late-October high.

## Deferred

FX pairs (after about 30 live swing trades), M5 refined entry (evidence only
today), trailing after TP2, and a time stop.
