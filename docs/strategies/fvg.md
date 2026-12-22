# Fair Value Gap (fvg v13)

> **PR-SEL2 (22 Dec 2026, fvg v15):** R1 (`require_location`) and R2 (`refuse_against_h1_trend`) refuse a setup that would otherwise publish (reasons in [selection-rules.md](selection-rules.md): `location_against`, `against_h1_trend`, `departure_weak`). One line each to roll back; nothing else on this page changed.

> **PR-MATH1 (17 Dec 2026, fvg v14):** every threshold on this page that was a fixed pip number (`*_pips`, `entry_max_width_price`, `typical_spread_pips`) is now `max(<name>_atr x ATR, <name>_spread_multiple x spread)`, the ATR multiple measured on market noise. The keys and values are in [thresholds](../research/math1/thresholds.md), the study in [report](../research/math1/report.md), and what the change did to the candidates in [replay](../research/math1/replay.md). Where a formula below still names a `*_pips` key, read the `*_atr` / `*_spread_multiple` pair that replaced it.


## Strategy ID / version

**S1 (2 Dec 2026, v13): a confirmed reaction only, and M5 structure.** Owner rules: trade quality first, setups are found on M5, M15 and H1 (M1 only executes), and a setup publishes on a confirmed reaction, never a bare touch. (1) `require_confirmation: true` (read with `strategyutil.ParseRequireConfirmation`, default from the global `analysis.require_candle_confirmation`, which stays `false`): the touch-only branch never publishes and the `candle_confirmation_optional` evidence is never emitted; a gap that is known but not touched is still observed exactly as before, and the Algo Bot still refuses that observation (`reaction_confirmation_unavailable`). (2) `structure_timeframes: [M5, M15, H1]`: an M5 gap is judged on M5's own bars and M5 ATR. A gap of this strategy that lies inside another qualifying gap of the same strategy on a longer frame is the same thesis seen smaller: the longer frame publishes and the nested M5 one is counted `strategy_refused{reason="duplicate_thesis"}` (`strategyutil.NestedInHigherFrame`; only an M5 zone is ever the nested one, so M15 and H1 behave as in v12). (3) Retirement by the structure's own frame: the engine withdraws a published setup on a close of that frame beyond the far edge by `structure_close_buffer_atr` (0.1) x that frame's ATR (the Q0 generalisation), so an M5 setup is retired by M5 closes. Unchanged: the entry plan, `entry_max_width_price`, `StopBudget.Fit`, the targets, the room rule, the zone score and the confluence floor, the stop envelope (50-70 pips on XAU), the ladders and every Algo Bot rule. **Rollback**: `require_confirmation: false` and `structure_timeframes: [M15, H1]`; with those two keys the candidates are identical to v12 (proved by replay on five symbols and by `s1_config_test.go`). Opportunity ids change once at deploy (the version is part of the id). Deploy: Analysis Engine only.

**Room against the real risk (FX2, v12).** "The risk" in the room rule below is the EFFECTIVE risk: the distance from the proximal entry edge to the stop execution takes, which is the structural distance to the invalidation or the instrument's stop floor when that is tighter (`strategyutil.StopBudget.EffectiveRisk`; the same basis Confluence Zone, iFVG and the SD-5 planner use). Execution widens a structural stop tighter than the floor to the floor and places the fixed-RR targets at 1R/2R of the widened risk (FX: median 1.83x in production; 32 of the 34 FX FVG/Order Block trades since 4 Nov were widened), so under v11 a trade with a 5-pip structural stop, a 12-pip floor and an obstacle 9 pips away passed `minimum_target_r: 1.0` (1.8R) with 0.75R of real room. The room gate (`no_target_room`), the `fallback_target_r` target and `room_r` use the effective risk; `room_r_structural` publishes the same distance in structural units (what v11 called `room_r`). Invalidation, entry band, stop budget fit and obstacles are unchanged, and an instrument whose structural stop is already at or above its floor (gold in practice) is judged exactly as before. Measured before merge (FX2 PR): the trades v12 would have refused had net R -9.44 (FVG -6.53, Order Block -2.90) against +5.26 for the kept ones, so it ships; rollback is reverting the version.

**Deep entry (PR-E1, v11).** When the structural stop from the proximal edge of the entry band is wider than the instrument cap, the strategy no longer refuses at once: `strategyutil.StopBudget.Fit` keeps the invalidation where structure puts it and cuts the entry band to the part from which the stop is within the cap (BUY: prices <= invalidation + cap; SELL: prices >= invalidation - cap, the cut edge rounded to the tick toward the inside). The candidate's entry band is the cut band (evidence `stop_budget_deep_entry`, quality measure `deep_entry_pips` = how far the proximal edge moved) and `Candidate.Structure` still carries the whole gap; room and target are recomputed from the new proximal edge. A band whose far edge is still beyond the cap, or a cut band narrower than `deep_entry_minimum_width_pips` (instrument, XAU 3.0, FX 0.5), is refused and counted as before. The identity (`StructuralID`, `SetupKey`) does not contain the entry band, so it is unchanged. 

`fvg`, `v13`. Implemented in `analysis-engine/internal/strategy/fvg`, self-contained: it reads the closed bars and the facts of the frames in the market context and nothing else (`strategyutil`'s shared confirmation spine, `internal/zone` and `internal/reaction` are not used; `test/architecture/strategy_ownership_test.go` enforces it). Algorithm versions: `structure=v2`, `liquidity=v1`, `zone=v1`, `config=3`. The strategy's whole configuration is `analysis.strategies.fvg`.

**v10 (5 Nov 2026): room from structure, sweep as evidence.** (1) The room check no longer counts M5 pivots as obstacles (below). (2) The prior-sweep gate of v9 is off (`require_prior_sweep: false`): the sweep is still measured and published (`m5_fvg_prior_sweep_<kind>`, `prior_sweep` 0/1) as evidence, and refuses nothing. Production volume had gone (XAU `fvg` 83 opportunities on 26-29 Oct, 1 after), and the research behind the gate was better in two lenses but worse when entry waits for an M5 rejection, as this strategy does, from about 70 comparisons. It becomes a gate again only after at least 150 forward-labelled FVG outcomes show the sweep improves results. The leg-extension refusal (`entry_at_leg_extreme`) is unchanged.

**v9 (sweep gate, 31 Oct 2026).** A gap was traded only when the impulse that made it followed a sweep of resting liquidity in its favour (`require_prior_sweep: true`, refusal `no_prior_sweep`). The structure break (BOS/CHoCH) by the impulse is measured, computed by this package causally, and never a gate.

**v8 (candle windows).** A structure stays tradable for as long as its own frame holds it: one whose origin precedes the 150-bar M5 execution window is bound with `OriginIndex` -1, keeps its identity (`StructuralID` and `formed_at` come from the origin bar's time) and has its leg/departure extreme read by time from the structure frame plus the M5 bars since ([analysis-engine-windows](../analysis-engine-windows.md)). Until v7 it was dropped after 12.5 hours. The quality measure `zone_departure_atr` is unknown for such a structure (the M5 bars after its origin are gone).

## Thesis

A fair value gap found on M15 or H1 is a standing imbalance. When M5 trades back into it, rejects it with a measured candle, and there is room to the next opposing structure, the imbalance is defended. The strategy refuses the other cases and says why: a gap that was closed through, a rejection that never came or is stale, an entry with no room in front of it, and an entry at the extreme of a stretched leg (the gap a leg printed on its way up, entered at the top).

## Structure (`structure.go`)

M5 confirms and executes, and since S1 it also finds gaps of its own (see S1 above). `structure_timeframes: [M5, M15, H1]` names the frames a gap is found on; each is judged on its own bars and its own ATR as of the candle that completed it (causal).

1. **Three-candle gap**: bullish when the first candle's high is below the third candle's low (mirror for bearish). The structural bounds are the whole gap; the **entry band** is its proximal slice, clipped to `entry_max_width_price` (the instrument's, injected).
2. **Definition**: width at least `minimum_gap_atr` of the frame's ATR (`gap_small`); the middle candle's body at least `minimum_displacement_body_atr` of that ATR and `minimum_displacement_body_ratio` of its own range (`displacement_weak`); and it closed in the gap's direction (`displacement_direction`). Same values for every instrument (the contract iFVG v3 uses).
3. **Dead once closed through** (`gap_closed_through`): any close of the gap's own frame after its third candle beyond the gap's far edge by more than `close_through_buffer_atr` of that bar's ATR. No reclaim forgiveness: a wick that closes back inside is the sweep, a close is the break. Judged before the fill test, which a close beyond the far edge always satisfies.
4. **Lifecycle** (unchanged from v6): a gap is not tradable when it is under one pip, wider than `maximum_zone_atr`, fully filled by a wick (a later low at or below a bullish band's low), or has taken more than 30 touches. A gap only exists from its third candle's close: a touch or rejection on that candle or earlier is its formation, not a reaction.

The M15/H1 gap is bound to the M5 frame by time: its first touchable M5 bar is the first one opening at or after the close of the candle that completed it.

## Confirmation (`confirm.go`)

On closed M5 bars after the gap exists:

- **Touch**: a bar that trades into the entry band and does not close beyond the gap's far edge.
- **Rejection**, within `confirmation_window_bars` (3) of the touch, the touch bar included, one bar that either
  - `wick_rejection`: closes beyond the band's proximal edge (a BUY above the band high) with a wick, in the trade direction, of at least `minimum_wick_ratio` of its range; or
  - `engulfing`: is an engulfing close of the prior bar with a range of at least `engulfing_minimum_range_atr` x the M5 ATR.
- The rejection must not be older than `confirmation_max_age_bars` (2) at the decision bar.

A touch without a rejection is counted `no_rejection`; a rejection that is too old, `stale_confirmation`. Sweep-reclaim, strong-reclaim and rejection-CHoCH are not confirmations of a gap. The candidate's `Reaction` carries the touch and rejection bar times, `ReactionType "rejection"` and the pattern.

## Entry, stop, room, target (`decision.go`, `candidate.go`, `geometry.go`)

- **Entry**: the entry band must be valid at the latest close (price at the band or within `maximum_entry_atr` x the M5 ATR of its proximal edge, not through it).
- **Stop**: beyond the whole gap and beyond the extreme of the M5 bars from the touch to the rejection, plus `invalidation_buffer_atr` x the M5 ATR (`invalidation_beyond_reaction_extreme` when the reaction's extreme set it). Over the instrument stop cap it is refused, never tightened; `stop_budget_*` evidence otherwise.
- **Room**: the obstacles in front of the entry, nearest first, are (a) every confirmed fractal swing (high for a BUY, low for a SELL) (`obstacle_pivot_bars` bars on each side, causal: a pivot is known only once its right-hand bars have closed) of the structure frame (M15 or H1) that no M5 close has gone through since it was known (M5 pivots are not obstacles since v10: a 2-bar M5 fractal is noise, and M5 only confirms and enters), and (b) the impulse extreme, the highest high (lowest low) since the gap's first candle. The nearest obstacle is the target (`nearest_opposing_structure`) when it is at least `minimum_target_r` x the effective risk away; closer, the entry has no room and is refused (`no_target_room`). With no obstacle the target is `fallback_target_r` x the effective risk (`fixed_reward_risk`).
- **Leg extension** (`entry_at_leg_extreme`): the leg runs from the lowest low of the structure frame from `leg_lookback_bars` before the gap's first candle to the impulse extreme. A leg of at least `extension_minimum_leg_atr` of the structure frame's ATR whose extreme the entry has retraced by less than `minimum_leg_retracement` is refused. It is not a premium/discount gate: it applies only to a stretched leg and only to the gap that leg printed.
- When both room and extension apply, both are counted.

## The prior sweep (`sweep.go`)

For the impulse whose first candle is bar *s* of the gap's own frame (the gap's first candle: two bars before the one that completed it), in favour of the gap's side (BUY described, SELL mirrors): within `sweep_lookback_bars` (6) before *s*, *s* included, a bar traded through a level of sell-side liquidity known before that bar:

- `swing`: a fractal low of `sweep_pivot_bars` (2) bars on each side of this package's own detection, already confirmed at the bar before, formed within `sweep_level_max_age_bars` (96) bars of the sweeping bar and not traded below by any bar since its confirmation;
- `pdl` (SELL: `pdh`): the previous trading day's low, finalized and available at the open of the sweeping bar (the frame's session levels, built from the whole history);
- `session`: a finalized Asia or London low (SELL: high) available at the open of the sweeping bar.

The earliest sweeping bar decides; on one bar `pdl`/`pdh` outranks `session` outranks `swing`, and within a kind the deepest sweep. Nothing after the bars of the frame is read. `require_prior_sweep: false` runs the same test, publishes it and never refuses. The gate is the last test of a setup that would otherwise publish, so `no_prior_sweep` counts what the gate cost.

## Qualification and evidence

The shared confluence rubric (stars, floor `confluence_floor`) with factors that are measured, not assumed: `WickRejection` (the wick branch), `DisplacementGrade` (the engulfing branch, or the gap's middle candle with a body of at least one structure ATR), `HTFAligned`, `Touches`, `FibTouch` (`fibonacci_enabled`) and `StructuralAgreement` only when the rejecting bar closed through the most recent M5 swing in the trade direction that was already confirmed before it. **The floor reads only the zone score** (v1 stars come from the zone score, normalised by 24.5 and cut at 8/20.5 and 12/20.5, plus 2.5 for a fibonacci touch): the factors above are computed and published, but they do not decide stars for this strategy ([candle confirmation](candle-confirmation.md#known-limits-of-false)).

Evidence codes: `m5_fvg_zone_confirmed`, `m5_fvg_rejection_confirmed`, `htf_zone_<tf>`, `invalidation_beyond_reaction_extreme`, the stop budget code; v9 adds `m5_fvg_prior_sweep_<swing|pdl|pdh|session>` and `m5_fvg_break_bos` / `m5_fvg_break_choch` (a candle of the gap's three-candle impulse closed beyond the most recent confirmed swing of the other side; kind judged by the structure as of that bar). Neither is a confluence factor. Quality (informational, never a gate): the zone-family dimensions as before plus the measures `room_r`, `leg_retracement` and `formation_steepness_atr_per_bar` (|third close - first open| / 3 / the structure frame's ATR), and from v9 `prior_sweep` (0/1; always 1 with the gate on), `sweep_depth_atr`, `sweep_reclaimed` (0/1, only with a sweep) and `break_kind` (1 BOS, -1 CHoCH, 0 none). Nothing reads them to rank or refuse.

## Refusals

`strategy_refused{symbol, strategy="fvg", structure_timeframe, reason}` (a Go counter; `reason` is `gap_small`, `displacement_weak`, `displacement_direction`, `gap_closed_through`, `no_rejection`, `stale_confirmation`, `no_target_room`, `entry_at_leg_extreme` or, from v9, `no_prior_sweep`). A structure is counted once per evaluation; the counter never blocks one. It replaces `fvg_definition_refused`. `strategy_feature{symbol, strategy, structure_timeframe, feature, value}` counts, per created opportunity, `prior_sweep` (0/1) and `break_kind` (bos/choch/none): the cheap live tally of the published population before outcome labels exist.

## Configuration

Every key of `analysis.strategies.fvg` has a consumer in the package and every key the package reads is there; the engine injects only the instrument scale (`pip_size`, `entry_max_width_price`, the stop envelope) and the shared confluence rubric. `minimum_strength` and `epsilon_atr_fraction` of v6 were dead keys on this path and are gone.

## Measured against v6

See the pull request that introduced v7: commit A moved the code and was proven identical to master by replay; commit B changed behaviour. The 29 Oct 2026 GBPJPY BUY (M15 gap 210.856-211.006, engulfing at 15:40, stop 210.803, target 211.176) is a regression test (`test/fvgv7`): v6 publishes it, v7 refuses it (`no_target_room` and `entry_at_leg_extreme`). The figures are publish counts, not profit: no capture here knows what a published setup went on to do.

## History

- v3-v5: reaction-anchored stop, instrument stop budget, M15/H1 structure.
- v6 (owner report 2026-10-28): the gap definition. Trades were labelled FVG where the chart shows no gap; measured on XAU, 68% of M15 gaps and all H1 gaps were under 0.5 ATR of their own frame. The thresholds (0.5 / 0.5 / 0.5) are the iFVG v3 contract, nothing was fitted to results. Of 1,266 replayed v5 candidates over 613 distinct gaps, 453 (36%) were refused.
- v7: the package owns its mechanism; M15/H1 structure only; close-through death; measured confirmation; room and leg-extension refusals.
- v8: a structure older than the M5 execution window stays tradable ([analysis-engine-windows](../analysis-engine-windows.md)).
- v9: the prior-sweep gate and the causal, measured structure break.
- v10: room obstacles from the structure frame only (no M5 pivots); the prior-sweep gate is evidence only. Rollback: `require_prior_sweep: true` for the sweep; revert `geometry.go` for the room.

## Contract and card (display only)

Go publishes an optional `structure: {timeframe, low, high, formed_at}` on the candidate and on `analysis.opportunity.v1` (`contracts/analysis/opportunity-v1.schema.json`, `kafka.StructurePayload`) for the zone family (`supply`, `demand`, `order_block`, `fvg`), on every timeframe including M5: the whole structure on its own timeframe (the whole gap, not the clipped entry band) and `formed_at`, the open time of the bar that completed it (the third candle of a gap; for a higher-timeframe structure that frame's bar time, carried by `techniquezone.Instance.OriginTime`). `opportunity.Candidate.Validate` rejects an invalid timeframe or an inverted range. Documented in `docs/redis-contract.md`.

Python (`app/analysis_client/models.py` `StructureZone`, optional so old events still parse) copies it to `StrategyMatch` (`structure_timeframe/low/high/formed_at`, optional). **The root card does not print it**: the "Structure:" and "Order zone:" lines were removed (23 Nov 2026, owner request); the block is carried only, and strategy identity, stats keys, policy and results do not read it.


## Release

Deploy the Python bot first (or together with Go): its envelope models forbid unknown fields and already parse the optional `structure` block. The repo's `config/` is the production configuration; no ansible change is needed. Opportunity ids change once at deploy (the strategy version is part of the id).
