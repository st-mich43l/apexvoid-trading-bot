# CRT Strategy (v4; the v3 specification below still holds for everything v4 does not change)

> **PR-MATH1 (17 Dec 2026, crt v5):** every threshold on this page that was a fixed pip number (`*_pips`, `entry_max_width_price`, `typical_spread_pips`) is now `max(<name>_atr x ATR, <name>_spread_multiple x spread)`, the ATR multiple measured on market noise. The keys and values are in [thresholds](../research/math1/thresholds.md), the study in [report](../research/math1/report.md), and what the change did to the candidates in [replay](../research/math1/replay.md). Where a formula below still names a `*_pips` key, read the `*_atr` / `*_spread_multiple` pair that replaced it.



`crt` is Candle Range Theory as an independent Go strategy. A **fully closed H1
candle** defines a range. A later **M5 candle sweeps** one edge of it, an **M5
close reclaims** the edge, and a subsequent **M5 market-structure shift**
confirms the reversal. The stop sits beyond the actual manipulation extreme and
the technical objective is the opposite H1 edge. It is enabled in the live Go
opportunity stream; Algo Bot applies execution policy before any TradePlan is
published.

CRT v3 replaces the frozen-Python-parity v2. This page is the contract: the
causal formation sequence, the mathematics, what is valid and invalid, what
changed and why, and the evidence. The numeric thresholds are **tunable
parameters with explicit defaults in `config/analysis.yml`**, checked against the
committed captures; they are not claimed to be universal constants or to be
profitable.

## v4 (PR-CRT4, owner 26 Nov 2026): a reachable entry zone, the CRT objective, candle 2's close, M15 + H1 anchors

**Why.** 22 Oct - 25 Nov: 23 CRT setups published, all FX, 0 plans, 0 on XAU. Traced in code:

1. **XAU could never publish.** `reclaim_retest` built the band as the swept edge +/- `entry_tolerance_atr` (0.1 M5 ATR): 0.2 M5 ATR wide, 4-8 XAU pips, always under the
   30-pip XAU minimum entry zone (`engine/entry_zone_width.go`).
2. **The entry rested at the far end of the displacement** (the exact swept edge, after an M5 structure shift with real displacement).
3. **The target was the nearest M5 swing inside the range**, not the CRT objective, and room / RR were judged against it.
4. **Candle 2's close was never checked.**
5. **H1 anchors only** (owner rule 23 Nov: setups on M5, M15 and H1; M1 is execution only).

**What v4 changes** (`Version = "v4"`; `entry_model: reclaim_leg` carries the v4 contract):

| | v3 | v4 (`reclaim_leg`) |
|---|---|---|
| anchor (candle 1) | closed H1 candle | closed M15 or H1 candle (`structure_timeframes: [M15, H1]`); candle 2 is the next candle of the same frame (`sweep_window_periods: 1`); `minimum_range_atr` in that frame's ATR |
| entry zone | swept edge +/- 0.1 M5 ATR | the reclaim leg: swept edge (distal) to the structure-shift close (proximal); fitted with the instrument stop budget (`strategyutil.StopBudget.Fit`: a stop wider than the cap cuts the band toward the stop, the stop never moves, a cut band under `deep_entry_minimum_width_pips` is refused), then cut to `entry_max_width_price` from its proximal edge; under the instrument's minimum entry zone it is refused by CRT itself (`entry_zone_below_minimum_width`), never stretched |
| objective | nearest unswept M5 swing inside the range, else the opposite edge | always the opposite edge of the anchor range; room and RR judged on the effective risk (the structural risk from the proximal edge, or `execution_stop_min_pips` when larger: the FVG/OB v12 rule); the 50% (`crt_range_midpoint`) and the nearest unswept swing (`crt_nearest_obstacle`) are published as evidence and quality only |
| candle 2 | not checked | closed beyond the swept edge before publication: refused (`candle2_closed_outside`); after publication the anchor range is the published `Structure` on the anchor frame with `structure_close_buffer_atr: 0.0`, so the engine's structure-close rule withdraws the opportunity on a close of that frame beyond the swept edge (`STRUCTURE_CLOSED_THROUGH`) |
| expiry | 4 h | at most `expiry_hours` (4 h) after the confirmation and never later than `expiry_after_candle2_periods` periods of the anchor frame after candle 2 closes (M15: 45 min, H1: 3 h); a window already past at publication is refused (`expired_before_publication`) |
| one thesis | per anchor | across frames, the same direction confirmed by the same M5 structure shift is one thesis: the higher timeframe is kept (`strategyutil.PreferHigherTimeframe`), the other is counted `duplicate_thesis` |

Unchanged: the causal reading, the sweep threshold and the reclaim window, the double-raid rule, the structure-shift definition and thresholds, the stop (manipulation
extreme less `invalidation_buffer_atr` x M5 ATR), `confirmation_max_age_bars`, the confluence floor. Evidence added under `reclaim_leg`: `crt_anchor_tf_m15|h1`,
`crt_entry_reclaim_leg`, `crt_candle2_closed_inside`, `crt_range_midpoint`, `crt_nearest_obstacle`, the stop-budget code. An M15 anchor publishes `m15_impulse_range`
(an H1 anchor keeps `h1_impulse_range` and its v3 structural id). Not enforced: a close beyond the opposite edge after publication (the target was reached) is not a
withdrawal; there is no engine mechanism for it and the brief adds none.

**Rollback.** `entry_model: reclaim_retest` + `structure_timeframes: [H1]` is v3: replayed byte-identical to master on all ten bar sets below (ids and fingerprint aside).

**Replay (informational).** CRT alone, v3 (master) vs v4, the four KL14 XAU sets and production dumps of 25 Nov (M5 from 17 Nov) for every FX pair:

| symbol | set | v3 setups | v4 setups |
|---|---|---|---|
| XAU | 14-21 Sep | 0 | 5 (3 H1, 2 M15) |
| XAU | 13 Nov | 0 | 0 |
| XAU | 17 Nov | 0 | 2 |
| XAU | 16-25 Nov dump | 0 | 2 |
| EURUSD | 17-25 Nov dump | 9 | 0 |
| EURUSD | 19 Nov capture | 3 | 0 |
| GBPUSD | 17-25 Nov dump | 8 | 1 |
| USDJPY | 17-25 Nov dump | 13 | 0 |
| GBPJPY | 17-25 Nov dump | 4 | 3 |

- **XAU publishes** for the first time: 9 setups, zones 31.7-50.0 pips, every stop 70.0 pips (the leg is fitted to the cap). Labelled (n small): 5 of 9 filled within
  expiry; live geometry -0.63 R per filled setup (5), labeller default -0.39 R (5).
- **FX almost stops.** With H1 anchors only, v4 turns v3's FX setups (9 / 13 / 8 / 4) mostly into `reward_risk_below_minimum` (8 / 10 / 7 / 3) and a few
  `candle2_closed_outside`: the leg's proximal edge is the structure-shift close, near the middle of a small FX range, and the RR is judged on the FX stop floor
  (12-22 pips) instead of the 4-9 pip structural stop. The 4 FX v4 setups: 4 filled, labeller default +0.47 R (4).
- **The FX premise of the brief does not hold in production.** Of the 26 FX CRT opportunities published since 17 Nov (the dump window), the v3 entry band was traded
  into before expiry or invalidation in **19**, often within 15-30 minutes. All 26 were `match_written` by the Algo Bot adapter, but none became a plan. Per the Algo Bot logs: **2** reached the entry trigger and were refused at plan build by owner rules (`opposing_entry_contained`, an M15 demand zone under a SELL; `fx_opposite_position_not_allowed`); **10** were only ever `suppressed` by the per-symbol opportunity arbitration (another setup won the symbol); **10** were arbitration winners at times but left no execution-check line; **6** have no arbitration record. The FX blocker is downstream, in the Algo Bot (arbitration and admission), which v4 (Analysis Engine only) does not touch.

## Conventions and what is, and is not, established

The *sequence* (range candle, then sweep of one edge, reclaim, lower-timeframe
structure shift, entry, stop beyond the manipulation, objective at the other
edge) is the published CRT convention
([CRT overview](https://www.crttrading.com/),
[confirmation and invalidation](https://pearloftrades.com/learn/trading-strategies/candle-range-theory/)).
That a sweep that fails to hold is a false breakout is common price-action
practice ([IG](https://www.ig.com/en/trading-strategies/what-is-a-false-breakout-and-how-can-you-avoid-it--230130)),
and that support and resistance levels carry information at all has empirical
support ([NY Fed](https://www.newyorkfed.org/research/epr/00v06n2/0007osle.html)).
None of these sources establishes any numerical threshold below, and none of
them shows that trading it earns. The thresholds are parameters that must be
calibrated and re-validated on data; the replay evidence below is a
*hypothetical, causal* account of what the rule publishes, not a performance
claim.

## Timestamps and units

Every timestamp is a candle **open** time in Unix seconds (the engine's
convention); a candle's close is its open plus its timeframe length (M5 300 s,
H1 3600 s). **H1 and M5 are related only by time.** A position in one slice is
never used to index the other (see "What v2 got wrong"). Prices are compared in
price units; thresholds are `max(pips x instrument pip size, multiple x ATR)`, so
an FX pip is never an XAU pip.

**ATR** is Wilder ATR(14): `TR[t] = max(H-L, |H-C[t-1]|, |L-C[t-1]|)` and
`ATR[t] = (13 * ATR[t-1] + TR[t]) / 14`, seeded with the mean of the first 14 true
ranges (the repository's `indicator.WilderATR`). It is computed over a **fixed
trailing window** of `atr_window_bars` (140) candles ending at the candle in
question, because Wilder smoothing is recursive and carries a decaying residual
of its seed: over the whole loaded history, a CRT's geometry would depend
slightly on how many candles happened to be loaded. With a fixed window the value
is a pure function of the candles in it. This is the one deliberate departure
from the engine's canonical (simple) ATR and from a whole-history Wilder; it is
tested (`TestInterpretationIsIndependentOfTheH1WarmupCount`). With fewer than 15
candles there is no ATR and no setup.

## Causal formation sequence

Evaluated once per closed M5 candle, using only candles closed by then. State
machine for one direction in its bullish orientation (a SELL is the exact
price-mirror, implemented by reflecting the candles, so the two cannot drift):

```
ANCHORED --sweep--> SWEPT --reclaim--> RECLAIMED --structure shift--> CONFIRMED --> candidate
    |                  |                    |                              |
    |                  |                    |                              +-- stale (age > confirmation_max_age_bars): silent
    |                  |                    +-- reclaim lost / target reached / window expired: rejected
    |                  +-- window expired / overshoot: rejected
    +-- range too small, sweep before anchor close, stale anchor, no sweep: no episode
```

### 1. Anchor

For a fully closed H1 candle `A` (its close time `T_A = open + 3600 <= the
evaluated M5 close`):

- `H_A`, `L_A`, `W_A = H_A - L_A > 0`, `M_A = (H_A + L_A) / 2`.
- `ATR_H1(A)` = Wilder ATR(14) of the H1 series as of `A`'s close (never a later
  candle's ATR).
- Valid iff `W_A / ATR_H1(A) >= minimum_h1_range_atr` (baseline 1.5, kept from v2).
- A candle that has not closed, or whose high/low were not known before the
  sweep, is never an anchor.

### 2. Sweep

A sweep can only begin on an M5 candle that **opens at or after `T_A`** and
**before `T_A + sweep_window_h1_periods x 3600`** (default 1: the next H1
candle, the CRT manipulation candle). A sweep before the anchor closed never
qualifies; an anchor older than the window is stale and produces nothing. A
wider window is an explicit, bounded configuration (1 to 3).

Bullish CRT: `low[s] < L_A - thr(s)`, with
`thr(s) = max(minimum_sweep_pips x pip, minimum_sweep_atr x ATR_M5(s))`.
Bearish CRT: `high[s] > H_A + thr(s)`. The **sweep candle** is the first such
candle. Recorded: the anchor, the sweep time, the threshold, the actual extreme
and its time, and the depth (price and ATR multiple).

### 3. Reclaim

A completed M5 close back inside the original range, on or after the sweep
candle, within `reclaim_max_bars` (6) candles of it:

- Bullish: `L_A + buf <= close[r] <= H_A`, `buf = max(minimum_reclaim_pips x pip,
  minimum_reclaim_atr x ATR_M5(r))`. Bearish mirrors.
- A close **above** `H_A` (bullish) is not a reclaim: price went through the
  whole range (`reclaim_overshoot`).
- No reclaim in the window: `reclaim_window_expired`. A new excursion may only
  start after a close back at the edge.
- The reclaim depth (price and ATR multiple) is measured and reported.

The old whole-range reaction call (`reaction.Evaluate` against the entire H1
candle) is **not** used: it could be satisfied by any rejection touching the
range, including one that predates the sweep.

### 4. Structure shift (the confirmation)

`confirmation_mode: mss`. The shift must be a candle **strictly after** the reclaim
candle (so sweep/reclaim and structure shift are never one candle), within
`mss_max_bars` = 12 candle periods of it (measured in time, so a gap in the feed
expires the window instead of stretching it):

- **Reference swing**: the most recent M5 swing high (strict fractal over
  `structure_pivot_bars` = 2 candles each side) that lies *before the
  manipulation extreme*, within `structure_lookback_bars` (24), inside the
  anchor range (`L_A < swing < H_A`; a more recent swing outside the range is skipped,
  it does not hide an older in-range one), and **confirmable before the deciding candle** (its right-hand
  candles all closed before it). A swing is never chosen with future candles.
- The **shift candle** `j` closes above it: `close[j] > swing + confirmation_buffer`,
  is bullish, and shows real displacement:
  `body_ratio = |C-O| / max(H-L, eps) >= 0.5`,
  `displacement = (C-O) / ATR_M5(j) >= 0.5`,
  `close_strength = (C-L) / (H-L) >= 0.6`.
- A reclaim alone does **not** confirm. `sweep_reclaim` (reclaim confirms) is the
  historical baseline, selectable only so offline replays can compare; production
  selects `mss` explicitly and there is no silent substitution.
- If a close below `L_A` happens between reclaim and shift, the reclaim was lost
  (`reclaim_lost`): this is also what an opposite-direction structure shift looks
  like.

### 5. Double raid

If both H1 extremes were raided, the direction is **ambiguous until a coherent,
time-ordered confirmation exists**, never chosen arbitrarily:

- the opposite extreme raided *between the sweep and the confirmation*:
  `both_extremes_raided_ambiguous`;
- raided *earlier* and **closed back inside before this sweep began**: this later
  raid is the coherent one and the setup carries `m5_crt_double_raid_resolved`;
- raided earlier and never closed back inside: ambiguous.

If both directions confirm on the same anchor, the later confirmation wins; equal
confirmation times keep neither.

## Entry, stop and target

`entry_model: reclaim_retest` (the default; `mss_retest` is selectable and tested):

- **reclaim_retest**: a band centred on the reclaimed H1 edge,
  `[L_A - tol, L_A + tol]`, `tol = max(pip, entry_tolerance_atr x ATR_M5)`: price
  retesting the edge it just reclaimed (the swept edge was also v2's entry
  reference). The honest risk is then bounded by the sweep depth plus the stop
  buffer plus the band.
- **mss_retest**: `[max(S - depth, L_A), S + tol]` around the broken swing `S`,
  `depth = max(pip, entry_depth_atr x ATR)`: price retesting the broken swing from
  above. Width is capped at the instrument's `entry_max_width_price`.
- The structure shift is the *confirmation*, not the entry location. The default is
  `reclaim_retest` because of the committed captures: the broken swing sits 2+ M5
  ATR above the edge, so `mss_retest` risk was 134-210 pips on every confirmed XAU
  episode against the 70 pip execution cap, while `reclaim_retest` is the only model
  that leaves any XAU episode inside it (see "Replay evidence").
- A post-shift displacement zone (FVG / order block) is deliberately not used: it
  would make CRT depend on another strategy's structure.

**Stop** (bullish): `E - max(pip, invalidation_buffer_atr x ATR_M5)` where `E` is
the lowest low since the anchor closed through the confirmation, the *actual*
manipulation extreme. The stop is **never** placed inside the sweep wick and is
**never tightened** to fit a limit: if the honest structural risk exceeds the
instrument's execution stop cap, the setup is rejected
(`risk_exceeds_execution_envelope`). The Algo Bot independently treats Go's
invalidation as a floor (it widens to the envelope minimum, and rejects above the
cap), so this is the same rule applied earlier, with an explicit reason.

**Target**: `H_A` (BUY) / `L_A` (SELL), the opposite anchor edge. It is not
extended to a nominal 2R beyond the range the thesis does not support.

Measured on the proximal edge (the same basis Algo Bot uses): `risk = proximal -
stop`, `reward = target - proximal`, `technical_RR = reward / risk`. Gates, in
order: target beyond entry and `reward >= minimum_target_room_atr x ATR`
(`insufficient_target_room`); `risk <= execution_stop_max_pips` when the instrument
declares one; `technical_RR >= minimum_reward_risk` (`reward_risk_below_minimum`).
`0.55` and `1.15` mirror the CRT execution profile in
`algo-bot/app/autotrade/strategy_catalog.py`, so the detector does not publish what
policy would refuse.

Also rejected: the objective already touched on the way (`target_already_reached`),
price already through the entry (`price_through_entry`), the thesis invalidated
after the confirmation (`invalidated_after_confirmation`: a close back below the swept
edge, **or any trade, a wick included, through the manipulation extreme**, where the stop
sits), and a degenerate band.

## Freshness, identity and expiry

A confirmation older than `confirmation_max_age_bars` (2 M5 periods, **measured from
candle open times, not slice positions**, so a feed gap ages it) is stale and silent: the Algo Bot refuses a reaction older than
`structural_reaction_lookback_bars - 1`, so publishing it would only be rejected
downstream. A fresh episode re-evaluated on each of its fresh bars is the *same*
candidate (same ID), so it never repeats a trade.

- `StructuralID` / `Reaction.ZoneID`: `technique:crt:<buy|sell>:<anchor open>`,
  unchanged from v2 so the thesis identity and the Algo Bot's one-plan-per-thesis
  rule continue to apply to the same range.
- Setup key (hashed into the candidate ID):
  `crt:<side>:<anchor>:<sweep time>:<confirmation time>`: stable for one technical
  event, distinct for a genuinely new sweep or confirmation.
- `FormedAt` = the sweep candle; `CreatedAt` = the confirming candle.
- `expiry_hours` is 4 (v2: 8): a resting order for a one-hour-range thesis
  outliving four hours is no longer that thesis. Uncalibrated; see risks.

## Downstream contract (Algo Bot)

Preserved, so corrected signals still pass normal policy: scope `go_h1_m5_crt`
needs a confirmed `Reaction` (pattern `sweep_reclaim`, touch = the sweep candle,
confirmation = the shift candle) and evidence starting `h1_impulse_range` or
`m5_range_sweep_reclaim` (both are emitted, plus `m5_crt_structure_shift`).
Confluence uses the shared rubric (floor 2) with **measured** factors: HTF
alignment from the engine, `WickRejection` only if a rejection wick was observed
on the sweep/reclaim candles, `StructuralAgreement` because the shift happened,
`DisplacementGrade` only if the shift displaced at least `displacement_grade_atr`
ATR. `Quality.Overall` is the mean of the measured `score_*` dimensions (`crt.quality.v2`: seven under the production `reclaim_retest` entry, eight with `mss_retest`; [quality](../analysis-engine.md#acceptance-and-quality));
the stars stay a diagnostic. The measured facts (range, sweep depth, reclaim depth, shift
displacement/body/close strength, technical RR and risk pips) are published as
`Quality.Components`, which no arbitration reads.

## Q2: the nearest structure, and no double-counted shift

* **Reference range.** `CRT_High/CRT_Low` are the closed H1 candle's high/low, `CRT_Range = High - Low`, `CRT_Mid = (High + Low) / 2` (`Anchor.Mid`); the range must be at least `minimum_h1_range_atr` of the H1 ATR and only candles
  closed by the evaluated M5 close are read. `entry_range_position` (0 at the swept edge, 1 at the opposite one; a SELL is measured from `CRT_High`) is published as a component.
* **The target is the nearest standing structure, not automatically the opposite edge.** `detector.target`: the nearest confirmed swing high (swing low for a SELL), inside the range and beyond the entry, that no later candle has traded
  through; with none, the opposite edge. The room and reward:risk gates apply to that target. The label is `nearest_structure` or `opposite_h1_range`.
* **One fact, one credit.** The structure shift's displacement is a quality of the same candle that made the shift (and `minimum_mss_displacement_atr` already requires it), so it earns no `displacement_grade`; the
  factors are higher-timeframe alignment, the sweep's wick rejection and the shift. A CRT now needs the higher-timeframe bias behind it to reach two stars. `displacement_grade_atr` and the constant `reaction` component were removed.
* Replay: 3 -> 1 setups (the two without higher-timeframe agreement). Too few to say anything about expectancy.

## Quality model v2 (Q-CRT1)

`crt.quality.v2` (published as `quality_model_version` 2) keeps the unweighted mean in [0, 1] (`Overall` is informational: `quality_ranking: false`, no gate, no star reads it). The technical contract (v3: anchor, sweep, reclaim, structure shift, entry, stop, target, envelope, refusals) and the strategy version are unchanged; quality is judged after validity, so no score can publish or rescue a setup. `range_validity`, `sweep_depth`, `reclaim`, `structure_shift` and `entry_location` (for every setup the production entry produces) are bit-identical to v1.

| Dimension | v2 | v1 defect (real replay: 5 symbols, 8 days of M5, 76 setups under widened gates of which 4 satisfy the production gates) |
|---|---|---|
| `room` | `Ramp(reward / effective risk; 1, 3)`, effective risk = `max(structural stop, instrument floor)` (the floor the engine injects as `execution_stop_min_pips`, the same one the published `stop_envelope` carries) | Execution widens a stop tighter than the floor, and CRT's structural stop is 4-12 pips against floors of 12-22 (XAU 50): the floor binds in 64 of 76 setups, 59 scores change (mean -0.34) and 11 setups execute below 1R. The real GBPUSD SELL of 5 Nov (4.9 pip stop, floor 15) was 5.11R and scored room 1.00; executed it is 1.68R (0.34). |
| `structure` | unchanged mapping (`quality.StructureScore`), but a change of character counts only when it broke from the sweep candle up to, not including, the candle that confirmed the setup | v1 credited any CHoCH of the last `reaction_lookback_bars` bars: 50 of 76 setups had one, and in 41 of those 50 it was on the structure-shift candle itself (5 on the reclaim candle, 4 between): the shift `structure_shift` already credits, counted again. Mandatory shift plus an engine CHoCH on it made counter-trend `structure` nearly constant (0.7-0.9). v2 credits an in-sequence CHoCH in 14 of 76. 46 scores change (mean -0.28). |
| `range_position` | scored only with the `mss_retest` entry; published as `entry_range_position` otherwise | With `reclaim_retest` (production) the entry band is centred on the swept edge, so the position is 0.01-0.07 for every setup and `Fall(p; 0.25, 0.7)` is exactly 1.00 for 76 of 76: a consequence of the entry rule, not a strength, adding a constant 0.125 to every Overall. The published `entry_range_position` was also wrong for a SELL (1.01-1.07, measured from the low); it is now 0.01-0.07. |
| `entry_location` | `Fall(max(0, how far the close ran from the proximal edge in the trade's favour) / ATR; 0.25, 1.5)`; price back inside the band scores in full | `abs()` penalised price back inside the band. Latent under the production entry (the band is +-0.1 ATR and the structure shift always leaves price above it: 76 of 76 first-seen setups are 0.75-4.1 ATR above the edge (median 1.9), none inside, so no score changes); it bites with `mss_retest`, whose band is 0.5 ATR deep. |

New measurements: `room_r_effective`, `entry_chase_atr`, `choch_in_sequence`. The structural `technical_rr` is still published. The detector's `minimum_reward_risk` still tests the structural stop: making it test the executed stop would change the trading contract, not its score, and is not made here (9 of the 76 setups pass the 1.15R structural test and execute below 1R; none of the 4 production-gate ones does: 1.68-2.29R).

Not changed, on the evidence: `range_validity` is 1.00 over the whole production range (1.5-3.5 ATR) and falls only for an extended range (min 0.68, 55 percent at 1.00); its ATR includes the anchor candle, which compresses a very wide range (a 10x candle reads 6.1) but defines the validity gate too. `sweep_depth` uses the correct H1 edge, the deepest low through the confirmation and the M5 ATR of the sweep candle; the extreme is after the reclaim in 1 of 76 setups and before the sweep candle in 7 (an earlier voided excursion, which the stop must clear). `reclaim` and `sweep_depth` are not duplicates (depth correlation 0.36); the reclaim timing term, `Fall(bars; 0, 12)`, only spans 1.0 to 0.5 inside the production window of 6 bars, a scale choice and not a defect, and the reclaim candle's own close strength is not scored (not shown to matter). `entry_location` is 0 for 68 percent of setups because the shift carries price away from the retest band: it measures distance to the entry and cannot rank those. The shared `techniquezone.MarketStructure` reads `up` before `down` when the last four swings carry both label sets (8 of 76 setups, in both the original and the mirrored series), so `structure` is not exactly mirror-symmetric; it is the shared frame every strategy reads and is not changed here.

Replay checks (historical, not live performance): mirrored prices give the same score for 68 of 76 setups, the other 8 differing only through that shared frame read (every CRT-owned dimension is identical); 15 truncated-history replays reproduce 126 of 126 scores bit for bit. Whether a higher `Overall` predicts outcomes is untested (4 production-gate setups in 8 days; no CRT plan snapshot to join).

Replay fidelity: the detector reproduces the production GBPUSD SELL of 5 Nov (entry, stop and target equal to the fifth decimal), but at production settings the replay publishes no CRT at all: both GBPUSD setups stop at the confluence floor (1 star, floor 2: `wick_rejection` is false on the Redis bars of 5 Nov and the stored production envelope says true). The stored bars therefore differ from the ones the engine decided on, or the live factor differs; the cause is not established here. The score is independent of the floor, so the validation scores every setup that satisfies the detector (`Strategy.Analyze` with `confluence_floor` 1) and does not claim the replay's publish count.

## Valid and invalid setups

| Case | Result |
|---|---|
| H1 range >= 1.5 ATR, sweep inside the window, close back inside, M5 shift above a prior swing with displacement, honest stop in the envelope, room and R:R satisfied | published |
| Range below 1.5 ATR but swept | `h1_range_below_minimum` |
| Sweep before the anchor closed; anchor older than the sweep window | no episode |
| Penetration below the sweep threshold | no episode |
| No close back inside within 6 candles | `reclaim_window_expired` |
| Close through the whole range | `reclaim_overshoot` |
| Reclaim, then a close back beyond the edge (opposite shift) | `reclaim_lost` |
| Reclaim, no shift within 12 candles | `mss_window_expired` |
| Close above the swing without displacement | `mss_quality_insufficient` |
| No prior confirmable swing in the lookback | `no_structure_reference` |
| Both extremes raided with no coherent confirmation | `both_extremes_raided_ambiguous` |
| Honest risk above the execution stop cap | `risk_exceeds_execution_envelope` |
| No room / below the minimum R:R | `insufficient_target_room` / `reward_risk_below_minimum` |
| Confluence below the floor | `confluence_below_floor` |
| Confirmation older than 2 candles | silent (stale) |
| Malformed or unordered candles; fewer than 15 H1/M5 candles | `invalid_candles` / `insufficient_*_history` |

## Worked examples (actual candles)

### XAU BUY, fixture scale (`internal/strategy/crt/fixtures_test.go`)

Anchor H1 `[4100, 4118]` (range 18, Wilder ATR(14) 10.571, 1.70 ATR). M5 candles
after the anchor closes (k0 opens at the close; ATR_M5 about 2.3):

| k | O | H | L | C | role |
|---|---|---|---|---|---|
| 0-4 | 4109.70 -> 4104.20 | | | | lower-high decline |
| 5 | 4104.20 | 4105.60 | 4103.90 | 4105.20 | swing high 4105.60 (pivot, confirmed after k7) |
| 8 | 4101.20 | 4101.50 | 4100.00 | 4100.50 | tests 4100, below the threshold (0.216): not a sweep |
| 9 | 4100.50 | 4101.30 | **4098.60** | 4101.00 | sweep (depth 1.40, 0.65 ATR) and reclaim on the same candle |
| 11 | 4103.00 | 4106.70 | 4102.80 | **4106.40** | closes above 4105.60: structure shift (body 0.87, displacement 1.47 ATR, close strength 0.92) |

`mss_retest`: entry `[4104.44, 4105.83]`, stop `4098.02` (extreme 4098.60 - 0.25 ATR),
target `4118`: risk 78.1 pips, reward 121.7 pips, technical RR 1.56. With the
production XAU cap of 70 pips this same setup is **refused**
(`risk_exceeds_execution_envelope`); the stop is not moved to fit. The SELL twin
(every price reflected about 4110) produces the mirrored setup exactly
(`TestBearishCRTIsTheExactMirrorOfTheBullishOne`).

### XAU SELL, real capture (`replay-xau-production-capture-20260921.json`)

H1 anchor 21 Sep 11:00 UTC: O 4342.67, H 4371.08, L 4341.96, C 4369.18 (range 29.12,
ATR_H1 15.59: 1.87 ATR). It closes at 12:00.

| M5 (UTC) | O | H | L | C | role |
|---|---|---|---|---|---|
| 12:00 | 4368.99 | 4370.46 | **4363.13** | 4370.44 | swing low 4363.13 (pivot, confirmed after 12:10) |
| 12:05 | 4370.44 | **4374.82** | 4367.27 | 4367.35 | sweep: high above 4371.08 by 3.74 (0.81 ATR, threshold 0.46); closes inside: reclaim on the same candle |
| 12:20 | 4367.18 | 4367.55 | 4355.08 | **4355.08** | closes below 4363.13: structure shift (body 0.97, displacement 2.40 ATR, close at the low) |

`reclaim_retest` (the default): entry `[4370.58, 4371.58]` (the reclaimed edge 4371.08
plus or minus 0.1 ATR_M5 of 5.04), stop `4376.08` (4374.82 + 0.25 ATR), target `4341.96`
(the anchor low): risk 55.0 pips, reward 286.2 pips, technical RR 5.20, inside the 70 pip
cap, HTF aligned (3 stars). Under the causal fill rules of the replay harness the resting
order is never filled (price kept falling to the objective without retesting 4371): a
hypothetical *unfilled* order, reported as such.

## What v2 got wrong

All of this is in code that shipped, found by reading it and reproduced:

1. **H1 position used as an M5 index.** `techniquezone.DiscoverCRT` stores the H1
   candle's slice position as the instance `OriginIndex`; `CollectCRT` hands it to
   `validateInstance`, which scans the *M5* bars from `OriginIndex+1`
   (`notInvalidated`). With 400 H1 candles and 150 M5 candles the origin lies past
   the end and the invalidation scan is skipped; with 20 H1 candles the same M5
   episode is scanned from M5 position 20. Reproduced:
   `test/techniquezone/crt_index_defect_test.go` (identical M5 episode: 0 instances
   with 20 H1 candles, 1 with 400).
2. **A sweep was any tick.** `low < range low`, no threshold, over the last
   `reclaim+5` M5 candles with the *last* piercing candle winning; no check that the
   sweep happened after the anchor closed, and anchors up to three H1 candles old were
   eligible.
3. **The reclaim was any close** back at the edge within 6 candles of that last
   piercing candle, with no measured depth, and the "reaction" was a whole-range
   `reaction.Evaluate` that any touch of the H1 range could satisfy, including one that
   predates the sweep.
4. **No lower-timeframe confirmation** at all.
5. **The stop was inside the sweep wick.** Invalidation was `range edge - 0.25 ATR`; a
   sweep deeper than 0.25 ATR (the normal case) leaves the stop between the edge and
   the manipulation extreme. The old page claimed "invalidation is beyond the sweep plus
   ATR buffer"; the code did not do that. Replay: **105 of 127** setups.
6. **Unconditional evidence.** Wick rejection and structural agreement were scored true
   for every CRT regardless of what happened.
7. **A double raid was never considered**: both sides could publish for one anchor.

## Intentional differences from the frozen Python behavior

The oracle golden is untouched and still proves the frozen port bar for bar
(`test/techniqueparity`, `TechniqueExcludingConfluenceCoverage`). v3 departs from it,
deliberately, in: time-based (never positional) H1/M5 relation; sweep and reclaim
thresholds and a bounded sweep window anchored on the anchor's close; a required M5
structure shift; the stop beyond the manipulation extreme; double-raid handling;
measured confluence factors (fib touch is not scored); `expiry_hours` 8 -> 4; a
pre-check of the instrument's execution stop cap; stale confirmations suppressed;
candidate identity includes the sweep and confirmation times (the thesis identity,
`technique:crt:<side>:<anchor>`, is unchanged).

## Replay evidence

Method (`test/crtreplay`): every committed capture is replayed bar by bar through the
production engine; at each M5 close the frozen v2 logic (kept only in the test) and v3 are
run on the *same* context. Outcomes are **hypothetical** under causal fill rules: the
order is placed when the observing candle closes and fills only on a later candle at the
proximal edge (the fill candle can only stop it out); the stop is checked before the
target, and a candle touching both is flagged ambiguous and resolved as a stop; an
unfilled order is cancelled at expiry; a filled position is marked to the close after 8
hours. They are never realised performance. Roles were fixed before results were read:
the 14-21 Sep XAU capture was the only capture used to sanity-check threshold
magnitudes ("development"); every other capture is held out. No default was tuned on a
held-out capture, and the one default chosen from evidence (`reclaim_retest`) was chosen
on geometry (risk against the instrument cap), not on outcomes.

| Capture | v2 setups | v2 stop inside sweep wick | v3 technical setups (before the confluence floor) | v3 published |
|---|---|---|---|---|
| XAU 14-21 Sep (profit week) | 15 | 13 | 1 | 1 |
| XAU 28 Sep-6 Oct (incident window) | 15 | 15 | 0 | 0 |
| EURUSD 6 Oct | 19 | 19 | 2 | 0 |
| GBPUSD 5 Oct | 2 | 1 | 5 | 0 |
| GBPJPY 6 Oct | 30 | 25 | 1 | 0 |
| USDJPY 5 Oct | 46 | 32 | 0 | 0 |
| **Total** | **127** | **105 (83%)** | **9** | **1** |

Why the 126 other v2 setups were not published by v3 (measured, per v2 setup): 50 relied
on a sweep v3 does not recognise (34 happened more than one H1 candle after the anchor
closed, 16 pierced the edge by less than the sweep threshold); 33 swept a range under 1.5
ATR (measured at the anchor, not at evaluation time); 28 lost the reclaim (a close back
beyond the edge before any structure shift); 12 never reclaimed within 6 candles; 2
reclaimed but never shifted structure; 1 was confirmed but its honest stop exceeded the
XAU cap. Of the 9 v3 technical setups, 8 were refused by the confluence floor: the shared rubric
(version v1) needs two of {HTF alignment, a rejection wick, a 1 ATR displacement} on top of the
structure shift to reach 2 stars, and these had fewer. That is the same floor the Algo Bot
applies (`min_confluence=2`).

Funnel over the six captures (distinct episodes, from the first bar;
`CRT_FUNNEL=1 go test ./test/crtreplay -run Funnel -v`). Sweep and reclaim of a 1.5 ATR
range inside the window, with no structure shift (the historical baseline mode): 59 fresh
episodes. Requiring the structure shift keeps 11 (XAU 3, EURUSD 2, GBPUSD 5, GBPJPY 1). The
production configuration's refusals over the six captures, in distinct episodes, are: reclaim
lost before any shift 34, shift window expired 6, no usable in-range swing 2, swing broken
without displacement 1 (the reclaim-lost count also includes episodes the baseline mode
does not count, so these do not partition the 59). Against the execution stop cap the three confirmed
XAU episodes carry an honest risk of 130, 81 and 55 pips with `reclaim_retest` (190, 210 and
135 pips with `mss_retest`), so only the 21 Sep SELL fits the 70 pip cap; with the default
one-hour window no FX episode exceeds its cap. With a three-hour sweep window the published-technical count rises to 18
(XAU 3, EURUSD 5, GBPUSD 5, GBPJPY 3, USDJPY 2), and refusals for risk to 10.

**What this does and does not show.** v3 produces far fewer setups than v2 by
construction. Simulated outcomes cannot be compared: v3 published a single order and it was
never filled. For v2 the simulation is positive on both XAU captures (mean R 1.59 over 15
and 2.23 over 15, two strongly trending windows; across the 30, 7 reached the target, 3
were marked to the close and 20 were stopped) and negative on EURUSD, GBPUSD and GBPJPY (mean
R -0.61, -0.87, -0.31), and positive on USDJPY (1.06 over 46). These are proxies on 2 to 46 setups per capture, with stops inside
the wick; they neither support nor refute any claim about profitability, and **no
profitability or performance claim is made for v3**. The claims that are made are
technical: the stop is beyond the extreme, the decision uses no future candle, the H1
warm-up depth cannot change an interpretation, and the events are real sweep, reclaim and
structure shifts.

## Tests executed

See the pull request for the exact commands and outcomes. The CRT-specific tests are
`internal/strategy/crt` (positive BUY and SELL, entry models, baseline mode, every
negative case listed above, the H1 warm-up regression, prefix invariance with adversarial
future candles, malformed candles, configuration, candidate contract), `test/crtreplay`
(`TestCRTHasNoFutureDependenceOnRealCaptures`,
`TestCRTSetupsOnRealCapturesSatisfyEveryTechnicalInvariant`,
`TestCRTV3DetectGoldenOnRealCaptures`, and the replay certification
`CRT_REPORT_DIR=/tmp/crt go test ./test/crtreplay -run Certification -v`, which also
requires the engine's decision to equal the offline decision on every evaluation: 0
mismatches over 9,000 evaluations), and the reproduction of the v2 defect
(`test/techniquezone/crt_index_defect_test.go`).

## Independent certification

A reviewer who did not write the detector audited the committed code against this page
in a separate worktree, wrote adversarial tests, and ran them. Their findings and what was
done (every fix has a regression test in `internal/strategy/crt/audit_test.go`):

| # | Finding | Severity | Resolution |
|---|---|---|---|
| 1 | A wick through the stop on a candle **after** the confirmation was never seen, so a setup whose stop had already traded could publish (4 of 1,199 fuzzed setups) | High | Fixed: any later trade through the manipulation extreme, or a close below the swept edge, is `invalidated_after_confirmation` |
| 2 | Freshness, the reclaim window and the shift window counted slice positions, so a 55 minute feed gap left a confirmation "fresh" | Medium | Fixed: every age and window is measured from candle open times |
| 3 | One candle could be the sweep, the reclaim and the structure shift | Medium | Fixed: the shift is strictly after the reclaim candle (the page now says so) |
| 4 | A more recent swing high above the anchor range hid an older valid in-range swing | Low | Fixed: out-of-range swings are skipped |
| 5 | A duplicate timestamp anywhere in the loaded window fails the whole evaluation closed; comparisons carry no epsilon; `execution_stop_max_pips: 0` silently disabled the envelope; the stop uses the deepest low since the anchor closed, including voided earlier excursions | Low | Documented or fixed: the config now rejects a zero cap (the engine only injects a resolved cap); the fail-closed and conservative-stop behaviours are intended and stated here |

What the audit tried and could not break, with 400 randomised scenarios (200 reflected),
8,237 evaluations and 331 setups: prefix invariance and no future leak (replacing every
candle after the evaluated one, and every not-yet-closed H1 candle, with garbage changes
nothing), BUY/SELL mirror symmetry within 1e-9, anchor closure, the envelope rejecting
instead of clamping, double-raid handling, and stable-versus-distinct identities.

Verdict after the fixes: **certifiable as a technical contract**, with the unresolved
risks below. It is not a statement about profitability.

## Unresolved risks

- **Selectivity.** v3 published one setup over six captures where v2 published 127. If
  CRT activity is wanted, relaxing a rule (structure shift, sweep window, the envelope
  for CRT) is a separate, evidence-backed decision; none was tuned here.
- **XAU envelope.** XAU M5 ATR in the captures is about $5, sweeps are $4-10 deep, and an
  honest stop beyond them is mostly past the 70 pip cap. v2 appeared tradable on XAU
  because its stop sat inside the wick. Whether CRT should have its own cap on XAU is an
  owner decision this change does not make.
- **Confluence Zone still reads the frozen CRT instance.** `techniqueInstanceSource`
  still builds CRT instances with the frozen `CollectCRT` (including defect 1) and
  Confluence Zone aggregates them. Replacing that is Confluence Zone's own change and was
  out of scope here.
- **Defaults are uncalibrated.** Every threshold is a parameter; the sample (six
  captures, a handful of setups) cannot calibrate them. `expiry_hours` 4 and the
  `reclaim_retest` band are judgements, documented as such.
- **Wilder ATR over a fixed window** differs slightly from the engine's canonical simple
  ATR; it is used only inside CRT, and documented and tested.
- The simulator's fill rules are conservative proxies, not the executor's behavior.

## RUN-1: CRT publishes again (19 Nov 2026)

CRT published 261 setups in the week of 28 Sep (the frozen-Python-parity v2) and one since 5 Nov: v3's contract refused almost every H1 anchor. The engine now reports CRT's refusals (`strategy_refused{strategy="crt", reason}`; `Analyze` always knew them). On a week of production bars (XAU, EURUSD, GBPUSD) the dominant refusals were `h1_range_below_minimum` (306), `reclaim_window_expired` (23), `reclaim_lost` (15) and `confluence_below_floor`. Two config leaves changed, nothing in the detection: `minimum_h1_range_atr` 1.5 -> 1.0, and a CRT-specific `confluence_floor: 1` (a strategy that declares its own floor keeps it; every other strategy keeps the shared `detector.confluence_floor` 2, byte-identical). Replay of the five symbols: 0 -> 18 CRT candidates a week; all validate against `opportunity-v1`, adapt in Algo Bot and pass the execution policy. This is a measurement of publication, not of outcome: no profitability is claimed. Rollback: restore the two leaves.
