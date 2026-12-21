#!/usr/bin/env python3
"""PR-PAR1b: the TradePlans the Algo Bot would have built from the Go analysis's opportunities, offline.

``cmd/replay -capture ... -envelopes-out`` writes what the Go strategies *detect*. The September Python side published TradePlans, after admission, activation and
the plan builder. Comparing the two stages is unfair: the live Go path then applies the opportunity policy (F1 60-minute reaction freshness), the XAU zone ladder, the
50-70 pip stop envelope and RC-1 (which can widen, refine or refuse a stop), none of which are in the raw envelope. This script runs those, with the production code, so
that plans are compared with plans.

It opens no database, no Redis server and no socket: Redis is ``fakeredis`` (in memory), Postgres is not touched, Telegram is not imported by the path.

What runs, unchanged, from the Algo Bot checkout it is started in (run it at current master, in the ``algo-bot`` image):
  * ``analysis_client.models.parse_analysis_event``         the envelope contract
  * ``GoOpportunityPolicy.on_creation``                      containment, freshness, ``build_strategy_match``, setup creation, match store
  * ``bar_event_dispatcher.dispatch_closed_bar`` -> ``worker._handle_event``, once for every closed M1 bar (the live wake-up):
      admission + activation (``_admit_strategy_intent_for_cycle``), execution-intent arbitration, ``_publish_trade_plan_v8``:
      reaction freshness (F1), ``evaluate_execution_policy`` (zone ladder, stop envelope, RC-1 ``risk_capped_entry``), thesis / entry-zone claims,
      ``build_trade_plan_from_strategy_match``.
  * the wall clock is the simulated clock (``time_machine``), so killzone/session gating, TTLs and the freshness rules see the time of the bar.

Quote: from the capture's M1 bars. Bars are bid bars: bid = the bar's close at the minute close, ask = bid + 0.30 (``SPREAD``).

Stubbed dependencies (each one named here, justified in the PR):
  1. Redis -> fakeredis. Same commands, same Lua; TTLs run on the simulated clock.
  2. Postgres -> nothing. ``analysis_opportunities`` is answered "active" for every envelope (the engine only exported live ones); ``analysis_shadow_decisions``
     rows are collected in memory; ``record_plan_snapshot`` is collected in memory (it is the plan's audit record, not a gate).
  3. The Go opposing-barrier book (``analysis:zone_book:XAU``) is published EMPTY, fresh at every bar: a capture holds no zone book, so the execution-time
     "opposing structure ahead" recheck never fires here. The Python side had no such recheck at 7a66207 for a published plan either. It is the one gate this study
     does not reproduce.
  4. News calendar -> no event (the September replay of the Python side had none either).
  5. Executor snapshot (account equity 10 000, no open group) and the Go arbitration topic (none in a capture) are synthetic. Sizing does not enter the comparison:
     R is stop-relative.
  6. No exposure state: no open position, no pending order, no same-direction or opposite-separation fence is ever present, because nothing here fills. The Python
     replay of the same week has none either (it too only publishes plans), so the two sides are treated alike; the live column (par1_study.py --db-url) is where
     exposure showed.

Configuration: the Algo Bot reads ``APEXVOID_CONFIG_FILE``. For this study it must be the ansible-rendered production configuration as of the study (the
``config-compiler`` output, rendered the way production renders it), never the demo file. The script prints the file's sha256 and refuses to start without the
variable. (``--selftest`` alone uses config/apexvoid.demo.yml.)

Output (JSONL, ``--out``): one row per Go TradePlan, ``kind: "plan"``, the TradePlan V8 as published (``created_at`` = the simulated publication time, ``expires_at``,
``entry`` zone and legs, ``stop.price``, ``analysis.strategy`` / ``direction`` / ``reasons`` / ``tags`` / ``confluence``) plus ``go_strategy`` (the Go id),
``go_opportunity_id``, ``opportunity_created_at`` and the admission figures; one row per Go opportunity that never became a plan, ``kind: "refusal"``, with the reason code.

    cd algo-bot
    APEXVOID_CONFIG_FILE=<ansible-rendered production apexvoid.yml> python scripts/par1_go_plans.py \\
        --capture xau.json --envelopes go.jsonl --out go-plans.jsonl
    python scripts/par1_go_plans.py --selftest
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import logging
import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

SECONDS = {"M1": 60, "M5": 300, "M15": 900, "H1": 3600}
SPREAD = 0.30
SYMBOL = "XAU"
DIGITS = 2  # price digits of the quote; --symbol sets SYMBOL, SPREAD and DIGITS for another instrument (PR-REG1)
SYMBOL_DIGITS = {"XAU": 2, "EURUSD": 5, "GBPUSD": 5, "USDJPY": 3, "GBPJPY": 3}
EQUITY = 10_000.0
TERMINAL = {"expired", "invalidated", "cancelled", "failed"}


def utc(seconds: float) -> dt.datetime:
  return dt.datetime.fromtimestamp(seconds, dt.timezone.utc)


def sha256_of(path: str) -> str:
  return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class OfflineRepository:
  """The two reads/writes ``GoOpportunityPolicy.on_creation`` makes on Postgres, answered in memory."""

  def __init__(self) -> None:
    self.decisions: list[dict[str, Any]] = []

  async def opportunity_state(self, opportunity_id: str) -> str:
    return "active"

  async def record_shadow_decision(self, *, opportunity_id, event_id, outcome, reason, missing_fields=(), details=None, mode="go") -> None:  # noqa: ANN001
    self.decisions.append({"opportunity_id": opportunity_id, "outcome": outcome, "reason": reason, "details": details or {}})


def arrival_of(payload: dict[str, Any]) -> int:
  """The engine publishes a confirmed observation when its bar has closed: created_at is the bar's open."""
  return int(payload["created_at"]) + SECONDS.get(str(payload.get("timeframe") or "M5").upper(), 300)


async def replay(capture: dict, envelope_lines: list[str], start: int, end: int, log_path: str | None = None) -> tuple[list[dict], list[dict]]:
  import fakeredis.aioredis as fake_aioredis
  import time_machine

  from unittest import mock

  with time_machine.travel(utc(start), tick=False) as clock:
    from app.analysis_client.models import parse_analysis_event
    from app.autotrade import worker
    from app.autotrade.confirmed_entry import TERMINAL_OUTCOMES
    from app.autotrade.bar_event_dispatcher import dispatch_closed_bar
    from app.autotrade.go_opportunity_policy import GoOpportunityPolicy
    from app.autotrade.multi_match import deserialize_matches, strategy_matches_key
    from app.autotrade.setup_lifecycle import load_setup
    from app.core.config import runtime_config
    from app.marketdata.ohlc import RedisOHLCSource

    if not runtime_config.auto_algo.enabled or not runtime_config.auto_algo.strategy_match_enabled:
      sys.exit("the configuration has auto_algo disabled: this is not the production configuration")

    client = fake_aioredis.FakeRedis(decode_responses=True)
    repository = OfflineRepository()
    policy = GoOpportunityPolicy(repository, client_factory=lambda: client, clock=lambda: dt.datetime.now(dt.timezone.utc).timestamp())
    source = RedisOHLCSource(client)

    snapshots: dict[str, dict] = {}
    last_reason: dict[str, dict] = {}

    async def no_news(symbol, now):  # noqa: ANN001
      return None

    async def keep_snapshot(snapshot):  # noqa: ANN001
      snapshots[str(snapshot.get("plan_id"))] = snapshot
      return True

    real_outcome, real_rejected = worker.record_route_outcome, worker._record_v8_build_rejected

    def note(match, reason: str, stage: str, status: str, retained: bool) -> None:  # noqa: ANN001
      last_reason[str(match.match_id)] = {"reason": reason, "stage": stage, "status": status, "retained": retained, "at": int(dt.datetime.now(dt.timezone.utc).timestamp())}

    async def spy_outcome(client_, match, *args, **kwargs):  # noqa: ANN001
      if kwargs.get("reason_code") and kwargs.get("status") != "candidate_published":
        note(match, str(kwargs["reason_code"]), str(kwargs.get("stage")), str(kwargs.get("status")), bool(kwargs.get("retained")))
      return await real_outcome(client_, match, *args, **kwargs)

    async def spy_rejected(client_, symbol, match, code, *args, **kwargs):  # noqa: ANN001
      note(match, str(code), "build", "blocked", False)
      return await real_rejected(client_, symbol, match, code, *args, **kwargs)

    real_transition = worker.transition_setup

    async def spy_transition(client_, setup_id, state, *args, **kwargs):  # noqa: ANN001
      code = str(kwargs.get("reason_code") or "")
      if code in TERMINAL_OUTCOMES:  # PR-Q2: how a setup on the CHoCH entry ended
        last_reason[str(setup_id)] = {"reason": code, "stage": "choch", "at": int(dt.datetime.now(dt.timezone.utc).timestamp())}
      return await real_transition(client_, setup_id, state, *args, **kwargs)

    patches = [
      mock.patch.object(worker, "transition_setup", spy_transition),
      mock.patch.object(worker, "_news_guard_hit", no_news),
      mock.patch.object(worker, "record_plan_snapshot", keep_snapshot),
      mock.patch.object(worker, "record_route_outcome", spy_outcome),
      mock.patch.object(worker, "_record_v8_build_rejected", spy_rejected),
    ]
    for patch in patches:
      patch.start()

    try:
      events = []
      for line in envelope_lines:
        if not line.strip():
          continue
        raw = json.loads(line)
        events.append((arrival_of(raw["payload"]), raw["payload"]["id"], line, raw["payload"]))
      events.sort(key=lambda e: (e[0], e[1]))
      by_tf = {tf: sorted(rows, key=lambda r: r[0]) for tf, rows in capture["timeframes"].items() if tf in SECONDS}
      closing: dict[int, list[tuple[str, list[float]]]] = {}
      for tf, rows in by_tf.items():
        for row in rows:
          closing.setdefault(int(row[0]) + SECONDS[tf], []).append((tf, row))

      async def add_bar(tf: str, row: list[float]) -> None:
        t, o, h, l, c, v = (list(row) + [0])[:6]
        member = json.dumps({"t": int(t), "o": o, "h": h, "l": l, "c": c, "v": int(v)}, separators=(",", ":"))
        await client.zadd(f"bars:{SYMBOL}:{tf}", {member: int(t)})
        await client.zremrangebyrank(f"bars:{SYMBOL}:{tf}", 0, -2001)

      for at in sorted(k for k in closing if k <= start):
        for tf, row in closing[at]:
          await add_bar(tf, row)

      plans: list[dict] = []
      refusals: list[dict] = []
      seen_plan_id = "0-0"
      live: dict[str, dict] = {}  # match_id -> payload, until published / terminal / expired
      published: set[str] = set()
      pending_events = list(events)
      m1_closes = sorted(k for k in closing if start < k <= end and any(tf == "M1" for tf, _ in closing[k]))
      done = 0

      def refuse(payload: dict, reason: str, stage: str, at: int, **extra: Any) -> None:
        refusals.append({"kind": "refusal", "go_opportunity_id": payload["id"], "go_strategy": payload["strategy"], "direction": payload["direction"],
                         "opportunity_created_at": int(payload["created_at"]), "at": int(at), "reason": reason, "stage": stage, **extra})

      for closed_at in m1_closes:
        clock.move_to(utc(closed_at))
        m1 = next(row for tf, row in closing[closed_at] if tf == "M1")
        bid = float(m1[4])
        await client.set(f"price:{SYMBOL}:spot", json.dumps({"bid": round(bid, DIGITS), "ask": round(bid + SPREAD, DIGITS), "ts": closed_at}), ex=3600)
        for tf, row in closing[closed_at]:
          await add_bar(tf, row)
        for symbol in SYMBOL_DIGITS:  # an FX plan fails closed unless every symbol that shares a currency has a fresh (empty) executor snapshot (PR-REG1)
          await client.set(f"auto_trade:executor_snapshot:{symbol}", json.dumps({"account_equity": EQUITY, "updated_at": closed_at, "group_ids": [], "ready": True}))
        await client.set(f"analysis:zone_book:{SYMBOL}", json.dumps({"symbol": SYMBOL, "generated_at": closed_at, "barriers": []}))

        while pending_events and pending_events[0][0] <= closed_at:
          _, opportunity_id, line, payload = pending_events.pop(0)
          if int(payload["expires_at"]) <= closed_at:
            refuse(payload, "expired_before_arrival", "replay", closed_at)
            continue
          event = parse_analysis_event("analysis.opportunity.v1", line)
          before = len(repository.decisions)
          try:
            outcome = await policy.on_creation(event, SimpleNamespace(disposition="created", opportunity_id=opportunity_id))
          except Exception as exc:  # noqa: BLE001 - one malformed envelope must not end the study; it is a refusal with its own code
            logging.getLogger("par1").exception("adapter failed for %s", opportunity_id)
            refuse(payload, f"adapter_exception:{type(exc).__name__}", "adapter", closed_at)
            continue
          if outcome != "match_written":
            reasons = [d["reason"] for d in repository.decisions[before:]] or [outcome]
            refuse(payload, reasons[-1], "adapter", closed_at, outcome=outcome)
            continue
          live[f"go_{opportunity_id}"] = payload

        if live:
          try:
            await dispatch_closed_bar(f"{SYMBOL}:M1:{closed_at - 60}", client=client, source=source)
          except Exception:  # noqa: BLE001
            logging.getLogger("par1").exception("cycle failed at %s", closed_at)
          for event_id, fields in await client.xrange("execution:trade_plans", min=f"({seen_plan_id}"):
            seen_plan_id = event_id
            plan = json.loads(fields["payload"] if "payload" in fields else next(iter(fields.values())))
            match_id = str(plan.get("setup_id"))
            payload = live.get(match_id)
            if payload is None:
              continue
            published.add(match_id)
            snapshot = snapshots.get(str(plan.get("plan_id")), {})
            plans.append({
              **plan, "kind": "plan", "go_strategy": payload["strategy"], "go_opportunity_id": payload["id"],
              "opportunity_created_at": int(payload["created_at"]), "plan_created_at": plan.get("created_at"), "created_at": closed_at,
              "technical_invalidation": snapshot.get("technical_invalidation"), "technical_stop_pips": snapshot.get("technical_stop_pips"),
              "final_stop_pips": snapshot.get("final_stop_pips"), "stop_adjustment": snapshot.get("stop_adjustment"), "admission": snapshot.get("admission"),
            })
            live.pop(match_id, None)
          for match_id, payload in list(live.items()):
            record = await load_setup(client, match_id)
            state = getattr(record, "state", None)
            if state in TERMINAL or int(payload["expires_at"]) <= closed_at:
              reason = (last_reason.get(match_id) or {}).get("reason")
              if state in TERMINAL and not reason:
                reason = f"setup_{state}"
              refuse(payload, reason or "never_executable", (last_reason.get(match_id) or {}).get("stage", "cycle"), closed_at, setup_state=state)
              live.pop(match_id)
        done += 1
        if done % 2000 == 0:
          print(f"{utc(closed_at):%m-%d %H:%M} bars={done} plans={len(plans)} refusals={len(refusals)} live={len(live)}", flush=True)

      for match_id, payload in live.items():
        info = last_reason.get(match_id) or {}
        refuse(payload, info.get("reason") or "never_executable", info.get("stage", "cycle"), end, setup_state="open_at_end")
      for _, opportunity_id, _, payload in pending_events:
        refuse(payload, "after_last_bar", "replay", end)
    finally:
      for patch in patches:
        patch.stop()
  return plans, refusals


def write_rows(path: str, rows: list[dict]) -> None:
  with open(path, "w", encoding="utf-8") as handle:
    for row in sorted(rows, key=lambda r: (r.get("created_at") or r.get("at") or 0, r.get("go_opportunity_id", ""))):
      handle.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")


def summary(plans: list[dict], refusals: list[dict]) -> str:
  per = Counter(p["go_strategy"] for p in plans)
  why = Counter((r["go_strategy"], r["reason"]) for r in refusals)
  lines = [f"go plans={len(plans)} refusals={len(refusals)}"]
  lines += [f"  plan    {name:20s} {n}" for name, n in per.most_common()]
  lines += [f"  refused {name:20s} {reason:44s} {n}" for (name, reason), n in why.most_common(25)]
  return "\n".join(lines)


def synthetic_capture(first: int, last: int, price: float) -> dict:
  """Flat bars around ``price``, M1 with its M5/M15/H1 aggregates: enough for the cycle's frame loads."""
  m1 = [[t, price, price + 0.3, price - 0.3, price, 1] for t in range(first - first % 3600 - 3 * 3600, last, 60)]
  frames = {"M1": m1}
  for tf, size in (("M5", 300), ("M15", 900), ("H1", 3600)):
    rows: dict[int, list[float]] = {}
    for t, o, h, l, c, v in m1:
      key = t - t % size
      row = rows.setdefault(key, [key, o, h, l, c, 0])
      row[2], row[3], row[4], row[5] = max(row[2], h), min(row[3], l), c, row[5] + v
    frames[tf] = [r for k, r in sorted(rows.items()) if k + size <= last]
  return {"symbol": SYMBOL, "timeframes": frames}


def selftest() -> None:
  fixture = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "f1_stale_fills_xau_2026-12-08.json"
  trade = next(t for t in json.loads(fixture.read_text(encoding="utf-8"))["trades"] if t["strategy"] == "FVG" and t["direction"] == "BUY")
  envelope = trade["envelope"]
  payload = envelope["payload"]
  middle = (payload["entry"]["low"] + payload["entry"]["high"]) / 2
  arrival = arrival_of(payload)
  capture = synthetic_capture(arrival - 7200, arrival + 3 * 3600, round(middle, 2))
  line = json.dumps(envelope)

  async def both() -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    inside = await replay(capture, [line], arrival - 600, arrival + 2 * 3600)
    stale = synthetic_capture(arrival - 7200, arrival + 4 * 3600, payload["entry"]["high"] + 40)
    outside = await replay(stale, [line], arrival - 600, arrival + 4 * 3600)
    return (*inside, *outside)

  plans, refusals, plans_far, refusals_far = asyncio.run(both())
  assert len(plans) == 1 and not refusals, (plans, refusals)
  plan = plans[0]
  assert plan["go_strategy"] == payload["strategy"] and plan["go_opportunity_id"] == payload["id"]
  assert plan["created_at"] >= arrival and plan["entry"]["expires_at"] <= arrival + 3600, "F1: the entry window is capped at 60 minutes from the confirmation close"
  # the plan builder widened this structural stop to the instrument's envelope: the plan carries the widened stop, not the envelope's invalidation
  assert plan["stop"]["source"] == "go_invalidation_widened" and float(plan["stop"]["price"]) < float(payload["invalidation"]["price"]), plan["stop"]
  # a quote that never comes back to the zone is a refusal with a reason, not a silent drop
  assert not plans_far and refusals_far and refusals_far[0]["reason"] == "waiting_retest_entry_zone", refusals_far
  source = Path(__file__).read_text(encoding="utf-8")
  banned = [w for w in ("asyncpg", "psycopg", "redis.asyncio", "socket", "urllib", "requests", "subprocess", "aiokafka")
            if any(l.strip().startswith(("import " + w, "from " + w)) for l in source.splitlines())]
  assert not banned, f"offline script imports {banned}"
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--capture")
  parser.add_argument("--envelopes", help="cmd/replay -envelopes-out")
  parser.add_argument("--out")
  parser.add_argument("--start", default="2026-09-21", help="UTC; bars before it only warm the frames")
  parser.add_argument("--end", default="2026-09-26")
  parser.add_argument("--log")
  parser.add_argument("--symbol", default="XAU", choices=sorted(SYMBOL_DIGITS))
  parser.add_argument("--spread", type=float, help="ask minus bid, in price units; required for a symbol other than XAU")
  args = parser.parse_args()
  root = Path(__file__).resolve().parents[1]
  sys.path.insert(0, str(root))
  global SYMBOL, SPREAD, DIGITS
  if args.symbol != "XAU" and args.spread is None:
    sys.exit("--spread is required for a symbol other than XAU")
  SYMBOL, DIGITS, SPREAD = args.symbol, SYMBOL_DIGITS[args.symbol], SPREAD if args.spread is None else args.spread
  if args.selftest:
    os.environ.setdefault("APEXVOID_CONFIG_FILE", str(root.parent / "config" / "apexvoid.demo.yml"))
    selftest()
    return
  if not all((args.capture, args.envelopes, args.out)):
    sys.exit("--capture, --envelopes and --out are required")
  config = os.environ.get("APEXVOID_CONFIG_FILE")
  if not config:
    sys.exit("set APEXVOID_CONFIG_FILE to the ansible-rendered production configuration")
  print(f"config {config} sha256 {sha256_of(config)}")
  logging.basicConfig(filename=args.log, filemode="w", level=logging.INFO if args.log else logging.WARNING, format="%(asctime)s %(levelname)s %(name)s %(message)s")
  day = lambda value: int(dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc).timestamp())
  capture = json.loads(Path(args.capture).read_text(encoding="utf-8"))
  lines = Path(args.envelopes).read_text(encoding="utf-8").splitlines()
  plans, refusals = asyncio.run(replay(capture, lines, day(args.start), day(args.end)))
  write_rows(args.out, plans + refusals)
  print(summary(plans, refusals))


if __name__ == "__main__":
  main()
