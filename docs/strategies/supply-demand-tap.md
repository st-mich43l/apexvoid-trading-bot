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

The tap is never bought.

- **Window**: S + 40 to S + 60 pips. An instrument without a fixed stop uses its stop envelope (min to max), e.g. EURUSD 12-20.
- **Lower timeframe**: M1 for M5 and M15 zones, M5 for H1 zones. Closed bars only.
- **Trigger**: after price has been inside the window (or deeper), a bar closes above the latest swing high (2 bars each side) formed since the tap, bullish, with a body of at least 0.6 of its range.
- **Order**: one market order at that close. Stop exactly 60 pips (the window's far edge) from the fill, which is at or beyond S. No ladder, no risk leg, no SL60 case-b refit. Targets, break-even and sizing follow the existing rules for a 60-pip stop.

| Outcome (`sd_entry{outcome}`) | When | Setup |
|---|---|---|
| `entered` | the trigger closed inside the window | plan published; `sd_wait_seconds` adds tap close → publish |
| `choch_outside_window` | the trigger closed, or the quote already is, beyond S + 60 | ended |
| `zone_failed` | a lower-timeframe bar closed below S first | ended |
| `expired_no_ltf_choch` | no trigger within `reaction_freshness.max_minutes` (60) of the tap close | expired |

A trigger whose close is below the window waits for the next one. Only the latest closed bar can be traded: a trigger the bot did not see in time is not entered late. While waiting the setup is `IN_ZONE_WAITING_M1` (`waiting_ltf_choch`).

The plan records `confirmation_source: ltf_choch_m1` (or `_m5`), the trade card shows "LTF CHoCH M1", and the plan's audit record carries `sd_tap_ts`, `sd_ltf`, `sd_structural_stop`, `sd_window_low`, `sd_window_high`, `sd_choch_bar_ts`, `sd_choch_close`, `sd_broken_swing`, `sd_fill`.

## Configuration

`analysis.strategies.{supply,demand}`: `publish_on: tap`, `require_departure_break`, `require_htf_location`, `require_htf_trend_or_nesting`, `m5_requires_parent_zone` (all true), `maximum_zone_touches: 0`, `minimum_target_r: 2.0`, `room_risk_pips: 60`.

`execution.ltf_choch_entry`: `enabled_strategies: [supply, demand]`, `window_far_pips: 60`, `window_near_pips: 40`, `ltf_for: {M5: M1, M15: M1, H1: M5}`, `pivot_bars: 2`, `min_body_fraction: 0.6`.

## Measured before deploy: these two strategies almost stop trading

Replay of 1 Sep to 18 Dec 2026, five symbols, Go replay plus the Algo Bot plan path: master planned 825 supply/demand trades (674 filled), this version planned **1**. Of 61 published taps, 1 entered, 12 were `choch_outside_window`, 13 `zone_failed`, 35 `expired_no_ltf_choch`.

The main reason is geometry: on XAU the tapped proximal edge is a median 151 pips beyond S (none of the 55 is within 60), so a tap starts far above the S+40..S+60 window and price usually does not reach it within the hour (23 of the 29 XAU expiries), or goes through it. The thresholds are the owner's and were not tuned to this result.

## Rollback

Analysis Engine: `publish_on: confirmation`, `maximum_zone_touches: 2`, `minimum_target_r: 1.0`. Algo Bot: `enabled_strategies: []`. Roll both back together: a tap published to a bot without the CHoCH rule would be bought on the touch.

## Deferred

Order Block and FVG (same single-candle confirmation and touch fills) and SL60 case b for the other strategies are not changed here.
