#!/usr/bin/env python3
"""GATE1: the risk-tier table the Algo Bot would compute from the settled history, without touching anything.

Read-only: one SELECT (``live_gate.SETTLED_SQL``) in a read-only transaction. It writes nothing, not to Postgres, not to Redis, not to a file. The Algo Bot sends the same table
to the owner at its first start after the deploy; run this before the deploy (and paste the output in the PR) to see which strategies start on probation.

Every settled row of a strategy counts for its current version here (the bot learns versions as it runs; see ``live_gate``), so this is the table of a fresh start.

    docker compose exec algo-bot python scripts/gate_tiers.py --db-url "$READONLY_DATABASE_URL"
    python scripts/gate_tiers.py --selftest
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("APEXVOID_CONFIG_FILE", str(Path(__file__).resolve().parents[2] / "config" / "apexvoid.demo.yml"))

from app.autotrade import live_gate  # noqa: E402


async def read_settled(db_url: str) -> list[dict]:
  import asyncpg

  connection = await asyncpg.connect(db_url, server_settings={"default_transaction_read_only": "on", "application_name": "gate_tiers"})
  try:
    async with connection.transaction():
      await connection.execute("SET TRANSACTION READ ONLY")
      return [dict(row) for row in await connection.fetch(live_gate.SETTLED_SQL)]
  finally:
    await connection.close()


def table(rows: list[dict]) -> list[str]:
  config = live_gate.tier_settings()
  states = []
  for (symbol, strategy), items in sorted(live_gate.group_rows(rows).items()):
    tier = live_gate.evaluate([(int(r["closed_at"]), float(r["net_r"])) for r in items], config)
    states.append({"symbol": symbol, "strategy": strategy, **tier.to_dict()})
  return live_gate.tier_table(states)


def selftest() -> None:
  rows = [{"group_id": f"v8:a{i}", "symbol": "XAU", "closed_at": i, "net_r": -0.05, "strategy_id": "fvg"} for i in range(30)]
  rows += [{"group_id": f"v8:b{i}", "symbol": "EURUSD", "closed_at": i, "net_r": 0.2, "strategy_id": "key_level"} for i in range(20)]
  rows += [{"group_id": "unattributed:1", "symbol": "XAU", "closed_at": 99, "net_r": -9.0, "strategy_id": "fvg"}]
  lines = table(rows)
  assert lines[0].startswith("XAU fvg: probation ×0.25 · n 30"), lines
  assert lines[1].startswith("EURUSD key_level: full ×1"), lines
  source = Path(__file__).read_text(encoding="utf-8").split("def selftest")[0]
  assert "SET TRANSACTION READ ONLY" in source and source.count("import asyncpg") == 1
  assert not any(word in live_gate.SETTLED_SQL for word in ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER"))
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--db-url")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not args.db_url:
    sys.exit("--db-url is required (a read-only connection)")
  rows = asyncio.run(read_settled(args.db_url))
  print(f"settled attributed rows: {sum(len(v) for v in live_gate.group_rows(rows).values())} of {len(rows)} settled algo_auto rows")
  print("\n".join(table(rows)) or "no settled attributed trades yet: every strategy is new (full size)")


if __name__ == "__main__":
  main()
