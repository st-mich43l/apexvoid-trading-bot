# Strategies

Eighteen independent technical theses. Each has one Go package in
`analysis-engine/internal/strategy/`, one versioned entry under
`analysis.strategies` in `config/analysis.yml` and a specification here. All are
enabled and no instrument contains any of them (`observe_only_strategies: []`
everywhere); the instrument decides how an opportunity trades, never whether a
strategy runs.

A strategy publishes technical opportunities only. It never suppresses, modifies
or waits for another, and never decides which of several overlapping
opportunities trades: Algo Bot correlates them per thesis afterwards
([execution](../execution.md#same-thesis-arbitration)).

## Catalog

| Strategy | Version | Structure | Thesis | Spec |
|---|---|---|---|---|
| `key_level` | v14 | M5, M15, H1 levels; M5 reaction | reaction at a clustered key level (found on M5, M15 or H1) in the direction its role implies, confirmed on M5; on XAU only at a MAJOR level (session, $50/$100 handle, repeated large reactions, held flip), swept or not (v14 `major_sweep_mode: optional`) | [key_level](key_level.md), sweep first |
| `supply` | v17 | M5, M15, H1 (structure, each on its own bars; M5 confirms and executes) | confirmed rejection (never a bare touch) of a supply zone with room below; zones touched more than 2 times are spent | [supply](supply.md), [selection rules](selection-rules.md) |
| `demand` | v15 | M5, M15, H1 (structure, each on its own bars; M5 confirms and executes) | confirmed bounce (never a bare touch) from a demand zone with room above; same touch cap; owns its zone score and dealing range | [demand](demand.md), [premium/discount](premium-discount.md), [selection rules](selection-rules.md) |
| `order_block` | v15 | M5, M15, H1 (structure, each on its own bars; M5 confirms and executes) | confirmed reaction at the last opposite candle before a displacement that broke structure, with room to the next opposing structure; dead once a close of its own frame goes through its far edge; its structure breaks are computed causally and its break kind and prior sweep are measured evidence | [order_block](order_block.md), [selection rules](selection-rules.md) |
| `fvg` | v15 | M5, M15, H1 (structure, each on its own bars; M5 confirms and executes) | confirmed reaction at a real fair value gap whose impulse followed a liquidity sweep (gate), with room and no leg-extreme entry | [fvg](fvg.md), [selection rules](selection-rules.md) |
| `ifvg` | v4 | M5, M15, H1 (gap and inversion, each on its own bars; M5 retest and rejection) | confirmed retest (never a bare touch) of a fair value gap that lost its role on a measured closing inversion; the retest band is widened on its distal edge to the instrument's minimum entry zone (XAU 30 pips) | [ifvg](ifvg.md) |
| `crt` | v4 | M15 / H1 range, M5 | M15 or H1 range (candle 1), M5 sweep of one edge in candle 2, reclaim, M5 structure shift; entry on the reclaim leg, objective the opposite edge, withdrawn when the anchor frame closes beyond the swept edge | [crt](crt.md) |
| `break_retest` | v5 | M5, M15, H1 structure; M5 retest | accepted break of its own key level or trendline (found on M5, M15 or H1), fresh retest, confirmed by an M5 rejection; the retest band is widened on its distal edge to the instrument's minimum entry zone (XAU 30 pips), the stop kept beyond the structure and fitted to the envelope | [break_retest](break_retest.md) |
| `flip_zone` | v7 | M5, M15, H1 zones; M5 reaction | zone born of an accepted role flip at a key level (found on M5, M15 or H1), confirmed by an M5 reaction after the break | [flip_zone](flip_zone.md) |
| `trendline` | v8 | M5, M15 | two causal anchors, a touch of the line from its valid side (the second anchor's own reaction included), a confirmed reaction; each timeframe on its own frame | [trendline](trendline.md) |
| `confluence_zone` | v5 | M5, M15, H1 (structures, each on its own bars; M5 touch and confirmation) | two or more genuinely independent structures on one price region, confirmed rejection (never a bare touch) | [confluence_zone](confluence_zone.md), spec |
| `round_number` | v1 | M5 | XAU: stop runs at gold handles (sweep, reclaim, structure shift) and accepted breaks of a handle (retest); one episode per handle and side per day | [round_number](round_number.md) |
| `asia_range` | v3 | M15 range, M5 | XAU: London's raid of the finalized Asia range (sweep, reclaim, structure shift) or its acceptance (retest); one thesis per edge per day; entry band 30 pips (the XAU minimum entry zone) | [asia_range](asia_range.md) |
| `shock_retest` | v3 | M5, M15, H1 structure; M5 retest | XAU: the first pullback (found on M5, M15 or H1) into the 50 to 61.8 percent retracement of a price-defined volatility shock, rejected in the shock direction; band widened on its distal edge to the 30-pip minimum entry zone; stop behind the retest extreme, target the shock extreme or its 1.272 extension | [shock_retest](shock_retest.md) |
| `impulse_pullback` | v6 | M5 (M1 only executes) | XAU scalp: M5 impulse, corrective pullback to structure, M5 confirmation | [impulse_pullback](impulse_pullback.md) |
| `range_scalp` | v2 | M5 | XAU scalp: in a sideways M5 range, the probe of an edge that closes back inside is faded at market | [range_scalp](range_scalp.md) |
| `impulse_retrace` | v2 | M5 | XAU scalp, every session: the first retrace to the midpoint of a 2 ATR M5 displacement bar, in the impulse direction | [impulse_retrace](impulse_retrace.md) |
| `htf_swing` | v1 | D1 bias, H4 zone, M30 setup; M5 confirms and executes | XAU swing plan on technical stop and targets, risking 2%, in its own exposure lane | [htf-swing](htf-swing.md) |

Whether a strategy also needs its own confirmation candle is one execution condition for all of them,
`analysis.require_candle_confirmation` ([candle-confirmation](candle-confirmation.md)).

What a quality score measures from (the trade-aware entry location, the effective risk, the observed room) is shared geometry: [quality-geometry](quality-geometry.md).

The execution risk ceiling every standard XAU plan is cut to (stop 50 pips from the shallow entry, always the full three-leg ladder and the risk leg 15 pips from the stop, RC-1 corrected 2 Dec 2026): [rc1-risk-capped-entry](rc1-risk-capped-entry.md).

How long a confirmed reaction may still be entered on standard XAU (60 minutes after its confirmation bar closed, F1): [f1-reaction-freshness](f1-reaction-freshness.md).

"Golden" means the decisions and entry reproduce the frozen Python publisher on
committed real captures, generated from the oracle and never from Go. The stop,
the stop budget and the higher-timeframe export differ from those publishers by
design. `ifvg`, `crt`, `break_retest` and `confluence_zone` v3 are deliberate Go
rewrites, not ports: each fixed a defect of its Python version (stops inside the
sweep wick, retests at any age, technique labels counted as independent facts)
with no claim of better outcomes.

## The shared confirmation spine

Every zone, level and line strategy except CRT, iFVG, Break & Retest, Impulse
Pullback, **fvg**, **order_block**, **supply** and **demand** (each owns its structure, confirmation, room and candidate;
`test/architecture/strategy_ownership_test.go` keeps it off the spine) confirms through
the same code in `internal/strategyutil`:

```mermaid
flowchart LR
  S["structure<br/>(zone, level, line)"] --> E["EntryValid<br/>price near the structure"]
  E --> R["reaction after the<br/>structure formed"]
  R --> F["Finish<br/>level/entry valid,<br/>stars ≥ 2"]
  F --> T["candidate builder<br/>reaction-anchored stop,<br/>stop budget, target"]
  T --> O[opportunity]
```

A rule changed here changes every strategy on the spine at once, so test the spine,
not one strategy × direction cell. The zone part of it is drawn in full in
[Analysis Engine](../analysis-engine.md#confirmed-zone-setups).

## Rules that apply across strategies

| Rule | Applies to | Spec |
|---|---|---|
| Stop beyond the structure and the reaction extreme, plus the ATR buffer | key_level, supply, demand, order_block, fvg, flip_zone, trendline | |
| Stop wider than the instrument cap is refused, never tightened | the same seven; CRT, Break & Retest, iFVG and Confluence Zone own their equivalent | |
| Setup found on M5, M15 or H1 structure (each on its own bars), confirmed and executed on M5; a setup publishes on a confirmed reaction, never a bare touch | supply, demand, order_block, fvg | [supply](supply.md) |
| Sessions, ranges and sweeps are evidence, never strategies | every strategy that cites them | |
| The London session's net move in M15 ATR is evidence (`session_momentum_aligned` / `_opposed`), never a gate or a confluence factor | round_number, asia_range, shock_retest, when confirmed in New York | |
| Stop wider than the instrument cap is refused, never tightened | round_number, asia_range, shock_retest as well | |
## Candidate contract

Every strategy emits a deterministic identity, direction, entry zone, technical
invalidation, targets, machine-readable evidence, strategy-owned quality
components, formation, creation and expiry times, configuration provenance,
causal technical context and a stop envelope. A missing technical fact fails
closed; Algo Bot never rebuilds it. The lifecycle is in
[Analysis Engine](../analysis-engine.md#opportunity-lifecycle).

`Quality.Overall` is informational: it ranks nothing after publication
([acceptance and quality](../analysis-engine.md#acceptance-and-quality)).
