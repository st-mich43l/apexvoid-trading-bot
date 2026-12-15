#!/usr/bin/env python3
"""PR-PAR1: replay the September Python analysis (commit 7a66207) over broker bars.

Run it against a checkout of 7a66207, never against current code and never against production:

    git worktree add /tmp/py7a 7a66207
    PYTHONPATH=/tmp/py7a/algo-bot APEXVOID_CONFIG_FILE=<September configuration> \\
    DATABASE_URL=<throwaway Postgres> REDIS_URL=<throwaway Redis> par1_python_replay.py --capture xau.json --out python.json

Configuration: the ansible-rendered PRODUCTION configuration of the Python era, as of 25 Sep 2026: the last commit of ``ansible-library`` on or before that
day, rendered exactly the way production renders it (not the repository's demo or sample file). par1_study.py prints its sha256 in the report header.

Quote: the capture's bars are BID bars (broker trendbars). A bar price is the bid; the ask is one ``SPREAD`` (0.30) above it.

Entry points driven, the ones the live service used (app/main.py):
  * install_zone_execution_cutover() + install_same_cycle_publish_retry()
  * bar_event_dispatcher.dispatch_closed_bar for every closed bar, in causal close order
    (zone watch, M1 scalp, scanner, worker)
  * zone_execution_cutover._evaluate_spot_zone_event for four price ticks inside every M1 bar
Redis is a throwaway server whose TTLs are aged with the simulated clock (the run is hundreds of times faster than
the week it replays, so real TTLs would hold every dedup key for the whole run), and Telegram is stubbed. It records every StrategyMatch the
scanner/scalper stored and every TradePlan published to execution:trade_plans.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import logging
import os
import sys
from collections import Counter

import time_machine

SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
SPREAD = 0.30
# Take ARGV[1] milliseconds off every TTL: what would have expired in the simulated time that just passed, expires now.
AGE_TTLS = """
for _, key in ipairs(redis.call('keys', '*')) do
  local ttl = redis.call('pttl', key)
  if ttl > 0 then
    local left = ttl - tonumber(ARGV[1])
    if left <= 0 then redis.call('del', key) else redis.call('pexpire', key, left) end
  end
end
"""


def utc(seconds: float) -> dt.datetime:
  return dt.datetime.fromtimestamp(seconds, dt.timezone.utc)


def ticks(bar: list[float]) -> list[tuple[int, float]]:
  """Four prices inside one M1 bar: the adverse extreme first, then the other (bar colour decides which)."""
  _, o, h, l, c, _ = bar
  path = (o, l, h, c) if c >= o else (o, h, l, c)
  return list(zip((5, 20, 40, 55), path))


async def run(args: argparse.Namespace) -> None:
  import redis.asyncio as redis

  with open(args.capture, encoding="utf-8") as handle:
    capture = json.load(handle)
  symbol = capture["symbol"]
  start = dt.datetime.fromisoformat(args.start).replace(tzinfo=dt.timezone.utc).timestamp()
  end = dt.datetime.fromisoformat(args.end).replace(tzinfo=dt.timezone.utc).timestamp()

  with time_machine.travel(utc(start), tick=True) as clock:
    from app.persistence import redis_state

    client = redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    if await client.dbsize():
      sys.exit("REDIS_URL is not empty: point it at a throwaway Redis")
    redis_state._get_client = lambda: client
    redis_state.get_client = lambda: client

    # Telegram: every request "succeeds" with a fake message; nothing leaves the process.
    from aiogram.client.session.aiohttp import AiohttpSession
    from aiogram.types import Chat, Message

    sent = Counter()

    async def fake_request(self, bot, method, timeout=None):  # noqa: ANN001
      sent[type(method).__name__] += 1
      if type(method).__name__.startswith(("Send", "EditMessage")):
        return Message(message_id=sum(sent.values()), date=dt.datetime.now(dt.timezone.utc), chat=Chat(id=1, type="private"))
      return True

    AiohttpSession.make_request = fake_request

    from app.analysis.bar_event_dispatcher import dispatch_closed_bar
    from app.analysis.ohlc_source import RedisOHLCSource
    from app.analysis_client.authority import refresh_authority_snapshot
    from app.autotrade import zone_execution_cutover
    from app.autotrade.direct_publish_same_cycle import install_same_cycle_publish_retry
    from app.autotrade.multi_match import deserialize_matches, strategy_matches_key
    from app.persistence.store import init_db

    zone_execution_cutover.install_zone_execution_cutover()
    install_same_cycle_publish_retry()
    await init_db()
    await refresh_authority_snapshot()
    source = RedisOHLCSource(client)

    async def add_bar(tf: str, bar: list[float]) -> None:
      t, o, h, l, c, v = bar
      member = json.dumps({"t": int(t), "o": o, "h": h, "l": l, "c": c, "v": int(v)}, separators=(",", ":"))
      await client.zadd(f"bars:{symbol}:{tf}", {member: int(t)})

    # History before the start is loaded without events, as a restart backfill did.
    pending: dict[str, list[list[float]]] = {}
    for tf, rows in capture["timeframes"].items():
      if tf not in SECONDS:
        continue
      for bar in rows:
        if bar[0] + SECONDS[tf] <= start:
          await add_bar(tf, bar)
      pending[tf] = [bar for bar in rows if start < bar[0] + SECONDS[tf] <= end]
    by_close = {tf: {int(bar[0]) + SECONDS[tf]: bar for bar in rows} for tf, rows in pending.items()}

    matches: dict[str, dict] = {}
    plans: list[dict] = []
    last_plan_id = "0-0"

    async def harvest() -> None:
      nonlocal last_plan_id
      now = dt.datetime.now(dt.timezone.utc).timestamp()
      for match in deserialize_matches(await client.get(strategy_matches_key(symbol))):
        if match.match_id not in matches:
          matches[match.match_id] = {"seen_at": int(now), **match_row(match)}
      for event_id, fields in await client.xrange("execution:trade_plans", min=f"({last_plan_id}"):
        last_plan_id = event_id
        plans.append({"published_at": int(now), **json.loads(fields["payload"] if "payload" in fields else next(iter(fields.values())))})

    simulated = start

    async def spot(price: float, at: int) -> None:
      nonlocal simulated
      clock.move_to(utc(at))
      if at > simulated:
        await client.eval(AGE_TTLS, 0, int((at - simulated) * 1000))
        simulated = at
      await client.set(
        f"price:{symbol}:spot",
        # The capture's bars are BID bars (the broker's trendbars): a bar price is the bid, the ask is one spread above it.
        json.dumps({"bid": round(price, 2), "ask": round(price + SPREAD, 2), "ts": at}),
      )

    done = 0
    for bar in pending["M1"]:
      opened = int(bar[0])
      clock.move_to(utc(opened))
      await refresh_authority_snapshot()
      for offset, price in ticks(bar):
        await spot(price, opened + offset)
        try:
          await zone_execution_cutover._evaluate_spot_zone_event(
            client, symbol=symbol, event_ts=str(opened + offset), last_spot_eval_monotonic={},
          )
        except Exception:
          logging.getLogger("par1").exception("spot evaluation failed at %s", opened + offset)
        await harvest()
      closed_at = opened + 60
      await spot(bar[4], closed_at)
      await refresh_authority_snapshot()  # authority_watch_loop: without it the snapshot goes stale and fences publication
      closing = [(tf, by_close[tf][closed_at]) for tf in ("H1", "M15", "M5", "M1") if closed_at in by_close.get(tf, {})]
      for tf, row in closing:
        await add_bar(tf, row)
      for tf, row in reversed(closing):  # M1 first, then M5: the fast lane is never behind the scanner
        await dispatch_closed_bar(f"{symbol}:{tf}:{int(row[0])}", client=client, source=source)
        await harvest()
      done += 1
      if done % 1000 == 0:
        print(f"{utc(closed_at):%m-%d %H:%M} bars={done} matches={len(matches)} plans={len(plans)}", flush=True)

    metrics = {}
    async for key in client.scan_iter("auto_trade:*"):
      if await client.type(key) == "hash" and ("metric" in key or "gate" in key or "reject" in key):
        metrics[key] = await client.hgetall(key)

  with open(args.out, "w", encoding="utf-8") as handle:
    json.dump({"matches": list(matches.values()), "plans": plans, "metrics": metrics, "telegram": sent}, handle, indent=1)
  print(f"done matches={len(matches)} plans={len(plans)} telegram={dict(sent)}")


def match_row(match) -> dict:  # noqa: ANN001
  names = (
    "match_id", "strategy", "strategy_mode", "direction", "source_tf", "issued_at", "expires_at", "entry_low",
    "entry_high", "key_level", "confluence", "tier", "atr", "structure_swing", "targets_pips", "reasons", "tags",
    "structural_kind", "structural_timeframe", "htf_bias", "reaction_type",
  )
  return {name: getattr(match, name, None) for name in names}


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--capture", required=True)
  parser.add_argument("--out", required=True)
  parser.add_argument("--start", default="2026-09-18T00:00", help="UTC; bars before it only warm the windows")
  parser.add_argument("--end", default="2026-09-26T00:00")
  parser.add_argument("--log", default=None, help="write the service log here")
  args = parser.parse_args()
  if os.environ.get("APEXVOID_CONFIG_FILE") is None:
    sys.exit("set APEXVOID_CONFIG_FILE to the September configuration")
  logging.basicConfig(
    filename=args.log, filemode="w", level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
  )
  asyncio.run(run(args))


if __name__ == "__main__":
  main()
