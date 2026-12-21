# GATE1: risk follows settled expectancy (nothing is switched off)

Owner rule, 16 Dec 2026: no symbol, strategy or lane stops trading. A strategy that loses keeps trading at a lower risk while it is diagnosed and fixed, and returns to
full risk when its own settled results recover. Code: `algo-bot/app/autotrade/live_gate.py`; config: `live_risk_tiers` and `day_brake` in `config/execution.yml`.

## Tiers (per strategy x symbol)

Source: `auto_trade_results`, `trade_stream = 'algo_auto'`, `exit_source = 'broker_deal'` (ACC1, `docs/settlement.md`). Estimated rows (`estimated_quote`, `estimated_stop`,
`runtime_reconcile`, NULL) and `unattributed:*` positions never count. The strategy is the catalog id of the plan's opportunity (`auto_trade_plan_snapshots.opportunity_id` ->
`analysis_opportunities.strategy`); a row with no snapshot cannot be named and is not judged.

| Tier | Rule | Risk |
|---|---|---|
| `new` | fewer than `min_trades` (15) settled trades of the current version | 1.0 |
| `full` | mean `net_r` of the last `window_trades` (30) at or above `min_expectancy_r` (0.0) | 1.0 |
| `probation` | mean below `min_expectancy_r` with at least `min_trades`, **or** P(true mean < `min_expectancy_r`) >= `confidence` (0.90) with at least `confidence_min_trades` (8) | `probation_multiplier` (0.25) |

- **The statistical trigger.** A mean over a few trades is mostly luck (an R series has sd about 1.2), so a strategy is also put on probation as soon as the data say it is probably losing, before `min_trades`.
  For the window `r_1..r_n` (n >= `confidence_min_trades`) with mean `m` and sample sd `s` (floored at 0.1R): the true mean has a normal posterior with precision `1/tau^2 + n/s^2` and mean
  `(n m / s^2) / precision`, prior N(0, tau^2), tau = `prior_sd_r` (0.5R: most strategies are worth little). Probation when `P(true mean < min_expectancy_r) = Phi((min_expectancy_r - posterior mean) * sqrt(precision)) >= confidence`.
  Eight stops in a row: P = 1. Seven or fewer trades: nothing is judged. A noisy record with a slightly negative mean (for example -1.0, +0.9 alternating over 14 trades, P about 0.55) is not
  evidence and stays `new`. It only ever adds an earlier way in; the `min_trades` rule is unchanged. `p_below` is stored in the state. `confidence: 1.0` switches it off. `scripts/strategy_math.py`
  uses the same formulas for research (and shows how many trades each strategy needs before its edge can be known).
- **Recovery:** `recover_trades` (10) settled trades after the strategy entered probation whose own mean `net_r` is not negative. The expectancy window then restarts at the
  first of those trades, so the old losses cannot send it straight back (no flapping). The tier is a pure function of the ordered settled rows: a restart or a lost Redis key changes nothing.
- **Version:** `analysis.strategies.<id>.version`. The database stores no version per trade, so the bot records the versions it sees (`auto_trade:gate:versions:<id>`). The first time
  it sees a strategy, all its settled rows belong to the version live now; when the configured version changes, the new one starts at that moment and a row belongs to the version live at its close
  time. A new version starts at `new`.
- **State:** Redis `auto_trade:gate:{symbol}:{strategy}` (n, expectancy, win rate, net R, tier, multiplier, since, version), recomputed at the 21:00 UTC roll, after every settlement/close, and at startup.

## Owner probation list

`live_risk_tiers.probation_strategies` (catalog ids, validated against the catalog at load) puts a strategy on probation before its first settled trade, on every symbol. It leaves
probation the way any strategy does: `recover_trades` settled trades after it whose own mean `net_r` is not negative (the old, forced losses of an unlisted strategy do not apply, the list does).
Remove the id from the list when its fix is deployed. 16 Dec 2026: `demand` and `flip_zone`; 17 Dec 2026: `order_block` (replay: no independent fill reached 2R; the sample is about 9 fills, too small to tune).

## Day brake

Realized `net_r` of `algo_auto` since the latest 21:00 UTC roll (settled rows, and estimated ones until they settle: the brake must act on the day). At or below `day_brake.r` (-2.0)
every new Auto plan of the rest of the trading day is sized at `day_brake.multiplier` (0.5) on top of its tier. Trading continues, open groups are untouched. The brake is latched in
Redis until the next roll: a later settlement that lifts the day above -2R does not release it before the roll.

## What moves, what does not

Only size. The executor sizes from `risk.risk_percent` (risk-sized plans: FX, scalps in risk mode, the swing lane) or `risk.risk_multiplier` (owner-equity-table plans: XAU), so that is what is
scaled; the XAU risk leg's lots scale with it. Stop, entry, targets, management and the ladder are the plan builder's decision and are byte-identical between tiers (pinned by test), with one
physical exception: `fit_entry_legs_to_volume` already drops ladder legs that a volume too small to give each leg 0.01 lot could not fill; a smaller size can reach that limit.

- The executor refuses a plan whose volume is below the broker minimum. A scaled size below 0.01 lot is therefore published at exactly the minimum lot (the percent / multiplier is raised just enough),
  logged as `live gate size floored ...`, and the plan carries the effective risk.
- XAU is risk-sized at a 4% of equity for auto plans (the owner maximum, 17 Dec 2026; manual plans 5%) and flat 2% from 16 Dec (`instruments.yml`, XAU `sizing`; table below); before that it used the owner equity table (these two lines describe the equity-table plans that remain, none on XAU). The owner equity table rounds half away from zero to two decimals (`VolumePlanner.EquityTableLots`), so XAU at $1,100 (table 0.12) is 0.03 lots at x0.25, 0.02 at x0.125.
- Manual `/algo` and manual trades never come here (`manual_plan.py` does not import the gate). The HTF swing lane follows its own tiers; its 2% refusal ("cannot buy 0.01 lot") is judged at full size.
- Plans carry `risk_tier:`, `risk_multiplier:` (and `day_brake:engaged`) in `analysis.tags` and in the snapshot's `admission`. The trade card shows no risk line (owner, 17 Dec 2026); the tier is on the plan, the snapshot and the `/recon` card.

## XAU lot floor after the multipliers (LOT1)

`instruments.yml`, XAU pack, `execution.auto_sizing.min_lots_after_multipliers: 0.04` (the 0.01 broker minimum x 4 targets). Without it probation and the day brake put a small account at 0.01 lot, which the
executor cannot split: only the final target books. A risk-sized XAU Auto plan's ladder is now `min(max(base lots x tier x brake, 0.04), base lots)`, floored to 0.01, where the base lots are the full 4% size
(the budget less the full risk leg). The risk leg still scales with the multipliers. FX and manual `/algo` have no floor.

- **Effect on risk:** the floor reduces what probation and the brake take off. At $1,100 and a 60-pip stop, probation is 0.04 lot (about 2.2% without a risk leg) instead of 0.01. Where the full size is itself 0.04 lot or less
  (below about $800 of equity at a 60-pip stop), probation and the brake no longer reduce the ladder at all.
- **Targets are not set by the lot.** How many targets a plan has is the room to the opposing barrier (XAU, 60-pip stop: 240 pips or more gives 1R-4R, 120 pips 1R and 2R, 60 pips 1R). The floor only lets the executor book each of them.
- Log line `auto size ... base_lots multiplier floored_lots effective_risk_percent target_count`; the same fields are in the plan snapshot's `admission`. Rollback: delete the `auto_sizing` block. It applies to risk-sized plans only, not to an equity-table plan (`sizing.apply: false`).

## Visibility

`/recon` card: tier table (probation first), the day's realized R and the brake state. Telegram: a card per tier change and one when the brake engages; the first start after a deploy sends the
table computed from the settled history. Counters: `plan_risk_tier{tier,strategy,symbol}`, `day_brake_engaged`, gauge `strategy_tier{strategy}` (1 = probation) under `auto_trade:metrics:<SYMBOL>`.
Before the deploy, `python algo-bot/scripts/gate_tiers.py --db-url "$READONLY_DATABASE_URL"` prints that table from a read-only session.

`mode: off` in either section restores the previous behaviour exactly.

## XAU size at 4% for auto plans (owner maximum, 17 Dec 2026)

Applies to the Algo Bot's own (auto) XAU plans only (`sizing.auto_risk_percent`); manual XAU plans use `risk_percent` (5%, owner 17 Dec 2026). Lots = floor(equity x 4% / (stop pips x $10 per pip per lot), 0.01), never below 0.01. Total loss at the stop, one entry at the stop distance shown (the ladder and the separately sized
risk leg share the same budget). 4% is a ceiling: a stop that does not fill a lot step risks less, and below about $175 (70-pip stop) the 0.01 minimum lot itself is above 4%.
GATE1 probation sizes this at x0.25, the day brake at x0.5, never above. The day brake (-2R) is now about -8% of equity.

| Equity | Stop 50 pips | Stop 60 pips | Stop 70 pips |
|---|---|---|---|
| $300 | 0.02, $10 (3.3%) | 0.02, $12 (4.0%) | 0.01, $7 (2.3%) |
| $500 | 0.04, $20 (4.0%) | 0.03, $18 (3.6%) | 0.02, $14 (2.8%) |
| $700 | 0.05, $25 (3.6%) | 0.04, $24 (3.4%) | 0.04, $28 (4.0%) |
| $1,000 | 0.08, $40 (4.0%) | 0.06, $36 (3.6%) | 0.05, $35 (3.5%) |
| $2,000 | 0.16, $80 (4.0%) | 0.13, $78 (3.9%) | 0.11, $77 (3.9%) |
| $5,000 | 0.40, $200 (4.0%) | 0.33, $198 (4.0%) | 0.28, $196 (3.9%) |
| $10,000 | 0.80, $400 (4.0%) | 0.66, $396 (4.0%) | 0.57, $399 (4.0%) |
