#!/usr/bin/env python3
"""PR-FXR1: where do the Auto Algo strategies lose, on FX and on XAU? Read-only study of what the broker settled.

Inputs (files and, with ``--db-url``, read-only SELECTs; nothing is written but ``--out``):

  --deals     ``ctrader-feed --export-deals`` (PAR1c): the broker's own deals and orders, read by ``par1_broker.py``. One plan is all its legs' positions.
              Run the export in the XAU daily break (about 22:00-23:00 UTC); keep the file out of the repository.
  --capture   bid bars (``ctrader-feed --export-bars``), one file per symbol, repeatable: M1, M5, M15 and H1 from before the window to its end.
  --db-url    ``auto_trade_results`` of the ``algo_auto`` stream, joined to ``auto_trade_plan_snapshots`` (``plan_id = group_id``) and
              ``analysis_opportunities.creation_envelope`` (strategy, evidence, confirmation pattern, structure timeframe, zone, higher-timeframe direction),
              plus the calendar ``events``. A broker plan is joined to the books by its plan id (the client order id of the opening order, as in ``par1_broker``).

R is broker money over money at risk: ``net money / (money per price unit x volume x |fill - initial stop|)``, the plan's own initial stop, as ``par1_model`` defines it, with
commission, swap and the real exits in the money. A plan the books could not be joined to is counted and left out (its symbol and strategy are unknown).

Per strategy x symbol (FX first, then XAU): n, win rate, expectancy, net R and $, where the R is lost (exit path, stop placement, entry location, direction and context,
cost, confirmation), and for each strategy below 0R with at least 15 trades the factors that separate its losers from its winners (at least 10 trades on each side of a
split). The verdict names the change and the file and function that own it; it does not implement it.

  python fxr1_loss_attribution.py --selftest
  python fxr1_loss_attribution.py --deals deals.json --capture xau.json --capture eurusd.json --capture gbpusd.json --db-url "$READONLY_URL" --out /tmp/fxr1
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import datetime as dt
import json
import math
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import par1_broker  # noqa: E402

UTC = dt.timezone.utc
MIN_SIDE = 10  # a split needs this many trades on each side
MIN_LOSING_N = 15
NOISE_ATR_M15 = 0.8  # a stop closer than this many M15 ATRs sits inside the noise band
RECOVERY_SECONDS = 4 * 3600
NEWS_WINDOW = 1800  # seconds either side of a high-impact release
COST_SHARE_OF_WIN = 0.30
PIP = {"XAU": 0.1, "USDJPY": 0.01, "GBPJPY": 0.01}
CURRENCIES = {"XAU": ("USD",), "EURUSD": ("EUR", "USD"), "GBPUSD": ("GBP", "USD"), "USDJPY": ("USD", "JPY"), "GBPJPY": ("GBP", "JPY")}
FX_FIRST = {"XAU": 1}
GO_PACKAGE = {
  "key_level": "keylevel", "confluence_zone": "confluencezone", "order_block": "orderblock", "round_number": "roundnumber", "asia_range": "asiarange",
  "shock_retest": "shockretest", "flip_zone": "flipzone", "break_retest": "breakretest", "impulse_pullback": "impulsepullback", "range_scalp": "rangescalp",
  "htf_swing": "htfswing", "impulse_retrace": "impulseretrace",
}


def pip_of(symbol: str) -> float:
  return PIP.get(symbol.upper(), 0.0001)


def session_of(ts: float) -> str:
  hour = dt.datetime.fromtimestamp(ts, UTC).hour
  return "asia" if hour < 7 else "london" if hour < 12 else "ny" if hour < 20 else "late"


# ---------------------------------------------------------------------------------------------------------------------------------------- bars

def atr(bars: list[list[float]], before: float, n: int = 14) -> float | None:
  """Wilder ATR over the bars that closed before ``before`` (``[t, o, h, l, c, v]``, ``t`` the open time); None without ``n + 1`` of them."""
  seconds = (bars[1][0] - bars[0][0]) if len(bars) > 1 else 0
  last = next((i for i in range(len(bars) - 1, -1, -1) if bars[i][0] + seconds <= before), None)
  if last is None or last < n:
    return None
  first = max(1, last - 3 * n)
  ranges = [max(bars[i][2] - bars[i][3], abs(bars[i][2] - bars[i - 1][4]), abs(bars[i][3] - bars[i - 1][4])) for i in range(first, last + 1)]
  value = sum(ranges[:n]) / n
  for true_range in ranges[n:]:
    value = (value * (n - 1) + true_range) / n
  return value


def window(bars: list[list[float]], start: float, end: float) -> list[list[float]]:
  return [b for b in bars if start <= b[0] < end]


def excursion_r(direction: str, entry: float, stop_distance: float, m1: list[list[float]]) -> float | None:
  """The worst move against the position, in R, over the bars it was open."""
  if not m1 or stop_distance <= 0:
    return None
  worst = min(b[3] for b in m1) if direction == "BUY" else max(b[2] for b in m1)
  return max(0.0, (entry - worst) / stop_distance if direction == "BUY" else (worst - entry) / stop_distance)


def reached_after(direction: str, level: float, m1: list[list[float]], closed: float) -> bool:
  for b in window(m1, closed, closed + RECOVERY_SECONDS):
    if (b[2] >= level) if direction == "BUY" else (b[3] <= level):
      return True
  return False


def premium_discount(direction: str, fill: float, h1: list[list[float]], at: float) -> str | None:
  recent = [b for b in h1 if at - 24 * 3600 <= b[0] < at]
  if len(recent) < 6:
    return None
  low, high = min(b[3] for b in recent), max(b[2] for b in recent)
  if high <= low:
    return None
  position = (fill - low) / (high - low)
  return "favourable" if (position < 0.5) == (direction == "BUY") else "unfavourable"


def entry_location(direction: str, fill: float, low: float | None, high: float | None) -> str | None:
  if low is None or high is None or high <= low:
    return None
  depth = (high - fill) / (high - low) if direction == "BUY" else (fill - low) / (high - low)
  return "beyond" if depth < 0 else "shallow" if depth < 1 / 3 else "middle" if depth < 2 / 3 else "deep"


def trend_alignment(direction: str, higher: list[dict] | None) -> str | None:
  """With or against the higher timeframe: H4 when the engine has it, else H1 (the production feed delivers H1 only)."""
  for frame in ("H4", "H1"):
    for item in higher or ():
      if str(item.get("timeframe")).upper() == frame and item.get("direction") in ("BUY", "SELL"):
        return "with" if item["direction"] == direction else "against"
  return None


def near_news(at: float, symbol: str, events: list[tuple[float, str]]) -> bool:
  currencies = CURRENCIES.get(symbol.upper(), ("USD",))
  return any(abs(ts - at) <= NEWS_WINDOW and cur in currencies for ts, cur in events)


# ------------------------------------------------------------------------------------------------------------------------------------- one trade

@dataclass
class Trade:
  plan_id: str
  symbol: str
  strategy: str
  direction: str
  opened: float
  closed: float
  net_usd: float
  r: float | None
  path: str
  stop_pips: float | None = None
  stop_atr5: float | None = None
  stop_atr15: float | None = None
  mae_r: float | None = None
  noise_stop: str | None = None
  recovered: bool | None = None
  entry_location: str | None = None
  value_zone: str | None = None
  trend: str | None = None
  session: str = ""
  weekday: str = ""
  news: str | None = None
  pattern: str | None = None
  structure_tf: str | None = None
  version: str | None = None
  cost_usd: float = 0.0
  cost_r: float | None = None
  parts: dict = field(default_factory=dict)


PATHS = ("stop_before_tp1", "tp1_then_stop", "tp2_plus_then_stop", "all_targets", "closed_at_market")


def exit_path(plan: dict) -> str:
  """Full stop before TP1 / break-even after TP1 / TP2+ / all targets, from the broker's own closing orders (``par1_broker`` classified them)."""
  outcome = plan["outcome"]
  if outcome == "stop":
    return "stop_before_tp1"
  if outcome == "tp_then_stop":
    return "tp2_plus_then_stop" if plan.get("targets_booked", 1) >= 2 else "tp1_then_stop"
  return "all_targets" if outcome == "all_targets" else "closed_at_market"


def build_trade(plan: dict, book: dict, bars: dict[str, list[list[float]]], events: list[tuple[float, str]]) -> Trade:
  symbol, direction = book["symbol"].upper(), plan["direction"]
  pip = pip_of(symbol)
  envelope = book.get("envelope") or {}
  payload = (json.loads(envelope) if isinstance(envelope, str) else envelope).get("payload") or {}
  zone = payload.get("entry") or {}
  context = payload.get("technical_context") or {}
  risk_money = (plan["money_per_unit"] * plan["risked_units"]) if plan.get("money_per_unit") and plan.get("risked_units") else None
  net_r = plan["net"] / risk_money if risk_money else None
  fill = plan["entry"]
  stop = plan.get("stop")
  stop_distance = abs(fill - stop) if stop is not None else None
  trade = Trade(
    plan_id=plan["plan_id"], symbol=symbol, strategy=str(book.get("strategy") or "unknown"), direction=direction, opened=plan["opened"], closed=plan["closed"],
    net_usd=plan["net"], r=net_r, path=exit_path(plan), session=session_of(plan["opened"]),
    weekday=dt.datetime.fromtimestamp(plan["opened"], UTC).strftime("%a"), pattern=(context.get("confirmation") or {}).get("pattern"),
    structure_tf=payload.get("structure_timeframe"), version=book.get("config_fingerprint"),
  )
  trade.trend = trend_alignment(direction, context.get("higher_timeframes"))
  trade.entry_location = entry_location(direction, fill, zone.get("low"), zone.get("high"))
  trade.news = "news" if near_news(plan["opened"], symbol, events) else "quiet"
  if stop_distance:
    trade.stop_pips = stop_distance / pip
    a5, a15 = atr(bars.get("M5", []), plan["opened"]), atr(bars.get("M15", []), plan["opened"])
    trade.stop_atr5 = stop_distance / a5 if a5 else None
    trade.stop_atr15 = stop_distance / a15 if a15 else None
    m1 = window(bars.get("M1", []), plan["opened"], plan["closed"] + 60)
    trade.mae_r = excursion_r(direction, fill, stop_distance, m1)
    if trade.r is not None and trade.r < 0 and trade.path == "stop_before_tp1" and trade.stop_atr15 is not None:
      inside = trade.stop_atr15 < NOISE_ATR_M15
      trade.noise_stop = "inside_m15_noise" if inside else "outside_noise"
      tp1 = book.get("tp1") or (fill + (stop_distance if direction == "BUY" else -stop_distance))
      trade.recovered = reached_after(direction, float(tp1), bars.get("M1", []), plan["closed"]) if inside else None
  trade.value_zone = premium_discount(direction, fill, bars.get("H1", []), plan["opened"])
  unit = plan.get("money_per_unit") or 0.0
  spread_price = (book.get("spot_spread_pips") or 0.0) * pip
  slip_price = max(0.0, book.get("stop_slippage_pips") or 0.0) * pip
  volume = plan.get("volume") or 0
  trade.parts = {"commission": plan.get("commission", 0.0), "spread": spread_price * volume * unit, "slippage": slip_price * volume * unit}
  trade.cost_usd = sum(trade.parts.values())
  trade.cost_r = trade.cost_usd / risk_money if risk_money else None
  return trade


# ------------------------------------------------------------------------------------------------------------------------------------ the report

def mean(values) -> float:
  values = list(values)
  return sum(values) / len(values) if values else 0.0


def summarize(trades: list[Trade]) -> dict:
  rs = [t.r for t in trades if t.r is not None]
  wins = [t for t in trades if t.net_usd > 0]
  cost = mean(t.cost_usd for t in trades)
  win_money = mean(t.net_usd for t in wins)
  return {
    "n": len(trades), "win_rate": round(100 * len(wins) / len(trades), 1) if trades else 0.0, "expectancy": round(mean(rs), 3), "net_r": round(sum(rs), 2),
    "net_usd": round(sum(t.net_usd for t in trades), 2), "cost_usd": round(cost, 2), "avg_win_usd": round(win_money, 2),
    "cost_r": round(mean(t.cost_r for t in trades if t.cost_r is not None), 3),
    "gross_edge_r": round(mean(rs) + mean(t.cost_r for t in trades if t.cost_r is not None), 3),
  }


FACTORS = ("trend", "session", "weekday", "news", "entry_location", "value_zone", "pattern", "noise_stop", "structure_tf")


def separating_factors(trades: list[Trade], top: int = 3) -> list[dict]:
  """The categorical splits (value against the rest) with at least ``MIN_SIDE`` trades on each side, by how far apart their mean R is. One value per factor."""
  scored = [t for t in trades if t.r is not None]
  found = []
  for factor in FACTORS:
    best = None
    for value in {getattr(t, factor) for t in scored if getattr(t, factor) is not None}:
      inside = [t.r for t in scored if getattr(t, factor) == value]
      outside = [t.r for t in scored if getattr(t, factor) != value]
      if len(inside) < MIN_SIDE or len(outside) < MIN_SIDE:
        continue
      gap = mean(inside) - mean(outside)
      if best is None or abs(gap) > abs(best["gap"]):
        best = {"factor": factor, "value": value, "n": len(inside), "mean_r": round(mean(inside), 3), "rest_n": len(outside), "rest_mean_r": round(mean(outside), 3), "gap": gap}
    if best:
      found.append(best)
  return sorted(found, key=lambda f: -abs(f["gap"]))[:top]


# What each separating factor asks for, and where to look for the code that owns it. ``patterns`` are matched against Go function names of the strategy's package
# (then ``strategyutil``); ``algo`` is the Algo Bot owner when the rule is not the strategy's.
CHANGES = {
  "noise_stop": ("widen the stop's noise buffer", r"reactionAnchoredInvalidation|[Ii]nvalidation|[Ss]topBudget|[Ss]topPips", None),
  "entry_location": ("move the entry location of the band", r"deepEntryPips|entryPlan|EntryPlan|[Ee]ntryLocation", None),
  "pattern": ("require or drop this confirmation pattern", r"evaluateConfirmation|confirmReaction|[Cc]onfirmation", None),
  "trend": ("filter or re-weight the higher-timeframe direction", r"[Hh]igherTimeframe|htfBias|[Bb]ias", ("algo-bot/app/autotrade/go_opportunity_policy.py", "build_strategy_match")),
  "session": ("filter this session", None, ("algo-bot/app/autotrade/killzone.py", "classify_killzone")),
  "weekday": ("filter this weekday", None, ("algo-bot/app/autotrade/killzone.py", "classify_killzone")),
  "news": ("widen the news-hour guard", None, ("algo-bot/app/autotrade/worker.py", "_news_guard_hit")),
  "value_zone": ("add a premium/discount condition", r"entryPlan|EntryPlan|[Pp]remium|[Dd]iscount", None),
  "structure_tf": ("restrict the structure timeframe", r"[Ss]tructureTimeframe|structure_timeframes|[Ff]rames", None),
}
COST_CHANGE = ("add a session or spread filter, or enter on limits", ("algo-bot/app/autotrade/execution_policy.py", "evaluate_execution_policy"))


def locate(repo: Path | None, strategy: str, pattern: str | None, algo: tuple[str, str] | None) -> str:
  """``path:Function`` of the first function matching ``pattern`` in the strategy's Go package, else in ``strategyutil``; else the Algo Bot owner; else the package."""
  package = GO_PACKAGE.get(strategy, strategy.replace("_", ""))
  if repo is not None and pattern:
    for directory in (repo / "analysis-engine" / "internal" / "strategy" / package, repo / "analysis-engine" / "internal" / "strategyutil"):
      for path in sorted(directory.glob("*.go")) if directory.is_dir() else ():
        if path.name.endswith("_test.go"):
          continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
          found = re.match(r"func (?:\([^)]*\) )?(\w+)", line)
          if found and re.search(pattern, found.group(1)):
            return f"{path.relative_to(repo)}:{found.group(1)}"
  if algo:
    return f"{algo[0]}:{algo[1]}"
  return f"analysis-engine/internal/strategy/{package}/ (function not located: no repository given or no match)"


def verdict(strategy: str, symbol: str, factors: list[dict], cost_problem: bool, repo: Path | None) -> str:
  if cost_problem:
    change, owner = COST_CHANGE
    return f"{symbol} {strategy}: a cost problem, not a technique problem: {change} -> {owner[0]}:{owner[1]}"
  if not factors:
    return f"{symbol} {strategy}: no split with {MIN_SIDE}+ trades on each side explains the losses yet; keep collecting settled trades (no change named)"
  top = factors[0]
  change, pattern, algo = CHANGES[top["factor"]]
  where = locate(repo, strategy, pattern, algo)
  return (f"{symbol} {strategy}: {top['factor']}={top['value']} is {top['n']} trades at {top['mean_r']:+.2f}R against {top['rest_n']} at {top['rest_mean_r']:+.2f}R "
          f"-> {change} -> {where}")


def table(header: list[str], rows: list[list]) -> str:
  return "\n".join(["| " + " | ".join(header) + " |", "|" + "---|" * len(header)] + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows])


def build_report(trades: list[Trade], unjoined: int, broker_plans: int, repo: Path | None, header: list[str]) -> str:
  groups: dict[tuple[str, str], list[Trade]] = defaultdict(list)
  for trade in trades:
    groups[(trade.symbol, trade.strategy)].append(trade)
  order = sorted(groups, key=lambda key: (FX_FIRST.get(key[0], 0), sum(t.r or 0 for t in groups[key])))
  summaries = {key: summarize(groups[key]) for key in order}
  lines = [*header, f"Broker plans in the window: {broker_plans}; joined to the books: {len(trades)}; **could not be joined: {unjoined}** (left out).", "",
           "## Every strategy x symbol, FX first then XAU, by net R", ""]
  lines.append(table(["symbol", "strategy", "n", "win %", "expectancy R", "net R", "net $", "cost $/trade", "avg win $"],
                     [[k[0], k[1], s["n"], s["win_rate"], f"{s['expectancy']:+.3f}", f"{s['net_r']:+.2f}", f"{s['net_usd']:+.2f}", s["cost_usd"], s["avg_win_usd"]]
                      for k, s in summaries.items()]))
  flags, verdicts = [], []
  by_symbol: dict[str, list[Trade]] = defaultdict(list)
  for trade in trades:
    by_symbol[trade.symbol].append(trade)
  lines += ["", "## Cost per symbol", ""]
  rows = []
  for symbol, items in sorted(by_symbol.items(), key=lambda kv: (FX_FIRST.get(kv[0], 0), kv[0])):
    s = summarize(items)
    over = s["avg_win_usd"] > 0 and s["cost_usd"] > COST_SHARE_OF_WIN * s["avg_win_usd"]
    bigger = symbol != "XAU" and s["cost_r"] > s["gross_edge_r"]  # the question is asked of FX
    rows.append([symbol, s["n"], s["cost_usd"], s["avg_win_usd"], f"{100 * s['cost_usd'] / s['avg_win_usd']:.0f}%" if s["avg_win_usd"] else "n/a", s["cost_r"], s["gross_edge_r"],
                 "COST PROBLEM" if over else "", "cost > gross edge" if bigger else ""])
    if over:
      flags.append(symbol)
  lines.append(table(["symbol", "n", "cost $/trade", "avg win $", "cost / avg win", "cost R/trade", "gross edge R/trade", f"> {int(100 * COST_SHARE_OF_WIN)}% of a win", "FX: cost alone vs edge"], rows))
  lines += ["", "Cost = commission + spread at fill + stop slippage; gross edge = expectancy + cost. A flagged symbol is a cost problem (session or spread filter, limit entries), not a technique problem.", ""]
  for key in order:
    symbol, strategy = key
    items = groups[key]
    s = summaries[key]
    lines += [f"## {symbol} {strategy}: n {s['n']}, {s['win_rate']}% wins, {s['expectancy']:+.3f}R, net {s['net_r']:+.2f}R / ${s['net_usd']:+.2f}", ""]
    lost = sum(-(t.r or 0) for t in items if (t.r or 0) < 0) or 1.0
    path_rows = []
    for path in PATHS:
      sub = [t for t in items if t.path == path]
      if sub:
        path_rows.append([path, len(sub), f"{mean(t.r for t in sub if t.r is not None):+.2f}", f"{100 * sum(-(t.r or 0) for t in sub if (t.r or 0) < 0) / lost:.0f}%"])
    lines += ["Exit path:", "", table(["path", "n", "mean R", "share of R lost"], path_rows), ""]
    stops = [t for t in items if t.stop_pips]
    winners = [t for t in items if (t.r or 0) > 0 and t.mae_r is not None]
    noise = [t for t in items if t.noise_stop == "inside_m15_noise"]
    lines.append(f"Stop: median {sorted(t.stop_pips for t in stops)[len(stops) // 2]:.1f} pips, median {median_of(t.stop_atr5 for t in stops):.2f} M5 ATR, "
                 f"{median_of(t.stop_atr15 for t in stops):.2f} M15 ATR; winners' median MAE {median_of(t.mae_r for t in winners):.2f}R of the stop; "
                 f"{len(noise)} losers stopped inside the M15 noise band (< {NOISE_ATR_M15} ATR), {sum(1 for t in noise if t.recovered)} of them reached TP1 within 4 h." if stops else "Stop: not measurable (no stop or bars).")
    for factor, label in (("entry_location", "Entry location"), ("value_zone", "H1 premium/discount"), ("trend", "H1/H4 trend"), ("session", "Session (UTC)"),
                          ("news", "News"), ("weekday", "Day"), ("pattern", "Confirmation pattern")):
      counts = Counter(getattr(t, factor) for t in items if getattr(t, factor) is not None)
      cells = [f"{value} {counts[value]} ({mean(t.r for t in items if getattr(t, factor) == value and t.r is not None):+.2f}R)" for value in sorted(counts)]
      lines.append(f"{label}: " + ("; ".join(cells) if cells else "n/a"))
    lines.append(f"Cost: {s['cost_usd']} $/trade = {s['cost_r']} R/trade against a gross edge of {s['gross_edge_r']:+.3f} R/trade.")
    lines.append("")
    if s["net_r"] < 0 and s["n"] >= MIN_LOSING_N:
      factors = separating_factors(items)
      lines += ["What separates its losers from its winners:", "", table(["factor", "value", "n", "mean R", "rest n", "rest mean R"],
                [[f["factor"], f["value"], f["n"], f["mean_r"], f["rest_n"], f["rest_mean_r"]] for f in factors]) if factors else f"No split has {MIN_SIDE}+ trades on each side.", ""]
      verdicts.append(verdict(strategy, symbol, factors, symbol in flags, repo))
  lines += ["## Verdicts (names the fix, implements nothing: each becomes its own PR)", ""]
  lines += [f"- {v}" for v in verdicts] or ["- no strategy x symbol is below 0R with at least 15 trades"]
  lines += [f"- {symbol}: cost per trade exceeds {int(100 * COST_SHARE_OF_WIN)}% of the average win: a cost problem, not a technique problem" for symbol in flags]
  return "\n".join(lines) + "\n"


def median_of(values) -> float:
  values = sorted(v for v in values if v is not None and not math.isnan(v))
  return values[len(values) // 2] if values else 0.0


# --------------------------------------------------------------------------------------------------------------------------------- database

async def read_books(db_url: str, start: int, end: int) -> dict:
  """The only database access of the study: SELECTs, inside a read-only transaction, on a connection that is read-only by setting."""
  import asyncpg

  connection = await asyncpg.connect(db_url, server_settings={"default_transaction_read_only": "on", "application_name": "fxr1_loss_attribution"})
  try:
    async with connection.transaction():
      await connection.execute("SET TRANSACTION READ ONLY")
      books = await connection.fetch(
        "SELECT r.group_id, r.symbol, r.closed_at, r.net_r, r.net_usd, r.exit_source, r.stop_slippage_pips, r.commission_usd, o.strategy, "
        "s.spot_spread_pips, s.config_fingerprint, s.technical_targets_pips::text AS targets, s.plan::text AS plan, o.creation_envelope::text AS envelope "
        "FROM auto_trade_results r LEFT JOIN auto_trade_plan_snapshots s ON s.plan_id = r.group_id "
        "LEFT JOIN analysis_opportunities o ON o.opportunity_id = s.opportunity_id "
        "WHERE r.trade_stream = 'algo_auto' AND r.closed_at >= $1 AND r.closed_at < $2 AND r.group_id NOT LIKE 'unattributed:%'", start, end,
      )
      events = await connection.fetch(
        "SELECT ts_utc, currency FROM events WHERE ts_utc >= $1 AND ts_utc < $2 AND impact = 'High'", start - 3600, end + 3600,
      )
  finally:
    await connection.close()
  return {"books": [dict(r) for r in books], "events": [(int(r["ts_utc"]), str(r["currency"])) for r in events]}


def first_target(plan_json: str | None) -> float | None:
  try:
    targets = (json.loads(plan_json or "{}").get("targets") or [])
    return float(targets[0]["price"]) if targets else None
  except (ValueError, KeyError, TypeError, IndexError):
    return None


def assemble(broker_plans: list[dict], books: list[dict], bars_by_symbol: dict[str, dict], events: list[tuple[float, str]]) -> tuple[list[Trade], int]:
  by_id = {row["group_id"]: row for row in books}
  trades, unjoined = [], 0
  for plan in broker_plans:
    if plan["lane"] not in ("go", "auto"):
      continue
    book = by_id.get(plan["plan_id"])
    if book is None or not book.get("strategy"):
      unjoined += 1
      continue
    book = {**book, "tp1": first_target(book.get("plan")), "envelope": book.get("envelope")}
    trades.append(build_trade(plan, book, bars_by_symbol.get(str(book["symbol"]).upper(), {}), events))
  return trades, unjoined


# ---------------------------------------------------------------------------------------------------------------------------------- selftest

def selftest() -> None:
  def trade(i, strategy="key_level", symbol="EURUSD", r=-1.0, **extra) -> Trade:
    base = dict(plan_id=f"v8:{i}", symbol=symbol, strategy=strategy, direction="BUY", opened=1_800_000_000 + i * 3600, closed=1_800_000_900 + i * 3600,
                net_usd=r * 20.0, r=r, path="stop_before_tp1" if r < 0 else "all_targets", session="london", weekday="Mon", trend="with", news="quiet",
                entry_location="middle", cost_usd=2.0, cost_r=0.1)
    base.update(extra)
    return Trade(**base)

  # A split needs 10 trades on each side; the factor that separates losers from winners is found, a lopsided one is not offered.
  losers = [trade(i, r=-1.0, trend="against") for i in range(12)]
  winners = [trade(100 + i, r=0.6, trend="with") for i in range(12)]
  found = separating_factors(losers + winners)
  assert found and found[0]["factor"] == "trend" and found[0]["n"] == 12 and found[0]["rest_n"] == 12, found
  assert separating_factors(losers + winners[:5]) == [], "fewer than 10 trades on a side: no split is reported"
  assert summarize(losers + winners)["n"] == 24 and summarize(losers)["net_r"] == -12.0

  # exits, noise stops, entry location, trend, value zone
  assert entry_location("BUY", 103.0, 100.0, 104.0) == "shallow" and entry_location("BUY", 100.5, 100.0, 104.0) == "deep" and entry_location("SELL", 101.0, 100.0, 104.0) == "shallow"
  assert trend_alignment("BUY", [{"timeframe": "H1", "direction": "BUY"}]) == "with" and trend_alignment("BUY", [{"timeframe": "H1", "direction": "SELL"}, {"timeframe": "H4", "direction": "BUY"}]) == "with"
  assert trend_alignment("BUY", None) is None
  h1 = [[i * 3600, 100, 110, 90, 100, 1] for i in range(30)]
  assert premium_discount("BUY", 92.0, h1, 29 * 3600) == "favourable" and premium_discount("BUY", 108.0, h1, 29 * 3600) == "unfavourable"
  m1 = [[t, 100.0, 100.4, 99.2, 100.0, 1] for t in range(0, 3600, 60)]
  assert round(excursion_r("BUY", 100.0, 1.0, m1), 2) == 0.8 and reached_after("BUY", 100.3, m1, 1800)
  bars = [[i * 900, 100.0, 100.0 + 1.0, 100.0 - 1.0, 100.0, 1] for i in range(40)]
  assert abs(atr(bars, 40 * 900) - 2.0) < 1e-9 and atr(bars[:5], 5 * 900) is None
  assert session_of(1_800_000_000 - 1_800_000_000 % 86400 + 3 * 3600) == "asia" and session_of(1_800_000_000 - 1_800_000_000 % 86400 + 13 * 3600) == "ny"
  assert near_news(1000.0, "EURUSD", [(1100.0, "EUR")]) and not near_news(1000.0, "EURUSD", [(1100.0, "JPY")]) and not near_news(1000.0, "EURUSD", [(9000.0, "EUR")])

  # a broker plan joined to the books becomes a trade with R = net money over money at risk; one the books do not know is counted, not guessed
  plan = {"plan_id": "v8:go_opp_a", "lane": "go", "symbol_id": 1, "direction": "BUY", "opened": 1_800_000_000, "closed": 1_800_000_600, "entry": 1.1000, "stop": 1.0950,
          "net": -22.0, "gross": -20.0, "commission": 2.0, "outcome": "stop", "volume": 100, "money_per_unit": 4000.0, "risked_units": 100 * 0.005}
  book = {"group_id": "v8:go_opp_a", "symbol": "EURUSD", "strategy": "key_level", "spot_spread_pips": 1.0, "stop_slippage_pips": 0.5, "plan": json.dumps({"targets": [{"price": "1.1050"}]}),
          "envelope": json.dumps({"payload": {"entry": {"low": 1.0990, "high": 1.1010}, "structure_timeframe": "M15",
                                              "technical_context": {"confirmation": {"pattern": "engulfing"}, "higher_timeframes": [{"timeframe": "H1", "direction": "SELL"}]}}})}
  trades, unjoined = assemble([plan, plan | {"plan_id": "v8:go_opp_unknown"}, plan | {"plan_id": "av-manual:1", "lane": "algo"}], [book], {}, [])
  assert len(trades) == 1 and unjoined == 1
  t = trades[0]
  assert round(t.r, 3) == round(-22.0 / (4000.0 * 0.5), 3) and t.trend == "against" and t.pattern == "engulfing" and t.path == "stop_before_tp1"
  assert t.entry_location == "middle" and round(t.stop_pips, 1) == 50.0 and t.parts["commission"] == 2.0 and t.cost_usd > 2.0

  # the report: every section, the verdict names a real file and function in this repository, a cost-heavy symbol is flagged
  repo = Path(__file__).resolve().parents[2]
  noisy = [trade(i, strategy="key_level", r=-1.0, noise_stop="inside_m15_noise", stop_atr15=0.5) for i in range(12)] + \
          [trade(50 + i, strategy="key_level", r=0.7, noise_stop=None) for i in range(12)]
  costly = [trade(200 + i, strategy="fvg", symbol="GBPUSD", r=0.1, net_usd=1.0, cost_usd=5.0, cost_r=0.5) for i in range(20)]
  report = build_report(noisy + costly, unjoined=3, broker_plans=40, repo=repo, header=["# FXR1"])
  for needle in ("could not be joined: 3", "## EURUSD key_level", "Exit path", "COST PROBLEM", "## Verdicts", "noise_stop=inside_m15_noise", "widen the stop's noise buffer", "a cost problem, not a technique problem"):
    assert needle in report, needle
  where = re.search(r"-> widen the stop's noise buffer -> (\S+)", report).group(1)
  path, _, function = where.partition(":")
  assert (repo / path).is_file() and function in (repo / path).read_text(encoding="utf-8"), where
  assert locate(None, "key_level", r"x", None).endswith("(function not located: no repository given or no match)")
  assert locate(repo, "key_level", None, ("algo-bot/app/autotrade/worker.py", "_news_guard_hit")) == "algo-bot/app/autotrade/worker.py:_news_guard_hit"
  # FX before XAU
  mixed = report_order([trade(1, symbol="XAU", r=-5.0), trade(2, symbol="EURUSD", r=-1.0)])
  assert mixed.index("| EURUSD |") < mixed.index("| XAU |")

  # the source is the guard: files in, files out; the one database import is read-only and sits in one function
  text = Path(__file__).read_text(encoding="utf-8")
  tree = ast.parse(text)
  head = text.replace(ast.get_source_segment(text, next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "selftest")) or "", "")
  imports = [(f.name, n) for f in ast.walk(tree) if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) for n in ast.walk(f)
             if isinstance(n, (ast.Import, ast.ImportFrom)) and "asyncpg" in ast.dump(n)]
  assert [name for name, _ in imports] == ["read_books"] and not [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and "asyncpg" in ast.dump(n)]
  reader = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "read_books")
  source = ast.get_source_segment(text, reader) or ""
  assert "SET TRANSACTION READ ONLY" in source and "default_transaction_read_only" in source
  statements = [n.value for n in ast.walk(reader) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith("SELECT")]
  writing = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|TRUNCATE|CREATE|ALTER|DROP|GRANT|REVOKE|COPY|VACUUM|INTO)\b", re.I)
  assert len(statements) == 2 and not any(writing.search(s) for s in statements)
  assert not re.search(r"\b(INSERT INTO|DELETE FROM|UPDATE \w+ SET|CREATE (TABLE|INDEX|VIEW)|ALTER TABLE|DROP TABLE|TRUNCATE TABLE)\b", head)
  for banned in ("redis", "socket", "urllib", "requests", "subprocess", "aiokafka", "psycopg"):
    assert not re.search(rf"^\s*(import|from)\s+{banned}\b", text, re.M), banned
  assert len(re.findall(r"\.write_text\(|\.write_bytes\(|open\([^)]*[\"']w", head)) == 1, "the report is written in one place"
  print("selftest ok")


def report_order(trades: list[Trade]) -> str:
  return build_report(trades, unjoined=0, broker_plans=len(trades), repo=None, header=[])


def write_out(out: Path, name: str, text: str) -> None:
  out.mkdir(parents=True, exist_ok=True)
  (out / name).write_text(text, encoding="utf-8")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("--selftest", action="store_true")
  parser.add_argument("--deals")
  parser.add_argument("--capture", action="append", default=[])
  parser.add_argument("--db-url")
  parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]), help="where to look for the Go and Algo Bot functions the verdicts name")
  parser.add_argument("--start", default="2026-09-29")
  parser.add_argument("--end", default="2026-12-17")
  parser.add_argument("--out")
  args = parser.parse_args()
  if args.selftest:
    selftest()
    return
  if not all((args.deals, args.db_url, args.out)) or not args.capture:
    sys.exit("--deals, --capture (one per symbol), --db-url and --out are required")
  day = lambda value: int(dt.datetime.fromisoformat(value).replace(tzinfo=UTC).timestamp())
  start, end = day(args.start), day(args.end)
  broker = par1_broker.load(args.deals)
  plans = [p for p in par1_broker.plans(broker) if start <= p["closed"] < end]
  bars_by_symbol = {}
  for path in args.capture:
    capture = json.loads(Path(path).read_text(encoding="utf-8"))
    bars_by_symbol[str(capture["symbol"]).upper()] = capture["timeframes"]
  data = asyncio.run(read_books(args.db_url, start, end))
  trades, unjoined = assemble(plans, data["books"], bars_by_symbol, data["events"])
  header = ["# FXR1: where the Auto Algo strategies lose", "", f"Window {args.start} -> {args.end} (UTC), broker account {broker['account_id']}, lanes `auto` and `go`. "
            f"Bars for: {', '.join(sorted(bars_by_symbol))}. R is broker money over money at risk.", ""]
  report = build_report(trades, unjoined, len([p for p in plans if p["lane"] in ("go", "auto")]), Path(args.repo), header)
  write_out(Path(args.out), "report.md", report)
  print(report)


if __name__ == "__main__":
  main()
