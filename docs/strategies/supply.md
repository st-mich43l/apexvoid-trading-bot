# Supply (supply v16)

> **PR-SEL2 (22 Dec 2026, supply v17):** R1 (`require_location`) refuse a setup that would otherwise publish (reasons in [selection-rules.md](selection-rules.md): `location_against`, `against_h1_trend`, `departure_weak`). One line each to roll back; nothing else on this page changed.

**SD-R1.** Zones originate on M15 or H1. A closed M5 bar confirms the reaction. M1 feeds execution and monitoring.

> **PR-MATH1 (17 Dec 2026, supply v16):** every threshold on this page that was a fixed pip number (`*_pips`, `entry_max_width_price`, `typical_spread_pips`) is now `max(<name>_atr x ATR, <name>_spread_multiple x spread)`, the ATR multiple measured on market noise. The keys and values are in [thresholds](../research/math1/thresholds.md), the study in [report](../research/math1/report.md), and what the change did to the candidates in [replay](../research/math1/replay.md). Where a formula below still names a `*_pips` key, read the `*_atr` / `*_spread_multiple` pair that replaced it.


**Historical S1 (2 Dec 2026, v15): a confirmed reaction only, and M5 structure.** Owner rules: trade quality first, setups are found on M5, M15 and H1 (M1 only executes), and a setup publishes on a confirmed reaction, never a bare touch. (1) `require_confirmation: true` (read with `strategyutil.ParseRequireConfirmation`, default from the global `analysis.require_candle_confirmation`, which stays `false`): the touch-only branch never publishes and the `candle_confirmation_optional` evidence is never emitted; a zone that is known but not touched is still observed exactly as before, and the Algo Bot still refuses that observation (`reaction_confirmation_unavailable`). (2) `structure_timeframes: [M5, M15, H1]`: an M5 zone is judged on M5's own bars and M5 ATR. A zone of this strategy that lies inside another qualifying zone of the same strategy on a longer frame is the same thesis seen smaller: the longer frame publishes and the nested M5 one is counted `strategy_refused{reason="duplicate_thesis"}` (`strategyutil.NestedInHigherFrame`; only an M5 zone is ever the nested one, so M15 and H1 behave as in v14). (3) Retirement by the structure's own frame: the engine withdraws a published setup on a close of that frame beyond the far edge by `structure_close_buffer_atr` (0.1) x that frame's ATR (the Q0 generalisation), so an M5 setup is retired by M5 closes. Unchanged: the entry plan, `entry_max_width_price`, `StopBudget.Fit`, the targets, the room rule, the zone score and the confluence floor, the stop envelope (50-70 pips on XAU), the ladders and every Algo Bot rule. **Rollback**: `require_confirmation: false` and `structure_timeframes: [M15, H1]`; with those two keys the candidates are identical to v14 (proved by replay on five symbols and by `s1_config_test.go`). Opportunity ids change once at deploy (the version is part of the id). Deploy: Analysis Engine only.

`supply`, `v16`. Implemented in `analysis-engine/internal/strategy/supply`, self-contained and SELL only: it reads the closed bars and the facts of the frames in the market context and nothing else (`strategyutil`'s shared confirmation spine, `internal/zone` and `internal/reaction` are not used, and it shares no code with `demand`; `test/architecture/strategy_ownership_test.go` enforces it). Algorithm versions: `structure=v2`, `liquidity=v1`, `zone=v1`, `config=3`. The strategy's whole configuration is `analysis.strategies.supply`.

**Deep entry (PR-E1, v11).** When the structural stop from the proximal edge of the entry band is wider than the instrument cap, the strategy no longer refuses at once: `strategyutil.StopBudget.Fit` keeps the invalidation where structure puts it and cuts the entry band to the part from which the stop is within the cap (BUY: prices <= invalidation + cap; SELL: prices >= invalidation - cap, the cut edge rounded to the tick toward the inside). The candidate's entry band is the cut band (evidence `stop_budget_deep_entry`, quality measure `deep_entry_pips` = how far the proximal edge moved) and `Candidate.Structure` still carries the whole zone; room and target are recomputed from the new proximal edge. A band whose far edge is still beyond the cap, or a cut band narrower than `deep_entry_minimum_width_pips` (instrument, XAU 3.0, FX 0.5), is refused and counted as before. The identity (`StructuralID`, `SetupKey`) does not contain the entry band, so it is unchanged. 

**v8 (candle windows).** A structure stays tradable for as long as its own frame holds it: one whose origin precedes the 150-bar M5 execution window is bound with `OriginIndex` -1, keeps its identity (`StructuralID` and `formed_at` come from the origin bar's time) and has its leg/departure extreme read by time from the structure frame plus the M5 bars since ([analysis-engine-windows](../analysis-engine-windows.md)). Until v7 it was dropped after 12.5 hours. The quality measure `zone_departure_atr` is unknown for such a structure (the M5 bars after its origin are gone).

**v9 (zone score and dealing range).** The zone score that sets the stars (the points for a fresh zone, a key level, a round number, liquidity, session levels, a sweep, a higher-timeframe zone and a trendline) is now this strategy's own (`zonescore.go`); the strategy no longer reads the shared `frame.TechniqueZones` score. Its higher-timeframe point compares a zone with **this strategy's own** supply zones on the frames above it, not with every zone of every technique. The premium/discount point reads a corrected dealing range ([premium-discount](premium-discount.md)). A zone earns `supply_zone_premium` when it was awarded the points; the quality measure `pd_position` is where its proximal edge sits in that range.

**v13 (SD-1 to SD-5, SD-2 and SD-3 audits).** The zone is anchored on a classified major swing and the base it was made in, only a zone of at least moderate strength publishes, the entry is chosen from candidate prices inside the whole zone, the lifecycle tests use the complete structural zone and no bar the verdict has not seen, and quality is v3 for swing zones. The details, the replay evidence and the rollback leaves (`zone_model`, `entry_model`, `minimum_zone_strength`) are in [supply-demand-structure.md](supply-demand-structure.md). The sections below describe the legacy zone (`zone_model: legacy`) where they differ.

## Thesis

A supply zone found on M15 or H1 is where a strong move down began. When M5 trades back up into it, rejects it, and there is room below to the next opposing structure, the zone is defended. The strategy refuses the other case and says why: an entry with no room in front of it.

## Structure (`structure.go`)

SD-R1 restricts `structure_timeframes` to M15 and H1. Each forms zones from its own closed bars and ATR. M5 confirms the reaction. `structure.timeframe` records the origin and `timeframe` the decision clock. The S1 configuration above is historical.

- **Departure**: a run of consecutive down candles that moved at least `displacement_atr_mult` x ATR, at least half of them with a body of at least `momentum_body_fraction` of their range.
- **Zone**: the range, wicks included, of the 3 candles before the departure's first candle. It exists from the close of the candle that ended the departure; a touch before that is its formation, not a reaction.
- **Dead or spent**: a close above the zone's high is a break; the zone survives it only when a close returns inside within 6 bars (a sweep), and at most twice; a zone touched more than 30 times, or more than `maximum_zone_touches` (2), is spent. Wider than `maximum_zone_atr` of its frame's ATR it is a region, not a zone.
- The entry band is the zone's proximal (lower) slice, clipped to `entry_max_width_price`.

The zone is bound to the M5 frame by time: its first touchable M5 bar is the first one opening at or after the close of the structure candle that ended the departure.

## Confirmation (`confirm.go`)

Unchanged from v6, and owned here: after a touch of the entry band from below, within `reaction_lookback_bars` (3), one of `wick_rejection`, `sweep_reclaim`, `rejection_choch`, `strong_reclaim`, `engulfing` (`engulfing_minimum_range_atr` x the M5 ATR). The candidate's `Reaction` carries the touch and confirmation bar times, `ReactionType "rejection"` and the pattern.

## Entry, stop, room, target (`decision.go`, `candidate.go`, `geometry.go`)

- **Entry**: price at the band or within `maximum_entry_atr` x the M5 ATR below its proximal edge, not above it.
- **Stop**: above the whole zone and above the extreme of the M5 bars from the touch to the confirmation, plus `invalidation_buffer_atr` x the M5 ATR (`invalidation_beyond_reaction_extreme` when the reaction's extreme set it). Over the instrument stop cap it is refused, never tightened; `stop_budget_floor` below the floor.
- **Room**: the obstacles below the entry, nearest first, are (a) every confirmed fractal swing low (`obstacle_pivot_bars` bars on each side, causal: a pivot is known only once its right-hand bars have closed) of the structure frame (M15 or H1) that no M5 close has gone below since it was known (M5 pivots are not obstacles since v10: a 2-bar M5 fractal is noise, and M5 only confirms and enters), and (b) the low of the departure, from its first candle to the decision bar. The nearest obstacle is the target (`nearest_opposing_structure`) when it is at least `minimum_target_r` x the risk away; closer, the entry has no room and is refused (`no_target_room`). With no obstacle the target is `fallback_target_r` x the risk (`fixed_reward_risk`).
- **No extension rule**: a zone sits at the origin of its departure.
- **Selection**: among this strategy's confirmed zones on one bar, the most stars, then the nearest entry. The competition is among SELL zones only.

## Zone score and premium/discount (`zonescore.go`, `dealing.go`)

Points per fact: fresh (never touched) 3 · touched once 1 · a supply base 1.5 · a key level inside 2 · a round number inside 1 · a buy-side pool just above 2 · each distinct unswept session high in or just above 2 · the zone wholly in the premium half of the dealing range `pd_position_score` (2) · a grade-A bearish sweep into the zone 2 · inside a supply zone of this strategy on a higher frame 3 · an unbroken trendline through it 1.5. The facts (key levels, pools, session levels, sweeps, trendlines, `round_step`) are read from the frames. The zone's frame's dealing range is built from its last confirmed swing high and low (`structure_pivot_bars`) and extended by every high and low since: it always contains price. Premium/discount is a score input, never a gate.

## Qualification and evidence

The shared confluence rubric (stars, floor `confluence_floor`) with factors the confirmation measurably showed (the wick, the engulfing body, a reclaim, a change of character, the higher timeframe bias, the zone's touches, a fibonacci touch). **The floor reads only the zone score** (v1 stars come from the zone score, normalised by 24.5 and cut at 8/20.5 and 12/20.5, plus 2.5 for a fibonacci touch): the factors above are computed and published, but they do not decide stars for this strategy ([candle confirmation](candle-confirmation.md#known-limits-of-false)). Evidence codes: `supply_zone_confirmed`, `m5_supply_zone_rejection_confirmed`, `htf_zone_<tf>`, `supply_zone_premium` (the points were awarded), `invalidation_beyond_reaction_extreme`, the stop budget code. Quality (informational, never a gate): the zone-family dimensions plus the measures `room_r` and `pd_position`.

## Refusals

`strategy_refused{symbol, strategy="supply", structure_timeframe, reason}` (a Go counter; `reason` is `no_target_room`). A structure is counted once per evaluation; the counter never blocks one.

## Configuration

Every key of `analysis.strategies.supply` (`structure_pivot_bars` and `pd_position_score` are new in v9) has a consumer in the package and every key the package reads is there; the engine injects only the instrument scale (`pip_size`, `entry_max_width_price`, the stop envelope) and the shared confluence rubric. `minimum_strength` (read only by the deleted resting path) and `minimum_target_distance_atr` (replaced by `minimum_target_r`) of v6 are gone; `higher_timeframes` became `structure_timeframes`.

## Measured against v6

See the pull request that introduced v7. Commit A moved the code and was proven identical to master by replay. One thing master did is not kept: **the v6 supply publisher took the best decision of the bar across supply AND demand zones and published it only if it was a SELL**, so a better demand reaction on the same bar suppressed a supply one (and the reverse). That coupling existed only because both strategies were one publisher; v7 selects among SELL zones only. The PR reports how many setups that releases. The figures are publish counts, not profit: no capture here knows what a published setup went on to do.

## History

### Spent zones (v3)

A confirmed reaction on a zone already touched more than `maximum_zone_touches` (2) times no longer publishes; the frozen Python publishers had no such limit (the parameter is opt-in, default 0 = unlimited, and the parity golden still proves the frozen contract with it off). Replay of the 2026-09-14 to 10-14 captures, hypothetical causal fills, per side and half (dev before 2026-10-07 / out of sample after): zones touched 3 or more times -0.06 / -0.21R; touched at most once +0.04 / +0.12R. Hypothetical mean over all filled setups moved from -0.01R to +0.03R, 95% interval [-0.10, +0.17]. The rule was chosen after looking at both halves, so the out-of-sample figure is a consistency check, not an independent test.

What this does not fix: Demand stays negative in the replay in every slice (fresh zones, either timeframe, either half); Supply is flat. A one-month, one-regime sample cannot say whether that is the detector or the month, so no further tuning was made. The technical-RR-below-1 geometry finding was left alone: technical RR does not separate outcomes in the replay (setups with RR below 1 averaged -0.07R, 2 or more -0.12R), so a filter on it would be a logic change without evidence.

**Reaction after formation (Q2).** The zone exists once its displacement leg has ended (`Zone.BreakIndex`); a touch or confirmation on the leg's own bars is its formation, not a reaction to it (222 of 1,742 replayed confirmed Supply opportunities were of that kind; a later valid reaction replaced 34).


- v3: the spent-zone limit; v4: reaction-anchored stop; v5: instrument stop budget; v6: M15/H1 structure.
- v7: the package owns its mechanism; M15/H1 structure only; room refusal; no competition with demand.
- v9: the owned zone score, own higher-timeframe zones, the corrected dealing range ([premium-discount](premium-discount.md)).
- v10 (5 Nov 2026): room obstacles from the structure frame only (no M5 pivots). Rollback: revert `geometry.go` and the version.
- v8: a structure older than the M5 execution window stays tradable ([analysis-engine-windows](../analysis-engine-windows.md)).

## Release

Deploy the Python bot first (or together with Go). The repo's `config/` is the production configuration; no ansible change is needed. Opportunity ids change once at deploy (the strategy version is part of the id).
