# Setup-selection rules (PR-SEL2, 22 Dec 2026)

Three refusals the owner shipped on technique grounds after the SEL1 study (`algo-bot/scripts/sel1_setup_selection.py`, PR #962). None passed SEL1's statistical rule; each pointed the
same way in the discovery replay (1 Sep - 15 Nov), the confirmation replay (16 Nov - 18 Dec) and the live trades. Nothing is switched off: a strategy that carries a rule publishes fewer setups.

| Rule | Strategies | Key (`config/analysis.yml`, `analysis.strategies.<id>`) | Refusal reason | Version |
|---|---|---|---|---|
| R1 location | supply, demand, order_block, fvg | `require_location: true` | `location_against` | supply v17, demand v15, order_block v15, fvg v15 |
| R2 H1 trend | fvg | `refuse_against_h1_trend: true` | `against_h1_trend` | fvg v15 |
| R3 departure | order_block | `minimum_departure_atr: 5.92` | `departure_weak` | order_block v15 |

Each is one line to roll back (delete the key; the version stays and the strategy's GATE1 risk tier starts again at its new version, as on any version change). With no key the strategy is what it was.

## Definitions (all on closed bars, at the decision: the close of the latest closed M5 bar)

- **R1 location.** The H1 dealing range is the high and low of the closed H1 bars that opened within the 24 hours before the decision (at least six bars, a range wider than zero). The position
  is the middle of the published entry band in that range, 0 at its low and 1 at its high. A BUY needs a position at or below 0.5 (discount), a SELL at or above 0.5 (premium). This is not the
  `pd_position` the Supply and Demand zone score already measures (the zone's own structure frame, its own swing range): that one stays as it was.
- **R2 H1 trend.** The engine's own H1 higher-timeframe bias (`engine.ClosedHigherTimeframeBiases`): the H1 structure's bias when it is decided, else the H1 momentum; a frame that is missing or
  has had no new bar for two H1 periods gives none. A BUY in an H1 downtrend or a SELL in an H1 uptrend is refused; a neutral H1 passes.
- **R3 departure.** How far price travelled away from the band before coming back, in ATR of the structure frame the zone lives on: the furthest high above the band's low (BUY) or low below the
  band's high (SELL) over the closed bars of that frame from the zone's formation (else the 96 bars before the touch) to the touching bar, at most 96 of them. The cut, 5.92 ATR, is the top
  tercile of order_block's own discovery setups in the SEL1 run (118 setups, cut 5.923; the zone group's cut was 5.272).

A factor that cannot be computed from closed bars (no H1 range, no ATR, no H1 frame) never refuses: the rule fails open and the setup is judged as before.

## Where it lives

Each strategy applies its rule in its own package (`internal/strategy/{supply,demand,orderblock,fvg}/decision.go`, `applySelection`), last, after every other gate, so only a setup that would
otherwise publish is refused and counted: `strategy_refused{strategy, reason}`. The factors are measured once in `internal/strategyutil/selection_rules.go`. A refused instance can be replaced
by another instance of the same strategy that passes (the strategy publishes its best one). The setup's evidence carries `pd_position_h1`, `h1_trend` (+1 up, -1 down, 0 neutral) and
`departure_atr` whenever a rule is configured.

## Live guard

`/recon` (Algo Bot, `app/autotrade/selection_guard.py`, `execution.selection_rules`) prints per rule the live mean R of the settled trades of the rule's strategies since their current version
went live, beside the SEL1 rows the rule was shipped on (the setups it keeps, every setup before it) and what the setups it refuses did in the replay (PAR1 model; they never trade live). After
30 live trades, a mean that is not better than the pre-deploy mean is flagged on `/recon` and sent to the owner once per rule and version. It is a report: nothing is changed by it. A strategy
that carries two rules (fvg: R1 and R2; order_block: R1 and R3) is kept by both, so its live mean is the mean with all its rules, while each SEL1 row is that rule's own.

## Deferred

The larger replay (January - August 2026) that would confirm these rules statistically runs after they ship.
