# Confluence Zone Strategy V5

> **PR-MATH1 (17 Dec 2026, confluence_zone v6):** every threshold on this page that was a fixed pip number (`*_pips`, `entry_max_width_price`, `typical_spread_pips`) is now `max(<name>_atr x ATR, <name>_spread_multiple x spread)`, the ATR multiple measured on market noise. The keys and values are in [thresholds](../research/math1/thresholds.md), the study in [report](../research/math1/report.md), and what the change did to the candidates in [replay](../research/math1/replay.md). Where a formula below still names a `*_pips` key, read the `*_atr` / `*_spread_multiple` pair that replaced it.



`confluence_zone` is the one approved compositional exception: it trades a price
region that at least `minimum_facts` (two) **genuinely independent**, already-canonical
structures support at the same time, after a measured directional rejection of that
region. It reads the zone chain's supply/demand, order-block, FVG and iFVG instances as
neutral facts; it never invokes another strategy and never suppresses one (a valid
FVG, iFVG, Supply, Demand or Order Block candidate is published whether or not it is
part of a confluence).

**v5 (S2, owner rules 23 Nov and 2 Dec 2026): structures on M5, M15 and H1, and a confirmed reaction only.**

- **Structure frames (`structure_timeframes: [M5, M15, H1]`).** The independent structures of every listed frame are read, each on its own closed bars, and pooled: a structure of a longer frame supports a region of a shorter one ("the structure frame and above"). The touch and the confirming candle stay on M5 (M1 only executes). A structure of a shorter frame and a same-kind, same-side, overlapping structure of a longer frame are **one source** (a shared provenance atom; nothing is dropped or resized); two kinds (a gap inside an order block) stay independent. Technique labels never count. A longer-frame structure is used only at the time its bar had closed (no look-ahead).
- **Support of the entry.** A structure of a longer frame is support of the entry, and so sets the stop, only if it covers the entry band's proximal edge (the first price the order can fill at). Without this rule a wide H1 zone whose edge grazed the far tail of the overlap dragged the stop beyond the envelope (replay: FX 141 -> 163 setups). M5 structures are always support, as in v4.
- **Zone frame.** The lowest frame among a region's supporting structures. A zone on M15 or H1 is published with `StructureTimeframe`, the overlap as its `Structure` and evidence `structure_tf_m15` / `structure_tf_h1`, and is withdrawn by a close of that frame beyond the overlap's far edge by `structure_close_buffer_atr` (0.1) ATRs of that frame. An M5 zone keeps v4's lifetime.
- **Confirmation (`require_confirmation: true`).** The touch-only branch (`detect.go`, `cfg.CandleConfirmationOptional && ci == ti`) no longer publishes. The default comes from the production trades: every closed algo_auto Confluence Zone trade classified by its creation evidence (`candle_confirmation_optional` = bare touch) gives **bare touch -1.69 R on 22 trades (XAU +1.05 R on 4, FX -2.74 R on 18)** against **confirmed +13.59 R on 77 trades (XAU +13.97 R on 27, FX -0.38 R on 50)** (30 Sep - 2 Dec 2026). Bare touches are net negative on all symbols together, so the rule's `true` branch applies; the XAU-only figure (n = 4) is positive and too small to argue against it. The key exists and is tested both ways.
- **Unchanged:** geometry (`fvg_entry_max_width_price`, `StopBudget.Fit`, deep entry), targets, reward:risk, `expiry_hours`, quality. The opposing-structure test now also sees the longer frames' confluences.
- **Counters.** Every considered setup that does not publish is counted on `strategy_refused{strategy="confluence_zone",reason,timeframe}` (timeframe = the zone frame; `no_touch_in_window` is not counted).
- **Rollback:** `require_confirmation: false` and `structure_timeframes: [M5]` replay v4 identically (candidates, entries, stops, targets, evidence). (The brief names `structure_timeframes: [M15, H1]` as the rollback; v4 read M5 only, so `[M5]` is the exact one.)

**Replay** (production bars, M5 24 Nov - 3 Dec 2026; 22 Oct - 23 Nov is not replayable): published and confirmed / bare touches, FX (4 symbols) and XAU:

| | FX confirmed | FX bare | XAU confirmed | XAU bare |
|---|---|---|---|---|
| v4 (master) | 105 | 224 | 4 | 12 |
| confirmation only | 107 | 0 | 4 | 0 |
| frames only (bare allowed) | 158 | 290 | 0 | 0 |
| v5 | 163 | 0 | 0 | 0 |

FX gains M15/H1 zones (43 of the 163) and loses bare touches. **XAU goes from 4 confirmed to 0 in the window**: the single XAU thesis (25 Nov, BUY 3544-3548) is now blocked by an opposing M15/H1 structure above it (`target_blocked_by_opposing_structure`), a SELL is refused because the M15 supply zone it overlaps (160 pips tall) sets its stop beyond the envelope. Both are the strategy's own rules applied to more structure; they are not a defect, but they are the cost on the one XAU thesis the window has. Of the 9 closed production trades in the window, v5 republishes 3 (+0.02 R: GBPUSD +0.49, EURUSD -1.00, GBPUSD +0.53) and no longer publishes 6 (-1.36 R: both XAU trades, +0.50 and -1.00).

**Deep entry (PR-E1, v4).** When the structural stop from the proximal edge of the entry band is wider than the instrument cap, the strategy no longer refuses at once: `strategyutil.StopBudget.Fit` keeps the invalidation where structure puts it and cuts the entry band to the part from which the stop is within the cap (BUY: prices <= invalidation + cap; SELL: prices >= invalidation - cap, the cut edge rounded to the tick toward the inside). The candidate's entry band is the cut band (evidence `stop_budget_deep_entry`, quality measure `deep_entry_pips` = how far the proximal edge moved); room and target are recomputed from the new proximal edge. A band whose far edge is still beyond the cap, or a cut band narrower than `deep_entry_minimum_width_pips` (instrument, XAU 3.0, FX 0.5), is refused and counted as before. The identity (`StructuralID`, `SetupKey`) does not contain the entry band, so it is unchanged. The cut is made in the detector's BUY-oriented view (mirrored for SELL) before the price-has-run-away test, which stays measured from the uncut proximal edge; the band is the overlap, so the cut is rarely possible.

v3 replaces the Python-parity v2, whose contract could not answer "are two
independent structures supporting the same price?": it counted technique *labels*,
published the *union* of the members as the entry, let a member be born on the
reacting candle, hard-coded two quality factors, and invented a 2R target. The XAU forensic audit
that found this predates v3 and is in the repository history; the full contract, the mathematics and the verification are in
the v3 technical contract. This
page is the summary.

## Status and execution

- **Owner**: Go Analysis Engine. Packages `internal/structuralconfluence` (facts,
  independence, regions, causal availability: pure) and `internal/strategy/confluencezone`
  (reaction, stop, target, candidate). The Algo Bot applies execution policy and
  arbitration only; it keeps no second decision.
- **Certification**: `analysis-engine/test/czreplay`, pinned against `analysis-engine/testdata/confluence-zone-v3-replay-results.json`
  (technical certification and the trading evidence are separate judgements).
- **Symbols**: all instruments. Pip size, the proximal entry slice
  (`fvg_entry_max_width_price`) and the execution stop cap (`execution_stop_max_pips`)
  come from the instrument configuration.
- **Execution**: unchanged by this document. The Algo Bot's scope needs a confirmed
  reaction and an evidence code prefixed `m5_distinct_zone_overlap` or
  `m5_confluence_reaction`; both are carried. Enablement, containment, risk and
  arbitration are not changed by v3.
- **Arbitration**: opportunities on the same symbol and direction that share a thesis
  group, a structure or an entry corridor compete; the best by execution eligibility, then freshness, then id
  trades and the rest are suppressed ([execution](../execution.md#same-thesis-arbitration)). `Quality.Overall` is the mean of this strategy's `score_*` dimensions ([quality](../analysis-engine.md#acceptance-and-quality)); the confluence stars remain a compatibility diagnostic and the only quality-based gate (`min_confluence`).

## The contract in one page

1. **Facts.** Every supporting structure is a `Fact` with a canonical ID, its eligible and
   structural bounds, the candles it was built from, the **closed-candle time it became
   confirmable** and its provenance (the displacement leg, structure break, gap and
   inversion it derives from).
2. **Independence.** Facts that share any provenance event are one source (transitively):
   a supply/demand zone and an order block of one leg, an FVG formed inside the
   displacement that made a zone, an FVG and its own iFVG, a structure cut from the
   displacement that inverted a gap. Different legs, gaps and inversions are independent,
   including two zones of the same technique. A fact whose derivation cannot be
   reproduced is unverified and never counted.
3. **Region.** The supported region is the set of prices covered by at least
   `minimum_facts` independent sources, found by an exact interval sweep: never the
   union, never zero-width, and not required to be one common intersection of every
   fact. A is 4100-4105, B is 4103-4108: the region is 4103-4105; a reaction at 4101 is
   not a reaction at the overlap.
4. **Causality.** The region is evaluated as of the touch candle's open, on the structures
   as they stood before that candle (not spent, invalidated or filled by it): a structure
   created by the reacting candle, or later, cannot support it, and one the reacting
   candle swept is still the structure it was.
5. **Reaction.** A touch and a confirming candle inside a three-candle window, measured
   from the candle (rejecting wick, close location, sweep depth, displacement), not from
   its colour; refused if price was accepted through the region, if the reaction failed
   afterwards, or if price has run through or away from the entry.
6. **Quality.** Every factor is a measurement; an unavailable one is omitted.
7. **Stop.** Beyond the whole supporting structures' full extent *and* the reaction's own
   adverse extreme, plus a buffer; refused (never tightened) beyond the instrument's
   execution cap; a stop a later wick already traded to is never published.
8. **Target.** The nearest unswept opposing liquidity with room (a pool price has already
   traded beyond is not a target); none is invented, a defended opposing confluence nearer
   than the required room blocks the trade, and reward:risk is judged against the stop the
   execution layer will use.
9. **Identity.** The thesis is the confluence episode (side + supporting facts as of the
   touch); the opportunity is the side and the confirming candle (one confirmation is one opportunity,
   whichever touch or supporting set it is seen through). Reordering inputs,
   re-evaluating on the next candle or a later structure joining the price changes
   nothing.

Both sides are one routine on mirrored prices; BUY and SELL are exact mirror images.

## Resting versus confirmed

A resting observation (a region price is at, no confirmation) carries no `Reaction` and
no `m5_confluence_reaction` evidence and can never be executed (the adapter requires a
reaction). A confirmed opportunity carries the touch, the confirmation and the pattern.

## Verification

`internal/structuralconfluence` and `internal/strategy/confluencezone` (positive and
negative fixtures, randomized properties), `test/structuralconfluence` (real XAU bars),
`test/strategy` (through the engine's context), `test/engine` (configuration and the
injected stop cap) and `algo-bot/tests/test_confluence_zone_v3_adapter.py` (the real v3
payload through the adapter). The replay certification is part C.
