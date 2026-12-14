"""ACC1: ask the executor to settle past closes from the broker's deals, and print what changed, per trading day (21:00 UTC roll).

Run inside the algo-bot container, after both the executor and the Algo Bot with ACC1 are deployed:

  docker compose exec algo-bot python scripts/settle_history.py --since 2026-12-07

The executor reads the deal history since that date and publishes one settlement per closed position; the Algo Bot's stats ingestion applies them. Running it
again publishes the same figures (keyed by position id), so it is safe to repeat. Columns:

  recorded    before: the books' realized pips of the rows closed that day; after: the settled net money of the day's positions (all streams)
  broker      the balance change over the day, from the first and last settled deal's balance (deposits and withdrawals included)
  gap         broker minus settled net: what no closed position explains
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone

DAY = 86400
ROLL = 21 * 3600


def trading_day(ts: int) -> str:
  """The trading day a close belongs to: it ends at 21:00 UTC."""
  return datetime.fromtimestamp((ts - ROLL) // DAY * DAY + DAY + ROLL, tz=timezone.utc).strftime("%Y-%m-%d")


def summarise(before: dict[str, dict], settlements: list[dict]) -> list[dict]:
  """One row per trading day from the book state before settlement and the settled positions."""
  days: dict[str, list[dict]] = {}
  for row in settlements:
    days.setdefault(trading_day(int(row["closed_at"])), []).append(row)
  out = []
  for day in sorted(set(days) | set(before)):
    rows = sorted(days.get(day, []), key=lambda row: (row["closed_at"], row["position_id"]))
    net = sum(row["net_usd"] or 0 for row in rows)
    balances = [row for row in rows if row["balance_after_usd"] is not None and row["net_usd"] is not None]
    broker = None if not balances else balances[-1]["balance_after_usd"] - (balances[0]["balance_after_usd"] - balances[0]["net_usd"])
    slip_pips = sum(row["stop_slippage_pips"] or 0 for row in rows)
    slip_usd = 0.0
    for row in rows:
      if row["stop_slippage_pips"] is None or not row["gross_usd"] or not row["entry_price"]:
        continue
      moved = abs(row["exit_price"] - row["entry_price"]) / row["pip_size"]
      if moved > 0:
        slip_usd += abs(row["gross_usd"]) / moved * row["stop_slippage_pips"]
    out.append({
      "day": day,
      "rows_before": before.get(day, {}).get("rows", 0),
      "pips_before": round(before.get(day, {}).get("pips", 0.0), 1),
      "positions": len(rows),
      "net_after": round(net, 2),
      "broker_delta": None if broker is None else round(broker, 2),
      "gap": None if broker is None else round(broker - net, 2),
      "commission": round(sum(row["commission_usd"] or 0 for row in rows), 2),
      "stop_slippage_pips": round(slip_pips, 1),
      "stop_slippage_usd": round(slip_usd, 2),
    })
  return out


def render(rows: list[dict]) -> str:
  head = f"{'day':<11}{'rows':>5}{'pips before':>13}{'positions':>10}{'net after $':>13}{'broker $':>11}{'gap $':>9}{'commission $':>14}{'stop slip pips':>16}{'$':>9}"
  lines = [head]
  for row in rows:
    broker = "n/a" if row["broker_delta"] is None else f"{row['broker_delta']:.2f}"
    gap = "n/a" if row["gap"] is None else f"{row['gap']:.2f}"
    lines.append(
      f"{row['day']:<11}{row['rows_before']:>5}{row['pips_before']:>13}{row['positions']:>10}{row['net_after']:>13}{broker:>11}{gap:>9}"
      f"{row['commission']:>14}{row['stop_slippage_pips']:>16}{row['stop_slippage_usd']:>9}"
    )
  total = {key: round(sum(row[key] for row in rows), 2) for key in ("net_after", "commission", "stop_slippage_pips", "stop_slippage_usd")}
  lines.append(f"total: net ${total['net_after']}, commission ${total['commission']}, stop slippage {total['stop_slippage_pips']} pips (${total['stop_slippage_usd']})")
  return "\n".join(lines)


async def _main(since: int, timeout: float) -> int:
  from app.core.config import runtime_config
  from app.persistence import redis_state, store

  async with store._connect() as db:
    before_rows = await db.fetch("SELECT closed_at, realized_pips, result_pips FROM auto_trade_results WHERE closed_at >= $1", since)
  before: dict[str, dict] = {}
  for row in before_rows:
    day = before.setdefault(trading_day(int(row["closed_at"])), {"rows": 0, "pips": 0.0})
    day["rows"] += 1
    day["pips"] += float(row["realized_pips"] if row["realized_pips"] is not None else row["result_pips"] or 0)
  client = redis_state.get_client()
  requested = int(time.time())
  await client.xadd(
    runtime_config.manual_algo.streams.manual_trade_command_stream,
    {"payload": json.dumps({"type": "settle_history", "since": since}, separators=(",", ":"))},
    maxlen=max(100, runtime_config.manual_algo.streams.manual_trade_command_stream_maxlen),
    approximate=True,
  )
  print(f"asked the executor to settle closes since {datetime.fromtimestamp(since, tz=timezone.utc):%Y-%m-%d %H:%M} UTC; waiting for the settlements")
  seen, quiet, started = -1, time.time(), time.time()
  while time.time() - started < timeout:
    await asyncio.sleep(3)
    async with store._connect() as db:
      count = await db.fetchval("SELECT count(*) FROM auto_trade_position_settlements WHERE settled_at >= $1", requested)
    if count != seen:
      seen, quiet = count, time.time()
    elif count > 0 and time.time() - quiet > 20:
      break
  if seen <= 0:
    print("no settlement arrived: check the executor log for settle_history and deal_history lines", file=sys.stderr)
    return 1
  async with store._connect() as db:
    settlements = [dict(row) for row in await db.fetch("SELECT * FROM auto_trade_position_settlements WHERE closed_at >= $1", since)]
  print(f"{seen} positions settled in this run")
  print(render(summarise(before, settlements)))
  return 0


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--since", required=True, help="UTC date, YYYY-MM-DD")
  parser.add_argument("--timeout", type=float, default=600.0)
  args = parser.parse_args(argv)
  since = int(datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
  return asyncio.run(_main(since, args.timeout))


if __name__ == "__main__":
  import os

  sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
  raise SystemExit(main())
