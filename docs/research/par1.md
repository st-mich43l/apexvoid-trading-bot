# PAR1: Python (September) against Go (now), plans with plans

Question: why does the Go analysis trade worse than the Python analysis did on 21-25 Sep 2026? This is a read-only study: it changes no strategy, configuration, execution path, schema or live service. Everything it writes goes under `--out`.

## What is compared with what

| Column | Source | Stage |
|---|---|---|
| Python 7a66207 plans | `algo-bot/scripts/par1_python_replay.py`, the September code on the broker bars | published TradePlans: after admission, activation and the plan builder, execution stop `plan.stop.price` |
| Go plans now | `algo-bot/scripts/par1_go_plans.py`, current master on `cmd/replay -envelopes-out` | the same stage: opportunity policy, F1 60-minute reaction freshness, XAU zone ladder, 50-70 pip stop envelope, RC-1 |
| Live (settled) | `par1_study.py --db-url`, read-only SELECTs | what the account did: `auto_trade_results` (`algo_auto`, XAU), settled by ACC1 (`exit_source = 'broker_deal'`) |

The raw envelopes (`--go`) are used for the detection-level table and for the replay faithfulness check only. They are never simulated: the envelope's `invalidation.price` is the structural invalidation, not the stop the plan builder publishes.

Symmetry: neither replay has exposure state (no open position, no same-direction or opposite-separation fence), because neither fills anything. Both stop at "published". The simulation that follows is identical for both sides (`par1_study.py` header).

## Configuration (state it in the run notes, the report prints each sha256)

- Python: the ansible-rendered production configuration as of 25 Sep 2026 (`ansible-library`, last commit on or before that day, rendered the way production renders it).
- Go and the Algo Bot plan path: the current ansible-rendered production configuration (`config-compiler` output). `cmd/replay -config` reads it; `APEXVOID_CONFIG_FILE` is the same document for `par1_go_plans.py`, which refuses to start without it.

Never the demo or sample files (`--selftest` alone uses the demo file).

## Before the run

1. Operator, on the production host: `python algo-bot/scripts/settle_history.py --since 2026-09-14`, so that the live column is settled and not estimated. If cTrader's deal history does not reach September, say so in the run notes: the live column then shows recorded figures marked as estimates, and the faithfulness check rests on the shadow opportunities alone.
2. **Weekend, market closed.** `ctrader-feed --export-bars` signs a second session into the live trading account (a fortnight of M1 is several hundred requests). It uses the persisted token read-only and never refreshes it. Each request has a 30 s timeout and each timeframe its own 10 minute budget.

## Command sequence

```bash
# 1. Export the bars (bid bars), M1 for the fortnight, M5 and H1 for the warm-up.
ctrader-feed --export-bars --symbol XAU --series M1=2026-09-14,M5=2026-08-31,M15=2026-08-31,H1=2026-07-01 --to 2026-09-27 --out /tmp/par1/xau.json

# 2. Python, at the September commit, on throwaway Postgres and Redis.
git worktree add /tmp/py7a 7a66207
PYTHONPATH=/tmp/py7a/algo-bot APEXVOID_CONFIG_FILE=<September configuration> DATABASE_URL=<throwaway> REDIS_URL=<throwaway> \
  python algo-bot/scripts/par1_python_replay.py --capture /tmp/par1/xau.json --out /tmp/par1/python.json

# 3. Go: the envelopes it detects, what its strategies refused, built once for the setup PNGs.
( cd analysis-engine && go build -o /tmp/par1/replay ./cmd/replay )
/tmp/par1/replay -capture /tmp/par1/xau.json -config <go config> -envelopes-out /tmp/par1/go.jsonl -refusals-out /tmp/par1/refusals.jsonl

# 4. Go plans: the same envelopes through the current Algo Bot path (admission, activation, plan builder), offline. In the algo-bot image at current master.
cd algo-bot
APEXVOID_CONFIG_FILE=<algo config> python scripts/par1_go_plans.py --capture /tmp/par1/xau.json --envelopes /tmp/par1/go.jsonl --out /tmp/par1/go-plans.jsonl

# 5. The study: report.md, setups-own.json, setups-capped.json, png/ under --out.
python scripts/par1_study.py --capture /tmp/par1/xau.json --python /tmp/par1/python.json --go-plans /tmp/par1/go-plans.jsonl \
  --go /tmp/par1/go.jsonl --refusals /tmp/par1/refusals.jsonl --db-url "$READONLY_DATABASE_URL" \
  --config-python <September configuration> --config-go <go config> --config-algo <algo config> \
  --replay-bin /tmp/par1/replay --out /tmp/par1/report
```

The study connects with `default_transaction_read_only=on` and `SET TRANSACTION READ ONLY`; a read-only database role is still the right thing to hand it.

## Self-tests (CI, job "Algo Bot")

`python algo-bot/scripts/par1_study.py --selftest` and `python algo-bot/scripts/par1_go_plans.py --selftest`; `BarExportTests` run in the `dotnet test` job.

`par1_study.py` pins: a Go plan whose stop the plan builder widened is simulated at the published stop; `impulse_retrace` and `range_scalp` are scalps (from `strategy_catalog.py`); an unmapped Python strategy name fails the run; the live column counts only `broker_deal` rows; the file's only database import is the read-only connection in `read_live`, it carries no write or DDL text, and it writes only under `--out`.

`par1_go_plans.py` pins: a real production envelope becomes a plan through the real adapter, admission and plan builder, with the widened stop and the F1 entry window in the plan, and one that never reaches its zone is a refusal with its reason code.

## What the Go plan replay does not reproduce

Named in the header of `par1_go_plans.py`: fakeredis for Redis; Postgres answered in memory; an empty (fresh) Go zone book, so the execution-time opposing-structure recheck never fires; no news calendar; a synthetic executor snapshot and no arbitration topic; no exposure state. The quote is the M1 bar's close (a bid), ask = bid + 0.30, and the worker runs once per closed M1 bar like the live wake-up, so a retest that touches the zone inside a bar and leaves is not seen, as live.

## Reading the report

In order: totals (Python / Go / Live settled, own entry window and capped at 30 minutes), per strategy, matched pairs, the ten largest |ΔR| (Go setups link to their PNG; the Python analysis stored none), Key Level retests of a flipped level, detection-level counts, Go refusals by reason, and the name map. Two lines come first when they apply: the settled live result, and a warning when the replay reproduces less than 70% of the September shadow opportunities.
