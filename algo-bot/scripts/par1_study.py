#!/usr/bin/env python3
"""PR-PAR1: why does the Go analysis trade worse than the September Python analysis did? Read-only study.

The two sides are compared at the same stage, plans with plans, and both are put next to what really happened:

  Python   TradePlans published by the September code (commit 7a66207, ``par1_python_replay.py``): after admission, activation and the plan builder.
  Go       TradePlans the current Algo Bot builds from the Go envelopes (``par1_go_plans.py``): the same stages, the production code of current master:
           opportunity policy, F1 60-minute reaction freshness, XAU zone ladder, 50-70 pip stop envelope, RC-1. A refusal is a row with its reason code.
  Live     what the account actually did: ``--deals``, the broker's own deals and orders (``ctrader-feed --export-deals``, a file that stays out of the
           repository; one account, or the run fails). The books start on 29 Sep, so ``--db-url`` cannot supply September: it only feeds the replay
           faithfulness check and the shadow decisions there.

The simulation below is the simple one (first touch of the entry band). ``par1_calibrate.py`` (PAR1c) is the comparison under the executor model that was
calibrated on the broker's deals; prefer it.

It reads files and, with ``--db-url`` only, selects from the database inside a read-only transaction. It writes only under ``--out`` (and runs ``cmd/replay`` for the
setup PNGs when ``--replay-bin`` is given). It touches no strategy, configuration, execution path, schema or live service.

Configuration provenance (each file's sha256 is printed in the report header):
  --config-python  the ansible-rendered production configuration as of 25 Sep 2026 (``ansible-library``, last commit on or before that day, rendered as production does)
  --config-go      current ansible-rendered production configuration, ``config-compiler`` output (what ``cmd/replay -config`` read)
  --config-algo    the same, as ``APEXVOID_CONFIG_FILE`` of the Algo Bot plan path (``par1_go_plans.py``)

Both sides get the same forward simulation on M1 (bars are bid bars; a buy fills at the ask, a sell at the bid, so the spread is a cost in R):
  entry    the first touch of the entry band before the setup's own entry window ends (a second view caps both sides at 30 minutes alike)
  stop     the published plan's stop (``plan.stop.price``), widened or refined by the plan builder as published; R is the distance from the fill to it
  exits    ladder 1R-4R 40/20/20/20, stop to break-even after TP1; scalps 1R 50%, break-even, 2R
  costs    $0.30 spread per trade; a bar that reaches both stop and target counts as the stop
A target cannot fill on the entry bar. A position still open at the last bar is closed there.
Scalp: the Go side is decided by ``app/autotrade/strategy_catalog.py`` (``is_scalp``); the Python side by the name rule ``"Scalp" in name`` or ``strategy_mode == "scalp_m1"``.

  python par1_study.py --selftest
  python par1_study.py --capture xau.json --python python.json --go-plans go-plans.jsonl --go go.jsonl --refusals refusals.jsonl \\
      --config-python py.yml --config-go go.yml --config-algo algo.yml --db-url "$READONLY_URL" --replay-bin ./replay --out /tmp/par1
Order of the report: totals, per strategy, matched pairs, ten largest |ΔR|, Key Level flip retests, detection-level counts, Go refusals by reason.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import datetime as dt
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

SPREAD = 0.30
PIP = 0.1
MATCH_SECONDS = 30 * 60
CAPPED_EXPIRY = 30 * 60
FAITHFUL_MIN = 0.70
LADDER = ((1, 0.4), (2, 0.2), (3, 0.2), (4, 0.2))
SCALP = ((1, 0.5), (2, 0.5))
SETTLED = "broker_deal"

# Python strategy name (``analysis.strategy`` at 7a66207) -> the Go strategy that owns the same idea.
NAMES = {
  "Key Level": "key_level",
  "Confluence Zone": "confluence_zone",
  "Demand Zone Reaction": "demand",
  "Supply Zone Reaction": "supply",
  "Order Block": "order_block",
  "FVG": "fvg",
  "iFVG": "ifvg",
  "CRT": "crt",
  "Flip Zone": "flip_zone",
  "Trendline": "trendline",
  "Break & Retest": "break_retest",
  "Impulse Pullback Scalp": "impulse_pullback",
  # The nearest Go idea, not the same detector: a continuation after a pullback in the trend direction.
  "Trend Pullback": "impulse_pullback",
  # The Go range scalp is the successor of the range-edge family; the Python range names below all fed it.
  "Range Edge Scalp": "range_scalp",
  "Range Sweep Scalp": "range_scalp",
  "Range Box Scalp": "range_scalp",
  "One-Sided Range Reaction": "range_scalp",
  "Chop Zone Reaction": "range_scalp",
}
# Names that Go splits by direction: BUY is ``demand``, SELL is ``supply``.
DIRECTION_SPLIT = {"Supply Demand", "Zone Reaction", "Demand Zone", "Supply Zone"}
# Python strategies with no Go counterpart (Go purged them, never had them, or the Python name is retired). They are compared as setups of their own, with no pair.
NO_GO_EQUIVALENT = {
  "Session Level", "Momentum Ride", "Box Breakout", "Snap-Back", "Fade Scalp", "Breakout Retest Scalp", "Momentum Chase Scalp",
  "Liquidity Sweep", "Breakout Continuation", "Mapped Zone Reaction", "Golden Fibo",
}


class UnmappedName(ValueError):
  pass


@dataclass
class Setup:
  side: str
  strategy: str  # the name on its own side
  family: str  # the Go strategy id it is compared under
  direction: str
  created: int
  expires: int
  low: float
  high: float
  stop: float
  scalp: bool
  stars: float | None = None
  evidence: list[str] = field(default_factory=list)
  key: str = ""
  opportunity: str = ""  # the Go opportunity id behind a Go plan


@dataclass
class Trade:
  filled: bool = False
  entry: float = 0.0
  net_r: float = 0.0
  outcome: str = "not_filled"
  filled_at: int = 0


def family_of(strategy: str, direction: str) -> str:
  if strategy in DIRECTION_SPLIT:
    return "demand" if direction == "BUY" else "supply"
  if strategy in NAMES:
    return NAMES[strategy]
  if strategy in NO_GO_EQUIVALENT:
    return "no_go:" + re.sub(r"[^a-z0-9]+", "_", strategy.lower()).strip("_")
  raise UnmappedName(strategy)


def check_names(names: Counter) -> None:
  """Every Python strategy name seen must be mapped or declared to have no Go equivalent. A made-up bucket would hide a real difference."""
  unmapped = sorted(n for n in names if n not in NAMES and n not in DIRECTION_SPLIT and n not in NO_GO_EQUIVALENT)
  if unmapped:
    raise SystemExit(f"unmapped Python strategy names {unmapped}: add each to NAMES (with its Go id) or to NO_GO_EQUIVALENT in par1_study.py")


def catalog_scalp(name: str) -> bool:
  """``is_scalp`` of the strategy catalog, for the canonical strategy name a Go plan carries in ``analysis.strategy``."""
  global _CATALOG
  if _CATALOG is None:
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    os.environ.setdefault("APEXVOID_CONFIG_FILE", str(root.parent / "config" / "apexvoid.demo.yml"))
    from app.autotrade.strategy_catalog import lookup_profile

    _CATALOG = lookup_profile
  profile = _CATALOG(name)
  if profile is None:
    raise SystemExit(f"Go plan strategy {name!r} is not in app/autotrade/strategy_catalog.py")
  return bool(profile.is_scalp)


_CATALOG = None


def simulate(setup: Setup, bars: list[list[float]], expiry_cap: int | None = None) -> Trade:
  sign = 1 if setup.direction == "BUY" else -1
  expires = setup.expires if expiry_cap is None else min(setup.expires, setup.created + expiry_cap)
  trade = Trade()
  remaining, stop, risk, booked = [], setup.stop, 0.0, 0.0
  for t, o, h, l, c, *_ in bars:
    if t < setup.created:
      continue
    adverse, favourable = (l, h) if sign > 0 else (h, l)
    if not trade.filled:
      if t >= expires:
        break
      shallow = setup.high if sign > 0 else setup.low
      if (adverse - shallow) * sign > 0:
        continue
      fill = shallow if (o - shallow) * sign > 0 else o
      if (fill - setup.stop) * sign <= 0:
        trade.outcome = "gapped_through_stop"
        return trade
      trade.filled, trade.entry, trade.filled_at = True, fill, int(t)
      risk = abs(fill - setup.stop)
      remaining = [(fill + sign * r * risk, weight) for r, weight in (SCALP if setup.scalp else LADDER)]
      if (adverse - stop) * sign <= 0:
        trade.net_r, trade.outcome = -1.0 - SPREAD / risk, "stop"
        return trade
      continue
    if (adverse - stop) * sign <= 0:
      left = sum(weight for _, weight in remaining)
      booked += left * (stop - trade.entry) * sign / risk
      trade.outcome = "break_even" if stop == trade.entry else "stop"
      remaining = []
    else:
      while remaining and (favourable - remaining[0][0]) * sign >= 0:
        price, weight = remaining.pop(0)
        booked += weight * (price - trade.entry) * sign / risk
        stop = trade.entry
      if not remaining:
        trade.outcome = "all_targets"
    if not remaining:
      trade.net_r = booked - SPREAD / risk
      return trade
  if trade.filled:
    left = sum(weight for _, weight in remaining)
    booked += left * (bars[-1][4] - trade.entry) * sign / risk
    trade.net_r, trade.outcome = booked - SPREAD / risk, "open_at_end"
  return trade


def plan_band(plan: dict) -> tuple[float, float]:
  entry = plan["entry"]
  if entry.get("zone_low") is not None:
    return float(entry["zone_low"]), float(entry["zone_high"])
  prices = [float(leg["price"]) for leg in entry["legs"]]
  return min(prices), max(prices)


def python_setups(data: dict) -> list[Setup]:
  matches = {m["match_id"]: m for m in data["matches"]}
  out = []
  for plan in data["plans"]:
    analysis = plan["analysis"]
    match = matches.get(plan.get("setup_id")) or {}
    if match:
      low, high = float(match["entry_low"]), float(match["entry_high"])
    else:
      low, high = plan_band(plan)
    name, direction = analysis["strategy"], analysis["direction"]
    out.append(Setup(
      side="python", strategy=name, family=family_of(name, direction), direction=direction,
      created=int(plan["created_at"]), expires=int(plan["expires_at"]), low=low, high=high,
      stop=float(plan["stop"]["price"]),
      scalp="Scalp" in name or match.get("strategy_mode") == "scalp_m1",
      stars=analysis.get("confluence"), evidence=list(analysis.get("reasons") or []) + list(analysis.get("tags") or []),
      key=str(plan.get("thesis_id") or plan["plan_id"]),
    ))
  return out


def python_match_setups(data: dict) -> list[Setup]:
  """Detection level: what the September scanner stored as a StrategyMatch, before any plan."""
  out = []
  for m in data["matches"]:
    name, direction = m["strategy"], m["direction"]
    out.append(Setup(
      side="python", strategy=name, family=family_of(name, direction), direction=direction, created=int(m["issued_at"]),
      expires=int(m["expires_at"] or m["issued_at"]), low=float(m["entry_low"]), high=float(m["entry_high"]), stop=0.0,
      scalp="Scalp" in name or m.get("strategy_mode") == "scalp_m1", key=str(m["match_id"]),
    ))
  return out


def go_plan_rows(lines: list[str]) -> tuple[list[dict], list[dict]]:
  rows = [json.loads(line) for line in lines if line.strip()]
  return [r for r in rows if r.get("kind") == "plan"], [r for r in rows if r.get("kind") == "refusal"]


def go_plan_setups(plans: list[dict]) -> list[Setup]:
  """The Go side at the plan stage: the published band, the published stop (as the plan builder widened or refined it) and the entry window the plan carries."""
  out = []
  for plan in plans:
    analysis = plan["analysis"]
    low, high = plan_band(plan)
    windows = [int(plan["expires_at"])] + ([int(plan["entry"]["expires_at"])] if plan["entry"].get("expires_at") else [])
    out.append(Setup(
      side="go", strategy=plan["go_strategy"], family=plan["go_strategy"], direction=analysis["direction"], created=int(plan["created_at"]),
      expires=min(windows), low=low, high=high, stop=float(plan["stop"]["price"]), scalp=catalog_scalp(analysis["strategy"]),
      stars=analysis.get("confluence"), evidence=list(analysis.get("reasons") or []), key=str(plan.get("plan_id")),
      opportunity=str(plan.get("go_opportunity_id") or ""),
    ))
  return out


def go_envelope_setups(lines: list[str]) -> list[Setup]:
  """Detection level only: the raw envelope's band and structural invalidation. Never simulated."""
  out = []
  for line in lines:
    if not line.strip():
      continue
    p = json.loads(line)["payload"]
    confluence = (p.get("technical_context") or {}).get("confluence") or {}
    out.append(Setup(
      side="go", strategy=p["strategy"], family=p["strategy"], direction=p["direction"],
      created=int(p["created_at"]), expires=int(p["expires_at"]), low=float(p["entry"]["low"]),
      high=float(p["entry"]["high"]), stop=float(p["invalidation"]["price"]), scalp=False,
      stars=confluence.get("selected_stars"), evidence=[e["code"] for e in p.get("evidence") or []], key=p["id"], opportunity=p["id"],
    ))
  return out


def match(python: list[Setup], go: list[Setup]) -> list[tuple[int, int]]:
  """One-to-one: same direction, overlapping bands, created within 30 minutes; the closest in time pair first."""
  candidates = sorted(
    (abs(p.created - g.created), 0 if p.family == g.family else 1, i, j)
    for i, p in enumerate(python)
    for j, g in enumerate(go)
    if p.direction == g.direction and p.low <= g.high and g.low <= p.high and abs(p.created - g.created) <= MATCH_SECONDS
  )
  used_p, used_g, pairs = set(), set(), []
  for _, _, i, j in candidates:
    if i not in used_p and j not in used_g:
      used_p.add(i)
      used_g.add(j)
      pairs.append((i, j))
  return pairs


def median(values: list[float], digits: int = 1) -> float:
  return round(sorted(values)[len(values) // 2], digits) if values else 0.0


def totals(setups: list[Setup], trades: list[Trade]) -> dict:
  filled = [t for t in trades if t.filled]
  net = sum(t.net_r for t in filled)
  risks = sorted(abs(t.entry - s.stop) / PIP for s, t in zip(setups, trades) if t.filled)
  return {
    "setups": len(setups),
    "trades": len(filled),
    "win_rate": round(100 * sum(t.net_r > 0 for t in filled) / len(filled), 1) if filled else 0.0,
    "net_r": round(net, 2),
    "expectancy_r": round(net / len(filled), 3) if filled else 0.0,
    "median_stop_pips": round(risks[len(risks) // 2], 1) if risks else 0.0,
  }


def table(header: list[str], rows: list[list]) -> str:
  lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
  lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
  return "\n".join(lines)


def stamp(seconds: int) -> str:
  return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).strftime("%d %H:%M")


# ---------------------------------------------------------------------------------------------------------------------------- the live column

def live_summary(rows: list[dict]) -> dict:
  """The reality check. Only rows booked from the broker's deals are settled; everything else is shown as an estimate and never counted in R."""
  unattributed = [r for r in rows if str(r["group_id"]).startswith("unattributed:")]
  attributed = [r for r in rows if not str(r["group_id"]).startswith("unattributed:")]
  settled = [r for r in attributed if r.get("exit_source") == SETTLED and r.get("net_r") is not None]
  estimated = [r for r in attributed if r not in settled]
  net = sum(float(r["net_r"]) for r in settled)
  risks = sorted(float(r["risk_pips"]) for r in settled if r.get("risk_pips"))
  return {
    "settled": settled, "estimated": estimated, "unattributed": unattributed,
    "totals": {
      "setups": len(attributed), "trades": len(settled),
      "win_rate": round(100 * sum(float(r["net_r"]) > 0 for r in settled) / len(settled), 1) if settled else 0.0,
      "net_r": round(net, 2), "expectancy_r": round(net / len(settled), 3) if settled else 0.0,
      "median_stop_pips": round(risks[len(risks) // 2], 1) if risks else 0.0,
    },
    "net_usd": round(sum(float(r["net_usd"]) for r in settled if r.get("net_usd") is not None), 2),
    "estimated_by_source": Counter(str(r.get("exit_source")) for r in estimated),
  }


def broker_live(plans: list[dict], start: int, end: int) -> dict:
  """The live column from the broker's deals: the auto XAU plans first filled in the window. R is money over money at risk on what filled."""
  rows = [p for p in plans if p["lane"] == "auto" and p["symbol_id"] == 41 and start <= p["opened"] < end]
  settled = [p for p in rows if p["r"] is not None]
  net = sum(p["r"] for p in settled)
  return {
    "totals": {
      "setups": len(rows), "trades": len(settled),
      "win_rate": round(100 * sum(p["r"] > 0 for p in settled) / len(settled), 1) if settled else 0.0,
      "net_r": round(net, 2), "expectancy_r": round(net / len(settled), 3) if settled else 0.0,
      "median_stop_pips": median([abs(p["entry"] - p["stop"]) / PIP for p in settled]),
    },
    "net_usd": round(sum(p["net"] for p in rows), 2),
  }


def live_vs_python(live_rows: list[dict], python: list[Setup], trades: list[Trade]) -> dict:
  """Each settled live trade to the simulated Python plan it should have been: the snapshot's band and time when the plan has one, else the fill inside the plan's window."""
  used, pairs, basis = set(), [], Counter()
  for row in sorted(live_rows, key=lambda r: r.get("admitted_at") or r.get("first_fill_at") or r["closed_at"]):
    best = None
    for i, setup in enumerate(python):
      if i in used or setup.direction != str(row.get("direction")).upper():
        continue
      if row.get("technical_entry_low") is not None and row.get("admitted_at"):
        if not (setup.low <= float(row["technical_entry_high"]) and float(row["technical_entry_low"]) <= setup.high):
          continue
        gap = abs(setup.created - int(row["admitted_at"]))
        kind = "snapshot"
        if gap > MATCH_SECONDS:
          continue
      else:
        fill = row.get("first_fill_at")
        if not fill or not (setup.created <= int(fill) <= setup.expires):
          continue
        gap, kind = abs(int(fill) - setup.created), "fill_window"
      if best is None or gap < best[0]:
        best = (gap, i, kind)
    if best is not None:
      used.add(best[1])
      pairs.append((row, best[1]))
      basis[best[2]] += 1
  diffs = [float(row["net_r"]) - trades[i].net_r for row, i in pairs if trades[i].filled and row.get("net_r") is not None and row.get("exit_source") == SETTLED]
  return {"matched": len(pairs), "of": len(live_rows), "basis": basis, "median_diff_r": round(sorted(diffs)[len(diffs) // 2], 3) if diffs else None, "diffs": len(diffs)}


def shadow_setups(opportunities: list[dict]) -> list[Setup]:
  out = []
  for row in opportunities:
    envelope = row["creation_envelope"]
    envelope = json.loads(envelope) if isinstance(envelope, str) else envelope
    p = envelope["payload"]
    out.append(Setup(
      side="live", strategy=p["strategy"], family=p["strategy"], direction=p["direction"], created=int(p["created_at"]),
      expires=int(p["expires_at"]), low=float(p["entry"]["low"]), high=float(p["entry"]["high"]), stop=0.0, scalp=False, key=row["opportunity_id"],
    ))
  return out


def faithfulness(shadow: list[Setup], replayed: list[Setup]) -> dict:
  """How much of what the September live Go shadow saw does the offline replay of the same bars reproduce?"""
  pairs = match(shadow, replayed)
  hit = Counter(shadow[i].strategy for i, _ in pairs)
  seen = Counter(s.strategy for s in shadow)
  return {"rate": len(pairs) / len(shadow) if shadow else None, "matched": len(pairs), "shadow": len(shadow), "replayed": len(replayed),
          "by_strategy": {k: (hit[k], seen[k]) for k in sorted(seen)}}


async def read_live(db_url: str, start: int, end: int) -> dict:
  """The only database access of the study: SELECTs, inside a read-only transaction, on a connection that is read-only by setting."""
  import asyncpg

  connection = await asyncpg.connect(db_url, server_settings={"default_transaction_read_only": "on", "application_name": "par1_study"})
  try:
    async with connection.transaction():
      await connection.execute("SET TRANSACTION READ ONLY")
      results = await connection.fetch(
        "SELECT r.group_id, r.setup_type, r.direction, r.closed_at, r.first_fill_at, r.net_r, r.net_usd, r.exit_source, r.risk_pips, "
        "s.strategy AS snapshot_strategy, s.admitted_at, s.technical_entry_low, s.technical_entry_high, s.final_stop_price "
        "FROM auto_trade_results r LEFT JOIN auto_trade_plan_snapshots s ON s.plan_id = r.group_id "
        "WHERE r.symbol = 'XAU' AND r.trade_stream = 'algo_auto' AND COALESCE(r.first_fill_at, r.closed_at) >= $1 AND COALESCE(r.first_fill_at, r.closed_at) < $2 "
        "ORDER BY COALESCE(r.first_fill_at, r.closed_at)", start, end,
      )
      opportunities = await connection.fetch(
        "SELECT opportunity_id, strategy, created_at, creation_envelope::text AS creation_envelope FROM analysis_opportunities "
        "WHERE symbol = 'XAU' AND created_at >= $1 AND created_at < $2 AND creation_envelope IS NOT NULL ORDER BY created_at", start, end,
      )
      decisions = await connection.fetch(
        "SELECT o.strategy, d.mode, d.outcome, d.reason, COUNT(*) AS n FROM analysis_shadow_decisions d "
        "JOIN analysis_opportunities o ON o.opportunity_id = d.opportunity_id "
        "WHERE o.symbol = 'XAU' AND o.created_at >= $1 AND o.created_at < $2 GROUP BY 1, 2, 3, 4 ORDER BY n DESC", start, end,
      )
  finally:
    await connection.close()
  return {"results": [dict(r) for r in results], "opportunities": [dict(r) for r in opportunities], "decisions": [dict(r) for r in decisions]}


# --------------------------------------------------------------------------------------------------------------------------------- PNGs

def render_pngs(replay_bin: str, capture: str, config: str, ids: list[str], out: Path) -> tuple[dict[str, str], str]:
  """``cmd/replay -capture ... -setup-png-dir <out>/png -opportunity-id <ids>``: the Go setups of the ten largest differences. Returns {id prefix: file name}."""
  import subprocess

  png = out / "png"
  command = [replay_bin, "-capture", capture, "-config", config, "-setup-png-dir", str(png), "-opportunity-id", ",".join(ids)]
  done = subprocess.run(command, capture_output=True, text=True, timeout=3600, check=False)
  if done.returncode != 0:
    return {}, f"cmd/replay failed ({done.returncode}): {done.stderr.strip()[-300:]}"
  files = {}
  for path in sorted(png.glob("*.png")) if png.exists() else []:
    for oid in ids:
      if path.stem.endswith(oid[:16]):
        files[oid] = path.name
  return files, ""


def png_command(replay_bin: str, capture: str, config: str, ids: list[str], out: Path) -> str:
  return f"{replay_bin or './replay'} -capture {capture or '<capture.json>'} -config {config or '<go config>'} -setup-png-dir {out / 'png'} -opportunity-id {','.join(ids)}"


# ------------------------------------------------------------------------------------------------------------------------------ the study

def refusals_near(refusals: list[dict], family: str, at: int) -> str:
  seen = Counter()
  for row in refusals:
    if row["strategy"] == family and at - MATCH_SECONDS <= row["at"] <= at + 5 * 60:
      seen[row["reason"]] += row["n"]
  return ", ".join(f"{reason}×{n}" for reason, n in seen.most_common(3)) or "none recorded"


def plan_refusals_near(refusals: list[dict], setup: Setup) -> str:
  seen = Counter(
    r["reason"] for r in refusals
    if r["go_strategy"] == setup.family and r["direction"] == setup.direction and abs(int(r["opportunity_created_at"]) - setup.created) <= MATCH_SECONDS
  )
  return ", ".join(f"{reason}×{n}" for reason, n in seen.most_common(3)) or "none recorded"


def flip_retest(setup: Setup, m5: list[list[float]], hours: int = 24, accept: int = 2) -> bool:
  """The level had changed sides: in the day before the setup, M5 closes accepted on the far side, then back beyond."""
  sign = 1 if setup.direction == "BUY" else -1
  far, near = (setup.low, setup.high) if sign > 0 else (setup.high, setup.low)
  run_far = run_near = 0
  was_far = flipped = False
  for t, _, _, _, close, *_ in m5:
    if t + 300 > setup.created or t < setup.created - hours * 3600:
      continue
    run_far = run_far + 1 if (close - far) * sign < 0 else 0
    run_near = run_near + 1 if (close - near) * sign > 0 else 0
    if run_far >= accept:
      was_far, flipped = True, False
    if was_far and run_near >= accept:
      flipped = True
  return flipped


def study(capture: dict, python: list[Setup], go: list[Setup], go_refusals: list[dict], refusals: list[dict], live: dict | None, start: int, end: int, cap: int | None):
  bars, m5 = capture["timeframes"]["M1"], capture["timeframes"]["M5"]
  bars = [bar for bar in bars if bar[0] < end]
  python = sorted((s for s in python if start <= s.created < end), key=lambda s: s.created)
  go = sorted((s for s in go if start <= s.created < end), key=lambda s: s.created)
  pt = [simulate(s, bars, cap) for s in python]
  gt = [simulate(s, bars, cap) for s in go]
  pairs = match(python, go)
  matched_p, matched_g = {i for i, _ in pairs}, {j for _, j in pairs}
  label = "both sides capped at %d min" % (cap // 60) if cap else "each side with its own entry window"
  sides = {"Python 7a66207 plans": totals(python, pt), "Go plans now": totals(go, gt)}
  if live is not None:
    sides["Live (settled)"] = live["totals"]
  keys = list(next(iter(sides.values())))
  report = {"totals": f"#### {label}\n\n" + table(["", *sides], [[k, *(sides[s][k] for s in sides)] for k in keys])}

  rows = defaultdict(lambda: {"m": 0, "mp": 0.0, "mg": 0.0, "p": 0, "pr": 0.0, "g": 0, "gr": 0.0})
  for i, j in pairs:
    r = rows[python[i].family]
    r["m"] += 1
    r["mp"] += pt[i].net_r
    r["mg"] += gt[j].net_r
  for i, s in enumerate(python):
    if i not in matched_p:
      rows[s.family]["p"] += 1
      rows[s.family]["pr"] += pt[i].net_r
  for j, s in enumerate(go):
    if j not in matched_g:
      rows[s.family]["g"] += 1
      rows[s.family]["gr"] += gt[j].net_r
  delta = {name: (r["mg"] + r["gr"]) - (r["mp"] + r["pr"]) for name, r in rows.items()}
  report["strategy"] = f"#### {label}\n\n" + table(
    ["strategy", "matched", "R py", "R go", "python-only", "R", "go-only", "R", "ΔR"],
    [[n, r["m"], f"{r['mp']:.2f}", f"{r['mg']:.2f}", r["p"], f"{r['pr']:.2f}", r["g"], f"{r['gr']:.2f}", f"{delta[n]:+.2f}"]
     for n, r in sorted(rows.items(), key=lambda item: delta[item[0]])],
  )

  entry_diff = [(go[j].low + go[j].high - python[i].low - python[i].high) / 2 / PIP for i, j in pairs]
  stop_diff = [abs(gt[j].entry - go[j].stop) / PIP - abs(pt[i].entry - python[i].stop) / PIP for i, j in pairs if pt[i].filled and gt[j].filled]
  cross = Counter((python[i].strategy, go[j].strategy) for i, j in pairs)
  report["pairs"] = (
    f"{len(pairs)} pairs. Median band middle, Go − Python: {median(entry_diff)} pips. Median stop distance, Go − Python: "
    f"{median(stop_diff)} pips (pairs both filled: {len(stop_diff)}). Net R over pairs: Python "
    f"{sum(pt[i].net_r for i, _ in pairs):.2f}, Go {sum(gt[j].net_r for _, j in pairs):.2f}.\n\n"
    + table(["python", "go", "pairs"], [[p, g, n] for (p, g), n in cross.most_common()])
  )

  cases = [(gt[j].net_r - pt[i].net_r, i, j) for i, j in pairs]
  cases += [(-pt[i].net_r, i, None) for i in range(len(python)) if i not in matched_p]
  cases += [(gt[j].net_r, None, j) for j in range(len(go)) if j not in matched_g]
  cases.sort(key=lambda c: (-abs(c[0]), c[1] if c[1] is not None else -1))
  detail = {"python": [asdict(s) | asdict(t) for s, t in zip(python, pt)], "go": [asdict(s) | asdict(t) for s, t in zip(go, gt)], "pairs": pairs}
  top = []
  for d, i, j in cases[:10]:
    p, g = (python[i] if i is not None else None), (go[j] if j is not None else None)
    top.append({"at": (p or g).created, "d": d, "python": (p, pt[i]) if p else None, "go": (g, gt[j]) if g else None,
                "refused": plan_refusals_near(go_refusals, p) + " · engine: " + refusals_near(refusals, p.family, p.created) if p is not None and g is None else "—"})

  flips = [i for i, s in enumerate(python) if s.family == "key_level" and flip_retest(s, m5)]
  where, flip_r = Counter(), Counter()
  for i in flips:
    partner = dict(pairs).get(i)
    name = go[partner].strategy if partner is not None else "no Go plan"
    where[name] += 1
    flip_r[name] += pt[i].net_r
  key_level = [i for i, s in enumerate(python) if s.family == "key_level"]
  text = (f"Python Key Level plans: {len(key_level)}; on a level that had flipped (M5, 24 h, 2 closes each side): "
          f"{len(flips)}, net {sum(pt[i].net_r for i in flips):+.2f}R. Where Go had them:\n\n"
          + table(["Go strategy", "count", "Python net R"], [[k, n, f"{flip_r[k]:+.2f}"] for k, n in where.most_common()]))
  if flips:
    none = [i for i in flips if dict(pairs).get(i) is None]
    reasons = Counter(plan_refusals_near(go_refusals, python[i]).split("×")[0] for i in none)
    text += "\n\nLeading Go refusal reason where Go had no plan: " + (", ".join(f"{k} ({n})" for k, n in reasons.most_common(4)) or "—") + "."
  report["flips"] = text
  return report, top, detail, delta


def describe(setup: Setup | None, trade: Trade | None, png: str | None = None) -> str:
  if setup is None:
    return "—"
  text = (f"{setup.strategy} {setup.direction} {setup.low:.2f}–{setup.high:.2f} stop {setup.stop:.2f} ★{setup.stars} "
          f"{trade.outcome} {trade.net_r:+.2f}R · {', '.join(setup.evidence[:4])}")
  return text + (f" · [{png}](png/{png})" if png else "")


def detection_level(python_matches: list[Setup], go_envelopes: list[Setup], start: int, end: int) -> str:
  py = sorted((s for s in python_matches if start <= s.created < end), key=lambda s: s.created)
  gs = sorted((s for s in go_envelopes if start <= s.created < end), key=lambda s: s.created)
  pairs = match(py, gs)
  mp, mg = {i for i, _ in pairs}, {j for _, j in pairs}
  rows: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0, 0, 0])
  for s in py:
    rows[s.family][0] += 1
  for s in gs:
    rows[s.family][1] += 1
  for i, j in pairs:
    rows[py[i].family][2] += 1
    rows[py[i].family][5] += py[i].family == gs[j].family
  for i, s in enumerate(py):
    if i not in mp:
      rows[s.family][3] += 1
  for j, s in enumerate(gs):
    if j not in mg:
      rows[s.family][4] += 1
  total = [sum(r[k] for r in rows.values()) for k in range(6)]
  return table(["strategy", "Python matches", "Go envelopes", "matched (same place and time)", "Python-only", "Go-only", "of the matched: same strategy"],
               [[n, *r] for n, r in sorted(rows.items())] + [["**all**", *total]])


def refusals_table(go_refusals: list[dict], go_plans: list[dict], decisions: list[dict] | None) -> str:
  by_strategy_plans = Counter(p["go_strategy"] for p in go_plans)
  by_strategy_refused = Counter(r["go_strategy"] for r in go_refusals)
  header = table(["Go strategy", "opportunities", "plans", "refused", "plan rate"],
                 [[s, by_strategy_plans[s] + by_strategy_refused[s], by_strategy_plans[s], by_strategy_refused[s],
                   f"{100 * by_strategy_plans[s] / max(1, by_strategy_plans[s] + by_strategy_refused[s]):.0f}%"]
                  for s in sorted(set(by_strategy_plans) | set(by_strategy_refused))])
  reasons = Counter((r["go_strategy"], r["stage"], r["reason"]) for r in go_refusals)
  detail = table(["Go strategy", "stage", "reason code", "n"], [[s, st, why, n] for (s, st, why), n in reasons.most_common(60)])
  text = header + "\n\n" + detail
  if decisions:
    text += "\n\nSeptember live shadow decisions (`analysis_shadow_decisions`, XAU, same window):\n\n" + table(
      ["strategy", "mode", "outcome", "reason", "n"], [[d["strategy"], d["mode"], d["outcome"], d["reason"], d["n"]] for d in decisions[:40]])
  return text


def sha256_line(label: str, path: str | None) -> str:
  if not path:
    return f"- {label}: not given"
  return f"- {label}: `{Path(path).name}` sha256 `{hashlib.sha256(Path(path).read_bytes()).hexdigest()}`"


def write_out(out: Path, name: str, text: str) -> None:
  out.mkdir(parents=True, exist_ok=True)
  (out / name).write_text(text, encoding="utf-8")


def selftest() -> None:
  setup = Setup("go", "demand", "demand", "BUY", 0, 600, 99.0, 100.0, 95.0, False)
  flat = [[0, 101, 101, 100.5, 101, 1]]
  assert simulate(setup, flat).filled is False
  # entry at 100 (R = 5), TP1 and TP2, then back to break-even: 0.4 + 0.4 - 0.3/5
  path = [[0, 101, 101, 100, 100, 1], [60, 100, 110, 100.5, 110, 1], [120, 110, 110, 100, 100, 1]]
  assert round(simulate(setup, path).net_r, 4) == round(0.8 - 0.06, 4)
  # one bar reaches stop and target: the stop
  both = [[0, 101, 101, 100, 100, 1], [60, 100, 120, 95, 100, 1]]
  assert round(simulate(setup, both).net_r, 4) == -1.06
  # nothing fills after expiry
  assert simulate(setup, [[600, 100, 100, 99, 99, 1]]).filled is False
  # a scalp banks half at 1R and half at 2R
  scalp = Setup("go", "range_scalp", "range_scalp", "SELL", 0, 600, 100.0, 101.0, 105.0, True)
  run = [[0, 99, 100, 99, 100, 1], [60, 100, 100, 90, 90, 1]]
  assert round(simulate(scalp, run).net_r, 4) == round(1.5 - 0.06, 4)
  other = Setup("python", "Supply Demand", family_of("Supply Demand", "BUY"), "BUY", 60, 660, 99.5, 100.5, 95.0, False)
  assert match([other], [setup]) == [(0, 0)] and other.family == "demand"

  # A Go plan whose stop the plan builder widened (envelope invalidation 95.0, published stop 94.0) is simulated at the published stop, from the plan.
  def go_plan(strategy: str, legacy: str, stop: float, invalidation: float, direction: str = "BUY") -> dict:
    return {
      "kind": "plan", "go_strategy": strategy, "go_opportunity_id": f"opp_{strategy}", "plan_id": f"v8:go_opp_{strategy}", "created_at": 0, "expires_at": 6000,
      "technical_invalidation": invalidation,
      "analysis": {"strategy": legacy, "direction": direction, "confluence": 2, "reasons": ["m5_x"]},
      "entry": {"zone_low": "99.0", "zone_high": "100.0", "legs": [{"price": "99.5"}], "expires_at": 600},
      "stop": {"price": str(stop), "source": "go_invalidation_widened"},
    }

  widened = go_plan_setups([go_plan("fvg", "FVG", 94.0, 95.0)])[0]
  assert widened.stop == 94.0 and widened.expires == 600 and widened.opportunity == "opp_fvg"
  bars = [[0, 101, 101, 100, 100, 1], [60, 100, 100.5, 94.5, 94.5, 1]]
  between = simulate(widened, bars)  # the bar's low 94.5 is under the envelope's 95.0 but above the published 94.0
  assert between.filled and between.outcome == "open_at_end", "a bar between the two stops must not stop the widened plan"
  assert simulate(widened, [[0, 101, 101, 100, 100, 1], [60, 100, 100, 93.5, 93.5, 1]]).outcome == "stop"
  assert round(simulate(widened, [[0, 101, 101, 100, 100, 1], [60, 100, 100, 93.5, 93.5, 1]]).net_r, 4) == round(-1 - 0.3 / 6, 4), "R is measured to the published stop"
  # Scalp comes from the strategy catalog on the Go side: impulse_retrace and range_scalp are scalps, a standard zone is not.
  retrace, ranged, zone = go_plan_setups([go_plan("impulse_retrace", "Impulse Retrace Scalp", 94.0, 94.0), go_plan("range_scalp", "Range Scalp", 94.0, 94.0),
                                         go_plan("fvg", "FVG", 94.0, 94.0)])
  assert retrace.scalp and ranged.scalp and not zone.scalp
  touch_1r = [[0, 101, 101, 100, 100, 1], [60, 100, 106, 100, 100, 1]]  # fill 100 against stop 94: 1R is 106; the rest comes back to the entry
  assert round(simulate(retrace, touch_1r).net_r, 4) == round(0.5 - 0.05, 4), "a scalp books half at 1R"
  assert round(simulate(zone, touch_1r).net_r, 4) == round(0.4 - 0.05, 4), "the standard ladder books 40% at 1R"

  # Every Python name must be mapped; a made-up bucket is refused.
  try:
    family_of("Mystery Strategy", "BUY")
    raise AssertionError("an unmapped name must raise")
  except UnmappedName:
    pass
  try:
    check_names(Counter({"Key Level": 3, "Mystery Strategy": 1}))
    raise AssertionError("an unmapped name must fail the run")
  except SystemExit as exc:
    assert "Mystery Strategy" in str(exc)
  check_names(Counter({name: 1 for name in (*NAMES, *DIRECTION_SPLIT, *NO_GO_EQUIVALENT)}))
  assert family_of("Break & Retest", "SELL") == "break_retest" and family_of("Impulse Pullback Scalp", "BUY") == "impulse_pullback"
  assert family_of("Momentum Ride", "BUY") == "no_go:momentum_ride" and family_of("Trend Pullback", "BUY") == "impulse_pullback"
  assert not set(NAMES) & NO_GO_EQUIVALENT and not DIRECTION_SPLIT & (set(NAMES) | NO_GO_EQUIVALENT)

  # The live column counts only the rows the broker's deals settled.
  def row(group: str, source, net_r, usd) -> dict:
    return {"group_id": group, "exit_source": source, "net_r": net_r, "net_usd": usd, "risk_pips": 50.0, "direction": "BUY", "closed_at": 1}

  summary = live_summary([
    row("g1", "broker_deal", 2.0, 40.0), row("g2", "broker_deal", -1.0, -20.0), row("g3", "estimated_quote", 5.0, None),
    row("g4", "estimated_stop", -1.0, None), row("g5", "runtime_reconcile", 3.0, None), row("g6", None, 7.0, None),
    row("unattributed:1", "broker_deal", 9.0, 90.0), row("g7", "broker_deal", None, None),
  ])
  assert summary["totals"]["trades"] == 2 and summary["totals"]["net_r"] == 1.0 and summary["totals"]["win_rate"] == 50.0
  assert summary["net_usd"] == 20.0 and len(summary["unattributed"]) == 1
  assert summary["estimated_by_source"] == Counter({"estimated_quote": 1, "estimated_stop": 1, "runtime_reconcile": 1, "None": 1, "broker_deal": 1})
  broker = [{"lane": "auto", "symbol_id": 41, "opened": 5, "r": 1.0, "entry": 100.0, "stop": 95.0, "net": 10.0},
            {"lane": "go", "symbol_id": 41, "opened": 5, "r": 9.0, "entry": 100.0, "stop": 95.0, "net": 90.0}]
  column = broker_live(broker, 0, 10)
  assert column["totals"]["trades"] == 1 and column["totals"]["net_r"] == 1.0 and column["net_usd"] == 10.0 and column["totals"]["median_stop_pips"] == 50.0
  assert faithfulness([setup], [Setup("go", "demand", "demand", "BUY", 100, 700, 99.5, 100.5, 95.0, False)])["rate"] == 1.0
  assert faithfulness([setup], [Setup("go", "demand", "demand", "SELL", 100, 700, 99.5, 100.5, 95.0, False)])["rate"] == 0.0

  # The source is the guard: files in, files out; the one database import is read-only and sits in one function.
  text = Path(__file__).read_text(encoding="utf-8")
  head = text.split("def selftest")[0]
  tree = ast.parse(text)

  def importers(module: str) -> list[str]:
    found = []
    for function in ast.walk(tree):
      if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
        for node in ast.walk(function):
          if (isinstance(node, ast.Import) and any(a.name.split(".")[0] == module for a in node.names)) or (
            isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == module
          ):
            found.append(function.name)
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and module in ast.dump(n)]
    assert not top, f"{module} is imported at module level"
    return found

  assert importers("asyncpg") == ["read_live"], "the only database import is the read-only connection in read_live"
  assert importers("subprocess") == ["render_pngs"]
  for forbidden in ("redis", "socket", "urllib", "requests", "aiokafka", "psycopg", "sqlalchemy"):
    assert not importers(forbidden), f"read-only study imports {forbidden}"
  reader = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "read_live")
  source = ast.get_source_segment(text, reader) or ""
  assert "SET TRANSACTION READ ONLY" in source and "connection.transaction()" in source and "default_transaction_read_only" in source
  # adjacent string literals are one constant in the syntax tree: each statement is checked whole
  statements = [n.value for n in ast.walk(reader) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("SELECT")]
  assert len(statements) == 3, statements
  writing = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|CREATE|ALTER|DROP|GRANT|REVOKE|COPY|VACUUM|REINDEX|INTO)\b", re.I)
  assert not any(writing.search(statement) for statement in statements), "a SELECT-only file"
  assert not re.search(r"\b(INSERT INTO|DELETE FROM|UPDATE \w+ SET|CREATE (TABLE|INDEX|VIEW)|ALTER TABLE|DROP TABLE|TRUNCATE TABLE)\b", head), "no write or DDL text in the file"
  assert len(re.findall(r"\.write_text\(|\.write_bytes\(|open\([^)]*[\"']w", head)) == 1, "the report is written in one place"
  print("selftest ok")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--capture")
  parser.add_argument("--python")
  parser.add_argument("--go-plans", help="par1_go_plans.py output: the Go side at the plan stage (main input)")
  parser.add_argument("--go", help="cmd/replay -envelopes-out: raw Go opportunities, for the detection-level table and the faithfulness check only")
  parser.add_argument("--refusals", help="cmd/replay -refusals-out (optional)")
  parser.add_argument("--deals", help="ctrader-feed --export-deals file: the live column (keep it out of the repository)")
  parser.add_argument("--db-url", help="optional read-only connection: the faithfulness check and shadow decisions (and the live column without --deals)")
  parser.add_argument("--config-python")
  parser.add_argument("--config-go")
  parser.add_argument("--config-algo")
  parser.add_argument("--replay-bin", help="the built cmd/replay: renders the setup PNGs of the ten largest differences")
  parser.add_argument("--out")
  parser.add_argument("--start", default="2026-09-21")
  parser.add_argument("--end", default="2026-09-26")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not all((args.capture, args.python, args.go_plans, args.out)):
    sys.exit("--capture, --python, --go-plans and --out are required")
  day = lambda value: int(dt.datetime.fromisoformat(value).replace(tzinfo=dt.timezone.utc).timestamp())
  start, end = day(args.start), day(args.end)
  capture = json.loads(Path(args.capture).read_text(encoding="utf-8"))
  python_data = json.loads(Path(args.python).read_text(encoding="utf-8"))
  names = Counter([p["analysis"]["strategy"] for p in python_data["plans"]] + [m["strategy"] for m in python_data["matches"]])
  check_names(names)
  python = python_setups(python_data)
  plans, go_refused = go_plan_rows(Path(args.go_plans).read_text(encoding="utf-8").splitlines())
  go = go_plan_setups(plans)
  envelopes = go_envelope_setups(Path(args.go).read_text(encoding="utf-8").splitlines()) if args.go else []
  engine_refusals = [json.loads(line) for line in Path(args.refusals).read_text(encoding="utf-8").splitlines()] if args.refusals else []
  live_data = asyncio.run(read_live(args.db_url, start, end)) if args.db_url else None
  if args.deals:
    import par1_broker

    deals = par1_broker.load(args.deals)
    print(f"accounts in the deals file: {deals['account_id']}; moneyDigits: {deals['money_digits']}", file=sys.stderr)
    live = broker_live(par1_broker.plans(deals), start, end)
  else:
    live = live_summary(live_data["results"]) if live_data else None

  out = Path(args.out)
  parts = []
  tops = {}
  details = {}
  deltas = {}
  for name, cap in (("own", None), ("capped", CAPPED_EXPIRY)):
    report, top, detail, delta = study(capture, python, go, go_refused, engine_refusals, live, start, end, cap)
    parts.append(report)
    tops[name], details[name], deltas[name] = top, detail, delta
    write_out(out, f"setups-{name}.json", json.dumps(detail))

  # The ten largest differences, own-expiry view: the Go setups get a PNG, the Python ones none (the Python analysis stored no image).
  top = tops["own"]
  ids = [t["go"][0].opportunity for t in top if t["go"] and t["go"][0].opportunity]
  png_files, png_note = {}, ""
  if ids and args.replay_bin and args.config_go:
    png_files, png_note = render_pngs(args.replay_bin, args.capture, args.config_go, ids, out)
  elif ids:
    png_note = "not rendered (--replay-bin and --config-go not given). Run: " + png_command(args.replay_bin or "", args.capture, args.config_go or "", ids, out)
  rows = []
  for t in top:
    p, g = t["python"], t["go"]
    oid = g[0].opportunity if g else ""
    rows.append([stamp(t["at"]), f"{t['d']:+.2f}", describe(*(p or (None, None))) + (" (no image: the Python analysis stored none)" if p else ""),
                 describe(*(g or (None, None)), png=png_files.get(oid)), t["refused"]])
  top_text = table(["Sep, UTC", "ΔR", "Python", "Go", "Go refusals near it (plan path · engine)"], rows) + ("\n\n" + png_note if png_note else "")

  header = ["# PAR1: Python 7a66207 vs Go now, plans with plans", "",
            f"Window {args.start} → {args.end} (UTC), XAU.", "", "Configuration (sha256):",
            sha256_line("Python era (ansible-rendered production, as of 25 Sep 2026)", args.config_python),
            sha256_line("Go analysis replay (current ansible-rendered production)", args.config_go),
            sha256_line("Algo Bot plan path (current ansible-rendered production)", args.config_algo), ""]
  lead = []
  checks = []
  if args.deals:
    t = live["totals"]
    lead.append(f"**Live, from the broker's deals: {t['trades']} auto XAU plans, win rate {t['win_rate']}%, net {t['net_r']:+.2f}R, "
                f"expectancy {t['expectancy_r']:+.3f}R, net ${live['net_usd']:+.2f}.** Account …{deals['account_id'] % 1000}, moneyDigits {deals['money_digits']}.")
  elif live is not None:
    t = live["totals"]
    lead.append(f"**Live, settled by the broker's deals (`exit_source = 'broker_deal'`): {t['trades']} trades, win rate {t['win_rate']}%, net {t['net_r']:+.2f}R, "
                f"expectancy {t['expectancy_r']:+.3f}R, net ${live['net_usd']:+.2f}.** Not yet settled (shown, never counted): "
                f"{sum(live['estimated_by_source'].values())} rows {dict(live['estimated_by_source'])}; unattributed positions: {len(live['unattributed'])}.")
  if live_data:
    if live_data["opportunities"] and envelopes:
      f = faithfulness(shadow_setups(live_data["opportunities"]), envelopes)
      rate = f["rate"] or 0.0
      checks.append(f"Replay faithfulness: {f['matched']} of {f['shadow']} September live shadow opportunities have a replayed Go opportunity (same direction, overlapping band, ≤30 min): "
                    f"**{100 * rate:.0f}%** ({f['replayed']} replayed).")
      if rate < FAITHFUL_MIN:
        lead.append(f"**WARNING: the offline Go replay reproduces only {100 * rate:.0f}% of what the live Go shadow saw (threshold {100 * FAITHFUL_MIN:.0f}%). "
                    "Every Go number below rests on a replay that is not faithful to production; read them as indicative.**")
    else:
      checks.append("Replay faithfulness: not run (needs --db-url with September `analysis_opportunities` and --go).")
  else:
    checks.append("Replay faithfulness check: not run (no --db-url).")
  if live is not None and not args.deals:
    with_live = live_vs_python(live["settled"] + live["estimated"], sorted(python, key=lambda s: s.created), [simulate(s, [b for b in capture["timeframes"]["M1"] if b[0] < end]) for s in sorted(python, key=lambda s: s.created)])
    checks.append(f"Live vs simulated Python: {with_live['matched']} of {with_live['of']} live trades matched a simulated Python plan ({dict(with_live['basis'])}); "
                  f"median R difference (live − simulated) {with_live['median_diff_r']}R over {with_live['diffs']} pairs.")
  elif live is None:
    checks.append("Live column: not run (no --deals or --db-url). Python and Go are compared with each other only.")
  scalp_rows = Counter((s.side, s.family, s.scalp) for s in [*python, *go] if s.scalp)
  checks.append("Setups classified as scalps (Python by name/mode, Go by the catalog): "
                + (", ".join(f"{side} {fam} ×{n}" for (side, fam, _), n in sorted(scalp_rows.items())) or "none"))
  mapping = table(["Python strategy name", "compared as (Go)", "plans + matches"],
                  [[n, "demand (BUY) / supply (SELL)" if n in DIRECTION_SPLIT else NAMES.get(n, "— no Go equivalent"), c] for n, c in sorted(names.items())])
  body = [*header, *lead, "", *checks, "", "## 1. Totals", "", parts[0]["totals"], "", parts[1]["totals"], "",
          "## 2. Per strategy (net R; ΔR = Go − Python)", "", parts[0]["strategy"], "", parts[1]["strategy"], "",
          "## 3. Matched pairs", "", parts[0]["pairs"], "",
          "## 4. Ten largest |ΔR| (each side's own entry window)", "", top_text, "",
          "## 5. Key Level: retests of a flipped level", "", parts[0]["flips"], "",
          "## 6. Detection level (no R): Python StrategyMatches vs Go envelopes", "",
          detection_level(python_match_setups(python_data), envelopes, start, end) if envelopes else "Not run: no --go envelopes given.", "",
          "## 7. Go refusals by reason", "", refusals_table(go_refused, plans, live_data["decisions"] if live_data else None), "",
          "## Name map", "", mapping, "", "No Go equivalent: " + ", ".join(sorted(NO_GO_EQUIVALENT)) + ".", ""]
  write_out(out, "report.md", "\n".join(body))
  print((out / "report.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
  main()
