# Supply and Demand: fresh zone, higher-frame context, tap, then a lower-timeframe CHoCH (PR-SD1)

Supply `v17`, demand `v15`. All symbols. Order Block, FVG and every other strategy are unchanged.

Demand is described below (BUY); supply is its mirror.

## Zone (Analysis Engine, `internal/strategy/{supply,demand}/tap.go`)

With `publish_on: tap` a zone publishes on the closed M5 bar that reaches its proximal edge, without closing beyond S. No candle of the zone's frame confirms it. All of these must hold:

| Condition | Refusal |
|---|---|
| The departure closed above the last swing high before it, on the zone's frame (BOS or CHoCH). | `departure_no_break` |
| This is the first return. `maximum_zone_touches: 0`, counted on both the zone's frame and the execution bars since the zone became touchable. | `zone_not_fresh` |
| An M5 zone lies inside a fresh M15 or H1 demand zone. | `m5_zone_unnested` |
| Location: the zone's proximal edge is in the lower half of the context frame's dealing range. An unreadable range refuses. | `zone_wrong_half` |
| Trend: the context frame's structure is up, or the zone lies inside a fresh demand zone of that frame. | `against_htf` |
| The nearest opposing structure is at least `minimum_target_r` (2) x the stop distance away, judged from S + one stop distance. | `no_target_room` |

The zone-strength, age, breach and confluence-floor rules of the earlier version still apply.

- **Context frame**: H1 for M5 and M15 zones, H4 for H1 zones. When the feed has no H4 (FX), H4 is built from the closed H1 bars.
- **S**, the structural stop: the distal edge less `invalidation_buffer_atr` x the M5 ATR.
- **Stop distance for room**: the instrument's widest stop (FX stop envelope), else `room_risk_pips` (XAU: 60).
- The published entry band is the whole zone. `publish_on: confirmation` is the previous behaviour, unchanged.

The engine publishes once per tap; the opportunity then lives until its own expiry or until the engine withdraws it on a close through it. After an engine restart a tap that already happened is not published again.

## Entry (Algo Bot, `app/autotrade/ltf_choch.py`, `execution.ltf_choch_entry`)

The tap is never bought. The stop is anchored to the lower-timeframe reaction, not to the zone (SD1b).

- **Lower timeframe**: M1 for M5 and M15 zones, M5 for H1 zones. Closed bars only.
- **Trigger**: a bar closes above the latest swing high (2 bars each side) formed since the tap, bullish, with a body of at least 0.6 of its range.
- **R_L**, the reaction low: the lowest price from the tap to the trigger bar. It must lie inside the zone (not below the distal edge less the buffer, not above the proximal edge).
- **S_ltf** = R_L less the noise buffer of the lower timeframe: `max(invalidation_buffer_atr x simple ATR(14), buffer_spread_multiple x calibrated spread)`.
- **Fit**: the trigger's close, and the quote that fills, must be within the stop distance of S_ltf. The stop distance is 60 pips (`stop_pips`); an instrument without a fixed stop uses its stop envelope maximum (EURUSD 20).
- **Order**: one market order at that close, stop exactly the stop distance from the fill, which is at or beyond S_ltf. No ladder, no risk leg, no SL60 case-b refit. Targets, break-even and sizing follow the existing rules for that stop.
- **The zone** only gives the area and the invalidation.

| Outcome (`sd_entry{outcome}`) | When | Setup |
|---|---|---|
| `entered` | the trigger passed every check | plan published; `sd_wait_seconds` adds tap close → publish |
| `choch_reaction_too_wide` | the trigger's close, or the quote, is more than the stop distance from S_ltf | ended, not chased |
| `reaction_outside_zone` | R_L is not inside the zone | ended |
| `zone_failed` | a lower-timeframe bar closed below the distal edge less the buffer before a trigger | ended |
| `expired_no_ltf_choch` | no trigger within `reaction_freshness.max_minutes` (60) of the tap close | expired |

Only the latest closed bar can be traded: a trigger the bot did not see in time is not entered late. While waiting the setup is `IN_ZONE_WAITING_M1` (`waiting_ltf_choch`).

The plan records `confirmation_source: ltf_choch_m1` (or `_m5`), the trade card shows "LTF CHoCH M1", and the plan's audit record carries `sd_tap_ts`, `sd_ltf`, `sd_zone_proximal`, `sd_zone_distal`, `sd_choch_bar_ts`, `sd_choch_close`, `sd_broken_swing`, `sd_reaction_extreme`, `sd_buffer`, `sd_ltf_stop`, `sd_fill`.

## Configuration

`analysis.strategies.{supply,demand}`: `publish_on: tap`, `require_departure_break`, `require_htf_location`, `require_htf_trend_or_nesting`, `m5_requires_parent_zone` (all true), `maximum_zone_touches: 0`, `minimum_target_r: 2.0`, `room_risk_pips: 60`.

`execution.ltf_choch_entry`: `enabled_strategies: [supply, demand]`, `stop_pips: 60`, `buffer_spread_multiple: 1.0`, `ltf_for: {M5: M1, M15: M1, H1: M5}`, `pivot_bars: 2`, `min_body_fraction: 0.6`. The ATR multiple is each strategy's `invalidation_buffer_atr` (0.5).

## Measured before deploy: these two strategies still almost stop trading

Replay of 1 Sep to 18 Dec 2026, five symbols, Go replay plus the Algo Bot plan path: master planned 825 supply/demand trades (674 filled), this version planned **2** (both XAU).

| 61 published taps | XAU (55) | FX (6) |
|---|---|---|
| `entered` | 2 | 0 |
| `choch_reaction_too_wide` | 35 | 1 |
| `reaction_outside_zone` | 3 | 0 |
| `zone_failed` | 11 | 0 |
| `expired_no_ltf_choch` | 4 | 5 |

**Why 60 pips rarely fits**: over the 40 XAU taps that produced a CHoCH, the tap (proximal edge) is a median 54 pips from S_ltf, but the CHoCH closes a median 87 pips from it (quartiles 67 / 87 / 116). The close that breaks the post-tap swing is usually already back above the proximal edge (32 of 40, median 33 pips above).

**Why so few are published**: zones counted once, at their first tap inside the window, in the order the gates run.

| Gate | XAU | EURUSD | GBPUSD | USDJPY | GBPJPY |
|---|---|---|---|---|---|
| zones tapped | 1427 | 1424 | 1476 | 1383 | 1395 |
| `zone_strength_below_minimum` | -83 | -121 | -111 | -103 | -105 |
| `zone_aged` | -43 | -37 | -32 | -29 | -35 |
| `zone_not_fresh` | -42 | -43 | -40 | -32 | -24 |
| `departure_no_break` | -655 | -650 | -701 | -648 | -673 |
| `m5_zone_unnested` | -368 | -362 | -382 | -368 | -354 |
| `zone_wrong_half` | -98 | -77 | -86 | -75 | -100 |
| `against_htf` | -43 | -61 | -48 | -55 | -45 |
| confluence floor | -7 | -10 | -11 | -7 | -4 |
| `no_target_room` | -23 | -63 | -65 | -64 | -51 |
| passed every gate | 65 | 0 | 0 | 2 | 4 |
| published (one zone per bar) | 55 | 0 | 0 | 2 | 4 |

The thresholds are the owner's and were not tuned to this result.

## Rollback

Analysis Engine: `publish_on: confirmation`, `maximum_zone_touches: 2`, `minimum_target_r: 1.0`. Algo Bot: `enabled_strategies: []`. Roll both back together: a tap published to a bot without the CHoCH rule would be bought on the touch.

## Deferred

Order Block and FVG (same single-candle confirmation and touch fills) and SL60 case b for the other strategies are not changed here.
