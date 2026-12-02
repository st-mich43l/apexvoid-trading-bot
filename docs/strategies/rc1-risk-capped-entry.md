# RC-1: risk-capped entry zone (standard XAU)

Owner rule: the Algo Bot never plans, publishes or submits a standard XAU entry whose stop distance, measured on the **furthest executable leg**, is above **50 pips**
(5.00 price units, pip 0.1). The Analysis Engine (AE) keeps publishing technically valid opportunities, including ones whose stop is 70 pips from the proximal edge;
the Algo Bot refines the entry zone to the part that fits, and refuses when no executable part fits. Nothing is widened, nothing is tightened.

Scope: XAU, non-scalp lane (`xau_non_scalp`: not an M1 scalp, not `is_scalp_strategy`), Go-origin plans. Out of scope and byte-identical with RC-1 on: the scalp lane
(its own 40-pip cap), every FX pair, manual signals. Trendline stays one price (checked against the ceiling, never moved or rounded).

## Root cause

AE publishes a deep-entry zone: 30-40 pips wide, its stop up to 70 pips from the **proximal** edge (`stop_envelope` 50-70, `stop_budget_deep_entry`). The Algo Bot then
planned the ladder from the proximal side and pushed the stop further out whenever the widest leg sat under the 50-pip envelope minimum (and snapped it to a whole number
on the card). 424 of 563 standard XAU plans the planner produced over 30 days had a widest-leg stop above 50 pips, and 63.3% of the 166 plans production actually traded
since 3 Nov (median 57, p90 70). Nothing between the opportunity and the order checked a risk ceiling on the legs themselves, and `max_slippage_ticks` was a flat 10.

## Flow

```
AE opportunity (zone, invalidation)
  -> execution_policy: raw AE zone -> refine_entry_zone(): intersection with [invalidation + 50 pips] (BUY) / [invalidation - 50 pips] (SELL)
       unchanged   zone already inside the ceiling: AE's zone exactly (no rounding)
       refined     zone cut on the proximal side, interval rounded INWARD, stop rounded OUTWARD (never tighter than AE's invalidation)
       refused     risk_capped_entry_zone_unavailable (no part of the zone fits) / risk_capped_entry_below_minimum_width (< 30 pips left; never stretched)
  -> route (resting ladder in the refined zone; market only with the quote inside it - a quote outside is never chased: risk_capped_entry_waiting_retest)
  -> ladder 60/20/20 one price step apart from L1 toward the stop; every leg checked (risk_capped_ladder_unavailable if a leg would pass the stop;
     the whole plan is refused, a leg is never invented or dropped to "fit")
  -> plan_go_invalidation_stop(invalidation=AE's, widen_to_minimum=False, enforce_rounded_maximum=True)  [risk_cap_exceeded_after_rounding]
  -> trade_plan_builder: card snapping skipped for risk-capped plans; fit_entry_legs_to_volume; _enforce_entry_risk() on the FINAL plan; max_slippage_ticks =
     the headroom the ceiling leaves (a leg at exactly 50 pips gets 0); entry.max_stop_distance = 5.0 stamped on the plan
  -> TradePlan.validate (Python) / ValidateMaxStopDistance (C#) on receipt: every leg and the risk leg within the ceiling
  -> executor, immediately before each market submission: live ask (BUY) / bid (SELL) beyond the ceiling -> wait, never submit [risk_cap_exceeded_at_submission]
     a later leg whose re-anchor on L1's real fill would pass the ceiling keeps its declared price; L1 filled past the ceiling leaves the later legs declared
```

The 30 Nov "always three legs 60/20/20" and "a later leg re-anchors to L1's real fill" rules are kept. Where the ceiling and "always three legs" cannot both hold, the ceiling wins by
refusing the plan (`risk_capped_ladder_unavailable`), never by shortening the ladder.

## Reason codes

`risk_capped_entry_refined`, `risk_capped_entry_unchanged`, `risk_capped_entry_zone_unavailable`, `risk_capped_entry_waiting_retest`, `risk_capped_entry_below_minimum_width`,
`risk_capped_ladder_unavailable`, `risk_cap_exceeded_after_rounding`, `risk_cap_exceeded_at_submission`, plus the generic `xau_execution_stop_cap_exceeded` for the final-plan check.
The worker logs one `risk_capped_entry id=... reason=... original_zone=... refined_zone=... original_max_risk_pips=... refined_max_risk_pips=... leg_stop_pips=... rejection=...` line per
evaluation; the policy `measured` carries `original_entry_zone_*`, `refined_entry_zone_*`, `original_max_risk_pips`, `refined_max_risk_pips`, `risk_reduction_pips`,
`refined_entry_zone_width_pips`, `structural_invalidation`, `risk_capped_leg_stop_pips`, `target_room_before_refinement_pips`. The Telegram card shows the refined zone and the executable stop;
XAU cards print exact two-decimal prices when the price is not whole (whole numbers keep printing whole).

## Configuration

`config/execution.yml` `execution.entry_risk` (default **off**, documented) with the XAU override in `config/instruments.yml` (`mode: enforce`, `maximum_stop_pips: 50`,
`minimum_entry_zone_width_pips: 30`). Keys: `mode` (`off` / `enforce`, quoted: YAML 1.1 reads bare `off` as false), `refinement_enabled`, `maximum_stop_pips`,
`minimum_entry_zone_width_pips`, `preserve_structural_invalidation` / `enforce_per_leg` (must be true), `enforce_before_submission`, `allow_entry_zone_expansion` (must be false);
an unknown key, a bad mode or a violated invariant stops startup (`ConfigurationError`). The AE's `go_stop_envelope` cap can only narrow the ceiling, never loosen it.
**Rollback: `entry_risk.mode: "off"`** in the XAU pack (Algo Bot restart) restores the previous planner exactly; the executor ceiling then has nothing to enforce (older plans carry no `max_stop_distance`).

## Behaviour changes to know about

1. Standard XAU stops are no longer widened to the 50-pip floor (`widen_to_minimum` is off when risk-capped): a stop that AE placed at 14.5 pips stays at 14.5.
2. The whole-number card snap is skipped for risk-capped plans (a snapped price could break the ceiling); cards print exact prices where needed.
3. **The 30-pip minimum width and the 50-pip ceiling together refuse most of what AE publishes today** (see the evidence): AE's zones are ~35 pips wide with the invalidation
   ~70 pips from the proximal edge, so a 50-pip cut leaves ~15 pips. This is the specified behaviour; the lever is `minimum_entry_zone_width_pips`, or AE publishing a zone that fits 50.

## Replay evidence (production, read-only, no look-ahead)

`algo-bot/scripts/rc1_replay.py` runs the real Go adapter and the real `build_trade_plan_from_strategy_match` on every XAU opportunity from the production
`analysis_opportunities.creation_envelope`, once with `entry_risk.mode` off (baseline) and once enforced, at each bar close from creation to expiry using only the quote known at that close
(bid = close, ask = bid + 3 pips); the first accepted plan is simulated forward with `xau_review_replay.simulate_ladder` (24 h horizon, TP 1R-4R closing 40/20/20/20, break-even
at TP1, a bar that touches stop and target is a stop). Results are in R of each plan's own weighted planned risk; XAU sizing uses the equity table, so every plan risks the same share
of equity and a narrower stop gets more volume. Window: 3 Nov - 1 Dec 2026 (30 days, 897 opportunities, 766 standard, 831 adapted; 66 refused by the adapter in both modes), M15 bars
(the only 30-day granularity in Redis); the same run on M5 bars covers 11.5 days (161 standard) and agrees.

| 30 days, M15, standard XAU | baseline | RC-1 |
|---|---|---|
| opportunities whose AE zone is above 50 pips at the proximal edge | 682 of 766 (89.0%) | - |
| zone verdict | - | refined 91, unchanged 59, `below_minimum_width` 533, `zone_unavailable` 83 |
| plans the planner admits | 563 | 150 (recovered 0, lost 413: 410 `below_minimum_width`, 3 `zone_unavailable`) |
| widest-leg stop, median / p90 / max (pips) | 60 / 70 / 70 | 40 / 50 / 50 |
| plans above 50 pips | 424 of 563 | **0 of 150** |
| stop moved outward from AE's invalidation | 454 of 563 | **0 of 150** |
| legs per plan (3 / 1) | 548 / 15 | 138 / 12 |
| same 150 opportunities: win rate / net R / expectancy / PF / max DD | 54.9% / +17.63 / +0.122 / 1.27 / 19.3R | 54.9% / +37.72 / +0.262 / 1.58 / 11.9R |
| paired difference per opportunity (RC-1 - baseline), 95% bootstrap | | +0.134 R [-0.006, +0.268] |
| the 400 plans only the baseline admits | n=400, win 44.0%, net -36.89 R, PF 0.84 | not taken |
| every admitted plan | n=544, net -19.26 R, PF 0.93, DD 84.9R | n=144, net +37.72 R, PF 1.58, DD 11.9R |
| never filled / every leg filled | 19 of 563 / 434 of 544 | 6 of 150 / 105 of 144 |

M5 (11.5 days): standard 161, admitted 159 -> 45, common 45: +8.20 R -> +19.91 R, paired +0.260 R [+0.084, +0.460]; the 112 baseline-only plans -4.86 R.
Scalp-lane control (65 opportunities): 37 admitted in both modes, **0** plans differ in stop or legs. The zone verdict as a function of `minimum_entry_zone_width_pips`
(geometry only): 30 pips 19.6% usable, 25 pips 32.5%, 20 pips 46.1%, 15 pips 62.3%, 10 pips 77.8%.

What production actually did (algo_auto, 166 plans since 3 Nov, 164 closed): stop above 50 pips 105 plans, +0.59 R, PF 1.01, win 49.5%; at or under 50 pips 59 plans, +6.89 R, PF 1.25, win 52.5%.
Production stops were beyond AE's technical invalidation in 142 of 166 plans (the replayed baseline: 454 of 563).

Fidelity of the baseline replay: the adapter's invalidation equals production's `technical_invalidation` in 127 of 127 matched plans; the baseline replay admits 127 of the 165 opportunities
production traded (77.0%; M5: 60 of 62), its stop price equals production's in 65% (M5 48%: the stop depends on the leg ladder and so on the exact quote), and it admits a median 6 minutes
(M5: 10) earlier than production because the confirmation wait, arbitration and exposure gates are not replayed.

What the replay cannot say: it replays the planner, not the pipeline. "Admitted" is an upper bound on what executes (arbitration, same-direction and currency exposure, the candle wait and
the owner's admission rules sit on top), the M15 quote hides intrabar moves (a bar touching stop and target is a stop, so both modes are scored conservatively), no `market_bars` archive or
M1 history beyond 35 hours exists to refine it, and the R comparison is selection-confounded: the +0.134 R improvement on the common set is not significant on M15 (the interval includes 0),
and the baseline-only plans being negative is a statement about those plans, not a causal effect of the ceiling. The reliable results are the mechanical ones: no RC-1 plan above 50 pips, no stop
moved, the scalp lane unchanged, and ~73% fewer standard plans.

## Before / after (production envelopes)

BUY Key Level, 3 Nov 00:10 UTC, AE zone 3948.77-3952.11, invalidation 3946.86 (52.5 pips at the proximal edge):
baseline stop 3945.00 (60 pips, widened and snapped), legs 3951 / 3950 / 3949 (60/20/20); RC-1 stop 3946.86 (39.7 pips), legs 3950.83 / 3949.83 / 3948.83. Simulated: tp2_then_stop +1.00 R vs tp3_then_stop +1.83 R.

SELL Key Level, zone 3939.74-3944.08, invalidation 3946.34 (66 pips): the ceiling leaves 27.4 pips < 30, RC-1 refuses `risk_capped_entry_below_minimum_width`;
the baseline traded it (stop 3947.00, 60 pips) and it was a +1.47 R winner (a cost of the specified rule, in the evidence above).

Synthetic BUY (unit tests): zone 3890-3902, invalidation 3888 (140 pips) -> refined 3890-3893, ladder 3893 / 3892 / 3891 at 50 / 40 / 30 pips, `max_stop_distance` 5.0, the quote at 3897 not chased.

## Files

Algo Bot: `app/autotrade/risk_capped_entry.py` (new: geometry, settings, per-leg checks), `execution_policy.py`, `trade_plan_builder.py`, `trade_plan.py` (`entry.max_stop_distance`), `worker.py` (diagnostics),
`trade_card.py`, `app/core/config.py` (validation). cTrader executor: `TradePlan.cs`, `TradePlanExecutionEngine.cs`, `TradePlanRuntime.cs`. Config: `config/execution.yml`, `config/instruments.yml`.
Tests: `algo-bot/tests/test_rc1_risk_capped_entry.py`, `ctrader-engine/tests/RiskCeilingTests.cs`; five older fixtures re-based on the 50-pip ceiling (reasons in their comments). Replay: `algo-bot/scripts/rc1_replay.py`.

## Reproducing the replay

Read-only exports from production (each psql session `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`, Redis `ZRANGE` only), into one directory `D`:

```
opps_full.jsonl  SELECT jsonb_build_object('id',opportunity_id,'state',state,'terminal_at',terminal_at,'envelope',creation_envelope)::text FROM analysis_opportunities WHERE symbol='XAU' AND created_at >= <since> ORDER BY created_at
snaps.jsonl      SELECT to_jsonb(t)::text FROM (SELECT plan_id, opportunity_id, strategy, direction, admitted_at, technical_invalidation, final_stop_price, final_stop_pips, stop_adjustment, entry_route FROM auto_trade_plan_snapshots WHERE symbol='XAU') t
results.jsonl    SELECT to_jsonb(t)::text FROM (SELECT group_id, net_r, stop_pips, exit_path, closed_at FROM auto_trade_results WHERE symbol='XAU' AND trade_stream='algo_auto') t
bars_M15.jsonl   redis-cli --raw ZRANGE bars:XAU:M15 0 -1     (bars_M5.jsonl likewise)
python algo-bot/scripts/rc1_replay.py --data D --out OUT --bars M15
```

## Deployment

Algo Bot, the cTrader executor and the config (`execution.yml` + `instruments.yml`, including the host copy kept in `ansible-library`) go together: an executor without the Algo Bot change has nothing to
enforce, an Algo Bot without the executor change enforces at planning only. Neither the Analysis Engine nor the schema contract is touched (`entry.max_stop_distance` is a new optional plan field; an older executor ignores it).
Expect roughly a quarter of today's standard XAU plans (see the table); decide `minimum_entry_zone_width_pips` before deploying if that is not the intended volume.
