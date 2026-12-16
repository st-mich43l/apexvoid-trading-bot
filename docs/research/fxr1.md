# FXR1: where do the FX (and XAU) strategies lose? (read-only)

A monthly study, not a change: no strategy, config, execution or schema is touched, and the only writes are under `--out`. It names the fixes; each becomes its own PR.

## Data

| What | Where from |
|---|---|
| Broker deals and orders, 29 Sep - 16 Dec 2026, all symbols | `ctrader-feed --export-deals` (PAR1c), a read-only session. **Run it in the XAU daily break, about 22:00-23:00 UTC.** Keep the file out of the repository. |
| Bid bars per symbol (M1, M5, M15, H1) from before the window | `ctrader-feed --export-bars --symbol <S> --series M1=...,M5=...,M15=...,H1=... --to ... --out <S>.json` (weekend; see `docs/research/par1.md`) |
| The books | read-only `SELECT`: `auto_trade_results` (`algo_auto`) joined to `auto_trade_plan_snapshots` (`plan_id = group_id`) and `analysis_opportunities.creation_envelope` (strategy, evidence, confirmation pattern, structure timeframe, zone, higher-timeframe direction), plus the calendar `events` (high impact) |

A broker plan is joined to the books by its plan id (the client order id of the opening order, as in `par1_broker.py`). The report says how many plans could not be joined and leaves them out.

**R** is broker money over money at risk, as in `par1_model.py`: `net money / (money per price unit x volume x |fill - initial stop|)`; net is gross + swap - commission of both sides.

## Run (in the `algo-bot` container; read-only on Postgres and Redis)

```bash
cd algo-bot
python scripts/fxr1_loss_attribution.py --selftest
python scripts/fxr1_loss_attribution.py --deals /tmp/fxr1/deals.json \
  --capture /tmp/fxr1/eurusd.json --capture /tmp/fxr1/gbpusd.json --capture /tmp/fxr1/usdjpy.json --capture /tmp/fxr1/gbpjpy.json --capture /tmp/fxr1/xau.json \
  --db-url "$READONLY_DATABASE_URL" --start 2026-09-29 --end 2026-12-17 --out /tmp/fxr1/report
```

Rerun monthly with a new `--start`/`--end` and fresh exports.

## What it reports

Per strategy x symbol (FX first, then XAU, by net R): n, win rate, expectancy, net R and $, and where the R is lost:

1. **Exit path** (from the broker's closing orders): full stop before TP1 / TP1 then stop / TP2+ then stop / all targets, with each path's share of the R lost.
2. **Stop placement:** pips and ATR(M5), ATR(M15); winners' MAE against the stop; losers stopped inside the M15 noise band (stop under 0.8 x M15 ATR) and how many of them then reached TP1 within 4 h (M1 bars).
3. **Entry location:** fill relative to the envelope's zone (shallow / middle / deep) and premium/discount of the last 24 H1 bars (favourable = a buy in the lower half, a sell in the upper).
4. **Direction and context:** with or against the engine's H4 (else H1) direction, session (UTC: asia 00-07, london 07-12, ny 12-20, late 20-24), news (high-impact release within 30 min), day of week.
5. **Cost:** commission, spread at fill (snapshot) and stop slippage, in R per trade and in $; for FX, whether the cost alone exceeds the gross edge. **A symbol whose cost per trade exceeds 30% of its average win is flagged as a cost problem, not a technique problem.**
6. **Confirmation:** the confirmation pattern of the envelope, with win rate and R per pattern.

For every strategy x symbol below 0R with at least 15 trades: the two or three splits that separate its losers from its winners (value against the rest, at least 10 trades on each side), and one verdict line: the change, and the file and function that own it. Go functions are found by searching the strategy's package (then `strategyutil`) for the function that owns that kind of rule; the Algo Bot owners (`go_opportunity_policy.build_strategy_match`, `killzone.classify_killzone`, `worker._news_guard_hit`, `execution_policy.evaluate_execution_policy`) are named for trend, session, news and cost. A verdict is a lead for a fix PR, not a proof: read the split counts next to it.
